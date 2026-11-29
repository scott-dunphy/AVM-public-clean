"""Tenant-by-tenant recoveries (2026-11-23, user: "build recoveries individually by tenant (not by suite but tenant)
and include that tenant recovery analysis within the spreadsheet so humans can audit and review it").

A tenant is its occupied suites pooled by name (``EngineInput.tenants``, built in ingest).  Each tenant's in-place
recoveries follow its cohorts' in-place clock: ``clock_j(t) = sum_c (A_jc / A_j) * overlap(0, x_c, t) / m`` (the
same generation-0 overlap that makes ``occ_in_place``).  Space that rolls is not the tenant any more: it recovers at
the building path's market terms (``rolled``).

Tenant on **building** terms (the rent roll gives none): the B.5 formula on its area share ``w_j = A_j / NRA``:
``net``: ``RecOpex_t * eff * w_j * clock_j``; ``base_year``: ``b * max(0, RecOpex_t - Stop_0 * Delta) * w_j * clock_j``;
``gross`` / ``none``: 0.  With every tenant on building terms the tenants add up to the building path's in-place
recoveries exactly, and the line equals ``recoveries.forward``.

Tenant on **rent-roll** terms (its own structure, share, stop or base year): share ``s_j`` = the printed pro rata
share, else ``w_j``; ``net``: ``RecOpex_t * s_j * clock_j``; ``base_year``: ``max(0, RecOpex_t - Stop_j * Delta) *
s_j * clock_j`` with ``Stop_j`` from (in order) the printed expense stop x NRA, the statement's pool of the base year,
the model's pool of that analysis year, the earliest known pool taken back at the year-1 opex growth rate, the
building stop; ``gross`` / ``none``: 0.

Calibration (the statement is the guide; 2026-11-23, as lease-by-lease models do it, by the stops, not by a
multiplier that would scale the growth of every excess and burn off as leases roll): a tenant's billed recoveries on
the rent roll give its stop (``RecOpex_base - billed / share``); the estimated stops (backcast, forward, building)
move by one solved ``shift`` until the tenants at ``RecOpex_base`` with every lease in place equal ``target`` =
``Reimb_hist / occ_hist x occ_rr``.  A residual factor ``k = target / Base`` (clamped to [``FACTOR_MIN``,
``FACTOR_MAX``]) covers what the stops cannot (net leases, stops at 0); 1 once the stops close the gap.

Tenant on a **printed recovery schedule** (``TenantTerms.recovery_steps``, 2026-11-23): its charges as printed, each
step until the next, the last held to the lease expiry, on each cohort's in-place window: ``sum_c (A_jc / A_j) sum_i
R_i / 12 * overlap(max(S_i, s_c), min(S_i+1, x_c), t)``.  Not calibrated: its bill in force at as-of (``F``) is taken
out of ``target``, it is left out of the base build, and ``in_place = k * Base + F``.

In place (direct cap): ``k * Base`` from the same build (``engine.run`` passes it to ``direct_cap.value``).

Pure: stdlib + ``avm.contracts`` + engine helpers.
"""

from __future__ import annotations

from datetime import date

from collections.abc import Sequence

from avm.contracts import (
    CohortBucket,
    QuantityUnit,
    EngineInput,
    GrowthKey,
    Grid,
    RecoverySource,
    RecoveryStructure,
    RevenueSchedule,
    TenantRecoveries,
    TenantRecoveryRow,
    TenantTerms,
)
from avm.engine import recoveries
from avm.engine.grid import overlap

FACTOR_MIN, FACTOR_MAX = 0.25, 4.0
"""Bounds of the calibration factor (outside them the tenant terms do not explain the statement: V-EN-19)."""
INF = float("inf")


def applies(inp: EngineInput) -> bool:
    """Tenant rows exist and the structure has a recovery line (unit kernels: RUBS, no tenants)."""
    s = RecoveryStructure(inp.recovery.structure)
    return bool(inp.tenants) and s is not RecoveryStructure.OTHER_INCOME and inp.property.nra_sf > 0


