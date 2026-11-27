"""Sign handling in standardize: printed negatives stay negative (recovery true-ups, credits); deductions are magnitudes."""

from __future__ import annotations

from avm.contracts import PeriodType
from avm.ingest import StandardizedTable, standardize
from tests.ingest.test_osar import OSAR_LINES, write_canonical_osar


def _table(tmp_path, reimb, taxes) -> StandardizedTable:
    lines = [
        (lb, code, sec, reimb if code == "expense_reimbursement" else taxes if code == "real_estate_taxes" else a, n, rec)
        for lb, code, sec, a, n, rec in OSAR_LINES
    ]
    write_canonical_osar(tmp_path / "osar.xlsx", lines)
    t = standardize(tmp_path / "osar.xlsx", "osar", source_file="batches/2026Q3/osar/L1.xlsx")
    assert isinstance(t, StandardizedTable), t
    return t


def _actual(t, code):
    return [r for r in t.rows if r.line_code.value == code and r.period_type is PeriodType.ACTUAL][0]


def test_negative_recovery_true_up_stays_negative(tmp_path):
    t = _table(tmp_path, "(5,000)", "(300,000)")
    assert _actual(t, "expense_reimbursement").amount == -5000.0
    # a parenthesised expense is a credit and keeps its sign too (2026-11-21, "Store negatives as negatives")
    assert _actual(t, "real_estate_taxes").amount == -300000.0


def test_deduction_amount_is_a_magnitude(tmp_path):
    lines = (*OSAR_LINES, ("Vacancy Loss", "vacancy_loss", "revenue", "(50,000)", -48000, ""))
    write_canonical_osar(tmp_path / "osar.xlsx", lines)
    t = standardize(tmp_path / "osar.xlsx", "osar")
    assert isinstance(t, StandardizedTable), t
    assert {r.amount for r in t.rows if r.line_code.value == "vacancy_loss"} == {50000.0, 48000.0}
