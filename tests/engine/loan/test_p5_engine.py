"""P5 calculator: future draws, extension fees and spread steps, the fully extended schedule, and payment frequencies
(docs/LOAN_SCHEDULE_PLAN.md 3.3 and P5).  Expected figures are worked out here by hand or in closed form."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts.enums import AmortType, DrawPurpose, DrawStatus, PaymentSizing, RateIndex, RateType
from avm.contracts.loan import Draw, ExtensionOption, RateStep
from avm.engine.loan.schedule import build_extended, build_schedule, size_payment
from tests.engine.loan.helpers import S, fixed_terms, loan_input
from tests.engine.loan.test_floating import flat_monthly, floater

B = 1_000_000.0


def _draw(d: date, amount: float, status: DrawStatus = DrawStatus.SCHEDULED) -> Draw:
    return Draw(date=d, amount=amount, purpose=DrawPurpose.TI_LC, status=status)


def _identities(sch) -> None:
    for r in sch.periods:
        assert r.end_balance == pytest.approx(r.begin_balance - r.principal - r.balloon + r.draw, abs=1e-6)
        assert r.payment == pytest.approx(r.interest + r.principal + r.balloon, abs=1e-6)
    for a, b in zip(sch.periods, sch.periods[1:]):
        assert b.begin_balance == pytest.approx(a.end_balance, abs=1e-6)
    assert sum(r.principal + r.balloon for r in sch.periods) == pytest.approx(
        sch.opening_balance + sum(r.draw for r in sch.periods), abs=1e-4)


# ---------------------------------------------------------------- draws

def test_scheduled_draw_enters_the_row_it_falls_in_and_interest_starts_the_next_period():
    base = build_schedule(loan_input(fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"))))
    sch = build_schedule(loan_input(fixed_terms(
        amort_type=S(AmortType.INTEREST_ONLY, "enum"), future_funding=(_draw(date(2026, 6, 15), 100_000.0),))))
    row = next(r for r in sch.periods if r.accrual_start < date(2026, 6, 15) <= r.accrual_end)
    assert row.draw == pytest.approx(100_000.0)
    assert row.end_balance == pytest.approx(B + 100_000.0)
    nxt = sch.periods[sch.periods.index(row) + 1]
    assert nxt.begin_balance == pytest.approx(B + 100_000.0)
    assert nxt.interest == pytest.approx((B + 100_000.0) * 0.06 / 12)
    assert sch.periods[0].interest == pytest.approx(base.periods[0].interest)
    _identities(sch)
    # interest only: the balloon at maturity is the opening balance plus the draw
    assert sch.balloon == pytest.approx(B + 100_000.0)


def test_level_payment_is_resized_on_the_row_after_a_draw_and_amortizes_to_zero():
    sch = build_schedule(loan_input(fixed_terms(future_funding=(_draw(date(2026, 6, 15), 100_000.0),))))
    row = next(r for r in sch.periods if r.draw > 0)
    after = sch.periods[sch.periods.index(row) + 1]
    n_left = 360 - (sch.periods.index(after))  # payments after the first one (k is 1-based, one payment a month)
    expect = size_payment(after.begin_balance, 0.06, n_left, 1, PaymentSizing.THIRTY_360, False)
    assert after.payment == pytest.approx(expect, abs=1e-6)
    assert sch.periods[-1].end_balance == pytest.approx(0.0, abs=1e-4)
    assert sch.balloon == pytest.approx(0.0, abs=1e-4)
    _identities(sch)


@pytest.mark.parametrize("status,date_", [
    (DrawStatus.CONDITIONAL, date(2026, 6, 15)),   # conditional: excluded (V-LN-17)
    (DrawStatus.FUNDED, date(2026, 6, 15)),        # funded with a future date: excluded (V-LN-17)
    (DrawStatus.SCHEDULED, date(2026, 1, 1)),      # on the balance date: already in the reported balance
])
def test_draws_that_are_not_scheduled_forward_do_not_change_the_schedule(status, date_):
    plain = build_schedule(loan_input(fixed_terms()))
    sch = build_schedule(loan_input(fixed_terms(future_funding=(_draw(date_, 100_000.0, status),))))
    assert sch == plain


# ---------------------------------------------------------------- extensions

def _ext(seq: int, months: int | None = None, fee: float | None = None, bump: float | None = None,
         exercised: bool = False, new: date | None = None) -> ExtensionOption:
    return ExtensionOption(seq=seq, months=months, fee_pct=fee, spread_step=bump, exercised=exercised,
                           new_maturity_date=new)


def test_exercised_extension_moves_the_base_case_and_charges_its_fee_on_the_extension_date():
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                    extensions=(_ext(1, months=60, fee=0.0025, exercised=True),))
    sch = build_schedule(loan_input(t))
    assert sch.maturity_date == date(2061, 1, 1)
    fee_rows = [r for r in sch.periods if r.fee is not None]
    assert len(fee_rows) == 1
    row = fee_rows[0]
    assert row.due_date == date(2056, 1, 1)
    assert row.fee == pytest.approx(0.0025 * row.end_balance)
    assert row.payment == pytest.approx(row.interest)  # the fee is not in the payment
    _identities(sch)


def test_unexercised_option_leaves_the_base_case_alone_and_the_fully_extended_schedule_runs_out():
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                    extensions=(_ext(1, months=60, fee=0.0025), _ext(2, months=60, fee=0.005)))
    base = build_schedule(loan_input(t))
    assert base.maturity_date == date(2056, 1, 1)
    assert all(r.fee is None for r in base.periods)
    ext = build_extended(loan_input(t))
    assert ext is not None and ext.maturity_date == date(2066, 1, 1)
    fees = {r.due_date: r.fee for r in ext.periods if r.fee is not None}
    assert fees[date(2056, 1, 1)] == pytest.approx(0.0025 * B)
    assert fees[date(2061, 1, 1)] == pytest.approx(0.005 * B)
    # interest only through the extension: the balloon is paid at the fully extended maturity, not earlier
    assert ext.periods[-1].balloon == pytest.approx(B)
    assert all(r.balloon == 0.0 for r in ext.periods[:-1])
    _identities(ext)


def test_no_extension_options_means_no_extended_schedule():
    assert build_extended(loan_input(fixed_terms())) is None


def test_extension_spread_step_adds_to_a_floater_from_the_extension_date():
    curve = flat_monthly(0.04)
    t_over = dict(amort_type=S(AmortType.INTEREST_ONLY, "enum"), spread=S(0.02, "rate"),
                  extensions=(_ext(1, months=60, bump=0.005, fee=None),))
    ext = build_extended(floater(curve, **t_over))
    assert ext is not None
    before = [r for r in ext.periods if r.due_date <= date(2056, 1, 1)]
    after = [r for r in ext.periods if r.due_date > date(2056, 1, 1)]
    assert before and after
    assert all(r.rate == pytest.approx(0.06) for r in before)
    assert all(r.rate == pytest.approx(0.065) for r in after)
    # the base case (option not exercised) keeps 6 percent throughout
    base = build_schedule(floater(curve, **t_over))
    assert all(r.rate == pytest.approx(0.06) for r in base.periods)


def test_two_exercised_options_chain_from_the_first_new_maturity():
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                    extensions=(_ext(1, months=24, exercised=True), _ext(2, months=36, exercised=True)))
    assert build_schedule(loan_input(t)).maturity_date == date(2061, 1, 1)  # 2056 + 24 + 36 months


# ---------------------------------------------------------------- payment frequencies

@pytest.mark.parametrize("p", [1, 3, 6, 12])
def test_payment_frequency_amortizes_to_zero_on_its_own_calendar(p):
    t = fixed_terms(payment_months=S(p, "months"), amort_months=S(360, "months"),
                    first_payment_date=S(date(2026, 1 + p, 1) if p < 12 else date(2027, 1, 1), "date"))
    sch = build_schedule(loan_input(t))
    assert len(sch.periods) == 360 // p
    assert all(r.days > 0 for r in sch.periods)
    assert sch.periods[-1].end_balance == pytest.approx(0.0, abs=1e-4)
    _identities(sch)
    # the periodic rate is the annual rate times p/12: first payment of a semi-annual loan
    if p == 6:
        assert sch.periods[0].interest == pytest.approx(B * 0.06 * 6 / 12)


def test_interest_only_quarterly_then_annual_keeps_the_balance_until_maturity():
    t = fixed_terms(payment_months=S(3, "months"), amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                    first_payment_date=S(date(2026, 4, 1), "date"), maturity_date=S(date(2036, 1, 1), "date"))
    sch = build_schedule(loan_input(t))
    assert sch.periods[0].interest == pytest.approx(B * 0.06 * 3 / 12)
    assert sch.balloon == pytest.approx(B)
    _identities(sch)


# ---------------------------------------------------------------- rate step with recast (fixed)

def test_rate_step_resizes_the_payment_on_the_remaining_periods():
    t = fixed_terms(rate_steps=(RateStep(effective=date(2030, 1, 1), kind="rate", value=0.07),))
    sch = build_schedule(loan_input(t))
    k = next(i for i, r in enumerate(sch.periods) if r.rate == pytest.approx(0.07))
    row = sch.periods[k]
    n_left = 360 - k
    expect = size_payment(row.begin_balance, 0.07, n_left, 1, PaymentSizing.THIRTY_360, False)
    assert row.payment - row.interest == pytest.approx(expect - row.begin_balance * 0.07 / 12, abs=1e-6)
    assert sch.periods[-1].end_balance == pytest.approx(0.0, abs=1e-4)
    _identities(sch)
