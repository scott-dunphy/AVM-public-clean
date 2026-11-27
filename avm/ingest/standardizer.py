"""``standardize(file, doc_type) -> StandardizedTable | NeedsMapping`` (A.3 b-c, E.1).

Only files in the canonical layout are read here: the files the prepare step writes from MetIQ's reads (and the
loan package import), whose header row carries the canonical column names (built-in identity mapping).  Any other
file is ``NeedsMapping`` (V-IN-03): it goes to MetIQ (2026-11-21, user: "all files go to MetIQ") by putting it in
``collateral/{loan_id}/`` and running ``avm prepare-loan``.  No column mapping, header alias table, row filter or
label pattern is applied in code, and no provider is called here.

Every canonical cell gets a ``ProvenanceRecord`` (cell locator, raw text,
file hash, mapping id/version).  Rows carry a compact row-level
``Provenance`` (source file, ``"row n"`` locator, mapping id/version), which
is what ``EngineInput`` echoes.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from avm.contracts import (
    ColumnSpec,
    DocType,
    ExtractedBy,
    Fingerprint,
    MappingProvenance,
    MappingSpec,
    MappingStatus,
    OperationsRow,
    Provenance,
    ProvenanceRecord,
    RentRollRow,
    Severity,
    SourceType,
    Transform,
    ValidationFlag,
)
from avm.contracts.text import is_numeric_text
from avm.ingest.aliases import CANONICAL_COLUMNS, DATE_FIELDS, NUMBER_FIELDS, REQUIRED_COLUMNS, normalize_header
from avm.ingest.readers import RawFile, RawSheet, read_file

HEADER_SCAN_ROWS = 30
EXCEL_SERIAL_MIN = 20000
"""Smallest Excel serial read as a date (1954-10-03): a 4-digit cell such as '2030' is a year, not a 1905 date."""
SYSTEM_ALIAS = "system-alias"
"""``proposed_by`` of the built-in identity mapping."""
TO_METIQ = ("not in the canonical layout: put the file in collateral/{loan}/ and run avm prepare-loan so MetIQ reads "
            "it (all files go to MetIQ)")


# ---------------------------------------------------------------- results


@dataclass(frozen=True)
class StandardizedTable:
    """Canonical rows of one source file plus provenance and standardization flags."""

    doc_type: DocType
    source_file: str
    file_sha256: str
    mapping: MappingSpec
    rows: tuple[Any, ...]  # RentRollRow | OperationsRow
    row_provs: tuple[Provenance, ...]
    provenance: tuple[ProvenanceRecord, ...] = ()
    flags: tuple[ValidationFlag, ...] = ()
    sheet_name: str | None = None
    header_row: int | None = None
    source_row_count: int = 0
    unmapped_labels: tuple[str, ...] = ()
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def is_identity(self) -> bool:
        return self.mapping.mapping_id.endswith(".identity") and self.mapping.mapping_id.startswith("system.")

    @property
    def parsed_row_count(self) -> int:
        return len(self.rows)


@dataclass(frozen=True)
class NeedsMapping:
    """Not a canonical-layout file (V-IN-03, status NEEDS_MAPPING): MetIQ must read it (prepare)."""

    doc_type: DocType
    source_file: str
    file_sha256: str
    headers: tuple[str, ...]
    sheet_name: str | None
    reason: str
    flags: tuple[ValidationFlag, ...] = ()


# ---------------------------------------------------------------- transforms


class TransformError(ValueError):
    pass


_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%Y/%m/%d", "%d-%b-%Y", "%d-%b-%y", "%b %d %Y", "%B %d %Y", "%Y-%m-%dT%H:%M:%S")


def parse_number(text: str) -> float:
    """``$1,234.50`` / ``(1,234)`` / ``12%`` -> float (``%`` divides by 100)."""
    s = text.strip().replace(",", "").replace("$", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    pct = s.endswith("%")
    if pct:
        s = s[:-1]
    if s in ("", "-", "."):
        raise TransformError(f"not a number: {text!r}")
    try:
        v = float(s)
    except ValueError as e:
        raise TransformError(f"not a number: {text!r}") from e
    if v != v or v in (float("inf"), float("-inf")):
        raise TransformError(f"not finite: {text!r}")
    v = -v if neg else v
    return v / 100.0 if pct else v


def parse_date(text: str, fmt: str | None = None) -> date:
    """Date from text: explicit ``fmt``, else ISO and common US formats, else an Excel serial."""
    s = text.strip()
    if fmt:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError as e:
            raise TransformError(f"date {text!r} does not match {fmt!r}") from e
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    whole, _, frac = s.partition(".")
    if (len(whole) == 5 and whole.isascii() and whole.isdigit() and set(frac) <= {"0"}
            and int(whole) >= EXCEL_SERIAL_MIN):  # Excel serial day number
        return date(1899, 12, 30) + timedelta(days=int(whole))
    raise TransformError(f"unparseable date {text!r}")


def _infer_transform(fname: str) -> Transform:
    if fname in NUMBER_FIELDS:
        return Transform.NUMBER
    if fname in DATE_FIELDS:
        return Transform.DATE
    return Transform.STRIP


def apply_transform(fname: str, raw: str | None, spec: ColumnSpec) -> Any:
    """Apply a closed-list transform (C.6) to one cell. ``None`` stays ``None``."""
    if spec.const is not None:
        return spec.const
    if raw is None or raw.strip() == "":
        return None
    t = spec.transform or _infer_transform(fname)
    if t is Transform.NUMBER:
        return parse_number(raw)
    if t is Transform.SCALE:
        return parse_number(raw) * (spec.scale if spec.scale is not None else 1.0)
    if t is Transform.PERCENT:
        s = raw.strip()
        return parse_number(s) if s.endswith("%") else parse_number(s) / 100.0
    if t is Transform.DATE:
        return parse_date(raw, spec.date_format)
    if t is Transform.UPPER:
        return raw.strip().upper()
    if t in (Transform.STRIP, Transform.CONST):
        return raw.strip()
    raise TransformError(f"transform {t} not allowed")  # pragma: no cover


# ---------------------------------------------------------------- built-in mappings


def identity_mapping(doc_type: DocType, headers: tuple[str, ...]) -> MappingSpec:
    """Built-in identity mapping for files with canonical headers (E.1)."""
    present = [h.strip() for h in headers if h and h.strip() in CANONICAL_COLUMNS[doc_type]]
    return MappingSpec(
        mapping_id=f"system.{doc_type.value}.identity",
        version=1,
        doc_type=doc_type,
        status=MappingStatus.APPROVED,
        fingerprint=Fingerprint(required_headers=REQUIRED_COLUMNS[doc_type]),
        columns={h: ColumnSpec(source=h) for h in present},
        vacant_markers=("VACANT", ""),
        provenance=MappingProvenance(proposed_by=SYSTEM_ALIAS, approved_by="system-identity"),
    )


# ---------------------------------------------------------------- locating the header row


def _find_canonical(raw: RawFile, doc_type: DocType) -> tuple[RawSheet, int] | None:
    """First row (top rows of each sheet) whose cells include every required canonical column name exactly."""
    need = set(REQUIRED_COLUMNS[doc_type])
    for sheet in raw.sheets:
        for i, row in enumerate(sheet.rows[:HEADER_SCAN_ROWS]):
            if need <= {h.strip() for h in row if h}:
                return sheet, i + 1
    return None


# ---------------------------------------------------------------- main entry


def standardize(
    file: Path | str,
    doc_type: DocType | str,
    *,
    source_file: str | None = None,
    data_root: Path | str | None = None,
    loan_id: str | None = None,
) -> StandardizedTable | NeedsMapping:
    """Standardize one canonical-layout file (see module doc).

    ``source_file`` (relative to the data root) is recorded in provenance;
    default: ``file`` relative to ``data_root`` when given, else the path as given.
    """
    dt = DocType(doc_type)
    path = Path(file)
    if source_file is None:
        if data_root is not None:
            try:
                source_file = path.resolve().relative_to(Path(data_root).resolve()).as_posix()
            except ValueError:
                source_file = path.as_posix()
        else:
            source_file = path.as_posix()
    raw = read_file(path)
    found = _find_canonical(raw, dt)
    if found is not None:
        sheet, hdr_row = found
        headers = tuple("" if h is None else h for h in sheet.rows[hdr_row - 1])
        return _apply_tabular(raw, sheet, hdr_row, identity_mapping(dt, headers), dt, source_file, loan_id)
    sheet = raw.sheets[0] if raw.sheets else None
    headers = tuple("" if h is None else h for h in (sheet.rows[0] if sheet and sheet.rows else ()))
    reason = TO_METIQ.format(loan=loan_id or "LOAN")
    flag = ValidationFlag(
        rule_code="V-IN-03", severity=Severity.FAIL, message=f"{dt.value}: {reason} (status NEEDS_MAPPING)",
        source_file=source_file, loan_id=loan_id,
    )
    return NeedsMapping(dt, source_file, raw.sha256, headers, sheet.name if sheet else None, reason, (flag,))


def _source_type(dt: DocType) -> SourceType:
    return {DocType.RENT_ROLL: SourceType.RENT_ROLL, DocType.OPERATIONS: SourceType.OPERATIONS, DocType.OSAR: SourceType.OSAR}[dt]


def _prov_base(spec: MappingSpec, dt: DocType, source_file: str) -> dict[str, Any]:
    ai = spec.provenance.proposed_by == "ai"
    out: dict[str, Any] = dict(source_type=_source_type(dt), source_file=source_file, mapping_id=spec.mapping_id,
                               mapping_version=spec.version)
    if ai:
        out.update(extracted_by=ExtractedBy.AI, ai_extracted=True, ai_run_id=spec.provenance.ai_run_id,
                   reviewed_by=spec.provenance.approved_by, reviewed_at=spec.provenance.approved_at)
    return out


def _flag(code: str, sev: Severity, msg: str, **kw: Any) -> ValidationFlag:
    return ValidationFlag(rule_code=code, severity=sev, message=msg, **kw)


def _apply_tabular(raw: RawFile, sheet: RawSheet, hdr_row: int, spec: MappingSpec, dt: DocType, source_file: str,
                   loan_id: str | None) -> StandardizedTable:
    headers = sheet.rows[hdr_row - 1]
    idx_by_norm: dict[str, int] = {}
    for i, h in enumerate(headers):
        n = normalize_header(h)
        if n and n not in idx_by_norm:
            idx_by_norm[n] = i
    flags: list[ValidationFlag] = []
    col_idx: dict[str, int | None] = {}
    for fname, cs in spec.columns.items():
        if fname not in CANONICAL_COLUMNS[dt]:
            flags.append(_flag("V-IN-02", Severity.FAIL, f"mapping {spec.mapping_id} maps unknown canonical field {fname!r}",
                               field=fname, source_file=source_file, loan_id=loan_id))
            continue
        col_idx[fname] = None if cs.source is None else idx_by_norm.get(normalize_header(cs.source), -1)
    missing = [f for f in REQUIRED_COLUMNS[dt] if f not in col_idx or col_idx[f] == -1]
    for fname in missing:
        src = spec.columns[fname].source if fname in spec.columns else None
        why = "unmapped" if fname not in spec.columns else f"source column {src!r} not in file"
        flags.append(_flag("V-IN-02", Severity.FAIL, f"{dt.value}: required canonical column {fname!r} {why}",
                           field=fname, source_file=source_file, loan_id=loan_id))
    # an optional column whose source header is not in this file is absent (-1 would read the row's last cell)
    col_idx = {f: (None if ci == -1 else ci) for f, ci in col_idx.items()}
    vacant = {m.strip().upper() for m in spec.vacant_markers}
    pbase = _prov_base(spec, dt, source_file)
    rows: list[Any] = []
    provs: list[Provenance] = []
    records: list[ProvenanceRecord] = []
    n_source = 0
    if missing:
        return StandardizedTable(dt, source_file, raw.sha256, spec, (), (), (), tuple(flags), sheet.name, hdr_row, 0)
    model = RentRollRow if dt is DocType.RENT_ROLL else OperationsRow
    for r_i in range(hdr_row, len(sheet.rows)):
        cells = sheet.rows[r_i]
        row_no = r_i + 1
        if not any(c is not None and c.strip() for c in cells):
            continue
        n_source += 1
        values: dict[str, Any] = {}
        cell_meta: dict[str, tuple[str | None, str | None]] = {}
        error: str | None = None
        err_field: str | None = None
        for fname, ci in col_idx.items():
            cs = spec.columns[fname]
            rawv = cells[ci] if ci is not None and ci < len(cells) else None
            if fname == "tenant_name" and dt is DocType.RENT_ROLL and rawv is not None and rawv.strip().upper() in vacant:
                values[fname] = "VACANT"
                cell_meta[fname] = (sheet.cell_ref(row_no, ci) if ci is not None else None, rawv)
                continue
            try:
                values[fname] = apply_transform(fname, rawv, cs)
            except TransformError as e:
                error, err_field = str(e), fname
                break
            cell_meta[fname] = (sheet.cell_ref(row_no, ci) if ci is not None else None, rawv)
        if error is None:
            try:
                row = model.model_validate(values)
            except ValidationError as e:
                err = e.errors()[0]
                err_field = str(err["loc"][0]) if err.get("loc") else None
                error = f"{err_field}: {err['msg']}"
        if error is not None:
            flags.append(_flag("V-IN-07", Severity.FAIL, f"{dt.value} {sheet.row_ref(row_no)}: {error}", field=err_field,
                               source_file=source_file, locator=sheet.row_ref(row_no), loan_id=loan_id))
            continue
        rows.append(row)
        provs.append(Provenance(**pbase, locator=sheet.row_ref(row_no)))
        key = _row_key(row, dt, row_no)
        for fname, (loc, rawv) in cell_meta.items():
            records.append(ProvenanceRecord(**pbase, file_sha256=raw.sha256, locator=loc or sheet.row_ref(row_no),
                                            raw_text=rawv, table=dt.value, row_key=key, column=fname,
                                            note=None if spec.columns[fname].source is None else f"source column {spec.columns[fname].source!r}"))
    return StandardizedTable(dt, source_file, raw.sha256, spec, tuple(rows), tuple(provs), tuple(records), tuple(flags),
                             sheet.name, hdr_row, n_source)


def _row_key(row: Any, dt: DocType, row_no: int) -> str:
    if dt is DocType.RENT_ROLL:
        return row.suite_id
    return f"{row.period_start}|{row.period_end}|{row.period_type.value}|{row.line_code.value}|{row_no}"


# ---------------------------------------------------------------- writing standardized/{loan_id}/

# Duplicate of avm.reporting.portfolio_csv.guard_text: ingest may not import reporting (A.2 boundary rule).
_FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _guard_cell(v: Any) -> Any:
    """Text starting with a spreadsheet formula trigger gets a leading apostrophe; numbers and numeric-looking text are untouched."""
    if isinstance(v, str) and v[:1] in _FORMULA_TRIGGERS and not is_numeric_text(v):
        return "'" + v
    return v


def write_standardized(table: StandardizedTable, out_dir: Path | str) -> Path:
    """Write ``{doc_type}.csv`` (canonical form) and append to ``provenance.jsonl`` (C.1, C.11)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    name = "operations" if table.doc_type is DocType.OSAR else table.doc_type.value
    cols = CANONICAL_COLUMNS[table.doc_type]
    path = out / f"{name}.csv"
    mode = "a" if table.doc_type is DocType.OSAR and path.exists() else "w"
    with path.open(mode, newline="") as f:
        w = csv.writer(f)
        if mode == "w":
            w.writerow(cols)
        for row in table.rows:
            d = row.model_dump(mode="json")
            w.writerow(["" if d.get(c) is None else _guard_cell(d[c]) for c in cols])
    with (out / "provenance.jsonl").open("a") as f:
        for rec in table.provenance:
            f.write(json.dumps(rec.model_dump(mode="json", exclude_none=True), sort_keys=True) + "\n")
    return path


__all__ = [
    "NeedsMapping",
    "StandardizedTable",
    "TransformError",
    "apply_transform",
    "identity_mapping",
    "parse_date",
    "parse_number",
    "standardize",
    "write_standardized",
]
