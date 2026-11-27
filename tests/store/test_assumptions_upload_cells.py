"""Assumptions workbook upload (2026-11-25): a sheet over MAX_XLSX_CELLS is refused before its rows are read."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from avm.store.assumptions import CSV_COLUMNS, LibraryEditError
from avm.store.assumptions_xlsx import SHEET, parse_upload


def _workbook(rows: int) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append(list(CSV_COLUMNS))
    for _ in range(rows):
        ws.append(["x"] * len(CSV_COLUMNS))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_sheet_over_the_cell_cap_is_refused(monkeypatch):
    monkeypatch.setattr("avm.store.assumptions_xlsx.MAX_XLSX_CELLS", 10)
    with pytest.raises(LibraryEditError, match="MAX_XLSX_CELLS"):
        parse_upload(_workbook(rows=10))  # 10 rows of len(CSV_COLUMNS) cells, far over 10


def test_sheet_under_the_cap_is_read_past_the_header(monkeypatch):
    monkeypatch.setattr("avm.store.assumptions_xlsx.MAX_XLSX_CELLS", 1_000_000)
    # the rows are not valid library rows, so the error is the row's, not the cap's
    with pytest.raises(LibraryEditError) as e:
        parse_upload(_workbook(rows=1))
    assert "MAX_XLSX_CELLS" not in str(e.value)