def covers(inp: EngineInput) -> bool:
    """The tenants' areas add up to every leased cohort's area (else the building path stands)."""
    got: dict[str, float] = {}
    for tn in inp.tenants:
        for c, a in tn.cohort_areas.items():
            got[c] = got.get(c, 0.0) + a
    suite_sf: dict[str, float] = {}
    for s in inp.rent_roll:
        if s.cohort_id is not None and not s.is_vacant:
            suite_sf[s.cohort_id] = suite_sf.get(s.cohort_id, 0.0) + s.area_sf
    for c in inp.cohorts:
        if c.bucket != CohortBucket.VACANT.value:  # a leased cohort, whatever its rent or expiry (code review)
            # tenants are in SF: an SF cohort's own area, a kW cohort's suites' SF (2026-11-23: data center in SF)
            want = c.area if c.quantity_unit is QuantityUnit.SF else suite_sf.get(c.cohort_id, 0.0)
            if abs(got.pop(c.cohort_id, 0.0) - want) > 0.5:
                return False
    return not any(a > 0.5 for a in got.values())


def any_own(inp: EngineInput) -> bool:
    """Some tenant carries rent-roll terms: only then does the tenant build change the numbers.  Never under an
    analyst's recovery-efficiency override (source ``override``): the override stands on the building path."""
    if inp.recovery.source is RecoverySource.OVERRIDE:
        return False
    return applies(inp) and covers(inp) and any(own_terms(tn, inp) for tn in inp.tenants)


def fixed(tn: TenantTerms) -> bool:
    """The tenant bills a printed recovery schedule (its charges, not a formula)."""
    return bool(tn.recovery_steps)


def fixed_in_force(tn: TenantTerms) -> float:
    """Annual recovery charges in force at as-of of a tenant on a printed schedule (0 for a lease not started)."""
    if not fixed(tn) or tn.starts_later:
        return 0.0
    # the first step is the charge in force at as-of (apply_schedule): a step between as-of and the analysis start
    # also sits at month 0 but is not billed yet (code review 2026-11-24)
    return tn.recovery_steps[0].annual_rent


def fixed_by_period(tn: TenantTerms, s0: dict, g0: dict, K: int, m: int) -> list[float]:
    """The printed charges per period on each of the tenant's cohorts' in-place windows (area-weighted)."""
    out = [0.0] * K
    st = tn.recovery_steps
    if tn.area <= 0:
        return out
    for c, a in tn.cohort_areas.items():
        lo0, hi0 = s0.get(c, 0.0), g0.get(c, 0.0)
        for i, step in enumerate(st):
            lo = max(step.start_month, lo0)
            hi = hi0 if i == len(st) - 1 else min(st[i + 1].start_month, hi0)
            for t in range(1, K + 1):
                out[t - 1] += a / tn.area * step.annual_rent / 12.0 * overlap(lo, hi, t, m)
    return out


def own_terms(tn: TenantTerms, inp: EngineInput) -> bool:
    """The rent roll gives the tenant terms of its own: a structure other than the building's, a base year, an expense
    stop, a pro rata share or a printed recovery schedule.  The building's own structure alone is building terms (same
    B.5 numbers)."""
    if fixed(tn):
        return True
    differs = tn.structure is not None and RecoveryStructure(tn.structure) is not RecoveryStructure(inp.recovery.structure)
    return differs or tn.base_year is not None or tn.expense_stop_psf is not None or tn.pro_rata_share is not None


def _structure(inp: EngineInput, tn: TenantTerms) -> RecoveryStructure:
    """The tenant's structure.  A gross lease printing a base year or an expense stop is full-service gross over that
    stop: the tenant pays its share of increases above it, i.e. ``base_year`` (2026-11-23: 301 E Colorado prints 45
    "gross" leases each with a base year; at gross they recovered nothing and the factor clamped at 4)."""
    s = RecoveryStructure(tn.structure) if tn.structure is not None else RecoveryStructure(inp.recovery.structure)
    if s in (RecoveryStructure.GROSS, RecoveryStructure.NONE):  # as ingest.assemble.effective_structure
        if tn.base_year is not None or tn.expense_stop_psf is not None:
            return RecoveryStructure.BASE_YEAR
        return RecoveryStructure.GROSS
    return s


