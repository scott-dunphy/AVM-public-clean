"""Multifamily module (B.9, B.5 ``other_income``).

```
GPR_t  = sum n_u * mr_u * 12 * Delta * G(g_mkt, t)
LTL_t  = sum n_u * (mr_u - ip_u) * 12 * Delta * G(g_mkt, t) * max(0, 1 - mid_t / ltl_burnoff_months)
Vac_t  = (1 - occ_t) * (GPR_t - LTL_t)
Conc_t = concession_pct * (GPR_t - LTL_t - Vac_t)
base_rent = GPR - LTL - Vac;  free_rent = Conc;  turnover_vacancy = Vac
ti (turn cost) = turn_cost_per_unit * sum n_u * occ_t * turnover_rate * Delta * G(g_opex, t)
```
RUBS (B.5): ``utility_reimbursement_t = UtilOpex_t * occ_t * eff_util`` where
``UtilOpex_t`` is the B.4 projection of the ``utilities`` opex lines; it is an
other-income line (never recoveries) and supersedes any input
``utility_reimbursement`` line.  Fees are ordinary input income lines; when
there are none and ``other_income_per_unit`` ($/unit/month) is resolved, a
``fees`` line ``= other_income_per_unit * sum n_u * occ_t * 12 * Delta * G(other_income, t)`` is generated.
"""

from __future__ import annotations

from avm.contracts import EngineInput, Grid, GrowthKey, LineCode, PropertyType
from avm.engine.grid import midpoint
from avm.engine.types.base import growth_path, optional_value, required_value
from avm.engine.types.unit_kernel import UNIT_COMMON_FIELDS, UnitModule, market_growth, opex_line_path, total_units

RUBS_CODE = "utility_reimbursement"


class MultifamilyModule(UnitModule):
    """Apartments (NPI ``Residential`` / ``Residential: Apartment``)."""

    key = PropertyType.MULTIFAMILY
    ncreif_type = "Residential"
    ncreif_subtype = "Residential: Apartment"
    unit_types = ("studio", "1br", "2br", "3br", "other")
    required_fields = UNIT_COMMON_FIELDS + (
        "ltl_burnoff_months", "stab_months", "concession_pct", "turnover_rate", "turn_cost_per_unit",
    )  # fmt: skip
    placeholder_defaults = {
        "ltl_burnoff_months": 12, "stab_months": 12, "concession_pct": 0.01, "turnover_rate": 0.50,
        "turn_cost_per_unit": 1200, "reserve_rate": 300, "general_vacancy_pct": 0.05, "credit_loss_pct": 0.01,
        "stabilized_occupancy": 0.94, "mgmt_fee_pct": 0.03,
    }  # fmt: skip

    @staticmethod
    def rubs_active(inp: EngineInput) -> bool:
        return inp.recovery.eff_util is not None and any(l.code == LineCode.UTILITIES for l in inp.opex_lines)

    def superseded_income_codes(self, inp: EngineInput) -> frozenset[str]:
        return frozenset({RUBS_CODE}) if self.rubs_active(inp) else frozenset()

    def revenue_lines(self, inp: EngineInput, grid: Grid, occ: tuple[float, ...]) -> dict[str, object]:
        g = market_growth(inp, grid)
        g_opex = growth_path(inp, GrowthKey.OPEX, grid)
        burn = required_value(inp, "ltl_burnoff_months")
        conc = required_value(inp, "concession_pct")
        turnover = required_value(inp, "turnover_rate")
        turn_cost = required_value(inp, "turn_cost_per_unit")
        n = total_units(inp.unit_mix)
        gpr_y = sum(u.units * u.market_monthly * 12.0 for u in inp.unit_mix)
        ltl_y = sum(u.units * (u.market_monthly - u.in_place_monthly) * 12.0 for u in inp.unit_mix)
        gpr, ltl, vac, cnc, base, ti = [], [], [], [], [], []
        for i in range(grid.k):
            mid = midpoint(i + 1, grid.m)
            burn_f = 0.0 if burn <= 0 else max(0.0, 1.0 - mid / burn)
            gp = gpr_y * grid.delta * g[i]
            lt = ltl_y * grid.delta * g[i] * burn_f
            va = (1.0 - occ[i]) * (gp - lt)
            gpr.append(gp)
            ltl.append(lt)
            vac.append(va)
            base.append(gp - lt - va)
            cnc.append(conc * (gp - lt - va))
            ti.append(turn_cost * n * occ[i] * turnover * grid.delta * g_opex[i])
        lines: dict[str, tuple[float, ...]] = {}
        if self.rubs_active(inp):
            util = opex_line_path(inp, {LineCode.UTILITIES}, occ, grid)
            eff = inp.recovery.eff_util or 0.0
            lines[RUBS_CODE] = tuple(util[i] * occ[i] * eff for i in range(grid.k))
        per_unit = optional_value(inp, "other_income_per_unit", 0.0)
        if per_unit and not any(l.code != RUBS_CODE for l in inp.other_income_lines):
            g_oi = growth_path(inp, GrowthKey.OTHER_INCOME, grid)
            lines["fees"] = tuple(per_unit * n * occ[i] * 12.0 * grid.delta * g_oi[i] for i in range(grid.k))
        return {
            "base_rent": tuple(base), "free_rent": tuple(cnc), "turnover_vacancy": tuple(vac), "ti": tuple(ti),
            "gpr": tuple(gpr), "loss_to_lease": tuple(ltl), "other_income_lines": lines,
        }  # fmt: skip


MODULE = MultifamilyModule()
