"""Seniors housing module (B.9). Value is a going concern (real estate + business).

Unit types are care levels (``il``, ``al``, ``mc``), each with its own occupancy path:
```
occ_u,t         = occ_u,0 + (occ* - occ_u,0) * min(1, mid_t / stab_months)
base_rent_t     = sum n_u * occ_u,t * rate_u * 12 * Delta * G(rate_growth, t)      rate_u = in-place monthly rate
turnover_vacancy_t = sum n_u * (1 - occ_u,t) * rate_u * 12 * Delta * G(rate_growth, t)
care_t          = care_pct * base_rent_t                                         (supersedes input income lines)
community_fees_t = fee_per_move_in * sum n_u * occ_u,t * turnover_rate * Delta
```
Expenses use ``variable_share`` (default 0.45 on labor, dietary, utilities):
``variable_share_defaults`` gives the shares to apply and ``type_checks``
warns when those lines arrive with a zero share.
"""

from __future__ import annotations

from avm.contracts import EngineInput, EngineResult, Grid, GrowthKey, LineCode, PropertyType, Severity, ValidationFlag
from avm.contracts.inputs import SENIORS_MARGIN_BAND
from avm.engine.types.base import flag, growth_path, optional_value, required_value, year1_sum
from avm.engine.types.unit_kernel import UNIT_COMMON_FIELDS, UnitModule, ramp

CARE_CODE = "care"
FEES_CODE = "community_fees"
VARIABLE_LINES = (LineCode.PAYROLL, LineCode.DIETARY, LineCode.UTILITIES)
DEFAULT_VARIABLE_SHARE = 0.45
MARGIN_BAND = SENIORS_MARGIN_BAND


class SeniorsModule(UnitModule):
    """Seniors housing (NPI ``Seniors Housing``)."""

    key = PropertyType.SENIORS
    ncreif_type = "Seniors Housing"
    ncreif_subtype = None
    unit_types = ("il", "al", "mc")
    required_fields = UNIT_COMMON_FIELDS + ("rate_growth", "care_pct", "fee_per_move_in", "turnover_rate", "stab_months")
    placeholder_defaults = {
        "care_pct": 0.10, "turnover_rate": 0.40, "stab_months": 24, "reserve_rate": 400,
        "stabilized_occupancy": 0.88, "mgmt_fee_pct": 0.05, "variable_share_default": DEFAULT_VARIABLE_SHARE,
    }  # fmt: skip

    def superseded_income_codes(self, inp: EngineInput) -> frozenset[str]:
        return frozenset(l.code for l in inp.other_income_lines)

    def care_level_occupancy(self, inp: EngineInput, grid: Grid) -> dict[str, tuple[float, ...]]:
        """``occ_{u,t}`` per care level."""
        occ_star = required_value(inp, "stabilized_occupancy")
        stab = required_value(inp, "stab_months")
        out = {}
        for j, u in enumerate(inp.unit_mix):
            o0 = u.occupied_units / u.units if u.units else 0.0  # exact when the row carries an occupancy rate
            out[u.unit_type if u.unit_type not in out else f"{u.unit_type}#{j}"] = ramp(o0, occ_star, stab, grid)
        return out

    def revenue_lines(self, inp: EngineInput, grid: Grid, occ: tuple[float, ...]) -> dict[str, object]:
        g = growth_path(inp, GrowthKey.RATE, grid)
        levels = list(self.care_level_occupancy(inp, grid).values())
        care = required_value(inp, "care_pct")
        fee = required_value(inp, "fee_per_move_in")
        turnover = required_value(inp, "turnover_rate")
        base, vac, fees = [], [], []
        for i in range(grid.k):
            b = v = occupied = 0.0
            for u, path in zip(inp.unit_mix, levels, strict=True):
                b += u.units * path[i] * u.in_place_monthly * 12.0 * grid.delta * g[i]
                v += u.units * (1.0 - path[i]) * u.in_place_monthly * 12.0 * grid.delta * g[i]
                occupied += u.units * path[i]
            base.append(b)
            vac.append(v)
            fees.append(fee * occupied * turnover * grid.delta)
        return {
            "base_rent": tuple(base),
            "turnover_vacancy": tuple(vac),
            "other_income_lines": {CARE_CODE: tuple(care * b for b in base), FEES_CODE: tuple(fees)},
        }

    def variable_share_defaults(self, inp: EngineInput) -> dict[LineCode, float]:
        """Shares to apply to labor/dietary/utilities lines that arrive with ``variable_share`` 0."""
        share = optional_value(inp, "variable_share_default", DEFAULT_VARIABLE_SHARE)
        return {l.code: share for l in inp.opex_lines if l.code in VARIABLE_LINES and l.variable_share == 0.0}

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        flags = [flag(inp, "seniors housing value is a going concern (real estate + business)",
                      severity=Severity.INFO, field="property.property_type")]  # fmt: skip
        fixed = self.variable_share_defaults(inp)
        if fixed:
            names = ", ".join(c.value for c in fixed)
            flags.append(flag(inp, f"seniors expense lines with variable_share 0 ({names}); "
                                   f"B.9 default {next(iter(fixed.values())):.2f} expected",
                              field="opex_lines.variable_share", observed=0.0,
                              threshold=next(iter(fixed.values()))))  # fmt: skip
        noi, egi = year1_sum(res, "noi"), year1_sum(res, "egi")
        if noi is not None and egi:
            margin = noi / egi
            lo, hi = MARGIN_BAND
            if not lo <= margin <= hi:
                flags.append(flag(inp, f"seniors year-1 NOI margin {margin:.3f} outside [{lo:.2f}, {hi:.2f}]",
                                  field="noi_margin", observed=margin, threshold=lo if margin < lo else hi))  # fmt: skip
        return flags


MODULE = SeniorsModule()
