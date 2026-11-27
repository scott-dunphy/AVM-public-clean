"""Review fixes on the in-place cap approach and the index property factor.

F5  V_cap must not be produced when it is not positive after CapDeduct (B.8);
    reconciliation then renormalises over the approaches that remain (B.11).
F6  Cap-approach reserves use the cash-flow reserve basis (SF for storage).
F8  (revised) the index value is V0 x A; the property NOI no longer enters it (B.10).
"""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import Approach, BasePeriodSource, CapitalItem
from avm.engine import direct_cap, revenue_leased
from avm.engine.run import value_loan
from tests.integration.pipeline import build_input


# ---------------------------------------------------------------- F5


def test_value_at_negative_after_deduct_is_none(office_input):
    # the review example: NOI 100k at 7% capitalises to 1.43M; a 2M capital schedule leaves -571k
    assert direct_cap.value_at(office_input, 100_000.0, 0.07, 2_000_000.0, 1.0) is None
    assert direct_cap.value_at(office_input, 100_000.0, 0.07, 1_000_000.0, 1.0) == pytest.approx(100_000.0 / 0.07 - 1_000_000.0)


def test_negative_cap_value_drops_approach_and_renormalises(office_input):
    # golden office NOI_ip 783,164.6 at 6.5% -> V_cap ~ 12.05M; a 13M capital item in the first 24 months makes it negative
    inp = office_input.model_copy(
        update={"capital_items": (CapitalItem(date=date(2027, 1, 1), amount=13_000_000.0, description="roof and structure"),)}
    )
    res = value_loan(inp, sensitivities=False)
    assert res.in_place.value is None
    cap = next(r for r in res.reconciliation.approaches if r.approach is Approach.CAP)
    assert cap.value is None and cap.weight == 0.0
    # The same 13M item drives the DCF to about -1.65M (V_dcf 10.24M < V_cap 11.90M on this golden, so no capital
    # item can drop the cap and keep the DCF positive).  A non-positive DCF is dropped too (B.8 / B.11, round-2
    # fix 2; before it the -1.65M DCF kept weight 2/3), so the index carries all the weight.
    assert res.dcf.value < 0
    w = {r.approach: r.weight for r in res.reconciliation.approaches}
    assert w[Approach.DCF] == 0.0 and w[Approach.INDEX] == pytest.approx(1.0)
    assert res.reconciliation.value == pytest.approx(res.indexing.value, rel=1e-12)


def test_positive_cap_value_unchanged(office_input):
    ip = direct_cap.value(office_input, revenue_leased.in_place_revenue(office_input))
    assert ip.value == pytest.approx(768_440.0 / 0.065 - 150_000.0, rel=1e-12)


# ---------------------------------------------------------------- F6


def test_storage_cap_reserves_use_sf_basis(tmp_path):
    inp, _ = build_input(tmp_path, "storage_001")
    inp = inp.model_copy(update={"settings": inp.settings.model_copy(update={"cap_noi_net_of_reserves": True})})
    res = value_loan(inp, sensitivities=False)
    ip = res.in_place
    # reserve_rate 0.15 on 45,000 SF (cash flow basis), not 0.15 on 300 units
    assert ip.quantity == 300  # bridge Q stays units
    expected = (ip.noi_for_cap - 0.15 * 45_000) / ip.cap_rate - ip.cap_deduct
    assert ip.value == pytest.approx(expected, rel=1e-12)
    # the cash flow charges the same basis
    assert res.schedule.lines["reserves"][0] == pytest.approx(0.15 * 45_000, rel=1e-9)


def test_storage_cap_default_setting_unchanged(tmp_path):
    inp, _ = build_input(tmp_path, "storage_001")
    res = value_loan(inp, sensitivities=False)
    ip = res.in_place
    assert ip.value == pytest.approx(ip.noi_for_cap / ip.cap_rate - ip.cap_deduct, rel=1e-12)


# ---------------------------------------------------------------- F8


def test_index_value_does_not_depend_on_property_noi(tmp_path):
    """NOI growth / property adjustment removed: the index value is V0 x A whatever the base period is."""
    inp, _ = build_input(tmp_path, "office_001")
    bp = inp.base_period.model_copy(update={"source": BasePeriodSource.APPRAISAL, "noi": inp.origination.noi.value})
    inp2 = inp.model_copy(update={"base_period": bp})
    a = value_loan(inp, sensitivities=False).indexing
    b = value_loan(inp2, sensitivities=False).indexing
    assert a.value == b.value == pytest.approx(a.v0 * a.A, rel=1e-12)
