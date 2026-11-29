"""Loan engine fixes from the loan-area review: the Prime margin and its spread steps, an extension option with no
months or date, a zero balance with no funding date, and the historical roll-forward not adding curve facts."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import add_months
from avm.contracts.enums import AmortType, RateIndex, RateType
from avm.contracts.loan import ExtensionOption, RateStep
from avm.engine.loan import build_schedule
from avm.engine.loan.run import debt_result
from tests.engine.loan.helpers import S, fixed_terms, loan_input
from tests.engine.loan.test_floating import CD, floater, flat_monthly

TOL = 1e-9


def _prime(**over):
    base = dict(index=S(RateIndex.PRIME, "enum"), current_index_rate=S(0.072, "rate"), spread=S(0.01, "rate"),
                floating_amort_basis=None, amort_type=S(AmortType.INTEREST_ONLY, "enum"), amort_months=None,
                payment_sizing=None)
    base.update(over)
    return floater(flat_monthly(0.04), **base)


def test_prime_adds_the_loan_margin_on_top_of_the_proxy():
    # flat 4% forward; the Prime proxy is 7.20% - 4.00% = 3.20% of spread, so the first row is 4% + 3.20% + 1.00%
    s = build_schedule(_prime())
    assert s.periods[0].rate == pytest.approx(0.082, abs=TOL)
    assert s.spread_base == pytest.approx(0.01, abs=TOL)  # the margin; the proxy is in the index (implied Prime)
    assert s.periods[0].index_rate == pytest.approx(0.072, abs=TOL)


def test_prime_without_a_margin_is_the_proxy_alone():
    s = build_schedule(_prime(spread=None))
    assert s.periods[0].rate == pytest.approx(0.072, abs=TOL)


def test_prime_spread_step_replaces_the_margin_and_keeps_the_proxy():
    step = RateStep(effective=add_months(CD, 12), kind="spread", value=0.013)
    s = build_schedule(_prime(rate_steps=(step,)))
    before = [p for p in s.periods if p.accrual_start < step.effective]
    after = [p for p in s.periods if p.accrual_start >= step.effective]
    assert before[0].rate == pytest.approx(0.082, abs=TOL)
    assert after[0].rate == pytest.approx(0.04 + 0.032 + 0.013, abs=TOL)


def test_an_extension_with_neither_months_nor_a_date_leaves_the_base_schedule_standing():
    t = fixed_terms(extensions=(ExtensionOption(seq=1, fee_pct=0.0025),))
    debt, reasons = debt_result(loan_input(t), None)
    assert reasons == ()
    assert debt.schedule is not None and debt.schedule.periods
    assert debt.extended_schedule is None


def test_a_zero_balance_without_a_funding_date_gives_no_prepay_quotes_and_no_error():
    t = fixed_terms(current_balance=S(0.0, "usd"), funding_date=None)
    debt, _ = debt_result(loan_input(t), None)
    assert debt.schedule is not None and not debt.schedule.periods
    assert debt.prepay == ()


def test_historical_roll_forward_does_not_add_a_window_moved_note():
    # funded two years before the curve date: the past periods' windows start before the curve, the forward windows do
    # not move, so the loan has no curve note
    t = dict(funding_date=S(date(2024, 1, 1), "date"), first_payment_date=S(date(2024, 2, 1), "date"),
             balance_date=S(CD, "date"), current_balance=None, index=S(RateIndex.TERM_SOFR_1M, "enum"),
             spread=S(0.02, "rate"), rate_type=S(RateType.FLOATING, "enum"), note_rate=None,
             amort_type=S(AmortType.LEVEL_PAYMENT, "enum"))
    s = build_schedule(floater(flat_monthly(0.04), **t))
    assert "window_moved" not in s.curve_notes
