"""Serious-flag review gate (``avm.validation.review_gate.serious_flags``): one test per criterion."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from avm.contracts import AppraisalExtract, Config, EngineResult, ReviewGate, RuleSetting, Severity, ValidationFlag
from avm.engine.run import value_loan
from avm.validation import run_engine
from avm.validation.review_gate import review_status, serious_flags
from tests.integration.pipeline import GOLDEN, build_input


def _extract(loan: str = "office_001") -> AppraisalExtract:
    return AppraisalExtract.model_validate(json.loads((GOLDEN / loan / "appraisal_extract.json").read_text()))


@pytest.fixture(scope="module")
def office() -> tuple[EngineResult, list[ValidationFlag]]:
    inp, flags = build_input(Path(tempfile.mkdtemp()), "office_001")
    return value_loan(inp, sensitivities=False), flags


def _engine_flags(res: EngineResult, cfg: Config | None = None) -> list[ValidationFlag]:
    return list(res.flags) + run_engine(res, cfg)


def test_criterion_1_any_fail_flag():
    for approach in (None, "dcf"):
        f = ValidationFlag(rule_code="V-IN-37", severity=Severity.FAIL, message="x outside hard bounds", approach=approach)
        (s,) = serious_flags([f], _extract())
        assert (s.criterion, s.rule_code) == (1, "V-IN-37")
    assert review_status(serious_flags([f])) is ReviewGate.NEEDS_REVIEW


def test_criterion_2_dropped_approach(office):
    res, _ = office
    dropped = res.model_copy(update={"dcf": res.dcf.model_copy(update={"value": -1.0})})
    s = serious_flags(_engine_flags(dropped), _extract())
    assert [(x.criterion, x.rule_code) for x in s if x.criterion == 2] == [(2, "V-EN-16")]


def test_criterion_3_dispersion_uses_the_v_en_08_threshold(office):
    res, _ = office
    wide = res.model_copy(update={"reconciliation": res.reconciliation.model_copy(update={"dispersion": 0.30})})
    assert [(x.criterion, x.rule_code) for x in serious_flags(_engine_flags(wide))] == [(3, "V-EN-08")]
    # the threshold is the rule's (avm.yaml can move it); the gate has no number of its own
    loose = Config(validation={"V-EN-08": RuleSetting(threshold=0.35)})
    assert serious_flags(_engine_flags(wide, loose)) == []


def test_clean_loan_with_info_and_warn_flags_is_final(office):
    res, in_flags = office
    flags = list(in_flags) + _engine_flags(res) + [
        ValidationFlag(rule_code="V-IN-32", severity=Severity.WARN, message="routine", approach="index"),
        ValidationFlag(rule_code="V-EN-10", severity=Severity.WARN, message="routine", approach="dcf")]
    assert {f.severity for f in flags} <= {Severity.INFO, Severity.WARN} and flags
    assert serious_flags(flags, _extract()) == []
    assert review_status(serious_flags(flags, _extract())) is ReviewGate.FINAL


def test_final_on_placeholders_is_labelled():
    from avm.validation.review_gate import review_status_label

    ph = ValidationFlag(rule_code="V-IN-34", severity=Severity.WARN, message="library value cap_rate is an admin placeholder")
    old = ValidationFlag(rule_code="V-IN-34", severity=Severity.WARN, message="library value cap_rate as of 2024 (20 months old)")
    mr = ValidationFlag(rule_code="V-IN-36", severity=Severity.WARN, message="market rent from in-place rents")
    assert review_status_label(ReviewGate.FINAL, [ph]) == "FINAL - placeholder assumptions"
    assert review_status_label(ReviewGate.FINAL, [mr]) == "FINAL - placeholder assumptions"
    assert review_status_label(ReviewGate.FINAL, [old]) == "FINAL"
    assert review_status_label(ReviewGate.NEEDS_REVIEW, [ph]) == "NEEDS_REVIEW"
    assert review_status_label(None, [ph]) is None


# ---------------------------------------------------------------- a sign-off given under the legacy hash still applies


def _signoff(input_hash: str, loan_id: str = "L1"):
    from datetime import date

    from avm.contracts import ReviewSignoff

    return ReviewSignoff(loan_id=loan_id, input_hash=input_hash, approved_by="Reviewer", approved_at=date(2026, 11, 25),
                         batch_label="b", serious_flags=())


def test_a_signoff_under_the_current_hash_applies():
    from avm.validation.review_gate import signoff_applies

    assert signoff_applies(_signoff("NEW"), "L1", "NEW", "OLD")


def test_a_signoff_under_the_legacy_hash_still_applies_to_the_same_input():
    """Review 2026-11-25: excluding the index vintage label changed every input hash; a sign-off given before carries the
    legacy form (the hash with the label kept) and must still apply."""
    from avm.validation.review_gate import signoff_applies

    assert signoff_applies(_signoff("OLD"), "L1", "NEW", "OLD")
    assert not signoff_applies(_signoff("OLD"), "L1", "NEW")  # no legacy form given: only the current hash counts


def test_a_signoff_for_another_loan_or_another_input_does_not_apply():
    from avm.validation.review_gate import signoff_applies

    assert not signoff_applies(_signoff("X"), "L1", "NEW", "OLD")
    assert not signoff_applies(_signoff("OLD", loan_id="L2"), "L1", "NEW", "OLD")
    assert not signoff_applies(None, "L1", "NEW", "OLD")
