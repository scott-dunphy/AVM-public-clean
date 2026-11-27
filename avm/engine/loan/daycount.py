"""Accrual factors for the four day counts (docs/LOAN_SCHEDULE_PLAN.md 3.2).

Start is inclusive, end exclusive.  Pure: stdlib and ``avm.contracts`` only.

* 30/360 (ISDA bond basis): a regular full payment period is exactly ``months/12``, because the notes say "twelve
  30-day months" (and month-end non-additivity would otherwise shorten Jan 31 -> Feb 28 -> Mar 31).  A stub uses the
  ISDA day count.
* Actual/360 and Actual/365 (Fixed): calendar days over 360 or 365.
* Actual/Actual (ISDA): days in each calendar year touched, over 366 for a leap year and 365 otherwise.
"""

from __future__ import annotations

from datetime import date

from avm.contracts.enums import DayCount


def is_leap(year: int) -> bool:
    """Gregorian leap year."""
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def days_30_360(d1: date, d2: date) -> int:
    """ISDA 30/360 day count from ``d1`` (inclusive) to ``d2`` (exclusive)."""
    dd1 = min(d1.day, 30)
    dd2 = 30 if (d2.day == 31 and dd1 == 30) else d2.day
    return 360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)


def days_actual_actual(d1: date, d2: date) -> float:
    """Actual/Actual (ISDA): sum over calendar years of ``days in year / (366 or 365)``."""
    total = 0.0
    for y in range(d1.year, d2.year + 1):
        seg_start = max(d1, date(y, 1, 1))
        seg_end = min(d2, date(y + 1, 1, 1))
        if seg_end > seg_start:
            total += (seg_end - seg_start).days / (366.0 if is_leap(y) else 365.0)
    return total


def year_fraction(day_count: DayCount, d1: date, d2: date, *, full_period: bool = False, months: int = 1) -> float:
    """Accrual factor from ``d1`` to ``d2``.

    ``full_period`` is true when the accrual is one whole payment period of ``months`` months on the due-date grid
    (the caller decides; date arithmetic alone cannot, because of month-end clamping).  It only changes 30/360.
    """
    if d2 <= d1:
        return 0.0
    if day_count is DayCount.THIRTY_360:
        if full_period:
            return months / 12.0
        return days_30_360(d1, d2) / 360.0
    if day_count is DayCount.ACTUAL_360:
        return (d2 - d1).days / 360.0
    if day_count is DayCount.ACTUAL_365F:
        return (d2 - d1).days / 365.0
    if day_count is DayCount.ACTUAL_ACTUAL:
        return days_actual_actual(d1, d2)
    raise ValueError(f"unknown day count {day_count!r}")


__all__ = ["days_30_360", "days_actual_actual", "is_leap", "year_fraction"]
