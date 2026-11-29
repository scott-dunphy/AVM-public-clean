"""Coupon of a period (docs/LOAN_SCHEDULE_PLAN.md 3.3 and 3.4).

A fixed coupon is the note rate, replaced from each rate step's ``effective`` date on (the latest step with
``effective <= accrual_start``).

A floating coupon ``R_j`` is built from a dated SOFR discount-factor curve (plan 3.4, 4.5): forward rates are computed
from ``DF`` (simple Actual/360 over each window), discount factors between rows are log-linear, and a window past the
last row holds the last one-month forward flat.  Each reset takes the index from its own window; a period between
resets holds the reset's index.  Everything the curve could not give exactly is recorded in ``curve_notes`` for the
V-LN-10 rule: a moved window, an extrapolated window, a proxied index, a rate step ignored on a floater.

Pure: stdlib and ``avm.contracts``.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal

from avm.contracts.enums import RateIndex, RateType
from avm.contracts.loan import LoanTerms, RateCurve
from avm.contracts.periods import add_months


class IncompleteTerms(ValueError):
    """A schedule cannot be built: ``missing`` names the terms that are absent or not modelled yet."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        super().__init__("; ".join(missing))
        self.missing = missing


@dataclass(frozen=True)
class Coupon:
    rate: float
    source: Literal["note", "step", "curve", "proxy", "flat", "given"]
    index_rate: float | None = None


# ---------------------------------------------------------------- curve

class CurveView:
    """Discount factors of one snapshot, read as forward rates (plan 3.4)."""

    def __init__(self, curve: RateCurve) -> None:
        pts = sorted(curve.points, key=lambda r: r.date)
        if len(pts) < 2:
            raise IncompleteTerms(("curve: at least two discount factors",))
        if any(r.df <= 0.0 for r in pts) or any(a.date == b.date for a, b in zip(pts, pts[1:])):
            raise IncompleteTerms(("curve: discount factors must be positive with one per date",))
        self.curve_date = curve.curve_date
        self._x = [r.date.toordinal() for r in pts]
        self._lnd = [math.log(r.df) for r in pts]
        self._df_last = pts[-1].df
        # the last forward (simple Actual/360 over the final pair of rows), held flat past the last row
        d_days = self._x[-1] - self._x[-2]
        self._f_last = (pts[-2].df / pts[-1].df - 1.0) * 360.0 / d_days

    def df(self, d: date) -> tuple[float, bool]:
        """``DF(d)`` and whether it was extrapolated past the last row."""
        x = d.toordinal()
        if x <= self._x[0]:
            return math.exp(self._lnd[0]), False
        if x >= self._x[-1]:  # the last forward held flat: DF compounds it per day (a flat forward, plan 3.4)
            return self._df_last * (1.0 + self._f_last / 360.0) ** (-(x - self._x[-1])), x > self._x[-1]
        i = bisect.bisect_right(self._x, x)
        x0, x1 = self._x[i - 1], self._x[i]
        w = (x - x0) / (x1 - x0)
        return math.exp(self._lnd[i - 1] + w * (self._lnd[i] - self._lnd[i - 1])), False

    def fwd(self, a: date, b: date) -> tuple[float, bool]:
        """Simple Actual/360 forward over ``[a, b)``: ``(DF(a)/DF(b) - 1) x 360 / days``."""
        if b <= a:
            raise IncompleteTerms((f"rate window: empty accrual {a.isoformat()} to {b.isoformat()}",))
        da, ea = self.df(a)
        db, eb = self.df(b)
        return (da / db - 1.0) * 360.0 / (b - a).days, ea or eb


# ---------------------------------------------------------------- coupons

def coupon_at(terms: LoanTerms, accrual_start: date) -> Coupon:
    """The coupon of a fixed-rate loan for a period accruing from ``accrual_start``."""
    rt = terms.rate_type.value if terms.rate_type is not None else None
    if rt is not RateType.FIXED:
        raise IncompleteTerms(("rate_type: not fixed",))
    if terms.note_rate is None:
        raise IncompleteTerms(("note_rate",))
    rate = terms.note_rate.value
    source: Literal["note", "step"] = "note"
    best: date | None = None
    for step in terms.rate_steps:
        if step.kind != "rate" or step.effective > accrual_start:
            continue
        if best is None or step.effective >= best:
            best = step.effective
            rate = step.value
            source = "step"
    return Coupon(rate, source)


class FixedPricer:
    """Coupons of a fixed-rate loan (the note rate and its rate steps)."""

    notes: frozenset[str] = frozenset()

    def __init__(self, terms: LoanTerms) -> None:
        self._t = terms

    def coupon(self, acc) -> Coupon:
        return coupon_at(self._t, acc.accrual_start)

    def is_reset(self, acc) -> bool:  # fixed loans reset only on a rate step (handled by the schedule)
        return False


