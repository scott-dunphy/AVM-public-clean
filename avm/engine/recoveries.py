"""Forward recoveries (B.5).  The engine never recalibrates efficiency.

* ``net``: ``Rec_t = RecOpex_t · (occ_ip_t · eff + occ_roll_t · eff_mkt)``.
* ``base_year``: implied stop ``Stop_0 = RecOpex_base · (1 − eff)`` (annual,
  whole building, statement level).  In place:
  ``max(0, RecOpex_t − Stop_0·Δ) · occ_ip_t``.  Generation g >= 1 of a cohort:
  ``Stop = RecOpex_{per(s_g)}`` and
  ``b · max(0, RecOpex_t − Stop) · (A/NRA) · overlap(s_g, x_g, t)/m``.
* ``gross`` / ``none``: 0.
* ``recovery.market_structure`` (by unit type, 2026-11-23): rolled generations follow their unit type's market
  structure (``rolled_generation``), the in-place part the building's; empty = the formulas above.
* ``other_income`` (unit types): no recovery line; RUBS
  ``UtilOpex_t · occ_t · eff_util`` goes to other income
  ``utility_reimbursement`` (``rubs``).
* ``recovery.pass_through`` (2026-11-23): those lines (taxes billed net, on their own) are out of ``RecOpex`` and
  recover ``Rec_pt_t = sum_l Opex_l,t x e_l x w_t`` (``pass_through``): ``w_t`` = occupancy less rolled space whose
  market structure is stated gross / none.
* power pass-through: power lines are excluded from ``RecOpex``; the
  reimbursement line comes from the module (``RevenueSchedule.power_reimbursement``).

Calibrated stop (I1): when ``recovery.base_stop`` is set (from
``avm.calibration.recovery`` via ingest, appraisal stop as fallback) it is
``Stop_0``; ``recovery.stop_share`` (fit slope ``b``, default 1) scales the
base-year recoveries, in place ``b · max(0, RecOpex_t − Stop_0·Δ) · occ_ip_t``
and on rolled generations alike (one blended share, docs/RECOVERIES.md §9).
Without these fields ``b = 1`` and the formulas above are unchanged.

Recovery basis (docs/RECOVERIES.md §3): the pool the stop and efficiency were
calibrated on.  When ``recovery.gross_up_occupancy`` ``G`` is set (the
appraisal states a gross-up convention), each line ``l`` enters ``RecOpex``
times ``f_l(occ) = ((1 − v_l) + v_l · max(G, occ)) / ((1 − v_l) + v_l · occ)``,
``v_l`` = ``recovery.gross_up_shares[code]`` (0 when absent): projected lines
at the period's total occupancy ``occ_t``, the base-period statement at the
base-period occupancy.  Without ``G`` every factor is 1 (plain B.5 pool).

``RecOpex_base`` = sum of the *statement* amounts of recoverable fixed lines
times ``f_l(occ_base)`` (the base-period pool; equals
``recovery.rec_opex_hist`` when calibrated from the base-period statement).
The management fee is never in the pool (PLAN B.5, H.3).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from avm.contracts import EngineInput, Grid, LineCode, OpexLine, RecoveryStructure, RevenueSchedule
from avm.engine.grid import overlap


def is_recoverable(line: OpexLine, inp: EngineInput) -> bool:
    """In the recoverable pool: flagged recoverable, not the fee, not power under pass-through."""
    if not line.recoverable or line.pct_of_egi is not None:
        return False
    if inp.recovery.power_pass_through and line.code is LineCode.POWER:
        return False
    if line.code.value in inp.recovery.pass_through:
        return False
    return True


def pass_through_lines(inp: EngineInput) -> tuple[OpexLine, ...]:
    """Opex lines recovered on their own (``recovery.pass_through``), outside the pool."""
    pt = inp.recovery.pass_through
    return tuple(ln for ln in inp.opex_lines if ln.code.value in pt and ln.pct_of_egi is None)


def no_recovery_generations(inp: EngineInput, rev: RevenueSchedule) -> list:
    """Rolled generations whose unit type's market structure is stated ``gross`` or ``none``: they recover nothing,
    the lines recovered on their own included (2026-11-23, review).  Space on the model quantity only."""
    ms = inp.recovery.market_structure
    coh = {c.cohort_id: c for c in inp.cohorts}
    prim = primary_quantity_unit(inp)
    out = []
    for gen in rev.generations:
        c = coh.get(gen.cohort_id)
        if gen.generation == 0 or c is None or str(getattr(c.quantity_unit, "value", c.quantity_unit)) != prim:
            continue
        s = ms.get(c.unit_type)
        if s is not None and RecoveryStructure(s) in (RecoveryStructure.GROSS, RecoveryStructure.NONE):
            out.append(gen)
    return out


def pass_through_occupancy(inp: EngineInput, grid: Grid, rev: RevenueSchedule) -> list[float]:
    """Occupied share that pays the lines recovered on their own: ``occ_t`` less rolled space whose market structure
    is stated gross / none (``A/qty x months/m``)."""
    K, m = grid.k, grid.m
    w = list(rev.occupancy)
    for gen in no_recovery_generations(inp, rev):
        x = gen.expiry_month if gen.expiry_month is not None else float("inf")
        for t in range(1, K + 1):
            ov = overlap(gen.start_month, x, t, m)
            if ov > 0:
                w[t - 1] -= (gen.area / rev.quantity) * ov / m
    return [max(0.0, v) for v in w]


def pass_through(inp: EngineInput, grid: Grid, projected: Mapping[str, Sequence[float]],
                 rev: RevenueSchedule) -> list[float]:
    """``Rec_pt_t = sum_l Opex_l,t x e_l x w_t``, ``w_t`` = ``pass_through_occupancy`` (no gross-up: the share is
    fitted on the plain line)."""
    w = pass_through_occupancy(inp, grid, rev)
    out = [0.0] * grid.k
    for ln in pass_through_lines(inp):
        e = inp.recovery.pass_through[ln.code.value]
        vals = projected[ln.code.value]
        for t in range(grid.k):
            out[t] += vals[t] * w[t] * e
    return out


def pass_through_base(inp: EngineInput) -> float:
    """Annual pass-through recoveries at the base-period level, fully occupied: ``sum_l statement_l x e_l``."""
    return sum(ln.statement_amount * inp.recovery.pass_through[ln.code.value] for ln in pass_through_lines(inp))


def gross_up_factor(inp: EngineInput, line: OpexLine, occupancy: float) -> float:
    """``f_l(occ) = ((1 − v) + v · max(G, o)) / ((1 − v) + v · o)``, ``o = occ`` if ``occ > 0`` else 1; 1 without G.

    ``o = 1`` at zero occupancy makes the factor 1 (no 0/0 for a fully variable line); the workbook uses the
    same ``IF(occ > 0, occ, 1)`` row.
    """
    g = inp.recovery.gross_up_occupancy
    if g is None:
        return 1.0
    v = inp.recovery.gross_up_shares.get(line.code.value, 0.0)
    o = occupancy if occupancy > 0 else 1.0
    return ((1.0 - v) + v * max(g, o)) / ((1.0 - v) + v * o)


def rec_opex_base(inp: EngineInput) -> float:
    """``RecOpex_base``: statement amounts of the recoverable lines (annual), grossed up at base-period occupancy."""
    occ = inp.base_period.occupancy
    return sum(line.statement_amount * gross_up_factor(inp, line, occ) for line in inp.opex_lines if is_recoverable(line, inp))


def recoverable_pool(inp: EngineInput, projected: Mapping[str, Sequence[float]], k: int) -> list[float]:
    """Plain ``RecOpex_t`` from the projected fixed lines (no gross-up)."""
    out = [0.0] * k
    for line in inp.opex_lines:
        if is_recoverable(line, inp):
            vals = projected[line.code.value]
            for t in range(k):
                out[t] += vals[t]
    return out


def recovery_pool(inp: EngineInput, projected: Mapping[str, Sequence[float]], occupancy: Sequence[float]) -> list[float]:
    """``RecOpex_t`` on the recovery basis: each recoverable line times ``f_l(occ_t)``."""
    k = len(occupancy)
    out = [0.0] * k
    for line in inp.opex_lines:
        if is_recoverable(line, inp):
            vals = projected[line.code.value]
            for t in range(k):
                out[t] += vals[t] * gross_up_factor(inp, line, occupancy[t])
    return out


def forward(
    inp: EngineInput,
    grid: Grid,
    rec_opex: Sequence[float],
    rev: RevenueSchedule,
) -> list[float]:
    """``Recoveries_t`` by structure (B.5)."""
    K, m = grid.k, grid.m
    rc = inp.recovery
    s = RecoveryStructure(rc.structure)
    if rc.market_structure and s in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR, RecoveryStructure.GROSS,
                                     RecoveryStructure.NONE):
        ip = in_place_path(inp, grid, rec_opex, rev)
        ro = rolled(inp, grid, rec_opex, rev)
        return [ip[t] + ro[t] for t in range(K)]
    if s is RecoveryStructure.NET:
        return [rec_opex[t] * (rev.occ_in_place[t] * rc.efficiency + rev.occ_rolled[t] * rc.eff_mkt) for t in range(K)]
    if s is RecoveryStructure.BASE_YEAR:
        stop0 = base_stop(inp)
        b = stop_share(inp)
        out = [b * max(0.0, rec_opex[t] - stop0 * grid.delta) * rev.occ_in_place[t] for t in range(K)]
        nra = rev.quantity
        for gen in rev.generations:
            if gen.generation == 0 or gen.booked_period is None:
                continue
            stop = rec_opex[gen.booked_period - 1]
            x = gen.expiry_month if gen.expiry_month is not None else float("inf")
            for t in range(1, K + 1):
                ov = overlap(gen.start_month, x, t, m)
                if ov > 0:
                    out[t - 1] += b * max(0.0, rec_opex[t - 1] - stop) * (gen.area / nra) * ov / m
        return out
    return [0.0] * K


def market_structure_of(inp: EngineInput, unit_type: str | None) -> RecoveryStructure:
    """Recovery structure of a rolled lease of ``unit_type``: ``recovery.market_structure``, else ``structure``."""
    rc = inp.recovery
    got = rc.market_structure.get(unit_type) if unit_type is not None else None
    return RecoveryStructure(got) if got is not None else RecoveryStructure(rc.structure)


def primary_quantity_unit(inp: EngineInput) -> str:
    """The quantity group ``rev.quantity`` measures (kW when any cohort is in kW, else SF): as
    ``revenue_leased.primary_group``."""
    units = [str(getattr(c.quantity_unit, "value", c.quantity_unit)) for c in inp.cohorts]
    for u in ("kw", "sf"):
        if u in units:
            return u
    return units[0] if units else "sf"


def market_net_efficiency(inp: EngineInput) -> float:
    """Recovered share of the pool on rolled net space: ``eff_mkt`` on a net building; on any other building a net
    market lease recovers its full share (``eff_market`` when set, else 1)."""
    rc = inp.recovery
    if RecoveryStructure(rc.structure) is RecoveryStructure.NET:
        return rc.eff_mkt
    return rc.eff_market if rc.eff_market is not None else 1.0


def market_stop_share(inp: EngineInput) -> float:
    """``b`` on rolled base-year space: the calibrated share on a base-year building, else 1."""
    if RecoveryStructure(inp.recovery.structure) is RecoveryStructure.BASE_YEAR:
        return stop_share(inp)
    return 1.0


def in_place_path(inp: EngineInput, grid: Grid, rec_opex: Sequence[float], rev: RevenueSchedule) -> list[float]:
    """The in-place part of B.5 (generation 0) at the building structure."""
    K, rc = grid.k, inp.recovery
    s = RecoveryStructure(rc.structure)
    if s is RecoveryStructure.NET:
        return [rec_opex[t] * rev.occ_in_place[t] * rc.efficiency for t in range(K)]
    if s is RecoveryStructure.BASE_YEAR:
        stop0, b = base_stop(inp), stop_share(inp)
        return [b * max(0.0, rec_opex[t] - stop0 * grid.delta) * rev.occ_in_place[t] for t in range(K)]
    return [0.0] * K


def rolled_generation(inp: EngineInput, grid: Grid, rec_opex: Sequence[float], rev: RevenueSchedule, gen) -> list[float]:
    """One rolled generation (g >= 1) at its unit type's market structure (2026-11-23):
    net ``RecOpex_t x e_net x A/qty x months/m``; base year ``b x MAX(0, RecOpex_t - RecOpex_booked) x A/qty x
    months/m`` (the stop resets at the lease start, renewals included); gross 0."""
    K, m = grid.k, grid.m
    out = [0.0] * K
    if gen.generation == 0:
        return out
    coh = {c.cohort_id: c for c in inp.cohorts}.get(gen.cohort_id)
    if coh is not None and str(getattr(coh.quantity_unit, "value", coh.quantity_unit)) != primary_quantity_unit(inp):
        return out  # a secondary quantity group (data center SF next to kW) is not on rev.quantity (code review)
    s = market_structure_of(inp, coh.unit_type if coh is not None else None)
    x = gen.expiry_month if gen.expiry_month is not None else float("inf")
    q = rev.quantity
    if s is RecoveryStructure.NET:
        e = market_net_efficiency(inp)
        for t in range(1, K + 1):
            ov = overlap(gen.start_month, x, t, m)
            if ov > 0:
                out[t - 1] = rec_opex[t - 1] * e * (gen.area / q) * ov / m
    elif s is RecoveryStructure.BASE_YEAR and gen.booked_period is not None:
        b, stop = market_stop_share(inp), rec_opex[gen.booked_period - 1]
        for t in range(1, K + 1):
            ov = overlap(gen.start_month, x, t, m)
            if ov > 0:
                out[t - 1] = b * max(0.0, rec_opex[t - 1] - stop) * (gen.area / q) * ov / m
    return out


def rolled(inp: EngineInput, grid: Grid, rec_opex: Sequence[float], rev: RevenueSchedule) -> list[float]:
    """Every rolled generation at its unit type's market structure (``rolled_generation``)."""
    out = [0.0] * grid.k
    for gen in rev.generations:
        for t, v in enumerate(rolled_generation(inp, grid, rec_opex, rev, gen)):
            out[t] += v
    return out


