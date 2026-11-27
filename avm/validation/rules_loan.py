"""Loan-terms rules, group ``LN`` (docs/LOAN_SCHEDULE_PLAN.md 6.1).

All rules are WARN.  They describe the loan's terms and schedule; none changes a valuation status, confidence or the
review gate (plan 0).  Rules whose inputs arrive in later phases (curve, template versions) are not here yet:
V-LN-10 and V-LN-16 are listed as deferred in PLAN.md.  Pure: the flags are built
from values passed in.
"""

from __future__ import annotations

from datetime import date, timedelta

from avm.contracts.enums import (
    AmortType, BusinessDayRule, DebtStatus, DrawStatus, PaymentSizing, RateType, Severity,
)
from avm.contracts.flags import ValidationFlag
from avm.contracts.loan import DebtResult, LoanSchedule, LoanTerms

BALANCE_TOL_USD = 1.0
ROLLFORWARD_TOL = 0.005
STATED_TOL_USD = 1.0
STATED_TOL_REL = 0.001
BALLOON_TOL = 0.005


class _Flags:
    def __init__(self, loan_id: str, source_file: str | None) -> None:
        self.loan_id = loan_id
        self.source_file = source_file
        self.out: list[ValidationFlag] = []

    def warn(self, code: str, message: str, field: str | None = None, observed: float | None = None,
             threshold: float | None = None) -> None:
        self.out.append(ValidationFlag(rule_code=code, severity=Severity.WARN, message=message, field=field,
                                       observed=observed, threshold=threshold, source_file=self.source_file,
                                       loan_id=self.loan_id))


def _v(x) -> float | None:
    return x.value if x is not None else None


def loan_rules(*, loan_id: str, terms: LoanTerms, debt: DebtResult, defaults: tuple[str, ...] = (),
               conflicts=(), missing: tuple[str, ...] = (), template_errors: tuple[str, ...] = (),
               loan_row: tuple[float | None, date | None] | None = None, as_of: date | None = None,
               horizon_end: date | None = None, source_file: str | None = None,
               computed_payment: float | None = None,
               calendar_dues: frozenset[date] | None = None,
               curve_facts: tuple[str, ...] = (), template_version: str | None = None,
               current_template_version: str | None = None) -> tuple[ValidationFlag, ...]:
    """The V-LN flags of one loan. ``debt`` is the result the schedule produced (or ``incomplete``).

    ``computed_payment`` (V-LN-07) and ``calendar_dues`` (V-LN-12) are computed by the caller from the engine, so this
    module stays out of ``avm.engine`` (tests/test_import_boundaries.py). Omitted, those two checks are skipped.
    ``curve_facts`` are the snapshot facts the caller knows (V-LN-10): ``no_snapshot``, ``stale:<days>``,
    ``chatham_failed:<points>``.  The schedule's own curve notes are read here."""
    f = _Flags(loan_id, source_file)
    if debt.status is DebtStatus.INCOMPLETE or missing:
        f.warn("V-LN-02", "a required term is missing; no schedule built: " + ", ".join(missing or ("unknown",)))
    if template_errors:
        f.warn("V-LN-15", "template cell errors for this loan (template terms not used): " + "; ".join(template_errors))
    if defaults:
        f.warn("V-LN-03", "terms set by default: " + ", ".join(defaults))
    for c in conflicts:
        f.warn("V-LN-08", f"{c.field}: {c.used_source} {c.used_value} used; {c.other_source} says {c.other_value}",
               field=c.field)
    _date_order(f, terms)
    _ranges(f, terms)
    _unmodelled(f, terms)
    for note in debt.notes:  # recorded but not modelled: an extended scenario that could not be built (review 2026-11-25)
        f.warn("V-LN-14", note, field="extensions")
    if loan_row is not None:
        _against_loan_row(f, terms, loan_row)
    if as_of is not None and terms.maturity_date is not None:
        # the maturity the schedule runs to: the contractual date moved by any exercised extension (V-LN-25 names it)
        mat = debt.schedule.maturity_date if debt.schedule is not None else terms.maturity_date.value
        if mat <= as_of:
            f.warn("V-LN-25", f"loan matured on {mat.isoformat()}", field="maturity_date")
        elif mat <= as_of + timedelta(days=365):
            f.warn("V-LN-25", f"loan matures within 12 months ({mat.isoformat()})", field="maturity_date")
    _template_version(f, template_version, current_template_version)
    _curve(f, terms, debt, curve_facts)
    if debt.schedule is not None:
        _draws(f, terms, debt.schedule)
        _schedule_checks(f, terms, debt.schedule, computed_payment)
        _fully_amortizing(f, terms, debt.schedule)
        _table_dates(f, terms, debt.schedule, calendar_dues)
    if debt.aligned is not None and debt.schedule is not None:
        _ties(f, debt, horizon_end)
    _hedges(f, terms, debt)
    return tuple(f.out)


