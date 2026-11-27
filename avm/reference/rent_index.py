"""Rent growth index store and growth factor (docs/MARKET_RENT_PLAN.md 3.4 and 3.5; user decisions 2026-11-25).

The store holds quarterly market rent growth by property type x CBSA: one decimal per quarter, for that quarter alone
(0.008 = 0.8% that quarter; not annualised, not an index level).  Uploads are parsed by code from our own template
(``avm/ingest/rent_growth_template.py``); nothing here calls a network or MetIQ.

Layout: ``{data_root}/reference/rent_index/{vintage}.csv`` (the canonical rows, written by code), ``{vintage}.meta.json``
(sha256 of the canonical file, row count, quarter range, source label, the uploaded workbook's sha256 and name, who saved
it and why) and ``{vintage}.upload.{xlsx|csv}`` (the bytes as uploaded, kept for audit).  A vintage is immutable: writing
the same canonical rows again is a no-op; different rows under the same vintage label are refused.

Growth factor (``growth_factor``, pure: the vintage is passed in, nothing is read from disk)::

    G_actual = product over quarters q in [Q(d0), Q_last] of (1 + g_q) ^ w_q      w_q = days of q inside [d0, d1) / days of q
    G        = G_actual x (1 + r_1) ^ (extension_days / 365.25)     when the series ends before d1

``r_1`` is the library's year-1 market rent growth, supplied by the caller.  The product is not rounded; the stored
factor is ``round(G, 6)`` once, in code.  The series used is the uploaded series for the property's CBSA, and nothing
else: no coverage gives no factor and a warning.  A series is usable when it has every quarter from Q(d0) through its
last published quarter; one that starts after Q(d0), or has a gap, is not usable and is named in the warnings.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import math
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from avm.contracts import PropertyType
from avm.contracts.checks import is_quarter
from avm.contracts.periods import quarter_add, quarter_bounds, quarter_of, quarters_between

RENT_INDEX_RELDIR = "rent_index"
UPLOAD_SOURCE = "upload"
GEO_CBSA = "cbsa"
CANONICAL_COLUMNS = ("property_type", "geo_level", "geo_code", "cbsa_name", "quarter", "rent_growth", "source")
REFUSE_ABS_GROWTH = 0.25
"""A quarterly growth above this in size is refused as a percent typed as a whole number (0.8 for 0.8%)."""
WARN_ABS_GROWTH = 0.05
"""A quarterly growth above this in size is accepted with a warning (about 20% a year: check it is one quarter)."""
DEFAULT_FACTOR_BAND = (0.60, 2.00)
"""Outside this band the factor is still used, with a warning (V-IN-53 when P3 wires it)."""
DEFAULT_MAX_EXTENSION_QUARTERS = 2
DAYS_PER_YEAR = 365.25
ONE_DAY = timedelta(days=1)

_log = logging.getLogger(__name__)


class RentIndexError(ValueError):
    """A vintage or upload is refused.  ``errors`` lists every problem found (one message per bad cell or line)."""

    def __init__(self, errors: str | tuple[str, ...]) -> None:
        self.errors: tuple[str, ...] = (errors,) if isinstance(errors, str) else tuple(errors)
        super().__init__("; ".join(self.errors))


class RentIndexConflict(RentIndexError):
    """A vintage label is already on file with different rows (refused: vintages are immutable)."""


@dataclass(frozen=True)
class RentGrowthRow:
    """One quarter of one CBSA series: decimal growth for that quarter alone."""

    property_type: str
    geo_level: str
    geo_code: str
    cbsa_name: str | None
    quarter: int
    """``yyyyq`` (``20263`` = Jul-Sep 2026)."""
    rent_growth: float
    source: str


@dataclass(frozen=True)
class VintageMeta:
    vintage: str
    sha256: str
    """sha256 of the canonical CSV as stored."""
    rows: int
    first_quarter: int
    last_quarter: int
    source: str
    upload_name: str | None
    upload_sha256: str | None
    imported_at: str
    editor: str | None = None
    """Who saved the vintage (the sidecar is not part of the sha, so it can record this without changing the rows)."""
    reason: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"vintage": self.vintage, "sha256": self.sha256, "rows": self.rows,
                "first_quarter": self.first_quarter, "last_quarter": self.last_quarter, "source": self.source,
                "upload_name": self.upload_name, "upload_sha256": self.upload_sha256,
                "imported_at": self.imported_at, "editor": self.editor, "reason": self.reason}  # fmt: skip


def _series_index(rows: tuple[RentGrowthRow, ...]) -> dict[tuple[str, str], dict[int, float]]:
    """``(property_type, geo_code)`` -> ``{quarter: growth}``; a repeated quarter is refused."""
    idx: dict[tuple[str, str], dict[int, float]] = {}
    for r in rows:
        series = idx.setdefault((r.property_type, r.geo_code), {})
        if r.quarter in series:
            raise RentIndexError(f"duplicate {r.property_type} {r.geo_code} quarter {r.quarter}")
        series[r.quarter] = r.rent_growth
    return idx


@dataclass(frozen=True)
class RentIndexVintage:
    """A loaded vintage: its metadata, its rows and the lookup the growth factor reads."""

    meta: VintageMeta
    rows: tuple[RentGrowthRow, ...]
    index: Mapping[tuple[str, str], Mapping[int, float]] = field(repr=False, compare=False)

    @classmethod
    def from_rows(cls, meta: VintageMeta, rows: tuple[RentGrowthRow, ...]) -> "RentIndexVintage":
        return cls(meta=meta, rows=rows, index=_series_index(rows))


# ---------------------------------------------------------------- canonical file and vintages


def vintage_dir(root: str | os.PathLike[str] | None = None) -> Path:
    from avm.reference._io import reference_dir

    return reference_dir(root) / RENT_INDEX_RELDIR


def _csv_path(root, vintage: str) -> Path:
    return vintage_dir(root) / f"{vintage}.csv"


def _meta_path(root, vintage: str) -> Path:
    return vintage_dir(root) / f"{vintage}.meta.json"


def check_label(vintage: object) -> str:
    """The vintage label, checked before it names a file: a quarter label such as ``2026Q4`` and nothing else (no path
    separators, no quotes).  Raises ``RentIndexError`` otherwise (2026-11-25 review: path traversal)."""
    if not is_quarter(vintage):
        raise RentIndexError(f"vintage {vintage!r} is not a quarter label such as 2026Q4")
    return str(vintage)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sorted_rows(rows) -> tuple[RentGrowthRow, ...]:
    return tuple(sorted(rows, key=lambda r: (r.property_type, r.geo_level, r.geo_code, r.quarter, r.source)))


def canonical_bytes(rows) -> bytes:
    """The canonical CSV for ``rows`` (sorted; growth written with ``repr`` so the value round-trips exactly)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CANONICAL_COLUMNS)
    for r in _sorted_rows(rows):
        w.writerow([r.property_type, r.geo_level, r.geo_code, r.cbsa_name or "", r.quarter, repr(r.rent_growth),
                    r.source])
    return buf.getvalue().encode("utf-8")


