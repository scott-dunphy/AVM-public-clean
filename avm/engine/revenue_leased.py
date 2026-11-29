"""Leased-space revenue kernel (B.2): office, industrial, retail, mall, data center.

``build(inp, grid, unit_types) -> RevenueSchedule`` is the signature fixed in
``contracts.modules.LeasedRevenueBuilder``; WP2 leased modules delegate to it.
``build_detail`` returns the same schedule plus internal components (e.g. the
generation-0 base rent) for tests and diagnostics.
``in_place_revenue(inp)`` is the leased B.8 in-place revenue (``InPlaceRevenue``).

Quantity groups: cohorts are grouped by ``quantity_unit``.  Each group has its
own NRA (``kw`` -> ``property.critical_kw``; ``sf`` -> ``property.nra_sf``, or
the sum of the group's cohort areas when a kW group also exists, i.e. a data
center powered shell; ``unit`` -> ``property.unit_count``) and its own vacant
split.  Occupancy lines and ``RevenueSchedule.quantity`` describe the primary
group (kW if present, else SF).  Rent, vacancy, TI and LC sum over all groups.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from avm.contracts import (
    CohortBucket,
    EngineInput,
    GrowthKey,
    Grid,
    InPlaceRevenue,
    QuantityUnit,
    RevenueSchedule,
    RolloverRow,
)
from avm.engine.grid import overlap
from avm.engine.growth import escalation, growth_path
from avm.engine.rollover import (
    Generation,
    LeasingParams,
    cohort_generations,
    lease_up_generations,
    leasing_params,
    split_vacant,
)

VACANT = CohortBucket.VACANT.value
BEYOND = CohortBucket.BEYOND.value


@dataclass
class LeasedDetail:
    """``build_detail`` output: the schedule plus internal per-period components."""

    schedule: RevenueSchedule
    base_rent_g0: list[float]
    base_rent_rolled: list[float]
    downtime_vacancy: list[float]
    structural_vacancy: list[float]
    lease_up: dict[str, dict[str, float]] = field(default_factory=dict)  # group -> unit_type -> area
    structural: dict[str, dict[str, float]] = field(default_factory=dict)
    generations: dict[str, list[Generation]] = field(default_factory=dict)  # cohort_id -> generations
    group_quantity: dict[str, float] = field(default_factory=dict)


def group_quantities(inp: EngineInput) -> dict[str, float]:
    """NRA per quantity group present in the cohorts (see module doc)."""
    groups: dict[str, float] = {}
    units = [QuantityUnit(c.quantity_unit) for c in inp.cohorts]
    has_kw = QuantityUnit.KW in units
    for u in dict.fromkeys(units):
        cohort_sum = sum(c.area for c in inp.cohorts if c.quantity_unit == u)
        if u is QuantityUnit.KW:
            q = inp.property.critical_kw or cohort_sum
        elif u is QuantityUnit.SF:
            q = cohort_sum if has_kw else inp.property.nra_sf
        else:
            q = float(inp.property.unit_count or cohort_sum)
        groups[u.value] = float(q)
    return groups


def primary_group(groups: dict[str, float]) -> str:
    """kW group if present, else SF, else the first group."""
    for u in (QuantityUnit.KW.value, QuantityUnit.SF.value):
        if u in groups:
            return u
    return next(iter(groups))


def _params(inp: EngineInput, unit_type: str, unit_types: tuple[str, ...], profile: str | None = None
            ) -> LeasingParams:
    """Leasing parameters of one cohort.  A cohort with an appraisal leasing profile (``Cohort.leasing_profile``) takes
    the profile's overlay for every rollover generation: ``rollover.chain`` derives the later generations from the same
    ``LeasingParams`` (2026-11-26).  Otherwise the unit type's library row, as before."""
    if profile is not None and profile in inp.assumptions.leasing_profiles:
        return leasing_params(inp.assumptions.leasing_profiles[profile])
    uts = inp.assumptions.unit_types
    if unit_type in uts:
        return leasing_params(uts[unit_type])
    for u in unit_types:
        if u in uts:
            return leasing_params(uts[u].model_copy(update={"unit_type": unit_type}))
    if len(uts) == 1:
        only = next(iter(uts.values()))
        return leasing_params(only.model_copy(update={"unit_type": unit_type}))
    raise ValueError(f"no leasing assumptions for unit type {unit_type!r}")


