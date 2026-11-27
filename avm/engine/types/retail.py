"""Retail module (B.14): leased kernel on SF, ``net`` recoveries (default efficiency 0.85).

Per-unit-type leasing sets: anchors and inline space carry their own
library rows.  A unit type with missing fields borrows from its parent
(``junior_anchor -> anchor``, ``pad -> inline``) and finally from ``inline``
(the type-level row).  ``anchor_renewal_probability`` (``Assumptions.extra``),
when resolved, sets the anchor renewal probability.  ``pct_rent_base``
(``extra``, $/yr) becomes a flat ``percentage_rent`` income line unless the
input already carries one.
"""

from __future__ import annotations

from avm.contracts import EngineInput, Grid, PropertyType, RecoveryStructure
from avm.engine.types.base import COMMON_FIELDS, LEASING_FIELDS, LeasedModule, extra_value, flat_line


class RetailModule(LeasedModule):
    """Strip / street retail (NPI ``Retail``)."""

    key = PropertyType.RETAIL
    recovery_structure_default = RecoveryStructure.NET
    ncreif_type = "Retail"
    ncreif_subtype = None
    unit_types = ("anchor", "junior_anchor", "inline", "pad")
    unit_type_parents = {"junior_anchor": "anchor", "pad": "inline"}
    fallback_unit_type = "inline"
    required_fields = COMMON_FIELDS + LEASING_FIELDS
    placeholder_defaults = {
        "renewal_probability": 0.65, "downtime_months": 9, "term_new_months": 60, "term_renewal_months": 60,
        "ti_new": 25, "ti_renewal": 5, "lc_new": 0.06, "lc_renewal": 0.03,
        "anchor.renewal_probability": 0.80, "anchor.downtime_months": 12, "anchor.term_new_months": 120,
        "anchor.term_renewal_months": 120, "anchor.ti_new": 15, "anchor.ti_renewal": 0,
        "reserve_rate": 0.25, "general_vacancy_pct": 0.07, "stabilized_occupancy": 0.93,
        "recovery_efficiency_default": 0.85,
    }  # fmt: skip

    def _unit_overrides(self, inp: EngineInput, u: str) -> dict[str, object]:
        sv = inp.assumptions.extra.get("anchor_renewal_probability")
        if u == "anchor" and sv is not None:
            return {"renewal_probability": sv}
        return {}

    def module_income_lines(self, inp: EngineInput, grid: Grid) -> dict[str, tuple[float, ...]]:
        """``percentage_rent`` = ``pct_rent_base * Delta`` (flat) when not already an input line."""
        out: dict[str, tuple[float, ...]] = {}
        codes = {l.code for l in inp.other_income_lines}
        pct = extra_value(inp, "pct_rent_base")
        if pct is not None and "percentage_rent" not in codes:
            out["percentage_rent"] = flat_line(pct, grid)
        return out


MODULE = RetailModule()