def canonical_sha(rows) -> str:
    return _sha(canonical_bytes(rows))


def _check_rows(rows) -> None:
    if not rows:
        raise RentIndexError("the vintage has no rows")
    _series_index(tuple(rows))  # duplicates


def _quarter_of_int(yyyyq: int) -> int:
    quarter_bounds(yyyyq)  # raises ValueError for a bad quarter
    return yyyyq


def parse_canonical(data: bytes) -> tuple[RentGrowthRow, ...]:
    """The rows of a stored canonical file, validated (a stored file is trusted only after its sha256 matches)."""
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    except UnicodeDecodeError:
        raise RentIndexError("the stored vintage is not UTF-8 text") from None
    if tuple(reader.fieldnames or ()) != CANONICAL_COLUMNS:
        raise RentIndexError(f"the stored vintage header is not {','.join(CANONICAL_COLUMNS)}")
    out = []
    for r in reader:
        n = reader.line_num
        try:
            g = float(r["rent_growth"])
            if not math.isfinite(g) or r["geo_level"] != GEO_CBSA:
                raise ValueError(f"bad growth or geo_level {r['geo_level']!r}")
            out.append(RentGrowthRow(
                property_type=PropertyType(r["property_type"]).value,
                geo_level=GEO_CBSA, geo_code=r["geo_code"], cbsa_name=r["cbsa_name"] or None,
                quarter=_quarter_of_int(int(r["quarter"])), rent_growth=g, source=r["source"]))  # fmt: skip
        except (ValueError, KeyError, TypeError) as e:
            raise RentIndexError(f"stored line {n}: {e}") from None
    if not out:
        raise RentIndexError("the stored vintage has no rows")
    return tuple(out)


