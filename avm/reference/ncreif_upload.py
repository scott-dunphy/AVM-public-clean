"""Manual upload and Excel export of the NCREIF series (``reference/ncreif/ncreif_series.csv``, C.7).

Used by the admin web app only (``avm.web.ncreif_series_api``); batch runs, the CLI and the engine never import this
module (``tests/web/test_ncreif_series_upload.py`` enforces it).

Not a document read: the rule that MetIQ reads and classifies every document and spreadsheet covers loan documents.
This file is licensed NCREIF reference data in a fixed column schema (the stored series, or the query-tool export the
README of the ncreif folder defines).  It is checked column by column against that schema and refused when it does
not match; nothing printed is interpreted (code review 2026-11-28; the user may route it through MetIQ instead).

* ``export_xlsx``: the stored rows as a workbook (sheet ``series`` with exactly the stored columns, sheet ``README``).
  A downloaded workbook uploads back with no changes.
* ``check_upload``: reads an ``.xlsx`` (sheet ``series``) or ``.csv`` in the stored format, or the NCREIF query-tool
  export format when a vintage is given, and reports per vintage what a save would do.  Writes nothing.
* ``save_upload``: checks again, then replaces only the vintages present in the file (other vintages are kept, as
  ``scripts/build_ncreif_series.py`` does), writes the CSV atomically, keeps the uploaded file with its sha256 under
  ``reference/ncreif/uploads/`` and clears the series cache.

The uploaded file is a fixed-format table, read by code.  It is licensed data: the export and the kept uploads are
git-ignored.  Nothing here changes the index maths or the series resolution.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from avm.contracts import NcreifRow
from avm.contracts.checks import is_quarter
from avm.reference._io import reference_dir
from avm.reference.ncreif import SERIES_RELPATH, clear_store_cache, validate_row
from avm.reference.ncreif_series_io import (
    COLUMNS,
    EXPORT_REQUIRED,
    OPTIONAL_MVI,
    merge_vintages,
    read_series,
    rows_from_export,
    short_error,
    sort_key,
    write_series,
)

SERIES_SHEET = "series"
README_SHEET = "README"
EXPORT_NAME = "ncreif_series_export.xlsx"
UPLOADS_RELDIR = Path("ncreif") / "uploads"
TEXT_COLUMNS = ("vintage", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage")
"""Stored as text: a number typed in one of these cells (a CBSA code, 2020) is read back as its digits."""
OPTIONAL_COLUMNS = ("mvi",)
VALUE_COLUMNS = ("income_return", "capital_return", "price_change", "total_return", "cap_rate", "prop_count", "mvi")
SAMPLE_ROWS = 50
"""Changed and removed rows listed in a check (the counts are always complete)."""

_SAVE_LOCK = threading.Lock()

COLUMN_NOTES: tuple[tuple[str, str], ...] = (
    ("vintage", "NCREIF release the row belongs to, as text YYYYQn (for example 2026Q3). An upload replaces every "
                "stored row of each vintage it contains and leaves other vintages unchanged."),
    ("yyyyq", "Quarter of the return, a five-digit whole number: year x 10 + quarter (20263 = third quarter 2026)."),
    ("property_type", "NPI property type, exact text: Residential, Industrial, Office, Retail, Hotel, Self Storage, "
                      "Seniors Housing, Other, or All Property (national all-property cut only)."),
    ("property_subtype", "Blank for a type-level row. Otherwise 'Type: Name', starting with the row's property type "
                         "(for example 'Office: Central Business District')."),
    ("geo_level", "One of: cbsa, division, region, national."),
    ("geo_code", "Text. cbsa: the NCREIF CBSAorDiv code; division: EN, ME, NE, SE, SW, WM, WN, WP; region: E, M, S, "
                 "W; national: US."),
    ("cbsa_vintage", "Census CBSA definitions of the row, as text: 2020 or 2010."),
    ("income_return", "Quarterly income return, as a decimal (0.0125 = 1.25%)."),
    ("capital_return", "Quarterly capital return, as a decimal."),
    ("price_change", "Quarterly price change (capital return before capital expenditure), as a decimal."),
    ("total_return", "Quarterly total return. Must equal income_return + capital_return (to 0.000001)."),
    ("cap_rate", "Annualised cap rate, as a decimal (quarterly NOI x 4 / market value)."),
    ("prop_count", "Number of properties in the cut that quarter (whole number, 0 or more)."),
    ("mvi", "NCREIF Market Value Index quarterly appreciation, as a decimal. Optional: leave blank when not available."),
)


class NcreifUploadError(Exception):
    """The upload cannot be read or saved.  ``errors`` is the full list of ``{row, message}``."""

    def __init__(self, errors: list[dict[str, Any]] | str, *, status: int = 422) -> None:
        self.errors = [{"row": None, "message": errors}] if isinstance(errors, str) else list(errors)
        self.status = status
        super().__init__("; ".join(e["message"] for e in self.errors[:3]))


@dataclass
class UploadCheck:
    """What a save would do.  ``rows`` are the parsed rows of the upload (empty when there are errors)."""

    report: dict[str, Any]
    rows: list[NcreifRow] = field(default_factory=list)
    stored: list[NcreifRow] = field(default_factory=list)


# ---------------------------------------------------------------- paths and stored state


def series_path(root: str | os.PathLike[str] | None = None) -> Path:
    return reference_dir(root) / SERIES_RELPATH


def uploads_dir(root: str | os.PathLike[str] | None = None) -> Path:
    return reference_dir(root) / UPLOADS_RELDIR


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stored_sha256(root: str | os.PathLike[str] | None = None) -> str | None:
    p = series_path(root)
    return _sha(p.read_bytes()) if p.exists() else None


def quarter_label(yyyyq: int) -> str:
    """``20263`` -> ``'2026Q3'``."""
    return f"{yyyyq // 10}Q{yyyyq % 10}"


def summarise(rows: Iterable[NcreifRow]) -> list[dict[str, Any]]:
    """Per vintage: row count, number of quarters, first and last quarter, number of cuts."""
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = by.setdefault(r.vintage, {"rows": 0, "q": set(), "cuts": set()})
        d["rows"] += 1
        d["q"].add(r.yyyyq)
        d["cuts"].add((r.property_type, r.property_subtype, r.geo_level, r.geo_code, r.cbsa_vintage))
    return [
        {"vintage": v, "rows": d["rows"], "quarters": len(d["q"]), "first_quarter": quarter_label(min(d["q"])),
         "last_quarter": quarter_label(max(d["q"])), "cuts": len(d["cuts"])}
        for v, d in sorted(by.items())
    ]  # fmt: skip


def vintages_on_file(root: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """The vintages in the stored series (for the page).  A file that cannot be read is reported, not raised."""
    p = series_path(root)
    out: dict[str, Any] = {"file": f"reference/{SERIES_RELPATH.as_posix()}", "exists": p.exists(), "rows": 0,
                           "vintages": [], "sha256": None, "error": None}
    if not p.exists():
        return out
    out["sha256"] = _sha(p.read_bytes())
    try:
        rows = read_series(p)
    except ValueError as e:
        out["error"] = str(e)
        return out
    out.update(rows=len(rows), vintages=summarise(rows))
    return out


# ---------------------------------------------------------------- Excel export


def export_xlsx(rows: Iterable[NcreifRow]) -> bytes:
    """Workbook with the rows on sheet ``series`` (stored columns, stored order) and a ``README`` sheet."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(SERIES_SHEET)
    ws.freeze_panes = "A2"
    for letter, width in zip("ABCDEFGHIJKLMN", (10, 8, 16, 34, 10, 10, 12, 20, 20, 20, 20, 20, 11, 20)):
        ws.column_dimensions[letter].width = width
    ws.append(COLUMNS)

    def exact(v: float | None):
        """A number cell holding the float at full precision.  openpyxl writes floats with 16 significant digits
        ('%.16g'), which is one digit short of a round trip; the cell's text is set to ``repr`` (17 where needed), so
        a downloaded value reads back as exactly the stored value."""
        if v is None:
            return None
        c = WriteOnlyCell(ws, value=v)
        c._value = repr(v)  # still a number cell (data type 'n'); only its text is more precise
        return c

    for r in rows:
        ws.append([
            r.vintage, r.yyyyq, r.property_type, r.property_subtype, r.geo_level.value, r.geo_code,
            r.cbsa_vintage.value, exact(r.income_return), exact(r.capital_return), exact(r.price_change),
            exact(r.total_return), exact(r.cap_rate), r.prop_count, exact(r.mvi),
        ])  # fmt: skip
    info = wb.create_sheet(README_SHEET)
    info.column_dimensions["A"].width = 20
    info.column_dimensions["B"].width = 120
    bold = Font(bold=True)

    def head(text: str):
        c = WriteOnlyCell(info, value=text)
        c.font = bold
        return c

    info.append([head("NCREIF series")])
    info.append(["Licensed NCREIF data. Do not share this workbook outside the licence, and do not commit it."])
    info.append([])
    info.append([head("How to use")])
    for line in (
        f"Edit the '{SERIES_SHEET}' sheet (keep its name and its header row) and upload the workbook on the "
        "Assumption library page, section 'NCREIF series'.",
        "'Check upload' shows the rows added, changed and removed for each vintage and every row that is refused. "
        "Nothing is saved until 'Save upload'.",
        "Saving replaces every stored row of each vintage in the file: a row you delete from a vintage is removed "
        "from the series. Vintages that are not in the file are kept as they are.",
        "To add a new release, put its rows in the sheet with the new vintage label (they can replace or sit beside "
        "the rows already there).",
        "One row per vintage, cut and quarter: the same vintage, property type, subtype, geography level, code, "
        "CBSA vintage and quarter may appear once only.",
        "A workbook holds up to 1,000,000 cells (about one full vintage). A .csv file with the same columns holds up "
        "to 20 MB (about two full vintages). Beyond that, upload one vintage per file.",
    ):
        info.append([line])
    info.append([])
    info.append([head("Column"), head("Meaning and format")])
    for name, note in COLUMN_NOTES:
        info.append([name, note])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- reading an upload


