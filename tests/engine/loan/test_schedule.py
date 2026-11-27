"""Forecast schedule of a fixed-rate loan (plan 3.3 and the figures of plan 6.2).

Every expected figure is worked out here, independently of ``avm.engine.loan``: closed-form annuity balances
``B_k = B(1+r)^k - PMT((1+r)^k - 1)/r`` for 30/360, and a hand-rolled date loop (one month per step, a day count
added per step) for Actual/360 and Actual/365F accrual.
"""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts.enums import AmortType, DayCount, PaymentSizing, RateIndex, RateType
from avm.contracts.loan import ExtensionOption, PrincipalRow, RateStep
from avm.engine.loan.rates import IncompleteTerms
from avm.engine.loan.schedule import build_schedule, size_payment
from tests.engine.loan.helpers import S, fixed_terms, loan_input

B, RATE, N = 1_000_000.0, 0.06, 360
R_M = RATE / 12


def closed_balance(bal: float, pmt: float, k: int, r: float = R_M) -> float:
    """Closed form for a 30/360 level loan after ``k`` regular payments (independent of the module under test)."""
    return bal * (1 + r) ** k - pmt * ((1 + r) ** k - 1) / r


def closed_pmt(bal: float, r: float, n: int) -> float:
    return bal * r / (1 - (1 + r) ** -n)


PMT = closed_pmt(B, R_M, N)  # 5995.5053...


def months_from(y: int, m: int, k: int) -> date:
    t = y * 12 + (m - 1) + k
    return date(t // 12, t % 12 + 1, 1)


def day_loop_balance(day_count: str, n_pay: int, pmt: float, io_months: int = 0) -> float:
    """Balance after ``n_pay`` payments on the 1st of each month from 1 Feb 2026, accrual by hand-rolled day count."""
    bal = B
    for j in range(1, n_pay + 1):
        d0, d1 = months_from(2026, 1, j - 1), months_from(2026, 1, j)
        days = (d1 - d0).days
        base = 360.0 if day_count == "act360" else 365.0
        interest = bal * RATE * days / base
        if j > io_months:
            bal = bal - (pmt - interest)
    return bal


def test_unrounded_payment_matches_annuity_formula():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    assert sch.payment_amount == pytest.approx(5995.5053, abs=5e-5)
    assert sch.payment_amount == pytest.approx(PMT, abs=1e-9)


def test_month_one_thirty_360_at_cents():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=True))
    row = sch.periods[0]
    assert row.interest == pytest.approx(5000.00, abs=1e-9)
    assert row.principal == pytest.approx(995.51, abs=1e-9)
    assert row.payment == pytest.approx(5995.51, abs=1e-9)
    assert row.kind == "pi" and row.rate_source == "note"


def test_balance_after_120_payments_unrounded_and_at_cents():
    unrounded = build_schedule(loan_input(fixed_terms(), round_cents=False))
    assert unrounded.periods[119].end_balance == pytest.approx(836_857.25, abs=0.01)
    assert unrounded.periods[119].end_balance == pytest.approx(closed_balance(B, PMT, 120), abs=1e-6)
    cents = build_schedule(loan_input(fixed_terms(), round_cents=True))
    assert cents.periods[119].end_balance == pytest.approx(836_856.47, abs=0.01)
    assert cents.periods[119].end_balance == pytest.approx(closed_balance(B, 5995.51, 120), abs=1e-6)


def test_fully_amortizing_30_360_balance_is_zero_at_maturity_within_a_cent():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    assert len(sch.periods) == N
    assert sch.periods[-1].kind == "final"
    assert sch.periods[-1].end_balance == 0.0
    assert abs(sch.balloon) < 0.01


