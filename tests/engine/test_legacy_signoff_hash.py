"""The legacy input hash (review 2026-11-25): the hash with the index vintage label kept.  The label is left out of
``input_hash`` (it sits in ``market_rent_basis``); a sign-off given under the legacy form still applies to the same
input."""

from __future__ import annotations

from datetime import date

from avm.contracts.inputs import MarketRentBasis
from avm.validation.review_gate import signoff_applies
from tests.validation.test_review_gate import _signoff


def _basis(vintage: str) -> MarketRentBasis:
    return MarketRentBasis(base_value=1.0, base_unit="month", base_date=date(2026, 1, 1), growth_to=date(2026, 9, 30),
                           growth_factor=1.02, series_source="upload", cut="uploaded CBSA 12060",
                           rent_index_vintage=vintage)


def _with_label(inp, vintage: str):
    """The input rebuilt from its dump with the label set: a copy keeps the input hash it was made with."""
    from avm.contracts import EngineInput

    data = inp.model_dump(mode="json", exclude={"input_hash"})
    data["assumptions"]["market_rent_basis"] = {"A": _basis(vintage).model_dump(mode="json")}
    return EngineInput.model_validate(data)


def test_the_label_moves_the_legacy_hash_but_not_the_input_hash(office_input):
    inp = _with_label(office_input, "2026Q4")
    other = _with_label(office_input, "2026Q1")
    assert inp.legacy_input_hash() != inp.input_hash  # the two forms differ
    assert other.input_hash == inp.input_hash  # a label-only change does not make the loan stale
    assert other.legacy_input_hash() != inp.legacy_input_hash()  # the legacy form keeps the label


def test_a_signoff_under_the_legacy_hash_applies_to_the_same_input(office_input):
    inp = _with_label(office_input, "2026Q4")
    so = _signoff(inp.legacy_input_hash(), loan_id=inp.loan_id)
    assert signoff_applies(so, inp.loan_id, inp.input_hash, inp.legacy_input_hash())
    assert not signoff_applies(so, inp.loan_id, inp.input_hash)
