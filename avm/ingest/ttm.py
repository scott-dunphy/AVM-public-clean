"""Trailing-12-month (TTM) base period built from every uploaded operating statement (``avm prepare-loan``).

Statements come as annual columns, year-to-date (YTD) columns, quarters or months, often in more than one file.
The engine wants one 12-month period ending close to the as-of date.  This module picks the most recent
statement data and combines period columns linearly, best method first:

1. **chain**      contiguous columns that add up to exactly 12 months ending at the latest period end
                  (12 months, 4 quarters, YTD + the quarters before it): coefficients 1, exact.
2. **ytd_swap**   YTD + prior full year - prior-year YTD of the same length: exact.
3. **blended**    YTD + prior full year x (12 - m) / 12: the missing months at last year's monthly average.
4. **annualized** YTD x 12 / m: no full year to blend with; lumpy lines (taxes, insurance) are flagged.

A latest full year that ends on or after the latest partial period is used as is (method ``annual``).
Every combination is linear, so subtotal identities (EGI, total opex, NOI) still tie when each column ties.
The engine is unchanged: the result is written as one ``actual`` 12-month period.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from avm.contracts import add_months
from avm.contracts.text import alnum_words
from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal

LUMPY = {"real_estate_taxes", "insurance"}
SWING_TOL = 0.25
"""A blended or annualized opex line more than 25% away from the prior full year is a warning."""


@dataclass(frozen=True)
class Column:
    """One period column of one statement file."""

    src: int  # index of the statement (file) in the list passed in
    k: int  # column index within that statement
    file: str
    label: str
    start: date
    end: date
    months: int
    months_assumed: bool = False  # length not stated: inferred from the label / fiscal year
    filled: int = 0  # lines with an amount in this column (two tabs of one workbook giving the same months: the
    # one with the line detail is used)


@dataclass
class TTM:
    method: str  # chain | ytd_swap | blended | annualized | annual
    end: date
    start: date
    parts: list[tuple[Column, float]]  # (column, coefficient)
    proposal: StatementProposal  # one-period proposal holding the combined lines
    warnings: list[tuple[str, str]] = field(default_factory=list)  # (code, message)
    notes: list[str] = field(default_factory=list)
    lines: list[dict] = field(default_factory=list)  # per line: code, label, component amounts, ttm (report / Excel)

    @property
    def label(self) -> str:
        return f"TTM {self.start.isoformat()}..{self.end.isoformat()}"

    def describe(self) -> str:
        terms = " + ".join(f"{c:g} x {p.file} [{p.label}]" for p, c in self.parts)
        return f"{self.method}: {terms}"


def _start(end: date, months: int) -> date:
    return add_months(end + timedelta(days=1), -months)


def columns(props: list[tuple[str, StatementProposal]], fy_end_month: int) -> list[Column]:
    """Dated columns of every statement.  What a column is (its end date, length and basis) is MetIQ's read (the
    statement read, filled from the document classification; 2026-11-21, user: "move any and all classification to
    AI"); no label is parsed by code.  Columns MetIQ marked budget / pro forma / variance, and columns it gave no end
    date or no length, are left out."""
    out = []
    for s, (file, prop) in enumerate(props):
        for k, p in enumerate(prop.periods):
            if getattr(p, "basis", "unknown") not in ("actual", "unknown"):
                continue  # MetIQ marked the column budget / pro forma / variance
            end, months, assumed = p.end_date, (p.months or 0), False
            if end is None or not 1 <= months <= 12:
                continue
            filled = sum(1 for ln in prop.lines if ln.amounts[k] is not None)
            out.append(Column(s, k, file, p.label, _start(end, months), end, months, assumed, filled))
    return out


def _key(ln: StatementLine) -> tuple[str, str]:
    return ln.line_code, alnum_words(ln.label)


def combine(props: list[tuple[str, StatementProposal]], parts: list[tuple[Column, float]], label: str, end: date,
            notes: list[str]) -> tuple[StatementProposal, list[dict]]:
    """One-period proposal: each line = sum(coefficient x the column's amount).  Lines are matched across files by
    (code, label); a line a file lacks under that label is matched by code when that file has exactly one line with
    the code, otherwise it counts 0 for that file (noted)."""
    order: list[tuple[str, str]] = []
    first: dict[tuple[str, str], StatementLine] = {}
    # only the pages (workbook tabs) that give an amount to a column used: another tab's lines (FY2024 when the FY2025
    # tab is used, a budget tab) are not part of this period, not even as zero rows
    used = {(c.src, ln.page) for c, _ in parts for ln in props[c.src][1].lines if ln.amounts[c.k] is not None}

    def lines_of(col: Column) -> list[StatementLine]:
        return [ln for ln in props[col.src][1].lines if (col.src, ln.page) in used]

    for col, _ in parts:
        for ln in lines_of(col):
            key = _key(ln)
            if key not in first:
                first[key] = ln
                order.append(key)
    lines, table = [], []
    for key in order:
        total, comps = 0.0, []
        for col, coef in parts:
            src_lines = lines_of(col)
            match = [ln for ln in src_lines if _key(ln) == key]
            if not match:
                same_code = [ln for ln in src_lines if ln.line_code == key[0]]
                if len(same_code) == 1 and sum(1 for k2 in order if k2[0] == key[0]) == 1:
                    match = same_code
            amt = sum((ln.amounts[col.k] or 0.0) for ln in match) if match else None
            if amt is None and coef:
                notes.append(f"TTM: line {first[key].label!r} not in {col.file} [{col.label}]; counted as 0 there")
            comps.append(amt)
            total += coef * (amt or 0.0)
        ln0 = first[key]
        lines.append(ln0.model_copy(update={"amounts": (round(total, 2),)}))
        table.append({"line_code": key[0], "label": ln0.label, "amounts": comps, "ttm": round(total, 2)})
    prop = StatementProposal(periods=(StatementPeriod(label=label, end_date=end, months=12),), lines=tuple(lines))
    return prop, table


def _walk(cols: list[Column], end: date, months: int) -> list[Column]:
    """Contiguous columns ending at ``end``, longest column first at each step, until ``months`` are covered or no
    column fits (the result may cover fewer months)."""
    chain: list[Column] = []
    cur, total = end, 0
    while total < months:
        fits = [c for c in cols if c.end == cur and c.months <= months - total]
        if not fits:
            break
        c = max(fits, key=lambda c: (c.months, not c.months_assumed, -c.src, c.filled))
        chain.append(c)
        total += c.months
        cur = c.start - timedelta(days=1)
    return chain


def _span(chain: list[Column]) -> int:
    return sum(c.months for c in chain)


def _names(chain: list[Column]) -> str:
    return " + ".join(f"{c.label} ({c.file})" for c in chain)


def _noi(props: list[tuple[str, StatementProposal]], c: Column) -> float | None:
    vals = [ln.amounts[c.k] for ln in props[c.src][1].lines if ln.line_code == "noi" and ln.amounts[c.k] is not None]
    return sum(vals) if vals else None


def _same_months(props: list[tuple[str, StatementProposal]], cols: list[Column], parts: list[tuple[Column, float]],
                 warnings: list[tuple[str, str]], notes: list[str]) -> None:
    """Another column covering exactly the months of a column used (a year tab and a T-12 tab, two files for one
    year): only one is used, never both. Noted; a warning when their NOI differs by more than 0.5%."""
    for c, _ in parts:
        for o in cols:
            if o is c or (o.start, o.end) != (c.start, c.end):
                continue
            notes.append(f"TTM: {o.file} [{o.label}] covers the same months as {c.file} [{c.label}]; only the latter "
                         "is used")
            a, b = _noi(props, c), _noi(props, o)
            if a is not None and b is not None and abs(a - b) > 0.005 * max(abs(a), abs(b), 1.0):
                warnings.append(("OPS-PERIOD-CONFLICT", f"{c.file} [{c.label}] and {o.file} [{o.label}] cover the same "
                                 f"months but print NOI {a:,.0f} vs {b:,.0f}; {c.label} is used, check which is right"))


def build(props: list[tuple[str, StatementProposal]], as_of: date, fy_end_month: int) -> TTM | None:
    """The most recent 12 months the statements support, or ``None`` when no column is dated."""
    cols = [c for c in columns(props, fy_end_month) if c.end <= as_of]  # nothing after the valuation date
    if not cols:
        return None
    end = max(c.end for c in cols)
    warnings: list[tuple[str, str]] = []
    method, parts = "", []
    chain = _walk(cols, end, 12)
    if _span(chain) == 12:
        method = "annual" if len(chain) == 1 else "chain"
        parts = [(c, 1.0) for c in chain]
    else:
        ytd = chain  # the most recent partial year: contiguous columns ending at the latest period end
        m = _span(ytd)
        ytd_start = ytd[-1].start
        fy = max((c for c in cols if c.months == 12 and c.end == ytd_start - timedelta(days=1)),
                 key=lambda c: (not c.months_assumed, -c.src), default=None)
        prior_end = add_months(end + timedelta(days=1), -12) - timedelta(days=1)
        prior = _walk(cols, prior_end, m) if fy is not None else []
        if fy is not None and _span(prior) == m and prior[-1].start >= fy.start:
            method, parts = "ytd_swap", [(c, 1.0) for c in ytd] + [(fy, 1.0)] + [(c, -1.0) for c in prior]
        elif fy is not None:
            method, parts = "blended", [(c, 1.0) for c in ytd] + [(fy, (12 - m) / 12)]
            warnings.append(("OPS-TTM-BLENDED", f"no prior-year {m}-month figures: trailing 12 months = {_names(ytd)} "
                             f"+ {12 - m}/12 of {fy.label} ({fy.file}), i.e. the missing months at last year's "
                             "monthly average"))
        else:
            method, parts = "annualized", [(c, 12 / m) for c in ytd]
            warnings.append(("OPS-TTM-ANNUALIZED", f"only {m} months available: trailing 12 months = {_names(ytd)} "
                             f"x 12/{m}; seasonal and once-a-year items (taxes, insurance) may be off"))
        for c in ytd:
            if c.months_assumed:
                warnings.append(("OPS-TTM-MONTHS-ASSUMED", f"{c.file} [{c.label}]: period length not stated; taken "
                                 f"as {c.months} months (fiscal year start to {c.end})"))
    ttm_end = end
    ttm_start = _start(end, 12)
    notes: list[str] = []
    _same_months(props, cols, parts, warnings, notes)
    label = f"TTM {ttm_start.isoformat()}..{ttm_end.isoformat()}"
    prop, table = combine(props, parts, label, ttm_end, notes)
    t = TTM(method, ttm_end, ttm_start, parts, prop, warnings, notes, table)
    if method in ("blended", "annualized"):
        fy = max((c for c in cols if c.months == 12 and c.end < end), key=lambda c: c.end, default=None)
        if fy is not None:
            base, _ = combine(props, [(fy, 1.0)], fy.label, fy.end, [])
            prior = {_key(ln): ln.amounts[0] for ln in base.lines}
            for ln in prop.lines:
                p = prior.get(_key(ln))
                a = ln.amounts[0]
                if p and a is not None and ln.line_code not in ("memo",) and abs(a - p) > SWING_TOL * abs(p) and (
                        ln.line_code in LUMPY or method == "annualized" or ln.line_code in ("total_opex", "noi")):
                    warnings.append(("OPS-TTM-SWING", f"{ln.label}: trailing 12 months {a:,.0f} vs {fy.label} {p:,.0f} "
                                     f"({(a - p) / p:+.0%}); check for timing of lump payments"))
        elif method == "annualized":
            lumpy = [ln.label for ln in prop.lines if ln.line_code in LUMPY]
            if lumpy:
                warnings.append(("OPS-TTM-LUMPY", "annualized lines often paid once or twice a year: "
                                 + ", ".join(lumpy)))
    gap = (as_of.year - ttm_end.year) * 12 + as_of.month - ttm_end.month
    if gap > 6:
        warnings.append(("OPS-TTM-STALE", f"the latest statement data ends {ttm_end} ({gap} months before the as-of "
                         f"date {as_of}); upload a more recent statement if there is one"))
    t.warnings = warnings
    return t
