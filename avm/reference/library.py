"""Assumption library (C.8): load, resolve field by field, position by quality (B.14).

Resolution (C.8), most specific wins, field by field::

    type+CBSA+unit_type+quality -> type+CBSA+unit_type -> type+CBSA -> type+state -> type -> house

Implemented as: a row is a *candidate* when every non-blank key column
matches the property (``property_type``, ``cbsa_code``, ``state``,
``subtype``, ``unit_type``, ``quality`` = rounded quality score) and its
``as_of`` is not after ``assumptions_as_of``.  Candidates rank by geography
(CBSA < state < type < house), then unit-type-specific before blank, then
quality-specific before blank, then subtype-specific before blank.  The best
rank wins; duplicates within it are broken by the latest ``as_of``, then the
later row.  A schedule field (``year_index``) is taken whole from one rank
(years are never mixed across levels); missing middle years hold the
previous year's value.

``resolution_level`` is the geography of the winning row: ``type+cbsa``,
``type+state``, ``type`` or ``house``, with ``+quality`` appended when a
quality-specific row won (unit-type specificity is shown by
``ResolvedAssumption.unit_type`` and the locator).

Quality positioning (B.14): ``quality_score`` 5 -> favorable end, 3 -> base,
1 -> unfavorable end, linear between; ``direction`` says which end is
favorable.  Quality-specific rows are used at ``base`` (no positioning).

Market rent: unit kernels (multifamily, self storage, seniors) take it only from
unit-type-specific rows.  Commercial (leased) kernels do not need a unit type
(2026-11-24/25, user): ranked by geography first like every other field, so the
sector's row for the market (blank unit type or subtype allowed) beats the
sector's row nationally; within one geography a unit-type row beats a blank one,
and a subtype row beats a blank one.  House-wide rows are never used.
It is *not* checked for V-IN-33 here: it has its own precedence chain
(``market_rent``), so a missing library row is a fallback, not a failure.
Monthly market-rent units (``usd_unit_month``, ``usd_kw_month``) are
annualised (x12) and recorded as ``usd_unit_year`` / ``usd_kw_year``
(``UnitTypeAssumptions.market_rent`` is always per quantity per year).
Catalog bounds stay in the row unit: unit-kernel market rents are bounded per
unit per month, leased kernels per SF per year (``FieldCatalogEntry.bounds_for``);
the V-IN-37 bounds check runs on the row-unit value before annualising.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field as dc_field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Protocol, Sequence

from avm.contracts.enums import UNIT_KERNEL_TYPES
from avm.contracts import (
    MONTHLY_TO_ANNUAL_UNIT,
    Assumptions,
    AssumptionRow,
    Direction,
    FieldCatalog,
    FieldCatalogEntry,
    GrowthSchedule,
    MarketRentEntry,
    MarketRentSource,
    PropertyFacts,
    Provenance,
    ResolvedAssumption,
    Severity,
    Sourced,
    SourceType,
    UnitTypeAssumptions,
    ValidationFlag,
    months_between,
)
from avm.reference._io import read_csv_rows, read_yaml, reference_dir

LIBRARY_SOURCE_FILE = "reference/assumptions/assumptions.csv"
"""``Provenance.source_file`` of library values (relative to the data root, C.11)."""

ASSUMPTIONS_RELPATH = Path("assumptions") / "assumptions.csv"
CATALOG_RELPATH = Path("assumptions") / "field_catalog.yaml"

LEVEL_CBSA = "type+cbsa"
LEVEL_STATE = "type+state"
LEVEL_TYPE = "type"
LEVEL_HOUSE = "house"
QUALITY_SUFFIX = "+quality"
_GEO_LEVELS = (LEVEL_CBSA, LEVEL_STATE, LEVEL_TYPE, LEVEL_HOUSE)

MARKET_RENT = "market_rent"
PLACEHOLDER_SENSITIVE = frozenset({"discount_rate", "going_in_cap_rate", "exit_cap_rate", "exit_cap_spread", MARKET_RENT})
"""Fields where ``source_quality = 1`` raises V-IN-34 (D.1)."""

STALE_MONTHS = 12.0

_MONTHLY_TO_ANNUAL = MONTHLY_TO_ANNUAL_UNIT

_RESERVED_ASSUMPTION_ATTRS = {"unit_types", "extra", "resolved"}
ASSUMPTION_ATTRS: tuple[str, ...] = tuple(k for k in Assumptions.model_fields if k not in _RESERVED_ASSUMPTION_ATTRS)
UNIT_TYPE_ATTRS: tuple[str, ...] = tuple(k for k in UnitTypeAssumptions.model_fields if k != "unit_type")
ALWAYS_REQUIRED: frozenset[str] = frozenset(
    k for k, f in Assumptions.model_fields.items() if f.is_required()
)
"""Fields the ``Assumptions`` contract cannot be built without."""


class ModuleLike(Protocol):
    """The part of ``PropertyTypeModule`` the library needs."""

    unit_types: tuple[str, ...]
    required_fields: tuple[str, ...]


class AssumptionResolutionError(ValueError):
    """A fail rule fired while resolving (V-IN-33, V-IN-37). ``flags`` carries the rows."""

    def __init__(self, flags: Sequence[ValidationFlag]):
        self.flags = tuple(flags)
        super().__init__("; ".join(f"{f.rule_code} {f.field}: {f.message}" for f in self.flags))


@dataclass(frozen=True)
class LibraryResolution:
    """``Assumptions`` plus the input flags raised while resolving (V-IN-34, V-IN-37)."""

    assumptions: Assumptions
    flags: tuple[ValidationFlag, ...] = ()


@dataclass(frozen=True)
class MarketRentResult:
    """Outcome of the C.8 market-rent precedence for one unit type."""

    value: Sourced[float]
    step: MarketRentSource  # override | library | appraisal_grown | rent_roll_market | recent_in_place | all_in_place
    flags: tuple[ValidationFlag, ...] = ()


# ---------------------------------------------------------------- positioning


def position(
    low: float | None,
    base: float,
    high: float | None,
    quality_score: float,
    direction: Direction | str,
) -> float:
    """Quality positioning (B.14).

    5 -> favorable end, 3 -> base, 1 -> unfavorable end, linear between.
    ``higher_better``: favorable = ``high``; ``lower_better``: favorable =
    ``low``; ``none`` -> base.  A missing end returns ``base``.
    """
    d = Direction(direction)
    q = float(quality_score)
    if d is Direction.NONE or q == 3.0:
        return base
    fav, unf = (high, low) if d is Direction.HIGHER_BETTER else (low, high)
    end, t = (fav, (q - 3.0) / 2.0) if q > 3.0 else (unf, (3.0 - q) / 2.0)
    if end is None:
        return base
    return base + t * (end - base)


def quality_bucket(quality_score: float) -> int:
    """Integer quality used to match quality-specific rows (half rounds up)."""
    return int(math.floor(float(quality_score) + 0.5))


# ---------------------------------------------------------------- library


@dataclass(frozen=True)
class _Pick:
    rowno: int
    row: AssumptionRow
    level: str


class AssumptionLibrary:
    """Rows of ``assumptions.csv`` (with spreadsheet row numbers) and the field catalog."""

    def __init__(
        self,
        rows: Iterable[tuple[int, AssumptionRow]],
        catalog: FieldCatalog,
        source_file: str = LIBRARY_SOURCE_FILE,
    ) -> None:
        self.rows: tuple[tuple[int, AssumptionRow], ...] = tuple(rows)
        self.catalog = catalog
        self.source_file = source_file
        unknown = sorted({r.field for _, r in self.rows if r.field not in catalog.fields})
        if unknown:
            raise ValueError(f"assumptions.csv fields not in field_catalog.yaml: {unknown}")
        for n, r in self.rows:
            if r.low is not None and r.low > r.base or r.high is not None and r.high < r.base:
                raise ValueError(f"assumptions.csv row {n}: need low <= base <= high")
        self._by_field: dict[str, list[tuple[int, AssumptionRow]]] = {}
        for n, r in self.rows:
            self._by_field.setdefault(r.field, []).append((n, r))

    @classmethod
    def load(
        cls,
        assumptions_csv: str | os.PathLike[str],
        field_catalog_yaml: str | os.PathLike[str],
        source_file: str = LIBRARY_SOURCE_FILE,
    ) -> "AssumptionLibrary":
        """Read ``assumptions.csv`` and ``field_catalog.yaml``."""
        catalog = load_catalog(field_catalog_yaml)
        rows = []
        for n, raw in read_csv_rows(assumptions_csv):
            try:
                rows.append((n, AssumptionRow.model_validate(raw)))
            except ValueError as e:
                raise ValueError(f"{assumptions_csv} row {n}: {e}") from e
        return cls(rows, catalog, source_file)

    @property
    def locator_file(self) -> str:
        return Path(self.source_file).name

    # ------------------------------------------------------------ matching
    def _rank(
        self, row: AssumptionRow, prop: PropertyFacts, unit_type: str | None, qint: int, cutoff: date | None
    ) -> tuple[int, int, int, int] | None:
        if cutoff is not None and row.as_of > cutoff:
            return None
        if row.property_type is not None and row.property_type != prop.property_type:
            return None
        if row.cbsa_code is not None and row.cbsa_code != prop.cbsa_code:
            return None
        if row.state is not None and (prop.state is None or row.state != prop.state.strip().upper()):
            return None
        if row.subtype is not None and row.subtype != prop.subtype:
            return None
        if row.quality is not None and row.quality != qint:
            return None
        if row.unit_type is not None and row.unit_type != unit_type:
            return None
        if row.property_type is None:
            geo = 3
        elif row.cbsa_code is not None:
            geo = 0
        elif row.state is not None:
            geo = 1
        else:
            geo = 2
        return (geo, 0 if row.unit_type else 1, 0 if row.quality else 1, 0 if row.subtype else 1)

    def _best_group(
        self,
        field: str,
        prop: PropertyFacts,
        unit_type: str | None,
        cutoff: date | None,
        require_unit_type: bool = False,
        skip_units: frozenset[str] = frozenset(),
        sector_only: bool = False,
    ) -> list[tuple[int, AssumptionRow, tuple[int, int, int, int]]]:
        qint = quality_bucket(prop.quality_score)
        cands = []
        for n, r in self._by_field.get(field, ()):
            if require_unit_type and r.unit_type is None:
                continue
            if sector_only and r.property_type is None:  # house-wide rows are not the sector's
                continue
            if r.unit.value in skip_units:  # a rate for the other quantity basis (data center SF / kW)
                continue
            k = self._rank(r, prop, unit_type, qint, cutoff)
            if k is not None:
                cands.append((n, r, k))
        if not cands:
            return []
        best = min(k for _, _, k in cands)
        return [c for c in cands if c[2] == best]

    @staticmethod
    def _level(rank: tuple[int, int, int, int]) -> str:
        lvl = _GEO_LEVELS[rank[0]]
        return lvl + QUALITY_SUFFIX if rank[2] == 0 else lvl

    def pick(
        self,
        field: str,
        prop: PropertyFacts,
        unit_type: str | None = None,
        cutoff: date | None = None,
        require_unit_type: bool = False,
        skip_units: frozenset[str] = frozenset(),
        sector_only: bool = False,
    ) -> dict[int, _Pick]:
        """Winning row per year index (``{1: pick}`` for scalar fields); empty if none."""
        group = self._best_group(field, prop, unit_type, cutoff, require_unit_type, skip_units, sector_only)
        if not group:
            return {}
        level = self._level(group[0][2])
        by_year: dict[int, tuple[int, AssumptionRow]] = {}
        for n, r, _ in group:
            y = r.year_index or 1
            cur = by_year.get(y)
            if cur is None or (r.as_of, n) > (cur[1].as_of, cur[0]):
                by_year[y] = (n, r)
        return {y: _Pick(n, r, level) for y, (n, r) in sorted(by_year.items())}


def load_catalog(path: str | os.PathLike[str]) -> FieldCatalog:
    """Read ``field_catalog.yaml`` (C.8a)."""
    data = read_yaml(path) or {}
    return FieldCatalog.from_yaml_dict(data)


@lru_cache(maxsize=8)
def _default_library(root: str) -> AssumptionLibrary:
    r = Path(root)
    return AssumptionLibrary.load(r / ASSUMPTIONS_RELPATH, r / CATALOG_RELPATH)


def default_library(root: str | os.PathLike[str] | None = None) -> AssumptionLibrary:
    """Library from ``{data_root}/reference/assumptions`` (cached per root)."""
    return _default_library(str(reference_dir(root)))


# ---------------------------------------------------------------- resolver

KW_RATE_UNITS = frozenset({"usd_kw", "usd_kw_month", "usd_kw_year"})
SF_RATE_UNITS = frozenset({"usd_psf", "usd_psf_year", "usd_psf_month"})


def _applies(entry: FieldCatalogEntry, prop: PropertyFacts) -> bool:
    return "all" in entry.applies_to or prop.property_type.value in entry.applies_to


class _Resolver:
    def __init__(
        self,
        lib: AssumptionLibrary,
        prop: PropertyFacts,
        as_of: date,
        cutoff: date | None,
        stale_months: float,
    ) -> None:
        self.lib, self.prop, self.as_of, self.cutoff, self.stale_months = lib, prop, as_of, cutoff, stale_months
        self.skip_units: frozenset[str] = frozenset()
        self.rent_by_unit_type = True  # market rent only from unit-type rows (unit kernels); False for leased kernels
        self.resolved: list[ResolvedAssumption] = []
        self.flags: list[ValidationFlag] = []
        self._flagged: set[str] = set()

    def _flag_quality(self, path: str, field: str, row: AssumptionRow, rowno: int) -> None:
        if path in self._flagged:
            return
        reasons = []
        age = months_between(row.as_of, self.as_of)
        if age > self.stale_months:
            reasons.append(f"library as_of {row.as_of.isoformat()} is {age:.1f} months old")
        if row.source_quality == 1 and field in PLACEHOLDER_SENSITIVE:
            reasons.append("placeholder value (source_quality 1)")
        if reasons:
            self._flagged.add(path)
            self.flags.append(
                ValidationFlag(
                    rule_code="V-IN-34",
                    severity=Severity.WARN,
                    message="; ".join(reasons),
                    field=path,
                    observed=round(age, 6),
                    threshold=self.stale_months,
                    source_file=self.lib.source_file,
                    locator=f"{self.lib.locator_file} row {rowno}",
                )
            )

    def _flag_bounds(self, path: str, entry: FieldCatalogEntry, value: float, unit: str, rowno: int) -> None:
        """V-IN-37 fail on the positioned value in the row's own unit (monthly market rent before x12)."""
        bounds = entry.bounds_for(unit)
        if bounds is None:
            return
        lo, hi = bounds
        if not lo <= value <= hi:
            self.flags.append(
                ValidationFlag(
                    rule_code="V-IN-37",
                    severity=Severity.FAIL,
                    message=f"resolved value {value} {unit} outside catalog bounds [{lo}, {hi}]",
                    field=path,
                    observed=value,
                    threshold=lo if value < lo else hi,
                    source_file=self.lib.source_file,
                    locator=f"{self.lib.locator_file} row {rowno}",
                )
            )

    def sourced(self, field: str, unit_type: str | None, path: str) -> list[Sourced[float]] | None:
        """Resolve one field (all years); record ``resolved`` and flags. ``None`` if absent."""
        entry = self.lib.catalog.fields[field]
        if field == MARKET_RENT and not self.rent_by_unit_type:
            # commercial (2026-11-24/25, user): geography first -- the sector's row for this market (any unit type,
            # any subtype) beats the sector's row nationally, so strip retail in Sacramento with no strip row there
            # uses retail for Sacramento; within one geography a unit-type row beats a blank one.  A house-wide row
            # (no property type) is never used for market rent.
            picks = self.lib.pick(field, self.prop, unit_type, self.cutoff, skip_units=self.skip_units, sector_only=True)
        else:
            picks = self.lib.pick(
                field, self.prop, unit_type, self.cutoff, require_unit_type=(field == MARKET_RENT),
                skip_units=self.skip_units,
            )
        if not picks:
            return None
        out: list[Sourced[float]] = []
        prev: Sourced[float] | None = None
        last_year = max(picks)
        for y in range(1, last_year + 1):
            p = picks.get(y)
            if p is None:  # gap in a schedule: hold the previous year
                if prev is None:
                    raise ValueError(f"{field}: schedule must start at year_index 1 at level {next(iter(picks.values())).level}")
                out.append(prev)
                continue
            row = p.row
            quality_row = row.quality is not None
            positioned = row.base if quality_row else position(
                row.low, row.base, row.high, self.prop.quality_score, entry.direction
            )
            self._flag_bounds(path, entry, positioned, row.unit.value, p.rowno)
            self._flag_quality(path, field, row, p.rowno)
            unit = row.unit.value
            scale = 1.0
            if field == MARKET_RENT and unit in _MONTHLY_TO_ANNUAL:
                unit, scale = _MONTHLY_TO_ANNUAL[unit], 12.0

            def sc(x: float | None) -> float | None:
                return None if x is None else x * scale

            locator = f"{self.lib.locator_file} row {p.rowno}"
            prov = Provenance(
                source_type=SourceType.LIBRARY,
                source_file=self.lib.source_file,
                locator=locator,
                as_of=row.as_of,
                source_quality=row.source_quality,
                resolution_level=p.level,
            )
            s = Sourced[float](value=positioned * scale, unit=unit, prov=prov)
            self.resolved.append(
                ResolvedAssumption(
                    field=field,
                    unit_type=unit_type,
                    year_index=row.year_index if row.year_index is not None else (y if entry.schedule else None),
                    low=sc(row.low),
                    base=row.base * scale,
                    high=sc(row.high),
                    quality_score=self.prop.quality_score,
                    direction=entry.direction,
                    positioned=positioned * scale,
                    resolution_level=p.level,
                    source=row.source,
                    as_of=row.as_of,
                    source_quality=row.source_quality,
                    locator=locator,
                )
            )
            out.append(s)
            prev = s
        return out