def _cell(v: Any) -> Any:
    return v.strip() if isinstance(v, str) else v


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and v.strip() == "")


def _read_xlsx(data: bytes, max_cells: int) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    import zipfile

    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (zipfile.BadZipFile, InvalidFileException, KeyError, ValueError, OSError):
        raise NcreifUploadError("the file is not a readable .xlsx workbook") from None
    try:
        if SERIES_SHEET in wb.sheetnames:
            ws = wb[SERIES_SHEET]
        elif len(wb.sheetnames) == 1:
            ws = wb[wb.sheetnames[0]]
        else:
            raise NcreifUploadError(f"the workbook has no sheet named '{SERIES_SHEET}'")
        header: list[str] = []
        rows: list[tuple[int, dict[str, Any]]] = []
        cells = 0
        for n, raw in enumerate(ws.iter_rows(values_only=True), start=1):
            cells += len(raw)
            if cells > max_cells:  # stop as soon as the cap is passed; nothing more is read
                raise NcreifUploadError(
                    f"the sheet has more than {max_cells:,} cells; upload one vintage per workbook, or a .csv file "
                    "(up to 20 MB)",
                    status=413,
                )
            if not header:
                if all(_blank(v) for v in raw):
                    continue
                header = ["" if _blank(v) else str(v).strip() for v in raw]
                while header and header[-1] == "":
                    header.pop()
                continue
            if all(_blank(v) for v in raw):
                continue
            extra = [v for v in raw[len(header):] if not _blank(v)]
            row = {h: _cell(v) for h, v in zip(header, raw) if h}
            for h in header[len(raw):]:
                row.setdefault(h, None)
            if extra:
                row[_EXTRA] = True
            rows.append((n, row))
    finally:
        wb.close()
    return header, rows


