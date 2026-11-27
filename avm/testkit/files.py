"""Deterministic writers (CSV, xlsx, PDF) and independent re-readers used for verification.

Byte-identity: xlsx through XlsxWriter with a fixed ``created`` date (its zip
entries carry a fixed timestamp); PDF through fpdf2 with a fixed creation
date; CSV with ``\\n`` line ends.  Readers use different libraries
(``csv``, openpyxl, pdfplumber) from the writers so verification is an
independent re-read of the file on disk.
"""

from __future__ import annotations

import csv
import io
import os
import string
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from avm.contracts.text import squash
from avm.testkit.doc import Document, Row, Sheet, col_letter

FIXED_TIMESTAMP = datetime(2026, 1, 1, 0, 0, 0)
DIGITS = string.digits
UPPER = string.ascii_uppercase
GENERATED_NOTE = "GENERATED synthetic test document (avm.testkit). Not a real property."


# ---------------------------------------------------------------- value text


def text_of(v: Any) -> str:
    """Deterministic text form of a cell value (CSV and PDF)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def raw_of(v: Any) -> Any:
    """JSON form of a cell value for manifest evidence."""
    if isinstance(v, date):
        return v.isoformat()
    return v


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


# ---------------------------------------------------------------- locators


@dataclass
class Evidence:
    locator: str
    raw: Any


@dataclass
class WriteResult:
    path: Path
    evidence: dict[str, list[Evidence]] = field(default_factory=dict)  # defect id -> evidence

    def add(self, tag: str, locator: str, raw: Any) -> None:
        self.evidence.setdefault(tag, []).append(Evidence(locator, raw))


def _collect(doc: Document, res: WriteResult, fmt: str) -> None:
    for page_no, sh in enumerate(doc.sheets, start=1):
        for r_idx, row in enumerate(sh.rows):
            for c_idx, cell in enumerate(row.cells):
                for tag in cell.tags:
                    if fmt == "pdf":
                        res.add(tag, f"page {page_no}", _pdf_row_text(row))
                    else:
                        prefix = f"{sh.name}!" if fmt == "xlsx" else ""
                        res.add(tag, f"{prefix}{col_letter(c_idx)}{r_idx + 1}", raw_of(cell.value))
            for tag in row.tags:
                if fmt == "pdf":
                    res.add(tag, f"page {page_no}", _pdf_row_text(row))
                else:
                    prefix = f"{sh.name}!" if fmt == "xlsx" else ""
                    res.add(tag, f"{prefix}{r_idx + 1}:{r_idx + 1}", [raw_of(v) for v in _trim(row.values())])
        for m in sh.merges:
            if m.tag:
                top, bottom = sh.index_of(m.top), sh.index_of(m.bottom)
                rng = f"{col_letter(m.left)}{top + 1}:{col_letter(m.right)}{bottom + 1}"
                res.add(m.tag, f"{sh.name}!{rng}", "merged")


def _trim(values: list[Any]) -> list[Any]:
    out = list(values)
    while out and (out[-1] is None or out[-1] == ""):
        out.pop()
    return out


# ---------------------------------------------------------------- writers


def write_document(doc: Document, path: Path) -> WriteResult:
    """Write ``doc`` to ``path`` in ``doc.format``; return evidence per defect tag."""
    path.parent.mkdir(parents=True, exist_ok=True)
    res = WriteResult(path)
    if doc.format == "csv":
        _write_csv(doc.sheet, path)
    elif doc.format == "xlsx":
        _write_xlsx(doc, path)
    elif doc.format == "pdf":
        _write_pdf(doc, path)
    else:  # pragma: no cover
        raise ValueError(f"unknown format {doc.format}")
    _collect(doc, res, doc.format)
    return res


def _write_csv(sheet: Sheet, path: Path) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    width = max((len(r.cells) for r in sheet.rows), default=0)
    for row in sheet.rows:
        vals = [text_of(c.value) for c in row.cells]
        w.writerow(vals + [""] * (width - len(vals)))
    atomic_write_text(path, buf.getvalue())


def _write_xlsx(doc: Document, path: Path) -> None:
    import xlsxwriter

    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    wb = xlsxwriter.Workbook(str(tmp), {"strings_to_numbers": False, "strings_to_formulas": False, "strings_to_urls": False})
    wb.set_properties({"created": FIXED_TIMESTAMP, "author": "avm.testkit (generated)", "title": doc.title,
                       "comments": GENERATED_NOTE})  # fmt: skip
    date_fmt = wb.add_format({"num_format": "yyyy-mm-dd"})
    bold = wb.add_format({"bold": True})
    for sh in doc.sheets:
        ws = wb.add_worksheet(sh.name)
        merged_cells: set[tuple[int, int]] = set()
        for m in sh.merges:
            top, bottom = sh.index_of(m.top), sh.index_of(m.bottom)
            value = m.top.cells[m.left].value if m.left < len(m.top.cells) else None
            ws.merge_range(top, m.left, bottom, m.right, "" if value is None else value, bold)
            for rr in range(top, bottom + 1):
                for cc in range(m.left, m.right + 1):
                    merged_cells.add((rr, cc))
        for r_idx, row in enumerate(sh.rows):
            for c_idx, cell in enumerate(row.cells):
                if (r_idx, c_idx) in merged_cells:
                    continue
                v = cell.value
                fmt = bold if row.kind in ("header", "group_header") else None
                if v is None:
                    continue
                if isinstance(v, bool):
                    ws.write_boolean(r_idx, c_idx, v, fmt)
                elif isinstance(v, (int, float)):
                    ws.write_number(r_idx, c_idx, v, fmt)
                elif isinstance(v, date):
                    ws.write_datetime(r_idx, c_idx, datetime(v.year, v.month, v.day), date_fmt)
                else:
                    ws.write_string(r_idx, c_idx, str(v), fmt)
    wb.close()
    os.replace(tmp, path)


def _pdf_row_text(row: Row) -> str:
    return " ".join(text_of(c.value) for c in row.cells if text_of(c.value) != "")


def _latin1(s: str) -> str:
    return s.encode("latin-1", "replace").decode("latin-1")


def _write_pdf(doc: Document, path: Path) -> None:
    from fpdf import FPDF

    pdf = FPDF(format="Letter")
    pdf.set_creation_date(FIXED_TIMESTAMP)
    pdf.set_producer("avm.testkit")
    pdf.set_creator("avm.testkit (generated)")
    pdf.set_title(doc.title or doc.doc_type)
    pdf.set_subject(GENERATED_NOTE)
    pdf.set_auto_page_break(auto=True, margin=15)
    usable = pdf.epw if hasattr(pdf, "epw") else 190
    for sh in doc.sheets:
        pdf.add_page()
        for row in sh.rows:
            texts = [_latin1(text_of(c.value)) for c in row.cells]
            if row.kind in ("title",):
                pdf.set_font("Helvetica", style="B", size=12)
            elif row.kind in ("header", "subtotal", "group_header"):
                pdf.set_font("Helvetica", style="B", size=9)
            else:
                pdf.set_font("Helvetica", size=9)
            if len(texts) <= 1 or row.kind in ("title", "meta", "spacer"):
                pdf.cell(usable, 6, " ".join(t for t in texts if t), new_x="LMARGIN", new_y="NEXT")
                continue
            widths = sh.col_widths or [usable / len(texts)] * len(texts)
            for i, t in enumerate(texts):
                w = widths[i] if i < len(widths) else widths[-1]
                pdf.cell(w, 6, t, align="L" if i == 0 else "R")
            pdf.ln(6)
        pdf.set_font("Helvetica", size=7)
        pdf.cell(usable, 6, GENERATED_NOTE, new_x="LMARGIN", new_y="NEXT")
    data = bytes(pdf.output())
    atomic_write_bytes(path, data)


# ---------------------------------------------------------------- independent re-readers


@dataclass
class Grid:
    """A re-read file: ``sheets[name] -> rows of cell values``; PDFs as ``pages`` text."""

    format: str
    sheets: dict[str, list[list[Any]]] = field(default_factory=dict)
    merges: dict[str, list[str]] = field(default_factory=dict)
    pages: list[str] = field(default_factory=list)

    @property
    def first(self) -> list[list[Any]]:
        return next(iter(self.sheets.values()))

    def all_text(self) -> str:
        if self.format == "pdf":
            return "\n".join(self.pages)
        return "\n".join(" | ".join(_cell_str(v) for v in row) for rows in self.sheets.values() for row in rows)

    def cell(self, locator: str) -> Any:
        sheet, ref = _split_locator(locator, self)
        split = _split_cell_ref(ref)
        if split is None:
            raise ValueError(f"not a cell locator: {locator}")
        col = _col_index(split[0])
        r = int(split[1]) - 1
        rows = self.sheets.get(sheet, [])
        if r >= len(rows) or col >= len(rows[r]):
            return None
        return rows[r][col]

    def row(self, locator: str) -> list[Any]:
        sheet, ref = _split_locator(locator, self)
        r = int(ref.split(":")[0]) - 1
        rows = self.sheets.get(sheet, [])
        return _trim([None if v == "" else v for v in rows[r]]) if r < len(rows) else []


def _cell_str(v: Any) -> str:
    if isinstance(v, datetime):
        return v.date().isoformat()
    return "" if v is None else str(v)


def _split_locator(locator: str, grid: Grid) -> tuple[str, str]:
    if "!" in locator:
        sheet, ref = locator.rsplit("!", 1)
        return sheet, ref
    return next(iter(grid.sheets), ""), locator


def _split_cell_ref(ref: str) -> tuple[str, str] | None:
    """``"AB12"`` -> ``("AB", "12")``: upper-case ASCII column letters then ASCII row digits, nothing else."""
    k = 0
    while k < len(ref) and ref[k] in UPPER:
        k += 1
    letters, digits = ref[:k], ref[k:]
    return (letters, digits) if letters and digits and all(c in DIGITS for c in digits) else None


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def read_grid(path: Path) -> Grid:
    """Re-read a written file with an independent library."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(newline="") as f:
            rows = [list(r) for r in csv.reader(f)]
        return Grid("csv", sheets={"csv": rows})
    if suffix == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(path, data_only=True)
        g = Grid("xlsx")
        for ws in wb.worksheets:
            g.sheets[ws.title] = [list(r) for r in ws.iter_rows(values_only=True)]
            g.merges[ws.title] = sorted(str(r) for r in ws.merged_cells.ranges)
        return g
    if suffix == ".pdf":
        import pdfplumber

        with pdfplumber.open(path) as pdf:
            return Grid("pdf", pages=[p.extract_text() or "" for p in pdf.pages])
    raise ValueError(f"cannot read {path.name}")


