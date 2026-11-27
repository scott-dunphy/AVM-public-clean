"""I1 additive contract fields (docs/CONTRACT_CHANGES.md): defaults keep old JSON/hashes, consumers use them."""

from __future__ import annotations

import json
from datetime import date

import pytest

from avm.contracts import (
    AiSettings,
    AppraisalExtract,
    CbsaNcreifRow,
    Config,
    EngineInput,
    InPlaceRevenue,
    LoanRow,
    Sourced,
    ValidationFlag,
    default_prov,
)
from avm.ingest.calibration import appraisal_terms
from avm.reference.geo import Geo
from tests.conftest import GOLDEN_DIR

OFFICE = EngineInput.model_validate_json((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())


def test_golden_input_hash_unchanged_by_additive_fields():
    raw = json.loads((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())
    assert OFFICE.input_hash == raw["input_hash"]
    for k in ("base_stop", "stop_share", "calibration_method", "stop_source"):
        assert k not in raw["recovery"]
    assert "unit_market_rent" not in raw["assumptions"]
    assert all("drops_bridge" not in f for f in raw["input_flags"])


def test_validation_flag_accepts_index_plus_bridge():
    f = ValidationFlag(rule_code="V-APP-01", severity="fail", message="x", approach="index + bridge")
    assert f.approach.value == "index" and f.drops_bridge and f.scope == "index + bridge"
    again = ValidationFlag.model_validate_json(f.model_dump_json())
    assert again == f
    plain = ValidationFlag(rule_code="V-IN-30", severity="fail", message="x", approach="index")
    assert not plain.drops_bridge and "drops_bridge" not in plain.model_dump() and plain.scope == "index"


def test_ai_model_and_recovery_tolerances_in_config():
    cfg = Config.model_validate({"ai": {"model": "some-model-id"}, "recovery_calibration": {"appraisal_eff_tolerance_rel": 0.2}})
    assert cfg.ai.model == "some-model-id"
    assert cfg.recovery_calibration.as_mapping()["appraisal_eff_tolerance_rel"] == 0.2
    assert "model" not in AiSettings().model_dump()
    from avm.calibration import RecoveryCalibrationConfig

    rc = RecoveryCalibrationConfig.from_mapping(cfg.recovery_calibration.as_mapping())
    assert rc.appraisal_eff_tolerance_rel == 0.2


def test_loan_row_rent_roll_date_feeds_v_in_13(tmp_path):
    from tests.ingest.helpers import assemble, golden_office_input, make_data_root

    import tests.ingest.helpers as H

    row = LoanRow.model_validate({"loan_id": "office_001", "property_name": "x", "property_type": "office", "servicer": "s",
                                  "rent_roll_date": "2025-06-30"})  # fmt: skip
    assert row.rent_roll_date == date(2025, 6, 30)
    g = golden_office_input()
    orig = H.loan_row
    H.loan_row = lambda loan_id: orig(loan_id).model_copy(update={"rent_roll_date": date(2026, 1, 31)})
    try:
        _, flags = assemble(make_data_root(tmp_path, "office_001"), "office_001", g.assumptions, g.ncreif)
    finally:
        H.loan_row = orig
    assert any(f.rule_code == "V-IN-13" for f in flags)


def test_appraisal_recovery_terms_from_extract():
    ex = AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))
    assert appraisal_terms(ex).stated_stop_psf is None
    sv = lambda v: Sourced[float](value=v, unit="x", prov=default_prov("t"))  # noqa: E731
    ex2 = ex.model_copy(update={"expense_stop_psf": sv(9.5), "gross_up_occupancy": sv(0.95), "admin_fee_pct": sv(0.15),
                                "admin_fee_in_recoveries": False, "base_year": Sourced[int](value=2023, unit="year", prov=default_prov("t"))})  # fmt: skip
    t = appraisal_terms(ex2)
    assert (t.stated_stop_psf, t.gross_up_occupancy, t.admin_fee_rate, t.admin_fee_in_recoveries, t.stated_base_year) == (
        9.5, 0.95, 0.15, False, 2023)  # fmt: skip


def test_in_place_power_field_is_used_by_direct_cap():
    from avm.engine import direct_cap

    ip = InPlaceRevenue(rent=1.0e6, occupied_quantity=1.0, quantity=1.0, occupancy=1.0, power_reimbursement=123.0,
                        components={"power_reimbursement": 999.0})  # fmt: skip
    assert direct_cap.value(OFFICE, ip).rev_components["power_reimbursement"] == 123.0


def test_cbsa_with_several_metro_divisions():
    def row(div, default=False):
        return CbsaNcreifRow(cbsa_code="35620", cbsa_vintage="2020", ncreif_cbsa_or_div=div, ncreif_division="ME",
                             ncreif_region="E", state="NY", metro_division_code=div, is_default=default)  # fmt: skip

    geo = Geo(crosswalk_rows=[row("35614", True), row("35154")])
    assert geo.ncreif_geo("35620", "2020").ncreif_cbsa_or_div == "35614"
    assert geo.ncreif_geo("35620", "2020", metro_division_code="35154").ncreif_cbsa_or_div == "35154"
    assert [r.ncreif_cbsa_or_div for r in geo.ncreif_geos("35620", "2020")] == ["35614", "35154"]
    with pytest.raises(ValueError):
        Geo(crosswalk_rows=[row("35614"), row("35614")])


def test_additive_explicit_false_survives_json_roundtrip():
    ex = AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))
    e2 = ex.model_copy(update={"admin_fee_in_recoveries": False, "mgmt_fee_recoverable": False})
    back = AppraisalExtract.model_validate_json(e2.model_dump_json())
    assert back.admin_fee_in_recoveries is False and back.mgmt_fee_recoverable is False
    assert appraisal_terms(back).admin_fee_in_recoveries is False
    assert "admin_fee_in_recoveries" not in ex.model_dump()  # default None stays out of the JSON


def test_v_app_01_scope_is_index_plus_bridge():
    from avm.contracts import ReviewStatus

    ex = AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))
    from avm.validation import InputContext, run_input

    flags = run_input(InputContext(loan_id="L", extract=ex.model_copy(update={"status": ReviewStatus.DRAFT}), extract_present=True))
    f = next(f for f in flags if f.rule_code == "V-APP-01")
    assert f.scope == "index + bridge" and f.approach.value == "index"