_EXTRA = "\x00extra"


def _read_csv(data: bytes) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NcreifUploadError("the .csv file is not UTF-8 text") from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    try:
        header = [(h or "").strip() for h in (reader.fieldnames or [])]
        rows: list[tuple[int, dict[str, Any]]] = []
        for raw in reader:
            if all(_blank(v) for k, v in raw.items() if k is not None) and None not in raw:
                continue
            row = {(k or "").strip(): _cell(v) for k, v in raw.items() if k is not None}
            if None in raw and any(not _blank(v) for v in raw[None]):
                row[_EXTRA] = True
            rows.append((reader.line_num, row))
    except csv.Error as e:
        raise NcreifUploadError(f"the .csv file cannot be read: {e}") from None
    return header, rows


def read_table(data: bytes, file_name: str | None, *, max_cells: int) -> tuple[str, list[str], list[tuple[int, dict]]]:
    """``(kind, header, [(spreadsheet row, {column: value})])`` from an ``.xlsx`` or ``.csv`` upload."""
    suffix = Path(file_name or "").suffix.lower()
    if suffix not in (".xlsx", ".csv"):
        raise NcreifUploadError("upload an .xlsx workbook (sheet 'series') or a .csv file")
    is_zip = data[:2] == b"PK"
    if suffix == ".xlsx":
        if not is_zip:
            raise NcreifUploadError("the file is named .xlsx but is not an Excel workbook")
        header, rows = _read_xlsx(data, max_cells)
    else:
        if is_zip:
            raise NcreifUploadError("the file is named .csv but is an Excel workbook; save it as .xlsx")
        header, rows = _read_csv(data)  # plain text: bounded by the caller's byte limit, not by the workbook cell cap
    if not header:
        raise NcreifUploadError("the file has no header row")
    dup = sorted({h for h in header if h and header.count(h) > 1})
    if dup:
        raise NcreifUploadError(f"column(s) appear twice in the header: {', '.join(dup)}")
    if not rows:
        raise NcreifUploadError("the file has no data rows")
    return suffix[1:], [h for h in header if h], rows


