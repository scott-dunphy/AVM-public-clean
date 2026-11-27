"""B.7 DCF kernel."""

from __future__ import annotations

import pytest

from avm.engine import dcf

CFS = [100.0, 110.0, 120.0, 130.0, 140.0]


def test_end_vs_mid_period():
    r = 0.08
    end = dcf.value(CFS, r, 1.0, "end", reversion_net=1000.0)
    mid = dcf.value(CFS, r, 1.0, "mid", reversion_net=1000.0)
    exp_end = sum(c / 1.08**t for t, c in enumerate(CFS, 1))
    exp_mid = sum(c / 1.08 ** (t - 0.5) for t, c in enumerate(CFS, 1))
    assert end.pv_cash_flows == pytest.approx(exp_end, rel=1e-12)
    assert mid.pv_cash_flows == pytest.approx(exp_mid, rel=1e-12)
    assert mid.pv_cash_flows == pytest.approx(end.pv_cash_flows * 1.08**0.5, rel=1e-12)
    # reversion always discounted from the end of the hold
    assert end.pv_terminal == mid.pv_terminal == pytest.approx(1000.0 / 1.08**5, rel=1e-12)
    # quarterly delta
    q = dcf.value([10.0] * 4, 0.08, 0.25, "end", reversion_net=0.0)
    assert q.pv_cash_flows == pytest.approx(sum(10.0 / 1.08 ** (t / 4) for t in range(1, 5)), rel=1e-12)


def test_forward_vs_final_year_terminal():
    noi = [float(x) for x in range(1, 12)]  # 11 annual periods, N = 10
    assert dcf.terminal_noi(noi, 10, 12, "forward") == 11.0
    assert dcf.terminal_noi(noi, 10, 12, "final_year") == 10.0
    qnoi = [float(x) for x in range(1, 45)]  # quarterly: N = 40, K = 44
    assert dcf.terminal_noi(qnoi, 40, 3, "forward") == 41 + 42 + 43 + 44
    assert dcf.terminal_noi(qnoi, 40, 3, "final_year") == 37 + 38 + 39 + 40


def test_selling_costs():
    res = dcf.value(CFS, 0.08, 1.0, "end", noi_terminal=150.0, exit_cap=0.075, selling_cost=0.03)
    assert res.tv_gross == pytest.approx(2000.0, rel=1e-12)
    assert res.tv_net == pytest.approx(2000.0 * 0.97, rel=1e-12)
    assert res.pv_terminal == pytest.approx(1940.0 / 1.08**5, rel=1e-12)
    assert res.value == pytest.approx(res.pv_cash_flows + res.pv_terminal, rel=1e-15)
    assert res.terminal_share == pytest.approx(res.pv_terminal / res.value)
    with pytest.raises(ValueError):
        dcf.value(CFS, 0.08, 1.0, "end", noi_terminal=1.0, exit_cap=0.07, reversion_net=5.0)
    with pytest.raises(ValueError):
        dcf.value(CFS, 0.08, 1.0, "end")


@pytest.mark.parametrize("timing", ["end", "mid", "monthly"])
def test_irr_at_value_equals_discount_rate(timing):
    res = dcf.value(CFS, 0.0725, 1.0, timing, noi_terminal=150.0, exit_cap=0.07, selling_cost=0.02)
    assert dcf.irr(res.value, CFS, 1.0, timing, res.tv_net) == pytest.approx(0.0725, abs=1e-10)


def test_flat_perpetuity_closed_form():
    c, r = 1_000_000.0, 0.075
    res = dcf.value([c] * 10, r, 1.0, "end", noi_terminal=c, exit_cap=r, selling_cost=0.0)
    assert res.value == pytest.approx(c / r, rel=1e-12)
    resq = dcf.value([c / 4] * 40, r, 0.25, "end", noi_terminal=c, exit_cap=r)
    assert resq.pv_terminal == pytest.approx(c / r / (1 + r) ** 10, rel=1e-12)


def test_monthly_timing_spreads_cash_flow():
    res = dcf.value([12.0], 0.08, 1.0, "monthly", reversion_net=0.0)
    assert res.pv_cash_flows == pytest.approx(sum(1.0 / 1.08 ** (k / 12) for k in range(1, 13)), rel=1e-12)
