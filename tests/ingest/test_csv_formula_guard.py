"""Written standardized CSVs guard text cells that spreadsheets would read as formulas; numbers stay numeric."""

from __future__ import annotations

import csv

from avm.ingest import StandardizedTable, standardize
from avm.ingest.standardizer import _guard_cell, write_standardized
from avm.testkit.score import _read_csv
from tests.ingest.test_osar import OSAR_LINES, write_canonical_osar


def _file(path):
    lines = [(lb, code, sec, "(5,000)" if code == "expense_reimbursement" else a, n, rec)
             for lb, code, sec, a, n, rec in OSAR_LINES]
    ws = write_canonical_osar(path, lines)
    wb = ws.parent
    for row in ws.iter_rows(min_row=5):
        if row[4].value == "Insurance":  # a label that starts with a formula trigger, stored as text
            row[4].value = "=Insurance"
            row[4].data_type = "s"
    wb.save(path)


def test_guard_cell_rule():
    assert _guard_cell("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert _guard_cell("+1 Tenant") == "'+1 Tenant"
    assert _guard_cell("@ops") == "'@ops"
    assert _guard_cell("-12") == "-12"  # numeric-looking text stays numeric
    assert _guard_cell(-12.0) == -12.0 and isinstance(_guard_cell(-12.0), float)
    assert _guard_cell("Acme Tenant") == "Acme Tenant"


def test_written_csv_neutralises_formula_label_and_keeps_negative_numeric(tmp_path):
    _file(tmp_path / "osar.xlsx")
    t = standardize(tmp_path / "osar.xlsx", "osar", source_file="batches/2026Q3/osar/L1.xlsx")
    assert isinstance(t, StandardizedTable), t
    out = write_standardized(t, tmp_path / "std")
    with out.open(newline="") as f:
        raw = list(csv.DictReader(f))
    labels = [r["line_label"] for r in raw]
    assert "'=Insurance" in labels  # neutralised in the file
    reimb = [r["amount"] for r in raw if r["line_code"] == "expense_reimbursement" and r["period_type"] == "actual"]
    assert reimb == ["-5000.0"]  # negative recovery stays a numeric value, not a guarded string
    # read back through the scorer, the original text is restored
    back = _read_csv(out)
    assert "=Insurance" in [r["line_label"] for r in back]