def _as_text(v: Any) -> Any:
    """A text column's cell: whole numbers become their digits (12060.0 -> '12060'); a fraction is left to fail."""
    if isinstance(v, bool):
        raise ValueError("a TRUE/FALSE cell is not a valid value")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return v


def _series_rows(header: list[str], raw: list[tuple[int, dict]]) -> tuple[list[tuple[int, NcreifRow]], list[dict]]:
    errors: list[dict[str, Any]] = []
    missing = [c for c in COLUMNS if c not in header and c not in OPTIONAL_COLUMNS]
    unknown = [h for h in header if h not in COLUMNS]
    if missing:
        errors.append({"row": 1, "message": f"missing column(s): {', '.join(missing)}"})
    if unknown:
        errors.append({"row": 1, "message": f"unknown column(s): {', '.join(unknown)} (expected: {', '.join(COLUMNS)})"})
    if errors:
        return [], errors
    out: list[tuple[int, NcreifRow]] = []
    for n, r in raw:
        try:
            if r.get(_EXTRA):
                raise ValueError("the row has values beyond the last header column")
            data = {k: (_as_text(v) if k in TEXT_COLUMNS else v) for k, v in r.items() if k != _EXTRA}
            for k in ("yyyyq", "prop_count"):
                if isinstance(data.get(k), bool):
                    raise ValueError(f"{k}: a TRUE/FALSE cell is not a number")
            row = NcreifRow.model_validate(data)
            validate_row(row)
            out.append((n, row))
        except ValueError as e:
            errors.append({"row": n, "message": short_error(e)})
    return out, errors


def _key(r: NcreifRow) -> tuple:
    return sort_key(r)


def parse_upload(data: bytes, file_name: str | None, vintage: str | None, *, max_cells: int
                 ) -> tuple[str, str, list[NcreifRow], list[dict[str, Any]], dict[tuple, int]]:
    """``(file kind, format, rows, errors, row number by key)``.  ``format`` is ``series`` or ``export``."""
    kind, header, raw = read_table(data, file_name, max_cells=max_cells)
    vintage = (vintage or "").strip() or None
    if vintage is not None and not is_quarter(vintage):
        raise NcreifUploadError("vintage must be a quarter label such as 2026Q3")
    if "NOI" in header and "vintage" not in header:  # NCREIF query-tool export (README of the ncreif folder)
        fmt = "export"
        if vintage is None:
            raise NcreifUploadError("this file is a NCREIF query-tool export: enter the vintage it belongs to "
                                    "(for example 2026Q3)")
        unknown = [h for h in header if h not in EXPORT_REQUIRED + OPTIONAL_MVI + ("NOI_G", "NOILag1_G")]
        if unknown:
            raise NcreifUploadError(f"unknown column(s) in the export: {', '.join(unknown)}")
        bad: list[dict[str, Any]] = []
        clean: list[tuple[int, dict[str, Any]]] = []
        for n, r in raw:
            try:
                if r.get(_EXTRA):
                    raise ValueError("the row has values beyond the last header column")
                clean.append((n, {k: ("" if v is None else _as_text(v) if k in TEXT_COLUMNS else v)
                                  for k, v in r.items()}))
            except ValueError as e:
                bad.append({"row": n, "message": str(e)})
        numbered, errs = rows_from_export(clean, vintage)
        errors = bad + [{"row": n if n is not None else 1, "message": m} for n, m in errs]
    else:
        fmt = "series"
        numbered, errors = _series_rows(header, raw)
        if vintage is not None:
            other = sorted({r.vintage for _, r in numbered if r.vintage != vintage})
            if other:
                errors.append({"row": None, "message": f"the file holds vintage(s) {', '.join(other)} but the vintage "
                                                       f"entered is {vintage}; clear the vintage box or fix the file"})
    seen: dict[tuple, int] = {}
    rows: list[NcreifRow] = []
    for n, r in numbered:
        if not 1 <= r.yyyyq % 10 <= 4 or not 1900 <= r.yyyyq // 10 <= 2200:  # both formats
            errors.append({"row": n, "message": f"yyyyq {r.yyyyq} is not a quarter (year x 10 + quarter, for "
                                                "example 20263)"})
            continue
        k = _key(r)
        if k in seen:
            errors.append({"row": n, "message": f"duplicate of row {seen[k]} (same vintage, cut and quarter)"})
            continue
        seen[k] = n
        rows.append(r)
    errors.sort(key=lambda e: (e["row"] is None, e["row"] or 0))
    return kind, fmt, rows, errors, seen


