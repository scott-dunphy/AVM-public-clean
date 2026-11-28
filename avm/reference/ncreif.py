"""NCREIF series (C.7) loading and cut resolution (B.10).

The series file ``reference/ncreif/ncreif_series.csv`` is licensed data: it is
git-ignored, built by a licensed user from their own export
(``scripts/build_ncreif_series.py``) and never committed (H.1, H.2 #1).  When
it is absent the index approach drops cleanly: ``resolve_series`` returns no
series and a V-IN-30 flag scoped to ``index``.

Strings follow the transitioned NPI (official from 2026Q1): full-name
property types (``NCREIF_PROPERTY_TYPES``), subtypes ``"<Type>: <Name>"``.
Classic single-letter codes are rejected on load.  The all-property national
cut uses the sentinel ``ALL_PROPERTY_TYPE`` (C.7 names no string for it).

Series resolution (B.10): the first cut, down the chain::

    0 subtype x CBSAorDiv   1 type x CBSAorDiv   2 subtype x Division
    3 type x Division       4 type x Region      5 subtype national
    6 type national         7 all-property national

that has a row for every quarter in ``[q0, min(q1, last_published)]`` with
``prop_count >= min_prop_count``.  If no cut meets the count, the first
complete cut is used with V-IN-32.  If no cut is complete: V-IN-30.
``level_rank`` is the position in this chain (subtype levels are skipped
when there is no subtype; geography levels when the code is unknown).
For each geography level the 2020-Census crosswalk is tried before 2010.
``fallbacks`` = the next two complete cuts below the chosen one (B.13).
A more specific cut that has some but not all of the needed quarters (e.g. a
quarter left out of the build as invalid) is never skipped silently: it is
listed in ``IndexSeries.skipped_cuts`` and flagged by V-IN-32.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Protocol, Sequence

from avm.contracts import (
    NCREIF_PROPERTY_TYPES,
    CbsaVintage,
    Config,
    GeoLevel,
    IndexConfig,
    IndexSeries,
    NcreifCut,
    NcreifRow,
    Provenance,
    Severity,
    SourceType,
    ValidationFlag,
    Approach,
    quarter_bounds,
    quarter_of,
    quarters_between,
)
from avm.reference._io import read_csv_rows, reference_dir
from avm.reference.geo import Geo, default_geo

NCREIF_SOURCE_FILE = "reference/ncreif/ncreif_series.csv"
SERIES_RELPATH = Path("ncreif") / "ncreif_series.csv"
ALL_PROPERTY_TYPE = "All Property"
"""Sentinel ``property_type`` for the all-property national cut (not an NPI type string)."""
NATIONAL_CODE = "US"
TOTAL_RETURN_TOL = 1e-6
N_FALLBACKS = 2


_VINTAGE_ORDER = (CbsaVintage.V2020, CbsaVintage.V2010)


class ModuleLike(Protocol):
    """The part of ``PropertyTypeModule`` this module needs."""

    ncreif_type: str
    ncreif_subtype: str | None


class NcreifSeriesMissing(LookupError):
    """V-IN-30: no cut covers every quarter (or the series file is absent)."""

    def __init__(self, flag: ValidationFlag):
        self.flag = flag
        super().__init__(flag.message)


@dataclass(frozen=True)
class SeriesResolution:
    """Resolved series (``None`` when the index approach drops) and its flags."""

    series: IndexSeries | None
    flags: tuple[ValidationFlag, ...] = ()


def vintage_quarter(vintage: str) -> int:
    """``'2026Q3'`` -> ``20263``."""
    y, q = vintage.split("Q")
    return int(y) * 10 + int(q)


def _as_quarter(q: int | date) -> int:
    return quarter_of(q) if isinstance(q, date) else int(q)


def validate_row(row: NcreifRow, tol: float = TOTAL_RETURN_TOL) -> None:
    """Exact NPI strings, subtype prefix, and ``total = income + capital`` (C.7)."""
    allowed = NCREIF_PROPERTY_TYPES + (ALL_PROPERTY_TYPE,)
    if row.property_type not in allowed:
        raise ValueError(
            f"property_type {row.property_type!r} is not an NPI type string {allowed} (Classic codes are retired)"
        )
    if row.property_subtype is not None and not row.property_subtype.startswith(f"{row.property_type}: "):
        raise ValueError(f"property_subtype {row.property_subtype!r} must start with '{row.property_type}: '")
    if abs(row.total_return - (row.income_return + row.capital_return)) > tol:
        raise ValueError(
            f"total_return {row.total_return} != income {row.income_return} + capital {row.capital_return}"
        )
    if row.geo_level is GeoLevel.NATIONAL and row.geo_code != NATIONAL_CODE:
        raise ValueError(f"national rows must have geo_code {NATIONAL_CODE!r}")


def series_row_from_sums(
    *,
    vintage: str,
    yyyyq: int,
    property_type: str,
    property_subtype: str | None,
    geo_level: str,
    geo_code: str,
    cbsa_vintage: str,
    noi: float,
    mv: float,
    mv_lag1: float,
    capex: float,
    psales: float,
    denom: float,
    prop_count: int,
    mvi_mv: float | None = None,
    mvi_mv_lag1: float | None = None,
    mvi_psales: float | None = None,
) -> NcreifRow:
    """One ``ncreif_series.csv`` row from export aggregates, by the C.7 formulas.

    ``mvi_*`` (optional) are ``SUM(MV)``/``SUM(MVLag1)``/``SUM(PSales)`` over the
    ``MVIFLAG = 1`` subset: ``mvi = (MV - MVLag1 + PSales) / MVLag1`` (NCREIF MVI).
    """
    mvi = None
    if mvi_mv is not None and mvi_mv_lag1 is not None:
        mvi = (mvi_mv - mvi_mv_lag1 + (mvi_psales or 0.0)) / mvi_mv_lag1
    income = noi / denom
    capital = (mv - mv_lag1 - capex + psales) / denom
    row = NcreifRow(
        vintage=vintage,
        yyyyq=yyyyq,
        property_type=property_type,
        property_subtype=property_subtype or None,
        geo_level=geo_level,
        geo_code=geo_code,
        cbsa_vintage=cbsa_vintage,
        income_return=income,
        capital_return=capital,
        price_change=(mv - mv_lag1 + psales) / denom,
        total_return=income + capital,
        cap_rate=noi / (mv + psales) * 4.0,
        prop_count=prop_count,
        mvi=mvi,
    )
    validate_row(row)
    return row


_Key = tuple[str, str, str | None, GeoLevel, str, CbsaVintage]


class NcreifStore:
    """All rows of ``ncreif_series.csv``, indexed by cut."""

    def __init__(self, rows: Iterable[NcreifRow], source_file: str = NCREIF_SOURCE_FILE) -> None:
        self.source_file = source_file
        self._cuts: dict[_Key, dict[int, NcreifRow]] = {}
        for r in rows:
            validate_row(r)
            key = (r.vintage, r.property_type, r.property_subtype, r.geo_level, r.geo_code, r.cbsa_vintage)
            qs = self._cuts.setdefault(key, {})
            if r.yyyyq in qs:
                raise ValueError(f"duplicate NCREIF row {key} {r.yyyyq}")
            qs[r.yyyyq] = r

    @classmethod
    def load(cls, path: str | os.PathLike[str], source_file: str = NCREIF_SOURCE_FILE) -> "NcreifStore":
        rows = []
        for n, raw in read_csv_rows(path):
            try:
                rows.append(NcreifRow.model_validate(raw))
            except ValueError as e:
                raise ValueError(f"{path} row {n}: {e}") from e
        try:
            return cls(rows, source_file)
        except ValueError as e:
            raise ValueError(f"{path}: {e}") from e

    @classmethod
    def try_load(cls, path: str | os.PathLike[str]) -> "NcreifStore | None":
        """``None`` when the (git-ignored, licensed) file is absent."""
        return cls.load(path) if Path(path).exists() else None

    def vintages(self) -> tuple[str, ...]:
        return tuple(sorted({k[0] for k in self._cuts}))

    def cut_rows(
        self,
        vintage: str,
        property_type: str,
        subtype: str | None,
        geo_level: GeoLevel,
        geo_code: str,
        cbsa_vintage: CbsaVintage,
    ) -> dict[int, NcreifRow]:
        return self._cuts.get((vintage, property_type, subtype, geo_level, geo_code, cbsa_vintage), {})


@lru_cache(maxsize=8)
def _default_store(root: str) -> NcreifStore | None:
    return NcreifStore.try_load(Path(root) / SERIES_RELPATH)


def default_store(root: str | os.PathLike[str] | None = None) -> NcreifStore | None:
    """Store from ``{data_root}/reference/ncreif/ncreif_series.csv``; ``None`` if absent."""
    return _default_store(str(reference_dir(root)))


def clear_store_cache() -> None:
    """Forget the cached series file, so the next ``default_store`` call reads it again (after an upload is saved).

    Only ``default_store`` (and ``series_for`` without a ``store``, the contract entry point) uses this cache, in a
    long-running process such as the web app.  Batch valuations load the file fresh each run (``NcreifStore.load``
    in avm/cli/batch.py), so they see a saved upload without this (code review 2026-11-28)."""
    _default_store.cache_clear()


# ---------------------------------------------------------------- resolution


@dataclass(frozen=True)
class _Level:
    rank: int
    property_type: str
    subtype: str | None
    geo_level: GeoLevel
    codes: tuple[tuple[CbsaVintage, str], ...]  # candidate (cbsa_vintage, geo_code), preferred first

    def description(self, code: str) -> str:
        name = self.subtype if self.subtype else self.property_type
        if self.rank == 7:
            return "All property national"
        if self.geo_level is GeoLevel.NATIONAL:
            return f"{name} national"
        tag = {GeoLevel.CBSA: "CBSAorDiv", GeoLevel.DIVISION: "Division", GeoLevel.REGION: "Region"}[self.geo_level]
        return f"{name} x {tag} {code}"


def _geo_codes(cbsa_code: str | None, geo: Geo | None) -> dict[GeoLevel, tuple[tuple[CbsaVintage, str], ...]]:
    out: dict[GeoLevel, list[tuple[CbsaVintage, str]]] = {GeoLevel.CBSA: [], GeoLevel.DIVISION: [], GeoLevel.REGION: []}
    if cbsa_code:
        if geo is not None and geo.has_crosswalk(cbsa_code):
            for v in _VINTAGE_ORDER:
                x = geo.ncreif_geo(cbsa_code, v)
                if x is None:
                    continue
                out[GeoLevel.CBSA].append((v, x.ncreif_cbsa_or_div))
                out[GeoLevel.DIVISION].append((v, x.ncreif_division))
                out[GeoLevel.REGION].append((v, x.ncreif_region))
        else:  # no crosswalk: the CBSA code is its own CBSAorDiv; division/region unknown
            out[GeoLevel.CBSA] = [(v, cbsa_code) for v in _VINTAGE_ORDER]
    return {k: tuple(v) for k, v in out.items()}


def _chain(ptype: str, subtype: str | None, cbsa_code: str | None, geo: Geo | None) -> list[_Level]:
    codes = _geo_codes(cbsa_code, geo)
    nat = tuple((v, NATIONAL_CODE) for v in _VINTAGE_ORDER)
    spec = [
        (0, ptype, subtype, GeoLevel.CBSA, codes[GeoLevel.CBSA]),
        (1, ptype, None, GeoLevel.CBSA, codes[GeoLevel.CBSA]),
        (2, ptype, subtype, GeoLevel.DIVISION, codes[GeoLevel.DIVISION]),
        (3, ptype, None, GeoLevel.DIVISION, codes[GeoLevel.DIVISION]),
        (4, ptype, None, GeoLevel.REGION, codes[GeoLevel.REGION]),
        (5, ptype, subtype, GeoLevel.NATIONAL, nat),
        (6, ptype, None, GeoLevel.NATIONAL, nat),
        (7, ALL_PROPERTY_TYPE, None, GeoLevel.NATIONAL, nat),
    ]
    levels = []
    for rank, t, st, gl, cs in spec:
        if rank in (0, 2, 5) and not subtype:
            continue
        if not cs:
            continue
        levels.append(_Level(rank, t, st, gl, cs))
    return levels


def _build_series(
    vintage: str, lvl: _Level, cbsa_vintage: CbsaVintage, code: str, rows: list[NcreifRow], last_pub: int,
    source_file: str,
) -> IndexSeries:
    desc = lvl.description(code)
    return IndexSeries(
        vintage=vintage,
        cut=NcreifCut(
            property_type=lvl.property_type,
            property_subtype=lvl.subtype,
            geo_level=lvl.geo_level,
            geo_code=code,
            cbsa_vintage=cbsa_vintage,
            level_rank=lvl.rank,
            description=desc,
        ),
        quarters=tuple(r.yyyyq for r in rows),
        income_return=tuple(r.income_return for r in rows),
        capital_return=tuple(r.capital_return for r in rows),
        price_change=tuple(r.price_change for r in rows),
        cap_rate=tuple(r.cap_rate for r in rows),
        prop_count=tuple(r.prop_count for r in rows),
        last_published=last_pub,
        mvi=tuple(r.mvi for r in rows) if all(r.mvi is not None for r in rows) else None,  # type: ignore[misc]
        prov=Provenance(
            source_type=SourceType.NCREIF,
            source_file=source_file,
            resolution_level=desc,
            as_of=quarter_bounds(vintage_quarter(vintage))[1],
        ),
    )


def resolve_series(
    module: ModuleLike,
    cbsa_code: str | None,
    q0: int | date,
    q1: int | date,
    vintage: str,
    cfg: IndexConfig | Config | None = None,
    *,
    store: NcreifStore | None,
    geo: Geo | None = None,
    subtype: str | None = None,
    loan_id: str | None = None,
) -> SeriesResolution:
    """Resolve the cut and return the series with its flags (never raises on missing data).

    ``q0``/``q1``: origination and as-of quarters (``yyyyq`` or dates).
    ``subtype``: NPI subtype string of the property, overriding the module's
    (e.g. ``'Office: Central Business District'``); ignored unless it belongs
    to the module's NPI type.
    Flags: V-IN-30 fail (index), V-IN-31 warn (lag), V-IN-32 warn (national or thin cut).
    """
    icfg = cfg.index if isinstance(cfg, Config) else (cfg or IndexConfig())
    ptype = module.ncreif_type
    st = module.ncreif_subtype
    if subtype and subtype.startswith(f"{ptype}: "):
        st = subtype
    qa, qb = _as_quarter(q0), _as_quarter(q1)

    def flag(code: str, severity: Severity, msg: str, source_file: str, **kw: float) -> ValidationFlag:
        return ValidationFlag(
            rule_code=code,
            severity=severity,
            message=msg,
            field="ncreif",
            source_file=source_file,
            loan_id=loan_id,
            approach=Approach.INDEX,
            **kw,
        )

    def v30(msg: str) -> SeriesResolution:
        return SeriesResolution(None, (flag("V-IN-30", Severity.FAIL, msg, NCREIF_SOURCE_FILE),))

    if store is None:
        return v30("NCREIF series file not available (licensed data, built locally); index approach dropped")
    if vintage not in store.vintages():
        return v30(f"NCREIF vintage {vintage} not in ncreif_series.csv")
    last_pub = vintage_quarter(vintage)
    q_end = min(qb, last_pub)
    if qa > q_end:
        return v30(f"origination quarter {qa} is after the last published quarter {last_pub}")
    needed = quarters_between(qa, q_end)

    complete: list[tuple[_Level, CbsaVintage, str, list[NcreifRow]]] = []
    partial: list[tuple[int, str]] = []  # (position in chain, "cut: missing quarters") for cuts with some but not all quarters
    for pos, lvl in enumerate(_chain(ptype, st, cbsa_code, geo)):
        for cv, code in lvl.codes:
            got = store.cut_rows(vintage, lvl.property_type, lvl.subtype, lvl.geo_level, code, cv)
            if all(q in got for q in needed):
                complete.append((lvl, cv, code, [got[q] for q in needed], pos))  # type: ignore[arg-type]
                break  # first CBSA vintage with complete data wins for this level
            if got and any(q in got for q in needed):
                partial.append((pos, f"{lvl.description(code)}: missing {[q for q in needed if q not in got]}"))
    if not complete:
        return v30(f"NCREIF series missing for a quarter in {qa}..{q_end} at every fallback level ({ptype})")

    def thick(c) -> bool:
        return all(r.prop_count >= icfg.min_prop_count for r in c[3])

    idx = next((i for i, c in enumerate(complete) if thick(c)), 0)
    lvl, cv, code, rows, chosen_pos = complete[idx]  # type: ignore[misc]
    skipped = tuple(m for pos, m in partial if pos < chosen_pos)
    flags: list[ValidationFlag] = []
    main = _build_series(vintage, lvl, cv, code, rows, last_pub, store.source_file)
    fbs = tuple(
        _build_series(vintage, l2, cv2, c2, r2, last_pub, store.source_file)
        for l2, cv2, c2, r2, _ in complete[idx + 1 : idx + 1 + N_FALLBACKS]  # type: ignore[misc]
    )
    series = main.model_copy(update={"fallbacks": fbs, "skipped_cuts": skipped})
    series = IndexSeries.model_validate(series.model_dump())

    min_count = min(r.prop_count for r in rows)
    if lvl.geo_level is GeoLevel.NATIONAL or min_count < icfg.min_prop_count or skipped:
        why = [f"skipped incomplete cut {m}" for m in skipped]
        if lvl.geo_level is GeoLevel.NATIONAL:
            why.append("resolved at national level")
        if min_count < icfg.min_prop_count:
            why.append(f"prop_count {min_count} < {icfg.min_prop_count}")
        flags.append(
            flag(
                "V-IN-32",
                Severity.WARN,
                f"NCREIF cut {main.cut.description}: " + "; ".join(why),
                store.source_file,
                observed=float(min_count),
                threshold=float(icfg.min_prop_count),
            )
        )
    lag = len(quarters_between(last_pub, qb)) - 1 if qb > last_pub else 0
    if lag > icfg.max_lag_quarters:
        flags.append(
            flag(
                "V-IN-31",
                Severity.WARN,
                f"NCREIF last published quarter {last_pub} lags as-of quarter {qb} by {lag} quarters",
                store.source_file,
                observed=float(lag),
                threshold=float(icfg.max_lag_quarters),
            )
        )
    return SeriesResolution(series, tuple(flags))


def series_for(
    module: ModuleLike,
    cbsa_code: str | None,
    q0: int | date,
    q1: int | date,
    vintage: str,
    cfg: IndexConfig | Config | None = None,
    *,
    store: NcreifStore | None = None,
    geo: Geo | None = None,
    subtype: str | None = None,
) -> IndexSeries:
    """Contract entry point (G, WP4): ``ncreif.series_for(module, cbsa_code, q0, q1, vintage, cfg) -> IndexSeries``.

    ``store`` and ``geo`` default to the data-root files.  Raises
    ``NcreifSeriesMissing`` (carrying the V-IN-30 flag) when no series resolves.
    """
    if store is None:
        store = default_store()
    if geo is None:
        geo = default_geo()
    res = resolve_series(module, cbsa_code, q0, q1, vintage, cfg, store=store, geo=geo, subtype=subtype)
    if res.series is None:
        raise NcreifSeriesMissing(res.flags[0])
    return res.series


__all__ = [
    "ALL_PROPERTY_TYPE",
    "NCREIF_SOURCE_FILE",
    "NcreifSeriesMissing",
    "NcreifStore",
    "SeriesResolution",
    "clear_store_cache",
    "default_store",
    "resolve_series",
    "series_for",
    "series_row_from_sums",
    "validate_row",
    "vintage_quarter",
]
