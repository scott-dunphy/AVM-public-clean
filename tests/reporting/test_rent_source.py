"""The UI word for where a loan's market rent came from (avm/reporting/rent_source.py), 2026-11-27."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from avm.contracts.enums import MarketRentSource
from avm.reporting.rent_source import (
    is_memo_derived,
    market_rent_source_summary,
    rent_source_label,
    summarise,
)


@pytest.mark.parametrize(("level", "derived", "label"), [
    (MarketRentSource.LIBRARY.value, (), "Library"),
    (MarketRentSource.OVERRIDE.value, (), "Override"),
    (MarketRentSource.RENT_ROLL_MARKET.value, (), "Rent roll"),
    (MarketRentSource.IN_PLACE.value, (), "In-place rent"),
    (MarketRentSource.APPRAISAL_INDEXED.value, ("appraisal.market_rent", "rent_index"), "Appraisal"),
    (MarketRentSource.APPRAISAL_INDEXED.value, ("final_transaction_memo.market_rent", "rent_index"), "FTM"),
    (MarketRentSource.APPRAISAL_GROWN.value, ("final_transaction_memo.market_rent",), "FTM"),
    (MarketRentSource.APPRAISAL_GROWN.value, ("appraisal.market_rent",), "Appraisal"),
])
def test_each_source_has_its_word_and_the_memo_is_read_from_the_provenance(level, derived, label):
    assert rent_source_label(level, derived) == label


def test_summary_is_one_word_when_all_units_agree_and_mixed_otherwise():
    assert summarise(["FTM", "FTM"]) == "FTM"
    assert summarise(["FTM", "Library"]) == "Mixed: FTM, Library"
    assert summarise([]) is None


def _unit(level, derived=()):
    prov = SimpleNamespace(resolution_level=level, derived_from=derived)
    return SimpleNamespace(market_rent=SimpleNamespace(prov=prov))


def test_loan_summary_reads_each_unit_type_and_a_unit_kernel_falls_back_to_the_unit_mix():
    units = {"office": _unit(MarketRentSource.APPRAISAL_INDEXED.value, ("final_transaction_memo.market_rent", "rent_index")),
             "retail": _unit(MarketRentSource.LIBRARY.value)}
    assert market_rent_source_summary(units) == "Mixed: FTM, Library"
    assert market_rent_source_summary({"studio": SimpleNamespace(market_rent=None)},
                                      [SimpleNamespace(market_source=MarketRentSource.LIBRARY)]) == "Library"
    assert market_rent_source_summary({}, None) is None


def test_memo_detection_needs_the_memo_name_not_any_text():
    assert is_memo_derived(("final_transaction_memo.market_rent",))
    assert not is_memo_derived(("appraisal.market_rent", "rent_index"))
    assert not is_memo_derived(())
