"""In-memory document model that defects mutate before the file is written.

A ``Document`` has ``Sheet``s (xlsx sheets, the single CSV table, or PDF
pages).  Each ``Row`` has ``Cell``s.  Defects tag the cells and rows they
touch with their defect id; the writer turns tags into file locators
(``Rent Roll!C7``, ``row 7 col 3``, ``page 2``) after every defect has run,
so later row insertions and column moves never leave stale locators.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from avm.reporting.formula import col_letter  # 0-based column index -> Excel letters (re-exported)

CellValue = str | int | float | bool | date | None


@dataclass
class Cell:
    value: CellValue = None
    tags: list[str] = field(default_factory=list)


@dataclass
class Row:
    cells: list[Cell]
    kind: str = "data"  # header | data | blank | spacer | total | title | meta | subtotal | group_header
    key: str | None = None  # suite_id, line code, or meta key
    tags: list[str] = field(default_factory=list)

    @classmethod
    def of(cls, values: list[CellValue], kind: str = "data", key: str | None = None) -> "Row":
        return cls([Cell(v) for v in values], kind=kind, key=key)

    def values(self) -> list[CellValue]:
        return [c.value for c in self.cells]


@dataclass
class Merge:
    """Merged range by row object identity (rows may move) and column indices."""

    top: Row
    left: int
    bottom: Row
    right: int
    tag: str | None = None


@dataclass
class Sheet:
    name: str
    rows: list[Row]
    columns: list[str | None] = field(default_factory=list)  # logical field per table column
    merges: list[Merge] = field(default_factory=list)
    col_widths: list[float] = field(default_factory=list)  # PDF layout only

    def index_of(self, row: Row) -> int:
        return next(i for i, r in enumerate(self.rows) if r is row)

    def header(self) -> Row:
        return next(r for r in self.rows if r.kind == "header")

    def header_index(self) -> int:
        return self.index_of(self.header())

    def data_rows(self) -> list[Row]:
        return [r for r in self.rows if r.kind == "data"]

    def col(self, logical: str) -> int | None:
        return self.columns.index(logical) if logical in self.columns else None

    def table_rows(self) -> list[Row]:
        """Rows that follow the column layout (everything from the header on, except title/meta rows)."""
        start = self.header_index()
        return [r for r in self.rows[start:] if r.kind not in ("title", "meta")] + [
            r for r in self.rows[:start] if r.kind == "group_header"
        ]

    def width(self) -> int:
        return len(self.columns)

    def insert_column(self, pos: int, logical: str | None, header: str, filler: list[CellValue]) -> None:
        """Insert a column into every table row; ``filler`` gives data-row values in data-row order."""
        it = iter(filler)
        for r in self.table_rows():
            if r.kind == "header":
                r.cells.insert(pos, Cell(header))
            elif r.kind == "data":
                r.cells.insert(pos, Cell(next(it, None)))
            elif len(r.cells) >= pos:
                r.cells.insert(pos, Cell(None))
        self.columns.insert(pos, logical)

    def remove_column(self, pos: int) -> None:
        for r in self.table_rows():
            if len(r.cells) > pos:
                del r.cells[pos]
        del self.columns[pos]

    def permute_columns(self, order: list[int]) -> None:
        """New column i = old column order[i]."""
        for r in self.table_rows():
            if len(r.cells) >= len(order):
                r.cells = [r.cells[j] for j in order] + r.cells[len(order):]
            elif r.cells:
                padded = r.cells + [Cell(None) for _ in range(len(order) - len(r.cells))]
                if any(c.value is not None for c in padded[1:]):
                    r.cells = [padded[j] for j in order]
        self.columns = [self.columns[j] for j in order]


@dataclass
class Document:
    doc_type: str  # rent_roll | operations | osar | appraisal
    format: str  # csv | xlsx | pdf
    sheets: list[Sheet]
    title: str = ""
    meta: dict[str, Any] = field(default_factory=dict)  # rendering context for defects (period keys, bases, ...)

    @property
    def sheet(self) -> Sheet:
        return self.sheets[0]


__all__ = ["Cell", "CellValue", "Document", "Merge", "Row", "Sheet", "col_letter"]