def _date_order(f: _Flags, t: LoanTerms) -> None:
    fund = _v(t.funding_date)
    first = _v(t.first_payment_date)
    mat = _v(t.maturity_date)
    if fund and first and not fund < first:
        f.warn("V-LN-04", "funding date is not before the first payment", field="first_payment_date")
    if first and mat and not first <= mat:
        f.warn("V-LN-04", "first payment is after maturity", field="maturity_date")
    io_end = _v(t.io_end_date)
    if io_end and mat and io_end > mat:
        f.warn("V-LN-04", "interest-only end is after maturity", field="io_end_date")
    for s in t.rate_steps:
        if mat and s.effective > mat:
            f.warn("V-LN-04", f"rate step effective {s.effective.isoformat()} is after maturity", field="rate_steps")


def _ranges(f: _Flags, t: LoanTerms) -> None:
    r = _v(t.note_rate)
    if r is not None and not 0.0 <= r <= 0.25:
        f.warn("V-LN-05", f"note rate {r:.4%} is outside 0% to 25%", field="note_rate", observed=r, threshold=0.25)
    am = _v(t.amort_months)
    if am is not None and not 12 <= am <= 480:
        f.warn("V-LN-05", f"amortization {am:g} months is outside 12 to 480", field="amort_months", observed=am)
    io = _v(t.io_months)
    term = _term_months(t)
    if io is not None and term is not None and io > term:
        f.warn("V-LN-05", "interest-only months exceed the term", field="io_months", observed=io, threshold=term)
    bal = _v(t.original_balance)
    cur = _v(t.current_balance)
    for name, b in (("original balance", bal), ("current balance", cur)):
        if b is not None and b <= 0:
            f.warn("V-LN-05", f"{name} must be above zero", field=name.replace(" ", "_"), observed=b)
    fl, cap = _v(t.index_floor), _v(t.rate_cap)
    if fl is not None and cap is not None and fl > cap:
        f.warn("V-LN-05", "index floor is above the rate cap", field="index_floor", observed=fl, threshold=cap)
    sp = _v(t.spread)
    if sp is not None and not -0.01 <= sp <= 0.15:
        f.warn("V-LN-05", f"spread {sp:.4%} is outside -1% to 15%", field="spread", observed=sp)


def _term_months(t: LoanTerms) -> float | None:
    fund = _v(t.funding_date) or _v(t.first_payment_date)
    mat = _v(t.maturity_date)
    if fund is None or mat is None:
        return None
    return (mat.year - fund.year) * 12 + (mat.month - fund.month)


_CURVE_TEXT = {
    "no_snapshot": "no rate curve on file for this loan's floating index: the index is missing",
    "proxy:prime": "index proxied: Prime from the 1-month forward plus the Prime spread",
    "proxy:other": "index proxied: the current all-in rate is held flat",
    "window_moved": "an index window starts before the curve date: moved to the curve date or the current index used",
    "extrapolated": "an index window ends past the last curve row: the last forward is held flat",
    "rate_step_ignored": "rate steps on a floating loan are not modelled: only spread steps apply",
}


def _curve(f: _Flags, t: LoanTerms, debt: DebtResult, curve_facts: tuple[str, ...]) -> None:
    """V-LN-10 (curve) and the floater's unmodelled step (V-LN-14), all WARN (plan 6.1)."""
    floating = t.rate_type is not None and t.rate_type.value is RateType.FLOATING
    if not floating:
        return
    notes = set(curve_facts)
    if debt.schedule is not None:
        notes |= set(debt.schedule.curve_notes)
    for n in sorted(notes):
        if n.startswith("chatham_failed"):
            f.warn("V-LN-10", "Chatham cross-check differed by more than the tolerance on this snapshot: "
                   + n.split(":", 1)[1] + " points over", field="index")
        elif n.startswith("stale"):
            f.warn("V-LN-10", "rate curve is older than the allowed age: " + n.split(":", 1)[1] + " days",
                   field="index")
        elif n in _CURVE_TEXT:
            code = "V-LN-14" if n == "rate_step_ignored" else "V-LN-10"
            f.warn(code, _CURVE_TEXT[n], field="index")


