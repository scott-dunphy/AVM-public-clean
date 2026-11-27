"""Rent growth upload template: writer and code parser (docs/MARKET_RENT_PLAN.md 3.4; user decision 2026-11-25).

The template is our own workbook, parsed by code like ``ingest/loan_template`` and ``store/assumptions_xlsx``: it is
never sent to MetIQ.  Layout: ``Read me`` (A1 = marker, B1 = version) and ``Rent growth`` (row 1 is the exact column
header, data from row 2).  A CSV with the same header is accepted too; it has no marker.

Columns, in this order: ``property_type`` (a model property type), ``cbsa_code``, ``cbsa_name`` (informational, checked
against the geography reference: a mismatch is a warning), ``quarter`` (an Excel date; any date inside the quarter is
normalised to that quarter, and a date that is not the quarter's last day is a warning), ``rent_growth`` (decimal growth
for that quarter alone: 0.008 = 0.8%).

Every cell is checked strictly: a bad cell is an error and the whole file is refused, with one message per problem.
Warnings never block.  No regular expressions: dates are ``date`` / ``datetime`` cells or ISO text, enums are compared
exactly, and nothing is rescaled (a growth of 0.8 is refused, not read as 0.8%).
"""

from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.worksheet.datavalidation import DataValidation

from avm.contracts import PropertyType
from avm.contracts.checks import is_digits, is_quarter
from avm.contracts.periods import quarter_bounds, quarter_of
from avm.ingest.loan_template import limits_error
from avm.ingest.readers import MAX_XLSX_BYTES
from avm.reference.geo import Geo
from avm.reference.rent_index import (
    GEO_CBSA,
    REFUSE_ABS_GROWTH,
    UPLOAD_SOURCE,
    WARN_ABS_GROWTH,
    RentGrowthRow,
    RentIndexError,
)

MARKER = "avm.rent_growth_template"
VERSION = "v1"
SUPPORTED = ("v1",)
README = "Read me"
DATA = "Rent growth"
COLUMNS = ("property_type", "cbsa_code", "cbsa_name", "quarter", "rent_growth")
MAX_ERRORS = 50
PLAUSIBLE_YEARS = (1990, 2100)
_XLSX_MAGIC = b"PK"


@dataclass(frozen=True)
class ParsedUpload:
    rows: tuple[RentGrowthRow, ...]
    warnings: tuple[str, ...]
    file_format: str
    """``xlsx`` or ``csv``."""
    template_version: str | None


def _quarter_end_date(yyyyq: int) -> date:
    return quarter_bounds(yyyyq)[1]


