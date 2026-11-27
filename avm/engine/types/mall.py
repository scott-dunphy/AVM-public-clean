"""Mall module (B.14): retail set plus mall specifics.

* NRA excludes anchor-owned area: ``PropertyFacts.nra_sf`` is the owned
  GLA and ``anchor_owned_sf`` is information only.  Quantity, occupancy and
  reserves all use ``nra_sf``; a rent roll whose area exceeds it (anchor-owned
  boxes left in) raises V-EN-12.
* ``specialty_leasing_income`` (``extra``, $/yr at year-1 level) becomes a
  ``specialty_leasing`` line grown at the other-income schedule, unless the
  input already has that line; ``pct_rent_base`` as for retail.
* ``sales_psf`` / ``occupancy_cost_ceiling`` are a check only: V-EN-12 warns
  when year-1 (base rent + recoveries) / (sales_psf x occupied SF) exceeds the ceiling.
"""

from __future__ import annotations

from avm.contracts import EngineInput, EngineResult, Grid, GrowthKey, PropertyType, ValidationFlag
from avm.engine.types.base import extra_value, flag, flat_line, growth_path, occupied_cohorts, year1_sum
from avm.engine.types.retail import RetailModule


class MallModule(RetailModule):
    """Enclosed mall (NPI ``Retail`` / ``Retail: Mall``)."""

    key = PropertyType.MALL
    ncreif_type = "Retail"
    ncreif_subtype = "Retail: Mall"
    unit_types = ("anchor", "inline", "food_court", "kiosk", "outparcel")
    unit_type_parents = {"food_court": "inline", "kiosk": "inline", "outparcel": "inline"}
    fallback_unit_type = "inline"
    placeholder_defaults = {
        "renewal_probability": 0.60, "downtime_months": 12, "term_new_months": 60, "term_renewal_months": 60,
        "ti_new": 40, "ti_renewal": 10, "reserve_rate": 0.50, "general_vacancy_pct": 0.10,
        "stabilized_occupancy": 0.88, "recovery_efficiency_default": 0.70,
    }  # fmt: skip

    def module_income_lines(self, inp: EngineInput, grid: Grid) -> dict[str, tuple[float, ...]]:
        out = super().module_income_lines(inp, grid)
        codes = {l.code for l in inp.other_income_lines}
        spec = extra_value(inp, "specialty_leasing_income")
        if spec is not None and "specialty_leasing" not in codes:
            out["specialty_leasing"] = flat_line(spec, grid, growth_path(inp, GrowthKey.OTHER_INCOME, grid))
        return out

    def occupancy_cost(self, inp: EngineInput, res: EngineResult) -> float | None:
        """Year-1 (base rent + recoveries) / (sales_psf x occupied SF); ``None`` without sales."""
        sales_psf = inp.assumptions.sales_psf
        if sales_psf is None or sales_psf.value <= 0:
            return None
        rent = year1_sum(res, "base_rent")
        if rent is not None and res.schedule is not None:
            rec = year1_sum(res, "recoveries") or 0.0
            occ = [v for p, v in zip(res.schedule.periods, res.schedule.lines.get("occupancy", ()), strict=False)
                   if p.year == 1]  # fmt: skip
            occupied_sf = (sum(occ) / len(occ) if occ else 0.0) * inp.property.nra_sf
        else:
            rent = sum(c.annual_rent for c in occupied_cohorts(inp.cohorts))
            rec = res.in_place.rev_components.get("recoveries", 0.0) if res.in_place else 0.0
            occupied_sf = sum(c.area for c in occupied_cohorts(inp.cohorts))
        if occupied_sf <= 0:
            return None
        return (rent + rec) / (sales_psf.value * occupied_sf)

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        flags: list[ValidationFlag] = []
        ceiling = inp.assumptions.occupancy_cost_ceiling
        oc = self.occupancy_cost(inp, res)
        if ceiling is not None and oc is not None and oc > ceiling.value:
            flags.append(flag(inp, f"mall occupancy cost {oc:.4f} above ceiling {ceiling.value:.4f}",
                              field="occupancy_cost", observed=oc, threshold=ceiling.value))  # fmt: skip
        area = sum(c.area for c in inp.cohorts)
        if area > inp.property.nra_sf * (1 + 1e-9):
            flags.append(flag(inp, "rent-roll area exceeds mall NRA (anchor-owned area must be excluded)",
                              field="property.nra_sf", observed=area, threshold=inp.property.nra_sf))  # fmt: skip
        return flags


MODULE = MallModule()
