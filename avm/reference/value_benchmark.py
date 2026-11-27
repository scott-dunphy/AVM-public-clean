"""Market value benchmark: the NCREIF value cells, their immutable store, the cell lookup and the range (plan 2, 3).

Pure except for the store, which reads and writes one directory.  Nothing here calls a network or MetIQ; the licensed
pull is ``scripts/build_ncreif_value_benchmark.py``.  Batches only read the store.

Layout: ``{data_root}/reference/ncreif/value_benchmark/{vintage}.csv`` (canonical rows, written by code) and
``{vintage}.meta.json`` (sha256 of the csv, row count, quarter range, build time, source and the extra facts the builder
records: field names, guards, query count, stats).  A vintage is immutable: the same rows again are a no-op; different
rows under the same label are refused; a csv whose sha does not match its meta is refused on load.

A cell is one NCREIF value level for one basis (``sf`` or ``unit``), property type, optional subtype, geography level
and code, age band and quarter.  Its figures are the count, the summed value, the summed quantity (square feet or
units), the equal-weighted mean and standard deviation of value per quantity, and the same two of its natural log.

Lookup: ``select_cell`` walks the CBSA fallback chain (plan 3.2, CBSA only: user decision 2026-11-25) and returns the first
cell with ``prop_count >= min_count``, or ``None`` (no value).  ``resolve_quarter`` picks the quarter
(plan 3.3).  ``lognormal_range`` turns a cell's figures into a median and percentiles (plan 2.2).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist
from typing import TYPE_CHECKING, Any

from avm.contracts.benchmark import BenchmarkCut, BenchmarkStep, ValueBenchmark, ValueBenchmarkSettings
from avm.contracts.enums import CbsaVintage
from avm.contracts.periods import quarter_add
from avm.reference._io import reference_dir

if TYPE_CHECKING:
    from avm.reference.geo import Geo

VALUE_BENCHMARK_RELDIR = ("ncreif", "value_benchmark")
BASIS_SF = "sf"
BASIS_UNIT = "unit"
BASES = (BASIS_SF, BASIS_UNIT)
GEO_CBSA = "cbsa"
GEO_DIVISION = "division"
GEO_REGION = "region"
GEO_NATIONAL = "national"
GEO_LEVELS = (GEO_CBSA, GEO_DIVISION, GEO_REGION, GEO_NATIONAL)
NATIONAL_CODE = "US"
CBSA_VINTAGE_2020 = "2020"
AGE_ALL = "all"
AGE_BANDS = ("pre1980", "1980_1999", "2000_2009", "2010_2019", "2020_plus")
AGE_WIDE_BANDS = ("pre2000", "2000_plus")
MALL_SUBTYPE = "Retail: Mall"

COLUMNS = ("basis", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage", "age_band",
           "yyyyq", "prop_count", "sum_mv", "sum_qty", "mean", "sd", "ln_mean", "ln_sd")  # fmt: skip
KEY_COLUMNS = ("basis", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage", "age_band",
               "yyyyq")  # fmt: skip

DEFAULT_MIN_COUNT = 10
DEFAULT_LOW_PERCENTILE = 0.10
DEFAULT_HIGH_PERCENTILE = 0.90
DEFAULT_SIGMA_FLOOR = 0.25
DEFAULT_SIGMA_CAP = 1.00


class BenchmarkStoreError(ValueError):
    """A vintage is missing, malformed or does not match its sidecar."""


class BenchmarkConflict(BenchmarkStoreError):
    """A vintage label is already on file with different rows."""


# ---------------------------------------------------------------- rows and vintages


@dataclass(frozen=True)
class CellRow:
    basis: str
    property_type: str
    property_subtype: str  # "" when the cell is by type only
    geo_level: str
    geo_code: str
    cbsa_vintage: str  # "2020" for CBSA cells, "" otherwise
    age_band: str
    yyyyq: int
    prop_count: int
    sum_mv: float
    sum_qty: float
    mean: float | None
    sd: float | None
    ln_mean: float | None
    ln_sd: float | None

    def key(self) -> tuple:
        return (self.basis, self.property_type, self.property_subtype, self.geo_level, self.geo_code,
                self.cbsa_vintage, self.age_band, self.yyyyq)


@dataclass(frozen=True)
class VintageMeta:
    vintage: str
    sha256: str
    rows: int
    first_quarter: int
    last_quarter: int
    built_at: str
    source: str
    extra: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"vintage": self.vintage, "sha256": self.sha256, "rows": self.rows,
                "first_quarter": self.first_quarter, "last_quarter": self.last_quarter,
                "built_at": self.built_at, "source": self.source, "extra": dict(self.extra)}  # fmt: skip


@dataclass(frozen=True)
class Vintage:
    meta: VintageMeta
    rows: tuple[CellRow, ...]
    index: Mapping[tuple, CellRow]

    def cell(self, key: tuple) -> CellRow | None:
        return self.index.get(key)


def vintage_dir(data_root: str | os.PathLike[str] | None = None) -> Path:
    """``{data_root}/reference/ncreif/value_benchmark``."""
    return reference_dir(data_root).joinpath(*VALUE_BENCHMARK_RELDIR)


def label_of(yyyyq: int) -> str:
    """``20263`` -> ``2026Q3``."""
    year, q = divmod(int(yyyyq), 10)
    if not 1 <= q <= 4:
        raise BenchmarkStoreError(f"not a quarter: {yyyyq}")
    return f"{year}Q{q}"


def _fmt(v: Any) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, float):
        return repr(v)
    return str(v)


def canonical_bytes(rows: Iterable[CellRow]) -> bytes:
    """The csv bytes: sorted by key, floats as ``repr``, blanks for missing figures."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(COLUMNS)
    for r in sorted(rows, key=CellRow.key):
        w.writerow([_fmt(getattr(r, c)) for c in COLUMNS])
    return out.getvalue().encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_rows(rows: tuple[CellRow, ...]) -> None:
    if not rows:
        raise BenchmarkStoreError("a value benchmark vintage needs at least one row")
    seen: set[tuple] = set()
    for r in rows:
        if r.basis not in BASES:
            raise BenchmarkStoreError(f"unknown basis {r.basis!r}")
        if r.geo_level not in GEO_LEVELS:
            raise BenchmarkStoreError(f"unknown geography level {r.geo_level!r}")
        if r.age_band not in (AGE_ALL, *AGE_BANDS, *AGE_WIDE_BANDS):
            raise BenchmarkStoreError(f"unknown age band {r.age_band!r}")
        if r.prop_count <= 0 or r.sum_qty <= 0 or r.sum_mv <= 0:
            raise BenchmarkStoreError(f"cell {r.key()} has a non-positive count or sum")
        if r.key() in seen:
            raise BenchmarkStoreError(f"duplicate cell {r.key()}")
        seen.add(r.key())