def _share(inp: EngineInput, tn: TenantTerms, nra: float) -> float:
    if own_terms(tn, inp) and tn.pro_rata_share is not None:
        return tn.pro_rata_share
    return tn.area / nra


def history_pools(inp: EngineInput) -> dict[int, float]:
    """Each full statement year's recovery pool, on the base period's basis: the opex lines the engine pools
    (``recoveries.is_recoverable`` after overrides) times their gross-up factor at that year's occupancy."""
    out: dict[int, float] = {}
    lines = {ln.code.value: ln for ln in inp.opex_lines}
    for y, amounts in inp.recovery.opex_by_year.items():
        occ = inp.recovery.occupancy_by_year.get(y, inp.base_period.occupancy)
        out[int(y)] = sum(a * recoveries.gross_up_factor(inp, lines[c], occ) for c, a in amounts.items()
                          if c in lines and recoveries.is_recoverable(lines[c], inp))
    return out


def _calendar_months(inp: EngineInput, year: int) -> tuple[float, float]:
    """Calendar ``year`` as months from ``analysis_start`` ([a, a + 12))."""
    s = inp.analysis_start
    a = (year - s.year) * 12 - (s.month - 1) - (s.day - 1) / 30.0
    return a, a + 12.0


def _calendar_pool(inp: EngineInput, rec_opex: Sequence[float], grid: Grid, a: float, b: float) -> float | None:
    """The model's pool over months [a, b) (periods prorated by months); months before ``analysis_start`` at the
    base-period pool (a base year already under way at the start; code review).  ``None`` when the year ends before
    the start or runs past the projection."""
    if b <= 0 or b > grid.k * grid.m:
        return None
    before = max(0.0, min(b, 0.0) - a)  # months of the year before analysis_start
    return (before / 12.0 * recoveries.rec_opex_base(inp)
            + sum(rec_opex[t - 1] * overlap(max(a, 0.0), b, t, grid.m) / grid.m for t in range(1, grid.k + 1)))


def _majority_year(start: date, end: date) -> int:
    """The calendar year holding most of a period (its midpoint's year), as ``ingest.assemble._opex_by_year``."""
    return (start + (end - start) / 2).year


def tenant_stop(inp: EngineInput, tn: TenantTerms, nra: float, rec_opex: Sequence[float] | None = None,
                grid: Grid | None = None) -> tuple[float, str]:
    """Annual whole-building stop of a base-year tenant on rent-roll terms, and where it came from: the printed stop;
    the statement's pool of the base year (``statement_year``; the base period's own pool when the base year is the
    base period's); the model's pool of that calendar year (``projected``; none inside the hold when the base year
    starts after it); the next known pool taken back at the year-1 opex growth (``backcast``); the building stop."""
    if tn.expense_stop_psf is not None:
        return tn.expense_stop_psf * nra, "expense_stop"
    by = tn.base_year
    if by is None:
        return recoveries.base_stop(inp), "building"
    known = history_pools(inp)
    known.setdefault(_majority_year(inp.base_period.start, inp.base_period.end), recoveries.rec_opex_base(inp))
    if by in known:
        return known[by], "statement_year"
    if grid is not None:
        a, b = _calendar_months(inp, by)
        if a >= grid.n * grid.m:
            return INF, "projected"  # the base year starts after the hold: nothing over the stop inside it
        if rec_opex is not None:
            p = _calendar_pool(inp, rec_opex, grid, a, b)
            if p is not None:
                return p, "projected"
    sched = inp.assumptions.growth(GrowthKey.OPEX)
    g = sched.rate(1) if sched is not None else 0.0
    later = sorted(y for y in known if y > by)
    if later:
        y0 = later[0]
        return known[y0] / (1.0 + g) ** (y0 - by), "backcast"
    earlier = sorted(y for y in known if y < by)
    if earlier:  # a base year after the last statement year and before the projection: carried forward
        y0 = earlier[-1]
        return known[y0] * (1.0 + g) ** (by - y0), "forward"
    return recoveries.base_stop(inp), "building"