def store(root: str | os.PathLike[str] | None, vintage: str, rows, *, source: str, upload_name: str | None,
          upload_bytes: bytes | None, imported_at: datetime, editor: str | None = None,
          reason: str | None = None) -> VintageMeta:
    """Write one vintage.  The same canonical rows again are a no-op; different rows under the label are refused."""
    if not is_quarter(vintage):
        raise RentIndexError(f"vintage {vintage!r} is not a quarter label such as 2026Q4")
    rows = tuple(rows)
    _check_rows(rows)
    data = canonical_bytes(rows)
    sha = _sha(data)
    existing = load_meta(root, vintage)
    if existing is not None:
        if existing.sha256 == sha:
            return existing
        raise RentIndexConflict(f"vintage {vintage} is already on file with different rows; vintages are immutable "
                                "(use a new vintage label)")
    qs = [r.quarter for r in rows]
    meta = VintageMeta(vintage=vintage, sha256=sha, rows=len(rows), first_quarter=min(qs), last_quarter=max(qs),
                       source=source, upload_name=upload_name,
                       upload_sha256=_sha(upload_bytes) if upload_bytes is not None else None,
                       imported_at=imported_at.isoformat(timespec="seconds"), editor=editor, reason=reason)
    d = vintage_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    if upload_bytes is not None:
        ext = "xlsx" if upload_bytes[:2] == b"PK" else "csv"
        _write_atomic(d / f"{vintage}.upload.{ext}", upload_bytes)
    _write_atomic(_csv_path(root, vintage), data)
    _write_atomic(_meta_path(root, vintage), (json.dumps(meta.to_json(), indent=2, sort_keys=True) + "\n").encode())
    return meta


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def load_meta(root: str | os.PathLike[str] | None, vintage: str) -> VintageMeta | None:
    if not is_quarter(vintage):  # not a label, so no file of ours: never built into a path
        return None
    p = _meta_path(root, vintage)
    if not p.is_file():
        return None
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        return VintageMeta(vintage=m["vintage"], sha256=m["sha256"], rows=m["rows"],
                           first_quarter=m["first_quarter"], last_quarter=m["last_quarter"], source=m["source"],
                           upload_name=m.get("upload_name"), upload_sha256=m.get("upload_sha256"),
                           imported_at=m["imported_at"], editor=m.get("editor"), reason=m.get("reason"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        _log.warning("rent index sidecar %s is unreadable and is skipped: %s", p, type(e).__name__)
        return None


def list_vintages(root: str | os.PathLike[str] | None = None) -> list[VintageMeta]:
    """Every vintage on file, oldest quarter first."""
    d = vintage_dir(root)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.meta.json")):
        m = load_meta(root, p.name[: -len(".meta.json")])
        if m is not None:
            out.append(m)
    return sorted(out, key=lambda m: m.vintage)


def latest_vintage(root: str | os.PathLike[str] | None = None) -> str | None:
    """The newest uploaded vintage (the one a batch uses when it is not pinned)."""
    vs = list_vintages(root)
    return vs[-1].vintage if vs else None


@lru_cache(maxsize=16)
def _load_cached(path: str, sha: str) -> tuple[tuple[RentGrowthRow, ...], Mapping[Any, Any]]:
    try:
        data = Path(path).read_bytes()
    except OSError as e:  # missing, locked or unreadable: named as a vintage error, never a raw OSError (2026-11-25)
        raise RentIndexError(f"vintage file {path} cannot be read: {type(e).__name__}") from None
    if _sha(data) != sha:
        raise RentIndexError(f"vintage file {path} changed on disk (sha mismatch)")
    rows = parse_canonical(data)
    return rows, _series_index(rows)


def load_vintage(root: str | os.PathLike[str] | None, vintage: str | None = None) -> RentIndexVintage | None:
    """The pinned vintage, or the latest when ``vintage`` is None.  ``None`` when nothing is on file.

    A pinned label that is not on file is an error, not a silent fallback: the batch would otherwise use other data."""
    label = vintage if vintage is not None else latest_vintage(root)
    if label is None:
        return None
    check_label(label)
    meta = load_meta(root, label)
    if meta is None:
        raise RentIndexError(f"rent index vintage {label} is not on file")
    rows, index = _load_cached(str(_csv_path(root, label)), meta.sha256)
    return RentIndexVintage(meta=meta, rows=rows, index=index)


# ---------------------------------------------------------------- growth factor


@dataclass(frozen=True)
class GrowthStep:
    """One period of the growth chain (2026-11-25, workbook: MLA growth shown step by step).  ``kind`` is ``actual`` for an
    uploaded quarter (``rate`` its quarterly growth) or ``extension`` for a quarter past the series end (``rate`` the
    library year-1 rate).  ``start`` and ``end_excl`` bound the period; ``days`` is the days of the window inside it.  The
    factor the period contributes is ``(1 + rate) ** fraction`` with ``fraction = days / period_days``, where
    ``period_days`` is the quarter's days for an actual quarter and ``DAYS_PER_YEAR`` for an extension (a year rate)."""

    quarter: int
    kind: str
    rate: float
    start: date
    end_excl: date
    days: int
    period_days: float

    @property
    def fraction(self) -> float:
        return self.days / self.period_days


@dataclass(frozen=True)
class GrowthFactor:
    """The cumulative growth factor between two dates for one property type and CBSA, with its source."""

    property_type: str
    cbsa_code: str | None
    d0: date
    d1: date
    vintage: str | None
    factor: float | None
    """``round(G, 6)``, the number stored and hashed.  ``None`` when no series covers the window."""
    factor_exact: float | None
    source: str | None
    """``upload`` when a series was used; ``None`` otherwise."""
    level: str | None
    geo_code: str | None
    cut: str | None
    """Human description of the series used, e.g. ``uploaded CBSA 12060``."""
    first_quarter: int | None
    last_quarter: int | None
    """Last quarter of the series used in the product (the series' last quarter when extended)."""
    series_last_quarter: int | None
    extension_months: float
    extension_rate: float | None
    extended_quarters: int
    skipped_cuts: tuple[str, ...]
    warnings: tuple[str, ...]
    steps: tuple[GrowthStep, ...] = ()
    """The chain period by period (actual quarters, then extension quarters): the product of ``(1+rate)**fraction`` is
    ``factor_exact``.  Empty when no factor is used."""

    def hash_payload(self) -> dict[str, Any] | None:
        """What an input hash carries for this factor (3.4): the factor to 6 places, the cut, the last quarter used and
        the number of quarters extended.  The vintage label is not in it, so a new vintage changes a loan's hash only
        when its own factor or cut changes."""
        if self.factor is None:
            return None
        return {"factor": self.factor, "cut": self.cut, "last_quarter": self.last_quarter,
                "extended_quarters": self.extended_quarters}


def _q(yyyyq: int) -> str:
    return f"{yyyyq // 10}Q{yyyyq % 10}"


def growth_factor(vintage: RentIndexVintage | None, property_type: str, cbsa_code: str | None, d0: date, d1: date,
                  *, extension_rate: float | None = None,
                  max_extension_quarters: int = DEFAULT_MAX_EXTENSION_QUARTERS,
                  factor_band: tuple[float, float] = DEFAULT_FACTOR_BAND) -> GrowthFactor:
    """Cumulative growth from ``d0`` (the date of value) to ``d1`` (the analysis start) for one type and CBSA.

    Pure: ``vintage`` is already loaded.  ``extension_rate`` is the library's year-1 market rent growth, used only when
    the series ends before ``d1``; without it the series cannot reach the window.  Never raises for missing data: the
    result carries ``factor=None`` and a warning, and the caller falls back.  Raises ``ValueError`` only for ``d1 < d0``
    or an unknown property type.
    """
    ptype = PropertyType(property_type).value
    if d1 < d0:
        raise ValueError(f"d1 {d1} is before d0 {d0}")
    vlabel = vintage.meta.vintage if vintage is not None else None
    base = dict(property_type=ptype, cbsa_code=cbsa_code, d0=d0, d1=d1, vintage=vlabel)
    if d1 == d0:
        return GrowthFactor(**base, factor=1.0, factor_exact=1.0, source=None, level=None, geo_code=None,
                            cut="no time elapsed", first_quarter=None, last_quarter=None, series_last_quarter=None,
                            extension_months=0.0, extension_rate=None, extended_quarters=0, skipped_cuts=(),
                            warnings=())  # fmt: skip
    warnings: list[str] = []
    if vintage is None:
        warnings.append("no rent index vintage on file; the appraisal market rent is not used")
        return _none(base, (), warnings)
    if not cbsa_code:
        warnings.append("the property has no CBSA, so no uploaded series covers it; the appraisal market rent is not "
                        "used")
        return _none(base, (), warnings)
    q0, q_in = quarter_of(d0), quarter_of(d1 - ONE_DAY)
    desc = f"uploaded CBSA {cbsa_code}"
    series = vintage.index.get((ptype, cbsa_code))
    if not series:
        warnings.append(f"no uploaded rent growth series covers {ptype} in CBSA {cbsa_code}; the appraisal market rent "
                        "is not used")
        return _none(base, (), warnings)
    last = max(series)
    # a series that ends before the date-of-value quarter covers none of the window: the whole window is extension
    # from d0 at the library's year-1 rate (2026-11-25 review; it was treated as a gap)
    missing = [q for q in quarters_between(q0, last) if q not in series] if last >= q0 else []
    if missing:
        warnings.append(f"{desc} is not usable: {len(missing)} quarter(s) missing from {_q(missing[0])} (the window "
                        f"starts {_q(q0)}, the series ends {_q(last)}); the appraisal market rent is not used")
        return _none(base, (desc,), warnings)
    ext_rate = None
    if last < q_in:
        if extension_rate is None:
            warnings.append(f"{desc} ends {_q(last)} before the analysis start and no extension rate was given; the "
                            "appraisal market rent is not used")
            return _none(base, (desc,), warnings)
        ext_rate = extension_rate
    return _used(base, desc, series, last, q0, q_in, d0, d1, ext_rate, max_extension_quarters, factor_band, warnings)


def _none(base: dict[str, Any], skipped: tuple[str, ...], warnings: list[str]) -> GrowthFactor:
    return GrowthFactor(**base, factor=None, factor_exact=None, source=None, level=None, geo_code=None, cut=None,
                        first_quarter=None, last_quarter=None, series_last_quarter=None, extension_months=0.0,
                        extension_rate=None, extended_quarters=0, skipped_cuts=skipped,
                        warnings=tuple(warnings))  # fmt: skip


def _used(base, desc, series, last, q0, q_in, d0, d1, ext_rate, max_ext_q, band, warnings) -> GrowthFactor:
    last_in_product = min(q_in, last)
    g = 1.0
    for q in quarters_between(q0, last_in_product):
        first, last_day = quarter_bounds(q)
        excl = last_day + ONE_DAY
        days = (excl - first).days
        inside = (min(d1, excl) - max(d0, first)).days  # > 0 for every quarter in the product
        g *= (1.0 + series[q]) ** (inside / days)
    ext_months, ext_q = 0.0, 0
    if last < q_in:
        end_excl = quarter_bounds(last)[1] + ONE_DAY
        ext_start = max(d0, end_excl)  # the window starts after the series end only when the series ends before d0
        ext_days = (d1 - ext_start).days
        ext_months = ext_days * 12 / DAYS_PER_YEAR
        ext_q = len(quarters_between(max(quarter_add(last, 1), q0), q_in))
        g *= (1.0 + ext_rate) ** (ext_days / DAYS_PER_YEAR)
    steps = []
    for q in quarters_between(q0, last_in_product):
        first, last_day = quarter_bounds(q)
        excl = last_day + ONE_DAY
        steps.append(GrowthStep(q, "actual", series[q], first, excl, (min(d1, excl) - max(d0, first)).days,
                                float((excl - first).days)))
    if last < q_in:
        for q in quarters_between(max(quarter_add(last, 1), q0), q_in):
            first, last_day = quarter_bounds(q)
            excl = last_day + ONE_DAY
            days = (min(d1, excl) - max(d0, first)).days
            steps.append(GrowthStep(q, "extension", ext_rate, first, excl, days, DAYS_PER_YEAR))
    w = list(warnings)
    if ext_q > max_ext_q:
        w.append(f"the series ends {_q(last)}: {ext_q} quarter(s) extended at the library's year-1 rent growth "
                 f"(limit {max_ext_q})")
    lo, hi = band
    factor = round(g, 6)
    if not lo <= factor <= hi:
        w.append(f"growth factor {factor} is outside the band {lo} to {hi}: used anyway")
    return GrowthFactor(**base, factor=factor, factor_exact=g, source=UPLOAD_SOURCE, level=GEO_CBSA,
                        geo_code=base["cbsa_code"], cut=desc, first_quarter=q0, last_quarter=last_in_product,
                        series_last_quarter=last, extension_months=ext_months, extension_rate=ext_rate,
                        extended_quarters=ext_q, skipped_cuts=(), warnings=tuple(w), steps=tuple(steps))  # fmt: skip


__all__ = [
    "CANONICAL_COLUMNS", "DEFAULT_FACTOR_BAND", "DEFAULT_MAX_EXTENSION_QUARTERS", "GEO_CBSA", "GrowthFactor",
    "REFUSE_ABS_GROWTH", "RentGrowthRow", "RentIndexConflict", "RentIndexError", "RentIndexVintage", "UPLOAD_SOURCE",
    "VintageMeta", "WARN_ABS_GROWTH", "canonical_bytes", "canonical_sha", "growth_factor", "latest_vintage",
    "list_vintages", "load_meta", "load_vintage", "parse_canonical", "store", "vintage_dir",
]
