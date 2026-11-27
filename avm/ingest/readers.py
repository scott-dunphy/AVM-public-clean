"""File readers: CSV / xlsx -> raw sheets of cell strings (A.3 step a).

A ``RawSheet`` keeps every cell as text (``None`` for empty) together with
its spreadsheet coordinates, so later stages can write cell locators
(``"Sheet1!D14"`` for xlsx, ``"D14"`` for CSV; rows are 1-based with the
header on its own row, as in Excel).
"""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

from avm.contracts import Manifest, PropertyYaml

MAX_XLSX_BYTES = 20 * 1024 * 1024
"""Largest workbook file read (bytes). Real rent rolls and operating statements are well under 1 MB."""

MAX_XLSX_CELLS = 1_000_000
"""Most cells read from one workbook, all sheets together (a cell is one ``iter_rows`` value, empty or not).

A small compressed file can expand to millions of cells; the reader stops at this count and refuses the file.
"""


class WorkbookLimitError(ValueError):
    """A workbook is larger than ``MAX_XLSX_BYTES`` or has more than ``MAX_XLSX_CELLS`` cells."""


@dataclass(frozen=True)
class RawSheet:
    """One sheet of a source file. ``rows[i]`` is spreadsheet row ``i + 1``."""

    name: str | None  # None for CSV
    rows: tuple[tuple[str | None, ...], ...]
    is_csv: bool = True
    state: str = "visible"  # xlsx sheet state: visible | hidden | veryHidden

    def cell_ref(self, row_no: int, col_idx: int) -> str:
        """A1 locator for 1-based ``row_no`` and 0-based ``col_idx``."""
        ref = f"{col_letter(col_idx)}{row_no}"
        return ref if self.is_csv or self.name is None else f"{self.name}!{ref}"

    def row_ref(self, row_no: int) -> str:
        """Row-level locator: ``"row n"`` (CSV) or ``"Sheet!row n"`` (xlsx)."""
        return f"row {row_no}" if self.is_csv or self.name is None else f"{self.name}!row {row_no}"


@dataclass(frozen=True)
class RawFile:
    """A read source file: its sheets plus hash and path."""

    path: Path
    sha256: str
    sheets: tuple[RawSheet, ...] = field(default_factory=tuple)

    @property
    def sheet_names(self) -> tuple[str, ...]:
        return tuple(s.name or "" for s in self.sheets)


def col_letter(idx: int) -> str:
    """0-based column index -> spreadsheet letters (0 -> A, 26 -> AA)."""
    out = ""
    n = idx + 1
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def col_index(letters: str) -> int:
    """Spreadsheet letters -> 0-based column index."""
    n = 0
    for ch in letters.strip().upper():
        if not "A" <= ch <= "Z":
            raise ValueError(f"bad column letter {letters!r}")
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def file_sha256(path: Path) -> str:
    """SHA-256 hex of a file's bytes."""
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def loans_csv_rows(path: Path | str) -> list[dict[str, str]]:
    """A batch ``loans.csv`` as ``csv.DictReader`` rows. Read as ``utf-8-sig``: Excel's "CSV UTF-8" adds a BOM, which
    would otherwise make the first header ``\ufeffloan_id``. Every loans.csv reader (cli, web, ingest) uses this."""
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def load_property_yaml(path: Path | str) -> PropertyYaml:
    """``properties/{loan}/property.yaml`` (C.3); an empty file validates as ``{}``.  Raises yaml.YAMLError or
    pydantic ValidationError; callers decide how a bad file is reported."""
    return PropertyYaml.model_validate(yaml.safe_load(Path(path).read_text()) or {})


def load_manifest_yaml(path: Path | str) -> Manifest:
    """A batch ``manifest.yaml`` (C.2); an empty file validates as ``{}``.  Raises like ``load_property_yaml``."""
    return Manifest.model_validate(yaml.safe_load(Path(path).read_text()) or {})


def _cell_text(v: object) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date().isoformat() if (v.hour, v.minute, v.second) == (0, 0, 0) else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v)
    return s if s.strip() != "" else None


def read_file(path: Path | str) -> RawFile:
    """Read a CSV or xlsx file into raw sheets (no interpretation)."""
    p = Path(path)
    sha = file_sha256(p)
    suffix = p.suffix.lower()
    if suffix in (".csv", ".txt"):
        with p.open(newline="", encoding="utf-8-sig") as f:
            rows = tuple(tuple(_cell_text(c) for c in r) for r in csv.reader(f))
        return RawFile(path=p, sha256=sha, sheets=(RawSheet(name=None, rows=rows, is_csv=True),))
    if suffix in (".xlsx", ".xlsm"):
        import openpyxl

        size = p.stat().st_size
        if size > MAX_XLSX_BYTES:
            raise WorkbookLimitError(f"{p.name}: {size} bytes is over the {MAX_XLSX_BYTES} byte limit (MAX_XLSX_BYTES)")
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        try:
            sheets = []
            cells = 0
            for ws in wb.worksheets:
                rows = []
                for r in ws.iter_rows(values_only=True):
                    cells += len(r)
                    if cells > MAX_XLSX_CELLS:  # stop as soon as the cap is passed; nothing more is materialised
                        raise WorkbookLimitError(
                            f"{p.name}: more than {MAX_XLSX_CELLS} cells (MAX_XLSX_CELLS); the workbook is refused"
                        )
                    rows.append(tuple(_cell_text(c) for c in r))
                sheets.append(RawSheet(name=ws.title, rows=tuple(rows), is_csv=False,
                                       state=str(getattr(ws, "sheet_state", None) or "visible")))
        finally:
            wb.close()
        return RawFile(path=p, sha256=sha, sheets=tuple(sheets))
    raise ValueError(f"unsupported file type {p.suffix!r} (csv or xlsx; PDFs go through extracts)")


__all__ = [
    "MAX_XLSX_BYTES",
    "MAX_XLSX_CELLS",
    "RawFile",
    "RawSheet",
    "WorkbookLimitError",
    "col_index",
    "col_letter",
    "file_sha256",
    "load_manifest_yaml",
    "load_property_yaml",
    "loans_csv_rows",
    "read_file",
]
