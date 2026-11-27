"""Operating statements -> base period, opex lines, other-income lines (B.4).

Base period, first available: override -> trailing 12 months ending within 12
months of ``as_of`` (sum of 4 contiguous quarters, or the latest annual
period) -> trailing 12 months inferred from shorter periods (YTD annualized,
YTD + prior year - prior YTD, ...) -> latest OSAR normalized year -> appraisal year-1 figures (V-IN-22).
Statement amounts are restated once to the analysis-year-1 price level with
``periods.restate`` (the exact expression the engine uses).
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from avm.contracts import (
    CapNoi,
    AppraisalExtract,
    Assumptions,
    BasePeriod,
    BasePeriodSource,
    FieldCatalog,
    GrowthKey,
    IncomeLine,
    Kernel,
    LineCode,
    OperationsRow,
    OpexLine,
    PeriodType,
    PropertyType,
    Provenance,
    Section,
    add_months,
    derived_prov,
    fiscal_year_label,
    period_length_months,
    restate,
    restatement_gap_months,
)

from avm.validation.ops_checks import DEDUCTION_CODES, T12_WINDOW_MONTHS, group_periods, in_t12_window, period_issues
from avm.validation.ops_checks import is_len as _is_len

OPEX_GROWTH_KEYS: dict[LineCode, GrowthKey] = {
    LineCode.REAL_ESTATE_TAXES: GrowthKey.TAX,
    LineCode.INSURANCE: GrowthKey.INSURANCE,
    LineCode.UTILITIES: GrowthKey.UTILITIES,
    LineCode.POWER: GrowthKey.UTILITIES,
}
SENIORS_VARIABLE_LINES = (LineCode.PAYROLL, LineCode.DIETARY, LineCode.UTILITIES)
NOT_OTHER_INCOME = {
    LineCode.BASE_RENT, LineCode.EXPENSE_REIMBURSEMENT, LineCode.ADMIN_FEE_REIMBURSEMENT, LineCode.POWER_REIMBURSEMENT,
    LineCode.TAX_REIMBURSEMENT, LineCode.VACANCY_LOSS, LineCode.CREDIT_LOSS, LineCode.CONCESSIONS, LineCode.EGI,
}  # fmt: skip
REIMBURSEMENT_CODES = frozenset({LineCode.EXPENSE_REIMBURSEMENT, LineCode.ADMIN_FEE_REIMBURSEMENT,
                                 LineCode.TAX_REIMBURSEMENT})
SUBTOTAL_CODES = {LineCode.EGI, LineCode.TOTAL_OPEX, LineCode.NOI, LineCode.NCF, LineCode.OCCUPANCY, LineCode.DSCR}


# ---------------------------------------------------------------- statement helpers


def apply_recoverable_defaults(rows: tuple[OperationsRow, ...] | list[OperationsRow], property_type: PropertyType | str,
                               catalog: FieldCatalog | None) -> tuple[OperationsRow, ...]:
    """Fill blank ``recoverable`` on opex rows from ``field_catalog.opex_recoverable_defaults`` (C.2).

    The management fee is never recoverable (B.5).  Lines without a default stay ``False``.
    """
    pt = PropertyType(property_type).value
    defaults = catalog.opex_recoverable_defaults if catalog is not None else {}
    out = []
    for r in rows:
        if r.section is Section.OPEX:
            if r.line_code is LineCode.MANAGEMENT_FEE:
                rec = False
            elif r.recoverable is not None:
                rec = r.recoverable
            else:
                rec = bool(defaults.get(r.line_code.value, {}).get(pt, False))
            if rec != r.recoverable:
                r = r.model_copy(update={"recoverable": rec})
        out.append(r)
    return tuple(out)


def fiscal_labels(rows: tuple[OperationsRow, ...] | list[OperationsRow], fiscal_year_end_month: int) -> dict[PeriodKey, int | None]:
    """Fiscal-year label of each statement period (by its end date); ``None`` unless 12 months long."""
    return {k: (fiscal_year_label(k[1], fiscal_year_end_month) if _is_len(k[0], k[1], 12) else None) for k in group_periods(rows)}


@dataclass(frozen=True)
class StatementLine:
    code: LineCode
    label: str
    section: Section
    amount: float
    recoverable: bool | None
    prov: Provenance | None


@dataclass(frozen=True)
class BaseSelection:
    """Selected base period with its lines (amounts at statement level, annual $)."""

    source: BasePeriodSource
    start: date
    end: date
    period_type: PeriodType
    lines: tuple[StatementLine, ...]
    occupancy: float | None  # statement occupancy, None if the statement gives none (a 0 counts as none)
    used_quarters: bool = False
    issues: tuple[str, ...] = ()
    occ_zero: bool = False  # the statement reported occupancy 0: treated as missing (V-IN-45)
    from_osar: bool = False  # selected from the OSAR (normalized or actuals), not the operating statement
    ttm_method: str | None = None  # inferred trailing 12 months (``avm.ingest.ttm``): blended, annualized, ...
    notes: tuple[str, ...] = ()  # how an inferred trailing 12 months was built (V-IN-45)

    def amount(self, code: LineCode) -> float | None:
        vals = [ln.amount for ln in self.lines if ln.code is code]
        return sum(vals) if vals else None

    def reimbursements(self) -> float | None:
        """Expense reimbursements including a separately printed admin fee (``LineCode.ADMIN_FEE_REIMBURSEMENT``) and
        tax recoveries (``LineCode.TAX_REIMBURSEMENT``)."""
        vals = [ln.amount for ln in self.lines if ln.code in REIMBURSEMENT_CODES]
        return sum(vals) if vals else None

    def tax_reimbursements(self) -> float | None:
        """Tax recoveries printed as their own line (``LineCode.TAX_REIMBURSEMENT``), else None."""
        return self.amount(LineCode.TAX_REIMBURSEMENT)

    def recoverable_opex(self, exclude: tuple[LineCode, ...] = ()) -> float:
        return sum(ln.amount for ln in self.lines if ln.section is Section.OPEX and ln.recoverable and ln.code not in exclude
                   and ln.code is not LineCode.MANAGEMENT_FEE)

    def total_opex_ex_fee(self, exclude: tuple[LineCode, ...] = ()) -> float:
        """Every opex line the engine projects as a fixed line (``build_opex_lines``), recoverable or not.

        The management fee (% of EGI) and ``exclude`` (power under pass-through) are left out, so this is
        exactly the engine pool when every fixed line is put in it (total-expense ratio tier).
        """
        return sum(ln.amount for ln in self.lines if ln.section is Section.OPEX and ln.code not in SUBTOTAL_CODES
                   and ln.code not in exclude and ln.code is not LineCode.MANAGEMENT_FEE)


def _lines_from(rows, provs, idx: list[int]) -> list[StatementLine]:
    return [StatementLine(rows[i].line_code, rows[i].line_label, rows[i].section, rows[i].amount, rows[i].recoverable,
                          provs[i] if provs is not None and i < len(provs) else None) for i in idx]


def _occ(rows, idx: list[int]) -> float | None:
    """Statement occupancy of a period; a reported 0 (or less) is missing, not data (no division by it)."""
    vals = [rows[i].occupancy_pct for i in idx if rows[i].occupancy_pct is not None and rows[i].occupancy_pct > 0]
    return vals[-1] if vals else None


def _occ_zero(rows, idx: list[int]) -> bool:
    return any(rows[i].occupancy_pct is not None and rows[i].occupancy_pct <= 0 for i in idx)


def trailing_12(rows: tuple[OperationsRow, ...] | list[OperationsRow], provs, as_of: date,
                period_type: PeriodType = PeriodType.ACTUAL) -> BaseSelection | None:
    """Trailing 12 months ending within ``T12_WINDOW_MONTHS`` (12) of ``as_of``: 4 contiguous quarters or the latest
    annual period.

    The later-ending candidate wins; on a tie the annual statement is used.
    Quarter sums: amounts add; occupancy is the average of the quarters' values.
    """
    groups = group_periods(rows)

    def in_window(end: date) -> bool:
        return in_t12_window(end, as_of)

    annual = [k for k in groups if k[2] is period_type and _is_len(k[0], k[1], 12) and in_window(k[1])]
    ann = max(annual, key=lambda k: k[1]) if annual else None
    quarters = sorted([k for k in groups if k[2] is period_type and _is_len(k[0], k[1], 3)], key=lambda k: k[1])
    chain: list[PeriodKey] | None = None
    issues = period_issues(rows, as_of)
    for last in reversed([q for q in quarters if in_window(q[1])]):
        seq = [last]
        while len(seq) < 4:
            prev = [q for q in quarters if q[1] == seq[0][0] - timedelta(days=1)]
            if len(prev) != 1:
                break
            seq.insert(0, prev[0])
        if len(seq) == 4:
            overl = [q for q in quarters if q not in seq and q[0] <= seq[-1][1] and q[1] >= seq[0][0]]
            if not overl:
                chain = seq
        break
    if chain is not None and (ann is None or chain[-1][1] > ann[1]):
        lines: OrderedDict[tuple[LineCode, Section], StatementLine] = OrderedDict()
        occs = []
        for q in chain:
            o = _occ(rows, groups[q])
            if o is not None:
                occs.append(o)
            for ln in _lines_from(rows, provs, groups[q]):
                key = (ln.code, ln.section)
                if key in lines:
                    prev = lines[key]
                    lines[key] = StatementLine(prev.code, prev.label, prev.section, prev.amount + ln.amount, prev.recoverable, prev.prov)
                else:
                    lines[key] = ln
        occ = sum(occs) / len(occs) if len(occs) == len(chain) else None
        return BaseSelection(BasePeriodSource.TRAILING_12, chain[0][0], chain[-1][1], period_type, tuple(lines.values()), occ,
                             used_quarters=True, issues=tuple(issues), occ_zero=any(_occ_zero(rows, groups[q]) for q in chain))
    if ann is not None:
        return BaseSelection(BasePeriodSource.TRAILING_12, ann[0], ann[1], period_type, tuple(_lines_from(rows, provs, groups[ann])),
                             _occ(rows, groups[ann]), issues=tuple(issues), occ_zero=_occ_zero(rows, groups[ann]))
    return None


def _months(start: date, end: date) -> int | None:
    """Whole calendar months from ``start`` to ``end`` (inclusive), ``None`` when the period is not whole months."""
    for n in range(1, 13):
        if add_months(start, n) - timedelta(days=1) == end:
            return n
    return None


def inferred_trailing_12(rows: tuple[OperationsRow, ...] | list[OperationsRow], provs, as_of: date,
                         period_type: PeriodType = PeriodType.ACTUAL) -> BaseSelection | None:
    """The most recent trailing 12 months the periods support, inferred when no 12-month period ends that late
    (2026-11-23, user: "for the direct cap we should use the most recent trailing twelve months available even if it
    is inferred based on what we already do").  The prepare step's own combination (``avm.ingest.ttm.build``):
    monthly / quarterly chains, YTD + prior year - prior YTD, YTD + the rest of the prior year at its monthly average,
    YTD annualized.  Must end within the trailing-12 window of ``as_of``; ``None`` otherwise."""
    from avm.contracts.prepare import StatementLine as PLine
    from avm.contracts.prepare import StatementPeriod, StatementProposal
    from avm.contracts.text import alnum_words
    from avm.ingest.ttm import build

    groups = group_periods(rows)
    keys = sorted((k for k in groups if k[2] is period_type and k[1] <= as_of and _months(k[0], k[1])),
                  key=lambda k: (k[1], k[0]))
    if not keys:
        return None
    order: list[tuple[str, str]] = []
    meta: dict[tuple[str, str], tuple[OperationsRow, Provenance | None]] = {}
    amounts: dict[tuple[str, str], list[float | None]] = {}
    for j, k in enumerate(keys):
        for i in groups[k]:
            r = rows[i]
            key = (r.line_code.value, alnum_words(r.line_label))
            if key not in amounts:
                order.append(key)
                amounts[key] = [None] * len(keys)
            amounts[key][j] = (amounts[key][j] or 0.0) + r.amount
            meta[key] = (r, provs[i] if provs is not None and i < len(provs) else None)  # latest period's row
    prop = StatementProposal(
        periods=tuple(StatementPeriod(label=f"{k[0].isoformat()}..{k[1].isoformat()}", end_date=k[1],
                                      months=_months(k[0], k[1]), basis="actual") for k in keys),
        lines=tuple(PLine(label=meta[key][0].line_label, line_code=key[0], page=0, quote="",
                          amounts=tuple(amounts[key])) for key in order))
    ttm = build([("operations", prop)], as_of, 12)
    if ttm is None or not in_t12_window(ttm.end, as_of):
        return None
    lines = []
    for ln in ttm.proposal.lines:
        r, pv = meta[(ln.line_code, alnum_words(ln.label))]
        lines.append(StatementLine(r.line_code, r.line_label, r.section, ln.amounts[0] or 0.0, r.recoverable, pv))
    used = [k for k in keys if any(c.end == k[1] and c.start == k[0] for c, coef in ttm.parts if coef)]
    latest = max(used, key=lambda k: k[1]) if used else keys[-1]
    notes = tuple(f"trailing 12 months {ttm.start}..{ttm.end} inferred ({ttm.method}): {m}" for _, m in ttm.warnings) \
        or (f"trailing 12 months {ttm.start}..{ttm.end} built from {len(used)} periods ({ttm.method})",)
    return BaseSelection(BasePeriodSource.TRAILING_12, ttm.start, ttm.end, period_type, tuple(lines),
                         _occ(rows, groups[latest]), issues=tuple(period_issues(rows, as_of)),
                         occ_zero=_occ_zero(rows, groups[latest]), ttm_method=ttm.method, notes=notes)


def latest_t12(rows, provs, as_of: date) -> BaseSelection | None:
    """A stated trailing 12 months, unless an inferred one ends later (an exact one wins a tie)."""
    exact = trailing_12(rows, provs, as_of)
    inferred = inferred_trailing_12(rows, provs, as_of)
    if inferred is not None and (exact is None or inferred.end > exact.end):
        return inferred
    return exact


def statement_noi(sel: BaseSelection) -> float | None:
    """The period's NOI as the statement gives it: the ``noi`` line, else EGI less operating expenses (the
    ``total_opex`` subtotal, else the opex lines)."""
    noi = sel.amount(LineCode.NOI)
    if noi is not None:
        return noi
    opex = sel.amount(LineCode.TOTAL_OPEX)
    if opex is None:
        lines = [ln.amount for ln in sel.lines if ln.section is Section.OPEX and ln.code not in SUBTOTAL_CODES]
        opex = sum(lines) if lines else None
    has_rev = any(ln.section is Section.REVENUE for ln in sel.lines) or sel.amount(LineCode.EGI) is not None
    return statement_egi(sel) - opex if opex is not None and has_rev else None


def cap_t12(ops_rows, ops_provs, osar_rows, osar_provs, base: BaseSelection, as_of: date, *,
            source: str = "operating_statement") -> CapNoi | None:
    """The direct cap's trailing-12 NOI when it is not the base period's (``EngineInput.cap_noi``, 2026-11-23).

    The latest trailing 12 months of the operating statement (stated, or inferred from partial periods:
    ``inferred_trailing_12``), else of the OSAR actuals.  ``None`` when the base period is an override, or a statement
    period at least as recent (the engine capitalizes the base period's NOI), or nothing is found (the engine
    capitalizes the in-place NOI)."""
    if base.source is BasePeriodSource.OVERRIDE:
        return None
    if source == "osar" and osar_rows:  # the most recent OSAR trailing 12 months NOI (user, 2026-11-27)
        cand = latest_t12(osar_rows, osar_provs, as_of)
        if cand is not None:
            noi = statement_noi(cand)
            if noi is not None:
                return CapNoi(noi=round(noi, 2), start=cand.start, end=cand.end, method=cand.ttm_method or "stated",
                              source="osar")
    cand, src = (latest_t12(ops_rows, ops_provs, as_of), "operating_statement") if ops_rows else (None, "")
    if cand is None and osar_rows:
        cand, src = latest_t12(osar_rows, osar_provs, as_of), "osar"
    if cand is None:
        return None
    if base.source in (BasePeriodSource.TRAILING_12, BasePeriodSource.OSAR_NORMALIZED) and cand.end <= base.end:
        # the base period is the latest: the engine capitalizes its NOI when the statement prints one (or EGI and total
        # opex); otherwise its NOI from the statement's own lines comes from here (code review 2026-11-24)
        if base.amount(LineCode.NOI) is not None or (base.amount(LineCode.EGI) is not None
                                                     and base.amount(LineCode.TOTAL_OPEX) is not None):
            return None
        noi = statement_noi(base)
        if noi is None:
            return None
        return CapNoi(noi=round(noi, 2), start=base.start, end=base.end, method=base.ttm_method or "stated",
                      source="osar" if base.from_osar else "operating_statement")
    noi = statement_noi(cand)
    if noi is None:
        return None
    return CapNoi(noi=round(noi, 2), start=cand.start, end=cand.end, method=cand.ttm_method or "stated", source=src)


def osar_normalized(rows: tuple[OperationsRow, ...] | list[OperationsRow], provs) -> BaseSelection | None:
    """Latest 12-month OSAR ``normalized`` period."""
    groups = group_periods(rows)
    cands = [k for k in groups if k[2] is PeriodType.NORMALIZED and _is_len(k[0], k[1], 12)]
    if not cands:
        return None
    k = max(cands, key=lambda k: k[1])
    return BaseSelection(BasePeriodSource.OSAR_NORMALIZED, k[0], k[1], PeriodType.NORMALIZED,
                         tuple(_lines_from(rows, provs, groups[k])), _occ(rows, groups[k]), occ_zero=_occ_zero(rows, groups[k]),
                         from_osar=True)


def appraisal_base(extract: AppraisalExtract) -> BaseSelection | None:
    """Appraisal year-1 figures as a base period starting at the effective date (V-IN-22)."""
    if extract.total_opex is None:
        return None
    start = extract.effective_date.value
    end = add_months(start, 12) - timedelta(days=1)
    lines: list[StatementLine] = []

    def p(name: str) -> Provenance:
        return getattr(extract, name).prov

    if extract.base_rent is not None:
        lines.append(StatementLine(LineCode.BASE_RENT, "Appraisal base rent", Section.REVENUE, extract.base_rent.value, None, p("base_rent")))
    if extract.recoveries is not None:
        lines.append(StatementLine(LineCode.EXPENSE_REIMBURSEMENT, "Appraisal recoveries", Section.REVENUE, extract.recoveries.value, None,
                                   p("recoveries")))
    if extract.other_income is not None and extract.other_income.value:
        lines.append(StatementLine(LineCode.OTHER_INCOME, "Appraisal other income", Section.REVENUE, extract.other_income.value, None,
                                   p("other_income")))
    if extract.egi is not None:
        lines.append(StatementLine(LineCode.EGI, "Appraisal EGI", Section.SUBTOTAL, extract.egi.value, None, p("egi")))
    notes: list[str] = []
    if extract.recoverable_opex is not None:
        rec, rec_prov = extract.recoverable_opex.value, p("recoverable_opex")
    elif extract.recoveries is not None and extract.recoveries.value > 0:
        # the appraisal recovers expenses but gives no recoverable / non-recoverable split: its operating expenses are
        # the pool the recoveries come from (2026-11-23: all non-recoverable gave a net lease 0 recoveries)
        rec, rec_prov = extract.total_opex.value, p("total_opex")
        notes.append(f"appraisal states recoveries {extract.recoveries.value:,.0f} but no recoverable expenses: its total "
                     f"operating expenses {extract.total_opex.value:,.0f} taken as recoverable")
    else:
        rec, rec_prov = 0.0, None
    if rec:
        lines.append(StatementLine(LineCode.OTHER_OPEX, "Appraisal recoverable opex", Section.OPEX, rec, True, rec_prov))
    rest = extract.total_opex.value - rec
    if rest:
        lines.append(StatementLine(LineCode.GENERAL_ADMIN, "Appraisal non-recoverable opex", Section.OPEX, rest, False, p("total_opex")))
    lines.append(StatementLine(LineCode.TOTAL_OPEX, "Appraisal total opex", Section.SUBTOTAL, extract.total_opex.value, None, p("total_opex")))
    lines.append(StatementLine(LineCode.NOI, "Appraisal NOI", Section.SUBTOTAL, extract.noi.value, None, p("noi")))
    return BaseSelection(BasePeriodSource.APPRAISAL, start, end, PeriodType.APPRAISAL, tuple(lines), extract.occupancy.value,
                         notes=tuple(notes))


def select_base_period(ops_rows, ops_provs, osar_rows, osar_provs, extract: AppraisalExtract | None, as_of: date,
                       override: BaseSelection | None = None) -> BaseSelection | None:
    """B.4 precedence (see module doc)."""
    if override is not None:
        return override
    if ops_rows:
        t12 = trailing_12(ops_rows, ops_provs, as_of)
        if t12 is not None:
            return t12
        # no stated 12 months: the trailing 12 months the periods support (YTD annualized, YTD + prior year, ...),
        # the same period the direct cap capitalizes (2026-11-23, user: base the DCF on it when no full 12 months)
        inferred = inferred_trailing_12(ops_rows, ops_provs, as_of)
        if inferred is not None:
            return inferred
    if osar_rows:  # B.4 / H.2 #8: OSAR normalized is the fallback; OSAR actuals only after it
        norm = osar_normalized(osar_rows, osar_provs)
        if norm is not None:
            return norm
        t12 = trailing_12(osar_rows, osar_provs, as_of)
        if t12 is not None:
            return replace(t12, from_osar=True)
    if extract is not None:
        return appraisal_base(extract)
    return None


def statement_egi(sel: BaseSelection) -> float:
    """Statement EGI: the ``egi`` subtotal, else the revenue lines less vacancy / credit loss / concessions (revenue
    amounts are signed, deductions are magnitudes and are subtracted, as in ``ops_checks.statement_arithmetic``)."""
    egi = sel.amount(LineCode.EGI)
    if egi is not None:
        return egi
    return sum((-ln.amount if ln.code in DEDUCTION_CODES else ln.amount) for ln in sel.lines
               if ln.section is Section.REVENUE and ln.code not in SUBTOTAL_CODES)


def repair_statement(sel: BaseSelection, mgmt_fee_pct: float) -> tuple[BaseSelection, tuple[str, ...]]:
    """Lump-sum statements, made explicit before the engine lines are built (V-IN-45 notes).

    1. No opex line but a ``total_opex`` subtotal: one ``other_opex`` line equal to the subtotal (the subtotal is
       not dropped, so opex is never 0 by omission).
    2. A single fixed opex line and no ``management_fee`` line: the lump is taken to include the fee.  The fee
       ``mgmt_fee_pct x statement EGI`` (capped at the lump) is split out as a ``management_fee`` line, so the
       engine's %-of-EGI fee is not added on top of a lump that already holds it.
    3. Appraisal base period (no management fee line of its own): the appraisal's operating expenses include the
       fee; ``mgmt_fee_pct x appraisal EGI`` is split out (from the non-recoverable line first, then the recoverable)
       so the engine's %-of-EGI fee is not counted twice.
    """
    if sel.source is BasePeriodSource.APPRAISAL:
        return _appraisal_fee_split(sel, mgmt_fee_pct)
    notes: list[str] = []
    lines = list(sel.lines)
    opex = [ln for ln in lines if ln.section is Section.OPEX and ln.code not in SUBTOTAL_CODES]
    total = sel.amount(LineCode.TOTAL_OPEX)
    if not opex and total:
        tot = next(ln for ln in lines if ln.code is LineCode.TOTAL_OPEX)
        lump = StatementLine(LineCode.OTHER_OPEX, "Total operating expenses (lump sum, from the total_opex subtotal)", Section.OPEX,
                             total, None, tot.prov)
        lines.append(lump)
        opex = [lump]
        notes.append(f"statement has only a total_opex subtotal ({total:,.0f}): used as one lump-sum opex line")
    fee_lines = [ln for ln in opex if ln.code is LineCode.MANAGEMENT_FEE]
    if len(opex) == 1 and not fee_lines and opex[0].amount > 0:
        lump = opex[0]
        egi = statement_egi(sel)
        fee = min(lump.amount, max(0.0, mgmt_fee_pct * egi))
        if fee > 0:
            i = lines.index(lump)
            lines[i] = StatementLine(lump.code, lump.label, lump.section, lump.amount - fee, lump.recoverable, lump.prov)
            lines.insert(i + 1, StatementLine(LineCode.MANAGEMENT_FEE, "Management fee (split out of the lump sum)", Section.OPEX, fee,
                                              False, lump.prov))
            notes.append(f"lump-sum opex {lump.amount:,.0f} with no management fee line: taken to include the fee; fee "
                         f"{mgmt_fee_pct:.2%} x statement EGI {egi:,.0f} = {fee:,.0f} split out (lump now {lump.amount - fee:,.0f})")
    if not notes:
        return sel, ()
    return replace(sel, lines=tuple(lines)), tuple(notes)


def _appraisal_fee_split(sel: BaseSelection, mgmt_fee_pct: float) -> tuple[BaseSelection, tuple[str, ...]]:
    lines = list(sel.lines)
    if any(ln.code is LineCode.MANAGEMENT_FEE for ln in lines) or mgmt_fee_pct <= 0:
        return sel, ()
    opex = sorted((i for i, ln in enumerate(lines) if ln.section is Section.OPEX and ln.code not in SUBTOTAL_CODES
                   and ln.amount > 0), key=lambda i: lines[i].recoverable is True)  # non-recoverable first
    egi = statement_egi(sel)
    fee = min(sum(lines[i].amount for i in opex), max(0.0, mgmt_fee_pct * egi))
    if fee <= 0:
        return sel, ()
    left, prov = fee, None
    for i in opex:
        take = min(left, lines[i].amount)
        ln = lines[i]
        lines[i] = StatementLine(ln.code, ln.label, ln.section, ln.amount - take, ln.recoverable, ln.prov)
        prov = prov or ln.prov
        left -= take
        if left <= 0:
            break
    lines = [ln for ln in lines if not (ln.section is Section.OPEX and ln.code not in SUBTOTAL_CODES and ln.amount == 0)]
    at = next(i for i, ln in enumerate(lines) if ln.code is LineCode.TOTAL_OPEX)
    lines.insert(at, StatementLine(LineCode.MANAGEMENT_FEE, "Management fee (split out of the appraisal's expenses)",
                                   Section.OPEX, fee, False, prov))
    return replace(sel, lines=tuple(lines)), (
        f"appraisal operating expenses include the management fee: {mgmt_fee_pct:.2%} x appraisal EGI {egi:,.0f} = "
        f"{fee:,.0f} split out, so the model's own fee is not counted twice",)


def base_period_model(sel: BaseSelection, occupancy: float, fiscal_year_end_month: int) -> BasePeriod:
    """``BasePeriod`` contract for a selection (``occupancy`` already resolved)."""
    return BasePeriod(start=sel.start, end=sel.end, occupancy=occupancy, noi=sel.amount(LineCode.NOI), egi=sel.amount(LineCode.EGI),
                      total_opex=sel.amount(LineCode.TOTAL_OPEX), period_type=sel.period_type, source=sel.source,
                      fiscal_year_label=fiscal_year_label(sel.end, fiscal_year_end_month) if _is_len(sel.start, sel.end, 12) else None)


# ---------------------------------------------------------------- engine lines


@dataclass(frozen=True)
class LineOptions:
    property_type: PropertyType
    kernel: Kernel
    power_pass_through: bool = False
    extra: dict = field(default_factory=dict)


def build_opex_lines(sel: BaseSelection, assumptions: Assumptions, analysis_start: date, opts: LineOptions) -> tuple[OpexLine, ...]:
    """Opex lines in statement order, one per line code (duplicates summed; first label kept)."""
    gap = restatement_gap_months(sel.start, sel.end, analysis_start)
    merged: OrderedDict[LineCode, StatementLine] = OrderedDict()
    for ln in sel.lines:
        if ln.section is not Section.OPEX or ln.code in SUBTOTAL_CODES:
            continue
        if ln.code in merged:
            p = merged[ln.code]
            merged[ln.code] = StatementLine(p.code, p.label, p.section, p.amount + ln.amount, bool(p.recoverable or ln.recoverable), p.prov)
        else:
            merged[ln.code] = ln
    phi = statement_fee_rate(sel)
    vshare = 0.0
    if opts.property_type is PropertyType.SENIORS:
        vshare = assumptions.variable_share_default.value if assumptions.variable_share_default is not None else 0.45
    out = []
    for code, ln in merged.items():
        key = OPEX_GROWTH_KEYS.get(code, GrowthKey.OPEX)
        sched = assumptions.growth(key)
        g1 = sched.rate(1) if sched is not None else 0.0
        fee = code is LineCode.MANAGEMENT_FEE
        rec = bool(ln.recoverable) and not fee
        if code is LineCode.POWER and opts.power_pass_through:
            rec = False
        out.append(OpexLine(code=code, label=ln.label, base_amount=restate(ln.amount, g1, gap), statement_amount=ln.amount,
                            gap_months=gap, recoverable=rec, growth_key=key,
                            variable_share=vshare if code in SENIORS_VARIABLE_LINES else 0.0,
                            pct_of_egi=(phi if phi is not None else assumptions.mgmt_fee_pct.value) if fee else None,
                            prov=ln.prov))
    return tuple(out)


FEE_RATE_RANGE = (0.005, 0.10)
"""A statement management fee / EGI outside this range is not taken as the fee rate (library rate used)."""


def statement_fee_rate(sel: BaseSelection) -> float | None:
    """Management fee / EGI on the base-period statement (2026-11-20: preferred over the library rate when shown).

    None when either is missing, the fee was split out of a lump sum at the library rate, or the ratio is
    outside ``FEE_RATE_RANGE``.
    """
    fees = [ln for ln in sel.lines if ln.code is LineCode.MANAGEMENT_FEE]
    egi = statement_egi(sel)  # the subtotal, else the revenue lines (as repair_statement)
    if not fees or not egi or egi <= 0 or any("split out of the lump sum" in ln.label for ln in fees):
        return None
    rate = sum(ln.amount for ln in fees) / egi
    return rate if FEE_RATE_RANGE[0] <= rate <= FEE_RATE_RANGE[1] else None


def build_income_lines(sel: BaseSelection, assumptions: Assumptions, analysis_start: date) -> tuple[IncomeLine, ...]:
    """Other-income lines (parking, percentage rent, fees, RUBS...), restated like opex."""
    gap = restatement_gap_months(sel.start, sel.end, analysis_start)
    merged: OrderedDict[LineCode, StatementLine] = OrderedDict()
    for ln in sel.lines:
        if ln.section is not Section.REVENUE or ln.code in NOT_OTHER_INCOME or ln.code in SUBTOTAL_CODES:
            continue
        if ln.code in merged:
            p = merged[ln.code]
            merged[ln.code] = StatementLine(p.code, p.label, p.section, p.amount + ln.amount, None, p.prov)
        else:
            merged[ln.code] = ln
    sched = assumptions.growth(GrowthKey.OTHER_INCOME)
    g1 = sched.rate(1) if sched is not None else 0.0
    return tuple(IncomeLine(code=code.value, label=ln.label, base_amount=restate(ln.amount, g1, gap), statement_amount=ln.amount,
                            gap_months=gap, growth_key=GrowthKey.OTHER_INCOME, prov=ln.prov) for code, ln in merged.items())


def statement_prov(*paths: str) -> Provenance:
    return derived_prov(*paths)


__all__ = [
    "BaseSelection",
    "LineOptions",
    "StatementLine",
    "T12_WINDOW_MONTHS",
    "appraisal_base",
    "apply_recoverable_defaults",
    "base_period_model",
    "build_income_lines",
    "build_opex_lines",
    "fiscal_labels",
    "group_periods",
    "osar_normalized",
    "period_issues",
    "repair_statement",
    "cap_t12",
    "inferred_trailing_12",
    "latest_t12",
    "select_base_period",
    "statement_noi",
    "statement_egi",
    "trailing_12",
]
