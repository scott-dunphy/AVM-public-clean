"""Reserves and scheduled capital items (B.6, B.8).

* ``Reserves_t = reserve_rate · quantity · Δ · G(g_opex, t)``.
* ``CapItems_t``: each item dated ``d`` sits at month
  ``x = months_between(analysis_start, d)`` and is booked in ``per(x)``;
  items dated before ``analysis_start`` book in period 1; items at or after
  the horizon (``x >= K·m``) are not in the projection.
* ``cap_deduct``: undiscounted sum of items with ``x < 24`` (B.8); an item dated before ``analysis_start``
  (immediate deferred maintenance) is deducted, as the DCF books it in period 1.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from avm.contracts import EngineInput, Grid, months_between
from avm.engine.grid import month_of_date, per
from avm.engine.growth import growth_path

CAP_DEDUCT_MONTHS = 24.0


def reserves(inp: EngineInput, grid: Grid, quantity: float) -> list[float]:
    """Per-period replacement reserves."""
    G = growth_path(inp.assumptions.opex_growth, grid)
    rate = inp.assumptions.reserve_rate.value
    return [rate * quantity * grid.delta * G[t] for t in range(grid.k)]


def capital_items(inp: EngineInput, grid: Grid) -> list[float]:
    """Per-period scheduled capital items (nominal $)."""
    out = [0.0] * grid.k
    horizon = grid.k * grid.m
    for item in inp.capital_items:
        x = month_of_date(item.date, grid)
        if x >= horizon:
            continue
        out[per(x, grid) - 1] += item.amount
    return out


def cap_deduct(inp: EngineInput) -> float:
    """B.8 ``CapDeduct``: scheduled items dated before month 24 of ``analysis_start`` (earlier dates included, as in
    the DCF's period 1), undiscounted."""
    total = 0.0
    for item in inp.capital_items:
        x = months_between(inp.analysis_start, item.date)
        if x < CAP_DEDUCT_MONTHS:
            total += item.amount
    return total


__all__ = ["CAP_DEDUCT_MONTHS", "cap_deduct", "capital_items", "reserves"]
