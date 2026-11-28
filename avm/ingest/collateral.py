"""Prepare a loan's batch inputs from its uploaded collateral documents (``avm prepare-loan``).

Uploaded files live in ``collateral/{loan_id}/`` (``POST /api/loans/{loan_id}/documents``).  The engine reads
only the batch inputs, so this step turns the uploads into them:

* classify each file (appraisal / operating statement / rent roll / other): MetIQ reads its first two pages (no
  code classification; 2026-11-21), the answer stored by file sha256 so a file is classified once;
* appraisal PDF -> ``properties/{loan}/origination/appraisal.pdf`` + an AI extract (tie-out prompt), with marked
  placeholders for required fields the model could not find, approved automatically (``reviewed_by:
  automatic``, the same call as ``avm extract-approve LOAN --approver automatic``), so the V-AI-01 / V-APP-01
  gates hold and the audit trail says no person reviewed it;
* ``property.yaml`` from the extract when absent (never overwritten), with INVENTED origination placeholders;
* rent roll (PDF / xlsx / csv): read by the model (MetIQ); no code parse and no code-vs-model cross-check; written as
  the standard rent-roll CSV (suites, or unit-type aggregation for unit-kernel types) plus a VACANT row for NRA not
  covered by listed suites;
* operating statement (PDF / xlsx): AI transcription into the engine's line codes, trailing 12 months
  (``avm.ingest.ttm``); a workbook goes to MetIQ as one page per sheet (``statement_pages``: sheet name, then one
  ``R{n}: a | b | c`` line per row), so several tabs and several statements in one file are read together;
* the batch (``manifest.yaml`` when absent, the loan's ``loans.csv`` row);
* ``prepare/{loan}/report.json`` and ``prepare/{loan}/prepared_inputs.xlsx`` (human review).

Prefer warnings to blocking: a figure that does not tie is written and reported (code, message, document,
expected, extracted, difference).  Hard failures only: an unreadable file, schema-invalid model output, and a
file that would overwrite a hand edit (``PrepareRefused``).

Uploaded files and model output are untrusted data: every value is validated against a schema, numbers and quotes
are checked against the source, and no filesystem path is built from file content (file names come from the
upload validator's strict pattern; every output path is fixed by batch label and loan id).

Layering: ``avm.ingest`` may not import ``avm.cli``.  The provider (or a factory), the extract store and the
approval callable (``avm.cli.offline.approve_extract``) are passed in by the CLI / web wrapper
(``avm.cli.offline.prepare_loan_cmd``).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import string
import tempfile
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

import yaml

from typing import Protocol

from avm.contracts.enums import UNIT_KERNEL_TYPES
from avm.contracts.files import MAX_BATCH_LABEL_CHARS, UNNAMED_TENANT, is_batch_label
from avm.contracts.periods import add_months, years_between
from avm.contracts.text import alnum_only, squash
from avm.contracts.prepare import RentRollEntry, RentRollProposal, ScheduleProposal, StatementProposal, TieOutCheck
from avm.contracts import (
    RentBasis,
    RentSchedule,
    ScheduleLeaseEnd,
    ScheduleStep,
    library_subtype,
    LOAN_ID_PATTERN,
    AppraisalExtract,
    LineCode,
    Manifest,
    NoiBasis,
    OperationsRow,
    PeriodType,
    PropertyType,
    PropertyYaml,
    RentRollRow,
    Section,
    Severity,
)
from avm.ingest.ai_gate import extraction_gate
from avm.ingest.osar import section_of
from avm.ingest.readers import RawFile, file_sha256, load_manifest_yaml, load_property_yaml, loans_csv_rows, read_file
from avm.ingest.ttm import TTM as TtmResult
from avm.ingest.ttm import build as build_ttm
from avm.ingest.ttm import _start as _year_start
from avm.validation.ops_checks import DEDUCTION_CODES, NON_SUMMED, statement_arithmetic

APPROVER = "automatic"
INVENTED_LTV = 0.65
"""property.yaml ``origination.loan_amount`` placeholder = 65% of the appraised value (INVENTED; not in the documents)."""
SERVICER = "Uploaded documents"
NCREIF_VINTAGE = "2026Q3"
"""As the existing synthetic batches use."""

STATEMENT_TOL = 0.001
"""V-IN-20 warn threshold (0.1%): a statement subtotal that differs more is a warning."""
RR_TOL = 0.005
"""Rent roll vs its own totals: 0.5% (counts must match exactly)."""
CROSS_TOL = 0.02
"""Cross-document checks (rent roll vs statement): 2% (occupancy: 2 percentage points). Rent dollar checks are
measured against the statement's gross potential rent, so small components (loss to lease, vacancy) are not held
to 2% of themselves."""
RENT_GROWTH_ALLOWANCE = 0.03
"""Added to CROSS_TOL per year between the statement period's midpoint and the as-of date (the rent roll is taken
as current at the as-of date): rents are expected to move between the two documents. Capped at MAX_GAP_YEARS."""
MAX_GAP_YEARS = 3.0
"""The appraisal is taken as stated: its own arithmetic is never checked or warned on."""

RR_HEADER = ("suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_start", "lease_exp", "unit_type",
             "unit_count", "occupied_units", "market_rent", "capacity_kw", "recovery_type", "escalation_pct",
             "free_rent_months", "renewal_prob", "base_year", "pro_rata_share", "expense_stop_psf",
             "recoveries_annual")
OPS_HEADER = ("period_start", "period_end", "period_type", "line_code", "line_label", "section", "amount",
              "recoverable", "occupancy_pct")
LOANS_HEADER = ("loan_id", "property_name", "property_type", "servicer", "as_of", "current_balance", "maturity_date",
                "include")
BELOW_NOI = {LineCode.NCF, LineCode.TI, LineCode.LC, LineCode.CAPEX, LineCode.RESERVES}

PROPERTY_FIELDS = ("property_name", "address", "property_type_text", "unit_count")
"""Property facts the appraisal read also returns (``extra``); never part of the C.4 extract."""


@dataclass(frozen=True)
class DocPage:
    """One page of document text (PDF page, or a sheet rendered as text)."""

    page_no: int
    text: str
    head: str = ""
    """A label line already at the top of ``text`` (a spreadsheet sheet's ``Sheet: <name>``). It is not a row: the
    rent-roll chunking counts rows only, so a label never shifts a chunk boundary."""


def _rows_of(p: DocPage) -> list[str]:
    """The non-empty row lines of a page, without its head line."""
    body = p.text[len(p.head) + 1:] if p.head and p.text.startswith(p.head + "\n") else p.text
    return [ln for ln in body.splitlines() if ln.strip()]


def _page_with_rows(page_no: int, head: str, rows: list[str]) -> DocPage:
    return DocPage(page_no=page_no, text="\n".join(([head] if head else []) + rows), head=head)


class DocumentReader(Protocol):
    """AI reads the prepare step needs (``avm.cli.prepare_ai.AiReader``; tests pass a fake).  Returns JSON data only,
    validated again here.  A stored read for the same file sha is reused (one model read per file, V-AI-02)."""

    def appraisal(self, *, loan_id: str, pages, sha: str, rel_pdf: str,
                  force_reason: str | None, pdf: bytes | None = None) -> dict[str, Any]: ...

    def table(self, kind: str, *, loan_id: str, pages, sha: str, pdf: bytes | None = None,
              unit_property: bool = False) -> dict[str, Any]: ...

    def stored_tie_out(self, sha: str) -> list[dict]: ...

    def prior_reviewed(self, loan_id: str, kind: str) -> str | None: ...


class PrepareRefused(RuntimeError):
    """A hard failure: nothing was written."""


class PrepareError(ValueError):
    """Bad request (unknown batch label / loan id, no documents)."""


# ---------------------------------------------------------------- report records


@dataclass
class PrepWarning:
    code: str
    message: str
    document: str | None = None
    expected: float | str | None = None
    extracted: float | str | None = None
    difference: float | None = None


@dataclass
class TieCheck:
    document: str
    check: str
    stated: float | None
    recomputed: float | None
    tolerance: float
    by: str = "code"  # code | model
    period: str = ""
    note: str = ""
    ties: bool | None = None
    stated_label: str = ""
    recomputed_label: str = ""
    scale: float | None = None  # tolerance base; None = the stated figure

    def __post_init__(self) -> None:
        if self.ties is None and self.stated is not None and self.recomputed is not None:
            self.ties = _ties(self.stated, self.recomputed, self.tolerance, self.scale)

    @property
    def difference(self) -> float | None:
        if self.stated is None or self.recomputed is None:
            return None
        return self.stated - self.recomputed


def _ties(stated: float, recomputed: float, tol: float, scale: float | None = None) -> bool:
    if tol == 0:
        return abs(stated - recomputed) < 0.5
    base = abs(scale) if scale is not None else abs(stated)
    return abs(stated - recomputed) <= tol * max(base, 1.0) + 0.5


def _fmt_msg(x: float | None, check: str = "") -> str:
    """A figure for a warning message: a ratio check (occupancy) as a percentage, counts and money with thousands
    separators (a count of 1 is not a ratio, so the check name decides, never the size)."""
    if x is None:
        return "n/a"
    if check in RATIO_FIGURES or check == "occupancy":
        return f"{x:.1%}"
    return f"{x:,.0f}" if abs(x) >= 100 or float(x).is_integer() else f"{x:,.2f}"


@dataclass
class Placeholder:
    file: str
    field: str
    value: Any
    reason: str


@dataclass
class PrepareResult:
    loan_id: str
    batch: str
    as_of: str
    report_path: str
    workbook_path: str | None
    report: dict[str, Any]
    history: dict[str, Any] = field(default_factory=dict)
    """Every rent roll's snapshot and tenants, every dated statement period, the appraisal's figures
    (``avm.store.history.record_history`` writes them to the app store)."""

    @property
    def warnings(self) -> list[dict[str, Any]]:
        return self.report["warnings"]


# ---------------------------------------------------------------- small helpers


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _num(text: Any) -> float | None:
    if text is None:
        return None
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    t = str(text).strip().replace(",", "").replace("$", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()").strip()
    if t.endswith("%"):
        try:
            return float(t[:-1]) / 100.0
        except ValueError:
            return None
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return f"{v:.6f}".rstrip("0").rstrip(".")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


_LABEL_OK = frozenset(string.ascii_letters + string.digits + " ()/.&'-")


def clean_label(text: str) -> str:
    """CSV-safe line label: no commas, quotes or control characters, no leading formula character."""
    t = text.replace("&", " and ").replace(",", " ")
    s = squash("".join(c if c in _LABEL_OK else " " for c in t)).lstrip("=+-@ ")
    return s[:120] or "line"


def _text_cell(text: Any, limit: int = 120) -> str:
    s = "".join(" " if ord(c) < 32 else c for c in str(text or "")).strip()
    return s.lstrip("=+@\t\r")[:limit]


def _csv_bytes(header: tuple[str, ...], rows: list[dict[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([_fmt(r.get(k)) for k in header])
    return buf.getvalue().encode("utf-8")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------- classification

KINDS = ("appraisal", "operating_statement", "rent_roll", "other")
def pdf_pages(path: Path, max_pages: int = 60) -> tuple[DocPage, ...]:
    import pdfplumber

    try:
        with pdfplumber.open(path) as doc:
            return tuple(DocPage(page_no=i, text=(p.extract_text() or "")[:50000])
                         for i, p in enumerate(doc.pages[:max_pages], start=1))
    except Exception as e:  # noqa: BLE001 - any parser failure: the file is unreadable
        raise PrepareRefused(f"{path.name}: unreadable PDF ({type(e).__name__})") from None


CLASSIFY_PAGES = 2
CLASSIFY_PAGE_CHARS = 6000
"""Model classification reads a file's first two pages (2026-11-21, user: "Only have haiku read first two pages"): a
PDF's first two pages of text, a workbook's first two sheets (the ``statement_pages`` text, each cut to this many
characters after the last whole row that fits; every sheet name is listed)."""


def classify_inputs(files: list[Path], shas: dict[Path, str] | None = None) -> list[dict[str, Any]]:
    """``[{sha, name, sheet_names, pages}]`` for MetIQ classification: the first two pages of each PDF, xlsx or csv.
    Every file is sent: one whose text cannot be read (another file type, a scanned or broken PDF) goes with its name
    and no pages, and MetIQ decides from that (no code classification, 2026-11-21).  ``shas``: hashes already taken."""
    from avm.ingest.loan_template import is_marked_file

    out = []
    for p in files:
        if is_marked_file(p):  # our loan terms template is never a document (plan 4.1)
            continue
        ext = p.suffix.lower()
        sheet_names: list[str] = []
        pages: tuple[DocPage, ...] = ()
        try:
            if ext == ".pdf":
                pages = tuple(DocPage(page_no=x.page_no, text=x.text[:CLASSIFY_PAGE_CHARS])
                              for x in pdf_pages(p, CLASSIFY_PAGES))
            elif ext in (".xlsx", ".xlsm", ".csv"):
                raw = read_file(p)
                sheet_names = [s.name for s in raw.sheets if s.name is not None]
                pages = tuple(statement_pages(raw, CLASSIFY_PAGE_CHARS)[0][:CLASSIFY_PAGES])
        except Exception:  # noqa: BLE001 - unreadable text: MetIQ classifies it from its name
            pages = ()
        out.append({"sha": (shas or {}).get(p) or file_sha256(p), "name": p.name, "sheet_names": sheet_names,
                    "pages": pages})
    return out


def model_kinds(ai: Any, files: list[Path]) -> dict[str, dict[str, Any]]:
    """``{file name: stored classification}`` for every file, from MetIQ (``ai.classify_documents``).  Refused when
    the reader cannot classify or a file's classification failed (nothing is stored for it, so a rerun retries).

    Hash first (2026-11-21, user: "before it reads and parses the whole doc we hash the files and see if it was
    already processed"): every file is hashed, stored classifications are looked up by hash, and only the files not
    yet classified are opened and parsed for their first two pages."""
    from avm.ingest.loan_template import is_marked_file

    files = [f for f in files if not is_marked_file(f)]  # set aside: never sent to MetIQ (plan 4.1)
    fn = getattr(ai, "classify_documents", None)
    if fn is None and files:
        raise PrepareRefused("document classification needs MetIQ (ai enabled); files are never classified by code")
    shas = {f: file_sha256(f) for f in files}
    lookup = getattr(ai, "stored_classifications", None)
    known = lookup(sorted(set(shas.values()))) if lookup is not None and files else {}
    if known is None:
        raise PrepareRefused("document classification needs MetIQ (ai enabled); files are never classified by code")
    todo = [f for f in files if shas[f] not in known]
    got = dict(known)
    if todo:
        new = fn(classify_inputs(todo, shas))
        if new is None:
            raise PrepareRefused("document classification needs MetIQ (ai enabled); files are never classified by code")
        got.update(new)
    inputs = {f.name: shas[f] for f in files}
    missing = sorted(n for n, sha in inputs.items() if sha not in got)
    if missing:
        raise PrepareRefused(f"MetIQ could not classify {', '.join(missing)}; run prepare again to retry")
    return {n: got[sha] for n, sha in inputs.items()}


def loan_property_type(cls: dict[str, dict[str, Any]], kinds: dict[Path, tuple[str, str]]
                       ) -> tuple[PropertyType | None, str | None, str | None]:
    """``(type, subtype, file)``: the property type MetIQ read, from the appraisal first, then the rent roll, the
    operating statement, any other file (first by name)."""
    order = {"appraisal": 0, "rent_roll": 1, "operating_statement": 2}
    for p in sorted(kinds, key=lambda p: (order.get(kinds[p][0], 3), p.name)):
        c = cls.get(p.name) or {}
        if c.get("property_type"):
            pt = PropertyType(c["property_type"])
            try:  # the library's subtype of that type; a former (NCREIF-style) label is translated
                sub = library_subtype(pt, c.get("property_subtype"))
            except ValueError:
                sub = None
            return pt, sub, p.name
    return None, None, None


def _norm_label(s: str) -> str:
    return " ".join(str(s or "").casefold().split())


def fill_period_dates(prop: StatementProposal, periods: list[dict[str, Any]]) -> tuple[StatementProposal, list[str]]:
    """End dates, lengths and basis from the classification for what the statement read left blank (``end_date``
    None, ``months`` outside 1..12, basis "unknown"), each filled on its own.  Columns are matched by position when
    both list the same labels in the same order, else by a label that appears once in each (a repeated header such as
    "Actual" is never matched by label alone).  2026-11-21: no code dates or labels a column."""
    labels = [_norm_label(p.label) for p in prop.periods]
    theirs = [_norm_label(q.get("label", "")) for q in periods or []]
    if labels and labels == theirs:
        match = {k: periods[k] for k in range(len(labels))}
    else:
        once = {lab: q for lab, q in zip(theirs, periods or []) if theirs.count(lab) == 1}
        match = {k: once[lab] for k, lab in enumerate(labels) if labels.count(lab) == 1 and lab in once}
    filled: list[str] = []
    new = []
    for k, per in enumerate(prop.periods):
        q = match.get(k)
        upd: dict[str, Any] = {}
        if q is not None:
            if per.end_date is None and q.get("end_date"):
                upd["end_date"] = date.fromisoformat(str(q["end_date"]))
            if not (per.months and 1 <= per.months <= 12) and q.get("months"):
                upd["months"] = int(q["months"])
            if per.basis == "unknown" and q.get("basis") not in (None, "", "unknown"):
                upd["basis"] = q["basis"]
        if upd:
            filled.append(f"{per.label}: " + ", ".join(f"{k2} {v.isoformat() if hasattr(v, 'isoformat') else v}"
                                                        for k2, v in upd.items()))
            per = per.model_copy(update=upd)
        new.append(per)
    if not filled:
        return prop, []
    return prop.model_copy(update={"periods": tuple(new)}), filled


# ---------------------------------------------------------------- rent roll read (MetIQ)


@dataclass
class ParsedRentRoll:
    """MetIQ's rent-roll read as the prepare step uses it (no code parse: MetIQ reads every document)."""

    entries: list[RentRollEntry]
    stated: dict[str, float]
    source: str  # ai
    sheet: str | None
    model_tie_out: tuple[TieOutCheck, ...] = ()
    ai_run_id: str | None = None
    dropped: dict[str, str] = field(default_factory=dict)
    non_revenue: float = 0.0  # units set aside (not in entries); the printed totals include them


RR_PAGE_CHARS = 400_000
"""Page-text cap for one rent-roll sheet; a longer sheet is cut at a row boundary and warned (RR-SHEET-TRUNCATED)."""
RR_MAX_ROWS = 2500
"""Sheet rows (counted from the top of the sheet) sent for one rent-roll sheet; the rest is cut and warned."""


def rent_roll_pages(raw: RawFile, max_rows: int = RR_MAX_ROWS) -> tuple[DocPage, ...]:
    """Page text for the AI-assisted path (see :func:`rent_roll_pages_cut`)."""
    return rent_roll_pages_cut(raw, max_rows)[0]


def rent_roll_pages_cut(raw: RawFile, max_rows: int = RR_MAX_ROWS,
                        max_chars: int = RR_PAGE_CHARS) -> tuple[tuple[DocPage, ...], list["SheetCut"]]:
    """Page text for the AI-assisted path: one page per sheet, in workbook order (every sheet, so page numbers are the
    sheet positions), each headed ``Sheet: <name>`` (``(hidden)`` for a hidden sheet), then one ``R{n}: cell | cell``
    line per non-empty row. A sheet past ``max_rows`` rows or ``max_chars`` characters is cut after the last whole row
    that fits, and reported (RR-SHEET-TRUNCATED): never cut silently."""
    pages: list[DocPage] = []
    cuts: list[SheetCut] = []
    for k, sh in enumerate(raw.sheets, start=1):
        name = sh.name if sh.name is not None else "csv"
        head = f"Sheet: {name}" + ("" if sh.state == "visible" else " (hidden)")
        nonempty = [(i, r) for i, r in enumerate(sh.rows, start=1) if any(r)]
        kept: list[str] = []
        size, cut_at = len(head), None
        for j, (i, r) in enumerate(nonempty):
            if i > max_rows:
                cut_at = j
                break
            line = f"R{i}: " + " | ".join(c or "" for c in r)
            if size + 1 + len(line) > max_chars:
                cut_at = j
                break
            kept.append(line)
            size += 1 + len(line)
        if cut_at is not None:
            cuts.append(SheetCut(name, k, nonempty[cut_at - 1][0] if cut_at else 0, len(nonempty) - cut_at))
        pages.append(_page_with_rows(k, head, kept))
    return tuple(pages), cuts


STATEMENT_PAGE_CHARS = 200_000
"""Page-text cap for one statement sheet; a longer sheet is cut at a row boundary and warned (OPS-SHEET-TRUNCATED)."""
STATEMENT_PROMPT = "extract_statement.v12"
"""Prompt version behind a workbook statement's store key (``_stmt_key``; kept in step with
avm.ai.prompts.TEMPLATE_FOR_TASK by a test)."""
STATEMENT_PROMPT_UNITS = "extract_statement.v11"
"""The same for an apartment, self-storage or seniors property (``TEMPLATE_FOR_TASK["operating_statement_units"]``)."""


@dataclass(frozen=True)
class SheetCut:
    """A statement sheet whose page text hit ``STATEMENT_PAGE_CHARS``."""

    sheet: str
    page_no: int
    last_row: int  # last spreadsheet row sent
    rows_left_out: int


def statement_pages(raw: RawFile, max_chars: int | None = None) -> tuple[tuple[DocPage, ...], list[SheetCut]]:
    """Page text of a spreadsheet statement for MetIQ: one page per sheet, in workbook order (every sheet, so page
    numbers are the sheet positions), each ``Sheet: <name>`` (``(hidden)`` for a hidden sheet) then one
    ``R{n}: cell | cell`` line per non-empty row, inner empty cells kept so each amount stays in its column (trailing
    ones dropped). A sheet over ``max_chars`` is cut after the last whole row that fits and reported."""
    max_chars = STATEMENT_PAGE_CHARS if max_chars is None else max_chars
    pages: list[DocPage] = []
    cuts: list[SheetCut] = []
    for k, sh in enumerate(raw.sheets, start=1):
        name = sh.name if sh.name is not None else "csv"
        head = f"Sheet: {name}" + ("" if sh.state == "visible" else " (hidden)")
        out, size = [head], len(head)
        rows = [(i, r) for i, r in enumerate(sh.rows, start=1) if any(c for c in r)]
        for j, (i, r) in enumerate(rows):
            cells = list(r)
            while cells and not cells[-1]:
                cells.pop()
            line = f"R{i}: " + " | ".join(c or "" for c in cells)
            if size + 1 + len(line) > max_chars:
                cuts.append(SheetCut(name, k, rows[j - 1][0] if j else 0, len(rows) - j))
                break
            out.append(line)
            size += 1 + len(line)
        pages.append(DocPage(page_no=k, text="\n".join(out)))
    return tuple(pages), cuts


def _stmt_key(sha: str, *, pdf: bool = False, units: bool = False) -> str:
    """Store key of a statement read: the prompt version is in it, so a statement read under an earlier prompt is
    read again on its next prepare (2026-11-21, code review: a PDF kept its file sha, so the v9/v10 coding fix never
    reached a PDF statement already read).  A unit property's statement is read under its own prompt version."""
    prompt = STATEMENT_PROMPT_UNITS if units else STATEMENT_PROMPT
    return hashlib.sha256(f"{sha}:statement-{'pdf' if pdf else 'sheets'}:{prompt}".encode()).hexdigest()


SUBTOTAL_CODES = (LineCode.EGI.value, LineCode.TOTAL_OPEX.value, LineCode.NOI.value)


def repeated_subtotals(prop: StatementProposal) -> list[tuple[str, str, list[int]]]:
    """``(period label, code, pages)`` where a subtotal (EGI, total opex, NOI) has an amount for one period on more
    than one page: two tabs (or pages) read into the same period, so their lines would be added together."""
    out = []
    for k, per in enumerate(prop.periods):
        for code in SUBTOTAL_CODES:
            pages = sorted({ln.page for ln in prop.lines if ln.line_code == code and ln.amounts[k] is not None})
            if len(pages) > 1:
                out.append((per.label, code, pages))
    return out


# ---------------------------------------------------------------- rent roll -> CSV rows and checks


@dataclass
class RentRollFigures:
    unit_count: int
    total_sf: float
    occupied_count: int
    occupied_sf: float
    inplace_monthly: float
    inplace_annual: float
    market_monthly: float
    loss_to_lease_monthly: float
    vacancy_at_market_monthly: float
    other_charges_monthly: float = 0.0


def _type_key(name: str | None) -> str:
    t = squash(name).casefold()
    try:
        f = float(t)
        return f"{f:g}"
    except ValueError:
        return t


MIX_SUMS = ("unit_count", "occupied_units", "non_revenue_units", "area_sf", "rent_monthly", "other_charges_monthly",
            "market_rent_monthly", "vacant_market_rent_monthly")


def _count_gap(tally: list[tuple[str, float, float]]) -> bool:
    return any(abs(a - b) >= 0.5 for c, a, b in tally if c in ("page_tally_units", "page_tally_occupied"))


def page_tally_checks(tallies: list[dict[str, Any]], groups: list[dict[str, Any]]) -> list[tuple[str, float, float]]:
    """``(check, pages added up, unit-type groups)`` for units, occupied units and rent: MetIQ counts each page on its
    own, the program adds the pages and compares them with MetIQ's groups (Fable review, 2026-11-20), so a unit missed
    or counted twice in the grouping shows. Empty when the read gave no tallies."""
    if not tallies:
        return []
    def tot(rows: list[dict[str, Any]], f: str) -> float | None:
        vals = [_num(str(r.get(f) if r.get(f) is not None else "")) for r in rows]
        vals = [v for v in vals if v is not None]
        return sum(vals) if vals else None
    out = []
    for check, tf, gf in (("page_tally_units", "units", "unit_count"), ("page_tally_occupied", "occupied", "occupied_units"),
                          ("page_tally_rent_monthly", "rent_monthly", "rent_monthly")):
        a, b = tot(tallies, tf), tot(groups, gf)
        if a is not None and b is not None:
            out.append((check, a, b))
    return out


def merge_same_types(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Unit-mix TOTAL rows (before division) with one type written two ways ("3" and "3.0", 2026-11-20 gpt-6.1-sol on
    R10) become one group; their totals add."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        k = _type_key(str(r.get("suite_id") or r.get("unit_type") or ""))
        if k not in out:
            out[k] = dict(r)
            continue
        a = out[k]
        for f in MIX_SUMS:
            x, y = _num(str(a.get(f) or "")), _num(str(r.get(f) or ""))
            if x is not None or y is not None:
                a[f] = str((x or 0.0) + (y or 0.0))
        if (_num(str(a.get("occupied_units") or "")) or 0) > 0:
            a["status"] = "occupied"
    return list(out.values())


def expiries_from_terms(rows: list[RentRollEntry], warnings: list[PrepWarning] | None = None,
                        rr_file: str | None = None) -> list[RentRollEntry]:
    """A lease the roll prints as a commencement date and a term, with no expiration date (2026-11-24,
    docs/RENT_ROLL_EDGE_CASES.md H1: "EyeMart 5/1/26 ... 10 Years"): its expiry is the start plus the printed term, less
    a day.  Arithmetic on MetIQ's read (``lease_term_months``, extract_rent_roll.v8): without it the blank expiry
    made a new 10-year lease month-to-month.  One warning lists the suites."""
    out, done = [], []
    for e in rows:
        term = e.lease_term_months
        if (e.status == "occupied" and e.lease_exp is None and e.lease_start is not None and term
                and round(term) >= 1 and not e.unit_count):
            n = int(round(term))  # a fractional term ("5.2 yrs" = 62.4 months) to the nearest month (code review)
            ann = add_months(e.lease_start, n)
            # the day before the anniversary; an anniversary clamped to a shorter month's end (start on the 29th-31st)
            # is itself the last day (code review 2026-11-24)
            exp = ann if ann.day < e.lease_start.day else ann - timedelta(days=1)
            done.append(f"{e.suite_id} {e.lease_start} + {n} months = {exp}"
                        + (f" (term read {term:g}, rounded)" if n != term else ""))
            e = e.model_copy(update={"lease_exp": exp})
        out.append(e)
    if done and warnings is not None:
        warnings.append(PrepWarning("RR-EXP-FROM-TERM", f"{len(done)} lease(s) print a term and no expiration date: "
                                    f"expiry = lease start + term ({'; '.join(done[:20])}"
                                    f"{'; ...' if len(done) > 20 else ''}); check against the lease", rr_file))
    return out


def set_aside_non_revenue(rows: list[RentRollEntry], unit_kernel: bool) -> tuple[list[RentRollEntry], float]:
    """Non-revenue units (management, super, staff, office, do not rent) earn no rent and are not leasable.

    Unit-mix types (2026-11-20, user): taken out of the rentable mix entirely, neither occupied nor vacant, so the
    valuation gives them no rent, no lease-up and no loss-to-lease creep to market. The count is returned so the
    roll's printed unit total still ties. Leased types (office, retail...): a non-revenue suite stays in the roll as
    vacant, as before."""
    out: list[RentRollEntry] = []
    n = 0.0
    for e in rows:
        if not unit_kernel:
            out.append(e.model_copy(update={"status": "vacant"}) if e.status == "non_revenue" else e)
            continue
        if not e.unit_count:
            if e.status == "non_revenue":
                n += 1
                continue
            out.append(e)
            continue
        nr = min(e.non_revenue_units or 0.0, e.unit_count)
        if e.status == "non_revenue" and not e.non_revenue_units:
            nr = e.unit_count
        if nr:
            n += nr
            left = e.unit_count - nr
            if left <= 0:
                continue
            occ = min(e.occupied_units or 0.0, left)
            e = e.model_copy(update={"unit_count": left, "occupied_units": occ, "non_revenue_units": None,
                                     "status": "occupied" if occ else "vacant"})
        out.append(e)
    return out, n


def _annual(e: RentRollEntry) -> float:
    if e.status in ("vacant", "non_revenue"):
        return 0.0
    if e.rent_annual is not None:
        return e.rent_annual
    if e.rent_monthly is not None:
        return e.rent_monthly * 12
    if e.rent_psf_year is not None and e.area_sf:
        return e.rent_psf_year * e.area_sf
    return 0.0


def _units(e: RentRollEntry) -> tuple[float, float]:
    """(units, occupied units) a row stands for: its unit-mix counts, else one unit."""
    if e.unit_count:
        occ = e.occupied_units if e.occupied_units is not None else (e.unit_count if e.status == "occupied" else 0.0)
        return e.unit_count, min(occ, e.unit_count)
    return 1.0, 1.0 if e.status == "occupied" else 0.0


def figures(entries: list[RentRollEntry]) -> RentRollFigures:
    """Rent roll totals; a unit-mix row counts as its units (area, rents and market rent per unit times units)."""
    n = occ_n = area = occ_area = ip_m = ip_a = mkt = ltl = vac_mkt = other = 0.0
    for e in entries:
        u, o = _units(e)
        per = e.area_sf or 0.0
        sf = per * u if e.unit_count else per
        rent_m = e.rent_monthly if e.rent_monthly is not None else _annual(e) / 12
        n, occ_n, area = n + u, occ_n + o, area + sf
        occ_area += sf * (o / u if u else 0)
        mkt += (e.market_rent_monthly or 0.0) * u
        if e.unit_count and e.vacant_market_rent_monthly is not None:  # the model's own total for the vacant units
            vac_mkt += e.vacant_market_rent_monthly
        else:
            vac_mkt += (e.market_rent_monthly or 0.0) * (u - o)
        if o:
            other += (e.other_charges_monthly or 0.0) * (o if e.unit_count else 1)
            ip_m += (rent_m or 0.0) * (o if e.unit_count else 1)
            ip_a += (_annual(e) if not e.unit_count else (rent_m or 0.0) * 12 * o)
            if e.market_rent_monthly is not None:
                ltl += (e.market_rent_monthly - (rent_m or 0.0)) * (o if e.unit_count else 1)
    return RentRollFigures(int(round(n)), area, int(round(occ_n)), occ_area, ip_m, ip_a, mkt, ltl, vac_mkt, other)


PDF_MAX_BYTES = 22_000_000
"""Largest PDF sent in one request (base64 grows it by a third; the API takes 32 MB a request)."""


def pdf_page_count(data: bytes) -> int:
    import pypdfium2 as pdfium

    return len(pdfium.PdfDocument(data))


def pdf_slice(data: bytes, page_idx: list[int]) -> bytes:
    """A new PDF holding the given pages (0-based) of ``data``: tail reads and chunks send these pages only."""
    import io

    import pypdfium2 as pdfium

    src, new = pdfium.PdfDocument(data), pdfium.PdfDocument.new()
    new.import_pages(src, page_idx)
    buf = io.BytesIO()
    new.save(buf)
    return buf.getvalue()


def pdf_stub_pages(n: int) -> tuple[DocPage, ...]:
    """Page numbers of an attached PDF (the model reads the file itself; no extracted text is sent)."""
    return tuple(DocPage(page_no=i, text="") for i in range(1, n + 1))


def read_pdf(path: Path) -> tuple[bytes, tuple[DocPage, ...]]:
    """The PDF bytes MetIQ reads, and its page numbers; refused when too large for one request."""
    data = path.read_bytes()
    if len(data) > PDF_MAX_BYTES:
        raise PrepareRefused(f"{path.name}: {len(data) / 1e6:.1f} MB is over the {PDF_MAX_BYTES / 1e6:.0f} MB a model "
                             "request can carry; upload the relevant pages only")
    try:
        n = pdf_page_count(data)
    except Exception as e:  # noqa: BLE001
        raise PrepareRefused(f"{path.name}: unreadable PDF ({type(e).__name__})") from None
    return data, pdf_stub_pages(n)


RR_PDF_CHUNK_PAGES = 40
"""PDF rent-roll pages per model read. A roll up to this size is read whole (a unit repeated in a later section is
only seen as a repeat when both sections are in one read); a longer roll goes in parts, and a reply cut off at the
output limit is read again as halves."""


RR_CHUNK_ROWS = 800
"""Rent-roll rows per model read: a long rent roll is read in chunks so each reply stays well inside the output limit."""
RR_CONTEXT_ROWS = 6
RR_DATE_CELLS = frozenset({"lease_start", "lease_exp"})
"""Rent-roll date cells: a cell that does not read as a date is reported as RR-DATE-UNREAD (not RR-TERM-UNREAD)."""


def _sub_key(key: str, part: str) -> str:
    """Store key of a part of a read that was cut at the output limit: derived from the read's key, so a repeat run
    finds the stored halves and makes no call."""
    return hashlib.sha256(f"{key}:{part}".encode()).hexdigest()


def _read_rows(call: Callable[[tuple[DocPage, ...], str], dict], heads: dict[int, str],
               lines: list[tuple[int, str]], key: str, notes: list[str],
               head: Sequence[tuple[int, str]] = ()) -> list[dict]:
    """One model read of ``lines`` (page number, row text). A reply cut off at the output limit (``max_tokens``) is
    read again as two halves of the rows after ``head``, each under its own key, down to one row; the reads come back
    in row order. ``head`` is the chunk's header context (the file's first rows, repeated in every chunk): each half
    is sent with it, so both start with the header (review 2026-11-25; the second half used to start with no header).
    Same as the PDF path (:func:`_read_rent_roll_pdf`), which halves a page range."""
    by_page: OrderedDict[int, list[str]] = OrderedDict()
    for pno, ln in lines:
        by_page.setdefault(pno, []).append(ln)
    pg = tuple(_page_with_rows(pno, heads.get(pno, ""), ls) for pno, ls in by_page.items())
    try:
        return [call(pg, key)]
    except Exception as e:  # noqa: BLE001
        if "max_tokens" not in str(e) or len(lines) < 2:
            raise
        if len(lines) - len(head) < 2:  # too few rows after the header to halve: the rows are halved as they are
            head = ()
    body = lines[len(head):]
    half = len(body) // 2
    first, second = [*head, *body[:half]], [*head, *body[half:]]
    return (_read_rows(call, heads, first, _sub_key(key, "rows-half-a-with-header"), notes, head)
            + _read_rows(call, heads, second, _sub_key(key, "rows-half-b-with-header"), notes, head))


def read_rent_roll(ai: DocumentReader | None, pages: tuple[DocPage, ...], sha: str, loan_id: str,
                   notes: list[str], pdf: bytes | None = None) -> dict[str, Any]:
    """MetIQ read of a rent roll. Up to ``RR_CHUNK_ROWS + RR_CONTEXT_ROWS`` rows: one read. Longer: chunks of
    ``RR_CHUNK_ROWS`` rows, each with the file's first rows as header context, merged by source row number (each chunk
    is stored under its own key, so a repeat run reuses every chunk). A reply cut off at the output limit is read again
    as halves. The model's tie-out is per chunk, so it is not kept; the program's own tie-out checks still run on the
    merged rows."""
    if pdf is not None:
        return _read_rent_roll_pdf(ai, pdf, len(pages), sha, loan_id, notes)
    lines = [(p.page_no, ln) for p in pages for ln in _rows_of(p)]
    heads = {p.page_no: p.head for p in pages if p.head}
    call = lambda pg, key: _read(ai, "rent_roll", notes, lambda r: r.table(  # noqa: E731
        "rent_roll", loan_id=loan_id, pages=pg, sha=key))
    single = len(lines) <= RR_CHUNK_ROWS + RR_CONTEXT_ROWS
    if single:
        reads = [(_rr_key(sha), lines, lines[:RR_CONTEXT_ROWS])]  # the header is kept in each half if the read is cut
    else:
        head = lines[:RR_CONTEXT_ROWS]
        body = lines[RR_CONTEXT_ROWS:]
        n_chunks = (len(body) + RR_CHUNK_ROWS - 1) // RR_CHUNK_ROWS
        reads = [(hashlib.sha256(f"{_rr_key(sha)}:rows-chunk-{k + 1}-of-{n_chunks}".encode()).hexdigest(),
                  head + body[k * RR_CHUNK_ROWS:(k + 1) * RR_CHUNK_ROWS], head) for k in range(n_chunks)]
    rows: list[dict] = []
    seen_before: set[str] = set()  # unit ids from earlier parts
    context_dropped: list[str] = []
    stated: dict[str, dict] = {}
    dropped: dict[str, str] = {}
    run_ids, reused, n_split = [], True, 0
    for key, part, head_rows in reads:
        head_text = "\n".join(ln for _, ln in head_rows)
        gots = _read_rows(call, heads, part, key, notes, head_rows)
        if single and len(gots) == 1:
            return gots[0]
        n_split += len(gots) - 1
        for got in gots:
            prop = got["proposal"]
            here: set[str] = set()
            for r in prop.get("rows", []):
                # rows are renumbered, never merged on the model's row_no (S13, 2026-11-20: a part numbered its rows
                # from 1); a unit an earlier part already gave that is also in the repeated context lines is dropped,
                # but a unit id listed twice within one part, or reused in a later part away from the context lines
                # (unit 101 in two buildings, a current and a pending lease), is kept
                uid = str(r.get("suite_id") or "").strip()
                if uid and uid in seen_before and _in_context(uid, head_text):
                    context_dropped.append(uid)
                    continue
                here.add(uid)
                rows.append(r)
            seen_before |= {u for u in here if u}
            for st in prop.get("stated", []):  # the grand total is the largest printed figure
                _keep_stated(stated, st)
            dropped.update(prop.get("dropped") or {})
            run_ids.append(got.get("ai_run_id"))
            reused = reused and bool(got.get("reused"))
    if not single:
        notes.append(f"rent roll: {len(lines)} rows read by the model in {len(reads)} chunks of up to "
                     f"{RR_CHUNK_ROWS} rows (header rows repeated as context); merged by source row")
    if n_split:
        notes.append(f"rent roll: a reply cut off at the output limit was read again as halves ({n_split} extra read(s))")
    if context_dropped:
        notes.append(f"rent roll: {len(context_dropped)} row(s) of later chunks dropped as repeats of the context lines "
                     f"(unit ids {', '.join(context_dropped[:20])}{'...' if len(context_dropped) > 20 else ''})")
    merged = {"rows": [dict(r, row_no=i) for i, r in enumerate(rows, start=1)], "stated": list(stated.values()), "tie_out": [],
              "dropped": dropped, "ai_run_id": run_ids[-1]}
    return {"proposal": merged, "ai_run_id": ",".join(x for x in run_ids if x), "reused": reused}


def _in_context(uid: str, head_text: str) -> bool:
    """The unit id is printed in the repeated context lines (as a whole token)."""
    def edge(c: str) -> bool:  # a token ends at anything but a letter, digit, underscore or hyphen
        return not (c.isalnum() or c in "_-")
    i = head_text.find(uid)
    while i >= 0:
        j = i + len(uid)
        if (i == 0 or edge(head_text[i - 1])) and (j == len(head_text) or edge(head_text[j])):
            return True
        i = head_text.find(uid, i + 1)
    return False


def read_roll(ai: DocumentReader | None, src: Path, loan_id: str, type_hint: PropertyType | None,
              notes: list[str]) -> dict[str, Any]:
    """MetIQ's read of one rent roll file (stored by key, read once).  A PDF goes to the model as the file itself, a
    spreadsheet as its rows (2026-11-20, user: "Just ai reads"); apartments, storage and seniors need only the unit mix
    (printed summary first, else built from the roll).  A document JSON given for the file (``ai.given_read``,
    ``avm.cli.document_json``) is its read: nothing is sent to a model."""
    given = _given(ai, src, "rent_roll", notes)
    if given is not None:
        return given
    rr_pdf = None
    cuts: list[SheetCut] = []
    if src.suffix.lower() == ".pdf":
        rr_pdf, pages = read_pdf(src)
        rr_sha = file_sha256(src)
    else:
        try:
            raw = read_file(src)
        except Exception as e:  # noqa: BLE001
            raise PrepareRefused(f"{src.name}: unreadable rent roll ({type(e).__name__}: {e})") from None
        pages, cuts = rent_roll_pages_cut(raw)  # no tenant redaction (user, 2026-11-20)
        rr_sha = raw.sha256
        hidden = [s.name for s in raw.sheets if s.state != "visible"]
        if hidden:  # a hidden tab is sent to MetIQ marked (hidden), like a statement's
            notes.append(f"rent roll {src.name}: hidden sheet(s) {', '.join(map(repr, hidden))} sent to MetIQ marked (hidden)")
    got = None
    if type_hint in UNIT_KERNEL_TYPES:
        got = read_floor_plan(ai, pages, rr_sha, loan_id, notes, pdf=rr_pdf)
        if got is None:
            got = read_unit_mix(ai, pages, rr_sha, loan_id, notes, pdf=rr_pdf)
    if got is None:
        got = read_rent_roll(ai, pages, rr_sha, loan_id, notes, pdf=rr_pdf)
    return {**got, "sheet_cuts": cuts}  # the cut sheets are reported by the caller (RR-SHEET-TRUNCATED)


def read_keys(sha: str, doc_type: str | None) -> tuple[str, ...]:
    """Store keys under which prepare keeps MetIQ's main read of a document of this kind (any one stored means the
    document is read again only if a later step needs more of it).  The prompt version is in each key, so a document
    read under an earlier prompt has none stored and counts as a new read.  ``()`` for a kind prepare does not read
    (``other``).  Used by the folder-batch scan to say which documents a run would pay MetIQ to read."""
    if doc_type == "appraisal":
        return (sha,)
    if doc_type == "operating_statement":
        return tuple(_stmt_key(sha, pdf=pdf, units=units) for pdf in (False, True) for units in (False, True))
    if doc_type == "rent_roll":
        return (_rr_key(sha), hashlib.sha256(f"{sha}:unit-mix:{UNIT_MIX_PROMPT}".encode()).hexdigest(),
                *(hashlib.sha256(f"{sha}:floor-plan-tail-{k}:{FLOOR_PLAN_PROMPT}".encode()).hexdigest()
                  for k in range(1, FLOOR_PLAN_TRIES + 1)))
    return ()


def _rr_key(sha: str) -> str:
    """Store key of a unit-by-unit read: the prompt version is in it, so a read under an earlier prompt is not reused."""
    return hashlib.sha256(f"{sha}:rent-roll:{RENT_ROLL_PROMPT}".encode()).hexdigest()


RATIO_FIGURES = {"occupancy_pct"}


def _keep_stated(stated: dict[str, dict], st: dict) -> None:
    """Merging parts: a count or amount keeps the largest (the grand total, not a building subtotal); a ratio keeps the
    latest part's (the grand total sits at the end)."""
    old = stated.get(st["figure"])
    if old is None or st["figure"] in RATIO_FIGURES or (
            abs(_num(str(st.get("value") or "")) or 0) >= abs(_num(str(old.get("value") or "")) or 0)):
        stated[st["figure"]] = st


def _read_rent_roll_pdf(ai: DocumentReader | None, pdf: bytes, n: int, sha: str, loan_id: str,
                        notes: list[str]) -> dict[str, Any]:
    """The PDF itself goes to MetIQ: whole when it has up to ``RR_PDF_CHUNK_PAGES`` pages, else that many pages at a
    time. A reply cut off at the output limit (a dense unit-level roll) is read again as two halves, down to one page.
    Each read is stored under its own key, so a repeat run makes no new call. Rows keep page order; the roll's own
    totals come from the latest pages that print them (totals sit at the end)."""
    parts: list[tuple[list[int], dict]] = []

    def read(idx: list[int]) -> None:
        whole = len(idx) == n
        key = _rr_key(sha) if whole else hashlib.sha256(
            f"{_rr_key(sha)}:pdf-pages-{idx[0] + 1}-{idx[-1] + 1}".encode()).hexdigest()
        data = pdf if whole else pdf_slice(pdf, idx)
        try:
            got = _read(ai, "rent_roll", notes, lambda r: r.table(
                "rent_roll", loan_id=loan_id, pages=pdf_stub_pages(len(idx)), sha=key, pdf=data))
        except Exception as e:  # noqa: BLE001
            if "max_tokens" not in str(e) or len(idx) == 1:
                raise
            half = len(idx) // 2
            read(idx[:half])
            read(idx[half:])
            return
        parts.append((idx, got))

    first = list(range(n)) if n <= RR_PDF_CHUNK_PAGES else None
    if first is not None:
        read(first)
    else:
        for k in range(0, n, RR_PDF_CHUNK_PAGES):
            read(list(range(k, min(n, k + RR_PDF_CHUNK_PAGES))))
    if len(parts) == 1:
        return parts[0][1]
    rows: list[dict] = []
    stated: dict[str, dict] = {}
    for idx, got in parts:
        prop = got["proposal"]
        rows += [dict(r, row_no=(idx[0] + 1) * 100000 + int(r["row_no"])) for r in prop.get("rows", [])]
        for st in prop.get("stated", []):  # a part can print a building subtotal: the grand total is the largest
            _keep_stated(stated, st)
    notes.append(f"rent roll: {n}-page PDF read by the model in {len(parts)} parts "
                 f"({', '.join(f'pages {i[0] + 1}-{i[-1] + 1}' for i, _ in parts)})")
    merged = {"rows": rows, "stated": list(stated.values()), "tie_out": [], "ai_run_id": parts[-1][1].get("ai_run_id")}
    return {"proposal": merged, "ai_run_id": ",".join(g.get("ai_run_id") or "" for _, g in parts),
            "reused": all(bool(g.get("reused")) for _, g in parts)}


def read_unit_mix(ai: DocumentReader | None, pages: tuple[DocPage, ...], sha: str, loan_id: str, notes: list[str],
                  pdf: bytes | None = None) -> dict[str, Any] | None:
    """Unit-mix types with no printed floor-plan summary: MetIQ reads the whole roll in one request and returns only
    the mix (one row per unit type), never the unit list, so the reply stays small at any roll length. None (fall
    back to the unit-by-unit read) when the reply is not a usable mix."""
    # the prompt version is in the key: a stored read made under an earlier prompt is not reused for this one
    key = hashlib.sha256(f"{sha}:unit-mix:{UNIT_MIX_PROMPT}".encode()).hexdigest()
    def call(k: str) -> dict[str, Any]:
        return _read(ai, "rent_roll", notes, lambda r: r.table(
            "rent_roll_mix", loan_id=loan_id, pages=pages if pdf is None else pdf_stub_pages(len(pages)), sha=k,
            pdf=pdf))

    def incomplete(g: dict[str, Any]) -> bool:
        # a reply that stops early (2026-11-20, Opus on R10: 1 of 5 unit types, no totals, no checks) still passes
        # the schema; MetIQ always gives its own checks (a roll with no printed totals, S23, still has them), so a
        # reply without them stopped early
        pr = g["proposal"]
        return not pr.get("rows") or not pr.get("tie_out")

    try:
        got = call(key)
        partial = incomplete(got)
        if partial:  # one fresh read (its own key, so the stored partial reply is not reused)
            notes.append("rent roll: the unit-mix read came back without the roll's totals or checks; read again")
            got = call(hashlib.sha256(f"{key}:again".encode()).hexdigest())
            partial = incomplete(got)
    except Exception as e:  # noqa: BLE001  a rejected mix read falls back to the unit-by-unit read
        notes.append(f"rent roll: the unit-mix read failed ({type(e).__name__}: {str(e)[:160]}); read unit by unit")
        return None
    # the model gives each type's totals; the program divides (an average over many units is not left to the model)
    groups = merge_same_types(list(got["proposal"].get("rows", [])))
    tally = page_tally_checks(got["proposal"].get("page_tallies") or [], groups)
    if _count_gap(tally):
        # one reconcile read (Fable review, 2026-11-20): the pages and the groups disagree on a count, so MetIQ reads the
        # roll once more on its own; the read whose pages and groups agree is kept, else the first, with a warning
        notes.append("rent roll: the unit-mix pages and groups disagree on a count; read once more to reconcile")
        try:
            again = call(hashlib.sha256(f"{key}:reconcile".encode()).hexdigest())
            g2 = merge_same_types(list(again["proposal"].get("rows", [])))
            t2 = page_tally_checks(again["proposal"].get("page_tallies") or [], g2)
            if again["proposal"].get("tie_out") and t2 and not _count_gap(t2):
                got, groups, tally = again, g2, t2
                partial = False  # the adopted read has MetIQ's own checks
                notes.append("rent roll: the second read's pages and groups agree; it is used")
            else:
                notes.append("rent roll: the second read did not agree either; the first read is used")
        except Exception as e:  # noqa: BLE001
            notes.append(f"rent roll: the reconcile read failed ({type(e).__name__}); the first read is used")
    rows = []
    for r in groups:
        units, occ = _num(str(r.get("unit_count") or "")), _num(str(r.get("occupied_units") or ""))
        r = dict(r)
        for f, n in (("rent_monthly", occ), ("other_charges_monthly", occ), ("market_rent_monthly", units),
                     ("area_sf", units)):  # vacant_market_rent_monthly stays a total (figures() reads it so)
            total = _num(str(r.get(f) or ""))
            r[f] = round(total / n, 2) if total is not None and n else None
        rows.append(r)
    # a roll that prints no rents (R04) still gives a true mix of units and occupancy; the missing rent is flagged
    rows = _floor_plan_rows(dict(got["proposal"], rows=rows), need_rent=False)
    if rows is None:
        notes.append("rent roll: the unit-mix read gave no usable mix; read unit by unit")
        return None
    units = sum(_num(str(r["unit_count"])) or 0 for r in rows)
    notes.append(f"rent roll: no printed floor-plan summary; the model built the unit mix from the whole roll "
                 f"({len(rows)} unit types, {units:,.0f} units); the unit-level rows were not returned")
    return {"incomplete": partial, "tally": tally,
            "proposal": dict(got["proposal"], rows=rows, tie_out=got["proposal"].get("tie_out", [])),
            "ai_run_id": got.get("ai_run_id"), "reused": bool(got.get("reused"))}


UNIT_MIX_PROMPT = "extract_unit_mix.v5"
RENT_ROLL_PROMPT = "extract_rent_roll.v8"
FLOOR_PLAN_PROMPT = "extract_floor_plan.v5"
"""Prompt versions behind the derived store keys (kept in step with avm.ai.prompts.TEMPLATE_FOR_TASK by a test; the
ingest layer does not import avm.ai)."""

FLOOR_PLAN_TRIES = 3
"""Unit-mix types: tail pages tried for a floor-plan summary (last 1, 2, then 3) before the full rent roll is read."""
SHEET_PAGE_ROWS = 50
"""A spreadsheet has no pages: for the tail reads, a "page" is a block of this many rows counted from the bottom."""


def _tail_pages(pages: tuple[DocPage, ...], k: int) -> tuple[DocPage, ...] | None:
    """The last ``k`` pages (PDF) or the last ``k`` blocks of ``SHEET_PAGE_ROWS`` rows (spreadsheet: pages are sheets);
    None when that is already the whole document."""
    if len(pages) > 1:
        return pages[-k:] if k < len(pages) else None
    lines = _rows_of(pages[0]) if pages else []
    if k * SHEET_PAGE_ROWS >= len(lines):
        return None
    return (_page_with_rows(pages[0].page_no, pages[0].head, lines[-k * SHEET_PAGE_ROWS:]),)


def _floor_plan_rows(prop: dict[str, Any], need_rent: bool = True) -> list[dict] | None:
    """The unit-mix rows of a tail read when they make a usable floor-plan summary (each type with units, occupied
    units no more than units, and a rent), else None."""
    rows = [r for r in prop.get("rows", []) if _num(str(r.get("unit_count") or "")) ]
    if not rows:
        return None
    for r in rows:
        units, occ = _num(str(r.get("unit_count") or "")), _num(str(r.get("occupied_units") or ""))
        rent = any(_num(str(r.get(k) or "")) for k in ("rent_monthly", "rent_annual", "market_rent_monthly"))
        if not units or units <= 0 or occ is None or occ > units or (need_rent and not rent):
            return None
    return rows


def read_floor_plan(ai: DocumentReader | None, pages: tuple[DocPage, ...], sha: str,
                    loan_id: str, notes: list[str], pdf: bytes | None = None) -> dict[str, Any] | None:
    """Unit-mix property types (multifamily, self storage, seniors): the floor-plan / unit-mix summary usually sits on
    the rent roll's last 1-3 pages and is all the valuation needs. MetIQ reads the last page, then the last 2 together,
    then the last 3 together (a table can run over pages). A usable summary (:func:`_floor_plan_rows`) is accepted
    once it is complete: its units tie to the rent roll's stated unit total, or reading one more page adds nothing.
    Unit-level rows in those pages are left out. None (read the full rent roll) when no tail read gives one. Each tail read is stored
    under its own key, so a repeat run makes no new call."""
    prev: tuple | None = None
    prev_got: dict[str, Any] | None = None
    for k in range(1, FLOOR_PLAN_TRIES + 1):
        key = hashlib.sha256(f"{sha}:floor-plan-tail-{k}:{FLOOR_PLAN_PROMPT}".encode()).hexdigest()
        if pdf is not None:  # the last k pages, cut from the PDF and sent as a PDF
            if k >= len(pages):
                break
            tail = pdf_stub_pages(k)
        else:
            tail = _tail_pages(pages, k)
            if tail is None:
                break
        try:  # a failed tail read falls back to the unit-mix / full read, never ends the loan
            extra = {} if pdf is None else {"pdf": pdf_slice(pdf, list(range(len(pages) - k, len(pages))))}
            got = _read(ai, "rent_roll", notes, lambda r, tail=tail, key=key, extra=extra: r.table(
                "rent_roll_summary", loan_id=loan_id, pages=tail, sha=key, **extra))
        except Exception as e:  # noqa: BLE001
            notes.append(f"rent roll: the last-{k}-page read failed ({type(e).__name__}: {str(e)[:120]})")
            break
        rows = _floor_plan_rows(got["proposal"])
        if rows is None:
            prev = prev_got = None
            continue
        units = sum(_num(str(r["unit_count"])) or 0 for r in rows)
        sig = (units, sum(_num(str(r.get("occupied_units") or "")) or 0 for r in rows),
               tuple(sorted(str(r.get("unit_type") or r.get("suite_id")) for r in rows)))
        stated = next((_num(str(x.get("value") or "")) for x in got["proposal"].get("stated", [])
                       if x.get("figure") == "unit_count"), None)
        # complete when it ties to the rent roll's own unit total, or when one more page adds nothing (a table split
        # over pages is only whole once every page of it is read together)
        if stated is not None and abs(stated - units) < 0.5:
            why = f"ties to the stated total of {stated:,.0f} units"
        elif prev is not None and prev == sig:
            k, got, why = k - 1, prev_got, "reading one more page added nothing"
        else:
            prev, prev_got = sig, got
            continue
        rows = _floor_plan_rows(got["proposal"])
        where = f"last {k} page{'s' if k > 1 else ''}" if len(pages) > 1 else f"last {k * SHEET_PAGE_ROWS} rows"
        notes.append(f"rent roll: floor-plan summary read from the {where} ({len(rows)} unit types, {sig[0]:,.0f} units; "
                     f"{why}); the unit-level rows were not read")
        prop = dict(got["proposal"], rows=rows, tie_out=[])
        return {"proposal": prop, "ai_run_id": got.get("ai_run_id"), "reused": bool(got.get("reused"))}
    notes.append("rent roll: no floor-plan summary on the last pages")
    return None


def rent_roll_checks(p: ParsedRentRoll, doc: str) -> list[TieCheck]:
    """The rent roll's own totals vs the same figures recomputed from its rows (whichever path parsed them)."""
    f = figures(p.entries)
    nr = p.non_revenue
    other = float(p.stated.get("other_units_count") or 0.0)  # parking, garages, commercial: left out of the mix
    all_units = f.unit_count + nr + other
    occ_pct = f.occupied_count / all_units if all_units else 0.0
    rec = {
        "unit_count": (all_units, 0.0), "total_sf": (f.total_sf, RR_TOL), "occupied_count": (f.occupied_count, 0.0),
        "non_revenue_count": (nr, 0.0), "other_units_count": (other, 0.0), "total_charges_monthly": (f.inplace_monthly + f.other_charges_monthly, RR_TOL),
        "occupancy_pct": (occ_pct, 0.0), "inplace_rent_monthly": (f.inplace_monthly, RR_TOL),
        "inplace_rent_annual": (f.inplace_annual, RR_TOL), "market_rent_monthly": (f.market_monthly, RR_TOL),
        "loss_to_lease": (f.loss_to_lease_monthly, RR_TOL), "vacancy_at_market": (f.vacancy_at_market_monthly, RR_TOL),
        "gross_potential_rent_annual": (f.market_monthly * 12, RR_TOL),
        "loss_to_lease_annual": (f.loss_to_lease_monthly * 12, RR_TOL),
        "vacancy_at_market_annual": (f.vacancy_at_market_monthly * 12, RR_TOL),
    }
    out = []
    for fig, stated in p.stated.items():
        if fig not in rec:
            continue
        value, tol = rec[fig]
        if fig in ("occupied_count", "occupancy_pct") and other and not (
                fig == "occupied_count" and abs(stated - value) < 0.5):
            out.append(TieCheck(doc, fig, stated, None, tol,
                                note=f"not compared: the printed figure includes {other:,.0f} non-apartment units "
                                     f"(parking, commercial...) that are not read; apartments: {value:,.4g}"))
        elif fig == "occupancy_pct":
            stated = stated / 100 if stated > 1.5 else stated  # printed as a percent (97.7) or a fraction (0.977)
            with_nr = (f.occupied_count + nr) / all_units if all_units else 0.0
            if nr and abs(stated - with_nr) <= 0.0005:  # the roll counts its staff units as occupied
                out.append(TieCheck(doc, fig, stated, with_nr, 0.0, ties=True,
                                    note=f"occupied units plus {nr:,.0f} non-revenue units / units"))
            else:
                out.append(TieCheck(doc, fig, stated, value, 0.0, ties=abs(stated - value) <= 0.0005,
                                    note="occupied units / units"))
        elif fig == "occupied_count" and nr and abs(stated - (value + nr)) < 0.5:
            out.append(TieCheck(doc, fig, stated, value + nr, 0.0,
                                note=f"the roll counts its {nr:,.0f} non-revenue units as occupied"))
        else:
            out.append(TieCheck(doc, fig, stated, value, tol))
    return out


# Unit types each leased-space engine module accepts, default first (mirrors avm.engine.types.*.unit_types,
# which ingest may not import; tests/ingest/test_collateral.py checks they match).
LEASED_UNIT_TYPES: dict[str, tuple[str, ...]] = {
    "office": ("office", "retail", "storage"),
    "industrial": ("warehouse", "flex", "office"),
    "retail": ("inline", "anchor", "junior_anchor", "pad"),
    "mall": ("inline", "anchor", "food_court", "kiosk", "outparcel"),
    "data_center": ("wholesale", "colo", "powered_shell"),
    "other": ("other", "office", "retail", "warehouse", "flex", "storage"),
}
def leased_unit_type(space_type: str | None, ptype: str | None) -> tuple[str | None, str | None]:
    """(engine unit type, note) for one leased suite from MetIQ's ``space_type`` (extract_rent_roll.v6).  A space type
    the property's module does not have, or none, takes the module default with a note; no code reads the printed
    type or the suite size (2026-11-21)."""
    allowed = LEASED_UNIT_TYPES.get(ptype or "")
    if not allowed:
        return ptype, None
    if space_type in allowed:
        return space_type, None
    why = f"MetIQ gave {space_type!r}, not a {ptype} unit type" if space_type else "MetIQ gave no space type"
    return allowed[0], f"{allowed[0]} (the {ptype} default; {why})"


def _warn_no_area_rent(no_area: list[RentRollEntry], rows: list[dict[str, Any]], warnings: list[PrepWarning],
                       rr_file: str, at: int | None = None) -> None:
    """Leased rows skipped for want of an area (RR-NO-AREA) take their rent out of the valuation: one warning says how
    much (2026-11-24, docs/RENT_ROLL_EDGE_CASES.md H2: a cell tower or ground lease printed without square feet; a
    whole roll with no SF column).  A commercial roll where no leased row prints square feet is refused (2026-11-24,
    user: "Refuse rent rolls with no square footage"): it would otherwise be valued as an empty building."""
    if no_area and not rows:  # no row, leased or vacant, prints an area (code review: a mostly vacant roll with
        # areas and one tower lease without is not refused; the tower is skipped with the warning below)
        raise PrepareRefused(f"{rr_file}: the rent roll prints no square feet for any of its {len(no_area)} row(s); a "
                             "commercial rent roll needs suite areas. Supply a rent roll with square feet")
    paying = [e for e in no_area if e.status == "occupied"]
    lost = sum(_annual(e) for e in paying)
    kept = sum(float(r["rent_psf"] or 0) * float(r["area_sf"]) for r in rows if r["tenant_name"] != "VACANT")
    if not paying or lost <= 0:  # the skipped rows carried no rent: RR-NO-AREA per row is enough (code review)
        return
    names = ", ".join(f"{e.suite_id} ({e.tenant_name or UNNAMED_TENANT})" for e in paying[:10])
    more = f" and {len(paying) - 10} more" if len(paying) > 10 else ""
    share = f", {lost / (lost + kept):.0%} of the roll's rent" if lost and lost + kept > 0 else ""
    msg = (f"{len(paying)} leased row(s) with no square feet were skipped: {names}{more}. Their rent, {lost:,.0f}/yr"
           f"{share}, is not in the rent roll or the DCF's lease cash flows (it counts only where the operating "
           "statement carries it as other income)")
    warnings.insert(len(warnings) if at is None else at,
                    PrepWarning("RR-NO-AREA-RENT", msg, rr_file, None, round(lost, 2), None))


def _unit_type_key(text: str) -> str:
    return alnum_only(text) or "unit"


def rent_roll_rows(p: ParsedRentRoll, *, unit_mode: bool, nra_sf: float | None, property_type: PropertyType | None,
                   warnings: list[PrepWarning], notes: list[str], placeholders: list[Placeholder],
                   rr_file: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if unit_mode:
        groups: OrderedDict[str, list[RentRollEntry]] = OrderedDict()
        for e in p.entries:
            groups.setdefault(_unit_type_key(e.unit_type), []).append(e)
        for key, es in groups.items():
            units = sum(_units(e)[0] for e in es)
            occ_units = sum(_units(e)[1] for e in es)
            # rents weighted by the units they stand for (occupied units for in-place, all units for market)
            ipw = [((e.rent_monthly if e.rent_monthly is not None else _annual(e) / 12), _units(e)[1]) for e in es
                   if _units(e)[1] and (e.rent_monthly is not None or _annual(e))]
            mkw = [(e.market_rent_monthly, _units(e)[0]) for e in es if e.market_rent_monthly is not None]
            ip = [r * w for r, w in ipw]
            mk = [r * w for r, w in mkw]
            area = sum((e.area_sf or 0) * (_units(e)[0] if e.unit_count else 1) for e in es)
            if area <= 0:  # unit types need only units (2026-11-20, user): no warning; area is a filler the valuation
                area = float(units)  # does not use, and V-IN-08 skips unit types
            rows.append({"suite_id": f"MF-{key}", "tenant_name": "VARIOUS", "area_sf": area,
                         "rent_psf": float(round(sum(ip) / sum(w for _, w in ipw))) if ipw else None,
                         "rent_basis": "unit_month", "unit_type": key, "unit_count": int(round(units)),
                         "occupied_units": int(round(occ_units)),
                         "market_rent": float(round(sum(mk) / sum(w for _, w in mkw))) if mkw else None})
        notes.append(f"rent roll aggregated by unit type ({len(p.entries)} unit rows -> {len(rows)} rows); rent_psf = "
                     "average occupied in-place $/month, market_rent = average market $/month, both rounded to whole dollars")
        return rows
    ptype = property_type.value if property_type is not None else None
    leased_psf = []
    by_size: list[str] = []
    no_area: list[RentRollEntry] = []
    escalated: list[str] = []
    n_warn = len(warnings)  # the summary of skipped rent goes ahead of the per-row lines (batch pages cut the list)
    for e in p.entries:
        if not e.area_sf:
            warnings.append(PrepWarning("RR-NO-AREA", f"suite {e.suite_id}: no area; row skipped", rr_file))
            no_area.append(e)
            continue
        ut, how = leased_unit_type(e.space_type, ptype)
        if how and e.status != "vacant":
            by_size.append(f"{e.suite_id} {how}")
        rec = e.recovery_structure or None  # MetIQ's call; blank: the type default applies
        if e.status == "vacant":
            mr = e.market_rent_psf_year or ((e.market_rent_monthly or 0) * 12 / e.area_sf if e.market_rent_monthly else None)
            rows.append({"suite_id": e.suite_id, "tenant_name": "VACANT", "area_sf": e.area_sf, "rent_basis": "psf_year",
                         "unit_type": ut, "market_rent": round(mr, 2) if mr else None})
            continue
        psf = e.rent_psf_year if e.rent_psf_year is not None else (_annual(e) / e.area_sf if e.area_sf else None)
        if psf is not None:
            leased_psf.append((psf, e.area_sf))
        mr = e.market_rent_psf_year or (e.market_rent_monthly * 12 / e.area_sf if e.market_rent_monthly else None)
        rows.append({"suite_id": e.suite_id, "tenant_name": e.tenant_name or UNNAMED_TENANT, "area_sf": e.area_sf,
                     "rent_psf": round(psf, 4) if psf is not None else None, "rent_basis": "psf_year",
                     "lease_start": e.lease_start, "lease_exp": e.lease_exp, "unit_type": ut,
                     "market_rent": round(mr, 2) if mr else None, "recovery_type": rec, "renewal_prob": e.renewal_prob,
                     "base_year": int(e.base_year) if e.base_year is not None else None,
                     "pro_rata_share": e.pro_rata_share if e.pro_rata_share is not None and 0 < e.pro_rata_share <= 1 else None,
                     "expense_stop_psf": e.expense_stop_psf_year if (e.expense_stop_psf_year or 0) > 0 else None,
                     "recoveries_annual": round(e.recoveries_monthly * 12, 2) if e.recoveries_monthly is not None else None,
                     "escalation_pct": e.escalation_pct})
        if e.escalation_pct is not None:
            escalated.append(f"{e.suite_id} {e.escalation_pct:.2%}")
    if by_size:
        notes.append("unit type set to the type default: " + "; ".join(by_size))
    unread = [f"{e.suite_id} {k} {v!r}" for e in p.entries if e.status != "vacant" for k, v in e.unread_terms.items()
              if k not in RR_DATE_CELLS]
    if unread:  # batches run unattended: a printed term that did not read falls back to the default, with a warning
        warnings.append(PrepWarning(
            "RR-TERM-UNREAD", f"{len(unread)} printed lease term(s) did not read as a yearly escalation (a decimal, "
            "0 to 10%) or a lease term in months, so the default applies (library escalation; the printed or MTM "
            "expiry; a credit printed as a recovery figure is blank too): " + "; ".join(unread[:15])
            + (f" and {len(unread) - 15} more" if len(unread) > 15 else ""), rr_file))
    unread_dates = [f"{e.suite_id} {k} {v!r}" for e in p.entries if e.status != "vacant" for k, v in e.unread_terms.items()
                    if k in RR_DATE_CELLS]
    if unread_dates:  # a date cell that did not read as a date: the lease is treated as month-to-month, with a warning
        warnings.append(PrepWarning(
            "RR-DATE-UNREAD", f"{len(unread_dates)} lease date(s) printed in a form that is not a date did not read, so "
            "those leases are treated as month-to-month (no expiry); check the expiry on the rent roll: "
            + "; ".join(unread_dates[:15]) + (f" and {len(unread_dates) - 15} more" if len(unread_dates) > 15 else ""),
            rr_file))
    if escalated:  # H4 (2026-11-24): the printed yearly escalation replaces the library in-place rate for the suite
        warnings.append(PrepWarning(
            "RR-ESC-PRINTED", f"{len(escalated)} suite(s) grow at the yearly escalation the rent roll prints, not the "
            "library rate: " + ", ".join(escalated[:15]) + (f" and {len(escalated) - 15} more" if len(escalated) > 15
                                                             else ""), rr_file))
    _warn_no_area_rent(no_area, rows, warnings, rr_file, at=n_warn)
    listed = sum(r["area_sf"] for r in rows)
    if nra_sf and listed < nra_sf - 0.5:
        gap = nra_sf - listed
        avg = (sum(p_ * a for p_, a in leased_psf) / sum(a for _, a in leased_psf)) if leased_psf else None
        ids = {r["suite_id"] for r in rows}
        sid = next(f"VAC-{n}" for n in range(1, 1000) if f"VAC-{n}" not in ids)
        rows.append({"suite_id": sid, "tenant_name": "VACANT", "area_sf": gap, "rent_basis": "psf_year",
                     "unit_type": leased_unit_type(None, ptype)[0],
                     "market_rent": round(avg, 2) if avg is not None else None})
        notes.append(f"added {sid}: VACANT {gap:,.0f} SF = NRA {nra_sf:,.0f} less listed suites {listed:,.0f} SF "
                     "(vacancy is counted at market)")
        placeholders.append(Placeholder(rr_file, f"{sid}.market_rent", round(avg, 2) if avg is not None else None,
                                        "market rent of unlisted vacant space = area-weighted in-place rent of the "
                                        "leased suites ($/SF/yr); not stated in the rent roll"))
    elif nra_sf and listed > nra_sf * (1 + CROSS_TOL):
        warnings.append(PrepWarning("RR-AREA-OVER-NRA", "rent roll lists more area than the NRA", rr_file, nra_sf, listed,
                                    listed - nra_sf))
    return rows


# ---------------------------------------------------------------- operating statement


@dataclass
class PeriodChoice:
    index: int
    start: date
    end: date
    label: str
    dated: bool
    reason: str


def _base_rent(prop: StatementProposal, k: int) -> float | None:
    vals = [ln.amounts[k] for ln in prop.lines if ln.line_code == LineCode.BASE_RENT.value and ln.amounts[k] is not None]
    return sum(vals) if vals else None


def choose_period(prop: StatementProposal, as_of: date, fy_end_month: int, rr_annual: float | None,
                  stmt_file: str, warnings: list[PrepWarning]) -> PeriodChoice:
    """Most recent full year ending on or before as_of; for undated labels (Year 1..3) the last column, dated as the 12 months ending as_of (placeholder dates)."""
    n = len(prop.periods)
    ends = [p.end_date for p in prop.periods]  # dates are MetIQ's (statement read, else classification); never code
    actual = [i for i in range(n) if prop.periods[i].basis in ("actual", "unknown")]
    if not actual:
        warnings.append(PrepWarning("OPS-PERIOD-NOT-ACTUAL", "every statement column is marked budget, pro forma or "
                                    "variance; used them anyway, check the statement", stmt_file))
        actual = list(range(n))
    full = [i for i in actual if prop.periods[i].months in (None, 12)]
    dated = [i for i in full if ends[i] is not None]
    if dated:
        ok = [i for i in dated if ends[i] <= as_of + timedelta(days=31)]
        k = max(ok or dated, key=lambda i: ends[i])
        end = ends[k]
        if not ok:
            warnings.append(PrepWarning("OPS-PERIOD-AFTER-ASOF", f"every statement period ends after as_of; used "
                                        f"{prop.periods[k].label}", stmt_file, as_of.isoformat(), end.isoformat()))
        start = _year_start(end, 12)
        return PeriodChoice(k, start, end, prop.periods[k].label, True, "most recent full year ending on or before as_of")
    cands = full or actual
    # the most recent column: MetIQ says which way the columns run when the document shows it; otherwise the last
    # column (oldest to newest). A rent-roll tie is not used to pick a column (2026-11-20: rent growth made Year 1 of 3
    # tie, and the oldest year was used); it is only reported.
    if prop.column_order == "newest_first":
        k, reason = cands[0], f"first period column (the statement runs newest first: {prop.column_order_quote!r})"
    elif prop.column_order == "oldest_first":
        k, reason = cands[-1], f"last period column (the statement runs oldest first: {prop.column_order_quote!r})"
    else:
        k, reason = cands[-1], "last period column (labels are not dates; columns taken as oldest to newest)"
    if rr_annual:
        br = _base_rent(prop, k)
        if br and abs(br - rr_annual) > CROSS_TOL * rr_annual:
            reason += (f"; its base rent {br:,.0f} differs from the rent roll's annualized in-place rent "
                       f"{rr_annual:,.0f}, check the column order")
    end = as_of
    start = _year_start(end, 12)
    warnings.append(PrepWarning("OPS-PERIOD-UNDATED", f"statement period labels are not dates; used "
                                f"{prop.periods[k].label!r} ({reason}) and dated it {start}..{end} (placeholder: the 12 "
                                "months ending as_of)", stmt_file))
    return PeriodChoice(k, start, end, prop.periods[k].label, False, reason)


def repair_base_rent(prop: StatementProposal, k: int, warnings: list[PrepWarning], stmt_file: str) -> StatementProposal:
    """No ``base_rent`` line but revenue deductions present: a ``memo`` line (gross potential rent) whose amount makes
    the EGI identity tie is the base rent the deductions come off.  Promoted, with a warning (deterministic repair of a
    model mapping, decided by the tie-out, never by the model)."""
    codes = [ln.line_code for ln in prop.lines if ln.amounts[k] is not None]
    if LineCode.BASE_RENT.value in codes or not any(c in {d.value for d in DEDUCTION_CODES} for c in codes):
        return prop
    egi = next((ln.amounts[k] for ln in prop.lines if ln.line_code == "egi" and ln.amounts[k] is not None), None)
    if egi is None:
        return prop
    rev = 0.0
    for ln in prop.lines:
        a = ln.amounts[k]
        if a is None or ln.line_code == "memo" or LineCode(ln.line_code) in NON_SUMMED | BELOW_NOI:
            continue
        if section_of(LineCode(ln.line_code)) is Section.REVENUE:
            rev += -a if LineCode(ln.line_code) in DEDUCTION_CODES else a
    for i, ln in enumerate(prop.lines):
        a = ln.amounts[k]
        if ln.line_code == "memo" and a is not None and _ties(egi, rev + a, STATEMENT_TOL):
            warnings.append(PrepWarning("OPS-BASE-RENT-REPAIRED", f"the model mapped {ln.label!r} to memo; it is the base "
                                        "rent the vacancy and loss lines are deducted from (EGI ties only with it), so "
                                        "it was written as base_rent", stmt_file, egi, rev, egi - rev))
            lines = list(prop.lines)
            lines[i] = ln.model_copy(update={"line_code": LineCode.BASE_RENT.value,
                                             "mapping_note": "promoted from memo to base_rent by the EGI tie-out"})
            return prop.model_copy(update={"lines": tuple(lines)})
    return prop


_DEDUCTION_VALUES = frozenset(c.value for c in DEDUCTION_CODES)


def deduction_magnitudes(prop: StatementProposal) -> StatementProposal:
    """Deduction lines (vacancy, credit loss, concessions) as positive magnitudes whatever sign they were printed or
    stored with; every other line keeps its sign (2026-11-21: "Store negatives as negatives")."""
    if not any(ln.line_code in _DEDUCTION_VALUES and any(a is not None and a < 0 for a in ln.amounts)
               for ln in prop.lines):
        return prop
    return prop.model_copy(update={"lines": tuple(
        ln.model_copy(update={"amounts": tuple(None if a is None else abs(a) for a in ln.amounts)})
        if ln.line_code in _DEDUCTION_VALUES else ln for ln in prop.lines)})


CAPITAL_CODES = frozenset({LineCode.LC, LineCode.TI, LineCode.CAPEX, LineCode.RESERVES})
"""Capital items: never operating expenses, even when a statement prints them among them and in its expense total
(2026-11-22, user: "lease [commissions] even if in operating expense is a capital item")."""


def _capital_out_of_opex(merged: "OrderedDict[LineCode, dict[str, Any]]", capital: list[tuple[str, float]],
                         notes: list[str], mappings: list[dict[str, Any]]) -> None:
    """A statement that adds capital lines (leasing commissions, TI, capital expenditure, reserves) into its printed
    total operating expenses: that total less the capital lines, and NOI plus them, so expenses and NOI are before
    capital items.  Decided by arithmetic: only when the printed total ties to the expense lines plus the capital
    lines and not to the expense lines alone."""
    cap = sum(a for _, a in capital)
    tot = merged.get(LineCode.TOTAL_OPEX)
    if not cap or tot is None:
        return
    opex = sum(m["amount"] for c, m in merged.items() if section_of(c) is Section.OPEX and c not in NON_SUMMED)
    printed = tot["amount"]
    if _ties(printed, opex, STATEMENT_TOL) or not _ties(printed, opex + cap, STATEMENT_TOL):
        return
    labels = ", ".join(f"{lbl!r} ({a:,.0f})" for lbl, a in capital)
    tot["amount"] = printed - cap
    msg = f"capital items printed inside total operating expenses ({labels}): total opex {printed:,.0f} -> {printed - cap:,.0f}"
    noi = merged.get(LineCode.NOI)
    if noi is not None:  # NOI rises by the capital amount whether expenses are printed positive or in parentheses
        msg += f", NOI {noi['amount']:,.0f} -> {noi['amount'] + abs(cap):,.0f}"
        noi["amount"] += abs(cap)
    notes.append(msg + " (capital items are not operating expenses)")
    mappings.append({"label": " + ".join(lbl for lbl, _ in capital), "line_code": "capital",
                     "note": "taken out of total opex and added back to NOI: capital items, not operating expenses"})


def statement_rows(prop: StatementProposal, pc: PeriodChoice, *, occupancy: float | None, unit_kernel: bool,
                   stmt_file: str, notes: list[str], mappings: list[dict[str, Any]]) -> list[OperationsRow]:
    """Operations rows for the chosen period: engine codes only, same-code lines combined, memo and below-NOI lines
    left out (listed in the report).

    Amounts keep their printed sign, so a credit inside a category nets against it (insurance 10,000 + refund
    (1,200) -> 8,800).  Deduction lines are positive magnitudes (consumers subtract them).  A revenue or expense code
    whose lines net below zero is written negative, as printed, and noted; the engine projects it like any other line
    (a negative amount grown at its rate)."""
    k = pc.index
    merged: OrderedDict[LineCode, dict[str, Any]] = OrderedDict()
    capital: list[tuple[str, float]] = []
    for ln in prop.lines:
        amt = ln.amounts[k]
        if ln.mapping_note:
            mappings.append({"label": ln.label, "line_code": ln.line_code, "note": ln.mapping_note})
        if amt is None:
            continue
        if ln.line_code == "memo":
            notes.append(f"statement line {ln.label!r} ({amt:,.0f}) is a memo / subtotal the engine has no code for: not written")
            continue
        code = LineCode(ln.line_code)
        if code in BELOW_NOI:
            notes.append(f"statement line {ln.label!r} ({amt:,.0f}) is below NOI ({code.value}): not written")
            if code in CAPITAL_CODES:
                capital.append((ln.label, amt))
            continue
        m = merged.setdefault(code, {"labels": [], "amount": 0.0, "rec": []})
        m["labels"].append(ln.label)
        m["amount"] += abs(amt) if code in DEDUCTION_CODES else amt
        m["rec"].append(ln.recoverable)
    _capital_out_of_opex(merged, capital, notes, mappings)
    rows = []
    for code, m in merged.items():
        sec = section_of(code)
        if m["amount"] < 0 and code not in NON_SUMMED and sec in (Section.REVENUE, Section.OPEX):
            notes.append(f"statement {code.value} ({' + '.join(m['labels'])}) nets to {m['amount']:,.0f}: a credit "
                         "larger than the category; written negative as printed")
        if len(m["labels"]) > 1:
            mappings.append({"label": " + ".join(m["labels"]), "line_code": code.value,
                             "note": f"{len(m['labels'])} statement lines combined into one {code.value} row"})
        rec = None
        if sec is Section.OPEX:
            if unit_kernel:
                rec = False
            elif all(r is not None for r in m["rec"]):
                rec = any(m["rec"])
        label = clean_label(" and ".join(clean_label(x) for x in m["labels"]))
        rows.append(OperationsRow(period_start=pc.start, period_end=pc.end, period_type=PeriodType.ACTUAL, line_code=code,
                                  line_label=label, section=sec, amount=round(m["amount"], 2), recoverable=rec,
                                  occupancy_pct=round(occupancy, 4) if occupancy is not None else None))
    return rows


def statement_checks(rows: list[OperationsRow], doc: str, period: str) -> list[TieCheck]:
    """V-IN-20 arithmetic (``statement_arithmetic``), at the V-IN-20 warn threshold."""
    return [TieCheck(doc, g.check, g.reported, g.computed, STATEMENT_TOL, period=period)
            for g in statement_arithmetic(rows)]


# ---------------------------------------------------------------- history (app store tables, avm.store.history)


def roll_history(file: str, sha: str, as_of_date: str | None, entries: list[RentRollEntry], *, nra_sf: float | None,
                 unit_mode: bool) -> dict[str, Any]:
    """One rent roll's snapshot and, for leased property types, its tenants (2026-11-22, user: "I want tenants from
    rent rolls if not residential or storage").  Figures are added up from MetIQ's rows, never re-read."""
    fig = figures(entries)
    if unit_mode:
        occupancy = fig.occupied_count / fig.unit_count if fig.unit_count else None
    else:
        denom = max(nra_sf or 0.0, fig.total_sf)
        occupancy = min(1.0, fig.occupied_sf / denom) if denom else None
    snap = {"file_sha256": sha, "file_name": file, "as_of_date": as_of_date, "nra_sf": nra_sf,
            "total_sf": round(fig.total_sf, 2), "occupied_sf": round(fig.occupied_sf, 2),
            "unit_count": fig.unit_count if unit_mode else None,
            "occupied_units": fig.occupied_count if unit_mode else None,
            "occupancy": round(occupancy, 6) if occupancy is not None else None,
            "inplace_rent_annual": round(fig.inplace_annual, 2), "row_count": len(entries)}
    tenants: list[dict[str, Any]] = []
    if not unit_mode:
        for e in entries:
            vacant = e.status != "occupied"
            annual = 0.0 if vacant else _annual(e)
            psf = None if vacant else (e.rent_psf_year if e.rent_psf_year is not None else
                                       (annual / e.area_sf if e.area_sf else None))
            tenants.append({"row_no": e.row_no, "suite_id": e.suite_id, "tenant_name": e.tenant_name or None,
                            "status": e.status, "space_type": e.space_type or None, "area_sf": e.area_sf,
                            "lease_start": e.lease_start.isoformat() if e.lease_start else None,
                            "lease_exp": e.lease_exp.isoformat() if e.lease_exp else None,
                            "rent_annual": round(annual, 2), "rent_psf_year": round(psf, 4) if psf is not None else None,
                            "recovery_structure": e.recovery_structure or None, "recovery_type": e.recovery_type or None,
                            "market_rent_psf_year": e.market_rent_psf_year})
    return {"snapshot": snap, "tenants": tenants}


def period_totals(rows: list[Any]) -> tuple[float, float, float, bool]:
    """One statement column's (EGI, total opex, NOI, whether the statement prints NOI): its own totals when it prints
    them, else added up from its lines (a deduction line subtracts from revenue)."""
    sub = {r.line_code: r.amount for r in rows if r.line_code in NON_SUMMED}
    rev = sum((-r.amount if r.line_code in DEDUCTION_CODES else r.amount) for r in rows
              if r.section is Section.REVENUE and r.line_code not in NON_SUMMED)
    rev -= sum(r.amount for r in rows if r.section is not Section.REVENUE and r.line_code in DEDUCTION_CODES)
    opx = sum(r.amount for r in rows if r.section is Section.OPEX and r.line_code not in NON_SUMMED)
    egi = sub.get(LineCode.EGI, rev)
    tot = sub.get(LineCode.TOTAL_OPEX, opx)
    noi = sub.get(LineCode.NOI, egi - tot)
    return egi, tot, noi, LineCode.NOI in sub


def statement_history(file: str, sha: str, prop: StatementProposal, *, unit_mode: bool) -> list[dict[str, Any]]:
    """Every dated column of one statement: its lines (as the valuation reads them) and EGI / opex / NOI (the
    statement's own totals when it prints them, else added up from the lines).  Undated columns are left out."""
    out = []
    for k, per in enumerate(prop.periods):
        end, months = per.end_date, per.months or 0
        if end is None or not 1 <= months <= 12:
            continue
        pc = PeriodChoice(k, _year_start(end, months), end, per.label, True, "")
        rows = statement_rows(prop, pc, occupancy=None, unit_kernel=unit_mode, stmt_file=file, notes=[], mappings=[])
        if not rows:
            continue
        egi, tot, noi, noi_stated = period_totals(rows)
        out.append({"file_sha256": sha, "file_name": file, "col": k, "label": per.label, "period_start": pc.start.isoformat(),
                    "period_end": end.isoformat(), "months": months, "basis": getattr(per, "basis", "unknown"),
                    "egi": round(egi, 2), "opex": round(tot, 2), "noi": round(noi, 2),
                    "noi_stated": noi_stated,
                    "lines": [{"line_code": r.line_code.value, "line_label": r.line_label, "section": r.section.value,
                               "amount": r.amount} for r in rows]})
    return out


def appraisal_history(draft: dict[str, Any] | None, file_name: str | None = None) -> dict[str, Any] | None:
    """The appraisal's headline figures (as read, never checked); ``file_name`` is the uploaded file's name (the
    extract itself carries no top-level source file)."""
    if not draft or not draft.get("appraisal_sha256"):
        return None

    def v(name: str) -> Any:
        f = draft.get(name)
        return f.get("value") if isinstance(f, dict) else None
    return {"file_sha256": draft["appraisal_sha256"], "file_name": file_name or draft.get("source_file"),
            "date_of_value": v("effective_date"), "appraiser": v("appraiser"), "value_as_is": v("value_as_is"),
            "value_as_stabilized": v("value_as_stabilized"), "cap_rate": v("cap_rate"),
            "discount_rate": v("discount_rate"), "exit_cap_rate": v("exit_cap_rate"), "noi": v("noi"),
            "egi": v("egi"), "total_opex": v("total_opex"), "occupancy": v("occupancy"), "nra_sf": v("nra_sf")}


def schedule_suites(rr_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The leased rent-roll suites as the schedule read is told about them (id, tenant, area, monthly rent, dates)."""
    out = []
    for r in rr_rows:
        if r.get("tenant_name") == "VACANT":
            continue
        try:
            rent = RentRollRow.model_validate({k: r.get(k) for k in RR_HEADER}).normalized_annual_rent() / 12.0
        except ValueError:
            rent = None
        out.append({"suite_id": str(r["suite_id"]), "tenant_name": r.get("tenant_name"), "area_sf": r.get("area_sf"),
                    "monthly_rent": round(rent, 2) if rent else None,
                    "lease_start": str(r["lease_start"]) if r.get("lease_start") else None,
                    "lease_exp": str(r["lease_exp"]) if r.get("lease_exp") else None})
    return out


def read_schedule(ai: Any, src: Path, suites: list[dict[str, Any]], notes: list[str]) -> dict[str, Any] | None:
    """MetIQ's read of the rent roll's printed schedules (``AiReader.rent_schedule``), or a document JSON's
    ``schedule``; ``None`` when the reader has no schedule read."""
    fn = getattr(ai, "rent_schedule", None)
    if not callable(fn):
        return None
    if src.suffix.lower() == ".pdf":
        pdf, pages = read_pdf(src)
        sha = file_sha256(src)
    else:
        raw = read_file(src)
        pdf, pages, sha = None, rent_roll_pages(raw), raw.sha256
    return fn(pages=pages, sha=sha, suites=suites, pdf=pdf)


def schedule_from_read(prop: ScheduleProposal, rr_rows: list[dict[str, Any]], sha: str | None,
                       source: str | None) -> RentSchedule:
    """MetIQ's schedule read as ``rent_schedule/{loan}.json`` (``RentSchedule``).  Arithmetic only: a dollar charge
    printed for several suites is split between them by area (a per-SF charge applies to each as printed)."""
    area = {str(r["suite_id"]): float(r.get("area_sf") or 0.0) for r in rr_rows}
    steps, ends = [], []
    for c in prop.charges:
        sids = [x for x in c.suite_ids if x in area]
        if not sids or len(sids) < len(c.suite_ids):
            continue  # a suite not on the roll: its split would be wrong, so the charge is left out
        tot = sum(area[x] for x in sids)
        for x in sids:
            k = 1.0 if c.basis.startswith("psf") or len(sids) == 1 else (area[x] / tot if tot > 0 else 1.0 / len(sids))
            note = c.note
            if len(sids) > 1 and not c.basis.startswith("psf"):
                note = (note + "; " if note else "") + (f"printed for suites {', '.join(sids)} together: "
                                                        f"{k:.2%} of it by area")
            steps.append(ScheduleStep(suite_id=x, kind=c.kind, code=c.code or None, start=c.start, end=c.end,
                                      amount=c.amount if k == 1.0 else round(c.amount * k, 2),
                                      basis=RentBasis(c.basis), status=c.status, page=c.page, quote=c.quote or None,
                                      note=note or None))
    for e in prop.lease_through:
        for x in e.suite_ids:
            if x in area:
                ends.append(ScheduleLeaseEnd(suite_id=x, through=e.through, status=e.status, quote=e.quote or None,
                                             note=e.note or None))
    return RentSchedule(steps=tuple(steps), lease_through=tuple(ends), source_file=source, file_sha256=sha)



def mla_needs_match(profiles: list[dict[str, Any]]) -> bool:
    """Whether the space-type join cannot place the profiles on their own (2026-11-26): a suite, tenant, floor or size
    scope, or two cash-flow profiles of one leased space type.  Narrative conclusions and unit-type profiles (joined by
    the unit type label, as before) are not counted."""
    if any(p.get("scope") in ("suite", "tenant", "floor", "size_band") for p in profiles):
        return True
    types = [p.get("space_type") for p in profiles
             if p.get("basis") != "conclusion" and p.get("scope") != "unit_type" and p.get("space_type")]
    return len(types) != len(set(types))


def _prepare_mla_match(ai: Any, mla_hist: dict[str, Any], rr_rows: list[dict[str, Any]], app_sha: str | None,
                       rr_sha: str, warnings: list[Any], rr_file: str, notes: list[str]) -> dict[str, Any]:
    """The rent roll's suites matched to the MLA profiles: MetIQ's match read when the join cannot place them (a
    document JSON's ``mla_match`` first); otherwise no rows (the join places them).  A refused read warns."""
    if not mla_needs_match(mla_hist["profiles"]):
        return {"source": "space_type_join", "ai_run_id": None, "rows": [],
                "note": "the space-type join places every profile"}
    suites = [{"suite_id": str(r["suite_id"]), "tenant_name": r.get("tenant_name"), "area_sf": r.get("area_sf"),
               "space_type": str(r.get("unit_type") or ""), "floor": "", "vacant": r.get("tenant_name") == "VACANT"}
              for r in rr_rows]
    fn = getattr(ai, "match_mla", None)
    try:
        got = fn(profiles=mla_hist["profiles"], assignments=mla_hist.get("assignments") or [], suites=suites,
                 sha=rr_sha) if callable(fn) else None
    except Exception as e:  # noqa: BLE001 - the match never stops a prepare
        got = None
        warnings.append(PrepWarning("APP-MLA-MATCH-UNREAD", f"the suites were not matched to the appraisal's leasing "
                                    f"profiles ({type(e).__name__}: {str(e)[:200]}); the profiles are placed by space "
                                    "type, and suites with no profile use the appraisal average", rr_file))
        return {"source": "none", "ai_run_id": None, "rows": [], "note": "not matched"}
    if got is None:
        notes.append("MLA profiles: no match read (MetIQ off for this run); placed by space type")
        return {"source": "space_type_join", "ai_run_id": None, "rows": [], "note": "no match read"}
    rows = [dict(r) for r in (got.get("proposal") or {}).get("rows") or ()]
    source = "document_json" if got.get("given") else "metiq"
    notes.append(f"MLA profiles: {len(rows)} suites matched ({source})")
    return {"source": source, "ai_run_id": got.get("ai_run_id"), "note": (got.get("proposal") or {}).get("note") or "",
            "rows": rows}


def mla_legacy_entries(prop: dict[str, Any]) -> list[dict[str, Any]]:
    """The v1 ``entries`` view of a v2 proposal (2026-11-26), written beside the profiles so the readers of the v1
    shape keep their figures: one entry per whole-term term of each profile (lease-year steps are left out).  The
    profile's label is the space type label ("" for a whole-property profile), its space type the space type."""
    labels = {p["profile_id"]: p for p in prop.get("profiles") or ()}
    out: list[dict[str, Any]] = []
    for t in prop.get("terms") or ():
        if t.get("from_year") or t.get("to_year"):
            continue
        p = labels.get(t["profile_id"], {})
        label = "" if p.get("scope") == "property" else str(p.get("label") or "")
        out.append({"space_type_label": label, "space_type": str(p.get("space_type") or ""), "name": t["name"],
                    "value": t.get("value"), "text": t.get("text") or "", "unit": t.get("unit") or "text",
                    "page": t.get("page"), "quote": t.get("quote") or ""})
    return out


def _mla_usable(got: dict[str, Any] | None) -> bool:
    """A read that carries profiles or terms (the MLA fallback is taken only from such a read; 2026-11-27)."""
    prop = (got or {}).get("proposal") or {}
    return bool(prop.get("profiles") or prop.get("terms"))


def appraisal_mla_doc(got: dict[str, Any], app_sha: str, rel_pdf: str, *, source_kind: str = "appraisal") -> dict[str, Any]:
    """``origination/appraisal_mla.json`` (``avm.appraisal_mla.v2``, 2026-11-26): the appraisal's market leasing
    assumptions as MetIQ read them, or a stored v1-v3 read adapted: profiles (one per MLA column or category, or a
    narrative conclusion), their terms (by lease year when stepped) and the tenants or suites tied to them.  As
    stated, never checked.  Read by ``avm.ingest.mla.load_mla``; the profiles set the leasing terms only when the
    toggles say so (2026-11-26)."""
    prop = got.get("proposal") or {}
    # ``appraisal_sha256`` is the sha of the document the MLAs were read from (the appraisal, or the final transaction
    # memo when ``source_kind`` says so; 2026-11-27)
    return {"format": "avm.appraisal_mla.v2", "appraisal_sha256": app_sha, "source_file": rel_pdf,
            "source_kind": source_kind,
            "ai_run_id": got.get("ai_run_id"), **({"given": got["given"]} if got.get("given") else {}),
            "read": True, "found": bool(prop.get("found")), "note": prop.get("note") or "",
            "profiles": list(prop.get("profiles") or ()), "terms": list(prop.get("terms") or ()),
            "assignments": list(prop.get("assignments") or ()),
            "entries": mla_legacy_entries(prop)}  # the v1 view, for readers not yet on the profiles


def is_loan_id(text: str) -> bool:
    """Letters, digits, underscore and hyphen only (``LOAN_ID_PATTERN``, checked without a regular expression)."""
    return bool(text) and all(c in _LOAN_ID_CHARS for c in text)


_LOAN_ID_CHARS = frozenset(string.ascii_letters + string.digits + "_-")


def cross_tolerance(start: date, end: date, as_of: date) -> tuple[float, str]:
    """Rent roll vs statement tolerance: CROSS_TOL plus RENT_GROWTH_ALLOWANCE a year from the statement period's
    midpoint to the as-of date (rent roll taken as current at the as-of date), capped at MAX_GAP_YEARS."""
    mid = start + (end - start) / 2
    gap = min(max(years_between(mid, as_of), 0.0), MAX_GAP_YEARS)
    tol = CROSS_TOL + RENT_GROWTH_ALLOWANCE * gap
    return tol, (f"tolerance {tol:.1%} = {CROSS_TOL:.0%} + {RENT_GROWTH_ALLOWANCE:.0%} a year for {gap:.2f} years "
                 "from the statement midpoint to the as-of date")


# ---------------------------------------------------------------- model tie-out vs code


def compare_model(model: tuple[TieOutCheck, ...], code: list[TieCheck], doc: str, warnings: list[PrepWarning],
                  checks_out: list[TieCheck], period_label: str | None = None, *,
                  explained: frozenset[str] = frozenset()) -> None:
    """Record the model's tie-outs and warn where the model's verdict disagrees with the code's. ``explained``: checks
    where the code ties by counting units the model leaves out by rule (parking, non-revenue)."""
    by = {c.check: c for c in code}
    for t in model:
        if period_label is not None and t.period and t.period.strip().casefold() != period_label.strip().casefold():
            continue
        checks_out.append(TieCheck(doc, t.check, t.stated, t.recomputed, 0.0, by="model", period=t.period, note=t.note,
                                   ties=t.ties))
        c = by.get(t.check)
        if c is None or c.ties is None:
            continue
        # a model reporting a gap the code explains (2026-11-20: R10's printed 765 units include 275 parking spaces the
        # code counts back in) is expected
        if bool(t.ties) != bool(c.ties) and not (c.ties and t.check in explained):
            warnings.append(PrepWarning(
                "MODEL-TIE-DISAGREES",
                f"{t.check}: the model reports ties={t.ties} but the code check says ties={c.ties}"
                + (f" (model note: {t.note[:200]})" if t.note else ""), doc, c.stated, c.recomputed, c.difference))


def warn_failed(checks: list[TieCheck], code: str, warnings: list[PrepWarning],
                why: dict[str, str] | None = None) -> None:
    """``why``: MetIQ's own tie-out note per check, shown so a reviewer can tell a definitional gap from a misread."""
    for c in checks:
        if c.by == "code" and c.ties is False:
            explain = (why or {}).get(c.check, "")
            warnings.append(PrepWarning(code, f"{c.check}{' ' + c.period if c.period else ''}: stated {_fmt_msg(c.stated, c.check)} vs "
                                        f"recomputed {_fmt_msg(c.recomputed, c.check)}" + (f" ({c.note})" if c.note else "")
                                        + (f"; MetIQ: {explain[:400]}" if explain else ""),
                                        c.document, c.stated, c.recomputed, c.difference))


# ---------------------------------------------------------------- appraisal


def split_address(text: str) -> tuple[str, str, str, str] | None:
    """``(street, city, ST, zip)`` from MetIQ's one-line address "street, city, ST 12345[-6789]", else None.  Plain
    string code (2026-11-21: no regular expressions); MetIQ should give the parts itself at the next appraisal prompt
    change."""
    parts = [x.strip() for x in str(text or "").split(",")]
    if len(parts) < 3 or not parts[0] or not parts[-2]:
        return None
    tail = parts[-1].split()
    if len(tail) != 2:
        return None
    st, zp = tail
    z5 = zp.split("-")[0]
    if not (len(st) == 2 and st.isascii() and st.isalpha() and st.isupper() and len(z5) == 5 and z5.isdigit()):
        return None
    return ", ".join(parts[:-2]), parts[-2], st, z5
def _placeholder_prov(rel_pdf: str, sha: str, raw: str, derived: bool = False) -> dict[str, Any]:
    return {"source_type": "derived" if derived else "appraisal", "source_file": rel_pdf, "file_sha256": sha,
            "locator": "none", "raw_text": raw, "extracted_by": "deterministic" if derived else "manual",
            "ai_extracted": False}


# ---------------------------------------------------------------- overwrite guard


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


def recorded_shas(root: Path, loan_id: str) -> tuple[dict[str, set[str]], set[str]]:
    """``{relpath: {sha256 written by prepare}}`` and the loans.csv rows prepare wrote, from every batch's report."""
    files: dict[str, set[str]] = {}
    rows: set[str] = set()
    bdir = root / "batches"
    if not bdir.is_dir():
        return files, rows
    for rep in bdir.glob(f"*/prepare/{loan_id}/report.json"):
        try:
            data = json.loads(rep.read_text())
        except (OSError, ValueError):
            continue
        for w in data.get("written", []):
            if isinstance(w, dict) and isinstance(w.get("path"), str) and isinstance(w.get("sha256"), str):
                files.setdefault(w["path"], set()).add(w["sha256"])
        if isinstance(data.get("loans_csv_row"), str):
            rows.add(data["loans_csv_row"])
    return files, rows


@dataclass
class Plan:
    root: Path
    writes: "OrderedDict[str, bytes]" = field(default_factory=OrderedDict)
    unguarded: set[str] = field(default_factory=set)

    def add(self, rel: str, data: bytes, *, guarded: bool = True) -> None:
        """``guarded=False``: loans.csv (shared by the batch's loans; its row is checked by ``merged_loans_csv``) and
        the review workbook (prepare's own output; a reviewer may save it)."""
        self.writes[rel] = data
        if not guarded:
            self.unguarded.add(rel)

    def check(self, recorded: dict[str, set[str]]) -> list[dict[str, str]]:
        """Refuse when any target exists with content prepare did not write (a hand edit or a hand-built file)."""
        out, refused = [], []
        for rel, data in self.writes.items():
            p = self.root / rel
            new = _sha(data)
            if not p.exists():
                out.append({"path": rel, "action": "created", "sha256": new})
                continue
            cur = file_sha256(p)
            if cur == new:
                out.append({"path": rel, "action": "unchanged", "sha256": new})
            elif rel in self.unguarded or cur in recorded.get(rel, set()):
                out.append({"path": rel, "action": "replaced", "sha256": new})
            else:
                refused.append(rel)
        if refused:
            raise PrepareRefused(
                "refused, nothing written: these files exist and were not written by prepare, or were edited by hand "
                "after prepare wrote them: " + ", ".join(refused)
                + ". Prepare never overwrites a hand edit: move or rename the file (or prepare into a new batch) and "
                "run prepare again.")
        return out

    def commit(self) -> None:
        for rel, data in self.writes.items():
            p = self.root / rel
            if not p.exists() or file_sha256(p) != _sha(data):
                atomic_write(p, data)


# ---------------------------------------------------------------- orchestrator


def _check_ids(batch: str, loan_id: str) -> None:
    if not is_batch_label(batch):
        raise PrepareError(f"invalid batch label {batch!r} (1-{MAX_BATCH_LABEL_CHARS} letters, digits, dash, underscore; "
                           "starting with a letter or digit)")
    if not isinstance(loan_id, str) or len(loan_id) > 64 or not is_loan_id(loan_id):
        raise PrepareError(f"invalid loan id {loan_id!r}")


def _given(ai: Any, src: Path, kind: str, notes: list[str]) -> dict | None:
    """The read of ``src`` from its document JSON, when the reader has one (``avm.cli.document_json.GivenReads``)."""
    fn = getattr(ai, "given_read", None)
    if fn is None:
        return None
    try:
        got = fn(file_sha256(src), kind)
    except Exception as e:
        if type(e).__name__ == "ReadRefused":
            raise PrepareRefused(str(e)) from None
        raise
    if got is not None:
        notes.append(f"{kind} {src.name}: read from document JSON {got['given']}; no model call")
    return got


def _read(ai: DocumentReader | None, kind: str, notes: list[str], call: Callable[[DocumentReader], dict]) -> dict:
    if ai is None:
        raise PrepareRefused(f"{kind}: an AI read is needed but no AI reader is configured")
    try:
        out = call(ai)
    except PrepareRefused:
        raise
    except Exception as e:
        if type(e).__name__ == "ReadRefused":
            raise PrepareRefused(str(e)) from None
        raise
    if out.get("given"):
        notes.append(f"{kind}: read from document JSON {out['given']}; no model call")
    elif out.get("reused"):
        notes.append(f"{kind}: reused the stored AI read for this file (run {out.get('ai_run_id')}); no model call")
    return out


def prepare_loan(
    root: Path | str,
    batch: str,
    loan_id: str,
    *,
    as_of: date,
    ai: DocumentReader | None = None,
    approve_extract: Callable[..., Any] | None = None,
    today: date | None = None,
    servicer: str = SERVICER,
    appraisal_date: date | None = None,
    batch_files: bool = True,
    only: Sequence[str] | None = None,
) -> PrepareResult:
    """Prepare ``batches/{batch}`` inputs for ``loan_id`` from ``collateral/{loan_id}/``.  See the module docstring."""
    root = Path(root).resolve()
    _check_ids(batch, loan_id)
    today = today or date.today()
    cdir = root / "collateral" / loan_id
    if not cdir.is_dir() or not any(p.is_file() for p in cdir.iterdir()):
        raise PrepareError(f"no uploaded documents for loan {loan_id} (collateral/{loan_id}/ is empty)")
    bdir = root / "batches" / batch
    pdir = root / "properties" / loan_id
    rep_dir = f"batches/{batch}/prepare/{loan_id}"
    warnings: list[PrepWarning] = []
    notes: list[str] = []
    placeholders: list[Placeholder] = []
    mappings: list[dict[str, Any]] = []
    checks: list[TieCheck] = []
    ai_runs: dict[str, Any] = {}
    plan = Plan(root)

    from avm.ingest.loan_template import is_marked_file

    # ---- classify
    # ``only``: the documents in the property's folder now (a folder batch), so an earlier version of a changed
    # document, or one since removed from the folder, stays saved but is not read for this prepare
    files = sorted((p for p in cdir.iterdir() if p.is_file() and not p.name.startswith(".")
                    and (only is None or p.name in only)), key=lambda p: p.name)
    # our loan terms template is set aside here, before classification: model_kinds drops it too, and the loop below
    # reads a classification for every file, so an unfiltered list would KeyError on it (plan 4.1; 2026-11-25 review)
    files = [p for p in files if not is_marked_file(p)]
    if not files:
        raise PrepareError(f"none of the documents for loan {loan_id} is in collateral/{loan_id}/")
    read: list[dict[str, Any]] = []
    by_kind: dict[str, Path] = {}
    stmt_files: list[Path] = []  # every operating statement: the trailing 12 months may need several (avm.ingest.ttm)
    # the kind of each file: MetIQ reads its first two pages (stored by sha, read once; 2026-11-21, user: "Never use
    # code to try to classify the docs. Just AI.")
    cls = model_kinds(ai, files)
    kinds = {p: (cls[p.name]["doc_type"], f"MetIQ, first two pages: {cls[p.name].get('reason') or ''}".strip())
             for p in files}

    def _doc_date(p: Path) -> date | None:  # MetIQ's as-of date (from the pages, else the file name)
        d = (cls.get(p.name) or {}).get("as_of_date")
        return date.fromisoformat(d) if d else None
    rolls = [p for p in files if kinds[p][0] == "rent_roll"]
    older_rolls: list[Path] = []  # read once for the history tables only (2026-11-22, user: "Over time we add more
    # operating statements and rent rolls"; "I want tenants from rent rolls if not residential or storage")
    if len(rolls) > 1:  # several rent rolls: the most recent on or before the as-of date (MetIQ's date), else the
        # earliest after it; ties go to the newest upload
        on_or_before = [p for p in rolls if (_doc_date(p) or date.min) <= as_of]
        if on_or_before:
            latest = max(on_or_before, key=lambda p: (_doc_date(p) or date.min, p.stat().st_mtime))
        else:
            latest = min(rolls, key=lambda p: (_doc_date(p) or date.max, -p.stat().st_mtime))
        older_rolls = [p for p in rolls if p is not latest]
        files = [latest] + [p for p in files if p is not latest]
    for p in files:
        kind, why = kinds[p]
        used = kind != "other" and (kind not in by_kind or kind == "operating_statement")
        if kind == "operating_statement":
            stmt_files.append(p)
        if used:
            by_kind.setdefault(kind, p)
        elif kind == "rent_roll":
            notes.append(f"{p.name}: another rent roll (as of {_doc_date(p) or 'no date'}); read once for the history "
                         f"tables, the valuation uses {by_kind[kind].name}")
        elif kind != "other":
            warnings.append(PrepWarning("DOC-DUPLICATE", f"{p.name}: a second {kind}; only {by_kind[kind].name} is used",
                                        p.name))
        read.append({"file": p.name, "sha256": file_sha256(p), "kind": kind, "reason": why, "used": used,
                     "as_of_date": cls[p.name].get("as_of_date")})
    for kind in ("appraisal", "operating_statement", "rent_roll"):
        if kind not in by_kind:
            warnings.append(PrepWarning("DOC-MISSING", f"no {kind.replace('_', ' ')} among the uploaded documents", None))

    py_path = pdir / "property.yaml"
    existing_py: PropertyYaml | None = None
    # a property.yaml prepare wrote and nobody edited takes MetIQ's property type (below); one a person wrote or
    # edited is kept as written and wins
    py_ours = py_path.exists() and hashlib.sha256(py_path.read_bytes()).hexdigest() in \
        recorded_shas(root, loan_id)[0].get(f"properties/{loan_id}/property.yaml", set())
    if py_path.exists():
        try:
            existing_py = load_property_yaml(py_path)
        except Exception as e:  # noqa: BLE001
            raise PrepareRefused(f"properties/{loan_id}/property.yaml exists but is not valid: {str(e).splitlines()[0]}") from None
    fy_end = existing_py.fiscal_year_end_month if existing_py else 12

    # ---- appraisal (extract, placeholders later once rent roll / statement are known)
    draft: dict[str, Any] | None = None
    reuse_reviewed = False
    app_parts_rejected: list[str] = []
    extra: dict[str, Any] = {}
    app_file = None
    rel_pdf = f"properties/{loan_id}/origination/appraisal.pdf"
    ex_path = pdir / "origination" / "appraisal_extract.json"
    app_sha = None
    if "appraisal" in by_kind:
        src = by_kind["appraisal"]
        app_file = src.name
        if src.suffix.lower() != ".pdf":
            warnings.append(PrepWarning("APP-NOT-PDF", f"{src.name}: appraisals are read from PDF only; not used", src.name))
        else:
            data = src.read_bytes()
            app_sha = _sha(data)
            plan.add(rel_pdf, data)
            try:
                cur = json.loads(ex_path.read_text()) if ex_path.exists() else None
            except (OSError, ValueError):
                cur = []
            if cur is not None and not isinstance(cur, dict):
                raise PrepareRefused(f"properties/{loan_id}/origination/appraisal_extract.json is not valid: not a JSON "
                                     "object; restore or delete it")
            if cur and cur.get("status") == "reviewed" and cur.get("appraisal_sha256") == app_sha:
                draft, reuse_reviewed = cur, True
                notes.append(f"appraisal: reviewed extract for this PDF already present (reviewed_by "
                             f"{cur.get('reviewed_by')}); reused, not re-extracted")
            else:
                gate = [f for f in extraction_gate(src, ex_path, loan_id=loan_id) if f.severity is Severity.FAIL]
                if gate:
                    raise PrepareRefused("; ".join(f"{f.rule_code} {f.message}" for f in gate))
                app_pdf, pages = read_pdf(src)  # MetIQ reads the appraisal PDF itself
                force = None
                prior_sha = ai.prior_reviewed(loan_id, "appraisal") if ai is not None else None
                if prior_sha is not None and prior_sha != app_sha:
                    force = f"prepare-loan: new appraisal PDF uploaded for loan {loan_id}"
                    warnings.append(PrepWarning("APP-SUPERSEDED", f"a reviewed extract for an earlier appraisal PDF "
                                                f"({prior_sha[:12]}) is superseded and archived", src.name))
                got = _read(ai, "appraisal", notes, lambda r: r.appraisal(
                    loan_id=loan_id, pages=pages, sha=app_sha, rel_pdf=rel_pdf, force_reason=force,
                    pdf=app_pdf))
                ai_runs["appraisal"] = {"ai_run_id": got.get("ai_run_id"), "reused": bool(got.get("reused")),
                                        "not_found": list(got.get("not_found", [])),
                                        **({"given": got["given"]} if got.get("given") else {})}
                app_parts_rejected = list(got.get("parts_rejected") or [])
                if app_parts_rejected:
                    warnings.append(PrepWarning(
                        "APP-PART-UNREAD", f"MetIQ's reply for part of the appraisal was rejected "
                        f"({'; '.join(app_parts_rejected)}); figures on those pages are missing. The read is not stored "
                        "and the extract stays a draft, so the next prepare asks again for those pages only", src.name))
                draft = dict(got["draft"])
                for k in PROPERTY_FIELDS:  # never part of the C.4 extract
                    draft.pop(k, None)
                extra = {k: v for k, v in (got.get("extra") or {}).items() if k in PROPERTY_FIELDS}

    # ---- the appraisal's market leasing assumptions (2026-11-22): a read of its own, also for a reviewed extract;
    # recorded in origination/appraisal_mla.json and the history; its recovery_structure entries set the structure
    # of rolled leases by unit type (2026-11-23), so a new read changes the valuation. A failed read warns.
    mla_hist = None
    mla_match_hist = None
    # 2026-11-27 (user): the final transaction memo (FTM) backs up the appraisal's market leasing assumptions when the
    # appraisal is missing or its MLAs cannot be read (its market rents are the key input; the FTM almost always has them)
    ftm_key = by_kind.get("final_transaction_memo")
    if (app_sha is not None or ftm_key is not None) and ai is not None and callable(getattr(ai, "appraisal_mla", None)):
        mla_rel = f"properties/{loan_id}/origination/appraisal_mla.json"
        got_mla, mla_why = None, "no market leasing assumptions were given for it"
        source = ("appraisal", app_sha, app_file, rel_pdf)
        if app_sha is not None:
            try:
                mla_pdf, mla_pages = read_pdf(by_kind["appraisal"])
                got_mla = ai.appraisal_mla(pages=mla_pages, sha=app_sha, pdf=mla_pdf)
            except Exception as e:  # noqa: BLE001 - the MLA read never stops a prepare (PrepareRefused from read_pdf too)
                mla_why = f"not read ({type(e).__name__}: {e})"
                warnings.append(PrepWarning("APP-MLA-UNREAD", f"the appraisal's market leasing assumptions were not read "
                                            f"({type(e).__name__}: {e})", app_file))
        if not _mla_usable(got_mla) and ftm_key is not None:
            ftm_name = ftm_key.name
            ftm_rel = f"properties/{loan_id}/origination/ftm/final_transaction_memo.pdf"
            try:
                ftm_pdf, ftm_pages = read_pdf(ftm_key)
                ftm_sha = file_sha256(ftm_key)
                got_ftm = ai.appraisal_mla(pages=ftm_pages, sha=ftm_sha, pdf=ftm_pdf, document="final_transaction_memo")
            except Exception as e:  # noqa: BLE001 - a failed FTM read warns; the appraisal's result stands
                got_ftm = None
                warnings.append(PrepWarning("FTM-MLA-UNREAD", f"the final transaction memo's market leasing assumptions "
                                            f"were not read ({type(e).__name__}: {e})", ftm_name))
            else:
                if _mla_usable(got_ftm):
                    got_mla = got_ftm
                    source = ("final_transaction_memo", ftm_sha, ftm_name, ftm_rel)
                    plan.add(ftm_rel, ftm_pdf)  # kept beside the loan's origination files (not found as the appraisal)
                    warnings.append(PrepWarning(
                        "MLA-FROM-FTM", "the appraisal's market leasing assumptions are "
                        + ("not available" if app_sha is None else "not usable") + "; the final transaction memo's "
                        "market rents and leasing assumptions are used instead", ftm_name))
        if got_mla is None and app_sha is not None:
            # an earlier appraisal's file must not stand next to this one (2026-11-22, code review)
            try:
                old_bytes = (root / mla_rel).read_bytes()
                old_sha = json.loads(old_bytes).get("appraisal_sha256")
            except (OSError, ValueError, AttributeError):
                old_bytes, old_sha = None, None
            if old_sha == app_sha:
                plan.add(mla_rel, old_bytes)  # this appraisal's recorded MLA stays (and stays recorded as prepare's)
            elif old_sha is not None:
                plan.add(mla_rel, (json.dumps({"format": "avm.appraisal_mla.v2", "appraisal_sha256": app_sha,
                                               "source_file": rel_pdf, "ai_run_id": None, "read": False,
                                               "found": False, "note": f"this appraisal's {mla_why}",
                                               "profiles": [], "terms": [], "assignments": []}, indent=1)
                                   + "\n").encode())
        else:
            if got_mla is not None:
                mla_doc = appraisal_mla_doc(got_mla, source[1], source[3], source_kind=source[0])
                plan.add(mla_rel, (json.dumps(mla_doc, indent=1) + "\n").encode())
                mla_hist = {"file_sha256": app_sha, "file_name": app_file, "found": mla_doc["found"],
                            "note": mla_doc["note"], "profiles": mla_doc["profiles"], "terms": mla_doc["terms"],
                            "assignments": mla_doc["assignments"]}
                ai_runs["appraisal_mla"] = {"ai_run_id": got_mla.get("ai_run_id"),
                                            "reused": bool(got_mla.get("reused")),
                                            "assumptions": len(mla_doc["terms"]), "source_kind": source[0]}
                if got_mla.get("given"):
                    notes.append(f"appraisal MLA: read from document JSON {got_mla['given']}; no model call")
                elif got_mla.get("reused"):
                    notes.append(f"appraisal MLA: reused the stored AI read for this file (run "
                                 f"{got_mla.get('ai_run_id')}); no model call")
                if got_mla.get("parts_rejected"):
                    warnings.append(PrepWarning(
                        "APP-MLA-PART-UNREAD", "MetIQ's reply for part of the appraisal was rejected "
                        f"({'; '.join(got_mla['parts_rejected'])}); market leasing assumptions on those pages are "
                        "missing; the next prepare asks again for those pages only", app_file))

    # ---- rent roll
    # the property type: property.yaml when a person wrote it, else MetIQ's classification of the documents (appraisal
    # first; 2026-11-21, user: "move any and all classification to AI"), else the batch's loans.csv; never code
    ai_type, ai_subtype, type_doc = loan_property_type(cls, kinds)
    if existing_py and py_ours and ai_type and (ai_type is not existing_py.property_type
                                                or (ai_subtype or None) != existing_py.subtype):
        old = existing_py.property_type.value
        new_lines = {"property_type": f"property_type: {ai_type.value}",
                     "subtype": f"subtype: {json.dumps(ai_subtype) if ai_subtype else 'null'}"
                                + ("   # MetIQ document classification" if ai_subtype else "")}
        py_text = "".join(new_lines[ln.split(":", 1)[0]] + "\n" if ln.split(":", 1)[0] in new_lines else ln
                          for ln in py_path.read_text().splitlines(keepends=True))
        plan.add(f"properties/{loan_id}/property.yaml", py_text.encode())
        existing_py = existing_py.model_copy(update={"property_type": ai_type, "subtype": ai_subtype or None})
        notes.append(f"property.yaml (written by prepare, not edited): property type {old} -> {ai_type.value}"
                     f"{f' ({ai_subtype})' if ai_subtype else ''}, MetIQ's classification of {type_doc}")
    elif existing_py and py_ours:  # kept as is, and recorded again so the next run still knows prepare wrote it
        plan.add(f"properties/{loan_id}/property.yaml", py_path.read_bytes())
    type_hint = existing_py.property_type if existing_py else (ai_type or _batch_type(bdir, loan_id))
    if existing_py and ai_type and ai_type is not existing_py.property_type:
        warnings.append(PrepWarning("PROP-TYPE-DIFFERS", f"property.yaml says {existing_py.property_type.value}; MetIQ "
                                    f"reads {ai_type.value} from {type_doc}. The valuation uses property.yaml; correct "
                                    "it if it is wrong", type_doc))
    parsed: ParsedRentRoll | None = None
    rr_file = None
    sched_hist = None
    if "rent_roll" in by_kind:
        src = by_kind["rent_roll"]
        rr_file = src.name
        got = read_roll(ai, src, loan_id, type_hint, notes)
        rp = RentRollProposal.model_validate(got["proposal"])
        for c in got.get("sheet_cuts") or []:
            warnings.append(PrepWarning(
                "RR-SHEET-TRUNCATED", f"sheet {c.sheet!r}: the sheet is longer than MetIQ is sent ({RR_MAX_ROWS:,} rows or "
                f"{RR_PAGE_CHARS:,} characters of text); MetIQ was sent rows up to R{c.last_row} and {c.rows_left_out:,} "
                "later rows were left out. Check the unit count and the totals against the sheet, or split it", src.name))
        run_id, reused = got.get("ai_run_id"), bool(got.get("reused"))
        for check, pages_sum, groups_sum in got.get("tally") or []:
            tc = TieCheck(src.name, check, pages_sum, groups_sum, 0.0 if check != "page_tally_rent_monthly" else RR_TOL,
                          note="MetIQ's page-by-page counts added up vs its unit-type groups",
                          stated_label="pages added up", recomputed_label="unit-type groups")
            checks.append(tc)
            if tc.ties is False:
                warnings.append(PrepWarning("RR-PAGE-TALLY", f"{check}: the pages add up to {_fmt_msg(pages_sum)} but the "
                                            f"unit-type groups give {_fmt_msg(groups_sum)}; a unit may be missed or counted "
                                            "twice, check the mix against the roll", src.name, pages_sum, groups_sum,
                                            tc.difference))
        if got.get("incomplete"):
            warnings.append(PrepWarning("RR-READ-INCOMPLETE", "the unit-mix read twice came back without MetIQ's "
                                        "own checks; the mix may be missing unit types, check it "
                                        "against the rent roll", src.name))
        kept, n_nr = set_aside_non_revenue(list(rp.rows), type_hint in UNIT_KERNEL_TYPES)
        rp = rp.model_copy(update={"rows": tuple(kept)})
        if n_nr:
            notes.append(f"rent roll: {n_nr:,.0f} non-revenue units (management, super, staff, office, do not rent) set "
                         "aside: no rent, no lease-up; the printed totals include them")
        rows_clean = [e.model_copy(update={"suite_id": _text_cell(e.suite_id, 40) or f"R{e.row_no}",
                                           "tenant_name": _text_cell(e.tenant_name), "unit_type": _text_cell(e.unit_type, 40),
                                           "recovery_type": _text_cell(e.recovery_type, 40)}) for e in rp.rows]
        if type_hint not in UNIT_KERNEL_TYPES:  # a printed term instead of an expiration date (leased suites)
            rows_clean = expiries_from_terms(rows_clean, warnings, src.name)
        stated_map = {s.figure: s.value for s in rp.stated}
        others = [s.value for s in rp.stated if s.figure == "other_units_count" and s.value]
        if len(others) > 1:  # per building (FP480 116, FP530 159): their sum, unless one of them is already that sum
            top = max(others)
            rest = sum(others) - top
            stated_map["other_units_count"] = top if abs(top - rest) < 0.5 else sum(others)
        parsed = ParsedRentRoll(rows_clean, stated_map, "ai", None,
                                model_tie_out=rp.tie_out, ai_run_id=run_id, non_revenue=n_nr)
        ai_runs["rent_roll"] = {"ai_run_id": run_id, "reused": reused,
                                **({"given": got["given"]} if got.get("given") else {})}
        if not got.get("given"):  # a document JSON's read is noted where it is taken (_given)
            notes.append("rent roll: read by the model (MetIQ)")
        if any(e.unit_count for e in parsed.entries):
            notes.append("rent roll is a unit-mix summary: unit and occupied counts come from each type's row")
        if not parsed.entries:
            raise PrepareRefused(f"{src.name}: no unit or suite rows found")
        rr_checks = rent_roll_checks(parsed, src.name)
        checks.extend(rr_checks)
        warn_failed(rr_checks, "RR-TIE", warnings, {t.check: t.note for t in parsed.model_tie_out if t.note})
        if parsed.model_tie_out:
            compare_model(parsed.model_tie_out, rr_checks, src.name, warnings, checks,
                          explained=frozenset({"unit_count"}) if (parsed.non_revenue or parsed.stated.get(
                              "other_units_count")) else frozenset())
        if type_hint in UNIT_KERNEL_TYPES and any(e.unit_count for e in parsed.entries):
            # the property's unit count is its apartments (non-revenue included), never a printed total that mixes in
            # parking or commercial units (2026-11-20: R10 printed 765 with 275 parking spaces)
            apts = figures(parsed.entries).unit_count + parsed.non_revenue
            if extra.get("unit_count") and abs(float(extra["unit_count"]) - apts) >= 0.5:
                notes.append(f"property unit count {apts:,.0f} apartments from the rent roll (the document prints "
                             f"{float(extra['unit_count']):,.0f}, which includes non-apartment units)")
            extra["unit_count"] = apts
            if existing_py and existing_py.unit_count and abs(existing_py.unit_count - apts) >= 0.5:
                warnings.append(PrepWarning("PROP-UNITS-DIFFER", f"property.yaml says {existing_py.unit_count:,} units; "
                                            f"the rent roll has {apts:,.0f} apartments (non-revenue included). The "
                                            "valuation uses the rent roll's mix; correct property.yaml if it is wrong",
                                            src.name, existing_py.unit_count, apts))

    # ---- property facts
    ptype = type_hint
    unit_mode = ptype in UNIT_KERNEL_TYPES
    if ptype is PropertyType.HOTEL:
        # a hotel is valued on its keys, room-night occupancy, ADR and room revenue, which come from the hotel section
        # of a loan package (2026-11-27, user): the documents alone give no hotel inputs, and none are made up
        warnings.append(PrepWarning("HOTEL-NEEDS-PACKAGE", "this is a hotel: its keys, room-night occupancy, ADR and "
                                    "room revenue come from the hotel section of a loan package; without it the loan "
                                    "is flagged (V-IN-60) and not valued. A rent roll is not used for a hotel"))
    nra = existing_py.nra_sf if existing_py else None
    if nra is None and draft and isinstance(draft.get("nra_sf"), dict):
        nra = float(draft["nra_sf"]["value"])
    rr_fig = figures(parsed.entries) if parsed else None
    if nra is None and rr_fig is not None and rr_fig.total_sf > 0:
        nra = rr_fig.total_sf
        placeholders.append(Placeholder(f"properties/{loan_id}/property.yaml", "nra_sf", nra,
                                        "NRA not found in the appraisal: rent roll total square feet"))

    rr_rows: list[dict[str, Any]] = []
    rr_occupancy = None
    if parsed is not None:
        rr_rows = rent_roll_rows(parsed, unit_mode=unit_mode, nra_sf=nra, property_type=ptype, warnings=warnings,
                                 notes=notes, placeholders=placeholders, rr_file=rr_file)
        for r in rr_rows:
            RentRollRow.model_validate({k: r.get(k) for k in RR_HEADER})  # schema check before anything is written
        if unit_mode:
            rr_occupancy = rr_fig.occupied_count / rr_fig.unit_count if rr_fig.unit_count else None
        else:
            leased = sum(r["area_sf"] for r in rr_rows if r["tenant_name"] != "VACANT")
            denom = nra or sum(r["area_sf"] for r in rr_rows)
            rr_occupancy = leased / denom if denom else None
        if rr_occupancy is not None and rr_occupancy > 1:
            warnings.append(PrepWarning("RR-OCC-OVER-100", f"rent roll occupancy {rr_occupancy:.1%} is above 100% (leased "
                                        "area or units exceed the total); capped at 100%, check the rent roll", rr_file,
                                        1.0, round(rr_occupancy, 4), round(rr_occupancy - 1, 4)))
            rr_occupancy = 1.0
        if not unit_mode:
            listed = rr_fig.total_sf
            if nra and nra - listed > CROSS_TOL * nra:  # a roll over the NRA is RR-AREA-OVER-NRA (no row added)
                app_occ = draft.get("occupancy", {}).get("value") if draft and isinstance(draft.get("occupancy"), dict) else None
                explained = app_occ is not None and abs((1 - listed / nra) - (1 - float(app_occ))) <= CROSS_TOL
                if not explained:
                    warnings.append(PrepWarning("RR-NRA", "rent roll suites (leased plus listed vacant) do not cover the "
                                                "NRA; the gap was added as a VACANT row", rr_file, nra, listed, nra - listed))
        rr_csv = _csv_bytes(RR_HEADER, rr_rows)
        plan.add(f"batches/{batch}/rent_roll/{loan_id}.csv", rr_csv)
        # ---- the rent roll's printed rent and recovery schedules (2026-11-23): a read of its own after the rows are
        # final (MetIQ names these suites); leased types only. Written on every prepare, empty when there is none or
        # the read failed, so an earlier roll's schedule never stands next to this one. A failed read warns.
        if rr_file:
            sched = RentSchedule(source_file=rr_file, file_sha256=file_sha256(by_kind["rent_roll"]))
        if rr_file and not unit_mode and ai is not None:
            try:
                got_s = read_schedule(ai, by_kind["rent_roll"], schedule_suites(rr_rows), notes)
            except Exception as e:  # noqa: BLE001 - the schedule read never stops a prepare
                got_s = None
                warnings.append(PrepWarning("RR-SCHEDULE-UNREAD", f"the rent roll's printed rent schedules were not "
                                            f"read ({type(e).__name__}: {str(e)[:300]}); rents escalate at the "
                                            "default rate", rr_file))
            if got_s is not None:
                sp = ScheduleProposal.model_validate(got_s["proposal"])
                sched = schedule_from_read(sp, rr_rows, sched.file_sha256, rr_file)
                ai_runs["rent_schedule"] = {"ai_run_id": got_s.get("ai_run_id"), "reused": bool(got_s.get("reused")),
                                            "charges": len(sp.charges),
                                            **({"given": got_s["given"]} if got_s.get("given") else {})}
                if sp.found:
                    notes.append(f"rent schedule: {len(sp.charges)} printed charges, {len(sp.lease_through)} later lease "
                                 f"ends read" + (f" ({sp.note})" if sp.note else ""))
                if got_s.get("parts_rejected"):
                    warnings.append(PrepWarning("RR-SCHEDULE-PART-UNREAD", "MetIQ's schedule reply for part of the rent "
                                                f"roll was rejected ({'; '.join(got_s['parts_rejected'])}); charges on "
                                                "those pages are missing", rr_file))
            sched_hist = {"file_sha256": sched.file_sha256, "file_name": rr_file, "rows": [
                *({"suite_id": x.suite_id, "kind": x.kind, "code": x.code, "start": x.start.isoformat(),
                   "amount": x.amount, "basis": x.basis.value, "status": x.status, "page": x.page, "quote": x.quote,
                   "note": x.note} for x in sched.steps),
                *({"suite_id": x.suite_id, "kind": "lease_through", "start": x.through.isoformat(), "basis": "",
                   "status": x.status, "quote": x.quote, "note": x.note} for x in sched.lease_through)]}
        if rr_file:  # every prepare of a roll writes it (empty when not read): an earlier one never lingers
            plan.add(f"batches/{batch}/rent_schedule/{loan_id}.json",
                     (sched.model_dump_json(indent=1, exclude_none=True) + "\n").encode())
        # ---- the rent roll's suites matched to the appraisal's MLA profiles (MLA v2, 2026-11-26): MetIQ places each
        # suite only when the space-type join cannot (several profiles of one space type, or a suite / floor / size
        # scope); written on every prepare of a roll that has a v2 read (empty rows when the join places them all)
        if rr_file and mla_hist is not None and mla_hist.get("profiles"):
            mla_match_hist = _prepare_mla_match(ai, mla_hist, rr_rows, app_sha, file_sha256(by_kind["rent_roll"]),
                                                warnings, rr_file, notes)
            # the file batch.py reads: batches/{batch}/standardized/{loan}/mla_match.json (avm.mla_match.v1).  Its
            # rent_roll_sha256 is the sha of the CSV just written (batch.py hashes that file), not the source document
            plan.add(f"batches/{batch}/standardized/{loan_id}/mla_match.json",
                     (json.dumps({"schema": "avm.mla_match.v1", "appraisal_sha256": app_sha,
                                  "rent_roll_sha256": hashlib.sha256(rr_csv).hexdigest(), "source": mla_match_hist["source"],
                                  "ai_run_id": mla_match_hist.get("ai_run_id"), "note": mla_match_hist["note"],
                                  "rows": mla_match_hist["rows"]}, indent=1) + "\n").encode())

    # ---- history: every rent roll (each read once), for avm.store.history; never feeds the valuation
    sha_of = {r["file"]: r["sha256"] for r in read}
    history: dict[str, Any] = {"rent_rolls": [], "statement_periods": [], "appraisal": None}
    if parsed is not None and rr_file:
        history["rent_rolls"].append(roll_history(rr_file, sha_of[rr_file], (cls.get(rr_file) or {}).get("as_of_date"),
                                                  list(parsed.entries), nra_sf=nra, unit_mode=unit_mode))
    for src in older_rolls:
        try:
            got_h = read_roll(ai, src, loan_id, type_hint, [])
            rp_h = RentRollProposal.model_validate(got_h["proposal"])
        except Exception as e:  # noqa: BLE001 - a history read never stops the valuation's prepare
            warnings.append(PrepWarning("RR-HISTORY-UNREAD", f"{src.name}: older rent roll not read for the history "
                                        f"tables ({type(e).__name__}: {str(e)[:200]})", src.name))
            continue
        kept_h, _ = set_aside_non_revenue(list(rp_h.rows), unit_mode)
        ents = [e.model_copy(update={"suite_id": _text_cell(e.suite_id, 40) or f"R{e.row_no}",
                                     "tenant_name": _text_cell(e.tenant_name)}) for e in kept_h]
        if not unit_mode:
            ents = expiries_from_terms(ents)
        history["rent_rolls"].append(roll_history(src.name, sha_of[src.name], (cls.get(src.name) or {}).get("as_of_date"),
                                                  ents, nra_sf=nra, unit_mode=unit_mode))
        ai_runs.setdefault("rent_roll_history", []).append({"file": src.name, "ai_run_id": got_h.get("ai_run_id"),
                                                             "reused": bool(got_h.get("reused"))})

    # ---- operating statement
    ops_rows: list[OperationsRow] = []
    stmt_prop: StatementProposal | None = None
    pc: PeriodChoice | None = None
    stmt_file = None
    ttm: TtmResult | None = None
    if stmt_files:
        props: list[tuple[str, StatementProposal]] = []
        ai_runs["operating_statement"] = []
        for src in stmt_files:
            st_pdf = None
            sha = file_sha256(src)
            given = _given(ai, src, "operating_statement", notes)
            if given is not None:
                got = given
            elif src.suffix.lower() == ".pdf":
                st_pdf, pages = read_pdf(src)
                sha = _stmt_key(sha, pdf=True, units=unit_mode)
            else:
                try:
                    raw = read_file(src)
                except Exception as e:  # noqa: BLE001
                    raise PrepareRefused(f"{src.name}: unreadable statement ({type(e).__name__})") from None
                pages, cuts = statement_pages(raw)
                sha = _stmt_key(sha, units=unit_mode)
                for c in cuts:
                    warnings.append(PrepWarning(
                        "OPS-SHEET-TRUNCATED", f"sheet {c.sheet!r}: more than {STATEMENT_PAGE_CHARS:,} characters of text; "
                        f"MetIQ was sent rows up to R{c.last_row} and {c.rows_left_out:,} later rows were left out. "
                        "Check the statement lines and periods against the sheet, or split it", src.name))
                hidden = [s.name for s in raw.sheets if s.state != "visible"]
                if hidden:
                    notes.append(f"operating statement {src.name}: hidden sheet(s) {', '.join(map(repr, hidden))} sent "
                                 "to MetIQ marked (hidden)")
                if len(raw.sheets) > 1:
                    notes.append(f"operating statement {src.name}: {len(raw.sheets)} sheets read as one document "
                                 f"(pages 1-{len(raw.sheets)}: {', '.join(repr(s.name) for s in raw.sheets)})")
            if given is None:
                got = _read(ai, "operating_statement", notes, lambda r, pages=pages, sha=sha, st_pdf=st_pdf: r.table(
                    "operating_statement", loan_id=loan_id, pages=pages, sha=sha, pdf=st_pdf, unit_property=unit_mode))
            prop = deduction_magnitudes(StatementProposal.model_validate(got["proposal"]))
            prop, filled = fill_period_dates(prop, (cls.get(src.name) or {}).get("periods") or [])
            if filled:
                notes.append(f"operating statement {src.name}: from the document classification (the statement "
                             f"read left them blank): {'; '.join(filled)}")
            skipped = [per.label for per in prop.periods if per.basis in ("actual", "unknown")
                       and (per.end_date is None or not (per.months and 1 <= per.months <= 12))]
            if skipped:
                warnings.append(PrepWarning("OPS-PERIOD-UNDATED", f"{src.name}: MetIQ gave no end date or no length "
                                            f"for {', '.join(repr(x) for x in skipped)}; not used for the trailing 12 "
                                            "months", src.name))
            if prop.scale != 1:
                prop = prop.model_copy(update={"lines": tuple(ln.model_copy(update={"amounts": tuple(
                    None if a is None else a * prop.scale for a in ln.amounts)}) for ln in prop.lines)})
                notes.append(f"operating statement {src.name}: amounts printed in {'thousands' if prop.scale == 1000 else 'millions'}"
                             f" ({prop.scale_quote!r}); multiplied by {prop.scale:,.0f}")
            for k in range(len(prop.periods)):
                prop = repair_base_rent(prop, k, warnings, src.name)
            if len(prop.properties) > 1:
                warnings.append(PrepWarning(
                    "OPS-MULTI-PROPERTY", f"the statement covers {len(prop.properties)} properties "
                    f"({'; '.join(prop.properties[:10])}); MetIQ was asked to read a combined statement or else the "
                    "first property only. Check that the operations rows are this loan's collateral", src.name))
            for label, code, pgs in repeated_subtotals(prop):
                warnings.append(PrepWarning(
                    "OPS-PERIOD-REPEATED", f"{label}: {code} is read from {len(pgs)} pages/sheets "
                    f"({', '.join(map(str, pgs))}) for the same period, so their lines would be added together; check "
                    "that one period is not taken from two tabs", src.name))
            props.append((src.name, prop))
            ai_runs["operating_statement"].append({"file": src.name, "ai_run_id": got.get("ai_run_id"),
                                                   "reused": bool(got.get("reused")),
                                                   **({"given": got["given"]} if got.get("given") else {})})
            history["statement_periods"].extend(statement_history(src.name, sha_of[src.name], prop, unit_mode=unit_mode))
        ttm = build_ttm(props, as_of, fy_end)
        if ttm is None:  # no dated column anywhere: the first statement, undated-label rules (choose_period)
            stmt_file, stmt_prop = props[0]
            pc = choose_period(stmt_prop, as_of, fy_end, rr_fig.inplace_annual if rr_fig else None, stmt_file, warnings)
            for f, _ in props[1:]:
                warnings.append(PrepWarning("DOC-DUPLICATE", f"{f}: statement periods are not dated; only {stmt_file} "
                                            "is used", f))
            compare_to = [(stmt_file, stmt_prop, pc.index, pc.label)]
        else:
            stmt_file = ", ".join(sorted({c.file for c, _ in ttm.parts}))
            stmt_prop = ttm.proposal
            pc = PeriodChoice(0, ttm.start, ttm.end, ttm.label, True,
                              f"most recent 12 months the statements support ({ttm.describe()})")
            for code, msg in ttm.warnings:
                warnings.append(PrepWarning(code, msg, stmt_file))
            notes.extend(ttm.notes)
            notes.append(f"statement base period {ttm.label}: {ttm.describe()}")
            used_files = {c.file for c, _ in ttm.parts}
            for f, _ in props:
                if f not in used_files:
                    notes.append(f"operating statement {f}: no period needed for the trailing 12 months; not used")
            compare_to = [(c.file, props[c.src][1], c.k, c.label) for c, _ in ttm.parts]
        # each statement column used is checked on its own (its own arithmetic and the model's tie-out)
        for f, prop, k, label in compare_to:
            col_pc = PeriodChoice(k, pc.start, pc.end, label, True, "")
            col_rows = statement_rows(prop, col_pc, occupancy=None, unit_kernel=unit_mode, stmt_file=f, notes=[],
                                      mappings=[])
            s_checks = statement_checks(col_rows, f, label)
            checks.extend(s_checks)
            warn_failed(s_checks, "OPS-TIE", warnings)
            compare_model(prop.tie_out, s_checks, f, warnings, checks, period_label=label)
        ops_rows = statement_rows(stmt_prop, pc, occupancy=rr_occupancy, unit_kernel=unit_mode, stmt_file=stmt_file,
                                  notes=notes, mappings=mappings)
        if not ops_rows:
            raise PrepareRefused(f"{stmt_file}: no statement lines could be read for {pc.label}")
        if ttm is not None and ttm.method != "annual":  # the combined rows tie when each column ties (linear)
            t_checks = statement_checks(ops_rows, stmt_file, pc.label)
            checks.extend(t_checks)
            warn_failed(t_checks, "OPS-TIE", warnings)
        plan.add(f"batches/{batch}/operations/{loan_id}.csv",
                 _csv_bytes(OPS_HEADER, [r.model_dump(mode="json") for r in ops_rows]))

    # ---- cross-document checks (warn, never block; the appraisal is taken as stated, never checked)
    cross: list[TieCheck] = []
    app_occ = float(draft["occupancy"]["value"]) if draft and isinstance(draft.get("occupancy"), dict) else None
    # the occupancy row as MetIQ coded it (line code ``occupancy``); no label is searched by code
    occ_lines = [ln for ln in (stmt_prop.lines if stmt_prop else ()) if ln.line_code == LineCode.OCCUPANCY.value]
    if rr_occupancy is not None and occ_lines and pc is not None and occ_lines[0].amounts[pc.index] is not None:
        so = occ_lines[0].amounts[pc.index]
        so = so / 100 if so > 1 else so
        cross.append(TieCheck("rent roll vs statement", "occupancy", so, rr_occupancy, 0.0,
                              ties=abs(so - rr_occupancy) <= CROSS_TOL, note="2 percentage points"))
    if stmt_prop is not None and pc is not None and rr_fig is not None:
        k = pc.index
        base = _base_rent(stmt_prop, k)
        # no loss-to-lease or in-place-after-loss-to-lease check (2026-11-21, user: no regular expressions): the
        # statement read has no loss-to-lease line code, and finding the line by its label is code classification
        tol, gap_note = cross_tolerance(pc.start, pc.end, as_of)
        if unit_mode and base is not None:
            if rr_fig.market_monthly > 0:  # a roll with no market rent has no GPR to compare
                cross.append(TieCheck("rent roll vs statement", "gross_potential_rent", base, rr_fig.market_monthly * 12,
                                      tol, note=f"statement GPR vs rent roll market rent x 12; {gap_note}",
                                      stated_label="statement base rent / GPR",
                                      recomputed_label="rent roll market rent x 12"))
        elif base is not None:
            cross.append(TieCheck("rent roll vs statement", "inplace_rent_annual", base, rr_fig.inplace_annual, tol,
                                  note=f"statement base rent vs rent roll annualized in-place rent; {gap_note}"))
    checks.extend(cross)
    for c in cross:
        if c.ties is False:
            warnings.append(PrepWarning("CROSS-DOC", f"{c.document}: {c.check} {_fmt_msg(c.stated, c.check)} vs {_fmt_msg(c.recomputed, c.check)}"
                                        + (f" ({c.note})" if c.note else ""), c.document, c.stated, c.recomputed, c.difference))

    # ---- appraisal placeholders + checks
    approve_needed = False
    if draft is not None and not reuse_reviewed:
        def ph(name: str, value: Any, unit: str, raw: str, derived: bool = False) -> None:
            draft[name] = {"value": value, "unit": unit, "prov": _placeholder_prov(rel_pdf, app_sha, raw, derived)}
            placeholders.append(Placeholder(f"properties/{loan_id}/origination/appraisal_extract.json", name, value, raw))

        if "effective_date" not in draft:
            if appraisal_date is not None:
                ph("effective_date", appraisal_date.isoformat(), "date",
                   f"[PLACEHOLDER: valuation date not found in the appraisal; {appraisal_date} supplied at prepare]")
            else:
                ph("effective_date", as_of.isoformat(), "date",
                   f"[PLACEHOLDER: valuation date not found in the appraisal; set to the prepare as-of date {as_of}]")
                warnings.append(PrepWarning("APP-DATE-PLACEHOLDER", "the appraisal states no valuation date: effective_date "
                                            f"set to as_of {as_of}, so the index approach has nothing to roll forward; "
                                            "give the appraisal date (appraisal_date) and prepare again", app_file,
                                            None, as_of.isoformat()))
        if "appraiser" not in draft:
            ph("appraiser", "[PLACEHOLDER: no appraiser named]", "text", "[PLACEHOLDER: appraiser not stated in appraisal]")
        if "occupancy" not in draft and rr_occupancy is not None:
            ph("occupancy", round(rr_occupancy, 6), "rate",
               "[PLACEHOLDER: DERIVED occupancy from the rent roll (not found in the appraisal)]", True)
        if "nra_sf" not in draft and nra:
            ph("nra_sf", nra, "sf", "[PLACEHOLDER: NRA not found in the appraisal; rent roll / property.yaml]", True)
        if "vacancy_pct" not in draft:
            vp, why = None, ""
            if stmt_prop is not None and pc is not None:
                k = pc.index
                # vacancy and credit loss as MetIQ coded them (concessions / loss to lease are not vacancy)
                ded = sum(ln.amounts[k] or 0 for ln in stmt_prop.lines
                          if ln.line_code in (LineCode.VACANCY_LOSS.value, LineCode.CREDIT_LOSS.value))
                gross = sum(ln.amounts[k] or 0 for ln in stmt_prop.lines
                            if ln.line_code not in {c.value for c in DEDUCTION_CODES | NON_SUMMED} | {"memo"}
                            and section_of(LineCode(ln.line_code)) is Section.REVENUE)
                if ded and gross:
                    vp = round(ded / gross, 6)
                    why = (f"[PLACEHOLDER: DERIVED vacancy and credit loss {ded:,.0f} / gross revenue {gross:,.0f} "
                           f"(operating statement {pc.label}); not found in the appraisal]")
            if vp is None and (app_occ is not None or rr_occupancy is not None):
                vp = round(1 - (app_occ if app_occ is not None else rr_occupancy), 6)
                why = "[PLACEHOLDER: DERIVED 1 - occupancy; vacancy not found in the appraisal]"
            if vp is not None:
                ph("vacancy_pct", vp, "rate", why, True)
        if "noi_basis" not in draft:
            nb = NoiBasis.IN_PLACE.value  # MetIQ's appraisal read did not give it; no code searches the text
            draft["noi_basis"] = nb
            placeholders.append(Placeholder(f"properties/{loan_id}/origination/appraisal_extract.json", "noi_basis", nb,
                                            "[PLACEHOLDER: NOI basis not found by MetIQ in the appraisal; in_place "
                                            "assumed, check it]"))
        draft["status"] = "draft"
        missing = [n for n, f in AppraisalExtract.model_fields.items() if f.is_required() and n not in draft
                   and n not in ("status",)]
        if missing:
            warnings.append(PrepWarning("APP-INCOMPLETE", f"appraisal fields not found and with no placeholder rule: "
                                        f"{', '.join(missing)}; the extract stays a draft (index approach and bridge "
                                        "dropped, V-APP-01)", app_file))
        elif app_parts_rejected:
            pass  # APP-PART-UNREAD: never approved while pages are unread (approval would end the read for good)
        else:
            try:  # the same validation extract-approve applies, before anything is written
                AppraisalExtract.model_validate({**draft, "status": "reviewed", "reviewed_by": APPROVER,
                                                 "reviewed_at": today.isoformat()})
                approve_needed = True
            except Exception as e:  # noqa: BLE001
                warnings.append(PrepWarning("APP-INVALID", "the appraisal extract is not a valid C.4 extract "
                                            f"({str(e).splitlines()[0][:200]}); it stays a draft (index approach and "
                                            "bridge dropped, V-APP-01)", app_file))
        plan.add(f"properties/{loan_id}/origination/appraisal_extract.json",
                 (json.dumps(draft, indent=2, sort_keys=True) + "\n").encode())
    elif draft is not None and reuse_reviewed:
        # the reviewed extract is reused as it is; listed (unchanged) so this run's report still records it as prepare's
        # own, or a later prepare with a new appraisal PDF takes it for a hand edit and refuses (2026-11-22)
        plan.add(f"properties/{loan_id}/origination/appraisal_extract.json", ex_path.read_bytes())

    # ---- property.yaml (never overwritten)
    prop_name = existing_py.property_name if existing_py else _text_cell(extra.get("property_name") or "", 120)
    if existing_py is None:
        if ptype is None:
            raise PrepareRefused("property type unknown (MetIQ found none in the documents and the batch gives none): "
                                 "cannot create property.yaml")
        if not nra and ptype is not PropertyType.HOTEL:  # a hotel's square feet may be unknown; never its room count
            raise PrepareRefused("NRA unknown (appraisal and rent roll give none): cannot create property.yaml")
        py_text, py_ph = property_yaml_text(loan_id, extra, ptype, nra, draft, as_of, app_file, subtype=ai_subtype,
                                            loan_terms=batch_files)
        placeholders.extend(py_ph)
        if not prop_name:
            prop_name = f"Loan {loan_id}"
        PropertyYaml.model_validate(yaml.safe_load(py_text))
        plan.add(f"properties/{loan_id}/property.yaml", py_text.encode())
    else:
        notes.append(f"properties/{loan_id}/property.yaml exists: kept as is (never overwritten)")

    # ---- batch files (none for a folder batch: its settings and property list are kept in the app;
    # 2026-11-22, user: "i dont want a manifest ... suppress loans.csv")
    man_path = bdir / "manifest.yaml"
    if not batch_files:
        pass
    elif man_path.exists():
        try:
            man = load_manifest_yaml(man_path)
            if man.as_of != as_of:
                notes.append(f"batch manifest as_of {man.as_of} differs from the requested {as_of}; the manifest is "
                             "kept, the run uses the requested date")
        except Exception as e:  # noqa: BLE001
            raise PrepareRefused(f"batches/{batch}/manifest.yaml is not valid: {str(e).splitlines()[0]}") from None
    else:
        man_text = (f"# Batch created by avm prepare-loan from uploaded documents ({today.isoformat()}).\n"
                    f"as_of_label: {batch}\nas_of: {as_of.isoformat()}\nfrequency: annual\nhold_years: 10\n"
                    f"discount_timing: end\nncreif_vintage: {NCREIF_VINTAGE}\nai:\n  enabled: false\n")
        Manifest.model_validate(yaml.safe_load(man_text))
        plan.add(f"batches/{batch}/manifest.yaml", man_text.encode())
    row = {"loan_id": loan_id, "property_name": clean_label(prop_name) if prop_name else f"Loan {loan_id}",
           "property_type": ptype.value if ptype else "", "servicer": servicer, "as_of": as_of.isoformat(),
           "current_balance": "", "maturity_date": "", "include": "true"}
    rec_files, rec_rows = recorded_shas(root, loan_id)
    row_text = None
    if batch_files:
        loans_bytes, row_text = merged_loans_csv(bdir / "loans.csv", row, rec_rows)
        plan.add(f"batches/{batch}/loans.csv", loans_bytes, guarded=False)

    # ---- check every target, then the review workbook and the report
    report: dict[str, Any] = {
        "loan_id": loan_id, "batch": batch, "as_of": as_of.isoformat(), "prepared_at": datetime.now(UTC).isoformat(),
        "read": read, "warnings": [asdict(w) for w in warnings],
        "placeholders": [asdict(p) for p in placeholders], "mappings": mappings, "notes": notes, "ai_runs": ai_runs,
        "checks": [dict(asdict(c), difference=c.difference) for c in checks],
        "statement_period": None if pc is None else {"label": pc.label, "start": pc.start.isoformat(),
                                                    "end": pc.end.isoformat(), "dated": pc.dated, "reason": pc.reason},
        "rent_roll_source": parsed.source if parsed else None,
        "rent_roll_non_revenue_units": parsed.non_revenue if parsed else 0.0,
        "rent_roll_other_units": float(parsed.stated.get("other_units_count") or 0.0) if parsed else 0.0,
        "ttm": None if ttm is None else {
            "method": ttm.method, "start": ttm.start.isoformat(), "end": ttm.end.isoformat(),
            "parts": [{"file": c.file, "label": c.label, "start": c.start.isoformat(), "end": c.end.isoformat(),
                       "months": c.months, "months_assumed": c.months_assumed, "coefficient": coef}
                      for c, coef in ttm.parts],
            "lines": ttm.lines},
        "appraisal_approval": None,
        "loans_csv_row": row_text,
        "tolerances": {"statement": STATEMENT_TOL, "rent_roll": RR_TOL, "cross_document": CROSS_TOL,
                       "rent_growth_allowance_per_year": RENT_GROWTH_ALLOWANCE},
    }
    from avm.ingest.collateral_workbook import workbook_bytes

    wb_rel = f"{rep_dir}/prepared_inputs.xlsx"
    ex_preview = draft
    plan.add(wb_rel, workbook_bytes(report, rr_rows, [r.model_dump(mode="json") for r in ops_rows], ex_preview,
                                    parsed.entries if parsed else [], checks), guarded=False)
    written = plan.check(rec_files)
    plan.commit()
    rep_rel = f"{rep_dir}/report.json"

    def save_report() -> None:
        report["warnings"] = [asdict(w) for w in warnings]
        report["written"] = written
        atomic_write(root / rep_rel, (json.dumps(report, indent=2, default=str) + "\n").encode())

    save_report()  # shas recorded at once: a later failure cannot strand the batch

    # ---- automatic approval (the recorded ``avm extract-approve LOAN --approver automatic``)
    if approve_needed:
        if approve_extract is None:
            warnings.append(PrepWarning("APP-NOT-APPROVED", "no approval callable given: extract left as draft", app_file))
        else:
            ex_rel = f"properties/{loan_id}/origination/appraisal_extract.json"
            try:
                approve_extract(root, loan_id, APPROVER, today=today)
            except Exception as e:  # noqa: BLE001 - recorded, never strands the written files
                warnings.append(PrepWarning("APP-NOT-APPROVED", f"automatic approval failed ({type(e).__name__}: {e}); "
                                            "the extract stays a draft", app_file))
            else:
                final = (root / ex_rel).read_bytes()
                for w in written:
                    if w["path"] == ex_rel:
                        w["sha256"] = _sha(final)
                        w.setdefault("also", []).append("approved automatically")
                report["appraisal_approval"] = {"reviewed_by": APPROVER, "reviewed_at": today.isoformat(),
                                                "note": "approved automatically by prepare-loan (no person reviewed it): "
                                                        f"avm extract-approve {loan_id} --approver {APPROVER}"}
    elif reuse_reviewed:
        report["appraisal_approval"] = {"reviewed_by": draft.get("reviewed_by"), "reviewed_at": draft.get("reviewed_at"),
                                        "note": "existing reviewed extract reused"}
    save_report()
    history["appraisal"] = appraisal_history(draft, app_file)
    history["appraisal_mla"] = mla_hist
    history["mla_match"] = {**mla_match_hist, "file_sha256": app_sha} if mla_match_hist else None
    history["rent_schedule"] = sched_hist
    history["property_type"] = ptype.value if ptype is not None else None
    return PrepareResult(loan_id, batch, as_of.isoformat(), rep_rel, wb_rel, report, history)


def property_yaml_text(loan_id: str, extra: dict[str, Any], ptype: PropertyType, nra: float, draft: dict[str, Any] | None,
                       as_of: date, app_file: str | None, *, loan_terms: bool = True, subtype: str | None = None
                       ) -> tuple[str, list[Placeholder]]:
    rel = f"properties/{loan_id}/property.yaml"
    ph: list[Placeholder] = []
    name = _text_cell(extra.get("property_name") or "", 120)
    if not name:
        name = f"Loan {loan_id}"
        ph.append(Placeholder(rel, "property_name", name, "PLACEHOLDER: property name not found in the appraisal"))
    m = split_address(str(extra.get("address") or ""))
    if m:
        street, city, state, zp = m
    else:
        street, city, state, zp = _text_cell(extra.get("address") or "", 120) or "[PLACEHOLDER]", "[PLACEHOLDER]", "XX", "00000"
        ph.append(Placeholder(rel, "address/city/state/zip", None, "PLACEHOLDER: address not found or not parsed "
                                                                  "(street, city, ST 00000)"))
    units = extra.get("unit_count") if ptype in UNIT_KERNEL_TYPES else None
    eff = (draft or {}).get("effective_date", {}).get("value") if draft else None
    val = (draft or {}).get("value_as_is", {}).get("value") if draft else None
    # a folder batch values collateral only: no loan amount, not even an invented one (2026-11-22, user)
    loan_amt = round(float(val) * INVENTED_LTV, -5) if val and loan_terms else None
    if loan_terms:
        ph.append(Placeholder(rel, "origination.loan_amount", loan_amt, f"INVENTED placeholder: loan amount is not in "
                              f"the documents; {INVENTED_LTV:.0%} of the appraisal value (enter the real amount)"))
    ph.append(Placeholder(rel, "origination.date", eff, "INVENTED placeholder: origination date is not in the "
                                                         "documents; set to the appraisal effective date"))
    ph.append(Placeholder(rel, "quality_score", 3, "PLACEHOLDER: quality score default 3 (not in the documents)"))
    q = lambda s: json.dumps(s)  # noqa: E731 - YAML double-quoted scalar (JSON strings are valid YAML)
    lines = [
        f"# Created by avm prepare-loan from {app_file or 'uploaded documents'} ({as_of.isoformat()} batch).",
        "# Values from the appraisal extract; placeholders are marked.",
        f"loan_id: {q(loan_id)}",
        f"property_name: {q(name)}",
        f"address: {q(street)}",
        f"city: {q(city)}",
        f"state: {q(state)}",
        f"zip: {q(zp)}",
        "cbsa_code: null            # filled from ZIP when blank",
        f"property_type: {ptype.value}",
        f"subtype: {q(subtype) if subtype else 'null'}" + ("   # MetIQ document classification" if subtype else ""),
        "quality_score: 3           # PLACEHOLDER: default (not in the documents)",
        f"nra_sf: {_fmt(float(nra))}" if nra else "nra_sf: null               # not in the documents (a hotel's square feet may be unknown)",
        f"unit_count: {int(units) if units else 'null'}",
        "year_built: null",
        "fiscal_year_end_month: 12",
        "recovery_structure: null   # default from the type module",
        "capital_items: []",
        "origination:",
        f"  loan_amount: {_fmt(loan_amt) if loan_amt else 'null'}" + (
            f"   # INVENTED placeholder: {INVENTED_LTV:.0%} of the appraisal value; not in the documents" if loan_terms
            else "   # none: collateral only, no loan terms"),
        f"  date: {q(eff) if eff else 'null'}" + "   # INVENTED placeholder: set to the appraisal effective date",
    ]
    return "\n".join(lines) + "\n", ph


def _batch_type(bdir: Path, loan_id: str) -> PropertyType | None:
    """The loan's property type from the batch's loans.csv, when the documents did not give one (2026-11-20: with no
    property.yaml and a reused appraisal extract the type was unknown, and a multifamily roll was read unit by unit)."""
    f = bdir / "loans.csv"
    if not f.is_file():
        return None
    for r in loans_csv_rows(f):
        if r.get("loan_id") == loan_id:
            try:
                return PropertyType(str(r.get("property_type") or "").strip())
            except ValueError:
                return None
    return None


def merged_loans_csv(path: Path, row: dict[str, str], recorded_rows: set[str]) -> tuple[bytes, str]:
    """loans.csv with this loan's row added or replaced; other rows untouched.  A row prepare did not write is a hand
    edit: refused when it would change."""
    header = list(LOANS_HEADER)
    rows: list[dict[str, str]] = []
    if path.exists():
        with path.open(newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            header = list(rd.fieldnames or LOANS_HEADER)
            rows = list(rd)
    for k in LOANS_HEADER:
        if k not in header:
            header.append(k)
    if row.get("rent_roll_date") and "rent_roll_date" not in header:  # optional column (plan P1, 2026-11-25)
        header.append("rent_roll_date")
    new = {k: row.get(k, "") for k in header}
    row_text = json.dumps(new, sort_keys=True)

    def blank_free(text: str) -> str:
        """A row's text with blank cells left out: a column added later (rent_roll_date) must not make a row that
        prepare wrote look hand-edited."""
        return json.dumps({k: v for k, v in json.loads(text).items() if v not in ("", None)}, sort_keys=True)

    recorded_free = {blank_free(t) for t in recorded_rows}
    out, found = [], False
    for r in rows:
        if r.get("loan_id") == row["loan_id"]:
            found = True
            cur = {k: r.get(k) or "" for k in header}
            cur_text = json.dumps(cur, sort_keys=True)
            if blank_free(cur_text) != blank_free(row_text) and blank_free(cur_text) not in recorded_free:
                raise PrepareRefused(f"{path.parent.name}/loans.csv: the row for loan {row['loan_id']} was not written "
                                     "by prepare (or was edited by hand); not overwritten. Prepare into a new batch, or "
                                     "remove that row first.")
            out.append(new)
        else:
            out.append(r)
    if not found:
        out.append(new)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=header, lineterminator="\n", extrasaction="ignore")
    w.writeheader()
    for r in out:
        w.writerow(r)
    return buf.getvalue().encode("utf-8"), row_text


__all__ = [
    "APPROVER",
    "PrepWarning",
    "PrepareError",
    "PrepareRefused",
    "PrepareResult",
    "TieCheck",
    "choose_period",
    "clean_label",
    "figures",
    "classify_inputs",
    "fill_period_dates",
    "prepare_loan",
    "rent_roll_checks",
    "rent_roll_rows",
    "statement_checks",
    "statement_rows",
]
