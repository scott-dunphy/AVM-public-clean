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
