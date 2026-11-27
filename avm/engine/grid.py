"""Period grid and period arithmetic (B.1).

``Grid`` is a contract type (``avm.contracts.periods``); this module builds it
and provides the helpers every engine module uses:

* ``overlap(a, b, t, m)``: months of ``[a, b)`` inside period ``t``
  (``max(0, min(b, t*m) - max(a, (t-1)*m))``); ``b`` may be ``inf``.
* ``per(x, grid)``: period containing month ``x``: ``min(K, int(x // m) + 1)``,
  floored at 1 for ``x < 0`` (items dated before ``analysis_start`` book in
  period 1) and ``K`` for ``x >= K*m`` or ``inf``.
* ``year_of(t, m)``: analysis year ``y(t) = ceil(t*Delta)``.

Timing convention: projection periods are analysis periods anchored at
``analysis_start``, never fiscal or calendar years.  Fiscal-year helpers are
re-exported for labelling historical statements only.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

import math
from datetime import date

from avm.contracts.config import Settings
from avm.contracts.enums import Frequency
from avm.contracts.periods import (
    Grid,
    Period,
    add_months,
    analysis_start_for,
    expiry_months,
    fiscal_year_bounds,
    fiscal_year_label,
    month_end,
    months_between,
    period_length_months,
    quarter_add,
    quarter_bounds,
    quarter_of,
    quarters_between,
    restatement_gap_months,
)


def build_grid(settings: Settings | Frequency | str, analysis_start: date, hold_years: int | None = None) -> Grid:
    """Grid from ``Settings`` (or a frequency plus ``hold_years``) and the analysis start."""
    if isinstance(settings, Settings):
        return Grid.build(settings.frequency, settings.hold_years if hold_years is None else hold_years, analysis_start)
    if hold_years is None:
        raise ValueError("hold_years required when a frequency is passed")
    return Grid.build(settings, hold_years, analysis_start)


def overlap(a: float, b: float, t: int, m: int) -> float:
    """Months of the interval ``[a, b)`` that fall inside period ``t`` (length ``m``).

    Zero when the interval is empty (``b <= a``) or outside the period.
    """
    if t < 1:
        raise ValueError("t must be >= 1")
    lo = max(a, (t - 1) * m)
    hi = min(b, t * m)
    return max(0.0, float(hi - lo))


def per(x: float, grid: Grid) -> int:
    """Period ``t`` containing month ``x`` (clamped to ``1..K``)."""
    if math.isnan(x):
        raise ValueError("x is NaN")
    # a month offset that is a whole month up to float noise books in that month (2026-11-26)
    if math.isfinite(x) and abs(x - round(x)) < 1e-9:
        x = float(round(x))
    if x >= grid.k * grid.m:
        return grid.k
    if x < 0:
        return 1
    return min(grid.k, int(x // grid.m) + 1)


def year_of(t: int, m: int) -> int:
    """Analysis year of period ``t``: ``ceil(t*m/12)`` in exact integer arithmetic."""
    if t < 1:
        raise ValueError("t must be >= 1")
    return (t * m + 11) // 12


def midpoint(t: int, m: int) -> float:
    """Month at the middle of period ``t``: ``(t - 0.5)*m``."""
    return (t - 0.5) * m


def periods_in_year(y: int, grid: Grid) -> tuple[int, ...]:
    """Periods ``t`` belonging to analysis year ``y``."""
    return tuple(p.t for p in grid.periods if p.year == y)


def month_of_date(d: date, grid: Grid) -> float:
    """Months from ``analysis_start`` to date ``d`` (dated items such as capital)."""
    return months_between(grid.analysis_start, d)


__all__ = [
    "Grid",
    "Period",
    "add_months",
    "analysis_start_for",
    "build_grid",
    "expiry_months",
    "fiscal_year_bounds",
    "fiscal_year_label",
    "midpoint",
    "month_end",
    "month_of_date",
    "months_between",
    "overlap",
    "per",
    "period_length_months",
    "periods_in_year",
    "quarter_add",
    "quarter_bounds",
    "quarter_of",
    "quarters_between",
    "restatement_gap_months",
    "year_of",
]
