"""Notes (2026-11-25): the hover notes match the labels the workbook writes, and the wording of the notes is current."""

from __future__ import annotations

from avm.reporting.notes import note_for


def test_renamed_loan_labels_have_notes():
    assert note_for("Loan", "Interest-only through period") is not None
    assert note_for("Loan", "First step") is not None


def test_day_count_note_lists_actual_actual():
    assert "actual_actual" in note_for("Loan", "Day count")


def test_market_rent_source_note_lists_every_source():
    text = note_for("RentRoll", "Market rent source") or ""
    for src in ("appraisal_indexed", "appraisal_grown", "appraisal", "rent_roll_market", "in_place"):
        assert src in text, src


def test_dcf_percentile_label_with_its_zero_clause_has_a_note():
    label = ("DCF percentile in the cell = NORM.S.DIST((LN(DCF per quantity) - mu) / sigma); 0 when DCF per quantity "
             "is not positive")
    assert note_for("Reconciliation", label) is not None


def test_total_expense_ratio_both_variants_have_notes():
    base = "Total-expense ratio r = Reimb / total expenses excl. fee ("
    assert note_for("Recoveries", base + "recoverable opex not broken out; 0 if total expenses <= 0)") is not None
    assert note_for("Recoveries", base + "run setting: recoveries at the trailing-12 ratio; 0 if total expenses <= 0)") \
        is not None
