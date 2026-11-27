"""Industrial module (B.14): leased kernel on SF, ``net`` recoveries (default efficiency 0.95).

``clear_height_ft`` and ``office_finish_pct`` are information only (``Assumptions.extra``).
"""

from __future__ import annotations

from avm.contracts import PropertyType, RecoveryStructure
from avm.engine.types.base import COMMON_FIELDS, LEASING_FIELDS, LeasedModule


class IndustrialModule(LeasedModule):
    """Industrial (NPI ``Industrial``)."""

    key = PropertyType.INDUSTRIAL
    recovery_structure_default = RecoveryStructure.NET
    ncreif_type = "Industrial"
    ncreif_subtype = None
    unit_types = ("warehouse", "flex", "office")
    unit_type_parents = {"flex": "warehouse", "office": "warehouse"}
    required_fields = COMMON_FIELDS + LEASING_FIELDS
    placeholder_defaults = {
        "renewal_probability": 0.70, "downtime_months": 6, "term_new_months": 60, "term_renewal_months": 60,
        "ti_new": 4, "ti_renewal": 1, "lc_new": 0.06, "lc_renewal": 0.03, "free_rent_new_months": 2,
        "free_rent_renewal_months": 0, "in_place_escalation_pct": 0.03, "reserve_rate": 0.15,
        "general_vacancy_pct": 0.05, "stabilized_occupancy": 0.95, "recovery_efficiency_default": 0.95,
    }  # fmt: skip


MODULE = IndustrialModule()