def _annual_at(inp: EngineInput, tn: TenantTerms, s: RecoveryStructure, share: float, stop: float | None,
               pool: float) -> float:
    """Annual recoveries of a tenant fully in place at an annual pool (uncalibrated)."""
    rc = inp.recovery
    if not own_terms(tn, inp):
        if s is RecoveryStructure.NET:
            return pool * rc.efficiency * share
        if s is RecoveryStructure.BASE_YEAR:
            return recoveries.stop_share(inp) * max(0.0, pool - recoveries.base_stop(inp)) * share
        return 0.0
    if s is RecoveryStructure.NET:
        return pool * share
    if s is RecoveryStructure.BASE_YEAR:
        return max(0.0, pool - (stop if stop is not None else INF)) * share
    return 0.0


ADJUSTABLE = ("backcast", "forward", "building")
"""Stop sources that are estimates: the calibration moves them.  Printed stops, statement-year, projected and billed
stops stay as found."""


def _target(inp: EngineInput, occ_rr: float) -> float | None:
    rc, bp = inp.recovery, inp.base_period
    reimb = rc.reimb_hist if rc.reimb_hist is not None else bp.recoveries
    occ_h = rc.occ_hist if rc.occ_hist is not None else bp.occupancy
    if reimb is None or not occ_h or occ_h <= 0:
        return None
    if rc.reimb_hist is None and rc.pass_through:  # the reported total includes the lines recovered on their own
        reimb -= recoveries.pass_through_base(inp) * occ_h
    return reimb / occ_h * occ_rr


def _calibration(inp: EngineInput, terms: list, nra: float):
    """Calibrate the tenants to the statement (2026-11-23, user agreed: as lease-by-lease models do, by the stops):

    1. ``target`` = statement recoveries / statement occupancy x rent-roll occupancy.
    2. Every own-terms base-year stop that is an estimate (``ADJUSTABLE``) moves by one amount ``shift``
       (``stop = MAX(0, estimate - shift)``), solved so the tenants at ``RecOpex_base`` equal ``target``.
    3. What the stops cannot close (net leases, stops at 0) is a residual factor ``k = target / base``, clamped.

    Returns (factor, raw residual factor, target, base build, rent-roll occupancy, shift, estimated base build,
    stops).  ``raw`` is None when uncalibrated (factor 1)."""
    pool = recoveries.rec_opex_base(inp)
    stops = [st for _, _, _, st, _ in terms]
    # a lease not started yet is not in the statement's recoveries or the roll's occupancy today (2026-11-23)
    occ_rr = sum(tn.area for tn, *_ in terms if not tn.starts_later) / nra

    def base_at(stps) -> float:  # tenants on a printed recovery schedule are not calibrated: left out
        return sum(_annual_at(inp, tn, s, sh, st, pool) for (tn, s, sh, _, _), st in zip(terms, stps)
                   if not tn.starts_later and not fixed(tn))

    est = base_at(stops)
    target = _target(inp, occ_rr) if any(own_terms(tn, inp) and not fixed(tn) for tn, *_ in terms) else None
    if target is not None:  # the scheduled tenants' bills are in the statement's recoveries: out of the target
        target -= sum(fixed_in_force(tn) for tn, *_ in terms)
        if target <= 0:  # the printed bills reach the statement's recoveries: nothing left to calibrate the rest to
            return 1.0, None, None, est, occ_rr, 0.0, None, stops
    if target is None:
        return 1.0, None, None, est, occ_rr, 0.0, None, stops
    adj = [i for i, (tn, s, _, st, src) in enumerate(terms)
           if own_terms(tn, inp) and s is RecoveryStructure.BASE_YEAR and src in ADJUSTABLE
           and st is not None and st != INF and not tn.starts_later and not fixed(tn)]  # only stops base_at sees
    shift = 0.0
    if adj:
        def moved(dl):
            out = list(stops)
            for i in adj:
                out[i] = max(0.0, stops[i] - dl)
            return out

        lo, hi = -pool, max(stops[i] for i in adj)  # every adjustable stop at the pool / at 0
        if base_at(moved(hi)) <= target:
            shift = hi
        elif base_at(moved(lo)) >= target:
            shift = lo
        else:
            for _ in range(200):  # base_at is continuous and non-decreasing in the shift
                mid = (lo + hi) / 2.0
                if base_at(moved(mid)) < target:
                    lo = mid
                else:
                    hi = mid
            shift = (lo + hi) / 2.0
        stops = moved(shift)
    base = base_at(stops)
    if base <= 0:
        return 1.0, None, target, base, occ_rr, shift, est, stops
    raw = target / base
    return min(FACTOR_MAX, max(FACTOR_MIN, raw)) * _scale(inp), raw, target, base, occ_rr, shift, est, stops