def same_value(file_value: Any, raw: Any) -> bool:
    """Cell read back equals the evidence value (dates by ISO day, numbers to 1e-9)."""
    if isinstance(file_value, datetime):
        file_value = file_value.date().isoformat()
    if isinstance(file_value, date):
        file_value = file_value.isoformat()
    if file_value == "" and raw is None:
        return True
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            return abs(float(file_value) - float(raw)) <= 1e-9 * max(1.0, abs(float(raw)))
        except (TypeError, ValueError):
            return False
    if isinstance(raw, str) and isinstance(file_value, (int, float)) and not isinstance(file_value, bool):
        return text_of(file_value) == raw
    return file_value == raw


def number_after(text: str, label: str, chars: str = DIGITS + ",", end: str = "") -> str | None:
    """The run of ``chars`` right after the first ``label`` that is followed by at least one of them (and then by
    ``end`` when given): ``number_after(page, "Value: $")`` on ``"Value: $1,250 ..."`` is ``"1,250"``."""
    at = text.find(label)
    while at >= 0:
        i = j = at + len(label)
        while j < len(text) and text[j] in chars:
            j += 1
        if j > i and text.startswith(end, j):
            return text[i:j]
        at = text.find(label, at + 1)
    return None


__all__ = [
    "Evidence", "FIXED_TIMESTAMP", "GENERATED_NOTE", "Grid", "WriteResult", "atomic_write_bytes", "atomic_write_text",
    "number_after", "raw_of", "read_grid", "same_value", "squash", "text_of", "write_document",
]  # fmt: skip