def store(directory: str | os.PathLike[str], vintage: str, rows: Iterable[CellRow], *, built_at: str, source: str,
          extra: Mapping[str, Any] | None = None) -> VintageMeta:
    """Write one vintage.  The same rows again return the existing meta; different rows are refused."""
    rows = tuple(rows)
    _check_rows(rows)
    data = canonical_bytes(rows)
    sha = _sha(data)
    existing = load_meta(directory, vintage)
    if existing is not None:
        if existing.sha256 == sha:
            return existing
        raise BenchmarkConflict(f"value benchmark {vintage} is on file with different rows; vintages are immutable "
                                "(build a new quarter instead)")
    qs = [r.yyyyq for r in rows]
    meta = VintageMeta(vintage=vintage, sha256=sha, rows=len(rows), first_quarter=min(qs), last_quarter=max(qs),
                       built_at=built_at, source=source, extra=dict(extra or {}))
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    _write_atomic(d / f"{vintage}.csv", data)
    _write_atomic(d / f"{vintage}.meta.json", (json.dumps(meta.to_json(), indent=2, sort_keys=True) + "\n").encode())
    return meta


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def load_meta(directory: str | os.PathLike[str], vintage: str) -> VintageMeta | None:
    p = Path(directory) / f"{vintage}.meta.json"
    if not p.is_file():
        return None
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        return VintageMeta(vintage=m["vintage"], sha256=m["sha256"], rows=int(m["rows"]),
                           first_quarter=int(m["first_quarter"]), last_quarter=int(m["last_quarter"]),
                           built_at=m["built_at"], source=m["source"], extra=m.get("extra") or {})
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise BenchmarkStoreError(f"value benchmark sidecar {p.name} is unreadable: {type(e).__name__}") from None


