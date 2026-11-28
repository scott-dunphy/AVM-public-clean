"""Hotel module (B.9 unit kernel). Value is a going concern (real estate + business), like seniors.

One carrier unit type, ``hotel_keys``: ``units`` = rooms (keys), ``occupied`` = keys x occupancy at the base period,
``in_place_monthly`` = ADR x 365 / 12 (ADR is the statement rooms revenue over sold room nights).  So the kernel's
in-place and unit formulas read as rooms revenue:

```
occ_t           = occ_0 + (occ* - occ_0) * min(1, mid_t / stab_months)          (unit kernel ramp)
base_rent_t     = n * occ_t * ADR_0 * 365 * Delta * G(rate_growth, t)            ADR_0 * 365 = in_place_monthly * 12
turnover_vacancy_t = n * (1 - occ_t) * ADR_0 * 365 * Delta * G(rate_growth, t)   unsold rooms
```
The occupancy is the room-night occupancy of the statement period (``UnitTypeRow.occupancy_rate``, exact; ``occupied``
is its rounded room count), never a lease occupancy: a hotel has no tenants, no TI, no leasing commissions and no free
rent (the unit kernel's zeros).  The row is built by ``avm.ingest.hotel`` from the loan package's hotel section.

Phase A: other departments (F&B, telephone, parking, spa, other) and expenses use the statement lines as the
base-period amounts (the engine grows them as it does any statement line).  Phase B adds the department ratios,
undistributed and fixed-cost detail, percent-of-revenue reserve, franchise fee on rooms revenue and incentive fee.
"""

from __future__ import annotations

from avm.contracts import EngineInput, EngineResult, Grid, GrowthKey, PropertyType, Severity, ValidationFlag
from avm.engine.types.base import flag, growth_path, required_value
from avm.engine.types.unit_kernel import UNIT_COMMON_FIELDS, UnitModule

DAYS_PER_YEAR = 365.0


class HotelModule(UnitModule):
    """Hotel (NCREIF ``Hotel``; no NCREIF hotel index is used, user 2026-11-27)."""

    key = PropertyType.HOTEL
    ncreif_type = "Hotel"
    ncreif_subtype = None
    unit_types = ("hotel_keys",)
    required_fields = UNIT_COMMON_FIELDS + ("rate_growth", "stab_months")

    def superseded_income_codes(self, inp: EngineInput) -> frozenset[str]:
        return frozenset()

    def revenue_lines(self, inp: EngineInput, grid: Grid, occ: tuple[float, ...]) -> dict[str, object]:
        g = growth_path(inp, GrowthKey.RATE, grid)
        base, vac = [], []
        for i in range(grid.k):
            b = v = 0.0
            for u in inp.unit_mix:
                night = u.in_place_monthly * 12.0 * grid.delta * g[i]  # ADR x 365 x Delta x growth, per room
                b += u.units * occ[i] * night
                v += u.units * (1.0 - occ[i]) * night
            base.append(b)
            vac.append(v)
        return {"base_rent": tuple(base), "turnover_vacancy": tuple(vac), "other_income_lines": {}}

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        return [flag(inp, "hotel value is a going concern (real estate + business)",
                     severity=Severity.INFO, field="property.property_type")]  # fmt: skip


MODULE = HotelModule()
