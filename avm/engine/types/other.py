"""Fallback module for property type ``other`` (H.2 #16; also where mixed use lands).

Mixed use is not modelled as one asset in v1 (H.3): the analyst enters the
dominant type.  Anything else registered as ``other`` runs the leased kernel
on SF with ``net`` recoveries and type-level house defaults, indexes at the
all-property national cut (``ncreif_all_property``), and warns on every loan.
"""

from __future__ import annotations

from avm.contracts import EngineInput, EngineResult, PropertyType, RecoveryStructure, ValidationFlag
from avm.engine.types.base import COMMON_FIELDS, LEASING_FIELDS, LeasedModule, flag


class OtherModule(LeasedModule):
    """Property type ``other`` / mixed-use fallback."""

    key = PropertyType.OTHER
    recovery_structure_default = RecoveryStructure.NET
    ncreif_type = "Other"
    ncreif_subtype = None
    ncreif_all_property = True
    """Index at all-property national (H.2 #16); ``ncreif_type`` is only the nearest NPI string."""
    unit_types = ("other", "office", "retail", "warehouse", "flex", "storage")
    fallback_unit_type = "other"
    required_fields = COMMON_FIELDS + LEASING_FIELDS

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        """Always warn: generic leased model with house defaults (H.2 #16)."""
        return [flag(inp, "property type 'other': generic leased model with house defaults, "
                          "indexed at all-property national; enter the dominant type for mixed use",
                     field="property.property_type")]  # fmt: skip


MODULE = OtherModule()
