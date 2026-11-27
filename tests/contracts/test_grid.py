"""Period grid, timing and growth helpers (B.1; WP0 acceptance)."""

from __future__ import annotations

import math
from datetime import date

import pytest
from pydantic import ValidationError

from avm.contracts import (
    Frequency,
    Grid,
    GrowthSchedule,
    Provenance,
    Settings,
    Sourced,
    add_months,
    analysis_start_for,
    expiry_months,
    fiscal_year_bounds,
    fiscal_year_label,
    months_between,
    period_length_months,
    quarter_add,
    quarter_bounds,
    quarter_of,
    quarters_between,
    restatement_gap_months,
)
from avm.engine.grid import build_grid, midpoint, month_of_date, overlap, per, periods_in_year, year_of
from avm.engine.growth import G, as_rates, compound, escalation, growth_path, index_for_year, rate_for_year, restate

START = date(2026, 10, 1)


@pytest.fixture
def annual() -> Grid:
    return build_grid(Settings(), START)


@pytest.fixture
def quarterly() -> Grid:
    return build_grid(Settings(frequency="quarterly"), START)


# ---------------------------------------------------------------- overlap / per


def test_overlap_cases():
    m = 12
    # inside: [2, 5) entirely within period 1
    assert overlap(2, 5, 1, m) == 3.0
    # straddling: [6, 30) -> 6 months in t1, 12 in t2, 6 in t3
    assert [overlap(6, 30, t, m) for t in (1, 2, 3, 4)] == [6.0, 12.0, 6.0, 0.0]
    # outside: before and after
    assert overlap(0, 12, 2, m) == 0.0
    assert overlap(24, 36, 1, m) == 0.0
    # zero-length and inverted intervals
    assert overlap(7, 7, 1, m) == 0.0
    assert overlap(9, 3, 1, m) == 0.0
    # covering the whole period, and open-ended (+inf) intervals
    assert overlap(-5, 100, 3, m) == 12.0
    assert overlap(30, math.inf, 3, m) == 6.0
    assert overlap(0, math.inf, 11, m) == 12.0
    # fractional months, quarterly period length
    assert overlap(1.5, 4.25, 1, 3) == pytest.approx(1.5)
    assert overlap(1.5, 4.25, 2, 3) == pytest.approx(1.25)
    with pytest.raises(ValueError):
        overlap(0, 1, 0, 12)


def test_overlap_partitions_interval(annual):
    a, b = 3.7, 101.2
    total = sum(overlap(a, b, t, annual.m) for t in range(1, annual.k + 1))
    assert total == pytest.approx(b - a, rel=1e-12)


def test_per(annual, quarterly):
    assert per(0, annual) == 1
    assert per(11.999, annual) == 1
    assert per(12, annual) == 2
    assert per(30, annual) == 3
    assert per(131.9, annual) == 11
    assert per(132, annual) == 11  # clamped to K
    assert per(500, annual) == 11
    assert per(math.inf, annual) == 11
    assert per(-3, annual) == 1  # items dated before analysis_start book in period 1
    assert per(8.9667, quarterly) == 3
    assert per(9, quarterly) == 4
    with pytest.raises(ValueError):
        per(math.nan, annual)


def test_year_of_and_midpoint():
    assert [year_of(t, 12) for t in (1, 2, 11)] == [1, 2, 11]
    assert [year_of(t, 3) for t in (1, 3, 4, 5, 8, 9, 44)] == [1, 1, 1, 2, 2, 3, 11]
    assert midpoint(1, 12) == 6.0
    assert midpoint(5, 3) == 13.5
    with pytest.raises(ValueError):
        year_of(0, 12)


# ---------------------------------------------------------------- grid


def test_grid_annual_dimensions(annual):
    assert (annual.m, annual.delta, annual.n, annual.k) == (12, 1.0, 10, 11)
    assert annual.horizon_months == 132
    assert annual.horizon_years == 11
    p1, pk = annual.periods[0], annual.periods[-1]
    assert (p1.start, p1.end, p1.year, p1.start_month, p1.end_month) == (date(2026, 10, 1), date(2027, 9, 30), 1, 0, 12)
    assert (pk.start, pk.end, pk.year) == (date(2036, 10, 1), date(2037, 9, 30), 11)
    assert annual.year(11) == 11
    assert periods_in_year(3, annual) == (3,)


