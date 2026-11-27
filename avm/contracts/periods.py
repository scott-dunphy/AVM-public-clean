"""Period grid data type and pure calendar helpers (B.1).

The ``Grid`` *type* lives in contracts because ``PropertyTypeModule`` takes it
and ingest needs the same horizon arithmetic (cohort bucketing, B.4 gap)
without importing the engine.  ``avm.engine.grid`` builds grids and holds the
period arithmetic (``overlap``, ``per``) and re-exports everything here.

Conventions (contract):

* ``analysis_start = as_of + 1 day``, snapped to the first of the next month
  when that is not already a month start.
* Projection timing is a float ``x`` = months from ``analysis_start``.
  ``months_between(a, b)`` counts whole calendar months from ``a`` and adds the
  remaining days as a fraction of the next month-long span, so month-start
  dates give integers.
* A lease whose last day is ``lease_exp`` (inclusive) expires at
  ``x = months_between(analysis_start, lease_exp + 1 day)``.
* A dated amount (capital item) on date ``d`` sits at
  ``x = months_between(analysis_start, d)``.
* Fiscal years are named by the calendar year in which they end.
* Quarters are ``yyyyq`` ints (``20263`` = Jul-Sep 2026).
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta

from pydantic import Field, model_validator

from avm.contracts.base import Contract
from avm.contracts.enums import Frequency


# ---------------------------------------------------------------- dates


YEAR_DAYS = 365.25
"""Days per year for a year fraction (statement-age allowances)."""


def years_between(d0: date, d1: date) -> float:
    """``(d1 - d0).days / 365.25`` (signed)."""
    return (d1 - d0).days / YEAR_DAYS


def add_months(d: date, n: int) -> date:
    """``d`` plus ``n`` calendar months, day clamped to the month end."""
    y, m0 = divmod(d.month - 1 + n, 12)
    year, month = d.year + y, m0 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def month_end(d: date) -> date:
    """Last day of ``d``'s month."""
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def analysis_start_for(as_of: date) -> date:
    """``as_of + 1 day`` snapped to the next month start (B.1)."""
    nxt = as_of + timedelta(days=1)
    if nxt.day == 1:
        return nxt
    return add_months(date(nxt.year, nxt.month, 1), 1)


def months_between(a: date, b: date) -> float:
    """Months from ``a`` to ``b`` (negative when ``b < a``).

    Whole calendar months counted from ``a`` (``add_months``), plus the
    remaining days divided by the length of the following month-long span.
    ``months_between(date(2026,10,1), date(2029,4,1)) == 30.0``.
    """
    if b < a:
        return -months_between(b, a)
    n = (b.year - a.year) * 12 + (b.month - a.month)
    anchor = add_months(a, n)
    while anchor > b:
        n -= 1
        anchor = add_months(a, n)
    if anchor == b:
        return float(n)
    nxt = add_months(a, n + 1)
    return n + (b - anchor).days / (nxt - anchor).days


def expiry_months(analysis_start: date, lease_exp: date) -> float:
    """Months from ``analysis_start`` to the end of a lease whose last day is ``lease_exp``."""
    return months_between(analysis_start, lease_exp + timedelta(days=1))


def period_length_months(start: date, end_inclusive: date) -> float:
    """Length of an inclusive statement period in months (3 = quarter, 12 = year/T-12)."""
    return months_between(start, end_inclusive + timedelta(days=1))


def restatement_gap_months(base_start: date, base_end_inclusive: date, analysis_start: date) -> float:
    """B.4 ``gap``: months from the base-period midpoint to the midpoint of analysis year 1.

    A trailing-12 ending the day before ``analysis_start`` gives 12.
    """
    length = period_length_months(base_start, base_end_inclusive)
    return months_between(base_start, analysis_start) + 6.0 - length / 2.0


def restate(amount: float, rate: float, gap_months: float) -> float:
    """B.4 year-1 restatement: ``amount * (1 + rate)^(gap_months/12)``.

    ``rate`` is year 1 of ``Assumptions.growth(growth_key)``.  Ingest (WP5) and
    the engine must both use this exact expression so restated amounts agree
    bit for bit.
    """
    return amount * (1.0 + rate) ** (gap_months / 12.0)


# ---------------------------------------------------------------- fiscal years


def fiscal_year_label(d: date, fiscal_year_end_month: int = 12) -> int:
    """Fiscal year containing ``d``, named by the calendar year it ends in."""
    if not 1 <= fiscal_year_end_month <= 12:
        raise ValueError("fiscal_year_end_month must be 1..12")
    return d.year + 1 if d.month > fiscal_year_end_month else d.year


def fiscal_year_bounds(fiscal_year: int, fiscal_year_end_month: int = 12) -> tuple[date, date]:
    """Inclusive ``(start, end)`` dates of a fiscal year."""
    if not 1 <= fiscal_year_end_month <= 12:
        raise ValueError("fiscal_year_end_month must be 1..12")
    end = month_end(date(fiscal_year, fiscal_year_end_month, 1))
    start = add_months(date(fiscal_year, fiscal_year_end_month, 1), -11)
    return start, end


