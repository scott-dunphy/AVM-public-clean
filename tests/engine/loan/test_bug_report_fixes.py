"""Loan fixes from the November 2026 bug report: the Prime index floor, the extended schedule inside an exercised
extension, no recast mid-life, the payoff clamp on a draw row, the horizon boundary, past prepayment anniversaries,
and the row and curve guards."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts.enums import AmortType, Frequency
from avm.contracts.loan import RateStep
from avm.contracts.periods import Grid
from avm.engine.loan import build_schedule
from avm.engine.loan.align import align
from avm.engine.loan.prepay import anniversaries, prepay_cost
from avm.engine.loan.rates import CurveView, IncompleteTerms
from avm.engine.loan.schedule import build_extended
from tests.engine.loan.helpers import S, fixed_terms, loan_input
from tests.engine.loan.test_floating import flat_monthly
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
    g = Grid.build(Frequency.ANNUAL, 10, date(2026, 1, 1))  # ends 2035-12-31
    al = align(build_schedule(loan_input(fixed_terms(maturity_date=S(date(2036, 1, 1), "date")))), g)
    assert al.matures_in_period == 10
    assert al.balance_at_horizon is None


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
    with pytest.raises(IncompleteTerms):
        CurveView(flat_monthly(0.04)).fwd(date(2026, 3, 1), date(2026, 3, 1))
