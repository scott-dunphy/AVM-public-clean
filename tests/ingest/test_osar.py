from __future__ import annotations

from datetime import date

import openpyxl
import pytest

from avm.contracts import PeriodType
from avm.ingest import StandardizedTable, standardize
from avm.ingest.aliases import OPERATIONS_COLUMNS
from avm.ingest.operations import select_base_period
from avm.ingest.osar import osar_meta

# (line_label, line_code, section, actual, normalized, recoverable)
OSAR_LINES = (
    ("Base Rent", "base_rent", "revenue", "1,000,000", 980000, ""),
    ("Expense Reimbursements", "expense_reimbursement", "revenue", 200000, 190000, ""),
    ("Real Estate Taxes", "real_estate_taxes", "opex", "(300,000)", 310000, "true"),
    ("Insurance", "insurance", "opex", 50000, 52000, "true"),
    ("Total Expenses", "total_opex", "subtotal", 350000, 362000, ""),
    ("Net Operating Income", "noi", "subtotal", 850000, 808000, ""),
)


def write_canonical_osar(path, lines=OSAR_LINES, occupancy=("90%", 0.9)):
    """A canonical-layout OSAR workbook (C.2 operations columns, long format) with title rows above the header."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "OSAR"
    ws.append(["CREFC Operating Statement Analysis Report"])
    ws.append(["Property: Example (synthetic)"])
    ws.append([])
    ws.append(list(OPERATIONS_COLUMNS))  # row 4
    for label, code, section, actual, normalized, rec in lines:
        for ptype, amount, occ in (("actual", actual, occupancy[0]), ("normalized", normalized, occupancy[1])):
            ws.append(["2025-01-01", "2025-12-31", ptype, code, label, section, amount, rec, occ])
    wb.save(path)
    return ws


@pytest.fixture
def osar_table(tmp_path) -> StandardizedTable:
    write_canonical_osar(tmp_path / "osar.xlsx")
    t = standardize(tmp_path / "osar.xlsx", "osar", source_file="batches/2026Q3/osar/L1.xlsx")
    assert isinstance(t, StandardizedTable), t
    return t


def test_canonical_osar_xlsx(osar_table):
    t = osar_table
    assert not t.flags and t.is_identity and t.mapping.mapping_id == "system.osar.identity"
    assert t.header_row == 4 and len(t.rows) == 12
    assert {r.period_start for r in t.rows} == {date(2025, 1, 1)} and {r.period_end for r in t.rows} == {date(2025, 12, 31)}
    taxes = [r for r in t.rows if r.line_code.value == "real_estate_taxes" and r.period_type is PeriodType.ACTUAL][0]
    # a printed negative keeps its sign (2026-11-21, "Store negatives as negatives"; was a magnitude before)
    assert taxes.amount == -300000.0 and taxes.recoverable is True and taxes.occupancy_pct == 0.9
    assert t.row_provs[0].locator.startswith("OSAR!") and t.row_provs[0].source_type.value == "osar"
    meta = osar_meta(t, "acme")
    assert meta.normalized_available and meta.occupancy_pct == 0.9 and meta.mapping_version == 1
    assert meta.statement_date == date(2025, 12, 31) and meta.servicer == "acme"
    assert meta.mapping_id == "system.osar.identity" and meta.file_sha256 == t.file_sha256


def test_normalized_vs_actual_columns(osar_table):
    t = osar_table
    by = {(r.line_code.value, r.period_type.value): r.amount for r in t.rows}
    assert by[("base_rent", "actual")] == 1_000_000.0 and by[("base_rent", "normalized")] == 980_000.0
    assert by[("noi", "normalized")] == 808_000.0
    sel = select_base_period((), None, t.rows, t.row_provs, None, date(2026, 9, 30))
    assert sel.source.value == "osar_normalized" and sel.amount(sel.lines[0].code) == 980_000.0


def test_pdf_osar_extract_rows():
    """A reviewed PDF OSAR extract feeds the base period; a draft feeds nothing."""
    from avm.contracts import OsarExtract, Provenance, ReviewStatus, Sourced
    from avm.ingest.osar import extract_rows

    prov = Provenance(source_type="osar", locator="page 2", raw_text="Real Estate Taxes 310,000")
    line = {"line_code": "real_estate_taxes", "period_start": date(2025, 1, 1), "period_end": date(2025, 12, 31), "period_type": "normalized",
            "amount": Sourced[float](value=310000.0, unit="usd", prov=prov)}
    draft = OsarExtract(status="draft", osar_sha256="x", lines=(line,))
    assert extract_rows(draft) == ((), ())
    rows, provs = extract_rows(draft.model_copy(update={"status": ReviewStatus.REVIEWED, "reviewed_by": "j", "reviewed_at": date(2026, 10, 1)}))
    assert rows[0].amount == 310000.0 and rows[0].section.value == "opex" and provs[0].locator == "page 2"
