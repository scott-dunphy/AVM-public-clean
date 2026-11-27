"""B.8 / B.11: an approach whose value is not positive is dropped (weight 0) and flagged.

Promoted from ``rev-engine/probe.py`` claim B: a year-1 capital item of
1.05 x V_cap drops the cap value (<= 0 after CapDeduct) and drives the DCF to
about -1.1M.  Before the fix the negative DCF kept weight 0.667 and the
reconciled value was about 3.05M.
"""

from __future__ import annotations

import tempfile
from datetime import date
from pathlib import Path

import pytest

from avm.contracts import Approach, CapitalItem, Config, EngineInput
from avm.engine.run import value_loan
from avm.validation import run_engine
from tests.integration.pipeline import build_input


@pytest.fixture(scope="module")
def office() -> EngineInput:
    return build_input(Path(tempfile.mkdtemp()), "office_001", Config(cap_noi_net_of_reserves=True))[0]


def _with_item(inp: EngineInput, d: date, amount: float) -> EngineInput:
    return inp.model_copy(update={"capital_items": (CapitalItem(date=d, amount=amount, description="x"),)})


def test_negative_dcf_gets_weight_zero_and_a_flag(office):
    base = value_loan(office, sensitivities=False)
    inp = _with_item(office, date(office.analysis_start.year + 1, 1, 1), base.in_place.value * 1.05)
    res = value_loan(inp, sensitivities=False)
    assert res.dcf.value < 0 and res.in_place.value is None
    rows = {a.approach: a for a in res.reconciliation.approaches}
    assert rows[Approach.DCF].weight == 0.0 and rows[Approach.DCF].value is None
    assert rows[Approach.CAP].weight == 0.0
    assert rows[Approach.INDEX].weight == pytest.approx(1.0)
    assert res.reconciliation.value == pytest.approx(res.indexing.value)
    flags = [f for f in run_engine(res) if f.rule_code == "V-EN-16"]
    assert {f.approach for f in flags} == {Approach.DCF, Approach.CAP}


def test_all_approaches_non_positive_fails_the_engine(office):
    base = value_loan(office, sensitivities=False)
    inp = _with_item(office, date(office.analysis_start.year + 1, 1, 1), base.in_place.value * 1.05)
    inp = inp.model_copy(update={"origination": None})
    with pytest.raises(ValueError, match="no valuation approach"):
        value_loan(inp, sensitivities=False)


def test_positive_approaches_are_not_flagged(office):
    res = value_loan(office, sensitivities=False)
    assert not [f for f in run_engine(res) if f.rule_code == "V-EN-16"]
