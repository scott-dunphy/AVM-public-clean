"""Assumption library Excel template: download, edit, upload (2026-11-22, user)."""

from __future__ import annotations

import io

import pytest
from openpyxl import load_workbook

from avm.store.assumptions import CSV_COLUMNS, LibraryEditError
from avm.store.assumptions_xlsx import SHEET, diff_rows, parse_upload, read_revision, template_bytes


def _edit(data: bytes, fn) -> bytes:
    wb = load_workbook(io.BytesIO(data))
    fn(wb[SHEET])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _col(name: str) -> int:
    return CSV_COLUMNS.index(name) + 1


def test_unchanged_round_trip_changes_nothing(repo):
    data = template_bytes(repo)
    assert read_revision(data) == repo.latest_revision()
    rows = parse_upload(data)
    assert len(rows) == len(repo.rows_at())
    d = diff_rows(repo, rows)
    assert d["new"] == [] and d["changed"] == [] and d["not_in_upload"] == 0
    res = repo.import_rows(rows, editor="t", note="round trip")
    assert res.revision is None and res.unchanged == len(rows)


def test_excel_numbers_and_dates_are_normalised(repo):
    """Excel stores codes as numbers and dates as datetimes; the row identity must not change."""
    from datetime import datetime

    data = template_bytes(repo)

    def numeric(ws):
        for r in range(2, ws.max_row + 1):
            c = ws.cell(r, _col("cbsa_code"))
            if c.value:
                c.value = int(c.value)
            a = ws.cell(r, _col("as_of"))
            if a.value:
                a.value = datetime.fromisoformat(a.value)
            y = ws.cell(r, _col("year_index"))
            if y.value is not None:
                y.value = float(y.value)

    rows = parse_upload(_edit(data, numeric))
    d = diff_rows(repo, rows)
    assert d["new"] == [] and d["changed"] == []


def test_an_edit_makes_one_new_revision_and_keeps_the_old_value(repo):
    data = template_bytes(repo)
    first = parse_upload(data)[0]

    def bump(ws):
        ws.cell(2, _col("base")).value = first.base + 0.01

    rows = parse_upload(_edit(data, bump))
    d = diff_rows(repo, rows)
    assert len(d["changed"]) == 1 and d["changed"][0]["changes"]["base"]["from"] == first.base
    before = repo.latest_revision()
    res = repo.import_rows(rows, editor="t", note="excel upload")
    assert res.revision == before + 1 and res.updated == 1
    cell = next(c for c in repo.grid() if c["field"] == first.field and c.get("cbsa_code") == first.cbsa_code
                and c.get("property_type") == (first.property_type.value if first.property_type else None))
    hist = repo.history(cell["cell_id"] if "cell_id" in cell else cell["id"])
    assert [h["base"] for h in hist][-2:] in ([first.base, first.base + 0.01], [first.base + 0.01, first.base])
    # the library as of the earlier revision still shows the old value
    old = {r.field: r.base for _, r in repo.rows_at(before) if r == first}
    assert old.get(first.field) == first.base


def test_bad_rows_are_listed_with_their_row_numbers(repo):
    data = template_bytes(repo)

    def spoil(ws):
        ws.cell(2, _col("unit")).value = "furlongs"
        ws.cell(3, _col("source_quality")).value = 9

    with pytest.raises(LibraryEditError) as e:
        parse_upload(_edit(data, spoil))
    assert "row 2" in str(e.value) and "row 3" in str(e.value)


def test_not_a_workbook():
    with pytest.raises(LibraryEditError):
        parse_upload(b"not excel")


def test_an_old_template_never_puts_back_newer_values(repo):
    """Rows left as downloaded are not written; only rows edited in the sheet (2026-11-22, code review)."""
    from avm.store.assumptions_xlsx import edited_rows

    old = template_bytes(repo)
    rows = parse_upload(old)
    a, b = rows[0], rows[1]
    cells = {(c["field"], c.get("property_type"), c.get("cbsa_code")): c for c in repo.grid()}

    def cid(r):
        c = cells[(r.field, r.property_type.value if r.property_type else None, r.cbsa_code)]
        return c.get("cell_id", c.get("id"))

    repo.edit(cid(a), {"base": a.base + 0.02}, editor="other", reason="someone else's change")
    based_on = read_revision(old)

    def mine(ws):
        ws.cell(3, _col("base")).value = b.base + 0.01  # row b edited in the sheet; row a left as downloaded

    edited, conflicts, kept = edited_rows(repo, parse_upload(_edit(old, mine)), based_on)
    assert [r.field for r in edited] == [b.field] and conflicts == [] and kept == len(rows) - 1

    def clash(ws):
        ws.cell(2, _col("base")).value = a.base + 0.05  # row a edited here too: a conflict

    edited, conflicts, _ = edited_rows(repo, parse_upload(_edit(old, clash)), based_on)
    assert edited == [] and len(conflicts) == 1 and conflicts[0]["library_now"]["base"] == a.base + 0.02
