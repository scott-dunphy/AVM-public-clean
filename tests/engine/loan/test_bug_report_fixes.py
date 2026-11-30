"""Loan fixes from the November 2026 bug report: the Prime index floor, the extended schedule inside an exercised
extension, no recast mid-life, the payoff clamp on a draw row, the horizon boundary, past prepayment anniversaries,
and the row and curve guards."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts.enums import (
    AmortType,
    DayCount,
    DrawPurpose,
    DrawStatus,
    FloatingAmortBasis,
    Frequency,
    RateIndex,
    RateType,
)
from avm.contracts.loan import Draw, RateCurve, RatePoint, RateStep
from avm.contracts.periods import Grid
from avm.engine.loan import build_schedule
from avm.engine.loan.align import align
from avm.engine.loan.prepay import anniversaries, prepay_cost
from avm.engine.loan.rates import CurveView, IncompleteTerms
from avm.engine.loan.schedule import build_extended
from tests.engine.loan.helpers import S, fixed_terms, loan_input
from tests.engine.loan.test_floating import flat_monthly, floater
from tests.engine.loan.test_p5_engine import _ext
from tests.engine.loan.test_review_fixes import _prime

TOL = 1e-9


def test_prime_index_floor_applies_to_implied_prime_not_the_raw_forward():
    # flat 4% forward + 3.20% proxy = 7.20% Prime; a 7.50% Prime floor binds, then the 1.00% margin: 8.50%
    s = build_schedule(_prime(index_floor=S(0.075, "rate")))
    assert s.periods[0].index_rate == pytest.approx(0.075, abs=TOL)
    assert s.periods[0].rate == pytest.approx(0.085, abs=TOL)
    # a floor below Prime does not bind
    s = build_schedule(_prime(index_floor=S(0.06, "rate")))
    assert s.periods[0].rate == pytest.approx(0.082, abs=TOL)


def test_extended_schedule_runs_for_a_loan_inside_an_exercised_extension():
    # contractual maturity 2027-01; option 1 (+12 months) exercised, option 2 (+12 months) open; balance date 2027-06
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"), amort_months=None,
                    maturity_date=S(date(2027, 1, 1), "date"), balance_date=S(date(2027, 6, 1), "date"),
                    extensions=(_ext(1, months=12, exercised=True), _ext(2, months=12)))
    base = build_schedule(loan_input(t))
    assert base.maturity_date == date(2028, 1, 1)
    ext = build_extended(loan_input(t))
    assert ext is not None and ext.maturity_date == date(2029, 1, 1)


def test_no_recast_keeps_the_original_payment_when_run_mid_life_after_a_rate_step():
    step = RateStep(effective=date(2028, 1, 1), kind="rate", value=0.08)
    t0 = fixed_terms(rate_steps=(step,), recast_on_step=S(False, "bool"))
    full = build_schedule(loan_input(t0))
    row = next(r for r in full.periods if r.due_date == date(2029, 2, 1))
    mid = fixed_terms(rate_steps=(step,), recast_on_step=S(False, "bool"),
                      balance_date=S(date(2029, 1, 1), "date"), current_balance=S(row.begin_balance, "usd"))
    s = build_schedule(loan_input(mid))
    assert s.periods[0].payment == pytest.approx(row.payment, abs=1e-6)


def test_matures_on_the_day_after_the_horizon_is_inside_the_grid():
    # hold_years=10 -> K=11 projected periods, ending 2036-12-31; maturity 2037-01-01 accrues through 2036-12-31
    g = Grid.build(Frequency.ANNUAL, 10, date(2026, 1, 1))
    assert g.periods[-1].end == date(2036, 12, 31)
    al = align(build_schedule(loan_input(fixed_terms(maturity_date=S(date(2037, 1, 1), "date")))), g)
    assert al.matures_in_period == 11
    assert al.balance_at_horizon is None
    # early payoff inside the hold (maturity past horizon): no balance beyond the horizon either
    paid = fixed_terms(amort_months=S(12, "months"), maturity_date=S(date(2040, 1, 1), "date"))
    al_early = align(build_schedule(loan_input(paid)), g)
    assert al_early.matures_in_period == 1
    assert al_early.balance_at_horizon is None


def test_payoff_clamped_on_a_row_with_a_scheduled_draw():
    # fixed principal larger than begin_balance on the same row as a scheduled draw must not drive end_balance negative
    t = fixed_terms(
        current_balance=S(100_000.0, "usd"),
        original_balance=S(100_000.0, "usd"),
        amort_type=S(AmortType.FIXED_PRINCIPAL, "enum"),
        amort_months=None,
        fixed_principal_amount=S(150_000.0, "usd"),
        maturity_date=S(date(2027, 1, 1), "date"),
        future_funding=(Draw(date=date(2026, 1, 15), amount=25_000.0, purpose=DrawPurpose.CAPEX, status=DrawStatus.SCHEDULED),),
    )
    s = build_schedule(loan_input(t))
    r0 = s.periods[0]
    assert r0.principal == pytest.approx(100_000.0, abs=TOL)
    assert r0.draw == pytest.approx(25_000.0, abs=TOL)
    assert r0.end_balance == pytest.approx(25_000.0, abs=TOL)
    assert all(r.end_balance >= -TOL for r in s.periods)


def test_assumed_rate_floater_resizes_principal_after_a_scheduled_draw():
    c = flat_monthly(0.05)
    draw = Draw(date=date(2026, 3, 15), amount=500_000.0, purpose=DrawPurpose.CAPEX, status=DrawStatus.SCHEDULED)
    base_kw = dict(
        rate_type=S(RateType.FLOATING, "enum"),
        index=S(RateIndex.TERM_SOFR_1M, "enum"),
        spread=S(0.02, "rate"),
        note_rate=None,
        day_count=S(DayCount.THIRTY_360, "enum"),
        floating_amort_basis=S(FloatingAmortBasis.FIXED_AT_ASSUMED_RATE, "enum"),
        assumed_amort_rate=S(0.06, "rate"),
        maturity_date=S(date(2031, 1, 1), "date"),
    )
    s_nodraw = build_schedule(floater(c, **base_kw))
    s_draw = build_schedule(floater(c, future_funding=(draw,), **base_kw))
    # draw lands on row 3 (accruing Mar 1 -> Apr 1); row 4 principal must step up to amortize the higher balance
    assert s_draw.periods[2].draw == pytest.approx(500_000.0, abs=TOL)
    assert s_draw.periods[3].principal > s_nodraw.periods[3].principal * 1.4
    # subsequent rows continue growing by (1 + r_a) from the re-anchored principal
    ra_p = 0.06 / 12.0
    assert s_draw.periods[4].principal == pytest.approx(s_draw.periods[3].principal * (1.0 + ra_p), rel=1e-9)


def test_funded_draw_before_balance_date_sizes_from_current_balance():
    # original_balance 1M + funded 500k draw before balance_date -> current_balance 1.45M must not size off 1M
    funded = Draw(date=date(2026, 6, 1), amount=500_000.0, purpose=DrawPurpose.CAPEX, status=DrawStatus.FUNDED)
    t = fixed_terms(
        original_balance=S(1_000_000.0, "usd"),
        current_balance=S(1_450_000.0, "usd"),
        balance_date=S(date(2028, 1, 1), "date"),
        future_funding=(funded,),
    )
    s = build_schedule(loan_input(t))
    # level payment on 1.45M over 336 remaining months at 6% is ~8,915 (vs ~5,996 on 1M which wouldn't cover interest)
    assert s.payment_amount is not None and s.payment_amount > 8_500.0
    assert s.periods[0].principal > 0.0


def test_prepay_anniversaries_start_after_the_balance_date_and_a_repaid_loan_has_no_balance():
    t = fixed_terms(balance_date=S(date(2030, 6, 1), "date"), current_balance=S(900_000.0, "usd"))
    s = build_schedule(loan_input(t))
    assert all(d > date(2030, 6, 1) for d in anniversaries(t, s))
    assert anniversaries(t, s)[0] == date(2031, 1, 1)
    # amortized to zero before maturity: nothing to prepay
    paid = fixed_terms(amort_months=S(12, "months"), maturity_date=S(date(2030, 1, 1), "date"))
    s = build_schedule(loan_input(paid))
    assert prepay_cost(paid, s, date(2028, 6, 1)).status == "no_balance"


def test_row_limit_and_maturity_before_the_first_accrual_are_incomplete():
    with pytest.raises(IncompleteTerms):
        build_schedule(loan_input(fixed_terms(maturity_date=S(date(2999, 1, 1), "date"))))
    # off-by-one stub: 2026-01-15..2075-12-31 is 600 regular rows + 1 Dec-31 stub = 601 > max_rows 600
    with pytest.raises(IncompleteTerms):
        build_schedule(loan_input(fixed_terms(
            first_payment_date=S(date(2026, 1, 15), "date"),
            balance_date=S(date(2026, 1, 1), "date"),
            maturity_date=S(date(2075, 12, 31), "date"),
            amort_type=S(AmortType.INTEREST_ONLY, "enum"),
            amort_months=None,
        )))
    # mistyped early first_payment_date must not spin timeline indefinitely
    with pytest.raises(IncompleteTerms):
        build_schedule(loan_input(fixed_terms(
            first_payment_date=S(date(1900, 1, 1), "date"),
            balance_date=S(date(2026, 1, 1), "date"),
            maturity_date=S(date(2031, 1, 1), "date"),
            amort_type=S(AmortType.INTEREST_ONLY, "enum"),
            amort_months=None,
        )))
    with pytest.raises(IncompleteTerms):
        CurveView(flat_monthly(0.04)).fwd(date(2026, 3, 1), date(2026, 3, 1))
    # non-positive DF and duplicate dates raise IncompleteTerms
    with pytest.raises(IncompleteTerms):
        CurveView(RateCurve(curve="sofr", curve_date=date(2026, 1, 1), source="test",
                            points=(RatePoint(date=date(2026, 1, 1), df=1.0),
                                    RatePoint(date=date(2026, 2, 1), df=0.0))))
    with pytest.raises(IncompleteTerms):
        CurveView(RateCurve(curve="sofr", curve_date=date(2026, 1, 1), source="test",
                            points=(RatePoint(date=date(2026, 1, 1), df=1.0),
                                    RatePoint(date=date(2026, 1, 1), df=0.99))))
