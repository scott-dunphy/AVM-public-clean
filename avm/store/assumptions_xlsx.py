"""Assumption library as an Excel template: download, edit in Excel, upload (2026-11-22, user).

* ``template_bytes(repo, revision)`` writes the library as of a revision (default the latest) to a workbook:
  ``Assumptions`` (the C.8 columns, one row per library cell, key columns stored as text), ``Fields`` (the field
  catalog: unit, direction, bounds) and ``Read me``.  The revision it was built from is stamped in ``Read me``.
* ``parse_upload(data)`` reads the ``Assumptions`` sheet back into ``AssumptionRow`` objects.  This is the app's own
  fixed template (the same columns as ``assumptions.csv``, imported by code the same way); it is not a loan
  document, so it is not sent to MetIQ.  Excel turns codes into numbers and dates into datetimes, so key cells are
  normalised before validation: a re-upload of an unchanged download changes nothing.
* ``diff_rows(repo, rows)`` previews an upload (new, changed, unchanged rows) without writing.  Writing goes through
  ``AssumptionRepo.import_rows``: one new library revision, a new version for each new or changed row, nothing ever
  overwritten, so every earlier value stays in the time series (``/api/assumptions/{cell}/history``).
"""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import ValidationError

from avm.contracts import AssumptionRow
from avm.contracts.enums import AssumptionUnit, PropertyType
from avm.ingest.readers import MAX_XLSX_CELLS
from avm.store.assumptions import CSV_COLUMNS, KEY_COLUMNS, VALUE_COLUMNS, AssumptionRepo, LibraryEditError, cell_key

SHEET = "Assumptions"
FIELDS_SHEET = "Fields"
README_SHEET = "Read me"
REVISION_LABEL = "Library revision"
TEXT_COLUMNS = ("property_type", "subtype", "cbsa_code", "state", "unit_type", "field", "unit", "source", "notes")
INT_COLUMNS = ("quality", "year_index", "source_quality")
NUM_COLUMNS = ("low", "base", "high")
MAX_ERRORS = 25


def _cell(row: AssumptionRow, col: str) -> Any:
    v = getattr(row, col)
    if v is None:
        return None
    if hasattr(v, "value"):
        return v.value
    if isinstance(v, date):
        return v.isoformat()
    return v


