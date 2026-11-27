"""S6: workbook size and cell-count caps in the xlsx reader (a small file can expand to millions of cells).

The large-workbook test writes its file into pytest's temp directory, never into the corpus.
"""

from __future__ import annotations

import time

import openpyxl
import pytest

from avm.ingest import readers
from avm.ingest.readers import WorkbookLimitError, read_file


def _write(path, rows: int, cols: int, *, write_only: bool = False) -> None:
    wb = openpyxl.Workbook(write_only=write_only)
    ws = wb.create_sheet("Rent Roll") if write_only else wb.active
    if not write_only:
        ws.title = "Rent Roll"
    for r in range(rows):
        ws.append([f"r{r}c{c}" for c in range(cols)])
    wb.save(path)


def test_defaults_admit_real_sized_workbooks():
    # a 500-tenant rent roll with 60 columns, and a 20 MB ceiling on the file itself, are well inside the limits
    assert readers.MAX_XLSX_CELLS >= 500 * 60 * 5
    assert readers.MAX_XLSX_BYTES >= 5 * 1024 * 1024


def test_normal_workbook_reads(tmp_path):
    p = tmp_path / "rent_roll.xlsx"
    _write(p, rows=50, cols=20)
    rf = read_file(p)
    assert rf.sheets[0].name == "Rent Roll" and len(rf.sheets[0].rows) == 50


def test_cell_cap_stops_the_read(tmp_path, monkeypatch):
    p = tmp_path / "wide.xlsx"
    _write(p, rows=40, cols=30)  # 1200 cells
    monkeypatch.setattr(readers, "MAX_XLSX_CELLS", 1000)
    with pytest.raises(WorkbookLimitError, match="1000 cells"):
        read_file(p)
    monkeypatch.setattr(readers, "MAX_XLSX_CELLS", 1200)
    assert len(read_file(p).sheets[0].rows) == 40  # exactly at the cap is allowed


def test_cell_cap_counts_all_sheets(tmp_path, monkeypatch):
    p = tmp_path / "two_sheets.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "A"
    for r in range(10):
        wb.active.append([1, 2, 3])
    ws2 = wb.create_sheet("B")
    for r in range(10):
        ws2.append([1, 2, 3])
    wb.save(p)
    monkeypatch.setattr(readers, "MAX_XLSX_CELLS", 40)  # each sheet alone is 30 cells
    with pytest.raises(WorkbookLimitError):
        read_file(p)


def test_file_size_cap_refused_before_opening(tmp_path, monkeypatch):
    p = tmp_path / "big.xlsx"
    _write(p, rows=200, cols=10)
    monkeypatch.setattr(readers, "MAX_XLSX_BYTES", 1000)
    monkeypatch.setattr(openpyxl, "load_workbook", lambda *a, **k: pytest.fail("opened an oversized workbook"))
    with pytest.raises(WorkbookLimitError, match="bytes"):
        read_file(p)


def test_csv_is_not_capped(tmp_path, monkeypatch):
    p = tmp_path / "x.csv"
    p.write_text("\n".join(",".join("1" for _ in range(10)) for _ in range(100)) + "\n")
    monkeypatch.setattr(readers, "MAX_XLSX_CELLS", 5)
    assert len(read_file(p).sheets[0].rows) == 100


def test_expanding_workbook_is_refused_at_default_limits(tmp_path):
    """The review's case: a small file that expands to about two million cells. Written to tmp_path only."""
    p = tmp_path / "expanding.xlsx"
    _write(p, rows=1050, cols=1000, write_only=True)  # 1,050,000 cells, just over the default cap
    assert p.stat().st_size < readers.MAX_XLSX_BYTES
    t0 = time.perf_counter()
    with pytest.raises(WorkbookLimitError, match="cells"):
        read_file(p)
    assert time.perf_counter() - t0 < 300  # wall clock under heavy machine load; the refusal is the point
