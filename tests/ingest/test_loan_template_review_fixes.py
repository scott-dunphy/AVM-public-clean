"""Loan template fixes from the loan-area review: a loan-to-value is bounded as a ratio (not as a rate), a rate step
value is checked as a rate, and a child-sheet formula with no stored value is refused as the Loans sheet refuses it."""

from __future__ import annotations

from tests.ingest.test_loan_template import FIXED, _fill
from avm.ingest import loan_template as lt

EXT = {"loan_id": "100234", "seq": 1, "months": 24}


def test_a_normal_max_ltv_is_a_ratio_not_refused_as_a_percent():
    r = lt.parse_template(_fill(lt.template_bytes(), {"Loans": [FIXED], "Extensions": [dict(EXT, max_ltv=0.65)]}))
    assert "100234" in r.loans and not r.errors
    assert r.loans["100234"].extensions[0].max_ltv == 0.65


def test_a_max_ltv_typed_as_a_whole_number_is_refused_with_the_fix():
    r = lt.parse_template(_fill(lt.template_bytes(), {"Loans": [FIXED], "Extensions": [dict(EXT, max_ltv=65)]}))
    assert "100234" not in r.loans
    assert "max_ltv" in r.errors["100234"][0] and "enter 65% as 0.65" in r.errors["100234"][0]


def test_a_rate_step_value_typed_as_a_whole_number_is_refused():
    step = {"loan_id": "100234", "effective_date": "2027-01-01", "kind": "spread", "value": 3.5}
    r = lt.parse_template(_fill(lt.template_bytes(), {"Loans": [FIXED], "Rate steps": [step]}))
    assert "100234" not in r.loans
    assert "value" in r.errors["100234"][0] and "above 0.25" in r.errors["100234"][0]


def test_a_child_formula_with_no_stored_value_is_refused():
    r = lt.parse_template(_fill(lt.template_bytes(), {"Loans": [FIXED],
                                                      "Extensions": [dict(EXT, fee_pct="=0.0025*1")]}))
    assert "100234" not in r.loans
    assert "formula without a stored value; paste the value" in r.errors["100234"][0]