def template_bytes(rows: Sequence[RentGrowthRow] = (), *, vintage: str | None = None) -> bytes:
    """The template, optionally prefilled with rows (for example an existing vintage, to edit and re-upload)."""
    wb = Workbook()
    rd = wb.active
    rd.title = README
    rd["A1"] = MARKER
    rd["B1"] = VERSION
    lines = [
        ["Rent growth template (quarterly, by property type x CBSA)"],
        ["Vintage", vintage or ""],
        [],
        ["How to use"],
        ["1. Sheet 'Rent growth': one row per property type x CBSA x quarter. Keep the column order."],
        ["2. property_type is one of the model's property types, lower case (office, multifamily, self_storage ...)."],
        ["3. cbsa_code is the 5-digit CBSA code (leading zeros kept, e.g. 01000)."],
        ["4. quarter is a date in the quarter. The quarter-end date is recommended (2026-03-31 for Q1 2026)."],
        ["5. rent_growth is the growth for that quarter ALONE, as a decimal. Shown as a percent: 0.8% is stored 0.008."],
        ["   Not annualised and not an index level. A quarter with no growth is 0."],
        ["6. Duplicates (same property type, CBSA and quarter) are refused. Blank rows are skipped."],
        ["7. Upload on the rent growth page. A dry run shows what would be saved before anything is written."],
    ]
    for line in lines:
        rd.append(line)
    rd["A1"].font = Font(bold=True)
    rd.column_dimensions["A"].width = 28

    ws = wb.create_sheet(DATA)
    ws.append(list(COLUMNS))
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in sorted((r for r in rows if r.geo_level == GEO_CBSA), key=lambda x: (x.property_type, x.geo_code, x.quarter)):
        ws.append([r.property_type, r.geo_code, r.cbsa_name or "", _quarter_end_date(r.quarter), r.rent_growth])
    n = max(ws.max_row, 2) + 500
    for i in range(2, n + 1):
        ws.cell(i, 2).number_format = "@"
        ws.cell(i, 4).number_format = "yyyy-mm-dd"
        ws.cell(i, 5).number_format = "0.000%"
    for letter, width in (("A", 18), ("B", 12), ("C", 30), ("D", 14), ("E", 14)):
        ws.column_dimensions[letter].width = width
    ws.freeze_panes = "A2"
    dv = DataValidation(type="list", formula1='"' + ",".join(p.value for p in PropertyType) + '"', allow_blank=True)
    dv.add(f"A2:A{n}")
    ws.add_data_validation(dv)
    dv2 = DataValidation(type="decimal", operator="between", formula1=str(-REFUSE_ABS_GROWTH),
                         formula2=str(REFUSE_ABS_GROWTH), allow_blank=True,
                         error="Enter the quarter's growth as a decimal, e.g. 0.008 for 0.8%.")
    dv2.add(f"E2:E{n}")
    ws.add_data_validation(dv2)
    wb.active = wb.sheetnames.index(DATA)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _cell(v: Any) -> Any:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _label(i: int, file_format: str, sheet: str = DATA) -> str:
    return f"row {i}" if file_format == "csv" else f"{sheet}!row {i}"


class _Collect:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def err(self, msg: str) -> None:
        self.errors.append(msg)


def _property_type(v: Any, where: str, c: _Collect) -> str | None:
    if v is None:
        c.err(f"{where}: property_type is blank")
        return None
    values = tuple(p.value for p in PropertyType)
    if not isinstance(v, str) or v not in values:
        c.err(f"{where}: property_type {v!r} is not one of {', '.join(values)}")
        return None
    return v


def _cbsa(v: Any, where: str, c: _Collect) -> str | None:
    if v is None:
        c.err(f"{where}: cbsa_code is blank")
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, int) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str) or not is_digits(v) or len(v) > 5:
        c.err(f"{where}: cbsa_code {v!r} is not a CBSA code (up to 5 digits)")
        return None
    return v.zfill(5)


def _quarter(v: Any, where: str, c: _Collect) -> int | None:
    if v is None:
        c.err(f"{where}: quarter is blank")
        return None
    if isinstance(v, datetime):
        d = v.date()
    elif isinstance(v, date):
        d = v
    elif isinstance(v, str):
        try:
            d = date.fromisoformat(v)
        except ValueError:
            c.err(f"{where}: quarter {v!r} is not a date; use an Excel date or 2026-03-31")
            return None
    else:
        c.err(f"{where}: quarter {v!r} is not a date; use an Excel date or 2026-03-31")
        return None
    if not PLAUSIBLE_YEARS[0] <= d.year <= PLAUSIBLE_YEARS[1]:
        # a bare number typed into a date cell is an Excel serial (20261 is 1955-06-21): refuse, do not normalise
        c.err(f"{where}: quarter {d.isoformat()} is outside {PLAUSIBLE_YEARS[0]} to {PLAUSIBLE_YEARS[1]}; enter a "
              "date such as 2026-03-31")
        return None
    yyyyq = quarter_of(d)
    if d != quarter_bounds(yyyyq)[1]:
        c.warnings.append(f"{where}: quarter {d.isoformat()} is read as {yyyyq // 10}Q{yyyyq % 10} "
                          "(quarter-end dates are recommended)")
    return yyyyq


