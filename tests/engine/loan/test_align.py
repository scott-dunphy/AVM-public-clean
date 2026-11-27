"""Alignment of schedule rows to the DCF grid (plan 3.5, 6.2)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from avm.contracts.enums import AmortType, Frequency
from avm.contracts.periods import Grid
from avm.engine.loan.align import align
from avm.engine.loan.schedule import build_schedule
from tests.engine.loan.helpers import S, fixed_terms, loan_input


def _grid(hold: int = 10, freq: Frequency = Frequency.ANNUAL, start: date = date(2026, 1, 1)) -> Grid:
    return Grid.build(freq, hold, start)


def test_rows_are_attributed_to_the_period_holding_their_last_accrual_day():
    # annual grid from 1 Jan 2026: period 1 is 1 Jan 2026 - 31 Dec 2026. The 1 Jan 2027 payment accrues on December 2026
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    al = align(sch, _grid())
    p1 = al.periods[0]
    # the forecast starts with the 1 Feb 2026 payment; the 1 Jan 2027 payment accrues on 31 Dec 2026, so it sits in 2026
    rows_2026 = [r for r in sch.periods if r.accrual_end - timedelta(days=1) <= date(2026, 12, 31)]
    assert len(rows_2026) == 12
    assert p1.debt_service == pytest.approx(sum(r.payment for r in rows_2026), abs=1e-6)


def test_sum_of_aligned_periods_equals_the_sum_of_rows_inside_the_horizon():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    al = align(sch, _grid(hold=10))
    # the grid has K = N + 1 periods (the extra year after the hold); rows accruing past its last day are outside it
    last_day = _grid(hold=10).periods[-1].end
    assert last_day == date(2036, 12, 31)
    inside = sum(r.payment for r in sch.periods if r.accrual_end - timedelta(days=1) <= last_day)
    assert sum(p.debt_service for p in al.periods) == pytest.approx(inside, abs=1e-6)
    assert al.pre_grid is None
    assert sum(p.principal for p in al.periods) < sum(r.principal for r in sch.periods)


def test_balloon_on_the_day_the_hold_ends_lands_in_the_final_hold_period():
    # maturity 1 Jan 2036 is the last accrual day 31 Dec 2035 -> the 10th annual period (2035)
    t = fixed_terms(maturity_date=S(date(2036, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    al = align(sch, _grid(hold=10))
    assert al.matures_in_period == 10
    assert al.periods[9].balloon == pytest.approx(sch.balloon, abs=1e-9)
    assert al.periods[9].end_balance == 0.0
    assert al.periods[8].end_balance > 0


def test_maturity_beyond_the_horizon_reports_the_balance_at_horizon():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))  # matures 2056
    al = align(sch, _grid(hold=10))
    assert al.matures_in_period is None
    assert al.balance_at_horizon is not None
    assert al.balance_at_horizon == pytest.approx(al.periods[-1].end_balance, abs=1e-9)


def test_pre_grid_rows_reduce_the_opening_balance_of_period_one():
    # reported balance dated 1 Jan 2028, analysis starts 1 Jan 2028: the 2027 rows are pre-grid when analysis starts 2028
    t = fixed_terms(balance_date=S(date(2027, 12, 1), "date"), current_balance=S(1_000_000.0, "usd"))
    sch = build_schedule(loan_input(t, round_cents=False, analysis_start=date(2028, 1, 1)))
    al = align(sch, _grid(hold=10, start=date(2028, 1, 1)))
    assert al.pre_grid is not None
    pre_rows = [r for r in sch.periods if r.accrual_end - timedelta(days=1) < date(2028, 1, 1)]
    assert len(pre_rows) == 1  # the 1 Jan 2028 payment accrues on 31 Dec 2027
    assert al.pre_grid.principal == pytest.approx(pre_rows[0].principal, abs=1e-9)
    # period 1 opens with the pre-grid balance, and its end balance is after the 2028 rows
    assert al.pre_grid.end_balance == pytest.approx(sch.periods[0].end_balance, abs=1e-9)
    in_2028 = [r for r in sch.periods[1:] if r.accrual_end - timedelta(days=1) <= date(2028, 12, 31)]
    assert al.periods[0].debt_service == pytest.approx(sum(r.payment for r in in_2028), abs=1e-6)
    assert al.periods[0].end_balance == pytest.approx(in_2028[-1].end_balance, abs=1e-6)


def test_hold_extension_adds_periods_and_keeps_the_schedule_rows():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    al = align(sch, _grid(hold=11))
    assert len(al.periods) == _grid(hold=11).k
    assert al.hold_years == 11


def test_quarterly_grid_gives_the_same_schedule_and_the_same_totals():
    sch = build_schedule(loan_input(fixed_terms(), round_cents=False))
    ann = align(sch, _grid(hold=10, freq=Frequency.ANNUAL))
    qtr = align(sch, _grid(hold=10, freq=Frequency.QUARTERLY))
    assert sum(p.interest for p in ann.periods) == pytest.approx(sum(p.interest for p in qtr.periods), abs=1e-6)
    assert ann.periods[-1].end_balance == pytest.approx(qtr.periods[-1].end_balance, abs=1e-6)


def test_io_loan_balloon_in_horizon():
    t = fixed_terms(amort_type=S(AmortType.INTEREST_ONLY, "enum"), maturity_date=S(date(2031, 1, 1), "date"),
                    amort_months=None, payment_sizing=None)
    sch = build_schedule(loan_input(t))
    al = align(sch, _grid(hold=10))
    assert al.matures_in_period == 5
    assert al.periods[4].balloon == pytest.approx(1_000_000.0)