def list_vintages(directory: str | os.PathLike[str]) -> list[VintageMeta]:
    """Every vintage on file, oldest quarter first (offline: reads the sidecars only)."""
    d = Path(directory)
    if not d.is_dir():
        return []
    out = [m for p in sorted(d.glob("*.meta.json"))
           if (m := load_meta(d, p.name[: -len(".meta.json")])) is not None]
    return sorted(out, key=lambda m: (m.last_quarter, m.vintage))


def latest_vintage(directory: str | os.PathLike[str]) -> str | None:
    vs = list_vintages(directory)
    return vs[-1].vintage if vs else None


def _parse_float(s: str) -> float | None:
    return None if s == "" else float(s)


def parse_canonical(data: bytes) -> tuple[CellRow, ...]:
    text = data.decode("utf-8")
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != COLUMNS:
        raise BenchmarkStoreError("value benchmark csv header does not match the contract")
    out = []
    for n, r in enumerate(reader, start=2):
        try:
            out.append(CellRow(
                basis=r["basis"], property_type=r["property_type"], property_subtype=r["property_subtype"],
                geo_level=r["geo_level"], geo_code=r["geo_code"], cbsa_vintage=r["cbsa_vintage"],
                age_band=r["age_band"], yyyyq=int(r["yyyyq"]), prop_count=int(r["prop_count"]),
                sum_mv=float(r["sum_mv"]), sum_qty=float(r["sum_qty"]), mean=_parse_float(r["mean"]),
                sd=_parse_float(r["sd"]), ln_mean=_parse_float(r["ln_mean"]), ln_sd=_parse_float(r["ln_sd"])))  # fmt: skip
        except (KeyError, ValueError, TypeError) as e:
            raise BenchmarkStoreError(f"value benchmark csv line {n}: {type(e).__name__}") from None
    _check_rows(tuple(out))
    return tuple(out)


def load(directory: str | os.PathLike[str], vintage: str | None = None) -> Vintage | None:
    """The named vintage, or the newest when ``vintage`` is None.  ``None`` when nothing is on file.

    A named label that is not on file is an error, not a silent fallback.  A csv whose sha does not match its
    sidecar is refused.
    """
    label = vintage if vintage is not None else latest_vintage(directory)
    if label is None:
        return None
    meta = load_meta(directory, label)
    if meta is None:
        raise BenchmarkStoreError(f"value benchmark {label} is not on file")
    path = Path(directory) / f"{label}.csv"
    if not path.is_file():
        raise BenchmarkStoreError(f"value benchmark {label}: csv missing")
    data = path.read_bytes()
    if _sha(data) != meta.sha256:
        raise BenchmarkStoreError(f"value benchmark {label}: csv does not match its sidecar (sha mismatch)")
    rows = parse_canonical(data)
    if len(rows) != meta.rows:
        raise BenchmarkStoreError(f"value benchmark {label}: row count does not match its sidecar")
    return Vintage(meta=meta, rows=rows, index={r.key(): r for r in rows})


# ---------------------------------------------------------------- fallback chain (plan 3.2)


@dataclass(frozen=True)
class GeoKeys:
    """Geography of the property.  Only the CBSA is used (user decision 2026-11-25); division and region are kept as
    None and are not read."""

    cbsa: str | None = None
    division: str | None = None
    region: str | None = None


@dataclass(frozen=True)
class Target:
    basis: str
    property_type: str
    property_subtype: str | None
    geo: GeoKeys
    year_built: int | None


@dataclass(frozen=True)
class ChainStep:
    rank: int  # position in the CBSA chain (0 to 5); skipped steps keep their rank
    geo_level: str
    geo_code: str
    cbsa_vintage: str
    property_type: str
    property_subtype: str  # "" for a type step
    age_band: str