def _growth(v: Any, where: str, c: _Collect) -> float | None:
    if v is None:
        c.err(f"{where}: rent_growth is blank (enter 0 for no growth)")
        return None
    if isinstance(v, str):  # CSV cells are text; a text number is read exactly, a text percent is not a number
        try:
            v = float(v)
        except ValueError:
            c.err(f"{where}: rent_growth {v!r} is not a number")
            return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        c.err(f"{where}: rent_growth {v!r} is not a number")
        return None
    g = float(v)
    if not math.isfinite(g):
        c.err(f"{where}: rent_growth {v!r} is not a finite number")
        return None
    if abs(g) > REFUSE_ABS_GROWTH:
        c.err(f"{where}: rent_growth {g:g} is larger than {REFUSE_ABS_GROWTH:g} in size; enter the quarter's "
              "growth as a decimal (0.8% is 0.008)")
        return None
    if abs(g) > WARN_ABS_GROWTH:
        c.warnings.append(f"{where}: rent_growth {g:g} is a large change for one quarter; check it is the quarter's "
                          "growth and not an annual rate")
    return g


def _rows_from_grid(grid: Sequence[tuple[int, Sequence[Any]]], header: Sequence[Any], file_format: str,
                    source: str, geo: Geo | None, c: _Collect) -> tuple[RentGrowthRow, ...]:
    names = [str(h).strip() if h is not None else "" for h in header]
    if tuple(names[: len(COLUMNS)]) != COLUMNS or any(names[len(COLUMNS):]):
        found = ", ".join(n for n in names if n) or "(none)"
        raise RentIndexError(f"the header must be {', '.join(COLUMNS)} in that order; found {found}")
    out: list[RentGrowthRow] = []
    seen: dict[tuple[str, str, int], int] = {}
    for i, raw in grid:
        vals = [_cell(v) for v in raw[: len(COLUMNS)]]
        vals += [None] * (len(COLUMNS) - len(vals))  # a short data row: its missing cells are listed as row errors
        if all(v is None for v in vals):
            continue
        where = _label(i, file_format)
        ptype = _property_type(vals[0], where, c)
        code = _cbsa(vals[1], where, c)
        name = vals[2] if isinstance(vals[2], str) else (None if vals[2] is None else str(vals[2]))
        yyyyq = _quarter(vals[3], where, c)
        g = _growth(vals[4], where, c)
        if None in (ptype, code, yyyyq, g):
            continue
        if geo is not None:
            row = geo.cbsa(code)
            if row is None:
                c.warnings.append(f"{where}: CBSA {code} is not in the geography reference")
            elif name is not None and name != row.title:
                c.warnings.append(f"{where}: cbsa_name {name!r} differs from the reference title {row.title!r} "
                                  f"for CBSA {code}")
        key = (ptype, code, yyyyq)
        if key in seen:
            c.err(f"{where}: same property type, CBSA and quarter as {_label(seen[key], file_format)}")
            continue
        seen[key] = i
        out.append(RentGrowthRow(property_type=ptype, geo_level=GEO_CBSA, geo_code=code, cbsa_name=name,
                                 quarter=yyyyq, rent_growth=g, source=source))
    return tuple(out)


def _finish(c: _Collect, rows: tuple[RentGrowthRow, ...], file_format: str, version: str | None) -> ParsedUpload:
    if c.errors:
        more = f" (and {len(c.errors) - MAX_ERRORS} more)" if len(c.errors) > MAX_ERRORS else ""
        raise RentIndexError(tuple(c.errors[:MAX_ERRORS]) + ((more.strip(),) if more else ()))
    if not rows:
        raise RentIndexError("the upload has no data rows")
    return ParsedUpload(rows=rows, warnings=tuple(c.warnings), file_format=file_format,
                        template_version=version)