def resolve_with_flags(
    property: PropertyFacts,
    module: ModuleLike,
    as_of: date,
    *,
    library: AssumptionLibrary | None = None,
    unit_types: Sequence[str] | None = None,
    assumptions_as_of: date | None = None,
    stale_months: float = STALE_MONTHS,
    quantity_basis: str = "sf",
) -> LibraryResolution:
    """Resolve every catalog field that applies to the property type.

    * ``unit_types``: leased/unit types present on the rent roll; default is
      the module's default (first) unit type only.
    * ``assumptions_as_of`` (manifest): rows with a later ``as_of`` are ignored.
    * Raises ``AssumptionResolutionError`` (V-IN-33 fail flags) when a
      required field resolves at no level.  V-IN-34 (warn) and V-IN-37 (fail,
      catalog bounds) are returned in ``flags``.
    """
    lib = library or default_library()
    cat = lib.catalog
    uts = tuple(unit_types) if unit_types is not None else tuple(module.unit_types[:1])
    module_required = set(getattr(module, "required_fields", ()) or ())
    missing_catalog = sorted(f for f in module_required if f not in cat.fields)
    r = _Resolver(lib, property, as_of, assumptions_as_of, stale_months)
    r.rent_by_unit_type = property.property_type in UNIT_KERNEL_TYPES
    # per-quantity rates of the other basis are never used (no density converts them): SF (the default) skips the
    # per-kW rows, a data center priced per kW skips the per-SF rows (2026-11-21)
    if property.property_type.value == "data_center":
        r.skip_units = KW_RATE_UNITS if quantity_basis != "kw" else SF_RATE_UNITS
    missing: list[str] = [f"assumptions.{f}" for f in missing_catalog]

    def is_required(f: str, entry: FieldCatalogEntry) -> bool:
        return f != MARKET_RENT and (entry.required or f in module_required or f in ALWAYS_REQUIRED)

    applicable = [(f, e) for f, e in cat.fields.items() if _applies(e, property) or f in module_required]

    # per-unit-type fields first (B.14 leasing set), contract order then catalog order
    per_ut = [(f, e) for f, e in applicable if e.per_unit_type]
    per_ut.sort(key=lambda fe: (UNIT_TYPE_ATTRS.index(fe[0]) if fe[0] in UNIT_TYPE_ATTRS else len(UNIT_TYPE_ATTRS)))
    extra: dict[str, Sourced[float]] = {}
    unit_type_models: dict[str, UnitTypeAssumptions] = {}
    for u in uts:
        vals: dict[str, Sourced[float]] = {}
        for f, e in per_ut:
            path = f"assumptions.unit_types.{u}.{f}"
            got = r.sourced(f, u, path)
            if got is None:
                if is_required(f, e):
                    missing.append(path)
                continue
            if f in UNIT_TYPE_ATTRS:
                vals[f] = got[0]
            else:
                extra[f"{f}.{u}"] = got[0]
        unit_type_models[u] = UnitTypeAssumptions(unit_type=u, **vals)

    # property-level fields: contract order, then extras in catalog order
    scalars = [(f, e) for f, e in applicable if not e.per_unit_type]
    scalars.sort(key=lambda fe: (ASSUMPTION_ATTRS.index(fe[0]) if fe[0] in ASSUMPTION_ATTRS else len(ASSUMPTION_ATTRS)))
    vals2: dict[str, Any] = {}
    for f, e in scalars:
        path = f"assumptions.{f}"
        got = r.sourced(f, None, path)
        if got is None:
            if is_required(f, e):
                missing.append(path)
            continue
        if f in ASSUMPTION_ATTRS:
            vals2[f] = GrowthSchedule(rates=tuple(got)) if e.schedule or _is_schedule_attr(f) else got[0]
        elif e.schedule:
            for y, s in enumerate(got, 1):
                extra[f"{f}.y{y}"] = s
        else:
            extra[f] = got[0]

    # an exit cap may be given as a spread over the going-in cap (B.7)
    if "assumptions.exit_cap_rate" in missing and "exit_cap_spread" in vals2:
        missing.remove("assumptions.exit_cap_rate")
    for f in ALWAYS_REQUIRED:
        path = f"assumptions.{f}"
        if f not in vals2 and path not in missing:
            missing.append(path)
    if "exit_cap_rate" not in vals2 and "exit_cap_spread" not in vals2 and "assumptions.exit_cap_rate" not in missing:
        missing.append("assumptions.exit_cap_rate")

    if missing:
        raise AssumptionResolutionError(
            [
                ValidationFlag(
                    rule_code="V-IN-33",
                    severity=Severity.FAIL,
                    message="required assumption field does not resolve at any library level",
                    field=p,
                    source_file=lib.source_file,
                )
                for p in missing
            ]
            + [fl for fl in r.flags if fl.severity is Severity.FAIL]
        )

    # unit kernels (B.9): market rent per unit type also in the dedicated field (I1); unit_types keeps it for
    # backwards compatibility
    unit_mr: dict[str, Sourced[float]] = {}
    if getattr(module, "kernel", None) == "unit":
        unit_mr = {u: m.market_rent for u, m in unit_type_models.items() if m.market_rent is not None}
    assumptions = Assumptions(**vals2, unit_types=unit_type_models, extra=extra, resolved=tuple(r.resolved),
                              unit_market_rent=unit_mr)
    return LibraryResolution(assumptions=assumptions, flags=tuple(r.flags))


