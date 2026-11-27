"""Truth -> base documents (before defects).

Base layouts:

* rent roll: canonical C.2 headers.  Clean CSV carries all 16 canonical columns
  (so it hits the identity mapping); messy xlsx carries only the columns used.
* operations: clean = canonical long CSV (C.2); messy = wide "house statement"
  (lines in rows, one column per period).
* OSAR: house layout (metadata block, then Line Item | Borrower Actual | Normalized).
* appraisal: two-page PDF (summary page, income-approach page).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from avm.contracts import LineCode, RentRollRow, Section

from avm.testkit.doc import Document, Row, Sheet
from avm.testkit.spec import Spec
from avm.testkit.truth import operations_rows, period_key, statement_lines, t12

RENT_ROLL_COLUMNS: tuple[str, ...] = tuple(RentRollRow.model_fields)
OPERATIONS_COLUMNS = (
    "period_start", "period_end", "period_type", "line_code", "line_label", "section", "amount", "recoverable",
    "occupancy_pct",
)  # fmt: skip
ALWAYS_RR = ("suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_start", "lease_exp")
OSAR_TITLE = "Operating Statement Analysis Report"


def mdy(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def money(v: float) -> str:
    return f"${v:,.0f}"


# ---------------------------------------------------------------- rent roll


def render_rent_roll(spec: Spec, fmt: str, clean: bool) -> Document:
    rows = [s.canonical().model_dump(mode="python") for s in spec.rent_roll]
    if clean:
        cols = list(RENT_ROLL_COLUMNS)
    else:
        cols = [c for c in RENT_ROLL_COLUMNS if c in ALWAYS_RR or any(r.get(c) is not None for r in rows)]
    sheet = Sheet(name="Rent Roll", rows=[Row.of(list(cols), kind="header")], columns=list(cols))
    for r in rows:
        vals: list[Any] = []
        for c in cols:
            v = r.get(c)
            if hasattr(v, "value"):  # enums
                v = v.value
            vals.append(v)
        sheet.rows.append(Row.of(vals, kind="data", key=r["suite_id"]))
    return Document("rent_roll", fmt, [sheet], title=f"{spec.property.property_name} Rent Roll",
                    meta={"rent_basis": None})  # fmt: skip


# ---------------------------------------------------------------- operations


def render_operations(spec: Spec, fmt: str) -> Document:
    if fmt == "csv":
        sheet = Sheet(name="Operations", rows=[Row.of(list(OPERATIONS_COLUMNS), kind="header")],
                      columns=list(OPERATIONS_COLUMNS))  # fmt: skip
        for r in operations_rows(spec):
            d = r.model_dump(mode="python")
            vals = [d[c].value if hasattr(d[c], "value") else d[c] for c in OPERATIONS_COLUMNS]
            sheet.rows.append(Row.of(vals, kind="data", key=str(r.line_code)))
        return Document("operations", "csv", [sheet], title=f"{spec.property.property_name} Operations")
    periods = spec.quarter_periods() + spec.annual_periods()
    q_keys = [period_key(s, e) for s, e, _ in spec.quarter_periods()]
    headers = ["Line Item", "Recoverable"]
    columns: list[str | None] = ["label", "recoverable"]
    period_meta = []
    for start, end, p in periods:
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        headers.append(f"{months} Months Ended {mdy(end)}")
        columns.append(f"p:{period_key(start, end)}")
        period_meta.append({"key": period_key(start, end), "months": months, "header": headers[-1]})
    sheet = Sheet(name="Operating Statement", rows=[Row.of(headers, kind="header")], columns=columns)
    per_period = [statement_lines(spec, p.amounts) for _, _, p in periods]
    for i, (code, label, section, _, rec) in enumerate(per_period[0]):
        vals: list[Any] = [label, "" if rec is None else ("Y" if rec else "N")]
        vals += [pl[i][3] for pl in per_period]
        sheet.rows.append(Row.of(vals, kind="subtotal" if section == Section.SUBTOTAL else "data", key=str(code)))
    if any(p.occupancy_pct is not None for _, _, p in periods):
        vals = ["Occupancy", ""] + [p.occupancy_pct for _, _, p in periods]
        sheet.rows.append(Row.of(vals, kind="data", key="occupancy"))
    t_start, t_end, _, _ = t12(spec)
    return Document(
        "operations", "xlsx" if fmt == "xlsx" else fmt, [sheet], title=f"{spec.property.property_name} Operating Statement",
        meta={"periods": period_meta, "quarter_keys": q_keys, "t12_quarter_keys": q_keys[-4:],
              "latest_quarter": q_keys[-1], "annual_keys": [period_key(s, e) for s, e, _ in spec.annual_periods()]},
    )  # fmt: skip


# ---------------------------------------------------------------- OSAR


def osar_amounts(spec: Spec) -> tuple[list[tuple[LineCode, str, Section, float, bool | None]], list[Any]]:
    _, _, t_amounts, _ = t12(spec)
    actual = statement_lines(spec, t_amounts)
    normalized = statement_lines(spec, {**t_amounts, **spec.osar.normalized})
    return actual, normalized


def render_osar(spec: Spec, fmt: str) -> Document:
    o = spec.osar
    actual, normalized = osar_amounts(spec)
    rows = [
        Row.of([OSAR_TITLE], kind="title"),
        Row.of(["Property", spec.property.property_name], kind="meta", key="property"),
        Row.of(["Loan ID", spec.loan_key], kind="meta", key="loan"),
        Row.of(["Statement Date", mdy(o.statement_date)], kind="meta", key="statement_date"),
        Row.of(["Period", f"{mdy(o.period_start)} - {mdy(o.period_end)}"], kind="meta", key="period"),
        Row.of(["Occupancy", o.occupancy_pct], kind="meta", key="occupancy"),
    ]
    if o.dscr_noi is not None:
        rows.append(Row.of(["DSCR (NOI)", o.dscr_noi], kind="meta", key="dscr_noi"))
    if o.dscr_ncf is not None:
        rows.append(Row.of(["DSCR (NCF)", o.dscr_ncf], kind="meta", key="dscr_ncf"))
    rows.append(Row.of([], kind="blank"))
    rows.append(Row.of(["Line Item", "Borrower Actual", "Normalized"], kind="header"))
    for a, n in zip(actual, normalized, strict=True):
        rows.append(Row.of([a[1], a[3], n[3]], kind="subtotal" if a[2] == Section.SUBTOTAL else "data", key=str(a[0])))
    sheet = Sheet(name="OSAR", rows=rows, columns=["label", "actual", "normalized"], col_widths=[90, 50, 50])
    return Document("osar", fmt, [sheet], title=f"{spec.property.property_name} {OSAR_TITLE}")


# ---------------------------------------------------------------- appraisal


def render_appraisal(spec: Spec) -> Document:
    ap, prop = spec.appraisal, spec.property
    p1 = [
        Row.of([f"{ap.appraiser} - Appraisal Report (synthetic test document)"], kind="title"),
        Row.of([f"Subject Property: {prop.property_name}"], kind="meta", key="subject"),
        Row.of([f"Address: {prop.address}, {prop.city} {prop.state} {prop.zip}"], kind="meta", key="address"),
        Row.of([f"Property Type: {prop.property_type.value}"], kind="meta", key="property_type"),
        Row.of([f"Effective Date of Value: {mdy(ap.effective_date)}"], kind="meta", key="effective_date"),
        Row.of([f"As-Is Market Value: {money(ap.value_as_is)}"], kind="meta", key="value_as_is"),
        Row.of([f"Overall Capitalization Rate: {ap.cap_rate * 100:.2f}%"], kind="meta", key="cap_rate"),
        Row.of([f"Discount Rate: {ap.discount_rate * 100:.2f}%"], kind="meta", key="discount_rate"),
    ]
    if ap.exit_cap_rate is not None:
        p1.append(Row.of([f"Terminal Capitalization Rate: {ap.exit_cap_rate * 100:.2f}%"], kind="meta", key="exit_cap"))
    p1 += [
        Row.of([f"Net Operating Income ({ap.noi_basis.value}): {money(ap.noi)}"], kind="meta", key="noi"),
        Row.of([f"Vacancy and Collection Loss: {ap.vacancy_pct * 100:.1f}%"], kind="meta", key="vacancy"),
        Row.of([f"Occupancy: {ap.occupancy * 100:.1f}%"], kind="meta", key="occupancy"),
        Row.of([f"Net Rentable Area: {prop.nra_sf:,.0f} SF"], kind="meta", key="nra"),
    ]
    p2 = [
        Row.of(["Income Approach"], kind="title"),
        Row.of(["Market Rent Conclusions"], kind="meta"),
        Row.of(["Unit Type", "Market Rent", "Basis"], kind="header"),
    ]
    for m in ap.market_rent:
        p2.append(Row.of([m.unit_type, f"{m.rent:,.2f}", m.basis.value], kind="data", key=m.unit_type))
    p2.append(Row.of([f"Direct Capitalization: NOI {money(ap.noi)} / {ap.cap_rate * 100:.2f}% indicates "
                      f"{money(ap.noi / ap.cap_rate)}"], kind="meta", key="direct_cap"))  # fmt: skip
    pages = [
        Sheet(name="page1", rows=p1, columns=["text"]),
        Sheet(name="page2", rows=p2, columns=["unit_type", "rent", "basis"], col_widths=[70, 60, 60]),
    ]
    return Document("appraisal", "pdf", pages, title=f"{prop.property_name} Appraisal (synthetic)")


def render(doc_type: str, spec: Spec, fmt: str, clean: bool) -> Document:
    if doc_type == "rent_roll":
        return render_rent_roll(spec, fmt, clean)
    if doc_type == "operations":
        return render_operations(spec, fmt)
    if doc_type == "osar":
        return render_osar(spec, fmt)
    if doc_type == "appraisal":
        return render_appraisal(spec)
    raise ValueError(doc_type)  # pragma: no cover


__all__ = ["OPERATIONS_COLUMNS", "OSAR_TITLE", "RENT_ROLL_COLUMNS", "mdy", "money", "osar_amounts", "render"]