def test_grid_quarterly_dimensions(quarterly):
    assert (quarterly.m, quarterly.delta, quarterly.n, quarterly.k) == (3, 0.25, 40, 44)
    assert quarterly.horizon_years == 11
    assert [p.year for p in quarterly.periods[:9]] == [1, 1, 1, 1, 2, 2, 2, 2, 3]
    assert quarterly.periods[0].end == date(2026, 12, 31)
    assert quarterly.periods[-1].end == date(2037, 9, 30)
    assert periods_in_year(2, quarterly) == (5, 6, 7, 8)
    # contiguous, non-overlapping dates
    for a, b in zip(quarterly.periods, quarterly.periods[1:]):
        assert (b.start - a.end).days == 1


def test_grid_build_variants_and_validation():
    g1 = build_grid("annual", START, hold_years=5)
    assert (g1.n, g1.k) == (5, 6)
    g2 = Grid.build(Frequency.QUARTERLY, 3, START)
    assert (g2.n, g2.k) == (12, 16)
    with pytest.raises(ValueError):
        build_grid("annual", START)
    bad = g1.model_dump()
    bad["k"] = 7
    with pytest.raises(ValidationError):
        Grid.model_validate(bad)


def test_grid_is_frozen(annual):
    with pytest.raises(ValidationError):
        annual.k = 3  # type: ignore[misc]


# ---------------------------------------------------------------- timing convention


def test_analysis_start_snaps_to_month_start():
    assert analysis_start_for(date(2026, 9, 30)) == date(2026, 10, 1)
    assert analysis_start_for(date(2026, 9, 15)) == date(2026, 10, 1)
    assert analysis_start_for(date(2026, 12, 31)) == date(2027, 1, 1)
    assert analysis_start_for(date(2026, 10, 1)) == date(2026, 11, 1)
    assert analysis_start_for(date(2024, 2, 28)) == date(2024, 3, 1)


def test_months_between_and_expiry():
    assert months_between(START, date(2029, 4, 1)) == 30.0
    assert expiry_months(START, date(2029, 3, 31)) == 30.0
    assert expiry_months(START, date(2038, 12, 31)) == 147.0
    assert months_between(START, date(2027, 6, 30)) == pytest.approx(8 + 29 / 30)
    assert months_between(START, date(2026, 10, 16)) == pytest.approx(15 / 31)
    assert months_between(date(2027, 1, 31), date(2027, 2, 28)) == 1.0  # month-end clamp
    assert months_between(date(2027, 4, 1), START) == -6.0
    assert month_of_date(date(2028, 10, 1), build_grid(Settings(), START)) == 24.0
    assert add_months(date(2024, 1, 31), 1) == date(2024, 2, 29)


def test_period_length_and_restatement_gap():
    assert period_length_months(date(2025, 10, 1), date(2026, 9, 30)) == 12.0
    assert period_length_months(date(2026, 7, 1), date(2026, 9, 30)) == 3.0
    # trailing 12 ending at as_of -> one year of growth (B.4)
    assert restatement_gap_months(date(2025, 10, 1), date(2026, 9, 30), START) == 12.0
    # calendar 2025 statement: midpoint 2025-07-01 -> 2027-04-01 = 21 months
    assert restatement_gap_months(date(2025, 1, 1), date(2025, 12, 31), START) == 21.0
    # latest quarter only: midpoint 2026-08-15ish -> 7.5 months
    assert restatement_gap_months(date(2026, 7, 1), date(2026, 9, 30), START) == 7.5


def test_fiscal_vs_calendar_labels():
    # fiscal year ending September (office golden): Oct 2025 .. Sep 2026 is FY2026
    assert fiscal_year_label(date(2025, 10, 1), 9) == 2026
    assert fiscal_year_label(date(2026, 9, 30), 9) == 2026
    assert fiscal_year_label(date(2026, 10, 1), 9) == 2027
    assert fiscal_year_label(date(2026, 6, 15), 12) == 2026
    assert fiscal_year_bounds(2026, 9) == (date(2025, 10, 1), date(2026, 9, 30))
    assert fiscal_year_bounds(2026, 12) == (date(2026, 1, 1), date(2026, 12, 31))
    assert fiscal_year_bounds(2025, 4) == (date(2024, 5, 1), date(2025, 4, 30))
    with pytest.raises(ValueError):
        fiscal_year_label(date(2026, 1, 1), 13)