# ---------------------------------------------------------------- check and save


def _cut(r: NcreifRow) -> dict[str, Any]:
    return {"vintage": r.vintage, "yyyyq": r.yyyyq, "property_type": r.property_type,
            "property_subtype": r.property_subtype, "geo_level": r.geo_level.value, "geo_code": r.geo_code,
            "cbsa_vintage": r.cbsa_vintage.value}


def _same_at_16_digits(a: NcreifRow, b: NcreifRow) -> bool:
    """True when two rows differ only past the 16th significant digit of a number.

    Our own export writes every number in full (17 digits where needed) and reads back exactly.  A workbook re-saved
    by a tool that writes 16 significant digits (openpyxl, and so pandas) comes back one digit short, a difference of
    about 1 part in 10^16 that is the tool's rounding and not an edit.  Such a row is counted unchanged and the stored
    number is kept, so an untouched row never shows as a change and a save never rewrites it.
    """
    for c in VALUE_COLUMNS:
        x, y = getattr(a, c), getattr(b, c)
        if x == y:
            continue
        if not isinstance(x, float) or not isinstance(y, float) or float("%.16g" % x) != float("%.16g" % y):
            return False
    return True


def check_upload(root: str | os.PathLike[str] | None, data: bytes, file_name: str | None,
                 vintage: str | None = None, *, max_cells: int) -> UploadCheck:
    """Read the upload and compare it with the stored series.  Writes nothing."""
    path = series_path(root)
    before = path.read_bytes() if path.exists() else None
    try:
        stored = read_series(path)
    except ValueError as e:
        raise NcreifUploadError(f"the stored series cannot be read: {e}", status=409) from None
    kind, fmt, rows, errors, row_no = parse_upload(data, file_name, vintage, max_cells=max_cells)
    report: dict[str, Any] = {
        "saved": False, "file_kind": kind, "format": fmt, "upload_sha256": _sha(data),
        "stored_sha256": _sha(before) if before is not None else None, "stored_rows": len(stored),
        "rows": len(rows), "errors": errors, "error_count": len(errors),
    }
    if errors:
        report.update(can_save=False, vintages=[], added=0, changed=0, removed=0, unchanged=0, kept_rows=len(stored),
                      changed_sample=[], removed_sample=[])
        return UploadCheck(report, [], stored)
    uploaded = {r.vintage for r in rows}
    old = {_key(r): r for r in stored if r.vintage in uploaded}
    counts = {v: {"added": 0, "changed": 0, "removed": 0, "unchanged": 0} for v in uploaded}
    changed_sample: list[dict[str, Any]] = []
    new_keys = set()
    kept_as_stored: dict[tuple, NcreifRow] = {}
    for r in rows:
        k = _key(r)
        new_keys.add(k)
        was = old.get(k)
        if was is None:
            counts[r.vintage]["added"] += 1
        elif was == r or _same_at_16_digits(was, r):
            counts[r.vintage]["unchanged"] += 1
            kept_as_stored[k] = was
        else:
            counts[r.vintage]["changed"] += 1
            if len(changed_sample) < SAMPLE_ROWS:
                changes = {c: {"from": getattr(was, c), "to": getattr(r, c)} for c in VALUE_COLUMNS
                           if getattr(was, c) != getattr(r, c)}
                changed_sample.append({"row": row_no[k], **_cut(r), "changes": changes})
    removed_sample: list[dict[str, Any]] = []
    for k, was in old.items():
        if k not in new_keys:
            counts[was.vintage]["removed"] += 1
            if len(removed_sample) < SAMPLE_ROWS:
                removed_sample.append(_cut(was))
    on_file = {r.vintage for r in stored}
    vintages = [{**s, **counts[s["vintage"]], "new_vintage": s["vintage"] not in on_file} for s in summarise(rows)]
    total = {k: sum(c[k] for c in counts.values()) for k in ("added", "changed", "removed", "unchanged")}
    report.update(vintages=vintages, **total, kept_rows=sum(1 for r in stored if r.vintage not in uploaded),
                  changed_sample=changed_sample, removed_sample=removed_sample,
                  can_save=bool(total["added"] or total["changed"] or total["removed"]))
    return UploadCheck(report, [kept_as_stored.get(_key(r), r) for r in rows], stored)


