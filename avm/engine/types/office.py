"""Office module (B.14): leased kernel on SF, ``base_year`` recoveries by default."""

from __future__ import annotations

from avm.contracts import PropertyType, RecoveryStructure
from avm.engine.types.base import COMMON_FIELDS, LEASING_FIELDS, LeasedModule


class OfficeModule(LeasedModule):
    """Office (NPI ``Office``; subtype from ``property.subtype`` at index resolution)."""

    key = PropertyType.OFFICE
    recovery_structure_default = RecoveryStructure.BASE_YEAR
    ncreif_type = "Office"
    ncreif_subtype = None
    unit_types = ("office", "retail", "storage")
    required_fields = COMMON_FIELDS + LEASING_FIELDS
    placeholder_defaults = {
        "renewal_probability": 0.65, "downtime_months": 9, "term_new_months": 84, "term_renewal_months": 60,
        "ti_new": 60, "ti_renewal": 20, "lc_new": 0.06, "lc_renewal": 0.03, "free_rent_new_months": 6,
        "free_rent_renewal_months": 3, "in_place_escalation_pct": 0.025, "reserve_rate": 0.35,
        "general_vacancy_pct": 0.10, "stabilized_occupancy": 0.88,
    }  # fmt: skip


MODULE = OfficeModule()
