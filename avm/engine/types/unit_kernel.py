"""Unit-occupancy kernel (B.9): shared pieces for multifamily, self storage and seniors.

Per unit type ``u``: ``n_u`` units, ``o_u`` occupied, ``ip_u`` in-place and
``mr_u`` market rent ($/unit/month), from ``EngineInput.unit_mix``.
```
occ_0 = sum o_u / sum n_u
occ_t = occ_0 + (occ* - occ_0) * min(1, mid_t / stab_months)     mid_t = (t - 0.5) m
```
``stab_months <= 0`` means stabilized from period 1.  ``UnitModule`` supplies
the protocol attributes, the in-place revenue (occupied units x in-place rent
x 12 plus base-period other income, unrestated) and the schedule assembly;
each type implements ``revenue_lines``.
"""

from __future__ import annotations

from typing import ClassVar, Literal

from avm.contracts import (
    EngineInput,
    Grid,
    GrowthKey,
    InPlaceRevenue,
    LineCode,
    RecoveryStructure,
    RevenueSchedule,
    UnitTypeRow,
)
from avm.engine import opex
from avm.engine.grid import midpoint
from avm.engine.types.base import COMMON_FIELDS, BaseModule, growth_path, required_value

UNIT_COMMON_FIELDS: tuple[str, ...] = COMMON_FIELDS


def ramp(occ0: float, occ_star: float, stab_months: float, grid: Grid) -> tuple[float, ...]:
    """Linear occupancy path from ``occ0`` to ``occ_star`` over ``stab_months`` (period midpoints)."""
    out = []
    for t in range(1, grid.k + 1):
        f = 1.0 if stab_months <= 0 else min(1.0, midpoint(t, grid.m) / stab_months)
        out.append(occ0 + (occ_star - occ0) * f)
    return tuple(out)


def total_units(mix: tuple[UnitTypeRow, ...]) -> int:
    return sum(u.units for u in mix)


def occ0(mix: tuple[UnitTypeRow, ...]) -> float:
    """``occ_0`` = occupied / units (0 when there are no units)."""
    n = total_units(mix)
    return sum(u.occupied_units for u in mix) / n if n else 0.0


def occupancy_path(inp: EngineInput, grid: Grid) -> tuple[float, ...]:
    """Aggregate ``occ_t`` (B.9)."""
    return ramp(occ0(inp.unit_mix), required_value(inp, "stabilized_occupancy"),
                required_value(inp, "stab_months"), grid)  # fmt: skip


def opex_line_path(inp: EngineInput, codes: set[LineCode], occ: tuple[float, ...], grid: Grid) -> tuple[float, ...]:
    """Projected opex (B.4 fixed-amount formula) summed over lines with ``code`` in ``codes``.

    Each line is the engine's own projection (``opex.project_line``), so the
    module's RUBS reimburses exactly the utilities expense in the cash flow.
    """
    out = [0.0] * grid.k
    for line in opex.fixed_lines(inp):
        if line.code not in codes:
            continue
        vals = opex.project_line(line, inp, grid, occ)
        for i in range(grid.k):
            out[i] += vals[i]
    return tuple(out)


class UnitModule(BaseModule):
    """Unit-kernel module base (B.9)."""

    kernel: ClassVar[Literal["leased", "unit"]] = "unit"
    quantity_unit: ClassVar[Literal["sf", "unit", "kw"]] = "unit"
    recovery_structure_default: ClassVar[RecoveryStructure] = RecoveryStructure.OTHER_INCOME

    def revenue_lines(self, inp: EngineInput, grid: Grid, occ: tuple[float, ...]) -> dict[str, object]:
        """Type-specific ``RevenueSchedule`` fields (at least base_rent, turnover_vacancy)."""
        raise NotImplementedError

    def reserve_quantity(self, inp: EngineInput) -> float:
        """Quantity the reserve rate applies to (units; storage overrides with SF)."""
        return float(total_units(inp.unit_mix) or inp.property.unit_count or 1)

    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule:
        if not inp.unit_mix:
            raise ValueError(f"{self.key.value}: unit kernel needs EngineInput.unit_mix")
        occ = occupancy_path(inp, grid)
        zeros = (0.0,) * grid.k
        fields: dict[str, object] = {
            "free_rent": zeros, "ti": zeros, "lc": zeros, "other_income_lines": {},
            "occupancy": occ, "occ_in_place": occ, "occ_rolled": zeros, "generations": (),
            "quantity": self.reserve_quantity(inp),
        }  # fmt: skip
        fields.update(self.revenue_lines(inp, grid, occ))
        fields.setdefault("superseded_income_codes", tuple(sorted(self.superseded_income_codes(inp))))
        return RevenueSchedule.model_validate(fields)

    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue:
        """Occupied units x in-place rent x 12; base other income (statement amounts)."""
        rent = sum(u.occupied_units * u.in_place_monthly * 12.0 for u in inp.unit_mix)
        other = sum(l.statement_amount for l in inp.other_income_lines)
        n = total_units(inp.unit_mix) or inp.property.unit_count or 1
        occupied = sum(u.occupied_units for u in inp.unit_mix)
        return InPlaceRevenue(
            rent=rent,
            other_income=other,
            occupied_quantity=occupied,
            quantity=n,
            occupancy=min(1.0, occupied / n),
            components={"contract_rent": rent, "other_income_base": other},
        )


def market_growth(inp: EngineInput, grid: Grid) -> tuple[float, ...]:
    return growth_path(inp, GrowthKey.MARKET_RENT, grid)


__all__ = [
    "UNIT_COMMON_FIELDS",
    "UnitModule",
    "market_growth",
    "occ0",
    "occupancy_path",
    "opex_line_path",
    "ramp",
    "total_units",
]
