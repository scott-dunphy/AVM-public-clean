"""Loan-terms upload template: writer and code parser (docs/LOAN_SCHEDULE_PLAN.md 4.1).

The template is the app's own workbook, parsed by code like ``store/assumptions_xlsx``.  It is not a loan document,
and MetIQ reads no loan documents at all (user, 2026-11-25: P4 cancelled), so a marked file is never sent to MetIQ.

Layout: ``Read me`` (A1 = marker, B1 = version), ``Loans`` (one row per loan), and one child sheet per repeating
group, each row keyed by ``loan_id``.  Row 1 of every data sheet is the exact column code; row 2 is a description
(ignored); data from row 3.  The column table ``COLUMNS`` below is the only definition: the writer and the parser
both read it, so the columns cannot drift from ``LoanTerms``.

No regular expressions: dates are Excel dates or ISO text parsed with ``date.fromisoformat``; enum and yes/no
cells are compared exactly.  Nothing is guessed: a rate is never rescaled and a date text is never interpreted.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from enum import StrEnum
from datetime import date, datetime
from typing import Any, Callable, Sequence

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from avm.contracts.enums import (
    AmortType,
    BusinessDayRule,
    CashManagement,
    CovenantConsequence,
    CovenantMetric,
    CovenantPurpose,
    DayCount,
    DebtServiceBasis,
    DrawPurpose,
    DrawStatus,
    FloatingAmortBasis,
    IncomeBasis,
    Lockbox,
    PaymentSizing,
    PrepayType,
    RateIndex,
    RateType,
    Recourse,
    ReserveKind,
    SourceType,
    SweepApplication,
)
from avm.contracts.loan import (
    Covenant,
    Draw,
    ExtensionOption,
    HedgeCap,
    LoanTerms,
    PrepayPeriod,
    PrincipalRow,
    RateStep,
    Reserve,
)
from avm.contracts.provenance import Provenance, Sourced
from avm.ingest.readers import MAX_XLSX_BYTES, MAX_XLSX_CELLS

MARKER = "avm.loan_terms_template"
README = "Read me"
LISTS = "Lists"
LOANS = "Loans"
VERSION = "v1"
SUPPORTED = ("v1",)
RATE_CAP = 0.25
"""A decimal rate above this is almost certainly a percent typed as a whole number (5.75 for 5.75%)."""
RATIO_CAP = 1.5
"""A decimal ratio (a loan-to-value) above this is almost certainly a percent typed as a whole number (65 for 65%)."""


class StepKind(StrEnum):
    """Rate-step kind (``Rate steps!kind``)."""

    RATE = "rate"
    SPREAD = "spread"


class CovenantTest(StrEnum):
    """Covenant test direction (``Covenants!test``)."""

    MIN = "min"
    MAX = "max"


@dataclass(frozen=True)
class Col:
    code: str
    kind: str  # text | date | num | int | bool | enum
    req: bool = False
    enum: type | None = None
    rate: bool = False
    field: str | None = None  # LoanTerms or child field name when different from ``code``
    ratio: bool = False  # a decimal ratio (0.65 = 65%), bounded by RATIO_CAP rather than the rate cap

    @property
    def unit(self) -> str:
        if self.kind == "num":
            return "ratio" if self.ratio else ("rate" if self.rate else "usd")
        if self.kind == "int":
            return "months" if "months" in self.code else ("days" if "days" in self.code else "count")
        return {"date": "date", "bool": "bool", "enum": "enum", "text": "text"}[self.kind]


def T(code: str, req: bool = False, field: str | None = None) -> Col:
    return Col(code, "text", req, field=field)


def D(code: str, req: bool = False, field: str | None = None) -> Col:
    return Col(code, "date", req, field=field)


def N(code: str, req: bool = False, rate: bool = False, field: str | None = None, ratio: bool = False) -> Col:
    return Col(code, "num", req, rate=rate, field=field, ratio=ratio)


def I(code: str, req: bool = False, field: str | None = None) -> Col:  # noqa: E743 - column helper
    return Col(code, "int", req, field=field)


def B(code: str, req: bool = False, field: str | None = None) -> Col:
    return Col(code, "bool", req, field=field)


def E(code: str, enum: type, req: bool = False, field: str | None = None) -> Col:
    return Col(code, "enum", req, enum=enum, field=field)


LOAN_COLUMNS: tuple[Col, ...] = (
    T("loan_id", True), T("lender"), D("note_date"), N("original_balance"), N("current_balance"),
    D("balance_date"), D("funding_date"), D("first_payment_date"), D("maturity_date", True),
    I("payment_day"), I("payment_months"), E("business_day_rule", BusinessDayRule),
    B("interest_paid_at_closing"), E("rate_type", RateType, True), N("note_rate", rate=True),
    E("day_count", DayCount), E("index", RateIndex, field="index"), N("spread", rate=True),
    N("index_floor", rate=True), N("all_in_floor", rate=True), N("rate_cap", rate=True),
    I("reset_months"), I("lookback_days"), N("current_index_rate", rate=True),
    N("current_all_in_rate", rate=True), E("amort_type", AmortType), I("io_months"), D("io_end_date"),
    I("amort_months"), E("payment_sizing", PaymentSizing), N("stated_payment"),
    E("floating_amort_basis", FloatingAmortBasis), N("assumed_amort_rate", rate=True),
    N("fixed_principal_amount"), B("recast_on_step"), N("default_rate", rate=True), N("total_commitment"),
    N("unfunded_fee_pct", rate=True), N("exit_fee_pct", rate=True), I("prepay_notice_days"),
    B("partial_prepay_allowed"), E("lockbox", Lockbox), E("cash_management", CashManagement),
    E("sweep_application", SweepApplication), E("recourse", Recourse), T("guarantor"), B("carve_outs"),
    B("multiple_notes"), T("notes"),
)  # fmt: skip

CHILD_SHEETS: dict[str, tuple[str, type, tuple[Col, ...]]] = {
    "Rate steps": ("rate_steps", RateStep, (
        D("effective_date", True, "effective"), E("kind", StepKind, True), N("value", True, rate=True))),
    "Amortization": ("principal_table", PrincipalRow, (
        D("due_date", True), N("principal"), N("payment"), N("balance"))),
    "Extensions": ("extensions", ExtensionOption, (
        I("seq", True), I("months"), D("new_maturity_date"), N("fee_pct", rate=True), I("notice_days"),
        N("min_dscr"), N("min_debt_yield", rate=True), N("max_ltv", ratio=True), N("spread_step", rate=True),
        B("cap_required"), B("exercised"), T("conditions_text"))),
    "Prepayment": ("prepay", PrepayPeriod, (
        I("seq", True), D("start_date", True), D("end_date", True), E("type", PrepayType, True),
        N("pct", rate=True), T("ym_index"), N("ym_spread", rate=True), N("ym_min_pct", rate=True), T("note"))),
    "Funding": ("future_funding", Draw, (
        D("date", True), N("amount", True), E("purpose", DrawPurpose, True), E("status", DrawStatus, True),
        T("conditions_text"))),
    "Reserves": ("reserves", Reserve, (
        E("kind", ReserveKind, True), N("initial_deposit"), N("monthly_deposit"), N("cap"),
        N("current_balance"), D("balance_date"), E("release_metric", CovenantMetric),
        N("release_threshold"), T("release_conditions_text"))),
    "Covenants": ("covenants", Covenant, (
        E("purpose", CovenantPurpose, True), E("metric", CovenantMetric, True), E("test", CovenantTest, True),
        N("threshold", True), T("test_frequency"), E("income_basis", IncomeBasis),
        E("debt_service_basis", DebtServiceBasis), E("consequence", CovenantConsequence), T("cure_text"))),
    "Hedges": ("hedge_caps", HedgeCap, (
        N("strike", True, rate=True), N("notional", True), D("expiry", True), D("start"),
        E("index", RateIndex), T("provider"))),
}  # fmt: skip
"""Sheet name -> (LoanTerms tuple field, child model, columns).  ``loan_id`` is the first column of every child sheet."""

def _enum_values(cls: type) -> tuple[str, ...]:
    return tuple(m.value for m in cls)


# ---------------------------------------------------------------- writer


def template_bytes() -> bytes:
    """The blank template: ``Read me``, ``Loans`` and the child sheets, with column codes, descriptions and dropdowns."""
    wb = Workbook()
    rd = wb.active
    rd.title = README
    rd["A1"] = MARKER
    rd["B1"] = VERSION
    rd["A3"] = "Loan terms for the valuation batch. Edit the data sheets; keep row 1 (column codes) exactly as it is."
    rd["A4"] = "Rates and percentages are decimals (0.0575 for 5.75%). Dates: Excel dates or 2031-12-01. Amounts in USD."
    rd["A5"] = "Yes/no cells take yes or no. Enum cells have dropdowns (sheet Lists). Blank optional cells take defaults."
    rd["A6"] = "Only A1 and B1 of this sheet are read. One row per loan on Loans; child sheets are keyed by loan_id."
    rd["A1"].font = Font(bold=True)
    rd.column_dimensions["A"].width = 110
    lists = wb.create_sheet(LISTS)
    enum_cols: dict[str, tuple[str, int]] = {}
    enum_types: list[type] = []
    for c in LOAN_COLUMNS + tuple(x for _, _, cols in CHILD_SHEETS.values() for x in cols):
        if c.enum is not None and c.enum not in enum_types:
            enum_types.append(c.enum)
    for n, cls in enumerate(enum_types, start=1):
        lists.cell(1, n, cls.__name__).font = Font(bold=True)
        for i, v in enumerate(_enum_values(cls), start=2):
            lists.cell(i, n, v)
        enum_cols[cls.__name__] = (get_column_letter(n), len(_enum_values(cls)) + 1)
    loans = wb.create_sheet(LOANS)
    sheets = [(LOANS, LOAN_COLUMNS)] + [(name, cols) for name, (_, _, cols) in CHILD_SHEETS.items()]
    for name, cols in sheets:
        ws = loans if name == LOANS else wb.create_sheet(name)
        if name == LOANS:
            ws.append([c.code for c in cols])
            ws.append([_describe(c) for c in cols])
        else:  # child sheets: loan_id first, then the group's columns
            ws.append(["loan_id", *[c.code for c in cols]])
            ws.append(["required; keyed by loan_id", *[_describe(c) for c in cols]])
        for cell in ws[1]:
            cell.font = Font(bold=True)
        ws.freeze_panes = "A3"
        for j, c in enumerate(cols, start=1):
            ws.column_dimensions[get_column_letter(j)].width = max(12, min(32, len(c.code) + 4))
            if c.enum is not None and c.enum.__name__ in enum_cols:
                letter, count = enum_cols[c.enum.__name__]
                dv = DataValidation(type="list", formula1=f"=Lists!${letter}$2:${letter}${count}", allow_blank=True)
                dv.add(f"{get_column_letter(j)}3:{get_column_letter(j)}500")
                ws.add_data_validation(dv)
    return _save(wb)


def _describe(c: Col) -> str:
    kind = "required" if c.req else "optional"
    if c.kind == "enum":
        return f"{kind}; one of the Lists values"
    if c.kind == "bool":
        return f"{kind}; yes or no"
    if c.kind == "date":
        return f"{kind}; Excel date or 2031-12-01"
    if c.kind == "num":
        if c.ratio:
            return f"{kind}; decimal ratio (0.65)"
        return f"{kind}; USD" if not c.rate else f"{kind}; decimal rate (0.0575)"
    if c.kind == "int":
        return f"{kind}; whole number"
    return f"{kind}; text"


def _save(wb: Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- parser


@dataclass(frozen=True)
class TemplateRead:
    """What a template holds: the loans that parsed, their cell errors, and file-level errors."""

    version: str
    loans: dict[str, LoanTerms]
    errors: dict[str, tuple[str, ...]]
    file_errors: tuple[str, ...]
    order: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.file_errors and not self.errors


def field_unit(name: str) -> str:
    """The ``Sourced`` unit of a ``LoanTerms`` scalar, from the same table the template uses (a page override and a
    template value must carry the same unit, or identical values would hash differently: plan 2.3)."""
    return _UNITS.get(name, "text")


_UNITS = {c.field or c.code: c.unit for c in LOAN_COLUMNS}
LOAN_FIELDS = frozenset(c.field or c.code for c in LOAN_COLUMNS)
"""Every ``LoanTerms`` scalar name the template and a page override may set."""


def limits_error(data: bytes) -> str | None:
    """The workbook limits of ``ingest/readers`` (bytes, then cells), checked before any workbook is loaded."""
    if len(data) > MAX_XLSX_BYTES:
        return f"{len(data)} bytes is over the {MAX_XLSX_BYTES} byte limit (MAX_XLSX_BYTES)"
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - reported by the caller as not a workbook
        return f"not an Excel workbook (.xlsx): {type(e).__name__}"
    try:
        cells = 0
        for ws in wb.worksheets:
            for row in ws.iter_rows(values_only=True):
                cells += len(row)
                if cells > MAX_XLSX_CELLS:
                    return f"more than {MAX_XLSX_CELLS} cells (MAX_XLSX_CELLS); the workbook is refused"
    finally:
        wb.close()
    return None


def is_marked_file(path) -> bool:
    """True for a file that carries our template marker: set aside before any classification, so it is never sent to
    MetIQ (plan 4.1; ``avm.web.folder_batch`` and ``avm.ingest.collateral`` both check it)."""
    from pathlib import Path

    p = Path(path)
    if p.suffix.lower() not in (".xlsx", ".xlsm"):
        return False
    try:
        if p.stat().st_size > MAX_XLSX_BYTES:
            return False  # the readers' size limit refuses it on the document path
        return is_template(p.read_bytes())
    except OSError:
        return False


def is_template(data: bytes) -> bool:
    """True when ``Read me!A1`` is the marker (our own cell; the file is then never classified or sent to MetIQ).
    An oversized file is not read here; the classify path refuses it by its own limits."""
    if limits_error(data) is not None:
        return False
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001 - not a workbook
        return False
    try:
        return README in wb.sheetnames and wb[README]["A1"].value == MARKER
    finally:
        wb.close()


def parse_template(data: bytes, source_file: str = "loan_terms.xlsx") -> TemplateRead:
    """Parse a template. Never raises for bad content: errors come back in the result (plan 4.1)."""
    sha = _sha(data)
    lim = limits_error(data)
    if lim is not None:
        return TemplateRead("", {}, {}, (lim,))
    try:
        wb = load_workbook(io.BytesIO(data), data_only=True)
        wbf = load_workbook(io.BytesIO(data), data_only=False)
    except Exception as e:  # noqa: BLE001
        return TemplateRead("", {}, {}, (f"not an Excel workbook (.xlsx): {type(e).__name__}",))
    if README not in wb.sheetnames or wb[README]["A1"].value != MARKER:
        return TemplateRead("", {}, {}, ("not a loan-terms template (Read me!A1 is not the marker)",))
    version = str(wb[README]["B1"].value or "").strip()
    if version not in SUPPORTED:
        return TemplateRead(version, {}, {}, (f"template version {version or '(blank)'} is not supported; "
                                              "download the current template",))
    src = Source(source_file, sha)
    loans_rows, loan_errors, file_errors = _read_loans(wb, wbf, src)
    file_errors = list(file_errors)
    loans: dict[str, LoanTerms] = {}
    order: list[str] = []
    children: dict[str, dict[str, list[Any]]] = {}
    for sheet, (field, model, cols) in CHILD_SHEETS.items():
        if sheet not in wb.sheetnames:
            file_errors.append(f"the workbook has no {sheet!r} sheet (download the template first)")
            continue
        children[field] = _read_child(wb, wbf, sheet, field, model, cols, src, loans_rows, loan_errors)
    for lid, (row_no, scalars) in loans_rows.items():
        if lid in loan_errors:
            continue
        kw: dict[str, Any] = dict(scalars)
        for field, items in children.items():
            kw[field] = tuple(items.get(lid, ()))
        try:
            loans[lid] = LoanTerms(**kw)
            order.append(lid)
        except Exception as e:  # noqa: BLE001 - model validation message, cell-less
            loan_errors.setdefault(lid, []).append(f"{LOANS}!row {row_no}: {e}")
    # errors not tied to one loan (a child-sheet column code, a row with no loan id) reject the whole file
    file_errors.extend(loan_errors.pop("", []))
    errors = {k: tuple(v) for k, v in loan_errors.items()}
    return TemplateRead(version, loans, errors, tuple(file_errors), tuple(order))


@dataclass(frozen=True)
class Source:
    file: str
    sha: str

    def prov(self, locator: str) -> Provenance:
        return Provenance(source_type=SourceType.LOAN_TEMPLATE, source_file=self.file, file_sha256=self.sha,
                          locator=locator)


def _sha(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _header(ws) -> dict[str, int]:
    """Column code -> 1-based column number; raises ValueError on a duplicate code."""
    out: dict[str, int] = {}
    for j, cell in enumerate(ws[1], start=1):
        code = str(cell.value).strip() if cell.value is not None else ""
        if not code:
            continue
        if code in out:
            raise ValueError(f"{ws.title}: column code {code!r} appears twice")
        out[code] = j
    return out


def _cell(v: Any) -> Any:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _convert(col: Col, raw: Any, where: str) -> tuple[Any, str | None]:
    """(value, error message).  ``where`` is the cell reference used in messages."""
    if raw is None:
        return None, None
    if col.kind == "text":
        return str(raw), None
    if col.kind == "date":
        if isinstance(raw, date):
            return raw, None
        if isinstance(raw, str):
            try:
                return date.fromisoformat(raw), None
            except ValueError:
                pass
        return None, f"{where} ({col.code}): {raw!r} is not a date; use an Excel date or 2031-12-01"
    if col.kind in ("num", "int"):
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return None, f"{where} ({col.code}): {raw!r} is not a number"
        if col.kind == "int":
            if isinstance(raw, float) and not raw.is_integer():
                return None, f"{where} ({col.code}): {raw!r} is not a whole number"
            return int(raw), None
        if col.rate and abs(float(raw)) > RATE_CAP:
            return None, (f"{where} ({col.code}): {raw:g} is above {RATE_CAP:g}; enter {raw:g}% as {raw / 100:.6g}")
        if col.ratio and abs(float(raw)) > RATIO_CAP:
            return None, (f"{where} ({col.code}): {raw:g} is above {RATIO_CAP:g}; enter {raw:g}% as {raw / 100:.6g}")
        return float(raw), None
    if col.kind == "bool":
        if isinstance(raw, bool):
            return raw, None
        s = str(raw).strip().lower()
        if s == "yes":
            return True, None
        if s == "no":
            return False, None
        return None, f"{where} ({col.code}): {raw!r} is not yes or no"
    if col.kind == "enum":
        values = _enum_values(col.enum) if col.enum is not None else ()
        if str(raw) in values:
            return str(raw), None
        return None, f"{where} ({col.code}): {raw!r} is not one of {', '.join(values)}"
    return None, f"{where} ({col.code}): unknown column kind"


def _unit_wrap(col: Col, value: Any, prov: Provenance) -> Any:
    return Sourced(value=value, unit=col.unit, prov=prov)


def _read_loans(wb, wbf, src: Source):
    if LOANS not in wb.sheetnames:
        return {}, {}, [f"the workbook has no {LOANS!r} sheet (download the template first)"]
    ws = wb[LOANS]
    wsf = wbf[LOANS]
    file_errors: list[str] = []
    errors: dict[str, list[str]] = {}
    try:
        cols = _header(ws)
    except ValueError as e:
        return {}, {}, [str(e)]
    missing = [c.code for c in LOAN_COLUMNS if c.code not in cols and c.req]
    unknown = [code for code in cols if code not in {c.code for c in LOAN_COLUMNS}]
    if missing:
        file_errors.append(f"{LOANS}: missing column code(s) {', '.join(missing)}")
    if unknown:
        file_errors.append(f"{LOANS}: unknown column code(s) {', '.join(unknown)}")
    out: dict[str, tuple[int, dict[str, Any]]] = {}
    for r in range(3, ws.max_row + 1):
        raw_row = {c.code: _cell(ws.cell(r, cols[c.code]).value) for c in LOAN_COLUMNS if c.code in cols}
        if all(v is None for v in raw_row.values()):
            continue
        lid = raw_row.get("loan_id")
        if lid is None:
            errors.setdefault("", []).append(f"{LOANS}!A{r} (loan_id): required")
            continue
        lid = _loan_id_text(lid)
        if lid in out:
            errors.setdefault(lid, []).append(f"{LOANS}!row {r} (loan_id): {lid} is already on row {out[lid][0]}")
            continue
        scalars: dict[str, Any] = {"loan_id": lid}
        ok = True
        for c in LOAN_COLUMNS:
            if c.code == "loan_id" or c.code not in cols:
                continue
            where = f"{LOANS}!{get_column_letter(cols[c.code])}{r}"
            if isinstance(wsf.cell(r, cols[c.code]).value, str) and str(wsf.cell(r, cols[c.code]).value).startswith("="):
                if raw_row[c.code] is None:
                    errors.setdefault(lid, []).append(f"{where} ({c.code}): formula without a stored value; paste the value")
                    ok = False
                    continue
            value, err = _convert(c, raw_row[c.code], where)
            if err:
                errors.setdefault(lid, []).append(err)
                ok = False
                continue
            if value is None:
                continue
            scalars[c.code] = _unit_wrap(c, value, src.prov(f"{LOANS}!row {r}"))
        out[lid] = (r, scalars)
        if not ok:
            continue
        errs = _loan_rules(lid, r, scalars, raw_row)
        if errs:
            errors.setdefault(lid, []).extend(errs)
    return out, errors, file_errors


def _loan_id_text(v: Any) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _loan_rules(lid: str, r: int, s: dict[str, Any], raw: dict[str, Any]) -> list[str]:
    """Cross-field checks that a single cell cannot make (required conditionally, one of two balances)."""
    out: list[str] = []
    where = f"{LOANS}!row {r}"
    rt = s.get("rate_type")
    if rt is None:
        out.append(f"{where} (rate_type): required")
    elif rt.value == RateType.FIXED.value and "note_rate" not in s:
        out.append(f"{where} (note_rate): required for a fixed loan")
    elif rt.value == RateType.FLOATING.value and ("index" not in s or "spread" not in s):
        out.append(f"{where} (index, spread): required for a floating loan")
    if "original_balance" not in s and "current_balance" not in s:
        out.append(f"{where} (original_balance, current_balance): one of the two balances is required")
    am = s.get("amort_type")
    if am is not None and am.value == AmortType.LEVEL_PAYMENT.value and "amort_months" not in s \
            and "stated_payment" not in s:
        out.append(f"{where} (amort_months): required for a level-payment loan (or give a stated payment)")
    if am is not None and am.value == AmortType.FIXED_PRINCIPAL.value and "fixed_principal_amount" not in s:
        out.append(f"{where} (fixed_principal_amount): required for fixed principal")
    return out


def _read_child(wb, wbf, sheet: str, field: str, model: type, cols: tuple[Col, ...], src: Source,
                loans_rows: dict, loan_errors: dict[str, list[str]]) -> dict[str, list[Any]]:
    ws = wb[sheet]
    try:
        head = _header(ws)
    except ValueError as e:
        loan_errors.setdefault("", []).append(str(e))
        return {}
    known = {c.code for c in cols} | {"loan_id"}
    for code in head:
        if code not in known:
            loan_errors.setdefault("", []).append(f"{sheet}: unknown column code {code!r}")
    out: dict[str, list[Any]] = {}
    for r in range(3, ws.max_row + 1):
        vals = {c.code: _cell(ws.cell(r, head[c.code]).value) for c in cols if c.code in head}
        lid_raw = _cell(ws.cell(r, head["loan_id"]).value) if "loan_id" in head else None
        if all(v is None for v in vals.values()) and lid_raw is None:
            continue
        if lid_raw is None:
            loan_errors.setdefault("", []).append(f"{sheet}!row {r} (loan_id): required")
            continue
        lid = _loan_id_text(lid_raw)
        if lid not in loans_rows:
            loan_errors.setdefault(lid, []).append(f"{sheet}!row {r} (loan_id): loan {lid} is not on the Loans sheet")
            continue
        kw: dict[str, Any] = {}
        bad = False
        for c in cols:
            if c.code not in head:
                if c.req:
                    loan_errors.setdefault(lid, []).append(f"{sheet}: missing required column {c.code}")
                    bad = True
                continue
            where = f"{sheet}!{get_column_letter(head[c.code])}{r}"
            raw = vals.get(c.code)
            if raw is None and _is_formula(wbf, sheet, r, head[c.code]):
                loan_errors.setdefault(lid, []).append(f"{where} ({c.code}): formula without a stored value; paste the value")
                bad = True
                continue
            if raw is None and c.req:
                loan_errors.setdefault(lid, []).append(f"{where} ({c.code}): required")
                bad = True
                continue
            if raw is None:
                continue
            value, err = _convert(c, raw, where)
            if err:
                loan_errors.setdefault(lid, []).append(err)
                bad = True
                continue
            kw[c.field or c.code] = value
        if bad:
            continue
        try:
            item = model(**kw, prov=src.prov(f"{sheet}!row {r}")) if _takes_prov(model) else model(**kw)
        except Exception as e:  # noqa: BLE001
            loan_errors.setdefault(lid, []).append(f"{sheet}!row {r}: {e}")
            continue
        out.setdefault(lid, []).append(item)
    for lid, items in out.items():
        msg = _child_rules(sheet, items)
        if msg:
            loan_errors.setdefault(lid, []).extend(msg)
    return out


def _is_formula(wbf, sheet: str, row: int, col: int) -> bool:
    """True when the cell holds a formula (the formula view, not the cached value): a blank cached value is then a
    formula whose result was never saved, the same check the Loans sheet makes."""
    v = wbf[sheet].cell(row, col).value
    return isinstance(v, str) and v.startswith("=")


def _takes_prov(model: type) -> bool:
    return "prov" in model.model_fields


def _child_rules(sheet: str, items: Sequence[Any]) -> list[str]:
    """Checks across the rows of one loan's child group (seq gaps, overlapping prepayment periods)."""
    out: list[str] = []
    if sheet == "Extensions":
        seqs = sorted(i.seq for i in items)
        if seqs != list(range(1, len(seqs) + 1)):
            out.append(f"{sheet}: seq must be 1, 2, 3 ... without gaps (got {', '.join(map(str, seqs))})")
    if sheet == "Prepayment":
        seqs = sorted(i.seq for i in items)
        if seqs != list(range(1, len(seqs) + 1)):
            out.append(f"{sheet}: seq must be 1, 2, 3 ... without gaps (got {', '.join(map(str, seqs))})")
        ordered = sorted(items, key=lambda i: i.start_date)
        for a, b in zip(ordered, ordered[1:]):
            if b.start_date <= a.end_date:
                out.append(f"{sheet}: prepayment periods seq {a.seq} and {b.seq} overlap")
    return out


Parser = Callable[[bytes, str], TemplateRead]
PARSERS: dict[str, Parser] = {VERSION: parse_template}
"""Version -> parser (plan 4.1 versioning). Older supported versions stay readable; an unknown one is refused."""

__all__ = [
    "CHILD_SHEETS", "LOAN_COLUMNS", "MARKER", "TemplateRead", "is_template", "parse_template", "template_bytes",
]