def _unmodelled(f: _Flags, t: LoanTerms) -> None:
    if t.rate_steps and any(s.kind == "spread" for s in t.rate_steps) and t.rate_type is not None \
            and t.rate_type.value is RateType.FIXED:
        f.warn("V-LN-14", "spread steps on a fixed-rate loan are not modelled", field="rate_steps")
    if t.business_day_rule is not None and t.business_day_rule.value is not BusinessDayRule.NONE:
        f.warn("V-LN-14", "business-day adjustment of accruals is not modelled: pay dates only",
               field="business_day_rule")
    if t.multiple_notes is not None and t.multiple_notes.value:
        f.warn("V-LN-14", "several notes: one schedule for the loan id, notes not split", field="multiple_notes")
    if t.rate_type is not None and t.rate_type.value is RateType.FIXED and \
            any(o.spread_step is not None for o in t.extensions):
        f.warn("V-LN-14", "extension spread steps on a fixed-rate loan are not modelled (its coupon is the note rate)",
               field="extensions")
    later = [name for name, items in (("reserves", t.reserves), ("covenants", t.covenants)) if items]
    if later:
        f.warn("V-LN-14", "recorded but not modelled yet: " + ", ".join(later))


def _against_loan_row(f: _Flags, t: LoanTerms, loan_row) -> None:
    bal, mat = loan_row
    tb = _v(t.current_balance)
    if bal is not None and tb is not None and abs(tb - bal) > BALANCE_TOL_USD:
        f.warn("V-LN-09", f"terms current balance {tb:,.2f} differs from loans.csv {bal:,.2f}",
               field="current_balance", observed=tb, threshold=bal)
    tm = _v(t.maturity_date)
    if mat is not None and tm is not None and tm != mat:
        f.warn("V-LN-09", f"terms maturity {tm.isoformat()} differs from loans.csv {mat.isoformat()}",
               field="maturity_date")


def _schedule_checks(f: _Flags, t: LoanTerms, s: LoanSchedule, computed_payment: float | None) -> None:
    opening = s.opening_balance
    if s.contractual_balance_at_opening is not None and opening:
        gap = abs(s.contractual_balance_at_opening - opening) / opening
        if gap > ROLLFORWARD_TOL:
            f.warn("V-LN-06", f"reported balance {opening:,.2f} differs from the contractual roll-forward "
                   f"{s.contractual_balance_at_opening:,.2f} by {gap:.2%}", field="current_balance",
                   observed=opening, threshold=s.contractual_balance_at_opening)
    if t.stated_payment is not None and computed_payment is not None:
        computed = computed_payment
        stated = t.stated_payment.value
        if abs(stated - computed) > max(STATED_TOL_USD, STATED_TOL_REL * computed):
            f.warn("V-LN-07", f"stated payment {stated:,.2f} differs from the computed {computed:,.2f}",
                   field="stated_payment", observed=stated, threshold=computed)
    # V-LN-20 to V-LN-23: identities of the rows (the engine keeps them by construction; a break is a bug)
    total = 0.0
    neg = False
    for r in s.periods:
        if abs(r.end_balance - (r.begin_balance - r.principal - r.balloon + r.draw)) > 1e-6:
            f.warn("V-LN-20", f"row {r.k}: end balance is not begin minus principal and balloon", field="end_balance")
        if abs(r.payment - (r.interest + r.principal + r.balloon)) > 1e-6:
            f.warn("V-LN-20", f"row {r.k}: payment is not interest plus principal plus balloon", field="payment")
        if r.end_balance < -1e-6:
            neg = True
        total += r.principal + r.balloon
    if neg:
        f.warn("V-LN-21", "balance goes negative", field="end_balance")
    if s.periods and abs(s.periods[-1].end_balance) > 1e-6:
        f.warn("V-LN-21", "balance is not zero after maturity", field="end_balance", observed=s.periods[-1].end_balance)
    drawn = sum(r.draw for r in s.periods)
    if abs(total - (opening + drawn)) > 0.01:
        f.warn("V-LN-22", f"principal plus balloon {total:,.2f} differs from the opening balance "
               f"{opening:,.2f} plus draws {drawn:,.2f}", observed=total, threshold=opening + drawn)
    if s.payment_amount is not None:
        for r in s.periods:
            if r.kind == "pi" and r.interest > s.payment_amount + 1e-9:
                f.warn("V-LN-23", f"interest exceeds the level payment in row {r.k}; no principal that period",
                       field="payment", observed=r.interest, threshold=s.payment_amount)
                break