def _is_schedule_attr(name: str) -> bool:
    ann = str(Assumptions.model_fields[name].annotation)
    return "GrowthSchedule" in ann


def resolve(
    property: PropertyFacts,
    module: ModuleLike,
    as_of: date,
    *,
    library: AssumptionLibrary | None = None,
    unit_types: Sequence[str] | None = None,
    assumptions_as_of: date | None = None,
) -> Assumptions:
    """Contract entry point (G, WP4): ``library.resolve(property, module, as_of) -> Assumptions``.

    Strict: raises ``AssumptionResolutionError`` on any fail flag (V-IN-33,
    V-IN-37).  Use ``resolve_with_flags`` to also receive warn flags.
    """
    res = resolve_with_flags(
        property, module, as_of, library=library, unit_types=unit_types, assumptions_as_of=assumptions_as_of
    )
    fails = [f for f in res.flags if f.severity is Severity.FAIL]
    if fails:
        raise AssumptionResolutionError(fails)
    return res.assumptions


# ---------------------------------------------------------------- market rent precedence (C.8)


def growth_factor(schedule: GrowthSchedule | None, start: date, end: date) -> float:
    """``G`` over ``[start, end]``: year k of the elapsed time grows at ``g_k`` (last held).

    Fractional final year compounds at that year's rate.  Returns 1.0 for no
    schedule or ``end <= start``.
    """
    if schedule is None or end <= start:
        return 1.0
    years = months_between(start, end) / 12.0
    f, k = 1.0, 1
    while years > 0:
        step = min(1.0, years)
        f *= (1.0 + schedule.rate(k)) ** step
        years -= step
        k += 1
    return f


