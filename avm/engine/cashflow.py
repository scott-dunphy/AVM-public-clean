"""Vacancy, credit loss, EGI, opex, NOI and cash flow (B.3, B.4, B.6).

```
Basis_t = PotentialRent_t + Recoveries_t + PowerReimb_t + OtherIncome_t
GV_t    = max(0, gv · Basis_t − TurnoverVac_t)
CL_t    = cl · (Basis_t − TurnoverVac_t)
EGI_t   = BaseRent_t − FreeRent_t + Recoveries_t + PowerReimb_t + OtherIncome_t − GV_t − CL_t
Opex_t  = Σ fixed lines + Fee_t,  Fee_t = φ · EGI_t
NOI_t   = EGI_t − Opex_t
CF_t    = NOI_t − TI_t − LC_t − Reserves_t − CapItems_t
```
Power reimbursement (data center, B.5) is a revenue line beside recoveries,
so it is inside ``Basis`` and ``EGI`` (B.3 does not list it; this is the
engine's reading).  ``OtherIncome_t`` = projected input lines
(``base · Δ · G(key, t)``) + module lines + RUBS.  When RUBS is computed
(``other_income`` structure with ``eff_util``), an input line coded
``utility_reimbursement`` is replaced by it, not added.  When the module
already supplies a ``utility_reimbursement`` line (WP2 multifamily), the
module's line is used and the engine computes no RUBS.

Ownership (I1, docs/CONTRACT_CHANGES.md): input lines whose code is in
``RevenueSchedule.superseded_income_codes`` are not projected (the module
models that income: storage ancillary, seniors care, multifamily RUBS).
RUBS is the module's when it emits the line, else the engine's (B.5
``other_income`` structure).  Power: the module owns the reimbursement line
(``RevenueSchedule.power_reimbursement``); the engine owns the ``power``
opex line (scaled by leased SF, ``RevenueSchedule.power_scale``) and its exclusion from the recoverable pool.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from dataclasses import dataclass

from avm.contracts import EngineInput, Grid, RevenueSchedule, TenantRecoveries
from avm.engine import capital, opex, recoveries, tenant_recoveries
from avm.engine.growth import growth_path

RUBS_CODE = "utility_reimbursement"


@dataclass
class CashFlow:
    """Projected schedule lines (each of length K) in C.10 order (without discounting)."""

    lines: dict[str, list[float]]
    noi: list[float]
    cash_flow: list[float]
    reserves: list[float]
    tenants: TenantRecoveries | None = None


def other_income(
    inp: EngineInput,
    grid: Grid,
    rev: RevenueSchedule,
    rubs: list[float] | None,
    *,
    module_rubs: bool = False,
) -> dict[str, list[float]]:
    """``code -> per-period other income``: input lines, module lines and RUBS.

    RUBS computed by the engine or supplied by the module supersedes an input
    ``utility_reimbursement`` line.
    """
    out: dict[str, list[float]] = {}
    superseded = set(rev.superseded_income_codes)
    for line in inp.other_income_lines:
        if (rubs is not None or module_rubs) and line.code == RUBS_CODE:
            continue
        if line.code in superseded:
            continue
        G = growth_path(inp.assumptions.growth(line.growth_key), grid)
        out[line.code] = [line.base_amount * grid.delta * G[t] for t in range(grid.k)]
    for code, vals in rev.other_income_lines.items():
        if code in out:
            out[code] = [a + b for a, b in zip(out[code], vals)]
        else:
            out[code] = list(vals)
    if rubs is not None:
        if RUBS_CODE in out:
            out[RUBS_CODE] = [a + b for a, b in zip(out[RUBS_CODE], rubs)]
        else:
            out[RUBS_CODE] = list(rubs)
    return out


def build(inp: EngineInput, grid: Grid, rev: RevenueSchedule) -> CashFlow:
    """All B.3-B.6 lines from a revenue schedule."""
    K = grid.k
    if rev.k != K:
        raise ValueError(f"revenue schedule has {rev.k} periods, grid has {K}")
    a = inp.assumptions
    occ = list(rev.occupancy)
    projected = opex.project(inp, grid, occ, power_scale=opex.power_scale(inp, rev.power_scale))
    rec_pool = recoveries.recoverable_pool(inp, projected, K)
    rec_pool_g = recoveries.recovery_pool(inp, projected, occ)  # = rec_pool without a gross-up convention
    rec = recoveries.forward(inp, grid, rec_pool_g, rev)
    tenants = tenant_recoveries.build(inp, grid, rec_pool_g, rev)
    if tenants is not None and tenants.drives:
        rec = tenant_recoveries.line(tenants)  # tenant by tenant (2026-11-23); equal to forward on building terms
    rec_pt = recoveries.pass_through(inp, grid, projected, rev) if inp.recovery.pass_through else None
    if rec_pt is not None:  # lines recovered on their own (taxes), outside the pool
        rec = [rec[t] + rec_pt[t] for t in range(K)]
    has_power = rev.power_reimbursement is not None or inp.recovery.power_pass_through
    power = list(rev.power_reimbursement) if rev.power_reimbursement is not None else [0.0] * K
    module_rubs = RUBS_CODE in rev.other_income_lines
    rubs = None if module_rubs else recoveries.rubs(inp, projected, occ)
    oi = other_income(inp, grid, rev, rubs, module_rubs=module_rubs)
    oi_total = [sum(v[t] for v in oi.values()) for t in range(K)]

    base, free, tv = list(rev.base_rent), list(rev.free_rent), list(rev.turnover_vacancy)
    potential = [base[t] + tv[t] for t in range(K)]
    gv_pct, cl_pct = a.general_vacancy_pct.value, a.credit_loss_pct.value
    basis = [potential[t] + rec[t] + power[t] + oi_total[t] for t in range(K)]
    gv = [max(0.0, gv_pct * basis[t] - tv[t]) for t in range(K)]
    cl = [cl_pct * (basis[t] - tv[t]) for t in range(K)]
    egi = [base[t] - free[t] + rec[t] + power[t] + oi_total[t] - gv[t] - cl[t] for t in range(K)]
    phi = opex.fee_pct(inp)
    fee = [phi * max(0.0, e) for e in egi]  # a negative EGI (deep vacancy, free rent) earns no fee, never pays one
    fixed_total = [sum(v[t] for v in projected.values()) for t in range(K)]
    total_opex = [fixed_total[t] + fee[t] for t in range(K)]
    noi = [egi[t] - total_opex[t] for t in range(K)]
    ti, lc = list(rev.ti), list(rev.lc)
    res = capital.reserves(inp, grid, rev.quantity)
    capi = capital.capital_items(inp, grid)
    cf = [noi[t] - ti[t] - lc[t] - res[t] - capi[t] for t in range(K)]

    lines: dict[str, list[float]] = {
        "potential_rent": potential,
        "turnover_vacancy": tv,
        "base_rent": base,
        "free_rent": free,
        "recoveries": rec,
    }
    if has_power:
        lines["power_reimbursement"] = power
    for code, vals in oi.items():
        lines[f"other_income.{code}"] = vals
    lines["general_vacancy"] = gv
    lines["credit_loss"] = cl
    lines["egi"] = egi
    for code, vals in projected.items():
        lines[f"opex.{code}"] = vals
    lines["management_fee"] = fee
    lines["total_opex"] = total_opex
    lines["recoverable_opex"] = rec_pool
    if inp.recovery.gross_up_occupancy is not None:
        lines["recoverable_opex_grossed"] = rec_pool_g
    if rec_pt is not None:
        lines["recoveries_pass_through"] = rec_pt  # memo: inside "recoveries"
    lines["noi"] = noi
    lines["ti"] = ti
    lines["lc"] = lc
    lines["reserves"] = res
    lines["capital_items"] = capi
    lines["cash_flow"] = cf
    lines["occupancy"] = occ
    lines["occ_in_place"] = list(rev.occ_in_place)
    lines["occ_rolled"] = list(rev.occ_rolled)
    if rev.gpr is not None:
        lines["gpr"] = list(rev.gpr)
    if rev.loss_to_lease is not None:
        lines["loss_to_lease"] = list(rev.loss_to_lease)
    return CashFlow(lines=lines, noi=noi, cash_flow=cf, reserves=res, tenants=tenants)


__all__ = ["CashFlow", "RUBS_CODE", "build", "other_income"]