def ncreif_cbsa(geo: "Geo | None", cbsa_code: str | None) -> str | None:
    """The CBSA the NCREIF cells are keyed by (2020 Census), for a property's CBSA code (plan 3.2, as
    ``avm/reference/ncreif._geo_codes``): the 2020 crosswalk first, then the 2010 crosswalk. A metro division keys its
    cells by its parent CBSA (the crosswalk row's ``cbsa_code``).

    No crosswalk file on the data root (``geo`` None): the code is its own, as ``_geo_codes`` does. A crosswalk on the
    root that does not hold the code: ``None``, and the chain has no steps (plan 3.2), so the loan gets no value."""
    if not cbsa_code:
        return None
    if geo is None:
        return cbsa_code
    for v in (CbsaVintage.V2020, CbsaVintage.V2010):
        row = geo.ncreif_geo(cbsa_code, v)
        if row is None:
            continue
        return row.cbsa_code if row.metro_division_code is not None else row.ncreif_cbsa_or_div
    return None


def age_band_of(year_built: int | None) -> str | None:
    """Specific band of a year built; None when the year is blank (the band steps are then skipped)."""
    if year_built is None or year_built <= 1800:
        return None
    if year_built < 1980:
        return "pre1980"
    if year_built < 2000:
        return "1980_1999"
    if year_built < 2010:
        return "2000_2009"
    if year_built < 2020:
        return "2010_2019"
    return "2020_plus"


def wide_age_band_of(year_built: int | None) -> str | None:
    if year_built is None or year_built <= 1800:
        return None
    return "pre2000" if year_built < 2000 else "2000_plus"


def chain(target: Target) -> tuple[ChainStep, ...]:
    """The fallback order inside the loan's CBSA (plan 3.2, user decision 2026-11-25: no geographic fallback).  The
    subtype (when there is one) then the type (not for mall), each at the specific band, the wide band, then all ages.
    No CBSA, or no CBSA on the vintage's crosswalk, gives no steps."""
    bands = []
    band = age_band_of(target.year_built)
    wide = wide_age_band_of(target.year_built)
    if band:
        bands.append(band)
    if wide:
        bands.append(wide)
    bands.append(AGE_ALL)
    sub = target.property_subtype or ""
    is_mall = sub == MALL_SUBTYPE
    out: list[ChainStep] = []
    if target.geo.cbsa:
        # Slots: kind 0 = subtype, kind 1 = type; age 0 = specific band, 1 = wide band, 2 = all ages.
        # rank = kind * 3 + age (0 to 5); a skipped step keeps its place.
        kinds = []
        if sub:
            kinds.append((0, sub))
        if not is_mall:
            kinds.append((1, ""))
        for kind, subtype in kinds:
            for a, age in enumerate((band, wide, AGE_ALL)):
                if age is None:
                    continue
                out.append(ChainStep(rank=kind * 3 + a, geo_level=GEO_CBSA, geo_code=target.geo.cbsa,
                                     cbsa_vintage=CBSA_VINTAGE_2020, property_type=target.property_type,
                                     property_subtype=subtype, age_band=age))
    return tuple(out)


def _step_key(step: ChainStep, yyyyq: int, basis: str) -> tuple:
    return (basis, step.property_type, step.property_subtype, step.geo_level, step.geo_code, step.cbsa_vintage,
            step.age_band, yyyyq)


@dataclass(frozen=True)
class CellChoice:
    cell: CellRow
    level_rank: int
    trail: tuple[BenchmarkStep, ...] = ()
    """The steps passed over before this one, with why (masked or below the minimum count), in chain order."""

    @property
    def count(self) -> int:
        return self.cell.prop_count


def has_spread(cell: CellRow) -> bool:
    """True when the cell gives a range: the log moments (ln_sd not negative) or the plain moments (mean above zero and
    sd present). The same conditions under which ``lognormal_range`` does not raise."""
    if cell.ln_mean is not None and cell.ln_sd is not None:
        return cell.ln_sd >= 0
    return cell.mean is not None and cell.sd is not None and cell.mean > 0


def _skip_reason(cell: CellRow | None, min_count: int) -> str | None:
    """Why a step cannot give the range (``masked``, ``below_min``, ``no_spread``), or ``None`` when it can."""
    if cell is None:
        return "masked"
    if cell.prop_count < min_count:
        return "below_min"
    if not has_spread(cell):
        return "no_spread"
    return None


