"""Capital items printed inside operating expenses come out of total opex and go back into NOI
(2026-11-22, user: leasing commissions are a capital item even when the statement lists them as an operating expense)."""

from __future__ import annotations

from datetime import date

from avm.contracts import LineCode
from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal
from avm.ingest import collateral as col
from avm.validation.ops_checks import statement_arithmetic


def _rows(lines):
    prop = StatementProposal(periods=(StatementPeriod(label="FY2025", months=12, end_date=date(2025, 12, 31)),),
                             lines=tuple(StatementLine(label=lb, line_code=c, page=1, quote=lb, amounts=(a,))
                                         for lb, c, a in lines))
    pc = col.PeriodChoice(0, date(2025, 1, 1), date(2025, 12, 31), "FY2025", True, "")
    notes, maps = [], []
    rows = col.statement_rows(prop, pc, occupancy=None, unit_kernel=False, stmt_file="s.pdf", notes=notes, mappings=maps)
    return {r.line_code: r.amount for r in rows}, notes, rows


def test_leasing_commissions_inside_opex_are_capital():
    by, notes, rows = _rows([("Base rent", "base_rent", 100_000.0), ("Total revenue", "egi", 100_000.0),
                             ("Taxes", "real_estate_taxes", 20_000.0), ("Insurance", "insurance", 5_000.0),
                             ("Leasing commissions", "lc", 28_000.0), ("Total operating expenses", "total_opex", 53_000.0),
                             ("Net operating income", "noi", 47_000.0)])
    assert LineCode.LC not in by
    assert by[LineCode.TOTAL_OPEX] == 25_000.0 and by[LineCode.NOI] == 75_000.0
    assert any("capital items printed inside total operating expenses" in n for n in notes)
    assert all(g.rel < 0.001 for g in statement_arithmetic(rows))  # V-IN-20 ties


def test_capital_below_noi_is_left_alone():
    by, notes, _ = _rows([("Base rent", "base_rent", 100_000.0), ("Total revenue", "egi", 100_000.0),
                          ("Taxes", "real_estate_taxes", 20_000.0), ("Total operating expenses", "total_opex", 20_000.0),
                          ("Net operating income", "noi", 80_000.0), ("Leasing commissions", "lc", 28_000.0),
                          ("Cash flow", "ncf", 52_000.0)])
    assert by[LineCode.TOTAL_OPEX] == 20_000.0 and by[LineCode.NOI] == 80_000.0
    assert not any("capital items printed inside" in n for n in notes)


def test_expenses_printed_negative():
    """Code review: a statement that prints expenses in parentheses; NOI still rises by the commission."""
    by, notes, _ = _rows([("Base rent", "base_rent", 100_000.0), ("Total revenue", "egi", 100_000.0),
                          ("Taxes", "real_estate_taxes", -20_000.0), ("Leasing commissions", "lc", -28_000.0),
                          ("Total operating expenses", "total_opex", -48_000.0), ("Net operating income", "noi", 52_000.0)])
    assert by[LineCode.TOTAL_OPEX] == -20_000.0 and by[LineCode.NOI] == 80_000.0