def parse_upload(data: bytes, *, source: str = UPLOAD_SOURCE, geo: Geo | None = None) -> ParsedUpload:
    """Read an uploaded template (xlsx) or CSV.  Raises ``RentIndexError`` listing every bad cell; never guesses."""
    if not data:
        raise RentIndexError("no file content")
    if data[:2] == _XLSX_MAGIC:
        lim = limits_error(data)  # the byte and cell caps of the loan template, checked before the workbook loads
        if lim is not None:
            raise RentIndexError(lim)
        return _parse_xlsx(data, source, geo)
    if len(data) > MAX_XLSX_BYTES:
        raise RentIndexError(f"{len(data)} bytes is over the {MAX_XLSX_BYTES} byte limit (MAX_XLSX_BYTES)")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise RentIndexError("not an Excel workbook (.xlsx) and not UTF-8 CSV") from None
    grid = list(csv.reader(io.StringIO(text)))
    if not grid:
        raise RentIndexError("the file is empty")
    c = _Collect()
    rows = _rows_from_grid([(n, r) for n, r in enumerate(grid[1:], start=2)], grid[0], "csv", source, geo, c)
    return _finish(c, rows, "csv", None)


def _parse_xlsx(data: bytes, source: str, geo: Geo | None) -> ParsedUpload:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - reported to the caller as not a workbook
        raise RentIndexError(f"not an Excel workbook (.xlsx): {type(e).__name__}") from None
    try:
        if README not in wb.sheetnames or wb[README]["A1"].value != MARKER:
            raise RentIndexError("not a rent growth template (Read me!A1 is not the marker); download the template")
        version = str(wb[README]["B1"].value or "").strip()
        if version not in SUPPORTED:
            raise RentIndexError(f"template version {version or '(blank)'} is not supported; download the current "
                                 "template")
        if DATA not in wb.sheetnames:
            raise RentIndexError(f"the workbook has no {DATA!r} sheet (download the template first)")
        it = wb[DATA].iter_rows(values_only=True)
        header = next(it, ())
        grid = [(n, r) for n, r in enumerate(it, start=2)]
    finally:
        wb.close()
    c = _Collect()
    rows = _rows_from_grid(grid, header, "xlsx", source, geo, c)
    return _finish(c, rows, "xlsx", version)


def summary(rows: Sequence[RentGrowthRow]) -> dict[str, Any]:
    """Counts for a preview: rows, CBSAs, the quarter range and the rows per property type."""
    by_type: dict[str, int] = {}
    for r in rows:
        by_type[r.property_type] = by_type.get(r.property_type, 0) + 1
    qs = [r.quarter for r in rows]
    return {"rows": len(rows), "cbsas": len({r.geo_code for r in rows}), "by_property_type": dict(sorted(by_type.items())),
            "first_quarter": min(qs) if qs else None, "last_quarter": max(qs) if qs else None}


def import_upload(root, data: bytes, *, vintage: str, source: str, file_name: str | None, geo: Geo,
                  imported_at: datetime, dry_run: bool, editor: str | None = None,
                  reason: str | None = None) -> dict[str, Any]:
    """Parse an upload and, unless ``dry_run``, store it as ``vintage``.  The one path the CLI and the web share."""
    from avm.reference import rent_index as ri

    label = (source or "").strip()
    if not label:
        raise RentIndexError("the source label is blank (say where the series came from, e.g. CoStar)")
    if not is_quarter(vintage):
        raise RentIndexError(f"vintage {vintage!r} is not a quarter label such as 2026Q4")
    parsed = parse_upload(data, source=label, geo=geo)
    out: dict[str, Any] = {"vintage": vintage, "source": label, "file_format": parsed.file_format,
                           "template_version": parsed.template_version, "warnings": list(parsed.warnings),
                           "dry_run": dry_run, **summary(parsed.rows)}
    existing = ri.load_meta(root, vintage)
    out["already_on_file"] = existing is not None
    out["conflict"] = existing is not None and existing.sha256 != ri.canonical_sha(parsed.rows)
    if dry_run:
        out["saved"] = False
        return out
    meta = ri.store(root, vintage, parsed.rows, source=label, upload_name=file_name, upload_bytes=data,
                    imported_at=imported_at, editor=editor, reason=reason)
    out.update(saved=existing is None, sha256=meta.sha256, imported_at=meta.imported_at)
    return out


__all__ = ["COLUMNS", "MARKER", "ParsedUpload", "VERSION", "import_upload", "parse_upload", "summary", "template_bytes"]