def base_stop(inp: EngineInput) -> float:
    """``Stop_0`` (annual, whole building): calibrated ``recovery.base_stop``, else ``RecOpex_base · (1 − eff)``."""
    rc = inp.recovery
    if rc.base_stop is not None:
        return rc.base_stop
    return rec_opex_base(inp) * (1.0 - rc.efficiency)


def stop_share(inp: EngineInput) -> float:
    """Share ``b`` of leased area on pass-through leases (calibrated slope; 1 when absent)."""
    b = inp.recovery.stop_share
    return 1.0 if b is None else b


def in_place(inp: EngineInput, occupancy: float) -> float:
    """``Recoveries_ip`` (B.8): B.5 at as-of occupancy on the base-period pool (annual).

    ``net``: ``RecOpex_base · occ · eff``; ``base_year``:
    ``b · max(0, RecOpex_base − Stop_0) · occ`` (without a calibrated stop,
    ``b = 1`` and this equals the ``net`` number); others 0.
    """
    rc = inp.recovery
    s = RecoveryStructure(rc.structure)
    base = rec_opex_base(inp)
    pt = pass_through_base(inp) * occupancy
    if s is RecoveryStructure.NET:
        return base * occupancy * rc.efficiency + pt
    if s is RecoveryStructure.BASE_YEAR:
        return stop_share(inp) * max(0.0, base - base_stop(inp)) * occupancy + pt
    return pt