def _scale(inp: EngineInput) -> float:
    return 1.0 if inp.recovery.tenant_factor_scale is None else inp.recovery.tenant_factor_scale


def _terms(inp: EngineInput, nra: float, rec_opex: Sequence[float] | None, grid: Grid | None):
    out = []
    for tn in inp.tenants:
        s = _structure(inp, tn)
        stop = src = None
        share = _share(inp, tn, nra)
        if own_terms(tn, inp) and s is RecoveryStructure.BASE_YEAR:
            stop, src = tenant_stop(inp, tn, nra, rec_opex, grid)
            if src in ADJUSTABLE and tn.billed_recoveries is not None and share > 0 and not tn.starts_later:
                # what the tenant is billed now implies its stop (lease-by-lease practice when no abstract gives it);
                # its share of the lines recovered on their own (taxes) comes out of the bill first
                billed = max(0.0, tn.billed_recoveries - share * recoveries.pass_through_base(inp))
                stop, src = max(0.0, recoveries.rec_opex_base(inp) - billed / share), "billed"
        elif not own_terms(tn, inp) and s is RecoveryStructure.BASE_YEAR:
            stop, src = recoveries.base_stop(inp), "building"
        out.append((tn, s, share, stop, src))
    return out


def build(inp: EngineInput, grid: Grid, rec_opex: Sequence[float], rev: RevenueSchedule) -> TenantRecoveries | None:
    """Tenant rows, rolled space and the factor; ``None`` when the tenant build does not apply."""
    if not applies(inp) or not rev.generations or not covers(inp):
        return None
    K, m, d = grid.k, grid.m, grid.delta
    nra = inp.property.nra_sf  # tenant shares in SF, every type (a data center on kW too)
    qty = rev.quantity  # rolled space: the building path's quantity
    rc = inp.recovery
    bldg = RecoveryStructure(rc.structure)
    g0 = {g.cohort_id: (g.expiry_month if g.expiry_month is not None else INF)
          for g in rev.generations if g.generation == 0}
    s0 = {g.cohort_id: g.start_month or 0.0 for g in rev.generations if g.generation == 0}  # lease start (not yet: > 0)
    terms = _terms(inp, nra, rec_opex, grid)
    k, raw, target, base, occ_rr, shift, est, stops = _calibration(inp, terms, nra)
    estimated = [st for _, _, _, st, _ in terms]
    terms = [(tn, s, sh, st, src) for (tn, s, sh, _, src), st in zip(terms, stops)]
    b, stop0 = recoveries.stop_share(inp), recoveries.base_stop(inp)
    rows, mults = [], []
    for (tn, s, share, stop, src), st_est in zip(terms, estimated):
        clock = [sum(a * overlap(s0.get(c, 0.0), g0.get(c, 0.0), t, m) for c, a in tn.cohort_areas.items()) / (tn.area * m)
                 if tn.area > 0 else 0.0 for t in range(1, K + 1)]
        own = own_terms(tn, inp)
        if fixed(tn):  # printed recovery schedule: its charges as printed, never calibrated or shocked
            mults.append(1.0)
            rows.append(TenantRecoveryRow(
                tenant=tn.tenant, suite_ids=tn.suite_ids, area=tn.area, share=share, structure=s.value,
                terms="schedule", base_year=tn.base_year, billed=tn.billed_recoveries,
                base_annual=fixed_in_force(tn), by_period=tuple(fixed_by_period(tn, s0, g0, K, m))))
            continue
        mult = k if raw is not None else (_scale(inp) if own else 1.0)  # uncalibrated: shock on own-terms rows only
        mults.append(mult)
        vals = []
        for t in range(K):
            p = rec_opex[t]
            if s is RecoveryStructure.NET:
                v = p * (1.0 if own else rc.efficiency) * share * clock[t]
            elif s is RecoveryStructure.BASE_YEAR:
                st = stop if own else stop0
                v = (1.0 if own else b) * max(0.0, p - (st if st is not None else INF) * d) * share * clock[t]
            else:
                v = 0.0
            vals.append(mult * v)
        rows.append(TenantRecoveryRow(
            tenant=tn.tenant, suite_ids=tn.suite_ids, area=tn.area, share=share, structure=s.value,
            terms="rent_roll" if own else "building", base_year=tn.base_year,
            stop=stop if stop is not None and stop != INF else None, stop_source=src, billed=tn.billed_recoveries,
            stop_estimated=st_est if (own and s is RecoveryStructure.BASE_YEAR and src in ADJUSTABLE
                                      and st_est is not None and st_est != INF and not tn.starts_later) else None,
            base_annual=_annual_at(inp, tn, s, share, stop, recoveries.rec_opex_base(inp)), by_period=tuple(vals)))
    rolled = [0.0] * K
    if rc.market_structure:  # rolled space by its unit type's market structure
        rolled = recoveries.rolled(inp, grid, rec_opex, rev)
    elif bldg is RecoveryStructure.NET:
        rolled = [rec_opex[t] * rev.occ_rolled[t] * rc.eff_mkt for t in range(K)]
    elif bldg is RecoveryStructure.BASE_YEAR:
        for gen in rev.generations:
            if gen.generation == 0 or gen.booked_period is None:
                continue
            stop = rec_opex[gen.booked_period - 1]
            x = gen.expiry_month if gen.expiry_month is not None else INF
            for t in range(1, K + 1):
                ov = overlap(gen.start_month, x, t, m)
                if ov > 0:
                    rolled[t - 1] += b * max(0.0, rec_opex[t - 1] - stop) * (gen.area / qty) * ov / m
    note = None
    sched_ip = sum(fixed_in_force(tn) for tn, *_ in terms)
    if raw is None and sched_ip > 0 and any(own_terms(tn, inp) and not fixed(tn) for tn, *_ in terms):
        tgt = _target(inp, occ_rr)
        if tgt is not None and tgt - sched_ip <= 0:
            note = (f"not calibrated: the printed recovery schedules ({sched_ip:,.0f}) reach the statement's "
                    f"recoveries at rent-roll occupancy ({tgt:,.0f}); the other tenants' recoveries as computed (k = 1)")
    if raw is not None and not FACTOR_MIN <= raw <= FACTOR_MAX:
        note = f"calibration factor {raw:.2f} clamped to {min(FACTOR_MAX, max(FACTOR_MIN, raw)):.2f}"
    ip = sum(mu * r.base_annual for mu, r, (tn, *_) in zip(mults, rows, terms)
             if not tn.starts_later)  # = k x base build when calibrated
    return TenantRecoveries(tenants=tuple(rows), rolled=tuple(rolled), factor=k, factor_raw=raw, target=target,
                            base_build=base, stop_shift=shift, base_build_estimated=est if target is not None else None,
                            pass_through_base=recoveries.pass_through_base(inp),
                            occupancy=occ_rr, in_place=ip, note=note, drives=any_own(inp),
                            fixed_in_place=sched_ip)


def line(tr: TenantRecoveries) -> list[float]:
    """The ``recoveries`` line: tenants plus rolled space, per period."""
    K = len(tr.rolled)
    return [sum(r.by_period[t] for r in tr.tenants) + tr.rolled[t] for t in range(K)]


__all__ = ["FACTOR_MAX", "FACTOR_MIN", "any_own", "applies", "build", "covers", "fixed", "fixed_by_period",
           "fixed_in_force", "history_pools", "line", "own_terms", "tenant_stop"]
