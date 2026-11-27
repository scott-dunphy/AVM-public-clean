"""``prepared_inputs.xlsx``: the prepare step's output for human review (``avm.ingest.collateral``).

Sheets: Summary, Rent roll (prepared rows), Rent roll source (the parsed unit / suite rows with live totals),
Operations (prepared rows with live subtotal recomputations), Appraisal extract, Tie-out, Warnings.

Every recomputed figure that the code also computes is a live formula over the sheets (totals, differences,
the ties test), so the workbook recomputes when a value is changed; ``tests/ingest/test_collateral_workbook.py``
recalculates it with LibreOffice and checks each formula equals the code's value.  Text cells come from
uploaded documents and model output: a value starting with ``= + - @`` is written as text, never a formula.
"""

from __future__ import annotations

import io
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

BOLD = Font(bold=True)
HEAD_FILL = PatternFill("solid", fgColor="DDE7E7")
WARN_FILL = PatternFill("solid", fgColor="FCE8C8")


def _safe(v: Any) -> Any:
    """Data value for a cell: strings that look like formulas are prefixed so they stay text."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") and not _is_number(v):
        return "'" + v
    if isinstance(v, (list, tuple, dict)):
        return str(v)
    return v


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _header(ws, cols: list[str]) -> None:
    ws.append(cols)
    for c in ws[ws.max_row]:
        c.font = BOLD
        c.fill = HEAD_FILL
    ws.freeze_panes = f"A{ws.max_row + 1}"  # a string: does not create a cell (append would skip a row)


README_LINES = (
    "README - prepared inputs (the prepare step)",
    "",
    "What this is: what the prepare step read from the uploaded documents and wrote as the valuation's inputs, for review.",
    "MetIQ (AI) reads every document: it sorts each file (appraisal, rent roll, operating statement), then reads the rows,",
    "lines and figures. No code parses or classifies a document. Hover a header with a red corner for what it is and feeds.",
    "",
    "Sheets",
    "Summary: the files read, what each was used as and why; placeholders (values not in the documents); notes and mappings.",
    "Rent roll: the rows written to the valuation's rent roll (one per suite or unit-mix row).",
    "Rent roll source: every row MetIQ read, with live totals (area, occupancy, in-place and market rent, loss to lease).",
    "Operations: the base-period lines written to the valuation, each coded to the chart of accounts (base_rent, taxes, ...),",
    "with EGI, total opex and NOI recomputed live from the lines.",
    "TTM build: how the trailing 12 months ending nearest the as-of date was combined from the statements' columns.",
    "Appraisal extract: each appraisal figure, the page it was read from and the words on that page.",
    "Tie-out: each document's printed totals vs the totals recomputed from its rows; Ties = FALSE is shaded and warned.",
    "Warnings: everything to review before relying on the valuation (missing documents, totals that do not tie, ...).",
    "",
    "Next: the valuation run reads these inputs and writes the valuation workbook (see its README tab).",
)


def _readme(wb) -> None:
    """First sheet: how the prepare step and this workbook work (2026-11-21, user: "add a readme to the excel")."""
    ws = wb.create_sheet("README", 0)
    for line in README_LINES:
        ws.append([line])
    ws["A1"].font = Font(bold=True, size=13)
    ws["A7"].font = BOLD
    ws.column_dimensions["A"].width = 130
    wb.active = 1  # still opens on Summary


FIGURE_LABEL_SHEETS = ("Rent roll source", "Operations", "TTM build")
"""Sheets whose computed-figure rows have their label in column A (the rest of column A is data)."""


def _annotate(wb) -> None:
    """Field notes (``collateral_notes``) on header cells and column-A figure labels: what the field is, how it is
    calculated, what it feeds.  Column A is looked at only on the sheets whose figure rows carry their label there; a
    data cell elsewhere is never annotated, even when its text equals a header."""
    from openpyxl.comments import Comment  # noqa: PLC0415

    from avm.ingest.collateral_notes import prep_note  # noqa: PLC0415

    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.fill != HEAD_FILL and not (c.column == 1 and ws.title in FIGURE_LABEL_SHEETS):
                    continue
                note = prep_note(ws.title, c.value)
                if note:
                    c.comment = Comment(note, "AVM", width=420, height=150)


def _widths(ws, widths: dict[str, int]) -> None:
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


SRC_COLS = ["row_no", "suite_id", "tenant_name", "unit_type", "status", "area_sf", "inplace_monthly", "inplace_annual",
            "market_monthly", "loss_to_lease_monthly", "units", "occupied_units", "vacant_market_total",
            "other_charges_monthly"]
"""Per row: area, rents and market rent are per unit; ``units`` / ``occupied_units`` are what the row stands for (a
unit-mix row: its type's counts; a unit row: 1 and 1/0), so every figure is a units-weighted sum (= figures())."""


def workbook_bytes(report: dict[str, Any], rr_rows: list[dict[str, Any]], ops_rows: list[dict[str, Any]],
                   extract: dict[str, Any] | None, entries: list, checks: list) -> bytes:
    from avm.ingest.collateral import RR_HEADER, OPS_HEADER, _annual, _units  # noqa: PLC0415 - avoid an import cycle

    wb = Workbook()
    # ---------------------------------------------------------------- Summary
    ws = wb.active
    ws.title = "Summary"
    ws.append([f"Prepared inputs for loan {report['loan_id']}, batch {report['batch']}, as of {report['as_of']}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append(["Every value was prepared automatically from uploaded documents. The appraisal extract was approved "
               "automatically (reviewed_by: automatic); no person reviewed it."])
    ws.append([])
    ws.append(["Files read"])
    ws[f"A{ws.max_row}"].font = BOLD
    _header(ws, ["File", "Kind", "Used", "Reason", "SHA-256"])
    ws.freeze_panes = None
    for r in report["read"]:
        ws.append([_safe(r["file"]), r["kind"], "yes" if r["used"] else "no", _safe(r["reason"]), r["sha256"]])
    ws.append([])
    ws.append(["Placeholders (not in the documents)"])
    ws[f"A{ws.max_row}"].font = BOLD
    _header(ws, ["File", "Field", "Value", "Reason"])
    ws.freeze_panes = None
    for p in report["placeholders"]:
        ws.append([p["file"], p["field"], _safe(p["value"]), _safe(p["reason"])])
    ws.append([])
    ws.append(["Notes and mappings"])
    ws[f"A{ws.max_row}"].font = BOLD
    for n in report["notes"]:
        ws.append([_safe(n)])
    for m in report["mappings"]:
        ws.append([_safe(f"{m['label']} -> {m['line_code']}: {m['note']}")])
    ws.append([])
    ws.append(["Files written: see report.json next to this workbook (paths and SHA-256)."])
    _widths(ws, {"A": 48, "B": 22, "C": 18, "D": 70, "E": 66})

    # ---------------------------------------------------------------- Rent roll (prepared)
    ws = wb.create_sheet("Rent roll")
    _header(ws, list(RR_HEADER))
    for r in rr_rows:
        ws.append([_safe(r.get(k)) for k in RR_HEADER])
    n = len(rr_rows)
    if n:
        ws.append(["Total", None, f"=SUM(C2:C{n + 1})", None, None, None, None, None, f"=SUM(I2:I{n + 1})",
                   f"=SUM(J2:J{n + 1})"])
        ws.cell(row=n + 2, column=1).font = BOLD
    _widths(ws, {"A": 14, "B": 26, "C": 12})

    # ---------------------------------------------------------------- Rent roll source (unit / suite rows)
    ws = wb.create_sheet("Rent roll source")
    _header(ws, SRC_COLS)
    for e in entries:
        u, o = _units(e)
        ipm = (e.rent_monthly if e.rent_monthly is not None else _annual(e) / 12) if o else 0.0
        ann = (_annual(e) if not e.unit_count else ipm * 12) if o else 0.0
        mkt = e.market_rent_monthly
        oc = (e.other_charges_monthly or 0.0) if o else 0.0
        ws.append([e.row_no, _safe(e.suite_id), _safe(e.tenant_name), _safe(e.unit_type), e.status,
                   e.area_sf, ipm, ann, mkt, None, u, o, None, oc])
        r = ws.max_row
        ws.cell(row=r, column=10, value=f'=IF(AND(L{r}>0,I{r}<>""),I{r}-G{r},0)')
        ws.cell(row=r, column=13, value=e.vacant_market_rent_monthly if (e.unit_count and e.vacant_market_rent_monthly
                                                                         is not None) else f"=N(I{r})*(K{r}-L{r})")
    last = ws.max_row
    nr = float(report.get("rent_roll_non_revenue_units") or 0.0)
    other_units = float(report.get("rent_roll_other_units") or 0.0)
    rng = lambda col: f"'Rent roll source'!{col}2:{col}{max(last, 2)}"  # noqa: E731
    fig_row = last + 2
    figs = [
        # non-revenue units set aside and non-apartment units left out still count toward the roll's printed total
        ("unit_count", f"=SUM({rng('K')})" + (f"+{nr:g}" if nr else "") + (f"+{other_units:g}" if other_units else "")),
        ("total_sf", f"=SUMPRODUCT({rng('F')},{rng('K')})"),
        ("occupied_count", f"=SUM({rng('L')})"),
        ("occupancy_pct", None),
        ("inplace_rent_monthly", f"=SUMPRODUCT({rng('G')},{rng('L')})"),
        ("inplace_rent_annual", f"=SUMPRODUCT({rng('H')},{rng('L')})"),
        ("market_rent_monthly", f"=SUMPRODUCT({rng('I')},{rng('K')})"),
        ("loss_to_lease", f"=SUMPRODUCT({rng('J')},{rng('L')})"),
        ("vacancy_at_market", f"=SUM({rng('M')})"),
        ("total_charges_monthly", f"=SUMPRODUCT({rng('G')},{rng('L')})+SUMPRODUCT({rng('N')},{rng('L')})"),
        ("non_revenue_count", f"={nr:g}"),
        ("other_units_count", f"={other_units:g}"),
    ]
    ws.cell(row=fig_row, column=1, value="Figures recomputed from the rows").font = BOLD
    fig_cell: dict[str, str] = {}
    for i, (name, f) in enumerate(figs, start=fig_row + 1):
        ws.cell(row=i, column=1, value=name)
        fig_cell[name] = f"'Rent roll source'!$B${i}"
        if name == "occupancy_pct":
            ws.cell(row=i, column=2, value=f"=IF(B{fig_row + 1}=0,0,B{fig_row + 3}/B{fig_row + 1})")
        else:
            ws.cell(row=i, column=2, value=f)
    for name, base in (("gross_potential_rent_annual", "market_rent_monthly"), ("loss_to_lease_annual", "loss_to_lease"),
                       ("vacancy_at_market_annual", "vacancy_at_market")):
        i = ws.max_row + 1
        ws.cell(row=i, column=1, value=name)
        ws.cell(row=i, column=2, value=f"={fig_cell[base]}*12")
        fig_cell[name] = f"'Rent roll source'!$B${i}"
    _widths(ws, {"A": 28, "B": 16, "C": 24})

    # ---------------------------------------------------------------- Operations
    ws = wb.create_sheet("Operations")
    _header(ws, list(OPS_HEADER) + ["egi_factor"])
    ded = {"vacancy_loss", "credit_loss", "concessions"}
    subs = {"egi", "total_opex", "noi", "ncf", "occupancy", "dscr"}
    for r in ops_rows:
        code = r["line_code"]
        factor = 0 if code in subs else (-1 if code in ded else (1 if r["section"] == "revenue" else 0))
        ws.append([_safe(r.get(k)) for k in OPS_HEADER] + [factor])
    m = ws.max_row
    orng = lambda col: f"Operations!${col}$2:${col}${max(m, 2)}"  # noqa: E731
    ops_formula = {
        "egi": f"=SUMPRODUCT({orng('G')},{orng('J')})",
        "total_opex": f'=SUMIFS({orng("G")},{orng("F")},"opex",{orng("D")},"<>total_opex")',
        "noi": f'=SUMIF({orng("D")},"egi",{orng("G")})-SUMIF({orng("D")},"total_opex",{orng("G")})',
    }
    if ops_rows:
        ws.append([])
        ws.append(["Recomputed from the rows (V-IN-20)"])
        ws.cell(row=ws.max_row, column=1).font = BOLD
        for k, f in ops_formula.items():
            ws.append([k, f])
    _widths(ws, {"A": 12, "B": 12, "D": 22, "E": 50})

    # ---------------------------------------------------------------- TTM build (avm.ingest.ttm)
    ttm = report.get("ttm")
    if ttm:
        from openpyxl.utils import get_column_letter  # noqa: PLC0415

        ws = wb.create_sheet("TTM build")
        ws.append([f"Trailing 12 months {ttm['start']} to {ttm['end']}, method: {ttm['method']}. Each line = "
                   "SUMPRODUCT(coefficients, the statement columns); blank = line not in that statement (0)."])
        ws["A1"].font = BOLD
        parts = ttm["parts"]
        n = len(parts)
        last = get_column_letter(2 + n)
        ttm_col = get_column_letter(3 + n)
        _header(ws, ["Line code", "Label"] + [f"{q['file']} [{q['label']}] {q['start']}..{q['end']}" for q in parts]
                + ["Trailing 12 months"])
        ws.append(["coefficient", None] + [q["coefficient"] for q in parts] + [None])
        coef_row = ws.max_row
        for ln in ttm["lines"]:
            r = ws.max_row + 1
            ws.append([ln["line_code"], _safe(ln["label"])] + list(ln["amounts"])
                      + [f"=SUMPRODUCT($C${coef_row}:${last}${coef_row},C{r}:{last}{r})"])
        _widths(ws, {"A": 20, "B": 40, ttm_col: 18})

    # ---------------------------------------------------------------- Appraisal extract
    ws = wb.create_sheet("Appraisal extract")
    _header(ws, ["Field", "Value", "Unit", "Source locator", "Extracted by", "Quote / placeholder text"])
    app_cell: dict[str, str] = {}
    if extract:
        for k in sorted(extract):
            v = extract[k]
            if isinstance(v, dict) and "value" in v:
                prov = v.get("prov") or {}
                who = "AI" if prov.get("ai_extracted") else ("placeholder" if "PLACEHOLDER" in str(prov.get("raw_text", ""))
                                                             else prov.get("extracted_by", ""))
                ws.append([k, _safe(v["value"]), v.get("unit"), prov.get("locator"), who, _safe(prov.get("raw_text"))])
                app_cell[k] = f"'Appraisal extract'!$B${ws.max_row}"
            elif not isinstance(v, (dict, list)):
                ws.append([k, _safe(v), None, None, "status" if k in ("status", "reviewed_by", "reviewed_at") else "",
                           None])
    _widths(ws, {"A": 22, "B": 22, "D": 14, "E": 14, "F": 90})

    # ---------------------------------------------------------------- Tie-out
    nr_units = float(report.get("rent_roll_non_revenue_units") or 0.0)
    ws = wb.create_sheet("Tie-out")
    _header(ws, ["Document", "Check", "Period", "Stated", "Recomputed", "Difference", "Tolerance", "Ties", "Flagged by",
                 "Note"])
    for c in checks:
        r = ws.max_row + 1
        rec: Any = c.recomputed
        if c.by == "code":
            if c.document == "rent roll vs statement":
                rec = {"gross_potential_rent": f"={fig_cell['gross_potential_rent_annual']}",
                       "loss_to_lease": f"={fig_cell['loss_to_lease_annual']}",
                       "vacancy_at_market": f"={fig_cell['vacancy_at_market_annual']}",
                       "inplace_rent_annual": f"={fig_cell['inplace_rent_annual']}"}.get(c.check, c.recomputed)
            elif c.check in fig_cell and entries and c.recomputed is not None:
                rec = f"={fig_cell[c.check]}"
                if "non-revenue units" in c.note and c.check == "occupied_count":  # the roll counts them as occupied
                    rec = f"={fig_cell['occupied_count']}+{nr_units:g}"
                elif "non-revenue units" in c.note and c.check == "occupancy_pct":
                    rec = f"=({fig_cell['occupied_count']}+{nr_units:g})/{fig_cell['unit_count']}"
            elif c.check in ops_formula and ops_rows and c.document not in ("rent roll vs statement",) and (
                    c.period == ((report.get("statement_period") or {}).get("label"))):  # the written (TTM) rows only
                rec = ops_formula[c.check]
        ws.append([_safe(c.document), c.check, _safe(c.period), c.stated, rec, None, c.tolerance, None, c.by, _safe(c.note)])
        if c.stated is not None and c.recomputed is not None:
            ws.cell(row=r, column=6, value=f"=D{r}-E{r}")
            if c.by == "code":
                if c.check == "occupancy_pct":
                    ws.cell(row=r, column=8, value=f"=ABS(F{r})<=0.0005")
                elif c.check == "occupancy":
                    ws.cell(row=r, column=8, value=f"=ABS(F{r})<=0.02")
                elif c.tolerance == 0:
                    ws.cell(row=r, column=8, value=f"=ABS(F{r})<0.5")
                elif c.scale is not None:  # tolerance measured against another figure (statement GPR)
                    ws.cell(row=r, column=8, value=f"=ABS(F{r})<=G{r}*MAX(ABS({c.scale!r}),1)+0.5")
                else:
                    ws.cell(row=r, column=8, value=f"=ABS(F{r})<=G{r}*MAX(ABS(D{r}),1)+0.5")
            else:
                ws.cell(row=r, column=8, value=bool(c.ties))
        else:
            ws.cell(row=r, column=8, value=c.ties)
        if c.ties is False:
            for cell in ws[r]:
                cell.fill = WARN_FILL
    _widths(ws, {"A": 34, "B": 28, "C": 10, "D": 16, "E": 16, "F": 14, "J": 70})

    # ---------------------------------------------------------------- Warnings
    ws = wb.create_sheet("Warnings")
    _header(ws, ["Code", "Message", "Document", "Expected", "Extracted", "Difference"])
    for w in report["warnings"]:
        ws.append([w["code"], _safe(w["message"]), _safe(w["document"]), _safe(w["expected"]), _safe(w["extracted"]),
                   w["difference"]])
    _widths(ws, {"A": 22, "B": 100, "C": 36})

    _readme(wb)
    _annotate(wb)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


__all__ = ["workbook_bytes"]
