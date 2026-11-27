"""Recovery tie-out (2026-11-23, user: office recoveries came in low against the statement history and an appraisal)."""

from __future__ import annotations

import pytest

from avm.contracts import EngineInput, EngineResult, Severity
from avm.validation import run_engine
from avm.validation.recovery_tieout import tieout
from tests.ingest.helpers import GOLDEN


def _res(fn=None) -> EngineResult:
    d = EngineResult.model_validate_json((GOLDEN / "office_001" / "sample_result.json").read_text()).model_dump(mode="json")
    d["inputs"]["settings"]["index"]["basis"] = "capital_return"
    if fn:
        fn(d)
    d["inputs"].pop("input_hash", None)
    d["meta"]["input_hash"] = EngineInput.model_validate(d["inputs"]).input_hash
    return EngineResult.model_validate(d)


def _v18(res):
    return [f for f in run_engine(res) if f.rule_code == "V-EN-18"]


def test_per_occupied_share_comparison():
    def put(d):
        L = d["schedule"]["lines"]
        L["recoveries"] = [100.0] + list(L["recoveries"][1:])
        L["occupancy"] = [0.5] + list(L["occupancy"][1:])
        d["inputs"]["base_period"]["recoveries"] = 160.0  # at 0.8 occupancy: 200 per occupied share, as the model
        d["inputs"]["base_period"]["occupancy"] = 0.8
        o = d["inputs"]["origination"]
        o["base_rent"], o["egi"] = None, None  # basis unknown: taken net of the appraisal's 15% vacancy
        o["recoveries"]["value"] = 85.0  # at 85%: 100 per occupied share, model 2x
    t = tieout(_res(put))
    assert t["year1"] == 100.0 and t["vs_t12"] == pytest.approx(0.0) and t["vs_appraisal"] == pytest.approx(1.0)
    hits = _v18(_res(put))
    assert len(hits) == 1 and "appraisal" in hits[0].message and hits[0].observed == pytest.approx(1.0)


def test_low_model_vs_trailing_12_says_how():
    def put(d):
        d["inputs"]["base_period"]["recoveries"] = 10 * sum(d["schedule"]["lines"]["recoveries"][:1])
        d["inputs"]["origination"]["recoveries"] = None
        d["inputs"]["opex_lines"][0]["recoverable_basis"] = "default"
        d["inputs"]["recovery"]["structure_basis"] = "type_default"
    hits = _v18(_res(put))
    assert len(hits) == 1 and hits[0].severity is Severity.WARN and hits[0].observed < -0.8
    code = _res(put).inputs.opex_lines[0].code.value
    assert "property type default" in hits[0].message and f"defaulted (not on the statement): {code}" in hits[0].message


def test_reimbursements_outside_recoveries_are_listed():
    def put(d):
        d["inputs"]["origination"]["recoveries"] = None
        d["inputs"]["base_period"]["other_reimbursements"] = {"utility_reimbursement": 5000.0, "power_reimbursement": 7000.0}
    hits = {f.field: f for f in _v18(_res(put))}
    assert hits["other_reimbursements.utility_reimbursement"].severity is Severity.INFO
    assert hits["other_reimbursements.power_reimbursement"].severity is Severity.WARN


def test_no_statement_or_appraisal_no_flag():
    def put(d):
        d["inputs"]["origination"]["recoveries"] = None
        d["inputs"]["base_period"]["recoveries"] = None
    assert _v18(_res(put)) == []
    assert tieout(_res(put))["vs_t12"] is None


def test_appraisal_recoveries_before_vacancy_are_at_full_occupancy():
    """Rent + recoveries + other income not adding to EGI: stated before vacancy (as ingest reads it), so at 100%."""
    def put(d):
        o = d["inputs"]["origination"]
        o["base_rent"]["value"], o["recoveries"]["value"] = 1000.0, 200.0
        o["other_income"] = None
        o["egi"]["value"] = 1020.0  # 15% vacancy taken below the recoveries line
    t = tieout(_res(put))
    assert t["appraisal_occupancy"] == 1.0
