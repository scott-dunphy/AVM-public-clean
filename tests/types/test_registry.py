"""Registry and module declarations (B.14, C.7)."""

from __future__ import annotations

import math

import pytest

from avm.contracts import NCREIF_PROPERTY_TYPES, Approach, PropertyType, PropertyTypeModule, RecoveryStructure
from avm.engine.types import registry

EIGHT = (PropertyType.OFFICE, PropertyType.INDUSTRIAL, PropertyType.RETAIL, PropertyType.MALL,
         PropertyType.DATA_CENTER, PropertyType.MULTIFAMILY, PropertyType.SELF_STORAGE, PropertyType.SENIORS)  # fmt: skip


def test_all_eight_types_registered():
    for key in EIGHT:
        m = registry.get(key)
        assert m.key is key
        assert isinstance(m, PropertyTypeModule)
        assert registry.get(key.value) is m
    # H.2 #16 fallback for "other" (mixed use enters the dominant type)
    assert registry.get(PropertyType.OTHER).kernel == "leased"
    assert set(registry.registered()) == set(PropertyType)
    with pytest.raises(KeyError):
        registry.get("hotel")


def test_ncreif_strings_exact():
    expected = {
        PropertyType.OFFICE: ("Office", None),
        PropertyType.INDUSTRIAL: ("Industrial", None),
        PropertyType.RETAIL: ("Retail", None),
        PropertyType.MALL: ("Retail", "Retail: Mall"),
        PropertyType.DATA_CENTER: ("Other", "Other: Data Center"),
        PropertyType.MULTIFAMILY: ("Residential", "Residential: Apartment"),
        PropertyType.SELF_STORAGE: ("Self Storage", None),
        PropertyType.SENIORS: ("Seniors Housing", None),
        PropertyType.OTHER: ("Other", None),
    }
    for key, (t, s) in expected.items():
        m = registry.get(key)
        assert (m.ncreif_type, m.ncreif_subtype) == (t, s), key
        assert m.ncreif_type in NCREIF_PROPERTY_TYPES
        if m.ncreif_subtype is not None:
            assert m.ncreif_subtype.startswith(m.ncreif_type + ": ")


def test_base_weights_sum_to_one():
    b14 = {
        PropertyType.OFFICE: (0.50, 0.25, 0.25), PropertyType.INDUSTRIAL: (0.45, 0.35, 0.20),
        PropertyType.RETAIL: (0.45, 0.35, 0.20), PropertyType.MALL: (0.55, 0.30, 0.15),
        PropertyType.DATA_CENTER: (0.55, 0.30, 0.15), PropertyType.MULTIFAMILY: (0.35, 0.45, 0.20),
        PropertyType.SELF_STORAGE: (0.40, 0.40, 0.20), PropertyType.SENIORS: (0.40, 0.40, 0.20),
    }  # fmt: skip
    for m in registry.all_modules():
        w = m.base_weights
        assert set(w) == set(Approach)
        assert math.isclose(sum(w.values()), 1.0, abs_tol=1e-12), m
        if m.key in b14:
            assert (w[Approach.DCF], w[Approach.CAP], w[Approach.INDEX]) == pytest.approx(b14[m.key])


def test_kernel_quantity_recovery_and_unit_types():
    table = {
        PropertyType.OFFICE: ("leased", "sf", RecoveryStructure.BASE_YEAR, "office"),
        PropertyType.INDUSTRIAL: ("leased", "sf", RecoveryStructure.NET, "warehouse"),
        PropertyType.RETAIL: ("leased", "sf", RecoveryStructure.NET, "anchor"),
        PropertyType.MALL: ("leased", "sf", RecoveryStructure.NET, "anchor"),
        PropertyType.DATA_CENTER: ("leased", "sf", RecoveryStructure.NET, "wholesale"),  # SF basis
        PropertyType.MULTIFAMILY: ("unit", "unit", RecoveryStructure.OTHER_INCOME, "studio"),
        PropertyType.SELF_STORAGE: ("unit", "unit", RecoveryStructure.OTHER_INCOME, "cc_small"),
        PropertyType.SENIORS: ("unit", "unit", RecoveryStructure.OTHER_INCOME, "il"),
    }
    for key, (kernel, q, rec, first) in table.items():
        m = registry.get(key)
        assert (m.kernel, m.quantity_unit, m.recovery_structure_default, m.unit_types[0]) == (kernel, q, rec, first)
        assert len(set(m.unit_types)) == len(m.unit_types)
        assert "discount_rate" in m.required_fields and "market_rent" in m.required_fields
        if kernel == "leased":
            assert "renewal_probability" in m.required_fields
        else:
            assert "stab_months" in m.required_fields


def test_register_rejects_duplicates_and_non_modules():
    with pytest.raises(ValueError):
        registry.register(registry.get("office"))
    with pytest.raises(TypeError):
        registry.register(object())  # type: ignore[arg-type]
