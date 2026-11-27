"""The Valuations tab as an Excel download: one row per loan of a run, plus the loans that were not valued and the
run's checks.

2026-11-23, user: "add the ability within the app to download the results of a batch run of valuations from the
'Valuations' tab into Excel."

Values are written as numbers and dates with number formats (never as formatted text), so the workbook sorts, sums
and filters like any sheet.  Every string is written as text: a property or tenant name that starts with ``=`` stays
a name, never a formula.
"""

from __future__ import annotations

import io
from datetime import date
from typing import Any, Iterable, Sequence

import xlsxwriter

from avm.contracts.enums import UNIT_KERNEL_TYPES

TEAL = "#01444C"
BONE = "#FBFAF8"

# (key, header, kind, width); kind: text | date | money | pct | int
VALUATION_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("loan_id", "Loan", "text", 16),
    ("property_name", "Property", "text", 34),
    ("property_type", "Type", "text", 14),
    ("cbsa_code", "CBSA", "text", 8),
    ("as_of", "As of", "date", 11),
    ("status", "Status", "text", 16),
    ("value_dcf", "DCF", "money", 15),
    ("value_cap", "Direct cap", "money", 15),
    ("value_indexed", "Indexed", "money", 15),
    ("value_reconciled", "Reconciled", "money", 15),
    ("change_pct", "Change vs origination", "pct", 12),
    ("ltv", "LTV", "pct", 8),
    ("n_fail", "Fail", "int", 6),
    ("n_warn", "Warn", "int", 6),
)

RECOVERY_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("loan_id", "Loan", "text", 16),
    ("property_name", "Property", "text", 34),
    ("property_type", "Type", "text", 14),
    ("recovery_structure", "Structure", "text", 12),
    ("recovery_source", "Efficiency from", "text", 20),
    ("recovery_efficiency", "Efficiency", "pct", 10),
    ("recoveries_t12", "Trailing 12", "money", 14),
    ("recoveries_appraisal", "Appraisal year 1", "money", 14),
    ("recoveries_year1", "Model year 1", "money", 14),
    ("recoveries_vs_t12", "Model vs trailing 12 (per occupied share)", "pct", 14),
    ("recoveries_vs_appraisal", "Model vs appraisal (per occupied share)", "pct", 14),
    ("recoveries_hold_avg", "Model hold average", "money", 14),
    ("recoveries_final_year", "Model final year", "money", 14),
)
"""Recovery tie-out (2026-11-23; V-EN-18): rows valued before the tie-out existed have it blank."""

NOT_VALUED_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("loan_id", "Property id", "text", 22),
    ("folder_name", "Subfolder", "text", 30),
    ("status", "Status", "text", 12),
    ("message", "Why", "text", 90),
)

FLAG_COLUMNS: tuple[tuple[str, str, str, int], ...] = (
    ("loan_id", "Loan", "text", 16),
    ("severity", "Severity", "text", 9),
    ("rule_code", "Rule", "text", 14),
    ("message", "Message", "text", 90),
    ("field", "Field", "text", 20),
    ("observed", "Observed", "num", 12),
    ("threshold", "Threshold", "num", 12),
    ("source_file", "Source file", "text", 30),
    ("locator", "Where", "text", 20),
)


