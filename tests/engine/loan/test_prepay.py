"""Prepayment cost at a date (P5): fixed_pct with step-downs, open, lockout, exit fee, and the not-computed cases.
Pure: the cost is worked out from the schedule rows, with the figures checked by hand."""

from __future__ import annotations

from datetime import date

from avm.contracts.enums import PrepayType
from avm.contracts.loan import PrepayPeriod
from avm.engine.loan.prepay import anniversaries, balance_on, prepay_cost
from avm.engine.loan.schedule import build_schedule
from tests.engine.loan.helpers import S, fixed_terms, loan_input

B = 1_000_000.0


def _periods(*rows) -> tuple[PrepayPeriod, ...]:
    return tuple(PrepayPeriod(seq=i, start_date=s, end_date=e, type=t, pct=p)
                 for i, (s, e, t, p) in enumerate(rows, start=1))


def _terms(**over):
    base = dict(prepay=_periods(
        (date(2026, 1, 1), date(2027, 12, 31), PrepayType.LOCKOUT, None),
        (date(2028, 1, 1), date(2028, 12, 31), PrepayType.FIXED_PCT, 0.03),
        (date(2029, 1, 1), date(2029, 12, 31), PrepayType.FIXED_PCT, 0.02),
        (date(2030, 1, 1), date(2055, 12, 31), PrepayType.OPEN, None)))
    base.update(over)
    return fixed_terms(**base)


def test_lockout_is_flagged_and_has_no_premium():
    t = _terms()
    s = build_schedule(loan_input(t))
    q = prepay_cost(t, s, date(2027, 6, 1))
    assert q.status == "locked_out" and q.total is None and q.premium is None
    assert q.period_type == "lockout"


def test_fixed_pct_premium_is_the_period_percent_of_the_balance_on_the_date():
    t = _terms(exit_fee_pct=S(0.01, "rate"))
    s = build_schedule(loan_input(t))
    q = prepay_cost(t, s, date(2028, 6, 1))
    bal = balance_on(s, date(2028, 6, 1))
    assert q.status == "ok" and q.premium_pct == 0.03
    assert q.premium == __import__("pytest").approx(0.03 * bal)
    assert q.exit_fee == __import__("pytest").approx(0.01 * bal)
    assert q.total == __import__("pytest").approx(q.premium + q.exit_fee)


def test_step_down_is_the_next_consecutive_period():
    t = _terms()
    s = build_schedule(loan_input(t))
    assert prepay_cost(t, s, date(2028, 6, 1)).premium_pct == 0.03
    assert prepay_cost(t, s, date(2029, 6, 1)).premium_pct == 0.02


def test_open_period_has_no_premium_and_no_exit_fee_means_none():
    t = _terms()
    s = build_schedule(loan_input(t))
    q = prepay_cost(t, s, date(2032, 1, 1))
    assert q.status == "ok" and q.premium == 0.0 and q.exit_fee is None and q.total == 0.0


def test_yield_maintenance_and_defeasance_are_data_with_a_not_computed_note():
    t = _terms(prepay=_periods((date(2026, 1, 1), date(2055, 12, 31), PrepayType.YIELD_MAINTENANCE, None)))
    s = build_schedule(loan_input(t))
    q = prepay_cost(t, s, date(2030, 1, 1))
    assert q.status == "not_computed" and q.total is None
    assert "not computed" in (q.note or "")
    t2 = _terms(prepay=_periods((date(2026, 1, 1), date(2055, 12, 31), PrepayType.DEFEASANCE, None)))
    assert prepay_cost(t2, build_schedule(loan_input(t2)), date(2030, 1, 1)).status == "not_computed"


def test_date_outside_every_period_reports_no_period_with_the_exit_fee_alone():
    t = _terms(prepay=_periods((date(2026, 1, 1), date(2027, 12, 31), PrepayType.LOCKOUT, None)),
               exit_fee_pct=S(0.01, "rate"))
    s = build_schedule(loan_input(t))
    q = prepay_cost(t, s, date(2031, 1, 1))
    assert q.status == "no_period" and q.total == __import__("pytest").approx(0.01 * balance_on(s, date(2031, 1, 1)))


def test_on_or_after_maturity_there_is_nothing_to_prepay():
    t = _terms()
    s = build_schedule(loan_input(t))
    assert prepay_cost(t, s, s.maturity_date).status == "no_balance"


def test_balance_is_the_begin_balance_of_the_row_covering_the_date():
    t = _terms()
    s = build_schedule(loan_input(t))
    r = s.periods[5]
    mid = date.fromordinal((r.accrual_start.toordinal() + r.accrual_end.toordinal()) // 2)
    assert balance_on(s, mid) == __import__("pytest").approx(r.begin_balance)
    assert balance_on(s, r.accrual_end) == __import__("pytest").approx(s.periods[6].begin_balance)


def test_anniversaries_run_from_funding_to_before_maturity():
    t = _terms()
    s = build_schedule(loan_input(t))
    ann = anniversaries(t, s)
    assert ann[0] == date(2027, 1, 1) and ann[-1] < s.maturity_date
    assert len(ann) == 29