def select_cell(vintage: Vintage, target: Target, yyyyq: int, *, min_count: int = DEFAULT_MIN_COUNT) -> CellChoice | None:
    """The first cell in the CBSA chain for quarter ``yyyyq`` with ``prop_count >= min_count`` and spread figures, or
    ``None``. A cell without spread figures is skipped like one below the minimum (trail reason ``no_spread``).

    ``None`` means no usable CBSA cell: every step was masked (not published), below the minimum count or without
    spread figures, and the value benchmark is then not produced (user decision 2026-11-25).  ``cbsa_trail`` gives the
    steps tried.
    """
    passed: list[BenchmarkStep] = []
    for step in chain(target):
        cell = vintage.cell(_step_key(step, yyyyq, target.basis))
        reason = _skip_reason(cell, min_count)
        if reason is None and cell is not None:
            return CellChoice(cell=cell, level_rank=step.rank, trail=tuple(passed))
        passed.append(_trail_step(step, reason, None if cell is None else cell.prop_count))
    return None


def cbsa_trail(vintage: Vintage, target: Target, yyyyq: int, *, min_count: int = DEFAULT_MIN_COUNT) -> tuple[BenchmarkStep, ...]:
    """Every CBSA step tried, with why it was not used (masked, below the minimum count or no spread figures): shown
    when no cell is usable."""
    out = []
    for step in chain(target):
        cell = vintage.cell(_step_key(step, yyyyq, target.basis))
        reason = _skip_reason(cell, min_count)
        if reason is not None:
            out.append(_trail_step(step, reason, None if cell is None else cell.prop_count))
    return tuple(out)


def _trail_step(step: ChainStep, reason: str, count: int | None) -> BenchmarkStep:
    return BenchmarkStep(rank=step.rank, geo_level=step.geo_level, geo_code=step.geo_code,
                         property_type=step.property_type, property_subtype=step.property_subtype or None,
                         age_band=step.age_band, reason=reason, prop_count=count)


@dataclass(frozen=True)
class QuarterChoice:
    yyyyq: int
    lag_quarters: int  # 0 when the as-of quarter is in the file; the number of quarters after the last one otherwise
    note: str | None


def resolve_quarter(vintage: Vintage, as_of_yyyyq: int) -> QuarterChoice | None:
    """The quarter to read (plan 3.3): the as-of quarter when the file holds it (or a quarter before it), else the
    file's last quarter with the lag recorded.  ``None`` when the as-of quarter is before the file's first quarter."""
    first, last = vintage.meta.first_quarter, vintage.meta.last_quarter
    if as_of_yyyyq < first:
        return None
    if as_of_yyyyq >= last:
        lag = _quarters_apart(last, as_of_yyyyq)
        note = None if lag == 0 else f"as-of {as_of_yyyyq} is {lag} quarter(s) after the last quarter on file"
        return QuarterChoice(yyyyq=last, lag_quarters=lag, note=note)
    quarters = sorted({r.yyyyq for r in vintage.rows if r.yyyyq <= as_of_yyyyq})
    q = quarters[-1]
    lag = _quarters_apart(q, as_of_yyyyq)
    return QuarterChoice(yyyyq=q, lag_quarters=lag, note=None if lag == 0 else
                         f"as-of {as_of_yyyyq} is not on file; quarter {q} is used")


def _quarters_apart(a: int, b: int) -> int:
    n = 0
    q = a
    while q < b:
        q = quarter_add(q, 1)
        n += 1
    return n


# ---------------------------------------------------------------- lognormal range (plan 2.2)


@dataclass(frozen=True)
class LognormalRange:
    mu: float
    sigma: float  # after the floor and cap
    sigma_raw: float
    median: float
    low: float  # the low percentile
    high: float  # the high percentile
    p25: float
    p75: float

    def percentile_of(self, per_quantity: float) -> float:
        """Where a value per quantity sits in the cell's distribution (0 to 1)."""
        if per_quantity <= 0:
            return 0.0
        return NormalDist().cdf((math.log(per_quantity) - self.mu) / self.sigma)


