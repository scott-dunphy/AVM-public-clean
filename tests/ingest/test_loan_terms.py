"""Precedence, defaults, conflicts and the hashed LoanInput (plan 2.3, 4)."""

from __future__ import annotations

from datetime import date

from avm.contracts.enums import AmortType, DayCount, PaymentSizing, RateType, SourceType
from avm.contracts.loan import LoanSettings, LoanTerms, loan_input_hash
from avm.contracts.provenance import Provenance
from avm.ingest.loan_terms import Layer, apply_defaults, build_loan_input, merge, missing_required
from tests.engine.loan.helpers import S, fixed_terms

AS_OF = date(2026, 9, 30)


def _with_prov(terms: LoanTerms, locator: str) -> LoanTerms:
    """Same values, different provenance (another file row or another file hash)."""
    prov = Provenance(source_type=SourceType.LOAN_TEMPLATE, file_sha256="f" * 64, locator=locator)
    upd = {}
    for name in LoanTerms.model_fields:
        v = getattr(terms, name)
        if v is not None and hasattr(v, "prov") and hasattr(v, "unit"):
            upd[name] = v.model_copy(update={"prov": prov})
    return terms.model_copy(update=upd)


def test_provenance_is_not_part_of_the_loan_input_hash():
    a = fixed_terms()
    b = _with_prov(a, "Loans!row 9")
    ha = loan_input_hash(build_loan_input(a, AS_OF, LoanSettings()))
    hb = loan_input_hash(build_loan_input(b, AS_OF, LoanSettings()))
    assert ha == hb and len(ha) == 64


def test_changing_a_value_changes_the_hash_and_only_that_loan():
    a = fixed_terms()
    b = fixed_terms(note_rate=S(0.0575, "rate"))
    c = fixed_terms(loan_id="L2")
    assert loan_input_hash(build_loan_input(a, AS_OF, LoanSettings())) != \
        loan_input_hash(build_loan_input(b, AS_OF, LoanSettings()))
    assert loan_input_hash(build_loan_input(a, AS_OF, LoanSettings())) != \
        loan_input_hash(build_loan_input(c, AS_OF, LoanSettings()))


def test_override_outranks_template_and_the_disagreement_is_a_conflict():
    template = fixed_terms(note_rate=S(0.0575, "rate"))
    override = LoanTerms(loan_id="L1", note_rate=S(0.0600, "rate"))
    merged, conflicts = merge("L1", [Layer("override", override), Layer("template", template)])
    assert merged.note_rate.value == 0.06
    assert len(conflicts) == 1
    c = conflicts[0]
    assert (c.field, c.used_source, c.other_source) == ("note_rate", "override", "template")
    assert c.used_value == "0.06" and c.other_value == "0.0575"


def test_blank_override_falls_through_to_the_template():
    template = fixed_terms()
    merged, conflicts = merge("L1", [Layer("override", LoanTerms(loan_id="L1")), Layer("template", template)])
    assert merged.note_rate.value == 0.06 and conflicts == ()


def test_child_group_comes_from_the_highest_layer_that_has_rows():
    template = fixed_terms(rate_steps=())
    from avm.contracts.loan import RateStep

    step = RateStep(effective=date(2028, 1, 1), kind="rate", value=0.07)
    override = LoanTerms(loan_id="L1", rate_steps=(step,))
    merged, _ = merge("L1", [Layer("override", override), Layer("template", template)])
    assert merged.rate_steps == (step,)


def test_defaults_are_recorded_and_follow_the_plan_table():
    t = LoanTerms(loan_id="L1", original_balance=S(1e6, "usd"), funding_date=S(date(2026, 1, 15), "date"),
                  maturity_date=S(date(2031, 1, 1), "date"), rate_type=None, note_rate=S(0.06, "rate"),
                  amort_months=S(360, "months"))
    out, filled = apply_defaults(t, AS_OF, LoanSettings())
    assert out.rate_type.value is RateType.FIXED
    assert out.day_count.value is DayCount.THIRTY_360                      # fixed default
    assert out.amort_type.value is AmortType.LEVEL_PAYMENT                 # amortization months given
    assert out.payment_sizing.value is PaymentSizing.THIRTY_360
    assert out.first_payment_date.value == date(2026, 2, 1)                # first payment day after funding
    assert out.balance_date.value == AS_OF
    assert "day_count" in filled and "first_payment_date" in filled and "current_balance" not in filled
    assert out.current_balance is None                                     # rolled forward by the schedule, not set


def test_floating_default_day_count_is_actual_360_and_io_when_no_amortization():
    t = LoanTerms(loan_id="L1", original_balance=S(1e6, "usd"), funding_date=S(date(2026, 1, 1), "date"),
                  rate_type=S(RateType.FLOATING, "enum"), maturity_date=S(date(2031, 1, 1), "date"))
    out, _ = apply_defaults(t, AS_OF, LoanSettings())
    assert out.day_count.value is DayCount.ACTUAL_360
    assert out.amort_type.value is AmortType.INTEREST_ONLY
    assert out.reset_months.value == 1 and out.lookback_days.value == 0


def test_missing_required_names_what_is_absent():
    t = LoanTerms(loan_id="L1", rate_type=S(RateType.FIXED, "enum"))
    assert "maturity_date" in missing_required(t) and "note_rate" in missing_required(t)
    assert "current_balance or original_balance" in missing_required(t)


def test_defaulted_and_template_values_use_the_same_unit():
    from avm.ingest.loan_template import field_unit

    t = LoanTerms(loan_id="L1", original_balance=S(1e6, "usd"), funding_date=S(date(2026, 1, 1), "date"),
                  maturity_date=S(date(2031, 1, 1), "date"), rate_type=None, note_rate=S(0.06, "rate"),
                  amort_months=S(360, "months"))
    out, _ = apply_defaults(t, AS_OF, LoanSettings())
    assert out.day_count.unit == field_unit("day_count") and out.first_payment_date.unit == "date"