def _annualize(s: Sourced[float]) -> Sourced[float]:
    if s.unit in _MONTHLY_TO_ANNUAL:
        return s.model_copy(update={"value": s.value * 12.0, "unit": _MONTHLY_TO_ANNUAL[s.unit]})
    if s.unit == "usd_psf_month":
        return s.model_copy(update={"value": s.value * 12.0, "unit": "usd_psf_year"})
    return s


def market_rent(
    unit_type: str,
    *,
    as_of: date,
    override: Sourced[float] | None = None,
    library: Sourced[float] | None = None,
    appraisal: MarketRentEntry | None = None,
    appraisal_date: date | None = None,
    growth: GrowthSchedule | None = None,
    rent_roll_market: Sourced[float] | None = None,
    recent_in_place: Sourced[float] | None = None,
    all_in_place: Sourced[float] | None = None,
    loan_id: str | None = None,
) -> MarketRentResult:
    """C.8 market-rent precedence for one unit type (annual $ per quantity).

    Leased kernels and self storage / seniors:
    override -> library unit-type row (``Assumptions.unit_types[u].market_rent``)
    -> appraisal market rent x ``G(market_rent_growth)`` since ``d0`` (V-IN-35)
    -> rent-roll ``market_rent`` average -> in-place rent of leases started in
    the last 24 months (V-IN-36) -> all in-place rent (V-IN-36; config
    deducts dcf confidence).

    Unit-kernel market rent does not come from here (plan P1, 2026-11-25; storage and seniors as multifamily): its
    precedence (roll, then indexed appraisal, then library, then in-place; no override layer) is in ``build_unit_mix``
    (``avm/ingest/rent_roll.py``), the one place it is written.

    Monthly units are annualised.  The rent-roll averages are computed by ingest and passed in already normalised.
    Raises ``AssumptionResolutionError`` (V-IN-33) if no source is available.
    """
    path = f"assumptions.unit_types.{unit_type}.market_rent"

    def flag(code: str, msg: str) -> ValidationFlag:
        return ValidationFlag(rule_code=code, severity=Severity.WARN, message=msg, field=path, loan_id=loan_id)

    if override is not None:
        return MarketRentResult(_annualize(override), MarketRentSource.OVERRIDE)
    if library is not None:
        return MarketRentResult(_annualize(library), MarketRentSource.LIBRARY)
    if appraisal is not None and appraisal_date is not None:
        base = _annualize(appraisal.rent)
        g = growth_factor(growth, appraisal_date, as_of)
        value = Sourced[float](
            value=base.value * g,
            unit=base.unit,
            prov=Provenance(
                source_type=SourceType.DERIVED,
                derived_from=("appraisal.market_rent", "assumptions.market_rent_growth"),
                note=f"appraisal market rent {base.value} grown x{g:.6f} from {appraisal_date.isoformat()}",
                locator=appraisal.rent.prov.locator,
            ),
        )
        return MarketRentResult(value, MarketRentSource.APPRAISAL_GROWN, (flag("V-IN-35", "market rent from grown appraisal value"),))
    if rent_roll_market is not None:
        return MarketRentResult(_annualize(rent_roll_market), MarketRentSource.RENT_ROLL_MARKET)
    if recent_in_place is not None:
        return MarketRentResult(
            _annualize(recent_in_place),
            MarketRentSource.RECENT_IN_PLACE,
            (flag("V-IN-36", "market rent from in-place rents of leases started in the last 24 months"),),
        )
    if all_in_place is not None:
        return MarketRentResult(
            _annualize(all_in_place),
            MarketRentSource.ALL_IN_PLACE,
            (flag("V-IN-36", "market rent from all in-place rents"),),
        )
    raise AssumptionResolutionError(
        [
            ValidationFlag(
                rule_code="V-IN-33",
                severity=Severity.FAIL,
                message="no market rent source (override, library, appraisal or rent roll)",
                field=path,
                loan_id=loan_id,
            )
        ]
    )


__all__ = [
    "ALWAYS_REQUIRED",
    "AssumptionLibrary",
    "AssumptionResolutionError",
    "LEVEL_CBSA",
    "LEVEL_HOUSE",
    "LEVEL_STATE",
    "LEVEL_TYPE",
    "LIBRARY_SOURCE_FILE",
    "LibraryResolution",
    "MarketRentResult",
    "QUALITY_SUFFIX",
    "default_library",
    "growth_factor",
    "load_catalog",
    "market_rent",
    "position",
    "quality_bucket",
    "resolve",
    "resolve_with_flags",
]
