"""Accrual factors of the four day counts, checked against values worked out by hand (plan 3.2, 6.2)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from avm.contracts.enums import DayCount
from avm.engine.loan.daycount import days_30_360, days_actual_actual, year_fraction


def test_thirty_360_regular_period_is_months_over_12_even_across_month_end():
    # Jan 31 -> Feb 28 is a full month for 30/360 (a regular period is exactly p/12, plan 3.2)
    assert year_fraction(DayCount.THIRTY_360, date(2026, 1, 31), date(2026, 2, 28), full_period=True) == 1 / 12
    assert year_fraction(DayCount.THIRTY_360, date(2026, 2, 1), date(2026, 3, 1), full_period=True, months=3) == 0.25


def test_thirty_360_stub_uses_ISDA_bond_basis_rules():
    # 31 Jan -> 31 Mar: D1 = 30 after the adjustment, so D2 becomes 30: 2 months x 30 = 60 days
    assert days_30_360(date(2026, 1, 31), date(2026, 3, 31)) == 60
    # 29 Jan -> 28 Feb: one month less one day = 29 days
    assert days_30_360(date(2026, 1, 29), date(2026, 2, 28)) == 29
    assert days_30_360(date(2026, 1, 29), date(2026, 3, 31)) == 60 + 2  # D2 = 31 kept (D1 is 29): 2 months + 2
    # a full year across a leap February in 30/360 is 360 days
    assert days_30_360(date(2027, 2, 1), date(2028, 2, 1)) == 360


def test_actual_360_and_365_count_calendar_days_over_the_base():
    a, b = date(2028, 2, 1), date(2028, 3, 1)  # leap February: 29 days
    assert year_fraction(DayCount.ACTUAL_360, a, b) == pytest.approx(29 / 360)
    assert year_fraction(DayCount.ACTUAL_365F, a, b) == pytest.approx(29 / 365)


def test_actual_actual_splits_across_years_with_each_year_base():
    # 1 Dec 2027 -> 1 Mar 2028: 31 days in 2027 over 365, 60 days in 2028 over 366
    expected = 31 / 365 + 60 / 366
    assert year_fraction(DayCount.ACTUAL_ACTUAL, date(2027, 12, 1), date(2028, 3, 1)) == pytest.approx(expected)
    assert days_actual_actual(date(2027, 12, 1), date(2028, 3, 1)) == pytest.approx(expected)


def test_actual_actual_full_leap_year_is_one():
    assert days_actual_actual(date(2028, 1, 1), date(2029, 1, 1)) == pytest.approx(1.0)


@pytest.mark.parametrize("dc", [DayCount.ACTUAL_360, DayCount.ACTUAL_365F, DayCount.ACTUAL_ACTUAL])
def test_actual_counts_match_a_hand_rolled_day_loop(dc):
    # independent: step day by day and add the year base for each day
    start, end = date(2027, 11, 15), date(2029, 3, 3)
    total = 0.0
    d = start
    while d < end:
        leap = d.year % 4 == 0 and (d.year % 100 != 0 or d.year % 400 == 0)
        base = {DayCount.ACTUAL_360: 360.0, DayCount.ACTUAL_365F: 365.0,
                DayCount.ACTUAL_ACTUAL: 366.0 if leap else 365.0}[dc]
        total += 1 / base
        d += timedelta(days=1)
    assert year_fraction(dc, start, end) == pytest.approx(total, rel=1e-12)


def test_empty_or_reversed_interval_is_zero():
    assert year_fraction(DayCount.ACTUAL_360, date(2026, 2, 1), date(2026, 2, 1)) == 0.0
    assert year_fraction(DayCount.THIRTY_360, date(2026, 3, 1), date(2026, 2, 1)) == 0.0