def _template_version(f: _Flags, version: str | None, current: str | None) -> None:
    """V-LN-16: the loan's template is an older supported version (plan 4.1). Inert while only one version exists."""
    if version and current and version != current:
        f.warn("V-LN-16", f"template version {version} is older than {current}; download the current template",
               field="template_version")


def _draws(f: _Flags, t: LoanTerms, s: LoanSchedule) -> None:
    """V-LN-17: a draw the forecast does not add (plan 3.3): conditional, funded with a future date, dated on or
    before the balance date, or after the base maturity.  Scheduled draws inside the term are modelled."""
    bd = _v(t.balance_date)
    last = s.periods[-1].accrual_end if s.periods else None
    for d in t.future_funding:
        if d.status is DrawStatus.CONDITIONAL:
            f.warn("V-LN-17", f"conditional draw of {d.amount:,.0f} on {d.date.isoformat()} is excluded",
                   field="future_funding", observed=d.amount)
        elif d.status is DrawStatus.FUNDED and bd is not None and d.date > bd:
            f.warn("V-LN-17", f"draw of {d.amount:,.0f} is marked funded but dated {d.date.isoformat()}, "
                   "after the balance date; excluded", field="future_funding", observed=d.amount)
        elif d.status is DrawStatus.SCHEDULED and bd is not None and d.date <= bd:
            f.warn("V-LN-17", f"scheduled draw dated {d.date.isoformat()} is on or before the balance date; "
                   "taken as already in the reported balance", field="future_funding", observed=d.amount)
        elif d.status is DrawStatus.SCHEDULED and last is not None and d.date > last:
            f.warn("V-LN-17", f"scheduled draw dated {d.date.isoformat()} is after the base maturity; "
                   "not in the base case", field="future_funding", observed=d.amount)


def _p(t: LoanTerms) -> int:
    return int(t.payment_months.value) if t.payment_months is not None else 1


def _fully_amortizing(f: _Flags, t: LoanTerms, s: LoanSchedule) -> None:
    if t.amort_type is None or t.amort_type.value not in (AmortType.LEVEL_PAYMENT,) or t.amort_months is None:
        return
    term = _term_months(t)
    if term is None or t.amort_months.value < term:
        return
    if s.opening_balance and s.balloon / s.opening_balance > BALLOON_TOL and t.amort_months.value == term:
        f.warn("V-LN-24", f"fully amortizing loan leaves a balloon of {s.balloon:,.2f} "
               f"({s.balloon / s.opening_balance:.2%} of the opening balance)", field="balloon",
               observed=s.balloon, threshold=BALLOON_TOL * s.opening_balance)


def _table_dates(f: _Flags, t: LoanTerms, s: LoanSchedule, calendar_dues: frozenset[date] | None) -> None:
    if not t.principal_table or calendar_dues is None:
        return
    for row in t.principal_table:
        if row.due_date not in calendar_dues:
            f.warn("V-LN-12", f"principal table date {row.due_date.isoformat()} is not on the payment calendar",
                   field="principal_table")


def _ties(f: _Flags, debt: DebtResult, horizon_end: date | None) -> None:
    s = debt.schedule
    a = debt.aligned
    end = horizon_end
    if end is None:
        return
    grid_total = sum(p.debt_service for p in a.periods) + (a.pre_grid.debt_service if a.pre_grid else 0.0)
    inside = sum(r.payment for r in s.periods if r.accrual_end - timedelta(days=1) <= end)
    if abs(grid_total - inside) > 0.01:
        f.warn("V-LN-26", f"aligned debt service {grid_total:,.2f} does not tie to the schedule rows {inside:,.2f}",
               observed=grid_total, threshold=inside)


def _hedges(f: _Flags, t: LoanTerms, debt: DebtResult) -> None:
    mat = _v(t.maturity_date)
    bal = _v(t.current_balance) or _v(t.original_balance)
    for h in t.hedge_caps:
        if mat is not None and h.expiry < mat:
            f.warn("V-LN-11", f"hedge cap expires {h.expiry.isoformat()}, before maturity", field="hedge_caps")
        if bal is not None and h.notional < bal:
            f.warn("V-LN-11", f"hedge cap notional {h.notional:,.0f} is below the balance {bal:,.0f}",
                   field="hedge_caps", observed=h.notional, threshold=bal)


__all__ = ["loan_rules"]