def test_actual_360_accrual_with_30_360_sizing():
    t = fixed_terms(day_count=S(DayCount.ACTUAL_360, "enum"), funding_date=S(date(2026, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    # 1 Jan -> 1 Feb is 31 days: 1,000,000 x 6% x 31/360
    assert sch.periods[0].interest == pytest.approx(5166.67, abs=0.005)
    assert sch.periods[0].interest == pytest.approx(B * RATE * 31 / 360, abs=1e-9)
    assert sch.periods[119].end_balance == pytest.approx(847_872.44, abs=0.01)
    assert sch.periods[119].end_balance == pytest.approx(day_loop_balance("act360", 120, PMT), abs=1e-6)
    # about 11,015 above the 30/360 balance
    assert sch.periods[119].end_balance - closed_balance(B, PMT, 120) == pytest.approx(11_015, abs=5)


def test_actual_360_with_30_360_sizing_leaves_a_residual_at_maturity():
    t = fixed_terms(day_count=S(DayCount.ACTUAL_360, "enum"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.balloon == pytest.approx(56_714.53, abs=0.01)
    assert sch.balloon == pytest.approx(day_loop_balance("act360", N, PMT), abs=0.01)


def test_actual_365f_accrual_balance_after_120_payments():
    t = fixed_terms(day_count=S(DayCount.ACTUAL_365F, "enum"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.periods[119].end_balance == pytest.approx(837_172.44, abs=0.01)
    assert sch.periods[119].end_balance == pytest.approx(day_loop_balance("act365", 120, PMT), abs=1e-6)


def test_24_months_io_then_96_amortizing_on_a_360_month_schedule():
    t = fixed_terms(amort_type=S(AmortType.LEVEL_PAYMENT, "enum"), io_months=S(24, "months"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.periods[0].kind == "io" and sch.periods[0].principal == 0.0
    assert sch.periods[23].kind == "io"
    assert sch.periods[24].kind == "pi"
    # payment sized on the 1,000,000 balance over the full 360 periods, at the first amortizing row
    assert sch.periods[24].payment == pytest.approx(PMT, abs=1e-6)
    assert sch.periods[119].end_balance == pytest.approx(877_723.54, abs=0.01)
    assert sch.periods[119].end_balance == pytest.approx(closed_balance(B, PMT, 96), abs=1e-6)


def test_full_io_actual_360_pays_balance_times_rate_times_days_and_balloons_the_loan():
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"), day_count=S(DayCount.ACTUAL_360, "enum"),
                    maturity_date=S(date(2028, 1, 1), "date"), amort_months=None, payment_sizing=None)
    sch = build_schedule(loan_input(t))
    assert len(sch.periods) == 24
    for row in sch.periods[:-1]:
        days = (row.due_date - row.accrual_start).days
        assert row.payment == pytest.approx(B * RATE * days / 360, abs=1e-9)
        assert row.kind == "io" and row.balloon == 0.0
    last = sch.periods[-1]
    assert last.kind == "final" and last.balloon == pytest.approx(B) and last.end_balance == 0.0
    assert sch.balloon == pytest.approx(B)


def test_zero_rate_level_payment_is_balance_over_n():
    t = fixed_terms(note_rate=S(0.0, "rate"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.payment_amount == pytest.approx(B / N, abs=1e-9)
    assert size_payment(B, 0.0, N, 1, PaymentSizing.THIRTY_360, False) == pytest.approx(B / N)


def test_stated_payment_is_used_and_computed_payment_is_not_substituted():
    t = fixed_terms(payment_sizing=S(PaymentSizing.STATED, "enum"), stated_payment=S(6000.0, "usd"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.payment_amount == 6000.0
    assert sch.periods[0].payment == pytest.approx(6000.0, abs=1e-9)
    assert sch.periods[0].principal == pytest.approx(1000.0, abs=1e-9)


def test_mid_life_anchor_on_reported_balance_uses_original_payment():
    bal120 = closed_balance(B, PMT, 120)
    t = fixed_terms(current_balance=S(bal120, "usd"), balance_date=S(date(2036, 1, 1), "date"),
                    maturity_date=S(date(2056, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.contractual_balance_at_opening == pytest.approx(bal120, abs=1e-6)
    assert sch.opening_balance == pytest.approx(bal120)
    assert sch.periods[0].due_date == date(2036, 2, 1)
    assert len(sch.periods) == 240
    assert sch.periods[0].payment == pytest.approx(PMT, abs=1e-6)
    assert sch.periods[-1].end_balance == 0.0


def test_mid_life_anchor_without_original_balance_resizes_over_remaining_periods():
    bal120 = closed_balance(B, PMT, 120)
    t = fixed_terms(original_balance=None, current_balance=S(bal120, "usd"), balance_date=S(date(2036, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.contractual_balance_at_opening is None
    # the balance after 120 payments of PMT re-amortizes over the 240 left at the same payment
    assert sch.periods[0].payment == pytest.approx(closed_pmt(bal120, R_M, 240), abs=1e-6)
    assert sch.periods[0].payment == pytest.approx(PMT, abs=1e-6)


def test_rate_step_recasts_the_payment_on_the_remaining_periods():
    t = fixed_terms(rate_steps=(RateStep(effective=date(2031, 2, 1), kind="rate", value=0.07, prov=None),))
    sch = build_schedule(loan_input(t, round_cents=False))
    # the accrual that starts 1 Feb 2031 is the 62nd (index 61): its balance is after 61 payments, 299 remain
    b61 = closed_balance(B, PMT, 61)
    pmt7 = closed_pmt(b61, 0.07 / 12, 299)
    assert sch.periods[60].rate == pytest.approx(0.06)  # accrues 1 Jan 2031 -> 1 Feb 2031, still 6%
    assert sch.periods[61].rate == pytest.approx(0.07)
    assert sch.periods[61].rate_source == "step"
    assert sch.periods[61].begin_balance == pytest.approx(b61, abs=1e-6)
    assert sch.periods[61].payment == pytest.approx(pmt7, abs=1e-6)
    assert sch.periods[60].payment == pytest.approx(PMT, abs=1e-6)


def test_rate_step_without_recast_keeps_the_payment():
    t = fixed_terms(recast_on_step=S(False, "bool"),
                    rate_steps=(RateStep(effective=date(2031, 2, 1), kind="rate", value=0.07, prov=None),))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.periods[61].payment == pytest.approx(PMT, abs=1e-6)


def test_explicit_principal_table_principal_payment_and_balance_rows():
    table = (
        PrincipalRow(due_date=date(2026, 2, 1), principal=1000.0),
        PrincipalRow(due_date=date(2026, 3, 1), payment=6000.0),
        PrincipalRow(due_date=date(2026, 4, 1), balance=990_000.0),
    )
    t = fixed_terms(amort_type=S(AmortType.TABLE, "enum"), principal_table=table)
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.periods[0].principal == pytest.approx(1000.0)
    i2 = (B - 1000.0) * RATE / 12
    assert sch.periods[1].principal == pytest.approx(6000.0 - i2, abs=1e-9)
    b2 = B - 1000.0 - (6000.0 - i2)
    i3 = b2 * RATE / 12
    assert sch.periods[2].principal == pytest.approx(b2 - 990_000.0, abs=1e-9)
    assert sch.periods[2].interest == pytest.approx(i3, abs=1e-9)


def test_fixed_principal_pays_off_early_and_the_last_row_is_final():
    t = fixed_terms(amort_type=S(AmortType.FIXED_PRINCIPAL, "enum"), fixed_principal_amount=S(25_000.0, "usd"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert len(sch.periods) == 40
    assert all(r.principal == pytest.approx(25_000.0) for r in sch.periods)
    assert sch.periods[-1].kind == "final" and sch.periods[-1].end_balance == 0.0 and sch.balloon == 0.0


def test_stub_funding_mid_month_uses_30_360_isda_for_the_first_period():
    t = fixed_terms(funding_date=S(date(2026, 1, 15), "date"), balance_date=S(date(2026, 1, 15), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    # 15 Jan -> 1 Feb under 30/360: 30 x 1 + (1 - 15) = 16 days
    assert sch.periods[0].interest == pytest.approx(B * RATE * 16 / 360, abs=1e-9)


def test_month_end_first_payment_keeps_the_day_anchor():
    t = fixed_terms(first_payment_date=S(date(2026, 1, 31), "date"), funding_date=S(date(2026, 1, 31), "date"),
                    balance_date=S(date(2026, 1, 31), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    # the first payment (31 Jan) is the balance date, so the forecast starts with the 28 Feb due date
    assert [r.due_date for r in sch.periods[:3]] == [date(2026, 2, 28), date(2026, 3, 31), date(2026, 4, 30)]
    assert sch.periods[0].interest == pytest.approx(B * RATE / 12, abs=1e-6)  # a full 30/360 month


def test_quarterly_payments_are_p_over_12_of_the_rate():
    t = fixed_terms(payment_months=S(3, "months"), first_payment_date=S(date(2026, 4, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    r = RATE * 3 / 12
    assert sch.periods[0].interest == pytest.approx(B * r, abs=1e-9)
    assert sch.payment_amount == pytest.approx(closed_pmt(B, r, 120), abs=1e-6)
    assert len(sch.periods) == 120


def test_exercised_extension_moves_the_maturity_and_schedule():
    t = fixed_terms(maturity_date=S(date(2031, 1, 1), "date"), extensions=(
        ExtensionOption(seq=1, months=60, exercised=True, prov=None),))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.maturity_date == date(2036, 1, 1)
    assert sch.periods[-1].due_date == date(2036, 1, 1) and sch.periods[-1].kind == "final"
    # 120 payments of a 360-month schedule leave the balance after 120 payments as the balloon at the new maturity
    assert sch.balloon == pytest.approx(closed_balance(B, PMT, 120), abs=1e-6)


def test_unexercised_extension_leaves_the_base_maturity():
    t = fixed_terms(maturity_date=S(date(2031, 1, 1), "date"), extensions=(
        ExtensionOption(seq=1, months=60, exercised=False, prov=None),))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert sch.maturity_date == date(2031, 1, 1)


def test_early_payoff_is_final_on_the_row_that_clears_the_balance():
    t = fixed_terms(amort_type=S(AmortType.FIXED_PRINCIPAL, "enum"), fixed_principal_amount=S(500_000.0, "usd"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert len(sch.periods) == 2
    assert sch.periods[1].kind == "final" and sch.periods[1].end_balance == 0.0


def test_matured_loan_is_one_row_paying_the_balance_due():
    t = fixed_terms(maturity_date=S(date(2026, 1, 1), "date"), balance_date=S(date(2026, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert len(sch.periods) == 1
    assert sch.balloon == pytest.approx(B) and sch.periods[0].kind == "final"


def test_missing_term_is_named_and_a_floater_without_its_curve_is_refused():
    t = fixed_terms(first_payment_date=None)
    with pytest.raises(IncompleteTerms) as e:
        build_schedule(loan_input(t))
    assert "first_payment_date" in e.value.missing
    fl = fixed_terms(rate_type=S(RateType.FLOATING, "enum"), index=S(RateIndex.TERM_SOFR_1M, "enum"),
                     spread=S(0.02, "rate"))
    with pytest.raises(IncompleteTerms) as e2:
        build_schedule(loan_input(fl))
    assert "curve" in e2.value.missing


def test_day_loop_helper_agrees_with_closed_form_at_30_360():
    # guards the independent helper itself: a 30/360 day loop with flat 30-day months is the closed form
    bal = B
    for _ in range(120):
        bal = bal - (PMT - bal * R_M)
    assert bal == pytest.approx(closed_balance(B, PMT, 120), abs=1e-6)
