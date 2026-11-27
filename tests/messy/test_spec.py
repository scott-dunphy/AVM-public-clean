"""Spec loading and validation: clear, per-problem error messages."""

from __future__ import annotations

import copy

import pytest
import yaml

from avm.testkit.spec import SpecError, load_spec, parse_spec

from tests.messy.conftest import ALL_SPECS, SPECS


@pytest.mark.parametrize("name", ALL_SPECS)
def test_sample_specs_are_valid(name):
    spec = load_spec(SPECS / name)
    assert spec.name == name
    assert spec.property.property_name.startswith(("Sample", "Test"))


def _office() -> dict:
    return yaml.safe_load((SPECS / "office_a" / "spec.yaml").read_text())


def _problems(data: dict) -> list[str]:
    with pytest.raises(SpecError) as ei:
        parse_spec(data, "test")
    return ei.value.problems


def test_missing_file_is_a_clear_error(tmp_path):
    with pytest.raises(SpecError, match="file not found"):
        load_spec(tmp_path)


def test_not_a_mapping(tmp_path):
    (tmp_path / "spec.yaml").write_text("- just\n- a list\n")
    with pytest.raises(SpecError, match="must be a YAML mapping"):
        load_spec(tmp_path)


def test_schema_errors_are_collected_with_paths():
    d = _office()
    d["property"]["property_type"] = "castle"
    d["rent_roll"][0]["area_sf"] = -5
    d["rent_roll"][1]["colour"] = "blue"
    del d["analysis"]["as_of"]
    probs = _problems(d)
    joined = "\n".join(probs)
    assert len(probs) == 4
    assert "property.property_type" in joined
    assert "rent_roll[0].area_sf" in joined
    assert "rent_roll[1].colour: unknown key" in joined
    assert "analysis.as_of: required key is missing" in joined


def test_semantic_errors_are_collected():
    d = _office()
    d["rent_roll"][1]["suite_id"] = d["rent_roll"][0]["suite_id"]  # duplicate
    d["rent_roll"][2]["tenant_name"] = "Acme Holdings LLC"  # real-looking
    d["rent_roll"][3]["lease_start"] = "2030-01-01"  # after expiry
    d["property"]["nra_sf"] = 80000  # area mismatch
    d["operations"]["annual"][0]["amounts"]["base_rent"] += 5000  # annual does not tie
    d["appraisal"]["value_as_is"] = 30000000  # NOI/cap far from value
    probs = _problems(d)
    joined = "\n".join(probs)
    assert "duplicate of rent_roll[0]" in joined
    assert "'Acme Holdings LLC' must look like 'Test Tenant 017'" in joined
    assert "lease_start is after lease_exp" in joined
    assert "differs from property.nra_sf" in joined
    assert "operations.annual[0].amounts.base_rent: does not tie" in joined
    assert "noi / cap_rate must be within 15%" in joined


def test_fake_names_enforced_for_property_and_address():
    d = _office()
    d["property"]["property_name"] = "Main Street Tower"
    d["property"]["address"] = "12 Main Street"
    joined = "\n".join(_problems(d))
    assert "property.property_name" in joined and "property.address" in joined


def test_operations_checks():
    d = copy.deepcopy(_office())
    d["operations"]["lines"].append({"code": "noi", "label": "NOI", "section": "subtotal"})
    del d["operations"]["quarters"][2]["amounts"]["insurance"]
    d["operations"]["quarters"][-1]["period_end"] = "2026-08-31"
    joined = "\n".join(_problems(d))
    assert "is a subtotal; the generator computes it" in joined
    assert "amounts.insurance: missing" in joined
    assert "must end on analysis.as_of" in joined


def test_unknown_messiness_doc():
    d = _office()
    d["messiness"] = {"leases": "heavy"}
    assert any("messiness.leases" in p for p in _problems(d))