# ---------------------------------------------------------------- quarters


def quarter_of(d: date) -> int:
    """``yyyyq`` of a date."""
    return d.year * 10 + (d.month - 1) // 3 + 1


def quarter_bounds(yyyyq: int) -> tuple[date, date]:
    """Inclusive ``(first_day, last_day)`` of quarter ``yyyyq``."""
    year, q = divmod(yyyyq, 10)
    if not 1 <= q <= 4:
        raise ValueError(f"bad quarter {yyyyq}")
    first = date(year, 3 * (q - 1) + 1, 1)
    return first, month_end(add_months(first, 2))


def quarter_add(yyyyq: int, n: int) -> int:
    """Quarter ``n`` quarters after ``yyyyq``."""
    year, q = divmod(yyyyq, 10)
    idx = year * 4 + (q - 1) + n
    y2, q2 = divmod(idx, 4)
    return y2 * 10 + q2 + 1


def quarters_between(q0: int, q1: int) -> tuple[int, ...]:
    """Inclusive run of quarters from ``q0`` to ``q1`` (empty if ``q1 < q0``)."""
    out: list[int] = []
    q = q0
    while q <= q1:
        out.append(q)
        q = quarter_add(q, 1)
    return tuple(out)


# ---------------------------------------------------------------- grid


class Period(Contract):
    """One projection period ``t`` covering months ``[start_month, end_month)``."""

    t: int = Field(ge=1)
    start_month: int
    end_month: int
    start: date
    end: date  # inclusive last day
    year: int = Field(ge=1)  # analysis year y(t) = ceil(t*Delta)


class Grid(Contract):
    """Projection grid (B.1).

    ``m`` months per period, ``delta = m/12``, ``n`` hold periods
    (``N = hold_years/delta``), ``k`` projected periods (``K = N + 12/m``).
    Build it with ``Grid.build`` (or ``avm.engine.grid.build_grid``).
    """

    frequency: Frequency
    hold_years: int = Field(ge=1)
    analysis_start: date
    m: int
    delta: float
    n: int
    k: int
    periods: tuple[Period, ...]

    @model_validator(mode="after")
    def _consistent(self) -> "Grid":
        if self.m != self.frequency.months:
            raise ValueError("m does not match frequency")
        if self.n != self.hold_years * 12 // self.m or self.k != self.n + 12 // self.m:
            raise ValueError("n/k inconsistent with hold_years and frequency")
        if len(self.periods) != self.k:
            raise ValueError("periods length must equal k")
        return self

    @classmethod
    def build(cls, frequency: Frequency | str, hold_years: int, analysis_start: date) -> "Grid":
        """Construct the grid for a frequency, hold and analysis start."""
        freq = Frequency(frequency)
        m = freq.months
        n = hold_years * 12 // m
        k = n + 12 // m
        periods = tuple(
            Period(
                t=t,
                start_month=(t - 1) * m,
                end_month=t * m,
                start=add_months(analysis_start, (t - 1) * m),
                end=add_months(analysis_start, t * m) - timedelta(days=1),
                year=(t * m + 11) // 12,
            )
            for t in range(1, k + 1)
        )
        return cls(
            frequency=freq,
            hold_years=hold_years,
            analysis_start=analysis_start,
            m=m,
            delta=m / 12.0,
            n=n,
            k=k,
            periods=periods,
        )

    @property
    def horizon_months(self) -> int:
        """``K*m``: months covered by the projection (hold + forward year)."""
        return self.k * self.m

    @property
    def bucket_horizon_months(self) -> int:
        """Expiry-bucket cutoff: the set hold plus two years (2026-11-24).  The engine may extend the hold by one
        year (``Settings.hold_extension_noi_drop``) and then capitalizes the year after that, so a lease ending in
        either year keeps its own cohort and can roll; ``BEYOND`` (never rolled) starts after it.  Without an
        extension a cohort ending after ``horizon_months`` does not roll inside the projection, so values match."""
        return (self.hold_years + 2) * 12

    @property
    def horizon_years(self) -> int:
        """``K*Delta``: number of analysis years projected (year buckets 1..this)."""
        return self.horizon_months // 12

    def year(self, t: int) -> int:
        """Analysis year ``y(t) = ceil(t*Delta)``."""
        return (t * self.m + 11) // 12

    def midpoint(self, t: int) -> float:
        """Month at the middle of period ``t``: ``(t - 0.5)*m``."""
        return (t - 0.5) * self.m


__all__ = [
    "YEAR_DAYS",
    "Grid",
    "Period",
    "add_months",
    "analysis_start_for",
    "expiry_months",
    "fiscal_year_bounds",
    "fiscal_year_label",
    "month_end",
    "months_between",
    "period_length_months",
    "quarter_add",
    "quarter_bounds",
    "quarter_of",
    "quarters_between",
    "restate",
    "restatement_gap_months",
    "years_between",
]
