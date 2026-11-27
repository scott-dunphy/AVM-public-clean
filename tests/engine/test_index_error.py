"""A failing index builder (review 2026-11-25): the index approach is still skipped (a batch never blocks), but the
engine returns the reason and the rule V-EN-23 reports it as a WARN flag with approach=index."""

from __future__ import annotations

from avm.contracts import Approach, Severity
from avm.engine.run import Deps, value_loan
from avm.validation.runner import run_engine

MSG = "no NCREIF series for CBSA 99999 at the origination date"


def _boom(*args, **kwargs):
    raise ValueError(MSG)


def test_a_failing_index_builder_is_kept_on_the_result(office_input):
    res = value_loan(office_input, Deps(index_fn=_boom), sensitivities=False)
    assert res.indexing is None
    assert res.index_error == MSG
    assert res.reconciliation is not None  # the other approaches still reconcile


def test_the_index_error_is_a_v_en_23_warning_with_the_index_approach(office_input):
    res = value_loan(office_input, Deps(index_fn=_boom), sensitivities=False)
    flags = [f for f in run_engine(res) if f.rule_code == "V-EN-23"]
    assert len(flags) == 1
    assert flags[0].severity is Severity.WARN
    assert flags[0].approach is Approach.INDEX
    assert MSG in flags[0].message


def test_no_index_error_means_no_v_en_23(office_input):
    res = value_loan(office_input, sensitivities=False)
    assert res.index_error is None
    assert not [f for f in run_engine(res) if f.rule_code == "V-EN-23"]
