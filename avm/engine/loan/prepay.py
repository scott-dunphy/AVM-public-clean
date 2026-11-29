"""Cost to prepay a loan at a date (P5; docs/LOAN_SCHEDULE_PLAN.md section 1, prepayment row).

Pure: stdlib and ``avm.contracts``.  The balance is the principal outstanding on the date, before any payment due
that day (the begin balance of the row whose accrual covers the date; after the last row, zero).  The premium comes
from the prepayment period on the date:

* ``fixed_pct``: ``pct`` of the balance (consecutive rows are the step-downs);
* ``open``: nothing;
* ``lockout``: no prepayment; the cost is not defined (``status = locked_out``);
* ``yield_maintenance``, ``defeasance``, ``other``: not computed (needs a Treasury curve, P6); the note says so.

The exit fee (``exit_fee_pct`` of the balance) is added to any computed premium.  A date with no prepayment period
gives ``status = no_period``: the premium is unknown and the total is the exit fee alone.
"""

from __future__ import annotations

from datetime import date

from avm.contracts.enums import PrepayType
from avm.contracts.loan import LoanSchedule, LoanTerms, PrepayPeriod, PrepayQuote


def balance_on(schedule: LoanSchedule, on: date) -> float | None:
    """The principal outstanding on ``on`` before any payment due that day; ``None`` when the schedule has no row."""
    if not schedule.periods:
        return None
    if on < schedule.periods[0].accrual_start:
        return schedule.opening_balance
    for r in schedule.periods:
        if r.accrual_start <= on < r.accrual_end:
            return r.begin_balance
    return 0.0


def _period_on(t: LoanTerms, on: date) -> PrepayPeriod | None:
    for p in sorted(t.prepay, key=lambda x: x.seq):
        if p.start_date <= on <= p.end_date:
            return p
    return None


def prepay_cost(t: LoanTerms, schedule: LoanSchedule, on: date) -> PrepayQuote:
    """The cost of prepaying the loan on ``on`` (see the module docstring)."""
    bal = balance_on(schedule, on)
    if bal is None or on >= schedule.maturity_date:
        return PrepayQuote(on=on, status="no_balance", balance=0.0, note="on or after maturity: nothing to prepay")
    if bal <= 0.0:
        return PrepayQuote(on=on, status="no_balance", balance=0.0, note="loan already repaid: nothing to prepay")
    exit_pct = t.exit_fee_pct.value if t.exit_fee_pct is not None else None
    exit_fee = bal * exit_pct if exit_pct is not None else None
    per = _period_on(t, on)
    if per is None:
        total = exit_fee
        return PrepayQuote(on=on, status="no_period", balance=bal, exit_fee=exit_fee, total=total,
                           note="no prepayment period on this date: premium unknown")
    kind = per.type
    if kind is PrepayType.LOCKOUT:
        return PrepayQuote(on=on, status="locked_out", balance=bal, period_type=kind.value, exit_fee=exit_fee,
                           note="prepayment locked out on this date")
    if kind in (PrepayType.YIELD_MAINTENANCE, PrepayType.DEFEASANCE, PrepayType.OTHER):
        return PrepayQuote(on=on, status="not_computed", balance=bal, period_type=kind.value, exit_fee=exit_fee,
                           note=f"{kind.value} premium not computed (needs a Treasury curve; P6)")
    if kind is PrepayType.FIXED_PCT:
        pct = per.pct or 0.0
    else:  # open
        pct = 0.0
    premium = bal * pct
    total = premium + exit_fee if exit_fee is not None else premium
    return PrepayQuote(on=on, status="ok", balance=bal, period_type=kind.value, premium_pct=pct, premium=premium,
                       exit_fee=exit_fee, total=total)


def anniversaries(t: LoanTerms, schedule: LoanSchedule) -> tuple[date, ...]:
    """Each anniversary of the funding date (or the first payment date) after the schedule opens and before
    maturity (a past anniversary of a seasoned loan has no balance to quote)."""
    from avm.contracts.periods import add_months

    if t.funding_date is None and not schedule.periods:  # a zero balance has no rows to start from
        return ()
    start = t.funding_date.value if t.funding_date is not None else schedule.periods[0].accrual_start
    out: list[date] = []
    k = 1
    while True:
        d = add_months(start, 12 * k)
        if d >= schedule.maturity_date:
            break
        if d > schedule.opening_date:
            out.append(d)
        k += 1
    return tuple(out)


__all__ = ["anniversaries", "balance_on", "prepay_cost"]