def lognormal_range(cell: CellRow, *, low_p: float = DEFAULT_LOW_PERCENTILE, high_p: float = DEFAULT_HIGH_PERCENTILE,
                    sigma_floor: float = DEFAULT_SIGMA_FLOOR, sigma_cap: float = DEFAULT_SIGMA_CAP) -> LognormalRange:
    """Median and percentiles per quantity from a cell (log moments when stored, else mean and sd).

    Log moments: ``mu = ln_mean``, ``sigma = ln_sd``.  Plain moments: ``cv = sd / mean``, ``sigma = sqrt(ln(1 + cv^2))``,
    ``mu = ln(mean) - sigma^2 / 2``.  The raw sigma sets ``mu``; the range uses the sigma clamped to the floor and cap.
    """
    if cell.ln_mean is not None and cell.ln_sd is not None:
        mu, raw = cell.ln_mean, cell.ln_sd
    elif cell.mean is not None and cell.sd is not None and cell.mean > 0:
        cv = cell.sd / cell.mean
        raw = math.sqrt(math.log(1.0 + cv * cv))
        mu = math.log(cell.mean) - raw * raw / 2.0
    else:
        raise BenchmarkStoreError(f"cell {cell.key()} has no spread figures")
    if raw < 0:
        raise BenchmarkStoreError(f"cell {cell.key()} has a negative spread")
    sigma = min(max(raw, sigma_floor), sigma_cap)
    nd = NormalDist()

    def at(p: float) -> float:
        return math.exp(mu + nd.inv_cdf(p) * sigma)

    return LognormalRange(mu=mu, sigma=sigma, sigma_raw=raw, median=math.exp(mu), low=at(low_p), high=at(high_p),
                          p25=at(0.25), p75=at(0.75))


def value_range(choice: CellChoice, quantity: float, **kwargs: Any) -> dict[str, float]:
    """Dollar median, low, high, p25 and p75 for a quantity (square feet or units): per-quantity figure x quantity."""
    if quantity <= 0:
        raise ValueError("quantity must be positive")
    r = lognormal_range(choice.cell, **kwargs)
    return {"median": r.median * quantity, "low": r.low * quantity, "high": r.high * quantity,
            "p25": r.p25 * quantity, "p75": r.p75 * quantity}


# ---------------------------------------------------------------- the benchmark of one loan (plan 3.2 to 3.4)

AGE_TEXT = {
    "pre1980": "built before 1980", "1980_1999": "built 1980-1999", "2000_2009": "built 2000-2009",
    "2010_2019": "built 2010-2019", "2020_plus": "built 2020 or later", "pre2000": "built before 2000",
    "2000_plus": "built 2000 or later", AGE_ALL: "all ages",
}
GEO_TEXT = {GEO_CBSA: "CBSA", GEO_DIVISION: "division", GEO_REGION: "region", GEO_NATIONAL: "national"}


def cut_of(choice: CellChoice, target: Target) -> BenchmarkCut:
    """The cut used, with a plain description (plan 5.1)."""
    c = choice.cell
    label = c.property_subtype or c.property_type
    geo = GEO_TEXT.get(c.geo_level, c.geo_level)
    code = f" {c.geo_code}" if c.geo_level != GEO_NATIONAL else ""
    return BenchmarkCut(
        property_type=c.property_type, property_subtype=c.property_subtype or None, geo_level=c.geo_level,
        geo_code=c.geo_code, cbsa_vintage=c.cbsa_vintage or None, age_band=c.age_band, level_rank=choice.level_rank,
        description=f"{label}, {geo}{code}, {AGE_TEXT.get(c.age_band, c.age_band)}, {c.basis} basis")


def _rank_note(choice: CellChoice) -> str | None:
    if not choice.trail:
        return None
    skipped = "; ".join(f"{GEO_TEXT.get(t.geo_level, t.geo_level)} {t.property_subtype or t.property_type} "
                        f"{AGE_TEXT.get(t.age_band, t.age_band)}: "
                        + {"masked": "not published", "no_spread": "no spread figures"}.get(
                            t.reason, f"{t.prop_count} properties")
                        for t in choice.trail)
    return f"fallback used; passed over: {skipped}"