def utility_lines(inp: EngineInput) -> tuple[OpexLine, ...]:
    """Utility expense lines (code ``utilities``) for RUBS."""
    return tuple(line for line in inp.opex_lines if line.code is LineCode.UTILITIES and line.pct_of_egi is None)


def rubs(
    inp: EngineInput,
    projected: Mapping[str, Sequence[float]],
    occupancy: Sequence[float],
) -> list[float] | None:
    """``RUBS_t = UtilOpex_t · occ_t · eff_util`` for the ``other_income`` structure, else ``None``."""
    rc = inp.recovery
    if RecoveryStructure(rc.structure) is not RecoveryStructure.OTHER_INCOME or rc.eff_util is None:
        return None
    k = len(occupancy)
    util = [0.0] * k
    for line in utility_lines(inp):
        vals = projected[line.code.value]
        for t in range(k):
            util[t] += vals[t]
    return [util[t] * occupancy[t] * rc.eff_util for t in range(k)]


def power_in_place(inp: EngineInput) -> float:
    """In-place power reimbursement: power statement cost · eff_power · (1 + markup); 0 without pass-through."""
    rc = inp.recovery
    if not rc.power_pass_through:
        return 0.0
    cost = sum(line.statement_amount for line in inp.opex_lines if line.code is LineCode.POWER)
    eff = 1.0 if rc.eff_power is None else rc.eff_power
    markup = 0.0 if rc.power_markup is None else rc.power_markup
    return cost * eff * (1.0 + markup)


__all__ = [
    "base_stop",
    "forward",
    "gross_up_factor",
    "in_place",
    "is_recoverable",
    "power_in_place",
    "rec_opex_base",
    "pass_through",
    "pass_through_base",
    "pass_through_lines",
    "pass_through_occupancy",
    "recoverable_pool",
    "recovery_pool",
    "rubs",
    "stop_share",
    "utility_lines",
]
