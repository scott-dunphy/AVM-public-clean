"""Growth schedules and indices (B.1, B.2, B.4).

* ``G(rates, t, m)`` = ``prod_{k=2..y(t)} (1 + g_k)``; growth steps at the
  start of each analysis year, year 1 = 1.0.  ``g_k`` = ``rates[min(k, n) - 1]``
  (years 1..n, last value held).
* ``escalation(rate, y)`` = ``(1 + rate)^(y - 1)``: in-place bumps on analysis
  anniversaries (``esc_ip``).
* ``compound(rate, steps)`` = ``(1 + rate)^steps`` (new-lease escalation).
* ``restate(amount, rate, gap_months)`` = ``amount * (1 + rate)^(gap/12)``
  (B.4 year-1 restatement; ``rate`` is the schedule's year-1 rate).

``rates`` may be a ``GrowthSchedule``, a sequence of floats, a single float,
or ``None`` (no growth).  Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from collections.abc import Sequence

from avm.contracts.inputs import GrowthSchedule
from avm.contracts.periods import Grid, restate

Rates = GrowthSchedule | Sequence[float] | float | None


def as_rates(rates: Rates) -> tuple[float, ...]:
    """Normalise any accepted rates form to a tuple of floats (``()`` = no growth)."""
    if rates is None:
        return ()
    if isinstance(rates, GrowthSchedule):
        return rates.values()
    if isinstance(rates, (int, float)):
        return (float(rates),)
    return tuple(float(r) for r in rates)


def rate_for_year(rates: Rates, year: int) -> float:
    """``g_year`` with the last value held; 0.0 when there is no schedule."""
    if year < 1:
        raise ValueError("year must be >= 1")
    r = as_rates(rates)
    if not r:
        return 0.0
    return r[min(year, len(r)) - 1]


def index_for_year(rates: Rates, year: int) -> float:
    """Growth index of analysis year ``year``: ``prod_{k=2..year} (1 + g_k)``."""
    if year < 1:
        raise ValueError("year must be >= 1")
    r = as_rates(rates)
    out = 1.0
    if not r:
        return out
    for k in range(2, year + 1):
        out *= 1.0 + r[min(k, len(r)) - 1]
    return out


def G(rates: Rates, t: int, m: int | Grid) -> float:  # noqa: N802  (plan symbol)
    """``G(series, t)`` for period ``t`` of a grid with ``m`` months per period."""
    mm = m.m if isinstance(m, Grid) else m
    if t < 1:
        raise ValueError("t must be >= 1")
    return index_for_year(rates, (t * mm + 11) // 12)


def growth_path(rates: Rates, grid: Grid) -> tuple[float, ...]:
    """``G(rates, t)`` for t = 1..K."""
    return tuple(index_for_year(rates, p.year) for p in grid.periods)


def escalation(rate: float, year: int) -> float:
    """In-place escalation factor ``(1 + rate)^(year - 1)``."""
    if year < 1:
        raise ValueError("year must be >= 1")
    return (1.0 + rate) ** (year - 1)


def compound(rate: float, steps: float) -> float:
    """``(1 + rate)^steps``."""
    return (1.0 + rate) ** steps


__all__ = [
    "G",
    "Rates",
    "as_rates",
    "compound",
    "escalation",
    "growth_path",
    "index_for_year",
    "rate_for_year",
    "restate",
]
