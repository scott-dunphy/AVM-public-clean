"""Alignment of a loan schedule to the DCF grid (docs/LOAN_SCHEDULE_PLAN.md 3.5).

A loan row belongs to the grid period that contains its last accrual day (``accrual_end - 1``): a payment due 1
December for November sits with November's NOI, and a balloon due on the day the hold ends lands in the final hold
period.  Rows that end before the analysis start go to ``pre_grid``; their principal reduces the balance period 1
opens with.  ``end_balance`` of a period is the balance after the last row attributed to it.  Pure.
"""

from __future__ import annotations

from datetime import timedelta

from avm.contracts.loan import DebtAligned, DebtByPeriod, LoanSchedule
from avm.contracts.periods import Grid


def _bucket(debt: dict[int, list[float]], t: int, row_vals: tuple[float, float, float, float]) -> None:
    acc = debt.setdefault(t, [0.0, 0.0, 0.0, 0.0])
    for i, v in enumerate(row_vals):
        acc[i] += v


def attribute_period(day, grid: Grid) -> int | None:
    """Grid period ``t`` containing ``day``; 0 before the analysis start; ``None`` after the last period."""
    if day < grid.analysis_start:
        return 0
    for p in grid.periods:
        if p.start <= day <= p.end:
            return p.t
    return None


def align(schedule: LoanSchedule, grid: Grid) -> DebtAligned:
    """The schedule's cash flows and balances on ``grid`` (the effective grid, with any hold extension)."""
    sums: dict[int, list[float]] = {}
    end_bal: dict[int, float] = {}
    cur = schedule.opening_balance
    matures_in: int | None = None
    balance_at_k: float | None = None
    last_t = grid.k
    for row in schedule.periods:
        t = attribute_period(row.accrual_end - timedelta(days=1), grid)
        cur = row.end_balance
        if t is None:
            continue
        _bucket(sums, t, (row.payment, row.interest, row.principal, row.balloon))
        end_bal[t] = cur
        if row.kind == "final" and t >= 1:
            matures_in = t
        if t <= last_t:
            balance_at_k = cur
    pre = None
    if 0 in sums:
        ds, i_, pr, bl = sums[0]
        pre = DebtByPeriod(t=0, debt_service=ds, interest=i_, principal=pr, balloon=bl, end_balance=end_bal[0])
    periods: list[DebtByPeriod] = []
    running = pre.end_balance if pre is not None else schedule.opening_balance
    for t in range(1, grid.k + 1):
        running = end_bal.get(t, running)
        ds, i_, pr, bl = sums.get(t, [0.0, 0.0, 0.0, 0.0])
        periods.append(DebtByPeriod(t=t, debt_service=ds, interest=i_, principal=pr, balloon=bl, end_balance=running))
    # a row is attributed by its last accrued day, so a maturity on the day after the horizon is inside it;
    # an early payoff inside the horizon also leaves no balance beyond the horizon
    beyond = schedule.maturity_date - timedelta(days=1) > grid.periods[-1].end and matures_in is None
    return DebtAligned(
        frequency=grid.frequency, hold_years=grid.hold_years, analysis_start=grid.analysis_start, pre_grid=pre,
        periods=tuple(periods), balance_at_horizon=(balance_at_k if beyond else None),
        matures_in_period=matures_in,
    )


__all__ = ["align", "attribute_period"]