def compute(vintage: Vintage, target: Target, *, as_of_yyyyq: int, quantity: float, quantity_source: str,
            settings: ValueBenchmarkSettings, dcf_value: float | None, reconciled_value: float | None,
            loan_balance: float | None, year_built_source: str | None = None,
            max_lag_quarters: int = 2) -> ValueBenchmark:
    """The benchmark of one loan: quarter, cell, lognormal range, DCF position and LTV at benchmark.

    Never raises for missing data: every case without a usable cell returns ``status=no_data`` with a note.
    ``quantity`` is the NRA (per SF) or the unit count (per unit), already checked to be positive by the caller.
    """
    basis = target.basis
    common = dict(basis=basis, quantity=quantity, quantity_source=quantity_source, vintage=vintage.meta.vintage,
                  vintage_sha256=vintage.meta.sha256, as_of_quarter=as_of_yyyyq, embed_cell=settings.embed_cell,
                  year_built=target.year_built, year_built_source=year_built_source)
    q = resolve_quarter(vintage, as_of_yyyyq)
    if q is None:
        return ValueBenchmark(status="no_data", note=f"as-of {as_of_yyyyq} is before the first quarter on file "
                                                     f"({vintage.meta.first_quarter})", **common)
    if not target.geo.cbsa:
        return ValueBenchmark(status="no_data", note="no NCREIF data: the property has no CBSA", **common)
    choice = select_cell(vintage, target, q.yyyyq, min_count=settings.min_prop_count)
    if choice is None:
        return ValueBenchmark(status="no_data", note=f"no NCREIF data for CBSA {target.geo.cbsa}",
                              trail=cbsa_trail(vintage, target, q.yyyyq, min_count=settings.min_prop_count),
                              cbsa_code=target.geo.cbsa, **common)
    cell = choice.cell
    rng = lognormal_range(cell, low_p=settings.low_percentile, high_p=settings.high_percentile,
                          sigma_floor=settings.sigma_floor, sigma_cap=settings.sigma_cap)
    moments = "log" if cell.ln_mean is not None and cell.ln_sd is not None else "plain"
    z_low = NormalDist().inv_cdf(settings.low_percentile)
    z_high = NormalDist().inv_cdf(settings.high_percentile)
    notes = [n for n in (q.note, _rank_note(choice)) if n]
    value = rng.median * quantity
    low, high = rng.low * quantity, rng.high * quantity
    kw: dict[str, Any] = dict(
        common, status="ok", value=value, low=low, high=high, p25=rng.p25 * quantity, p75=rng.p75 * quantity,
        per_quantity_median=rng.median, per_quantity_low=rng.low, per_quantity_high=rng.high,
        per_quantity_p25=rng.p25, per_quantity_p75=rng.p75, mean=cell.mean, sd=cell.sd, moments=moments,
        mu=rng.mu, sigma=rng.sigma, sigma_raw=rng.sigma_raw, z_low=z_low, z_high=z_high, cut=cut_of(choice, target),
        trail=choice.trail, prop_count=cell.prop_count, quarter=cell.yyyyq, lag_quarters=q.lag_quarters,
    )
    if dcf_value is not None:
        pq = dcf_value / quantity
        kw.update(dcf_value=dcf_value, dcf_per_quantity=pq, ratio=dcf_value / value if value else None,
                  percentile=rng.percentile_of(pq),
                  position="below" if dcf_value < low else ("above" if dcf_value > high else "inside"))
    if reconciled_value is not None and value:
        kw["ratio_reconciled"] = reconciled_value / value
    if loan_balance is not None and loan_balance > 0 and value and low:
        kw.update(loan_balance=loan_balance, ltv_at_benchmark=loan_balance / value,
                  ltv_at_benchmark_low=loan_balance / low)
    if q.lag_quarters > max_lag_quarters:
        notes.append(f"quarter lag {q.lag_quarters} is above the limit ({max_lag_quarters})")
    kw.update(note="; ".join(notes) or None, settings=settings, cbsa_code=target.geo.cbsa)
    return ValueBenchmark(**kw)