def build_detail(inp: EngineInput, grid: Grid, unit_types: tuple[str, ...] = ()) -> LeasedDetail:
    """Leased revenue schedule with internal components (B.2)."""
    if not inp.cohorts:
        raise ValueError("leased kernel needs cohorts")
    if unit_types:
        bad = [c.unit_type for c in inp.cohorts if c.unit_type not in unit_types]
        if bad:
            raise ValueError(f"unit types {sorted(set(bad))} not allowed (allowed: {unit_types})")
    K, m = grid.k, grid.m
    a = inp.assumptions
    g_mkt = a.market_rent_growth
    g_lc = a.growth(GrowthKey.LEASING_COST)
    G_mkt = growth_path(g_mkt, grid)
    occ_star = a.stabilized_occupancy.value
    groups = group_quantities(inp)
    prim = primary_group(groups)

    base_g0 = [0.0] * K
    base_roll = [0.0] * K
    free = [0.0] * K
    down = [0.0] * K
    struct = [0.0] * K
    ti = [0.0] * K
    lc = [0.0] * K
    occ_ip = [0.0] * K
    occ_rl = [0.0] * K
    rows: list[RolloverRow] = []
    detail_gens: dict[str, list[Generation]] = {}
    lease_up_all: dict[str, dict[str, float]] = {}
    struct_all: dict[str, dict[str, float]] = {}

    def add_rolled(gens: list[Generation], lp: LeasingParams, is_primary: bool, nra: float) -> None:
        for gen in gens:
            if gen.g == 0:
                continue
            for t in range(1, K + 1):
                steps = max(0, int(((t - 0.5) * m - gen.start) / 12))
                ov = overlap(gen.start, gen.expiry, t, m)
                base_roll[t - 1] += gen.area * gen.start_rent / 12.0 * (1.0 + lp.lease_escalation) ** steps * ov
                free[t - 1] += (gen.area * gen.start_rent / 12.0 * (1.0 + lp.lease_escalation) ** steps
                                * overlap(gen.start, min(gen.start + gen.free, gen.expiry), t, m))
                down[t - 1] += gen.area * lp.market_rent * G_mkt[t - 1] / 12.0 * overlap(gen.prev_expiry, gen.start, t, m)
                if is_primary:
                    occ_rl[t - 1] += gen.area * ov / (m * nra)
            assert gen.booked_period is not None
            ti[gen.booked_period - 1] += gen.ti
            lc[gen.booked_period - 1] += gen.lc

    def add_tail(gens: list[Generation], lp: LeasingParams) -> None:
        """The last lease of a chain expiring before the horizon with its successor starting past it: the space is
        vacant from that expiry to the horizon (downtime at market), though no generation is emitted for it."""
        if not gens:
            return
        last = gens[-1]
        if not math.isfinite(last.expiry) or last.expiry >= K * m:
            return
        for t in range(1, K + 1):
            down[t - 1] += last.area * lp.market_rent * G_mkt[t - 1] / 12.0 * overlap(last.expiry, K * m, t, m)

    for gkey, nra in groups.items():
        gcoh = [c for c in inp.cohorts if c.quantity_unit == gkey]
        is_primary = gkey == prim
        lease_up, structural = split_vacant(gcoh, nra, occ_star)
        lease_up_all[gkey], struct_all[gkey] = lease_up, structural
        for c in gcoh:
            lp = _params(inp, c.unit_type, unit_types, c.leasing_profile)
            if c.bucket == VACANT:
                lu = lease_up.get(c.unit_type, 0.0)
                st = structural.get(c.unit_type, 0.0)
                vac_u = sum(x.area for x in gcoh if x.bucket == VACANT and x.unit_type == c.unit_type)
                share = c.area / vac_u if vac_u > 0 else 0.0  # several VACANT cohorts of one type share pro rata
                gens = lease_up_generations(lu * share, lp, grid, g_mkt, g_lc)
                # lease-up that cannot start inside the horizon is vacant throughout, as the structural area
                st_all = st if gens else st + lu
                for t in range(1, K + 1):
                    struct[t - 1] += st_all * share * lp.market_rent * G_mkt[t - 1] / 12.0 * m
                add_rolled(gens, lp, is_primary, nra)
                add_tail(gens, lp)
                detail_gens[c.cohort_id] = gens
                for gen in gens:
                    rows.append(_row(c.cohort_id, c.unit_type, c.bucket, gen))
                continue
            gens = cohort_generations(c, lp, grid, g_mkt, g_lc)
            g0 = gens[0]
            g_ip = lp.in_place_escalation if c.escalation_pct is None else c.escalation_pct
            if c.rent_steps:
                # the suite's printed schedule (2026-11-23): each step's rent until the next, the last escalating
                # every 12 months from its start; from the lease start s0 (0 when in place) to expiry.  A lease not
                # started yet is vacant before s0 (turnover vacancy at market), as below
                s0, x0 = g0.start, g0.expiry
                st = c.rent_steps
                fr_end = min(s0 + c.free_rent_remaining, x0)
                for t in range(1, K + 1):
                    for j, step in enumerate(st):
                        lo = max(step.start_month, s0)
                        last = j == len(st) - 1
                        hi = x0 if last else min(st[j + 1].start_month, x0)
                        esc = (1.0 + g_ip) ** max(0, int(((t - 0.5) * m - step.start_month) / 12)) if last else 1.0
                        r = step.annual_rent / 12.0 * esc
                        base_g0[t - 1] += r * overlap(lo, hi, t, m)
                        if c.free_rent_remaining > 0:
                            free[t - 1] += r * overlap(lo, min(hi, fr_end), t, m)
                    if s0 > 0:
                        down[t - 1] += c.area * lp.market_rent * G_mkt[t - 1] / 12.0 * overlap(0.0, min(s0, x0), t, m)
                    if is_primary:
                        occ_ip[t - 1] += c.area * overlap(s0, x0, t, m) / (m * nra)
                add_rolled(gens, lp, is_primary, nra)
                add_tail(gens, lp)
                detail_gens[c.cohort_id] = gens
                for gen in gens:
                    rows.append(_row(c.cohort_id, c.unit_type, c.bucket, gen))
                continue
            if c.start_months is not None:
                # a lease not started yet (2026-11-23): vacant from 0 to s (turnover vacancy at market rent), then its
                # rent from s, escalating every 12 months from its start; free rent from s; not in place before s
                s0 = g0.start
                for t in range(1, K + 1):
                    steps = max(0, int(((t - 0.5) * m - s0) / 12))
                    rent_t = c.area * g0.start_rent / 12.0 * (1.0 + g_ip) ** steps
                    ov0 = overlap(s0, g0.expiry, t, m)
                    base_g0[t - 1] += rent_t * ov0
                    if c.free_rent_remaining > 0:
                        free[t - 1] += rent_t * overlap(s0, min(s0 + c.free_rent_remaining, g0.expiry), t, m)
                    down[t - 1] += c.area * lp.market_rent * G_mkt[t - 1] / 12.0 * overlap(0.0, min(s0, g0.expiry), t, m)
                    if is_primary:
                        occ_ip[t - 1] += c.area * ov0 / (m * nra)
                add_rolled(gens, lp, is_primary, nra)
                add_tail(gens, lp)
                detail_gens[c.cohort_id] = gens
                for gen in gens:
                    rows.append(_row(c.cohort_id, c.unit_type, c.bucket, gen))
                continue
            for t in range(1, K + 1):
                esc = escalation(g_ip, grid.year(t))
                ov0 = overlap(0.0, g0.expiry, t, m)
                base_g0[t - 1] += c.annual_rent / 12.0 * esc * ov0
                if c.free_rent_remaining > 0:
                    free[t - 1] += c.annual_rent / 12.0 * esc * overlap(0.0, min(c.free_rent_remaining, g0.expiry), t, m)
                if is_primary:
                    occ_ip[t - 1] += c.area * ov0 / (m * nra)
            add_rolled(gens, lp, is_primary, nra)
            add_tail(gens, lp)
            detail_gens[c.cohort_id] = gens
            for gen in gens:
                rows.append(_row(c.cohort_id, c.unit_type, c.bucket, gen))

    base = [x + y for x, y in zip(base_g0, base_roll)]
    tv = [x + y for x, y in zip(down, struct)]
    occ = [x + y for x, y in zip(occ_ip, occ_rl)]
    sched = RevenueSchedule(
        base_rent=tuple(base),
        free_rent=tuple(free),
        turnover_vacancy=tuple(tv),
        ti=tuple(ti),
        lc=tuple(lc),
        occupancy=tuple(occ),
        occ_in_place=tuple(occ_ip),
        occ_rolled=tuple(occ_rl),
        generations=tuple(rows),
        quantity=groups[prim],
    )
    return LeasedDetail(
        schedule=sched,
        base_rent_g0=base_g0,
        base_rent_rolled=base_roll,
        downtime_vacancy=down,
        structural_vacancy=struct,
        lease_up=lease_up_all,
        structural=struct_all,
        generations=detail_gens,
        group_quantity=groups,
    )


