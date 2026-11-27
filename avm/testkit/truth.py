"""Derived truth: canonical rows, subtotals, T-12 and per-suite values (written to ``truth/`` only)."""

from __future__ import annotations

from datetime import date
from typing import Any

from avm.contracts import LineCode, OperationsRow, PeriodType, Section

from avm.testkit.spec import DEDUCTION_CODES, Spec

SUBTOTAL_LABELS = {
    LineCode.EGI: "Effective Gross Income",
    LineCode.TOTAL_OPEX: "Total Operating Expenses",
    LineCode.NOI: "Net Operating Income",
    LineCode.NCF: "Net Cash Flow",
}


def period_key(start: date, end: date) -> str:
    """Key of a statement period in truth and targets: ``YYYY-MM-DD:YYYY-MM-DD``."""
    return f"{start.isoformat()}:{end.isoformat()}"


def subtotals(spec: Spec, amounts: dict[LineCode, float]) -> dict[LineCode, float]:
    """EGI, total opex, NOI and NCF from line amounts (as signed in the spec; deduction lines are positive
    magnitudes and are subtracted)."""
    rev = opex = cap = 0.0
    for ln in spec.operations.lines:
        v = float(amounts.get(ln.code, 0.0))
        if ln.section == Section.REVENUE:
            rev += -v if ln.code in DEDUCTION_CODES else v
        elif ln.section == Section.OPEX:
            opex += v
        elif ln.section == Section.CAPITAL:
            cap += v
    noi = rev - opex
    out = {LineCode.EGI: rev, LineCode.TOTAL_OPEX: opex, LineCode.NOI: noi}
    if any(ln.section == Section.CAPITAL for ln in spec.operations.lines):
        out[LineCode.NCF] = noi - cap
    return out


def statement_lines(spec: Spec, amounts: dict[LineCode, float]) -> list[tuple[LineCode, str, Section, float, bool | None]]:
    """Ordered statement lines incl. subtotals: (code, label, section, amount, recoverable)."""
    sub = subtotals(spec, amounts)
    out: list[tuple[LineCode, str, Section, float, bool | None]] = []
    for section, closing in ((Section.REVENUE, (LineCode.EGI,)), (Section.OPEX, (LineCode.TOTAL_OPEX, LineCode.NOI)),
                             (Section.CAPITAL, (LineCode.NCF,))):  # fmt: skip
        lines = [ln for ln in spec.operations.lines if ln.section == section]
        for ln in lines:
            out.append((ln.code, ln.label, ln.section, float(amounts[ln.code]), ln.recoverable))
        for code in closing:
            if code in sub:
                out.append((code, SUBTOTAL_LABELS[code], Section.SUBTOTAL, sub[code], None))
    return out


def operations_rows(spec: Spec) -> list[OperationsRow]:
    """Canonical long-format operations rows for every truth period (quarters then annual)."""
    rows: list[OperationsRow] = []
    for start, end, p in spec.quarter_periods() + spec.annual_periods():
        for code, label, section, amount, rec in statement_lines(spec, p.amounts):
            rows.append(
                OperationsRow(
                    period_start=start, period_end=end, period_type=PeriodType.ACTUAL, line_code=code,
                    line_label=label, section=section, amount=amount, recoverable=rec,
                    occupancy_pct=p.occupancy_pct,
                )  # fmt: skip
            )
    return rows


def t12(spec: Spec) -> tuple[date, date, dict[LineCode, float], float | None]:
    """Trailing twelve months from the last four quarters: (start, end, amounts, occupancy)."""
    last4 = spec.quarter_periods()[-4:]
    amounts = {ln.code: sum(float(q[2].amounts[ln.code]) for q in last4) for ln in spec.operations.lines}
    occ = last4[-1][2].occupancy_pct
    return last4[0][0], last4[-1][1], amounts, occ


def build_truth(spec: Spec) -> dict[str, Any]:
    """Everything the pipeline should recover, JSON-ready.  Written to ``truth/truth.json`` only."""
    suites = {}
    rr = []
    for s in spec.rent_roll:
        row = s.canonical()
        rr.append(row.model_dump(mode="json", exclude_none=True))
        suites[s.suite_id] = {
            "tenant_name": row.tenant_name,
            "vacant": row.is_vacant,
            "area_sf": row.area_sf,
            "annual_rent": row.normalized_annual_rent(),
            "lease_start": s.lease_start.isoformat() if s.lease_start else None,
            "lease_exp": s.lease_exp.isoformat() if s.lease_exp else None,
            "unit_type": s.unit_type,
        }
    periods: dict[str, dict[str, float | None]] = {}
    for start, end, p in spec.quarter_periods() + spec.annual_periods():
        vals: dict[str, float | None] = {str(k): float(v) for k, v in p.amounts.items()}
        vals.update({str(k): v for k, v in subtotals(spec, p.amounts).items()})
        vals["occupancy"] = p.occupancy_pct
        periods[period_key(start, end)] = vals
    t_start, t_end, t_amounts, t_occ = t12(spec)
    t_vals: dict[str, float | None] = {str(k): v for k, v in t_amounts.items()}
    t_vals.update({str(k): v for k, v in subtotals(spec, t_amounts).items()})
    t_vals["occupancy"] = t_occ
    merged = {**t_amounts, **spec.osar.normalized}
    osar_norm = {str(k): float(v) for k, v in merged.items()}
    osar_norm.update({str(k): v for k, v in subtotals(spec, merged).items()})
    ap = spec.appraisal
    return {
        "loan_id": spec.loan_key,
        "spec_name": spec.name,
        "as_of": spec.analysis.as_of.isoformat(),
        "rent_roll": rr,
        "suites": suites,
        "totals": {
            "total_area": sum(v["area_sf"] for v in suites.values()),
            "occupied_area": sum(v["area_sf"] for v in suites.values() if not v["vacant"]),
            "total_annual_rent": sum(v["annual_rent"] for v in suites.values()),
            "suite_count": len(suites),
        },
        "operations": [r.model_dump(mode="json") for r in operations_rows(spec)],
        "periods": periods,
        "t12": {"key": period_key(t_start, t_end), "values": t_vals},
        "osar": {
            "statement_date": spec.osar.statement_date.isoformat(),
            "period": period_key(spec.osar.period_start, spec.osar.period_end),
            "occupancy_pct": spec.osar.occupancy_pct,
            "dscr_noi": spec.osar.dscr_noi,
            "dscr_ncf": spec.osar.dscr_ncf,
            "normalized": osar_norm,
            "actual": t_vals,
        },
        "appraisal": {
            "effective_date": ap.effective_date.isoformat(),
            "value_as_is": ap.value_as_is,
            "cap_rate": ap.cap_rate,
            "discount_rate": ap.discount_rate,
            "exit_cap_rate": ap.exit_cap_rate,
            "noi": ap.noi,
            "noi_basis": str(ap.noi_basis),
            "vacancy_pct": ap.vacancy_pct,
            "occupancy": ap.occupancy,
            "market_rent": [m.model_dump(mode="json") for m in ap.market_rent],
        },
    }


__all__ = ["SUBTOTAL_LABELS", "build_truth", "operations_rows", "period_key", "statement_lines", "subtotals", "t12"]
