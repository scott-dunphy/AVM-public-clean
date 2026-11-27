"""Rent roll -> cohorts (leased kernel, B.2) or unit mix (unit kernel, B.9).

Cohort rules (golden recipe, tests/golden/office_001/NOTES.md):
``months_to_expiry = expiry_months(analysis_start, lease_exp)``; bucket
``ceil(x/12)``, ``BEYOND`` if ``x`` is past the set hold plus two years
(``Grid.bucket_horizon_months``, so a hold extended one year still rolls the capitalized year); ``MTM`` when the tenant is in place
and the lease is blank or already expired (``x <= 0``), with ``x`` = the MTM
term (library ``mtm_term_months``, default 6); ``VACANT`` area is passed
unsplit.  ``cohort_id = "{unit_type}|{bucket}"``; cohorts in first-appearance
order; suite ids in rent-roll order.  A leased suite carrying any optional
override (``renewal_prob``, ``escalation_pct``, ``free_rent_months``) is a
cohort of its own, ``...|l:{suite_id}`` (2026-11-24, user: "lease by lease"),
so no override is averaged across suites.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from avm.contracts import (
    MarketRentSource,
    RentStep,
    SourceType,
    Assumptions,
    Bucket,
    Cohort,
    Grid,
    Provenance,
    QuantityUnit,
    RentBasis,
    RentRollRow,
    SuiteRow,
    UnitTypeRow,
    expiry_months,
)
from avm.contracts.enums import MONTHLY_TO_ANNUAL_UNIT
from avm.ingest.market_rent import indexed_source_note
from avm.ingest.type_facts import TypeFacts

DEFAULT_MTM_TERM = 6.0


def bucket_for(x: float, horizon_months: int) -> Bucket:
    """Expiry bucket of a lease ending at month ``x`` (> 0)."""
    if x > horizon_months:
        return "BEYOND"
    b = -(-int(x) // 12) if x == int(x) else int(x // 12) + 1
    return max(1, b)


def unit_type_of(row: RentRollRow, facts: TypeFacts) -> str:
    return row.unit_type or facts.unit_types[0]


def quantity_basis(rows, critical_kw: float | None, property_type: str | None) -> str:
    """``"kw"`` or ``"sf"``: the quantity a data center runs on (2026-11-21, user: "Data center should be flexible to
    read kilowatt or square footage. The default ... should be square footage because rarely do we see data centers
    priced in kilowatt").

    SF whenever every suite has its square footage (a rent quoted per kW is still normalised to annual dollars, C.2).
    kW only when the roll gives no square footage for some suite and gives kW for all of them, and the property
    states its critical kW (the NRA in kW).  Every other property type is SF."""
    if str(getattr(property_type, "value", property_type)) != "data_center" or not critical_kw:
        return "sf"
    rows = list(rows)
    if not rows or all((r.area_sf or 0) > 0 for r in rows):
        return "sf"
    if any(not (r.capacity_kw or 0) > 0 for r in rows):
        return "sf"
    return "kw"


def quantity_of(row: RentRollRow, facts: TypeFacts, basis: str = "sf") -> tuple[float, QuantityUnit]:
    """Cohort quantity: ``area_sf`` in SF for every leased type; a data center priced per kW (``quantity_basis``)
    runs on ``capacity_kw`` in kW."""
    if basis == "kw":
        return float(row.capacity_kw or 0.0), QuantityUnit.KW
    return float(row.area_sf), QuantityUnit.SF


def mtm_term(assumptions: Assumptions | None, unit_type: str) -> float:
    if assumptions is not None:
        uta = assumptions.unit_types.get(unit_type)
        if uta is not None and uta.mtm_term_months is not None:
            return float(uta.mtm_term_months.value)
    return DEFAULT_MTM_TERM


@dataclass(frozen=True)
class SuitePlacement:
    """Where one suite lands (``x`` and bucket)."""

    months_to_expiry: float | None
    bucket: Bucket
    mtm: bool = False


def place_suite(row: RentRollRow, as_of: date, grid: Grid, facts: TypeFacts, assumptions: Assumptions | None) -> SuitePlacement:
    """Bucket and months-to-expiry for one suite (B.2)."""
    if row.is_vacant:
        return SuitePlacement(None, "VACANT")
    ut = unit_type_of(row, facts)
    if row.lease_exp is None or row.lease_exp < as_of or (row.lease_start is not None and row.lease_start > row.lease_exp):
        return SuitePlacement(mtm_term(assumptions, ut), "MTM", True)
    x = expiry_months(grid.analysis_start, row.lease_exp)
    if x <= 0:
        return SuitePlacement(mtm_term(assumptions, ut), "MTM", True)
    return SuitePlacement(x, bucket_for(x, grid.bucket_horizon_months))


def starts_later(row: RentRollRow, as_of: date) -> bool:
    """A lease signed but not started at ``as_of`` (2026-11-23, user: "it is vacant until the lease starts").  A start
    after the lease's own end is a bad date (``place_suite`` makes it MTM), not a future lease."""
    return (not row.is_vacant and row.lease_start is not None and row.lease_start > as_of
            and (row.lease_exp is None or row.lease_start <= row.lease_exp))


def start_months(row: RentRollRow, as_of: date, grid: Grid) -> float | None:
    """Months from ``analysis_start`` to the lease start of a lease that starts after ``as_of``, else ``None``."""
    if not starts_later(row, as_of):
        return None
    return max(0.0, expiry_months(grid.analysis_start, row.lease_start - timedelta(days=1)))


def cohort_id_of(row: RentRollRow, as_of: date, ut: str, bucket: Bucket, scheduled: bool = False,
                 profile: str | None = None) -> str:
    """``{unit_type}|{bucket}``; a lease not started yet gets its own cohort, ``|pre``; a suite with a printed rent
    schedule is a cohort of its own, ``|s:{suite_id}``; so is a leased suite with its own lease terms (escalation,
    renewal probability or free rent), ``|l:{suite_id}`` (2026-11-24, user: "lease by lease", docs/RENT_ROLL_EDGE_CASES.md
    H4), so its terms are exactly its own and the suites without them keep the library values."""
    cid = f"{ut}|{bucket}|pre" if starts_later(row, as_of) else f"{ut}|{bucket}"
    if profile is not None:  # an appraisal leasing profile (2026-11-26): its own cohort, ``|m:{profile}``
        cid = f"{cid}|m:{profile}"
    if scheduled:
        return f"{cid}|s:{row.suite_id}"
    return f"{cid}|l:{row.suite_id}" if own_lease_terms(row) else cid


def own_lease_terms(row: RentRollRow) -> bool:
    """A leased suite carrying its own escalation, renewal probability or free rent: a cohort of its own
    (``cohort_id_of``); the workbook's live cohort mask tests the same three suite cells."""
    return not row.is_vacant and any(v is not None for v in (row.escalation_pct, row.renewal_prob, row.free_rent_months))


SCHEDULE_TIE_TOL = 0.01
"""The schedule's step in force at as-of must equal the roll's current rent within 1%, else the roll is used."""

_PER_YEAR = {RentBasis.PSF_YEAR: (True, 1.0), RentBasis.PSF_MONTH: (True, 12.0), RentBasis.TOTAL_YEAR: (False, 1.0),
             RentBasis.TOTAL_MONTH: (False, 12.0)}


@dataclass(frozen=True)
class AppliedSchedule:
    """``apply_schedule``: rows with schedule-extended expiries, each scheduled suite's dated annual rents and dated
    annual recovery charges (the first entry is the one in force at as-of or the lease start), warnings."""

    rows: tuple[RentRollRow, ...]
    rent_steps: dict[str, tuple[tuple[date, float], ...]]
    warnings: tuple[str, ...]
    recovery_steps: dict[str, tuple[tuple[date, float], ...]] = None  # type: ignore[assignment]
    recovery_warnings: tuple[str, ...] = ()  # about the recovery schedules (moot when recoveries are not by tenant)

    def __post_init__(self) -> None:
        if self.recovery_steps is None:
            object.__setattr__(self, "recovery_steps", {})


def _combined(series: dict[str, dict[date, Any]]) -> list[tuple[date, float]]:
    """Charge-code step series added up: at each date any code changes, the sum of every code's amount in force (a
    code not started yet, or past the printed end of its latest step, adds 0).  A CAM step replaces the CAM charge
    only.  A series maps each start to an amount, or to ``(amount, end)`` when the step prints its last day."""
    def parts(v: Any) -> tuple[float, date | None]:
        return (v[0], v[1]) if isinstance(v, tuple) else (v, None)

    dates = {d for ser in series.values() for d in ser}
    dates |= {e + timedelta(days=1) for ser in series.values() for v in ser.values() if (e := parts(v)[1]) is not None}
    out = []
    for d in sorted(dates):
        tot = 0.0
        for ser in series.values():
            cur = [parts(v) for x, v in sorted(ser.items()) if x <= d]
            if cur and (cur[-1][1] is None or d <= cur[-1][1]):
                tot += cur[-1][0]
        out.append((d, tot))
    return out


def apply_schedule(rows, schedule, as_of: date) -> AppliedSchedule:
    """The printed rent and recovery schedules of ``schedule`` (``RentSchedule``; MetIQ's read or the loan package)
    on the rent roll rows (2026-11-23, user: "if we have the rent schedule from the rent roll, including the
    recoveries, then we should use those").

    Arithmetic on the validated read only.  Per suite and kind, each charge code is its own step series in annual $
    (amounts of one code on one date add); the codes are added up at every date one changes.  Steps after the lease
    end are dropped; the amount in force at as-of (or at the lease start of a lease not started yet) comes first.

    * Rent: the step in force at as-of must tie to the roll's current rent (within ``SCHEDULE_TIE_TOL``; otherwise the
      roll is used and a warning says so).  A $0 step means the schedule carries the free rent: the row's free-rent
      months are dropped.
    * Recoveries: used only when a recovery charge steps after as-of (a lone current charge is the billed recoveries
      the calibration already uses); the charge in force must tie to the row's ``recoveries_annual`` when it gives one.
    * An explicit or confirmed ``lease_through`` later than the printed expiry extends the lease.
    * A suite with any ambiguous step of a kind keeps the default for that kind (roll rent and escalation; computed
      recoveries): batches run unattended, nobody confirms.  A warning says so."""
    rows = list(rows)
    if schedule is None or (not schedule.steps and not schedule.lease_through):
        return AppliedSchedule(tuple(rows), {}, ())
    warn: list[str] = []
    rwarn: list[str] = []
    by_id = {r.suite_id: i for i, r in enumerate(rows)}
    # a suite id on more than one row (two lease lines): which row a step belongs to is unknown, and its cohort cannot
    # carry one step series, so its schedule is not used (code review 2026-11-24)
    seen: dict[str, int] = {}
    for r in rows:
        seen[r.suite_id] = seen.get(r.suite_id, 0) + 1
    dup = {sid for sid, n in seen.items() if n > 1}
    named = {st.suite_id for st in schedule.steps} | {e.suite_id for e in schedule.lease_through}
    for sid in sorted(dup & named):
        warn.append(f"schedule: suite {sid} is on {seen[sid]} rent-roll rows: its printed schedule is not used "
                    "(roll rent and escalation, recoveries computed as usual)")
        del by_id[sid]
    ok = ("explicit", "confirmed")
    # an ambiguous step drops the suite's whole schedule of that kind: the default is used
    # (2026-11-23, user: "if steps are ambiguous just use the default. this will run batches so we can't approve")
    amb = {(st.suite_id, st.kind) for st in schedule.steps if st.status not in ok and st.suite_id not in dup}
    for sid, kind in sorted(amb):
        notes = "; ".join(st.note for st in schedule.steps
                          if st.suite_id == sid and st.kind == kind and st.status not in ok and st.note)
        (warn if kind == "rent" else rwarn).append(f"schedule: suite {sid} {kind} schedule is ambiguous ({notes or 'no note'}): not used; "
                    + ("roll rent and escalation used" if kind == "rent" else "recoveries computed as usual"))
    for e in schedule.lease_through:
        if e.suite_id in dup:
            continue
        if e.suite_id not in by_id:
            warn.append(f"schedule: suite {e.suite_id} is not on the rent roll; its lease end {e.through} ignored")
            continue
        r = rows[by_id[e.suite_id]]
        if (e.suite_id, "rent") in amb:  # read from the same doubtful rent schedule: not used either (2026-11-24)
            warn.append(f"schedule: suite {e.suite_id} lease end {e.through} not used: its rent schedule is "
                        f"ambiguous; printed expiry {r.lease_exp} used")
        elif e.status not in ok:
            warn.append(f"schedule: suite {e.suite_id} lease end {e.through} is ambiguous ({e.note or 'no note'}): not "
                        f"used; printed expiry {r.lease_exp} used")
        elif r.lease_exp is not None and e.through > r.lease_exp:
            warn.append(f"schedule: suite {e.suite_id} ({r.tenant_name}) runs to {e.through}, past the printed expiry "
                        f"{r.lease_exp}: lease taken to {e.through}" + (f" ({e.note})" if e.note else ""))
            rows[by_id[e.suite_id]] = r.model_copy(update={"lease_exp": e.through})
    series: dict[tuple[str, str], dict[str, dict[date, float]]] = {}
    for st in schedule.steps:
        if (st.suite_id, st.kind) in amb:
            continue
        if st.suite_id in dup:
            continue
        if st.suite_id not in by_id:
            warn.append(f"schedule: suite {st.suite_id} is not on the rent roll; its {st.kind} step {st.start} ignored")
            continue
        r = rows[by_id[st.suite_id]]
        if st.basis not in _PER_YEAR:
            warn.append(f"schedule: suite {st.suite_id} {st.kind} step basis {st.basis.value} not supported: ignored")
            continue
        per_area, k = _PER_YEAR[st.basis]
        ser = series.setdefault((st.suite_id, st.kind), {}).setdefault(st.code or "", {})
        prev_amt, prev_end = ser.get(st.start, (0.0, None))
        end = st.end if prev_end is None else max(prev_end, st.end or prev_end)
        ser[st.start] = (prev_amt + st.amount * k * (r.area_sf if per_area else 1.0), end)
    out: dict[str, tuple[tuple[date, float], ...]] = {}
    rec: dict[str, tuple[tuple[date, float], ...]] = {}
    for (sid, kind), ser in sorted(series.items()):
        i = by_id[sid]
        r = rows[i]
        if r.is_vacant:
            continue
        seq = _combined(ser)
        if r.lease_exp is not None:
            seq = [x for x in seq if x[0] <= r.lease_exp]
        if not seq:
            continue
        later = starts_later(r, as_of)
        start = r.lease_start if later else as_of
        before = [x for x in seq if x[0] <= start]
        after = [x for x in seq if x[0] > start]
        if kind == "recovery":
            if not after:
                continue  # one current charge: the billed recoveries (recoveries_annual) already carry it
            if not later and not (before and before[-1][1] > 0):
                rwarn.append(f"schedule: suite {sid} ({r.tenant_name}) has no recovery charge in force at as-of, only "
                            "later steps: recoveries computed as usual")
                continue
            first = (start, before[-1][1] if before else 0.0)
            billed = r.recoveries_annual
            if not later and billed and abs(first[1] - billed) > SCHEDULE_TIE_TOL * billed:
                rwarn.append(f"schedule: suite {sid} ({r.tenant_name}) recovery charges in force at as-of "
                            f"{first[1]:,.0f}/yr do not tie to the roll's recoveries {billed:,.0f}/yr: schedule not "
                            "used, recoveries computed as usual")
                continue
            rec[sid] = (first, *after)
            rwarn.append(f"schedule: suite {sid} ({r.tenant_name}) recoveries from its printed schedule, "
                        f"{len(rec[sid])} steps {rec[sid][0][0]}..{rec[sid][-1][0]} (last held to the lease expiry)")
            continue
        cur = r.normalized_annual_rent() if r.rent_psf else 0.0
        if before:
            first = (start, before[-1][1])
        elif cur > 0:
            first = (start, cur)  # the roll's rent until the first printed step
        else:
            first = (start, after.pop(0)[1])
            warn.append(f"schedule: suite {sid} has no rent until its first step {seq[0][0]}: that step taken from {start}")
        if not later and cur > 0 and abs(first[1] - cur) > SCHEDULE_TIE_TOL * cur:
            warn.append(f"schedule: suite {sid} ({r.tenant_name}) step in force at as-of {first[1]:,.0f}/yr does not "
                        f"tie to the roll's rent {cur:,.0f}/yr: schedule not used, roll rent and escalation used")
            continue
        out[sid] = (first, *after)
        if any(a == 0 for _, a in out[sid]) and r.free_rent_months:
            rows[i] = r.model_copy(update={"free_rent_months": None})
        warn.append(f"schedule: suite {sid} ({r.tenant_name}) rent from its printed schedule, "
                    f"{len(out[sid])} steps {out[sid][0][0]}..{out[sid][-1][0]} (last escalates at the in-place rate)")
    return AppliedSchedule(tuple(rows), out, tuple(warn), rec, tuple(rwarn))


def step_months(d: date, grid: Grid) -> float:
    """Months from ``analysis_start`` to a step starting on ``d`` (as ``start_months``), 0 for a step in force at it."""
    return max(0.0, expiry_months(grid.analysis_start, d - timedelta(days=1)))


def suite_rows(rows: list[RentRollRow] | tuple[RentRollRow, ...], provs: tuple[Provenance, ...] | list[Provenance] | None,
               as_of: date, grid: Grid, facts: TypeFacts, assumptions: Assumptions | None,
               leased: bool = True, scheduled: frozenset[str] | set[str] = frozenset()) -> tuple[SuiteRow, ...]:
    """Echo rows as ``SuiteRow`` with derived ``annual_rent``, ``months_to_expiry``, bucket and cohort id."""
    out = []
    for i, row in enumerate(rows):
        prov = provs[i] if provs is not None and i < len(provs) else None
        if leased:
            pl = place_suite(row, as_of, grid, facts, assumptions)
            ut = unit_type_of(row, facts)
            out.append(SuiteRow(**row.model_dump(), annual_rent=row.normalized_annual_rent(), months_to_expiry=pl.months_to_expiry,
                                bucket=pl.bucket, cohort_id=cohort_id_of(row, as_of, ut, pl.bucket, row.suite_id in scheduled), prov=prov,
                                start_months=start_months(row, as_of, grid)))
        else:
            out.append(SuiteRow(**row.model_dump(), annual_rent=row.normalized_annual_rent(), prov=prov))
    return tuple(out)


def _wavg(acc: dict[str, Any], key: str, value: float | None, weight: float) -> None:
    if value is None:
        return
    acc[key + "_w"] = acc.get(key + "_w", 0.0) + weight
    acc[key + "_v"] = acc.get(key + "_v", 0.0) + value * weight


def _wget(acc: dict[str, Any], key: str) -> float | None:
    w = acc.get(key + "_w", 0.0)
    return acc[key + "_v"] / w if w > 0 else None


def build_cohorts(rows: list[RentRollRow] | tuple[RentRollRow, ...], as_of: date, grid: Grid, facts: TypeFacts,
                  assumptions: Assumptions | None, basis: str = "sf",
                  rent_steps: dict[str, tuple[tuple[date, float], ...]] | None = None,
                  suite_profiles: Mapping[str, str] | None = None) -> tuple[Cohort, ...]:
    """Leased-kernel cohorts (see module doc).  ``rent_steps`` (``apply_schedule``): a scheduled suite is a cohort of
    its own carrying its steps.  ``suite_profiles`` (the MLA match, 2026-11-26): a suite matched to an appraisal leasing
    profile is split into its own cohort per profile; empty / ``None`` = no split, cohort ids unchanged."""
    rent_steps = rent_steps or {}
    suite_profiles = suite_profiles or {}
    acc: dict[str, dict[str, Any]] = {}
    for row in rows:
        pl = place_suite(row, as_of, grid, facts, assumptions)
        ut = unit_type_of(row, facts)
        qty, qu = quantity_of(row, facts, basis)
        prof = suite_profiles.get(row.suite_id)
        cid = cohort_id_of(row, as_of, ut, pl.bucket, row.suite_id in rent_steps, prof)
        c = acc.setdefault(cid, dict(cohort_id=cid, unit_type=ut, bucket=pl.bucket, quantity_unit=qu, area=0.0,
                                     annual_rent=0.0, xa=0.0, ids=[], profile=prof))
        sm = start_months(row, as_of, grid)
        if sm is not None:
            c["sa"] = c.get("sa", 0.0) + sm * qty
        c["area"] += qty
        c["annual_rent"] += row.normalized_annual_rent()
        c["ids"].append(row.suite_id)
        c["xa"] += (pl.months_to_expiry or 0.0) * qty
        if not row.is_vacant:
            _wavg(c, "renewal_prob", row.renewal_prob, qty)
            _wavg(c, "escalation_pct", row.escalation_pct, qty)
            _wavg(c, "free_rent", row.free_rent_months, qty)
    out = []
    for c in acc.values():
        vac = c["bucket"] == "VACANT"
        x = None if vac else (c["xa"] / c["area"] if c["area"] > 0 else 0.0)
        out.append(Cohort(cohort_id=c["cohort_id"], unit_type=c["unit_type"], bucket=c["bucket"], quantity_unit=c["quantity_unit"],
                          area=c["area"], annual_rent=c["annual_rent"], months_to_expiry=x,
                          renewal_prob=None if vac else _wget(c, "renewal_prob"),
                          escalation_pct=None if vac else _wget(c, "escalation_pct"),
                          free_rent_remaining=0.0 if vac else (_wget(c, "free_rent") or 0.0),
                          suite_ids=tuple(c["ids"]), leasing_profile=c["profile"],
                          start_months=c["sa"] / c["area"] if "sa" in c and c["area"] > 0 else None,
                          rent_steps=tuple(RentStep(start_month=step_months(d, grid), annual_rent=a, start=d)
                                           for d, a in rent_steps.get(c["ids"][0], ()))
                          if len(c["ids"]) == 1 else ()))
    return tuple(out)


def _units(row: RentRollRow) -> tuple[int, int]:
    units = row.unit_count if row.unit_count is not None else 1
    if row.occupied_units is not None:
        occ = row.occupied_units
    else:
        occ = 0 if row.is_vacant else units
    return units, min(occ, units)


def _monthly_per_unit(value: float | None, row: RentRollRow, units: int) -> float | None:
    """A rent-roll rent in ``row.rent_basis`` -> $/unit/month."""
    if value is None:
        return None
    b = row.rent_basis
    if b is RentBasis.UNIT_MONTH:
        return value
    if b is RentBasis.TOTAL_MONTH:
        return value / units
    if b is RentBasis.TOTAL_YEAR:
        return value / 12.0 / units
    if b is RentBasis.PSF_MONTH:
        return value * row.area_sf / units
    if b is RentBasis.PSF_YEAR:
        return value * row.area_sf / 12.0 / units
    return None


UNITLESS_OVERRIDE_UNIT = "value"
"""The unit of an override that has no library row to take one from: read as monthly per unit (``usd_unit_month``)."""

_USED_LABEL = {MarketRentSource.LIBRARY: "library", MarketRentSource.OVERRIDE: "override",
               MarketRentSource.IN_PLACE: "in-place rent",
               MarketRentSource.APPRAISAL_INDEXED: "appraisal, grown by the rent index"}

UNIT_MARKET_RENT_MONTHLY_BOUNDS = (0.0, 25000.0)
"""Catalog bounds of a unit-kernel market rent in $/unit/month (``usd_unit_month``, PLAN C.8), used when no catalog is given."""


@dataclass(frozen=True)
class UnitMixResult:
    rows: tuple[UnitTypeRow, ...]
    market_source: dict[str, str]  # unit_type -> MarketRentSource value
    market_warnings: tuple[tuple[str, str], ...] = ()  # (unit_type, message): printed roll rent not used (V-IN-49)
    basis: dict[str, Any] = field(default_factory=dict)  # unit_type -> MarketRentBasis, when the indexed appraisal figure is used


def build_unit_mix(rows: list[RentRollRow] | tuple[RentRollRow, ...], facts: TypeFacts,
                   assumptions: Assumptions | None, *,
                   rent_roll_date: date | None = None,
                   market_bounds: tuple[float, float] | None = None,
                   indexed: Mapping[str, tuple[float, Any]] | None = None) -> UnitMixResult:
    """Unit-kernel rows by unit type (B.9), rents in $/unit/month.

    ``market_monthly`` precedence, first source that has a figure wins (C.8; plan P1, user decision 2026-11-25 for
    self storage and seniors as for multifamily):

    * rent roll market rent (unit-weighted over the rows with a usable figure);
    * the appraisal market rent grown by the rent index (toggle on; ``indexed``);
    * the library unit-type row (``unit_market_rent[u]``, else ``unit_types[u].market_rent``);
    * in-place rent.

    No override layer applies to unit-kernel market rent (V-IN-54): ``assumptions`` is therefore the library's, before
    any override.  Every row carries ``market_source`` and ``market_note``.

    ``indexed``: unit type -> (appraisal market rent in $/unit/month, MarketRentBasis), the appraisal figure grown by the
    rent index.
    """
    lo, hi = market_bounds or UNIT_MARKET_RENT_MONTHLY_BOUNDS
    acc: dict[str, dict[str, Any]] = {}
    for row in rows:
        ut = unit_type_of(row, facts)
        units, occ = _units(row)
        a = acc.setdefault(ut, dict(units=0, occupied=0, rent=0.0, sf=0.0, mkt=0.0, mkt_units=0, unusable=[]))
        a["units"] += units
        a["occupied"] += occ
        a["rent"] += row.normalized_annual_rent()
        a["sf"] += row.area_sf
        m = _monthly_per_unit(row.market_rent, row, units)
        if m is None:
            continue
        if not (m > 0 and lo <= m <= hi):
            a["unusable"].append((m, units))  # zero, or outside the catalog bounds: not a market rent (V-IN-49)
            continue
        a["mkt"] += m * units
        a["mkt_units"] += units
    out = []
    src: dict[str, str] = {}
    warns: list[tuple[str, str]] = []
    basis_out: dict[str, Any] = {}
    for ut, a in acc.items():
        ip = a["rent"] / 12.0 / a["occupied"] if a["occupied"] > 0 else 0.0
        lib = None
        if assumptions is not None and ut in assumptions.unit_market_rent:
            lib = assumptions.unit_market_rent[ut].value / 12.0
        elif assumptions is not None and ut in assumptions.unit_types and assumptions.unit_types[ut].market_rent is not None:
            lib = assumptions.unit_types[ut].market_rent.value / 12.0
        roll = a["mkt"] / a["mkt_units"] if a["mkt_units"] > 0 else None
        roll_note = (f"rent roll dated {rent_roll_date.isoformat()}, {a['mkt_units']} of {a['units']} units" if rent_roll_date
                     else f"rent roll, {a['mkt_units']} of {a['units']} units")
        idx = indexed.get(ut) if indexed else None
        idx_v, idx_basis = (idx[0], idx[1]) if idx is not None else (None, None)
        idx_note = indexed_source_note(idx_basis) if idx_basis is not None else ""
        cands = [(MarketRentSource.RENT_ROLL_MARKET, roll, roll_note),
                 (MarketRentSource.APPRAISAL_INDEXED, idx_v, idx_note),
                 (MarketRentSource.LIBRARY, lib, "library unit-type row")]
        label, mkt, note = next(((lbl, v, n) for lbl, v, n in cands if v is not None),
                                (MarketRentSource.IN_PLACE, ip, "in-place rent: no market rent on the roll or in the library"))
        src[ut] = label.value
        if label is MarketRentSource.APPRAISAL_INDEXED and idx_basis is not None:
            basis_out[ut] = idx_basis
        if a["unusable"]:  # one warning per unit type (2026-11-25 review), counting the units that print no usable rent
            n_bad = sum(n for _, n in a["unusable"])
            used = (f"average of the other {a['mkt_units']}" if label is MarketRentSource.RENT_ROLL_MARKET
                    else _USED_LABEL.get(label, label.value))
            warns.append((ut, f"{n_bad} of {int(a['units'])} {ut} units print no usable market rent (zero, or outside the "
                              f"catalog bounds {lo:,.0f} to {hi:,.0f} a month); {used} used"))
        out.append(UnitTypeRow(unit_type=ut, units=int(a["units"]), occupied=int(a["occupied"]), in_place_monthly=ip,
                               market_monthly=mkt, sf_per_unit=a["sf"] / a["units"] if a["units"] else 0.0,
                               market_source=label, market_note=note))
    return UnitMixResult(tuple(out), src, tuple(warns), basis_out)


def physical_occupancy(rows: list[RentRollRow] | tuple[RentRollRow, ...], unit_kernel: bool = False,
                       at: date | None = None, started_by: date | None = None) -> float:
    """Physical occupancy by area (leased) or units (unit kernel).

    With ``at``, a suite counts as occupied on that date when its lease
    (``lease_start``..``lease_exp``, open ends allowed) covers it.
    """
    num = den = 0.0
    for row in rows:
        if unit_kernel:
            units, occ = _units(row)
            num += occ
            den += units
            continue
        den += row.area_sf
        if row.is_vacant:
            continue
        if started_by is not None and starts_later(row, started_by):
            continue  # signed, not started: vacant today
        if at is not None:
            if row.lease_start is not None and row.lease_start > at:
                continue
            if row.lease_exp is not None and row.lease_exp < at:
                continue
        num += row.area_sf
    return num / den if den > 0 else 0.0


__all__ = [
    "AppliedSchedule",
    "apply_schedule",
    "step_months",
    "DEFAULT_MTM_TERM",
    "SuitePlacement",
    "UnitMixResult",
    "bucket_for",
    "build_cohorts",
    "cohort_id_of",
    "start_months",
    "starts_later",
    "build_unit_mix",
    "mtm_term",
    "physical_occupancy",
    "place_suite",
    "quantity_of",
    "suite_rows",
    "unit_type_of",
]