def test_projection_periods_ignore_fiscal_year(annual):
    """Projection periods are anchored at analysis_start, never at fiscal/calendar years (B.1)."""
    assert all(p.start.month == START.month and p.start.day == 1 for p in annual.periods)


def test_quarter_helpers():
    assert quarter_of(date(2024, 8, 15)) == 20243
    assert quarter_of(date(2026, 12, 31)) == 20264
    assert quarter_bounds(20263) == (date(2026, 7, 1), date(2026, 9, 30))
    assert quarter_bounds(20241) == (date(2024, 1, 1), date(2024, 3, 31))
    assert quarter_add(20244, 1) == 20251
    assert quarter_add(20251, -1) == 20244
    assert quarters_between(20243, 20252) == (20243, 20244, 20251, 20252)
    assert quarters_between(20252, 20243) == ()
    with pytest.raises(ValueError):
        quarter_bounds(20245)


# ---------------------------------------------------------------- growth


def _sched(*rates: float) -> GrowthSchedule:
    prov = Provenance(source_type="library")
    return GrowthSchedule(rates=tuple(Sourced[float](value=r, unit="rate", prov=prov) for r in rates))


def test_growth_index_steps_on_year_boundaries(annual, quarterly):
    rates = [0.03]
    # annual: year 1 = 1.0, steps once per period
    assert [G(rates, t, annual) for t in (1, 2, 3)] == pytest.approx([1.0, 1.03, 1.03**2])
    # quarterly: flat within a year, steps at t = 5, 9, ...
    path = growth_path(rates, quarterly)
    assert path[:4] == (1.0, 1.0, 1.0, 1.0)
    assert path[4:8] == pytest.approx((1.03,) * 4)
    assert path[8] == pytest.approx(1.03**2)
    assert path[-1] == pytest.approx(1.03**10)
    # quarterly G for each year equals annual G for that year
    for t in range(1, quarterly.k + 1):
        assert G(rates, t, 3) == pytest.approx(G(rates, year_of(t, 3), 12), rel=1e-15)


def test_growth_schedule_holds_last_value_and_ignores_year1_rate():
    sched = _sched(0.10, 0.02, 0.04)  # g_1 = 0.10 does not enter G
    assert index_for_year(sched, 1) == 1.0
    assert index_for_year(sched, 2) == pytest.approx(1.02)
    assert index_for_year(sched, 3) == pytest.approx(1.02 * 1.04)
    assert index_for_year(sched, 5) == pytest.approx(1.02 * 1.04**3)
    assert rate_for_year(sched, 1) == 0.10
    assert rate_for_year(sched, 9) == 0.04
    assert sched.rate(9) == 0.04
    assert sched.values() == (0.10, 0.02, 0.04)


def test_growth_inputs_forms():
    assert as_rates(None) == ()
    assert as_rates(0.02) == (0.02,)
    assert as_rates([0.01, 0.02]) == (0.01, 0.02)
    assert index_for_year(None, 7) == 1.0
    assert rate_for_year(None, 3) == 0.0
    assert G(0.05, 12, 12) == pytest.approx(1.05**11)
    with pytest.raises(ValueError):
        index_for_year([0.03], 0)
    with pytest.raises(ValueError):
        G([0.03], 0, 12)


def test_escalation_compound_restate():
    assert escalation(0.025, 1) == 1.0
    assert escalation(0.025, 3) == pytest.approx(1.025**2)
    assert compound(0.03, 2.5) == pytest.approx(1.03**2.5)
    assert restate(300_000, 0.02, 12) == pytest.approx(306_000)
    assert restate(100_000, 0.03, 21) == pytest.approx(100_000 * 1.03**1.75)
    with pytest.raises(ValueError):
        escalation(0.02, 0)