def _row(cohort_id: str, unit_type: str, bucket, gen: Generation) -> RolloverRow:  # noqa: ANN001
    finite = gen.expiry != float("inf")
    return RolloverRow(
        cohort_id=cohort_id,
        unit_type=unit_type,
        bucket=bucket,
        generation=gen.g,
        area=gen.area,
        start_month=gen.start,
        expiry_month=gen.expiry if finite else None,
        start_rent=gen.start_rent,
        renewal_prob=min(1.0, max(0.0, gen.p)),
        ti=gen.ti,
        lc=gen.lc,
        downtime_months=gen.downtime,
        term_months=gen.term,
        free_rent_months=gen.free,
        booked_period=gen.booked_period,
    )


def build(inp: EngineInput, grid: Grid, unit_types: tuple[str, ...] = ()) -> RevenueSchedule:
    """``LeasedRevenueBuilder``: the leased revenue schedule (B.2)."""
    return build_detail(inp, grid, unit_types).schedule


def in_place_revenue(inp: EngineInput) -> InPlaceRevenue:
    """Leased in-place revenue for B.8 (primary quantity group).

    ``rent`` = sum of occupied cohorts' annual contract rent (all groups);
    ``other_income`` = base-period other income at statement (unrestated) amounts.
    """
    groups = group_quantities(inp)
    prim = primary_group(groups)
    live = [c for c in inp.cohorts if c.bucket != VACANT and c.start_months is None]  # not started: not in place
    rent = sum(c.annual_rent for c in live)
    occupied = sum(c.area for c in live if c.quantity_unit == prim)
    q = groups[prim]
    other = sum(line.statement_amount for line in inp.other_income_lines)
    return InPlaceRevenue(
        rent=rent,
        other_income=other,
        occupied_quantity=occupied,
        quantity=q,
        occupancy=min(1.0, occupied / q) if q > 0 else 0.0,
    )


__all__ = ["LeasedDetail", "build", "build_detail", "group_quantities", "in_place_revenue", "primary_group"]
