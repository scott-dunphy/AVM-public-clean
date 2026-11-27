"""In-memory workbook model: sheets of typed cells, anchors, named ranges, evaluation.

``layout.build`` fills a ``Book``; ``workbook.write`` renders it with
XlsxWriter.  Keeping the model separate lets tests inspect every formula and
recalculate the whole workbook in Python (``Book.evaluate``).

Cell kinds and the F style convention:

* ``input``  - value fed to the model (blue font); orange fill when ``override``.
* ``formula``- live formula (black font).
* ``static`` - static engine output, not live (grey italic).
* ``label`` / ``header`` / ``title`` / ``text`` - descriptive text (provenance text included).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from avm.reporting.formula import EXCEL_EPOCH, Env, Expr, FormulaError, Ref, Rng, date_serial

_NO_ENGINE = object()


@dataclass
class Cell:
    """One cell of the model."""

    kind: str  # input | formula | static | label | header | title | text
    value: Any = None  # constant (input/static/label) - number, str, bool, date, None
    expr: Expr | None = None  # formula
    fmt: str | None = None  # number-format key (see workbook.NUMBER_FORMATS)
    override: bool = False
    engine: Any = _NO_ENGINE  # engine value cached in a formula cell (C.10 field)
    comment: str | None = None  # Excel cell comment: what the field is, how it is calculated, what it feeds

    @property
    def has_engine(self) -> bool:
        return self.engine is not _NO_ENGINE


@dataclass
class Sheet:
    """A worksheet: sparse cells plus presentation hints."""

    name: str
    cells: dict[tuple[int, int], Cell] = field(default_factory=dict)
    col_widths: dict[int, float] = field(default_factory=dict)
    freeze: tuple[int, int] | None = None
    check_pass_ranges: list[tuple[int, int, int, int]] = field(default_factory=list)  # red fill when FALSE

    def put(self, row: int, col: int, cell: Cell) -> None:
        if (row, col) in self.cells:
            raise ValueError(f"{self.name}: cell ({row},{col}) written twice")
        self.cells[(row, col)] = cell

    @property
    def max_row(self) -> int:
        return max((r for r, _ in self.cells), default=0)


class Book(Env):
    """Ordered sheets, anchors (key -> cell) and named ranges (F contract)."""

    def __init__(self) -> None:
        self.sheets: dict[str, Sheet] = {}
        self.anchors: dict[str, tuple[str, int, int]] = {}
        self.names: dict[str, tuple[str, int, int, int, int]] = {}
        self._mode = "cached"
        self._memo: dict[tuple[str, int, int], Any] = {}
        self._stack: set[tuple[str, int, int]] = set()
        self._overrides: dict[tuple[str, int, int], Any] = {}

    # ---------------------------------------------------------------- construction

    def sheet(self, name: str) -> Sheet:
        if name not in self.sheets:
            self.sheets[name] = Sheet(name)
        return self.sheets[name]

    def anchor(self, key: str, sheet: str, row: int, col: int) -> Ref:
        if key in self.anchors:
            raise ValueError(f"anchor {key!r} defined twice")
        self.anchors[key] = (sheet, row, col)
        return Ref(key)

    def has(self, key: str) -> bool:
        return key in self.anchors

    def name(self, name: str, sheet: str, r0: int, c0: int, r1: int | None = None, c1: int | None = None) -> None:
        self.names[name] = (sheet, r0, c0, r0 if r1 is None else r1, c0 if c1 is None else c1)

    def cell_at(self, sheet: str, row: int, col: int) -> Cell | None:
        return self.sheets[sheet].cells.get((row, col))

    # ---------------------------------------------------------------- Env

    def resolve(self, key: str) -> tuple[str, int, int]:
        try:
            return self.anchors[key]
        except KeyError as e:
            raise FormulaError(f"#REF! unknown anchor {key!r}") from e

    def value(self, sheet: str, row: int, col: int) -> Any:
        loc = (sheet, row, col)
        if loc in self._overrides:
            return self._overrides[loc]
        if loc in self._memo:
            return self._memo[loc]
        cell = self.sheets[sheet].cells.get((row, col)) if sheet in self.sheets else None
        if cell is None:
            return None
        if cell.kind != "formula":
            v = cell.value
            if isinstance(v, (date, datetime)):
                v = date_serial(v)
            return v
        if self._mode == "cached" and cell.has_engine and cell.engine is not None:
            v = cell.engine
        else:
            if loc in self._stack:
                raise FormulaError(f"circular reference at {sheet}!{row},{col}")
            self._stack.add(loc)
            try:
                assert cell.expr is not None
                v = cell.expr.ev(self)
            except FormulaError as e:
                raise FormulaError(f"{sheet}!r{row + 1}c{col + 1}: {e}") from e
            finally:
                self._stack.discard(loc)
            if isinstance(v, list):
                raise FormulaError(f"{sheet}!r{row + 1}c{col + 1}: formula returns an array")
            if v is None:  # a formula that returns a blank cell shows 0 (Excel/LibreOffice)
                v = 0.0
        self._memo[loc] = v
        return v

    # ---------------------------------------------------------------- evaluation

    def evaluate(self, mode: str = "pure", overrides: dict[str, Any] | None = None) -> dict[tuple[str, int, int], Any]:
        """Value of every formula cell.

        ``mode="pure"`` recalculates everything from the inputs (what Excel or
        LibreOffice would compute); ``mode="cached"`` anchors cells that carry an
        engine value to that value (what the file shows before recalculation).
        ``overrides`` maps a named range or anchor key to a replacement input value.
        """
        # a loan schedule chains each row to the one before (begin = previous end): a 30-year monthly loan nests
        # about 360 cells deep, past the default limit of 1000 frames
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 20_000))
        self._mode, self._memo, self._stack = mode, {}, set()
        self._overrides = {}
        for k, v in (overrides or {}).items():
            if k in self.names:
                s, r, c, _, _ = self.names[k]
            else:
                s, r, c = self.resolve(k)
            self._overrides[(s, r, c)] = v
        out: dict[tuple[str, int, int], Any] = {}
        try:
            for s in self.sheets.values():
                for (r, c), cell in sorted(s.cells.items()):
                    if cell.kind == "formula":
                        out[(s.name, r, c)] = self.value(s.name, r, c)
        finally:
            self._mode, self._memo, self._overrides = "cached", {}, {}
        return out

    def named_values(self, values: dict[tuple[str, int, int], Any]) -> dict[str, Any]:
        """Named range -> value (scalar) or list (multi-cell), from an ``evaluate`` result."""
        out: dict[str, Any] = {}
        for name, (s, r0, c0, r1, c1) in self.names.items():
            cells = []
            for r in range(r0, r1 + 1):
                for c in range(c0, c1 + 1):
                    cell = self.sheets[s].cells.get((r, c))
                    if cell is None:
                        cells.append(None)
                    elif cell.kind == "formula":
                        cells.append(values[(s, r, c)])
                    else:
                        v = cell.value
                        cells.append(date_serial(v) if isinstance(v, (date, datetime)) else v)
            out[name] = cells[0] if len(cells) == 1 else cells
        return out

    def formula_text(self, sheet: str, row: int, col: int) -> str:
        cell = self.sheets[sheet].cells[(row, col)]
        assert cell.expr is not None
        return "=" + cell.expr.xl(self)


__all__ = ["Book", "Cell", "EXCEL_EPOCH", "Sheet", "date_serial", "Rng"]