def template_bytes(repo: AssumptionRepo, revision: int | None = None) -> bytes:
    """The library as of ``revision`` (default latest) as an .xlsx template."""
    rev = revision if revision is not None else repo.latest_revision()
    rows = repo.rows_at(rev) if rev is not None else []
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append(list(CSV_COLUMNS))
    for c in ws[1]:
        c.font = Font(bold=True)
        if c.value in KEY_COLUMNS:
            c.fill = PatternFill("solid", fgColor="E8EEF4")
    for _, r in rows:
        ws.append([_cell(r, c) for c in CSV_COLUMNS])
    n = max(ws.max_row, 2) + 500  # room for new rows
    for j, col in enumerate(CSV_COLUMNS, start=1):
        letter = ws.cell(1, j).column_letter
        ws.column_dimensions[letter].width = max(10, min(40, len(col) + 4))
        if col in TEXT_COLUMNS or col == "as_of":
            for i in range(2, n + 1):  # text cells: Excel keeps "01234" and "2026-09-30" as typed
                ws.cell(i, j).number_format = "@"
    ws.freeze_panes = "A2"

    def lst(col: str, values: list[str], blank: bool = True) -> None:
        letter = ws.cell(1, CSV_COLUMNS.index(col) + 1).column_letter
        dv = DataValidation(type="list", formula1='"' + ",".join(values) + '"', allow_blank=blank)
        dv.add(f"{letter}2:{letter}{n}")
        ws.add_data_validation(dv)

    lst("property_type", [p.value for p in PropertyType])
    lst("unit", [u.value for u in AssumptionUnit], blank=False)
    for col in ("quality", "source_quality"):
        letter = ws.cell(1, CSV_COLUMNS.index(col) + 1).column_letter
        dv = DataValidation(type="whole", operator="between", formula1="1", formula2="5", allow_blank=True)
        dv.add(f"{letter}2:{letter}{n}")
        ws.add_data_validation(dv)

    fs = wb.create_sheet(FIELDS_SHEET)
    fs.append(["field", "unit", "direction", "applies_to", "per_unit_type", "required", "bounds_low", "bounds_high"])
    for c in fs[1]:
        c.font = Font(bold=True)
    cat = repo.catalog
    if cat is not None:
        for name in sorted(cat.fields):
            e = cat.fields[name]
            lo, hi = e.bounds if e.bounds else (None, None)
            fs.append([name, e.unit.value, e.direction.value, ", ".join(e.applies_to), e.per_unit_type, e.required,
                       lo, hi])
        letter = ws.cell(1, CSV_COLUMNS.index("field") + 1).column_letter
        dv = DataValidation(type="list", formula1=f"='{FIELDS_SHEET}'!$A$2:$A${len(cat.fields) + 1}", allow_blank=False)
        dv.add(f"{letter}2:{letter}{n}")
        ws.add_data_validation(dv)

    rd = wb.create_sheet(README_SHEET)
    for line in (
        ["Assumption library template"],
        [REVISION_LABEL, rev],
        ["Downloaded (UTC)", datetime.now(UTC).strftime("%Y-%m-%d %H:%M")],
        [],
        ["How to use"],
        ["1. Edit low / base / high / unit / source / as_of / source_quality / notes on the Assumptions sheet."],
        ["2. Shaded columns are the row's identity (property type, CBSA, field ...). Changing one makes a new row."],
        ["3. Add rows for new markets at the bottom. Leave property_type blank for a house default."],
        ["4. Rates are decimals (0.065 = 6.5%). as_of is a date, YYYY-MM-DD. source_quality is 1 (best) to 5."],
        ["5. Upload on the Assumption library page with your name and a reason. You see the changes before saving."],
        ["6. Saving adds a new library revision. Nothing is overwritten: every earlier value stays in the history."],
        ["7. Rows you delete from the sheet are not deleted from the library; they keep their latest value."],
    ):
        rd.append(line)
    rd["A1"].font = Font(bold=True, size=14)
    rd["A5"].font = Font(bold=True)
    rd.column_dimensions["A"].width = 22
    wb.move_sheet(README_SHEET, offset=-2)
    wb.active = wb.sheetnames.index(SHEET)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- upload


def _norm(col: str, v: Any) -> Any:
    """One cell as the C.8 CSV would hold it (Excel numbers and dates back to text where the key needs it)."""
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    if col == "as_of":
        if isinstance(v, datetime):
            return v.date().isoformat()
        if isinstance(v, date):
            return v.isoformat()
    if isinstance(v, bool):
        return v
    if isinstance(v, float) and v.is_integer() and col not in NUM_COLUMNS:
        v = int(v)
    if col == "cbsa_code" and isinstance(v, int):
        return f"{v:05d}"  # Excel drops a leading zero
    if col in TEXT_COLUMNS:
        return str(v)
    return v


def read_revision(data: bytes) -> int | None:
    """The library revision stamped in the template's ``Read me`` sheet (None when absent)."""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        return None
    if README_SHEET not in wb.sheetnames:
        return None
    for row in wb[README_SHEET].iter_rows(max_row=10, values_only=True):
        if row and row[0] == REVISION_LABEL and isinstance(row[1], (int, float)):
            return int(row[1])
    return None


