"""Floating-rate schedule (docs/LOAN_SCHEDULE_PLAN.md 3.4, 6.2).  Each forward is checked by hand; the schedule is
checked against the fixed-rate schedule it must reproduce."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from avm.contracts import DayCount, add_months
from avm.contracts.enums import AmortType, FloatingAmortBasis, RateIndex, RateType
from avm.contracts.loan import LoanInput, RateCurve, RatePoint
from avm.engine.loan.rates import CurveView
from avm.engine.loan.schedule import build_schedule
from tests.engine.loan.helpers import S, fixed_terms, loan_input

CD = date(2026, 1, 1)


def curve_from(points: list[tuple[date, float]], curve_date: date = CD) -> RateCurve:
    return RateCurve(curve="sofr", curve_date=curve_date, source="test",
                     points=tuple(RatePoint(date=d, df=df) for d, df in points))


def flat_monthly(rate: float, months: int = 480, start: date = CD) -> RateCurve:
    """Discount factors at monthly points, chained at the flat rate: each one-month forward on a monthly point is
    exactly ``rate``, so a floater on this curve must reproduce the fixed-rate loan."""
    pts = [(start, 1.0)]
    for i in range(months):
        a, b = add_months(start, i), add_months(start, i + 1)
        pts.append((b, pts[-1][1] / (1.0 + rate * (b - a).days / 360.0)))
    return curve_from(pts, start)


def floater(curve: RateCurve | None, **over) -> LoanInput:
    base = dict(rate_type=S(RateType.FLOATING, "enum"), index=S(RateIndex.TERM_SOFR_1M, "enum"),
                spread=S(0.0, "rate"), note_rate=None, day_count=S(DayCount.THIRTY_360, "enum"))
    base.update(over)
    inp = loan_input(fixed_terms(**base))
    return inp.model_copy(update={"curve": curve})


# ---------------------------------------------------------------- forwards by hand

def test_one_month_forward_is_the_user_formula():
    # DF(t) = 0.99 and DF(t + 31 days) = 0.9858: (0.99 / 0.9858 - 1) x 360 / 31
    a, b = CD, CD + timedelta(days=31)
    view = CurveView(curve_from([(a, 0.99), (b, 0.9858), (b + timedelta(days=30), 0.98)]))
    f, extrap = view.fwd(a, b)
    assert f == pytest.approx((0.99 / 0.9858 - 1.0) * 360.0 / 31.0, rel=1e-12)
    assert extrap is False


def test_missing_date_is_log_linear_between_neighbours():
    a, mid, b = CD, CD + timedelta(days=2), CD + timedelta(days=4)
    view = CurveView(curve_from([(a, 1.0), (b, 0.98), (b + timedelta(days=10), 0.97)]))
    df_mid, _ = view.df(mid)
    assert df_mid == pytest.approx((1.0 * 0.98) ** 0.5, rel=1e-12)


def test_window_past_the_last_row_holds_the_last_forward_flat():
    pts = [(CD, 1.0), (CD + timedelta(days=30), 0.995), (CD + timedelta(days=60), 0.99)]
    view = CurveView(curve_from(pts))
    f_last = (0.995 / 0.99 - 1.0) * 360.0 / 30.0
    f_far, extrap = view.fwd(CD + timedelta(days=200), CD + timedelta(days=230))
    assert extrap is True
    # held flat by compounding the last forward per day: within about 2 bp for windows this far out, not exact
    assert f_far == pytest.approx(f_last, abs=2e-4)


# ---------------------------------------------------------------- the schedule

def test_flat_curve_floater_reproduces_the_fixed_schedule():
    # recast on each reset, 30/360 accrual and sizing (the annuity identity holds exactly): the same payments and
    # balances as the 6.00% fixed loan.  On Actual/360 accrual a recast re-sizes on the actual balance, so the paths
    # differ by design (the balance carries the extra days); that is not a reproduction test.
    fixed = build_schedule(loan_input(fixed_terms()))
    fl = build_schedule(floater(flat_monthly(0.06), floating_amort_basis=S(FloatingAmortBasis.RECAST_EACH_RESET, "enum"),
                                spread=S(0.0, "rate")))
    assert len(fl.periods) == len(fixed.periods)
    assert max(abs(r.rate - 0.06) for r in fl.periods) < 1e-9
    assert fl.total_interest == pytest.approx(fixed.total_interest, abs=0.01)
    assert max(abs(a.end_balance - b.end_balance) for a, b in zip(fixed.periods, fl.periods)) < 0.01
    assert max(abs(a.payment - b.payment) for a, b in zip(fixed.periods, fl.periods)) < 0.01
    assert all(r.rate_source == "curve" for r in fl.periods)


def test_index_and_spread_and_floors_and_cap_compose_in_order():
    # index 4.00%, index floor 5.00% (raises it), spread 1.00%, all-in floor 5.50%, cap 6.00%: 5.00 + 1.00 = 6.00
    c = flat_monthly(0.04)
    t_over = dict(index_floor=S(0.05, "rate"), spread=S(0.01, "rate"), all_in_floor=S(0.055, "rate"),
                  rate_cap=S(0.06, "rate"))
    s = build_schedule(floater(c, **t_over))
    assert s.periods[0].index_rate == pytest.approx(0.05, abs=1e-12)
    assert s.periods[0].rate == pytest.approx(0.06, abs=1e-12)  # 5+1 = 6, cap 6: not above
    # a negative spread: 4.00 - 2.00 = 2.00, raised to the 5.50 all-in floor
    s2 = build_schedule(floater(c, spread=S(-0.02, "rate"), all_in_floor=S(0.055, "rate")))
    assert s2.periods[0].rate == pytest.approx(0.055, abs=1e-12)
    # cap binds on a high index: 4.00 + 3.00 = 7.00 capped to 6.50
    s3 = build_schedule(floater(c, spread=S(0.03, "rate"), rate_cap=S(0.065, "rate")))
    assert s3.periods[0].rate == pytest.approx(0.065, abs=1e-12)


def test_reset_is_held_between_resets():
    # 4.00% for the first three months, 5.00% after: with a 3-month reset, rows 1-3 hold the first reset's index
    pts = [(add_months(CD, i), 1.0) for i in range(1)]
    chain = [(CD, 1.0)]
    for i in range(60):
        a, b = add_months(CD, i), add_months(CD, i + 1)
        r = 0.04 if i < 3 else 0.05
        chain.append((b, chain[-1][1] / (1.0 + r * (b - a).days / 360.0)))
    s = build_schedule(floater(curve_from(chain), reset_months=S(3, "months")))
    idx = [r.index_rate for r in s.periods[:6]]
    assert idx[0] == pytest.approx(idx[1], abs=1e-12) == pytest.approx(idx[2], abs=1e-12)
    assert idx[3] != pytest.approx(idx[2], abs=1e-6)


def test_lookback_moves_the_determination_date_back_in_days():
    # the first row accrues from CD; a 5-day lookback reads the window from CD - 5 days, before the curve date
    c = curve_from([(CD, 1.0), (CD + timedelta(days=60), 0.99)], CD)
    s = build_schedule(floater(c, lookback_days=S(5, "days"), current_index_rate=S(0.03, "rate")))
    assert s.periods[0].index_rate == pytest.approx(0.03, abs=1e-12)  # given: det <= curve date
    assert s.periods[0].rate_source == "given"


def test_window_before_the_curve_date_is_moved_and_noted():
    c = flat_monthly(0.04, start=CD)
    s = build_schedule(floater(c, lookback_days=S(40, "days")))
    assert "window_moved" in s.curve_notes


def test_a_loan_longer_than_the_curve_holds_the_last_forward_and_is_noted():
    c = flat_monthly(0.04, months=24)
    s = build_schedule(floater(c))
    assert "extrapolated" in s.curve_notes
    assert any(r.rate_source == "flat" for r in s.periods)
    assert s.periods[-1].rate == pytest.approx(0.04, abs=1e-4)


def test_prime_uses_the_one_month_forward_plus_the_prime_spread():
    c = flat_monthly(0.04)
    s = build_schedule(floater(c, index=S(RateIndex.PRIME, "enum"), spread=None,
                               current_index_rate=S(0.072, "rate")).model_copy(
        update={"settings": floater(c).settings.model_copy(update={"prime_proxy_spread": 0.02})}))
    assert s.periods[0].rate == pytest.approx(0.06, abs=1e-9)  # 4.00 + 2.00
    assert "proxy:prime" in s.curve_notes and s.periods[0].rate_source == "proxy"
    assert s.spread_base == pytest.approx(0.0)  # the proxy is in the index rate (implied Prime), not the margin
    assert s.periods[0].index_rate == pytest.approx(0.06, abs=1e-9)


def test_prime_without_a_spread_derives_it_from_the_current_index():
    c = flat_monthly(0.04)
    s = build_schedule(floater(c, index=S(RateIndex.PRIME, "enum"), spread=None, current_index_rate=S(0.072, "rate")))
    # spread = current prime (7.20) - the 1-month forward at the curve date (4.00) = 3.20
    assert s.periods[0].rate == pytest.approx(0.04 + 0.032, abs=1e-6)


def test_other_index_is_the_current_all_in_rate_held_flat():
    s = build_schedule(floater(None, index=S(RateIndex.OTHER, "enum"), spread=None,
                               current_all_in_rate=S(0.061, "rate")))
    assert all(r.rate == pytest.approx(0.061, abs=1e-12) for r in s.periods)
    assert "proxy:other" in s.curve_notes


def test_assumed_rate_principal_is_fixed_up_front():
    # principal_i = (P_a - r_a B_0)(1 + r_a)^i, whatever the index does afterwards
    c = flat_monthly(0.05)
    s = build_schedule(floater(c, assumed_amort_rate=S(0.06, "rate"),
                               floating_amort_basis=S(FloatingAmortBasis.FIXED_AT_ASSUMED_RATE, "enum")))
    b0 = s.periods[0].begin_balance
    ra = 0.06 / 12.0
    pa = b0 * ra / (1.0 - (1.0 + ra) ** -360)
    pa = round(pa, 2)
    for i in (0, 1, 2, 50):
        expected = (pa - ra * b0) * (1.0 + ra) ** i
        assert s.periods[i].principal == pytest.approx(expected, abs=0.02)


def test_spread_step_changes_the_spread_from_its_effective_date():
    from avm.contracts import RateStep

    c = flat_monthly(0.04)
    steps = (RateStep(effective=add_months(CD, 12), kind="spread", value=0.03),)
    s = build_schedule(floater(c, spread=S(0.01, "rate"), amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                               amort_months=None, payment_sizing=None, rate_steps=steps))
    assert s.periods[0].rate == pytest.approx(0.05, abs=1e-9)
    assert s.periods[13].rate == pytest.approx(0.07, abs=1e-9)


def test_a_rate_step_on_a_floater_is_ignored_and_noted():
    from avm.contracts import RateStep

    c = flat_monthly(0.04)
    s = build_schedule(floater(c, rate_steps=(RateStep(effective=add_months(CD, 6), kind="rate", value=0.09),)))
    assert "rate_step_ignored" in s.curve_notes
    assert s.periods[10].rate == pytest.approx(0.04, abs=1e-9)


def test_floater_without_a_curve_names_the_curve():
    from avm.engine.loan.rates import IncompleteTerms

    with pytest.raises(IncompleteTerms) as e:
        build_schedule(floater(None))
    assert "curve" in e.value.missing