def _date(v: Any) -> date | None:
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _num(v: Any) -> float | None:
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def workbook_bytes(run: dict[str, Any], rows: Sequence[dict[str, Any]], flags: Iterable[dict[str, Any]],
                   not_valued: Sequence[dict[str, Any]] = (), filters: dict[str, str] | None = None) -> bytes:
    """``Valuations`` (the tab's rows, in its order), ``Recoveries`` (the recovery tie-out of leased loans), ``Not valued`` (properties the run left out, with why), ``Checks``
    (the fail and warn checks of the loans listed) and ``Run`` (batch, run, filters)."""
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_numbers": False, "strings_to_formulas": False,
                                   "strings_to_urls": False})
    head = wb.add_format({"bold": True, "font_color": BONE, "bg_color": TEAL, "border": 0, "text_wrap": True,
                          "valign": "top", "font_name": "Arial"})
    fmt = {
        "text": wb.add_format({"font_name": "Arial"}),
        "date": wb.add_format({"num_format": "yyyy-mm-dd", "font_name": "Arial"}),
        "money": wb.add_format({"num_format": "$#,##0;($#,##0)", "font_name": "Arial"}),
        "pct": wb.add_format({"num_format": "0.0%", "font_name": "Arial"}),
        "int": wb.add_format({"num_format": "0", "font_name": "Arial"}),
        "num": wb.add_format({"num_format": "#,##0.00##", "font_name": "Arial"}),
    }
    total_fmt = wb.add_format({"bold": True, "num_format": "$#,##0;($#,##0)", "top": 1, "font_name": "Arial"})
    total_label = wb.add_format({"bold": True, "top": 1, "font_name": "Arial"})

    def sheet(name: str, cols: Sequence[tuple[str, str, str, int]], data: Sequence[dict[str, Any]]):
        ws = wb.add_worksheet(name)
        for c, (_, label, _, width) in enumerate(cols):
            ws.write_string(0, c, label, head)
            ws.set_column(c, c, width)
        for r, row in enumerate(data, start=1):
            for c, (key, _, kind, _) in enumerate(cols):
                v = row.get(key)
                if v is None or v == "":
                    ws.write_blank(r, c, None, fmt["text"])
                elif kind == "date" and (d := _date(v)) is not None:
                    ws.write_datetime(r, c, d, fmt["date"])  # type: ignore[arg-type]
                elif kind in ("money", "pct", "int", "num") and (n := _num(v)) is not None:
                    ws.write_number(r, c, n, fmt[kind])
                else:
                    ws.write_string(r, c, str(v), fmt["text"])
        ws.freeze_panes(1, 0)
        if data:
            ws.autofilter(0, 0, len(data), len(cols) - 1)
        return ws

    ws = sheet("Valuations", VALUATION_COLUMNS, rows)
    if rows:  # totals under the value columns (formulas, so they follow the sheet's own filter edits)
        last = len(rows) + 1
        ws.write_string(last, 0, "Total", total_label)
        for c, (key, _, kind, _) in enumerate(VALUATION_COLUMNS):
            if kind == "money":
                col = xlsxwriter.utility.xl_col_to_name(c)
                total = sum(n for r in rows if (n := _num(r.get(key))) is not None)
                ws.write_formula(last, c, f"=SUBTOTAL(9,{col}2:{col}{last})", total_fmt, total)
    # every leased-kernel loan (a run from before the tie-out shows with blanks); unit kernels carry RUBS as other income
    rec_rows = [r for r in rows if r.get("recovery_structure") != "other_income"
                and r.get("property_type") not in UNIT_KERNEL_TYPES]
    if rec_rows:
        sheet("Recoveries", RECOVERY_COLUMNS, rec_rows)
    if not_valued:
        sheet("Not valued", NOT_VALUED_COLUMNS, not_valued)
    listed = {r.get("loan_id") for r in rows}
    sheet("Checks", FLAG_COLUMNS, [f for f in flags if f.get("loan_id") in listed and f.get("severity") != "info"])

    info = wb.add_worksheet("Run")
    info.set_column(0, 0, 22)
    info.set_column(1, 1, 50)
    items = [("Batch", run.get("batch_label")), ("Run", run.get("id")),
             ("Run finished", run.get("finished_at") or run.get("started_at")),
             ("Library revision", run.get("library_revision")), ("Loans listed", len(rows)),
             ("Not valued", len(not_valued) or None)]
    items += [(f"Filter: {k.replace('_', ' ')}", v) for k, v in (filters or {}).items() if v]
    for r, (k, v) in enumerate(items):
        info.write_string(r, 0, k, head)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            info.write_number(r, 1, v, fmt["int"])
        elif v not in (None, ""):
            info.write_string(r, 1, str(v), fmt["text"])
    wb.close()
    return buf.getvalue()