def parse_upload(data: bytes) -> list[AssumptionRow]:
    """The ``Assumptions`` sheet as library rows; every bad row is listed in one ``LibraryEditError``."""
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise LibraryEditError(f"not an Excel workbook (.xlsx): {type(e).__name__}") from None
    if SHEET not in wb.sheetnames:
        raise LibraryEditError(f"the workbook has no {SHEET!r} sheet (download the template first)")
    it = wb[SHEET].iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(it, ())]
    missing = [c for c in ("field", "base", "unit", "source", "as_of", "source_quality") if c not in header]
    if missing:
        raise LibraryEditError(f"{SHEET} sheet: missing column(s) {', '.join(missing)}")
    unknown = [h for h in header if h and h not in CSV_COLUMNS]
    if unknown:
        raise LibraryEditError(f"{SHEET} sheet: unknown column(s) {', '.join(unknown)}")
    rows: list[AssumptionRow] = []
    errors: list[str] = []
    seen: dict[str, int] = {}
    cells = 0
    for i, raw in enumerate(it, start=2):
        cells += len(raw)  # a small compressed file can hold millions of empty cells: refuse, do not read on
        if cells > MAX_XLSX_CELLS:
            raise LibraryEditError(f"{SHEET} sheet: more than {MAX_XLSX_CELLS} cells (MAX_XLSX_CELLS)")
        rec = {h: _norm(h, v) for h, v in zip(header, raw) if h}
        if all(v is None for v in rec.values()):
            continue
        try:
            row = AssumptionRow.model_validate(rec)
        except ValidationError as e:
            errs = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'row'}: {x['msg']}" for x in e.errors()[:3])
            errors.append(f"row {i}: {errs}")
            continue
        k = cell_key(row)
        if k in seen:
            errors.append(f"row {i}: same row identity as row {seen[k]} ({row.field}, {row.property_type or 'house'}, "
                          f"{row.cbsa_code or 'no CBSA'})")
            continue
        seen[k] = i
        rows.append(row)
    if errors:
        more = f" (and {len(errors) - MAX_ERRORS} more)" if len(errors) > MAX_ERRORS else ""
        raise LibraryEditError("; ".join(errors[:MAX_ERRORS]) + more)
    if not rows:
        raise LibraryEditError(f"{SHEET} sheet has no rows")
    return rows


def _label(row: AssumptionRow) -> dict[str, Any]:
    return {c: _cell(row, c) for c in KEY_COLUMNS}


def edited_rows(repo: AssumptionRepo, rows: list[AssumptionRow], based_on: int | None
                ) -> tuple[list[AssumptionRow], list[dict[str, Any]], int]:
    """The rows edited in the sheet: those that differ from the revision the template was downloaded at.

    A row left as downloaded is not written, so a template from an older revision never puts back values changed
    in the library since (2026-11-22, code review).  A row edited in the sheet whose library value has also changed
    since the download is a conflict, returned for the person to resolve (download again).  Returns
    ``(rows to write, conflicts, rows left as downloaded)``.  Without a known revision every row counts as edited.
    """
    known = {r["revision"] for r in repo.revisions()}
    if based_on is None or based_on not in known:
        return rows, [], 0
    then = {cell_key(r): r for _, r in repo.rows_at(based_on)}
    now = {cell_key(r): r for _, r in repo.rows_at(None)}

    def same(a: AssumptionRow | None, b: AssumptionRow | None) -> bool:
        return a is not None and b is not None and all(_cell(a, c) == _cell(b, c) for c in VALUE_COLUMNS)

    out, conflicts, kept = [], [], 0
    for r in rows:
        k = cell_key(r)
        if same(r, then.get(k)):
            kept += 1
            continue
        lib_changed = (k in now and k not in then) or (k in then and not same(now.get(k), then[k]))
        if lib_changed and not same(r, now.get(k)):
            conflicts.append({**_label(r), "downloaded": {c: _cell(then[k], c) for c in VALUE_COLUMNS} if k in then
                              else None, "library_now": {c: _cell(now[k], c) for c in VALUE_COLUMNS},
                              "your_sheet": {c: _cell(r, c) for c in VALUE_COLUMNS}})
            continue
        out.append(r)
    return out, conflicts, kept


def diff_rows(repo: AssumptionRepo, rows: list[AssumptionRow]) -> dict[str, Any]:
    """What an upload would change: new rows, changed rows (old and new values), unchanged and untouched counts."""
    current = {cell_key(r): r for _, r in repo.rows_at(None)} if repo.latest_revision() is not None else {}
    new, changed, unchanged = [], [], 0
    for r in rows:
        k = cell_key(r)
        cur = current.get(k)
        if cur is None:
            new.append({**_label(r), **{c: _cell(r, c) for c in VALUE_COLUMNS}})
            continue
        diffs = {c: {"from": _cell(cur, c), "to": _cell(r, c)} for c in VALUE_COLUMNS if _cell(cur, c) != _cell(r, c)}
        if diffs:
            changed.append({**_label(r), "changes": diffs})
        else:
            unchanged += 1
    untouched = len(set(current) - {cell_key(r) for r in rows})
    return {"new": new, "changed": changed, "unchanged": unchanged, "not_in_upload": untouched}


__all__ = ["diff_rows", "parse_upload", "read_revision", "template_bytes"]
