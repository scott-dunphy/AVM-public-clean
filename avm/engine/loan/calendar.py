"""Payment calendar and accrual periods (docs/LOAN_SCHEDULE_PLAN.md 3.1).

Due dates are ``D_m = add_months(first_payment_date, (m-1) x p)``, computed from the first date so the day-of-month
anchor survives month-end clamping.  Period ``m`` accrues over ``[start, end)`` and is paid on its due date
(interest in arrears).  The first accrual starts at ``funding_date`` (a stub when it is not on the grid), or at
``D_0 = first - p months`` when interest was settled at closing or no funding date is given.  The last period ends at
maturity; when maturity is not a due date, the last row is a stub.  Accrual boundaries are unadjusted (the business-day
rule moves the pay date only, which the MVP does not model).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from avm.contracts.periods import add_months


@dataclass(frozen=True)
class Accrual:
    """One payment period of the loan's own calendar."""

    m: int
    """Period number, 1 for the first payment."""
    accrual_start: date
    accrual_end: date
    """Equals ``due`` (accrual boundaries are the unadjusted due dates)."""
    due: date
    full: bool
    """A whole ``p``-month period on the due-date grid (30/360 uses ``p/12`` for these)."""


def grid_due(first: date, p: int, m: int) -> date:
    """Unadjusted due date of period ``m`` (1-based): ``first`` plus ``(m-1) x p`` months."""
    return add_months(first, (m - 1) * p)


def timeline(
    first: date,
    p: int,
    maturity: date,
    funding: date | None,
    interest_paid_at_closing: bool,
    *,
    max_periods: int | None = None,
) -> tuple[Accrual, ...]:
    """Every payment period from the first to the one that pays at ``maturity``.

    ``p`` is months per period (1, 3, 6 or 12).  Raises ``ValueError`` for ``p < 1`` or when ``max_periods`` is
    exceeded.
    """
    if p < 1:
        raise ValueError("payment_months must be at least 1")
    d0 = add_months(first, -p)
    start_1 = d0 if (interest_paid_at_closing or funding is None) else funding
    out: list[Accrual] = []
    m = 1
    prev_grid = d0
    while True:
        if max_periods is not None and len(out) >= max_periods:
            raise ValueError(f"timeline exceeds {max_periods} periods")
        grid = grid_due(first, p, m)
        due = min(grid, maturity)
        start = start_1 if m == 1 else prev_grid
        full = start == prev_grid and due == grid
        out.append(Accrual(m, start, due, due, full))
        if due >= maturity:
            break
        prev_grid = grid
        m += 1
    return tuple(out)


__all__ = ["Accrual", "grid_due", "timeline"]