@dataclass
class FloatingPricer:
    """Coupons of a floating-rate loan from a curve (plan 3.4).

    ``accruals`` maps the calendar index ``m`` to its accrual, so a period can find the reset it holds from.  Index
    values are cached per reset.  ``notes`` collects the facts the rules report (V-LN-10).
    """

    terms: LoanTerms
    curve: CurveView | None
    accruals: dict[int, object]
    reset_periods: int
    prime_spread: float | None
    bumps: tuple[tuple[date, float], ...] = ()  # extension spread steps: (effective, added spread) (P5)
    notes: set[str] = field(default_factory=set)
    _cache: dict[int, tuple[float, str]] = field(default_factory=dict)
    _prime_const: float | None = None

    def __post_init__(self) -> None:
        t = self.terms
        idx = t.index.value
        if idx is RateIndex.PRIME and self.prime_spread is None and t.current_index_rate is not None:
            if self.curve is None:
                raise IncompleteTerms(("curve",))
            cd = self.curve.curve_date
            f, _ = self.curve.fwd(cd, add_months(cd, 1))
            self._prime_const = t.current_index_rate.value - f
        if idx is RateIndex.PRIME:
            self.notes.add("proxy:prime")
        if idx is RateIndex.OTHER:
            self.notes.add("proxy:other")
        if t.rate_steps and any(s.kind == "rate" for s in t.rate_steps):
            self.notes.add("rate_step_ignored")

    def is_reset(self, acc) -> bool:
        return (acc.m - 1) % self.reset_periods == 0

    def base_spread(self, first_start: date) -> float:
        """The spread the workbook starts from (LoanSchedule.spread_base)."""
        if self.terms.index.value is RateIndex.OTHER:
            return 0.0
        return self._spread(first_start)

    def _reset_acc(self, acc):
        m = acc.m - ((acc.m - 1) % self.reset_periods)
        return self.accruals.get(m, acc)

    def _spread(self, d: date) -> float:
        return self._bumped(d, self._base_spread(d))

    def _bumped(self, d: date, s: float) -> float:
        """Adds the extension spread steps effective by ``d`` to the base spread ``s``."""
        return s + sum(v for eff, v in self.bumps if eff <= d)

    def _base_spread(self, d: date) -> float:
        """The loan's margin at ``d`` (the spread, or the latest spread step).  For Prime the proxy spread is part of
        the index (added in ``coupon``), not of the margin, so an index floor applies to implied Prime (plan 3.4)."""
        t = self.terms
        spread = t.spread.value if t.spread is not None else 0.0
        best: date | None = None
        for step in t.rate_steps:  # spread steps only; a rate step is ignored on a floater (V-LN-14)
            if step.kind != "spread" or step.effective > d:
                continue
            if best is None or step.effective >= best:
                best = step.effective
                spread = step.value
        return spread

    def _prime_proxy(self) -> float:
        """Prime = the 1-month forward plus this proxy spread (plan 3.4)."""
        return self.prime_spread if self.prime_spread is not None else (self._prime_const or 0.0)

    def _index(self, reset_acc) -> tuple[float, str]:
        """The index value set at a reset, and its source (``curve``, ``flat``, ``given``)."""
        key = reset_acc.m
        if key in self._cache:
            return self._cache[key]
        t = self.terms
        idx = t.index.value
        lookback = t.lookback_days.value if t.lookback_days is not None else 0
        cur = t.current_index_rate.value if t.current_index_rate is not None else None
        cd = self.curve.curve_date
        det = reset_acc.accrual_start - timedelta(days=lookback)
        if cur is not None and det <= cd and idx is not RateIndex.PRIME:  # Prime's current rate is not an index value
            out = (cur, "given")
        elif idx is RateIndex.SOFR_COMPOUNDED:
            a = reset_acc.accrual_start - timedelta(days=lookback)
            b = reset_acc.accrual_end - timedelta(days=lookback)
            out = self._fwd_checked(a, b)
        elif idx is RateIndex.SOFR_30D_AVG:
            out = self._fwd_checked(det - timedelta(days=30), det)
        else:  # term SOFR 1m / 3m and prime: the window starts at the (lookback-shifted) start
            if det < cd:
                self.notes.add("window_moved")
                det = cd
            months = 3 if idx is RateIndex.TERM_SOFR_3M else 1
            out = self._fwd_checked(det, add_months(det, months))
        self._cache[key] = out
        return out

    def _fwd_checked(self, a: date, b: date) -> tuple[float, str]:
        """A window starting before the curve date is moved to start on it, keeping its length (plan 3.4)."""
        if a < self.curve.curve_date:
            self.notes.add("window_moved")
            a, b = self.curve.curve_date, self.curve.curve_date + (b - a)
        f, extrap = self.curve.fwd(a, b)
        if extrap:
            self.notes.add("extrapolated")
        return f, ("flat" if extrap else "curve")

    def coupon(self, acc) -> Coupon:
        t = self.terms
        idx = t.index.value
        if idx is RateIndex.OTHER:
            if t.current_all_in_rate is None:
                raise IncompleteTerms(("current_all_in_rate",))
            rate = t.current_all_in_rate.value
            return Coupon(_clamp(rate, t), "proxy", rate)
        if self.curve is None:
            raise IncompleteTerms(("curve",))
        val, src = self._index(self._reset_acc(acc))
        if idx is RateIndex.PRIME:  # implied Prime, so the index floor applies to Prime and not to the raw forward
            val += self._prime_proxy()
        floor = t.index_floor.value if t.index_floor is not None else None
        if floor is not None:
            val = max(val, floor)
        rate = val + self._spread(acc.accrual_start)
        rate = _clamp(rate, t)
        if idx is RateIndex.PRIME:
            source = "proxy"
        elif src == "given":
            source = "given"
        else:
            source = "flat" if src == "flat" else "curve"
        return Coupon(rate, source, val)


def _clamp(rate: float, t: LoanTerms) -> float:
    """All-in floor, then loan rate cap (plan 3.4: the caps and floors of the loan, not of a hedge)."""
    if t.all_in_floor is not None:
        rate = max(rate, t.all_in_floor.value)
    if t.rate_cap is not None:
        rate = min(rate, t.rate_cap.value)
    return rate


__all__ = ["Coupon", "CurveView", "FixedPricer", "FloatingPricer", "IncompleteTerms", "coupon_at"]
