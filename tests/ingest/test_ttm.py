"""Trailing-12-month base period from several statements (avm.ingest.ttm)."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal
from avm.ingest.ttm import build


def stmt(periods: list[tuple], lines: dict[str, list[float | None]]) -> StatementProposal:
    """periods: (label, end_date or None, months[, basis]) as MetIQ read them (no code dates a label);
    lines: line_code -> one amount per period."""
    ps = tuple(StatementPeriod(label=p[0], end_date=date.fromisoformat(p[1]) if p[1] else None, months=p[2],
                               basis=p[3] if len(p) > 3 else "unknown") for p in periods)
    ls = tuple(StatementLine(label=code.replace("_", " ").title(), line_code=code, page=1, quote="q",
                             amounts=tuple(a)) for code, a in lines.items())
    return StatementProposal(periods=ps, lines=ls)


def amounts(t) -> dict[str, float]:
    return {ln.line_code: ln.amounts[0] for ln in t.proposal.lines}


AS_OF = date(2026, 9, 30)


def test_latest_full_year_used_as_is():
    s = stmt([("2024", "2024-12-31", 12), ("2025", "2025-12-31", 12)], {"base_rent": [100, 110], "noi": [50, 55]})
    t = build([("a.pdf", s)], date(2026, 3, 31), 12)
    assert t.method == "annual" and t.end == date(2025, 12, 31) and t.start == date(2025, 1, 1)
    assert amounts(t) == {"base_rent": 110, "noi": 55} and not t.warnings


def test_quarters_chain_to_twelve_months():
    q = [("Q4 2025", "2025-12-31", 3), ("Q1 2026", "2026-03-31", 3), ("Q2 2026", "2026-06-30", 3),
         ("Q3 2026", "2026-09-30", 3)]
    s = stmt(q, {"base_rent": [10, 11, 12, 13]})
    t = build([("q.xlsx", s)], AS_OF, 12)
    assert t.method == "chain" and t.start == date(2025, 10, 1) and amounts(t)["base_rent"] == 46 and not t.warnings


def test_ytd_plus_full_year_less_prior_ytd_is_exact():
    fy = stmt([("2025", "2025-12-31", 12)], {"base_rent": [1200], "insurance": [120]})
    ytd = stmt([("YTD Sep 2026", "2026-09-30", 9), ("YTD Sep 2025", "2025-09-30", 9)],
               {"base_rent": [990, 900], "insurance": [95, 90]})
    t = build([("fy.pdf", fy), ("ytd.pdf", ytd)], AS_OF, 12)
    assert t.method == "ytd_swap" and t.start == date(2025, 10, 1) and t.end == AS_OF
    assert amounts(t) == {"base_rent": 1290, "insurance": 125} and not t.warnings
    assert sorted(c for _, c in t.parts) == [-1.0, 1.0, 1.0]


def test_ytd_blended_with_prior_full_year():
    fy = stmt([("2025", "2025-12-31", 12)], {"base_rent": [1200], "real_estate_taxes": [240]})
    ytd = stmt([("2026 YTD", "2026-09-30", 9)], {"base_rent": [990], "real_estate_taxes": [100]})
    t = build([("fy.pdf", fy), ("ytd.pdf", ytd)], AS_OF, 12)
    assert t.method == "blended"
    a = amounts(t)
    assert a["base_rent"] == 990 + 1200 * 3 / 12
    assert a["real_estate_taxes"] == 100 + 240 * 3 / 12  # 160: 33% under last year
    codes = [c for c, _ in t.warnings]
    assert "OPS-TTM-BLENDED" in codes and "OPS-TTM-SWING" in codes


def test_quarters_of_this_year_blend_with_last_full_year():
    fy = stmt([("FY2025", "2025-12-31", 12)], {"base_rent": [1200]})
    qs = stmt([("Q1 2026", "2026-03-31", 3), ("Q2 2026", "2026-06-30", 3), ("Q3 2026", "2026-09-30", 3)],
              {"base_rent": [330, 330, 330]})
    t = build([("fy.pdf", fy), ("q.pdf", qs)], AS_OF, 12)
    assert t.method == "blended" and amounts(t)["base_rent"] == 990 + 300


def test_ytd_only_is_annualized_and_flags_lumpy_lines():
    ytd = stmt([("Nine months ended September 30, 2026", "2026-09-30", 9)], {"base_rent": [900], "insurance": [90]})
    t = build([("ytd.pdf", ytd)], AS_OF, 12)
    assert t.method == "annualized" and amounts(t)["base_rent"] == pytest.approx(1200)
    codes = [c for c, _ in t.warnings]
    assert "OPS-TTM-ANNUALIZED" in codes and "OPS-TTM-LUMPY" in codes


def test_column_without_metiq_length_or_date_is_left_out():
    """No code reads a label (2026-11-21): a column MetIQ gave no length or no end date is not used."""
    fy = stmt([("2025", "2025-12-31", 12)], {"base_rent": [1200]})
    ytd = stmt([("YTD 2026", "2026-06-30", 0), ("2026", None, 12)], {"base_rent": [600, 1]})
    t = build([("fy.pdf", fy), ("ytd.pdf", ytd)], AS_OF, 12)
    assert t.method == "annual" and [c.label for c, _ in t.parts] == ["2025"]


def test_periods_after_as_of_are_ignored_and_undated_gives_none():
    s = stmt([("2025", "2025-12-31", 12), ("2026", "2026-12-31", 12)], {"base_rent": [100, 110]})
    assert build([("a.pdf", s)], date(2026, 6, 30), 12).end == date(2025, 12, 31)
    assert build([("a.pdf", stmt([("Year 1", None, 12)], {"base_rent": [1]}))], AS_OF, 12) is None  # MetIQ: undated


def test_line_missing_from_one_statement_counts_zero_and_is_noted():
    fy = stmt([("2025", "2025-12-31", 12)], {"base_rent": [1200], "marketing": [12]})
    ytd = stmt([("YTD", "2026-09-30", 9)], {"base_rent": [990]})
    t = build([("fy.pdf", fy), ("ytd.pdf", ytd)], AS_OF, 12)
    assert amounts(t)["marketing"] == 3 and any("not in ytd.pdf" in n for n in t.notes)


def test_annualized_and_budget_columns_are_never_used():
    s = stmt([("2026 YTD", "2026-09-30", 9, "actual"), ("Annualized (x 12/9)", "2026-09-30", 12, "pro_forma"),
              ("Budget 2026", "2026-12-31", 12, "budget")], {"base_rent": [900, 1200, 1300]})
    t = build([("ytd.pdf", s)], AS_OF, 12)
    assert t.method == "annualized" and [c.label for c, _ in t.parts] == ["2026 YTD"]


def test_no_period_ending_after_as_of_is_used():
    s = stmt([("Sep 2026", "2026-09-30", 1), ("Oct 2026", "2026-10-31", 1)], {"base_rent": [10, 11]})
    t = build([("m.pdf", s)], AS_OF, 12)
    assert t.end == AS_OF and [c.label for c, _ in t.parts] == ["Sep 2026"]
