"""Regression tests for the validation/contracts review fixes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from avm.contracts import (
    Assumptions,
    BasePeriod,
    EngineInput,
    EngineResult,
    Manifest,
    OperationsRow,
    PropertyYaml,
    ResolvedAssumption,
    Severity,
)
from avm.validation import InputContext, run_engine, run_input
from avm.validation.ops_checks import period_issues

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
AS_OF = date(2026, 9, 30)


def _op(s, e, amount=100.0, code="base_rent", section="revenue"):
    return OperationsRow(period_start=s, period_end=e, period_type="actual", line_code=code, line_label=code, section=section,
                         amount=amount)


QUARTERS = [(date(2025, 10, 1), date(2025, 12, 31)), (date(2026, 1, 1), date(2026, 3, 31)),
            (date(2026, 4, 1), date(2026, 6, 30)), (date(2026, 7, 1), date(2026, 9, 30))]


def _codes(flags, code):
    return [f for f in flags if f.rule_code == code]


# ---------------------------------------------------------------- V-IN-21


def test_v_in_21_old_fy_ttm_overlap_does_not_fail():
    rows = [_op(date(2024, 1, 1), date(2024, 12, 31)), _op(date(2024, 7, 1), date(2025, 6, 30))]
    rows += [_op(s, e) for s, e in QUARTERS]
    assert _codes(run_input(InputContext(operations=rows, as_of=AS_OF)), "V-IN-21") == []


def test_v_in_21_fy_plus_ttm_in_window_is_not_an_issue():
    rows = [_op(date(2025, 1, 1), date(2025, 12, 31)), _op(date(2025, 10, 1), date(2026, 9, 30))]
    assert period_issues(rows, AS_OF) == []


def test_v_in_21_still_flags_gap_and_quarter_overlap_in_span():
    gap = [_op(s, e) for i, (s, e) in enumerate(QUARTERS) if i != 1]
    assert [f.severity for f in _codes(run_input(InputContext(operations=gap, as_of=AS_OF)), "V-IN-21")] == [Severity.FAIL]
    ov = [_op(s, e) for s, e in QUARTERS] + [_op(date(2026, 2, 1), date(2026, 4, 30))]
    assert any("overlap" in i for i in period_issues(ov, AS_OF))


# ---------------------------------------------------------------- V-IN-20


def test_v_in_20_zero_reported_subtotal_is_a_clean_fail():
    s, e = date(2025, 7, 1), date(2026, 6, 30)
    rows = [_op(s, e, 100.0), _op(s, e, 0.0, "egi", "subtotal")]
    v20 = _codes(run_input(InputContext(operations=rows, as_of=date(2026, 6, 30))), "V-IN-20")
    assert [f.severity for f in v20] == [Severity.FAIL]
    assert v20[0].observed is None and "reported 0" in v20[0].message


# ---------------------------------------------------------------- Manifest / PropertyYaml


def _manifest(**kw):
    return Manifest(as_of_label="2026Q3", as_of=AS_OF, ncreif_vintage="2026Q2", **kw)


def test_manifest_rejects_settings_the_engine_forbids():
    assert _manifest(hold_years=30).hold_years == 30
    with pytest.raises(ValidationError):
        _manifest(hold_years=40)
    with pytest.raises(ValidationError):
        _manifest(hold_years=0)
    with pytest.raises(ValidationError):
        _manifest(discount_timing="monthly")


@pytest.mark.parametrize("bad", [{"unit_count": 0}, {"critical_kw": 0}, {"anchor_owned_sf": -1}])
def test_property_yaml_matches_property_facts_bounds(bad):
    base = dict(loan_id="L1", property_name="P", address="a", city="c", state="NY", zip="10001", property_type="office", nra_sf=1000.0)
    PropertyYaml(**base)
    with pytest.raises(ValidationError):
        PropertyYaml(**base, **bad)


# ---------------------------------------------------------------- V-IN-34


def _ra(field, as_of, sq):
    return ResolvedAssumption(field=field, base=0.08, quality_score=3, positioned=0.08, resolution_level="type", source="test",
                              as_of=as_of, source_quality=sq)


def test_v_in_34_stale_placeholder_still_says_placeholder():
    from avm.validation.review_gate import uses_placeholders

    a = Assumptions.model_construct(resolved=(_ra("discount_rate", date(2026, 11, 19), 1),))
    v34 = _codes(run_input(InputContext(assumptions=a, as_of=date(2028, 1, 31))), "V-IN-34")
    assert v34 and "months old" in v34[0].message and uses_placeholders(v34)


# ---------------------------------------------------------------- V-IN-36


def test_v_in_36_accepts_library_labels():
    for lab in ("recent_in_place", "all_in_place"):
        assert _codes(run_input(InputContext(market_rent_source={"1BR": lab})), "V-IN-36")


# ---------------------------------------------------------------- V-IN-13 / V-IN-22 month-end ages


def test_age_rules_month_end_spans_are_whole_months():
    assert _codes(run_input(InputContext(rent_roll_date=date(2026, 6, 30), as_of=date(2026, 12, 31))), "V-IN-13") == []
    assert _codes(run_input(InputContext(rent_roll_date=date(2026, 6, 29), as_of=date(2026, 12, 31))), "V-IN-13")
    bp = BasePeriod.model_construct(source=type("S", (), {"value": "trailing_12"})(), start=date(2024, 7, 1), end=date(2025, 6, 30))
    assert _codes(run_input(InputContext(base_period=bp, as_of=date(2026, 12, 31))), "V-IN-22") == []


# ---------------------------------------------------------------- V-EN-12 mall fallback


def test_v_en_12_mall_fallback_uses_module_denominator():
    from avm.engine.types.mall import MallModule

    d = EngineResult.model_validate_json((GOLDEN / "office_001" / "sample_result.json").read_text()).model_dump(mode="json")
    d["inputs"]["property"]["property_type"] = "mall"
    a = d["inputs"]["assumptions"]
    prov = a["discount_rate"]["prov"]
    a["sales_psf"] = {"value": 300.0, "unit": "usd_psf_year", "prov": prov}
    a["occupancy_cost_ceiling"] = {"value": 0.125, "unit": "share", "prov": prov}
    d["inputs"].pop("input_hash", None)
    d["meta"]["input_hash"] = EngineInput.model_validate(d["inputs"]).input_hash
    res = EngineResult.model_validate(d)
    oc = MallModule().occupancy_cost(res.inputs, res)
    assert oc is not None and oc < 0.125  # the module judges it inside the ceiling
    assert _codes(run_engine(res), "V-EN-12") == []
