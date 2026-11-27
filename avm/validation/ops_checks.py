"""Operating-statement checks shared by ingest and the rule set (V-IN-20, V-IN-21)."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, timedelta

from avm.contracts import (OPERATIONS_DEDUCTION_CODES, LineCode, OperationsRow, PeriodType, Section, add_months,
                           months_between, period_length_months)

T12_WINDOW_MONTHS = 12.0
"""A statement period ending up to 12 months before as_of can be the base period (widened from 6, 2026-11-20).
Older than 6 months is still used, with an OPS-TTM-STALE warning at prepare."""
DEDUCTION_CODES = set(OPERATIONS_DEDUCTION_CODES)
"""Revenue deductions: the only operations amounts stored as positive magnitudes (subtracted by every consumer); all
other amounts keep their printed sign, so a credit line nets against its category."""
NON_SUMMED = {LineCode.EGI, LineCode.TOTAL_OPEX, LineCode.NOI, LineCode.NCF, LineCode.OCCUPANCY, LineCode.DSCR}

PeriodKey = tuple[date, date, PeriodType]


def group_periods(rows) -> "OrderedDict[PeriodKey, list[int]]":
    """Row indexes grouped by ``(period_start, period_end, period_type)`` in file order."""
    out: OrderedDict[PeriodKey, list[int]] = OrderedDict()
    for i, r in enumerate(rows):
        out.setdefault((r.period_start, r.period_end, r.period_type), []).append(i)
    return out


def is_len(start: date, end: date, months: float) -> bool:
    return abs(period_length_months(start, end) - months) < 0.5


def in_t12_window(end: date, as_of: date) -> bool:
    """A statement period ending on ``end`` can be the trailing-12 base for ``as_of``."""
    return end <= as_of + timedelta(days=31) and months_between(end, as_of) <= T12_WINDOW_MONTHS


def period_issues(rows, as_of: date) -> list[str]:
    """Defects that stop the trailing-12 base from four contiguous quarters (V-IN-21).

    Only the 12 months ending at the latest in-window quarter count: an overlapping quarter or a missing
    quarter there.  Two annual (12-month) periods with the same end date are ambiguous; annual periods with
    different ends (a fiscal year plus a TTM) are a normal statement layout, not a defect, and periods
    outside the trailing-12 span are never the base, so their overlaps are not reported.
    """
    issues: list[str] = []
    keys = [k for k in group_periods(rows) if k[2] is PeriodType.ACTUAL]
    annual = sorted({(s, e) for s, e, _ in keys if is_len(s, e, 12) and in_t12_window(e, as_of)})
    for (s1, e1), (s2, e2) in zip(annual, annual[1:]):
        if e1 == e2:
            issues.append(f"periods {s1}..{e1} and {s2}..{e2} overlap")
    qs = sorted({(s, e) for s, e, _ in keys if is_len(s, e, 3)}, key=lambda x: x[1])
    recent = [q for q in qs if in_t12_window(q[1], as_of)]
    if recent:
        last = recent[-1]
        need_start = add_months(last[1] + timedelta(days=1), -12)
        span = sorted(q for q in qs if q[1] >= need_start and q[0] <= last[1])
        for (s1, e1), (s2, e2) in zip(span, span[1:]):
            if s2 <= e1:
                issues.append(f"periods {s1}..{e1} and {s2}..{e2} overlap")
        expected = need_start
        for s, e in span:
            if s > expected:
                issues.append(f"quarter starting {expected} missing in trailing-12 window ending {last[1]}")
                break
            expected = max(expected, e + timedelta(days=1))
    return issues


def has_annual_actual(rows, as_of: date | None = None) -> bool:
    """An actual 12-month period exists (ending within the T-12 window of ``as_of`` when given)."""
    return any(k[2] is PeriodType.ACTUAL and is_len(k[0], k[1], 12) and (as_of is None or in_t12_window(k[1], as_of))
               for k in group_periods(rows))


@dataclass(frozen=True)
class ArithmeticGap:
    period: PeriodKey
    check: str  # "egi" | "total_opex" | "noi"
    computed: float
    reported: float
    rel: float


def statement_arithmetic(rows: list[OperationsRow] | tuple[OperationsRow, ...]) -> list[ArithmeticGap]:
    """V-IN-20 identities per statement period: revenue lines vs ``egi``, opex lines vs ``total_opex``, ``egi - total_opex`` vs ``noi``."""
    out: list[ArithmeticGap] = []
    for key, idx in group_periods(rows).items():
        rs = [rows[i] for i in idx]
        sub = {r.line_code: r.amount for r in rs if r.line_code in NON_SUMMED}
        rev = sum((-r.amount if r.line_code in DEDUCTION_CODES else r.amount) for r in rs
                  if r.section is Section.REVENUE and r.line_code not in NON_SUMMED)
        rev -= sum(r.amount for r in rs if r.section is not Section.REVENUE and r.line_code in DEDUCTION_CODES)
        opx = sum(r.amount for r in rs if r.section is Section.OPEX and r.line_code not in NON_SUMMED)
        has_rev = any(r.section is Section.REVENUE for r in rs)
        has_opx = any(r.section is Section.OPEX for r in rs)
        egi, tot, noi = sub.get(LineCode.EGI), sub.get(LineCode.TOTAL_OPEX), sub.get(LineCode.NOI)
        if egi is not None and has_rev:
            out.append(ArithmeticGap(key, "egi", rev, egi, abs(rev - egi) / abs(egi) if egi else (0.0 if rev == 0 else float("inf"))))
        if tot is not None and has_opx:
            out.append(ArithmeticGap(key, "total_opex", opx, tot, abs(opx - tot) / abs(tot) if tot else (0.0 if opx == 0 else float("inf"))))
        if egi is not None and tot is not None and noi is not None:
            c = egi - tot
            out.append(ArithmeticGap(key, "noi", c, noi, abs(c - noi) / abs(noi) if noi else (0.0 if c == 0 else float("inf"))))
    return out


__all__ = ["ArithmeticGap", "group_periods", "has_annual_actual", "in_t12_window", "is_len", "period_issues", "statement_arithmetic"]