def save_upload(root: str | os.PathLike[str] | None, data: bytes, file_name: str | None, vintage: str | None = None, *,
                editor: str, reason: str, now: datetime, max_cells: int,
                expected_sha256: str | None = None) -> dict[str, Any]:
    """Check again and save: only the vintages in the upload are replaced.  Returns the check report plus the save.

    Raises ``NcreifUploadError``: 422 with every row error, 409 when the stored series changed since the check
    (``expected_sha256``), 400 when nothing would change.
    """
    with _SAVE_LOCK:
        chk = check_upload(root, data, file_name, vintage, max_cells=max_cells)
        rep = chk.report
        if rep["errors"]:
            raise NcreifUploadError(rep["errors"], status=422)
        if expected_sha256 and expected_sha256 != rep["stored_sha256"]:
            raise NcreifUploadError("the stored series changed since this file was checked; check the upload again",
                                    status=409)
        if not rep["can_save"]:
            raise NcreifUploadError("nothing to save: every row equals the stored series", status=400)
        merged = merge_vintages(chk.stored, chk.rows)
        path = series_path(root)
        stamp = f"{now:%Y%m%dT%H%M%SZ}_{rep['upload_sha256'][:12]}"
        folder = uploads_dir(root)
        folder.mkdir(parents=True, exist_ok=True)
        kept = folder / f"{stamp}.{rep['file_kind']}"
        kept.write_bytes(data)  # kept before the series changes, so a saved series always has its source file
        try:
            written = write_series(path, merged)
        except ValueError as e:
            kept.unlink(missing_ok=True)
            raise NcreifUploadError(f"the merged series is not valid: {e}", status=422) from None
        clear_store_cache()  # series_for / default_store in this process; batch runs read the file fresh
        ref = reference_dir(root)
        meta = {
            "saved_at": now.isoformat(timespec="seconds"), "editor": editor, "reason": reason,
            "file_name": file_name, "file": kept.relative_to(ref.parent).as_posix(), "sha256": rep["upload_sha256"],
            "bytes": len(data), "format": rep["format"], "rows": rep["rows"], "vintages": rep["vintages"],
            "added": rep["added"], "changed": rep["changed"], "removed": rep["removed"], "unchanged": rep["unchanged"],
            "kept_rows": rep["kept_rows"], "series_rows_after": len(merged),
            "series_sha256_before": rep["stored_sha256"], "series_sha256_after": _sha(written),
        }
        (folder / f"{stamp}.meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        return {**rep, "saved": True, "kept_as": meta["file"], "series_rows": len(merged),
                "stored_sha256": meta["series_sha256_after"], "stored_rows": len(merged)}


__all__ = [
    "COLUMN_NOTES",
    "EXPORT_NAME",
    "NcreifUploadError",
    "README_SHEET",
    "SERIES_SHEET",
    "UploadCheck",
    "check_upload",
    "export_xlsx",
    "parse_upload",
    "read_table",
    "save_upload",
    "series_path",
    "stored_sha256",
    "summarise",
    "uploads_dir",
    "vintages_on_file",
]
