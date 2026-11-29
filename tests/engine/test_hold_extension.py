"""Hold extension (2026-11-24, user): a rollover in the year after the hold extends it one year.

* A lease ending in year hold + 2 is its own year bucket (``Grid.bucket_horizon_months``), so on an extended hold
  it rolls in the capitalized year; without an extension it changes nothing against BEYOND.
* The extension is decided on the first (unextended) projection; the NOI through the forward year must be the same
  in the extended projection, so the workbook check and V-EN-20, which read the extended schedule, agree with it.
"""

from __future__ import annotations

import pytest

from avm.contracts import Frequency
from avm.engine.run import value_loan
from tests.ingest.helpers import golden_office_input
from tests.integration.pipeline import GOLDENS, build_input


def _year_12(inp, bucket):
    """The office golden's BEYOND cohort moved to month 138 (analysis year 12), as BEYOND or as bucket 12."""
    cs = []
    for c in inp.cohorts:
        if c.bucket == "BEYOND":
            c = c.model_copy(update={"months_to_expiry": 138.0, "bucket": bucket, "cohort_id": f"{c.unit_type}|{bucket}"})
        cs.append(c)
    return inp.model_copy(update={"cohorts": tuple(cs)})


def test_a_lease_ending_in_year_12_rolls_only_when_the_hold_is_extended():
    g = golden_office_input()
    beyond, b12 = _year_12(g, "BEYOND"), _year_12(g, 12)
    # set hold: the year-12 expiry is after the projection either way
    r0, r1 = value_loan(beyond, sensitivities=False, extend=0), value_loan(b12, sensitivities=False, extend=0)
    assert r1.dcf.value == pytest.approx(r0.dcf.value, rel=1e-12)
    assert r1.schedule.lines["noi"] == pytest.approx(r0.schedule.lines["noi"], rel=1e-12)
    # extended hold: year 12 is capitalized; the bucket-12 lease rolls there (downtime, market rent), BEYOND would not
    e0, e1 = value_loan(beyond, sensitivities=False, extend=1), value_loan(b12, sensitivities=False, extend=1)
    assert e1.schedule.lines["noi"][:11] == pytest.approx(e0.schedule.lines["noi"][:11], rel=1e-12)
    assert e1.schedule.lines["noi"][11] != pytest.approx(e0.schedule.lines["noi"][11], rel=1e-6)
    assert e1.dcf.noi_terminal == pytest.approx(e1.schedule.lines["noi"][11])


def _inputs(tmp_path_factory):
    out = []
    for loan in GOLDENS:
        inp, _ = build_input(tmp_path_factory.mktemp(loan), loan)
        out.append((loan, inp))
    g = golden_office_input()
    if g.tenants:  # tenant_recoveries depends on the hold for a base year after it: a stop set in year 11
        ts = (g.tenants[0].model_copy(update={"base_year": 2037}),) + tuple(g.tenants[1:])
        out.append(("office_001-base_year_2037", g.model_copy(update={"tenants": ts})))
    return out


@pytest.mark.parametrize("quarterly", [False, True])
def test_the_extended_projection_repeats_the_noi_the_decision_was_made_on(tmp_path_factory, quarterly):
    for name, inp in _inputs(tmp_path_factory):
        if quarterly:
            inp = inp.model_copy(update={"settings": inp.settings.model_copy(update={"frequency": Frequency.QUARTERLY})})
        base, ext = value_loan(inp, sensitivities=False, extend=0), value_loan(inp, sensitivities=False, extend=1)
        k = len(base.schedule.periods)
        for line in ("noi", "reserves", "cash_flow"):
            assert ext.schedule.lines[line][:k] == pytest.approx(base.schedule.lines[line][:k], rel=1e-9, abs=1e-6), \
                f"{name}: {line} differs between the set and the extended projection"


def test_v_en_20_reports_a_pinned_extension_without_a_limit():
    from avm.validation import run_engine

    g = golden_office_input()
    g = g.model_copy(update={"settings": g.settings.model_copy(update={"hold_extension_noi_drop": None})})
    res = value_loan(g, sensitivities=False, extend=1)
    (f,) = [f for f in run_engine(res) if f.rule_code == "V-EN-20"]
    assert "extension pinned, setting off" in f.message and "limit" not in f.message and f.threshold is None


def _staggered(inp):
    """Office golden: suite cohorts end in month 126 (year 11) and month 134 (year 12), the long one in month 200; no
    renewals, so the capitalized year 12 still carries the second rollover."""
    exp = {"office|3": 126.0, "office|5": 134.0, "office|BEYOND": 200.0}
    cs = []
    for c in inp.cohorts:
        if c.cohort_id in exp:
            x = exp[c.cohort_id]
            yr = int((x - 1e-9) // 12) + 1
            c = c.model_copy(update={"months_to_expiry": x, "bucket": yr, "cohort_id": f"{c.unit_type}|{yr}|{c.cohort_id}",
                                     "renewal_prob": 0.0})
        cs.append(c)
    return inp.model_copy(update={"cohorts": tuple(cs)})


def test_v_en_24_warns_when_the_capitalized_year_is_still_depressed_after_the_one_extension():
    from avm.validation import run_engine

    res = value_loan(_staggered(golden_office_input()), sensitivities=False)
    assert res.dcf.hold_extension_years == 1  # extends once at most
    (f,) = [f for f in run_engine(res) if f.rule_code == "V-EN-24"]
    assert f.observed == res.dcf.noi_terminal and res.dcf.noi_terminal < 0 and "not positive" in f.message
    # the plain office golden (no extension, positive terminal NOI) is clean
    assert not [f for f in run_engine(value_loan(golden_office_input(), sensitivities=False)) if f.rule_code == "V-EN-24"]


def test_v_en_24_warns_on_a_positive_terminal_noi_still_below_the_limit():
    from avm.validation import run_engine

    g = golden_office_input()
    exp = {"office|3": 126.0, "office|5": 140.0, "office|BEYOND": 126.0}  # year-11 rollover, a vacancy tail in year 12
    cs = []
    for c in g.cohorts:
        if c.cohort_id in exp:
            x = exp[c.cohort_id]
            yr = int((x - 1e-9) // 12) + 1
            c = c.model_copy(update={"months_to_expiry": x, "bucket": yr, "cohort_id": f"{c.unit_type}|{yr}|{c.cohort_id}",
                                     "renewal_prob": 0.0})
        cs.append(c)
    res = value_loan(g.model_copy(update={"cohorts": tuple(cs)}), sensitivities=False)
    assert res.dcf.hold_extension_years == 1 and res.dcf.noi_terminal > 0
    (f,) = [f for f in run_engine(res) if f.rule_code == "V-EN-24"]
    assert f.threshold == 0.30 and f.observed > 0.30 and "once at most" in f.message
