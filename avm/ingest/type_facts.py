"""Static per-type facts ingest needs from B.14.

The authoritative values live on the engine's ``PropertyTypeModule``
(``avm.engine.types``, WP2), which ingest may not import (A.2).  This table
mirrors B.14 and can be replaced per call (``build_engine_input(...,
type_facts=...)``) by a caller that has the registry (the CLI).
"""

from __future__ import annotations

from dataclasses import dataclass

from avm.contracts import Kernel, PropertyType, QuantityUnit, RecoveryStructure


@dataclass(frozen=True)
class TypeFacts:
    kernel: Kernel
    quantity_unit: QuantityUnit
    recovery_structure_default: RecoveryStructure
    unit_types: tuple[str, ...]
    recovery_efficiency_default: float  # B.5 source 4 (admin default)


_L, _U = Kernel.LEASED, Kernel.UNIT
TYPE_FACTS: dict[PropertyType, TypeFacts] = {
    PropertyType.OFFICE: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.BASE_YEAR, ("office", "retail", "storage"), 0.40),
    PropertyType.INDUSTRIAL: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.NET, ("warehouse", "flex", "office"), 0.95),
    PropertyType.RETAIL: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.NET, ("anchor", "junior_anchor", "inline", "pad"), 0.85),
    PropertyType.MALL: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.NET, ("anchor", "inline", "food_court", "kiosk", "outparcel"), 0.70),
    PropertyType.DATA_CENTER: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.NET, ("wholesale", "colo", "powered_shell"), 0.90),
    PropertyType.MULTIFAMILY: TypeFacts(_U, QuantityUnit.UNIT, RecoveryStructure.OTHER_INCOME, ("studio", "1br", "2br", "3br", "other"), 0.0),
    PropertyType.SELF_STORAGE: TypeFacts(_U, QuantityUnit.UNIT, RecoveryStructure.OTHER_INCOME,
                                         ("cc_small", "cc_large", "du_small", "du_large", "parking"), 0.0),
    PropertyType.SENIORS: TypeFacts(_U, QuantityUnit.UNIT, RecoveryStructure.OTHER_INCOME, ("il", "al", "mc"), 0.0),
    PropertyType.HOTEL: TypeFacts(_U, QuantityUnit.UNIT, RecoveryStructure.OTHER_INCOME, ("hotel_keys",), 0.0),
    PropertyType.OTHER: TypeFacts(_L, QuantityUnit.SF, RecoveryStructure.NET, ("other",), 0.85),
}

REGISTERED_TYPES: frozenset[str] = frozenset(t.value for t in TYPE_FACTS)

__all__ = ["REGISTERED_TYPES", "TYPE_FACTS", "TypeFacts"]
