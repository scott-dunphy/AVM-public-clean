"""Workbook vs engine parity after a real LibreOffice recalculation.

``recalc_problems(res, tmp)`` writes the workbook with sentinel cached values,
recalculates it with LibreOffice and returns every disagreement:

* a formula cell left at the sentinel, or an Excel error value;
* an engine-backed cell that differs from its engine value (``tol``), or that
  is not blank where the engine value is blank (a dropped approach);
* a headline named range that differs from the engine;
* ``Checks_AllPass`` not TRUE or ``Bridge_Check`` not 0.

Used by ``test_workbook_parity`` (promoted reviewer cases).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import openpyxl

from avm.contracts import EngineResult
from avm.reporting import layout, recalc, workbook
from avm.reporting.book import date_serial
from avm.reporting.formula import SENTINEL


def tol(expected: float) -> float:
    """$1 on a $10M value, 1e-6 on a rate: ``max(1e-6, 1e-7 |e|)``."""
    return max(1e-6, 1e-7 * abs(expected))


def with_debt(res: EngineResult, terms, curve=None) -> EngineResult:
    """``res`` with the loan's debt result attached, computed as the batch loan stage does (cli/loan_stage.run).
    ``curve`` is the trimmed forward curve of a floating loan (``RateCurve``), or None."""
    from avm.cli.loan_stage import grid_for
    from avm.contracts import LoanSettings
    from avm.engine.loan.run import debt_result
    from avm.ingest.loan_terms import build_loan_input

    s = res.inputs.settings
    ext = res.dcf.hold_extension_years if res.dcf is not None else 0
    grid = grid_for(s.frequency, s.hold_years, ext, res.inputs.as_of)
    inp = build_loan_input(terms, res.inputs.as_of, LoanSettings(round_payment_cents=True))
    if curve is not None:
        inp = inp.model_copy(update={"curve": curve})
    debt, _missing = debt_result(inp, grid)
    return res.model_copy(update={"debt": debt})


def headlines(res: EngineResult) -> dict[str, object]:
    ip, dcf, idx, rec = res.in_place, res.dcf, res.indexing, res.reconciliation
    lines = res.schedule.lines
    out = {
        "Val_DCF": dcf.value,
        "Val_Cap": ip.value,
        "Val_Index": idx.value if idx is not None else None,
        "Val_Reconciled": rec.value,
        "NOI_InPlace": ip.noi_in_place,
        "CF_NOI": list(lines["noi"]),
        "CF_CashFlow": list(lines["cash_flow"]),
    }
    from avm.reporting.loan_tabs import supported

    if supported(res.debt):  # the loan names exist only when the Loan tabs are built
        s = res.debt.schedule
        out.update({
            "Loan_Payment": s.payment_amount,
            "Loan_Balloon": s.balloon,
            "Loan_DebtService": sum(p.debt_service for p in res.debt.aligned.periods),
            "Loan_EndBalance": s.periods[-1].end_balance,
        })
    return out


def recalc_values(res: EngineResult, tmp: Path, tag: str):
    """``(book, values)`` with values read from the LibreOffice-recalculated copy."""
    book = layout.build(res)
    src = workbook.write(res, tmp / f"{tag}.xlsx", cached_values=False)
    out = recalc.recalculate(src, tmp / f"{tag}_recalc.xlsx")
    wb = openpyxl.load_workbook(out, data_only=True)
    vals = {}
    for (s, r, c), _v in book.evaluate("pure").items():
        g = wb[s].cell(r + 1, c + 1).value
        if isinstance(g, datetime):
            g = date_serial(g)
        vals[(s, r, c)] = g
    return book, vals


def recalc_problems(res: EngineResult, tmp: Path, tag: str) -> list[tuple]:
    book, vals = recalc_values(res, tmp, tag)
    out: list[tuple] = []
    stale = [k for k, v in vals.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and v == SENTINEL]
    if stale:
        out.append(("stale", stale[:5]))
    errs = [(k, v) for k, v in vals.items() if isinstance(v, str) and v.startswith("#")]
    if errs:
        out.append(("errors", errs[:5]))
    for sh in book.sheets.values():
        for (r, c), cell in sh.cells.items():
            if cell.kind != "formula" or not cell.has_engine:
                continue
            e = cell.engine
            if isinstance(e, bool):
                continue
            g = vals.get((sh.name, r, c))
            lab = sh.cells.get((r, 0))
            where = (sh.name, r + 1, lab.value if lab else None, c + 1)
            if e == "" or e is None:
                if g not in ("", None):
                    out.append(("cell", *where, g, e))
                continue
            if not isinstance(e, (int, float)):
                continue
            if not isinstance(g, (int, float)) or isinstance(g, bool) or abs(g - float(e)) > tol(float(e)):
                out.append(("cell", *where, g, e))
    nv = book.named_values(vals)
    for name, want in headlines(res).items():
        got = nv.get(name)
        if want is None:
            if got not in (None, ""):
                out.append(("headline", name, got, want))
        elif isinstance(want, list):
            for i, w in enumerate(want):
                g = got[i] if got is not None and i < len(got) else None
                if not isinstance(g, (int, float)) or abs(g - w) > tol(w):
                    out.append(("headline", name, i, g, w))
                    break
        elif not isinstance(got, (int, float)) or abs(got - want) > tol(want):
            out.append(("headline", name, got, want))
    if nv.get("Checks_AllPass") is not True:
        out.append(("Checks_AllPass", nv.get("Checks_AllPass")))
    bc = nv.get("Bridge_Check")
    if bc not in (None, "") and (not isinstance(bc, (int, float)) or abs(bc) > 1e-6):
        out.append(("Bridge_Check", bc))
    return out


__all__ = ["headlines", "recalc_problems", "recalc_values", "tol", "with_debt"]
