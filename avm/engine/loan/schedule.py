"""Forecast loan schedule (docs/LOAN_SCHEDULE_PLAN.md 3.3 and 3.4).

Pure: stdlib and ``avm.contracts``.  The input is a ``LoanInput`` whose terms have their defaults filled (the ingest
layer does that, with V-LN-03); anything still missing raises ``IncompleteTerms``.

Conventions:

* Each period ``m`` accrues on the unadjusted calendar (``calendar.timeline``); interest is ``begin x rate x year_frac``.
* The reported ``current_balance`` is the balance for the period in which ``balance_date`` falls, so the schedule
  starts with the first period whose due date is after ``balance_date``, and its interest covers the whole period.
* Without a reported balance the opening balance is the contractual roll-forward from origination.  When both
  exist the roll-forward is reported as ``contractual_balance_at_opening`` for the V-LN-06 check.
* Level payment (fixed rate): sized on the balance at the first amortizing row over the amortization periods remaining.
  Mid-life with ``original_balance`` known and no rate step since, the payment is the original one.  A rate step
  re-sizes the payment on the remaining periods when ``recast_on_step`` is on (the default).
* Floating rate (plan 3.4): the coupon comes from the curve (``rates.FloatingPricer``).  Principal by
  ``floating_amort_basis``:
  - ``recast_each_reset``: the payment is re-sized at each reset on the balance and periods left;
  - ``fixed_at_assumed_rate``: the principal of a level loan at the assumed rate (default: the first amortizing row's
    rate) is fixed up front, ``principal_i = (P_a - r_a B_0)(1 + r_a)^i``; the payment is that principal plus interest;
  - ``fixed_principal`` and ``table``: as fixed rate.
* ``payment_sizing = thirty_360``: rate R/12 per period; ``actual_365_360``: R x 365/360/12.  The accrual uses the loan's
  own day count, so Actual/360 accrual with 30/360 sizing is the documented mismatch (V-LN-24 if it leaves a residual).
* A row whose principal reaches the balance, or the row due at maturity, is the final row; its balloon is what remains.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from avm.contracts.config import excel_round
from avm.contracts.enums import (
    AmortType, DayCount, DrawStatus, FloatingAmortBasis, PaymentSizing, RateIndex, RateType,
)
from avm.contracts.loan import ExtensionOption, LoanInput, LoanPeriod, LoanSchedule, LoanTerms, PrincipalRow
from avm.contracts.periods import add_months
from avm.engine.loan.calendar import Accrual, timeline
from avm.engine.loan.daycount import year_fraction
from avm.engine.loan.rates import CurveView, FixedPricer, FloatingPricer, IncompleteTerms

_PAYOFF_TOL = 1e-9

# how principal is repaid: "io", "level" (fixed rate), "recast" / "assumed" (floating), "fixed_principal", "table"
_FLOAT_BASIS_MODE = {
    FloatingAmortBasis.RECAST_EACH_RESET: "recast",
    FloatingAmortBasis.FIXED_AT_ASSUMED_RATE: "assumed",
    FloatingAmortBasis.FIXED_PRINCIPAL: "fixed_principal",
    FloatingAmortBasis.TABLE: "table",
}


def size_payment(balance: float, rate: float, n: int, p: int, sizing: PaymentSizing, round_cents: bool) -> float:
    """Level payment that amortizes ``balance`` over ``n`` periods of ``p`` months at ``rate``.

    ``PMT = B r / (1 - (1+r)^-n)``, with ``r = R x (1 or 365/360) x p/12``; ``B/n`` when ``r`` is zero.
    Rounded to cents (``excel_round``) when ``round_cents``.
    """
    if sizing is PaymentSizing.STATED:
        raise ValueError("a stated payment is not sized")
    if n <= 0:
        return balance
    factor = 365.0 / 360.0 if sizing is PaymentSizing.ACTUAL_365_360 else 1.0
    r = rate * factor * p / 12.0
    pmt = balance / n if r == 0 else balance * r / (1.0 - (1.0 + r) ** (-n))
    return excel_round(pmt, 2) if round_cents else pmt


def _is_floating(t: LoanTerms) -> bool:
    return t.rate_type is not None and t.rate_type.value is RateType.FLOATING


def _mode(t: LoanTerms) -> str:
    at = t.amort_type.value
    if at is AmortType.INTEREST_ONLY:
        return "io"
    if _is_floating(t):
        if t.floating_amort_basis is not None:
            return _FLOAT_BASIS_MODE[t.floating_amort_basis.value]
        return {AmortType.LEVEL_PAYMENT: "assumed", AmortType.FIXED_PRINCIPAL: "fixed_principal",
                AmortType.TABLE: "table"}[at]
    return {AmortType.LEVEL_PAYMENT: "level", AmortType.FIXED_PRINCIPAL: "fixed_principal",
            AmortType.TABLE: "table"}[at]


@dataclass
class _Ctx:
    terms: LoanTerms
    p: int
    dc: DayCount
    mode: str
    sizing: PaymentSizing | None
    n_total: int
    maturity: date
    round_cents: bool
    recast: bool
    io: dict[int, bool]
    elapsed: dict[int, int]
    table: dict[date, PrincipalRow] = field(default_factory=dict)
    draws: dict[int, float] = field(default_factory=dict)  # scheduled draws keyed by calendar index m (plan 3.3)
    fees: dict[int, float] = field(default_factory=dict)  # extension fee rate keyed by calendar index m


@dataclass
class _State:
    pmt: float | None = None
    last_rate: float | None = None
    payment_amount: float | None = None
    drew: bool = False  # the previous row took a draw: a level or recast payment is re-sized on this row
    # assumed-rate floater: (anchor balance, assumed payment, periodic rate, anchor elapsed count, annual assumed rate)
    fa: tuple[float, float, float, int, float] | None = None


def _missing_terms(t: LoanTerms, prime_spread: float | None, has_curve: bool) -> tuple[str, ...]:
    miss: list[str] = []
    for name in ("first_payment_date", "maturity_date", "day_count", "payment_months", "amort_type", "balance_date"):
        if getattr(t, name) is None:
            miss.append(name)
    if t.current_balance is None and t.original_balance is None:
        miss.append("current_balance")
    if t.amort_type is not None:
        at = t.amort_type.value
        if at is AmortType.TABLE and not t.principal_table:
            miss.append("principal_table")
        if at is AmortType.FIXED_PRINCIPAL and t.fixed_principal_amount is None:
            miss.append("fixed_principal_amount")
        if at is not AmortType.INTEREST_ONLY:
            if t.payment_sizing is None:
                miss.append("payment_sizing")
            elif t.payment_sizing.value is PaymentSizing.STATED and t.stated_payment is None:
                miss.append("stated_payment")
            if at is AmortType.LEVEL_PAYMENT and t.payment_sizing is not None and \
                    t.payment_sizing.value is not PaymentSizing.STATED and t.amort_months is None:
                miss.append("amort_months")
    if t.rate_type is None:
        miss.append("rate_type")
    elif t.rate_type.value is RateType.FIXED:
        if t.note_rate is None:
            miss.append("note_rate")
    elif t.index is None:
        miss.append("index")
    else:
        idx = t.index.value
        if idx is RateIndex.OTHER:
            if t.current_all_in_rate is None:
                miss.append("current_all_in_rate")
        else:
            if t.spread is None and idx is not RateIndex.PRIME:
                miss.append("spread")
            if idx is RateIndex.PRIME and prime_spread is None and t.current_index_rate is None:
                miss.append("prime_proxy_spread or current_index_rate")
            if not has_curve:
                miss.append("curve")
    return tuple(dict.fromkeys(miss))


def _is_io(t: LoanTerms, acc: Accrual, p: int) -> bool:
    if t.amort_type is not None and t.amort_type.value is AmortType.INTEREST_ONLY:
        return True
    if t.io_end_date is not None:
        return acc.due <= t.io_end_date.value
    if t.io_months is not None:
        return acc.m <= t.io_months.value // p
    return False


@dataclass(frozen=True)
class _Ext:
    """The maturity a schedule runs to, and the extension boundaries on the way (plan 3.3, P5).

    Each boundary is ``(date, fee_pct, spread_bump)``: the extension starts on ``date`` (the maturity before it), its
    fee is a cash flow on the first payment date on or after ``date``, and its spread step adds to the spread from
    ``date`` on (a floater).  A fixed loan ignores the spread step (V-LN-14).
    """

    maturity: date
    boundaries: tuple[tuple[date, float | None, float | None], ...] = ()


def _extension_plan(t: LoanTerms, options: list[ExtensionOption]) -> _Ext:
    """Chain ``options`` (in ``seq`` order) from the contractual maturity: each moves the maturity to its
    ``new_maturity_date`` or ``months`` after the maturity before it."""
    m = t.maturity_date.value
    bounds: list[tuple[date, float | None, float | None]] = []
    for opt in sorted(options, key=lambda o: o.seq):
        if opt.new_maturity_date is not None:
            nxt = opt.new_maturity_date
        elif opt.months is not None:
            nxt = add_months(m, opt.months)
        else:
            raise IncompleteTerms((f"extensions seq {opt.seq}: months or new_maturity_date",))
        if nxt <= m:
            raise IncompleteTerms((f"extensions seq {opt.seq}: the new maturity is not after {m.isoformat()}",))
        bounds.append((m, opt.fee_pct, opt.spread_step))
        m = nxt
    return _Ext(m, tuple(bounds))


def _draws(t: LoanTerms, balance_date: date, accruals: tuple[Accrual, ...]) -> dict[int, float]:
    """Scheduled draws dated after the balance date, keyed by the calendar index of the period they fall in
    (``accrual_start < date <= accrual_end``).  The draw is added at the end of that period, so its interest starts
    on the next one.  Conditional and funded draws are not modelled here (V-LN-17)."""
    out: dict[int, float] = {}
    for d in t.future_funding:
        if d.status is not DrawStatus.SCHEDULED or d.date <= balance_date:
            continue
        acc = next((a for a in accruals if a.accrual_start < d.date <= a.accrual_end), None)
        if acc is not None:
            out[acc.m] = out.get(acc.m, 0.0) + d.amount
    return out


def _ctx(t: LoanTerms, round_cents: bool, maturity: date, p: int) -> _Ctx:
    sizing = t.payment_sizing.value if t.payment_sizing is not None else None
    n_total = (t.amort_months.value // p) if t.amort_months is not None else 0
    recast = (t.recast_on_step.value if t.recast_on_step is not None else True)
    return _Ctx(terms=t, p=p, dc=t.day_count.value, mode=_mode(t), sizing=sizing, n_total=n_total,
                maturity=maturity, round_cents=round_cents, recast=recast, io={}, elapsed={},
                table={r.due_date: r for r in t.principal_table})


def _run(ctx: _Ctx, accruals: list[Accrual], balance: float, st: _State, pricer) -> tuple[list[LoanPeriod], float]:
    """Roll ``balance`` through ``accruals``; returns the rows and the balance after the last row.

    A row's end balance is ``begin - principal - balloon + draw`` (plan 3.3).  A level or recast payment is re-sized on
    the row after a draw, so the draw amortizes over the periods left.  An extension fee (P5) is a cash flow on its
    row: ``fee`` is not part of ``payment``.
    """
    t = ctx.terms
    rows: list[LoanPeriod] = []
    for acc in accruals:
        if balance <= _PAYOFF_TOL:
            break
        cpn = pricer.coupon(acc)
        rate = cpn.rate
        yf = year_fraction(ctx.dc, acc.accrual_start, acc.accrual_end, full_period=acc.full, months=ctx.p)
        interest = balance * rate * yf
        draw_in = ctx.draws.get(acc.m, 0.0)
        last = acc.due >= ctx.maturity
        if ctx.io.get(acc.m, False) or ctx.mode == "io":
            kind = "io"
            principal = 0.0
        else:
            kind = "pi"
            mode = ctx.mode
            if mode == "level" or mode == "recast":
                if mode == "level":
                    reset_now = (ctx.recast and st.last_rate is not None and rate != st.last_rate) or st.drew
                else:  # floating: re-size at each reset (not on the first amortizing row), and after a draw
                    reset_now = (pricer.is_reset(acc) or st.drew) and st.pmt is not None
                if ctx.sizing is PaymentSizing.STATED:
                    st.pmt = t.stated_payment.value
                elif st.pmt is None:
                    st.pmt = _first_payment(ctx, acc, balance, rate)
                elif reset_now and ctx.sizing is not PaymentSizing.STATED:
                    n_left = ctx.n_total - ctx.elapsed.get(acc.m, 0)
                    st.pmt = size_payment(balance, rate, n_left, ctx.p, ctx.sizing, ctx.round_cents)
                if st.payment_amount is None:
                    st.payment_amount = st.pmt
                principal = max(0.0, st.pmt - interest)
            elif mode == "assumed":
                principal = _assumed_principal(ctx, acc, balance, rate, st)
            elif mode == "fixed_principal":
                kind = "fixed_principal"
                principal = min(t.fixed_principal_amount.value, balance)
            else:  # table
                kind = "table"
                principal = _table_principal(ctx, acc, balance, interest)
        principal = min(principal, balance)  # never repay more than the balance, even on a row that takes a draw
        if principal >= balance - _PAYOFF_TOL and draw_in == 0.0:
            principal = balance
            kind = "final"
        if last:
            kind = "final"
        if kind == "final":
            balloon = balance - principal + draw_in
            end = 0.0
        else:
            balloon = 0.0
            end = balance - principal + draw_in
        pct = ctx.fees.get(acc.m)
        fee = pct * end if pct is not None else None
        rows.append(LoanPeriod(
            k=len(rows) + 1, accrual_start=acc.accrual_start, accrual_end=acc.accrual_end, due_date=acc.due,
            days=(acc.accrual_end - acc.accrual_start).days, year_frac=yf, index_rate=cpn.index_rate, rate=rate,
            begin_balance=balance, interest=interest, principal=principal, balloon=balloon, draw=draw_in,
            payment=interest + principal + balloon, end_balance=end,
            kind=kind, rate_source=cpn.source, fee=fee,
        ))
        st.last_rate = rate
        st.drew = draw_in > 0.0
        balance = end
    return rows, balance


def _first_payment(ctx: _Ctx, acc: Accrual, balance: float, rate: float) -> float:
    """The level payment for the first amortizing row: the original one when a fixed-rate loan is already amortizing
    and no rate step has been reached (or the loan does not recast on a step), otherwise sized on the balance here over the periods left."""
    t = ctx.terms
    elapsed = ctx.elapsed.get(acc.m, 0)
    funded_before = any(
        d.status is DrawStatus.FUNDED and d.date <= t.balance_date.value for d in t.future_funding
    )
    drawn_before = any(m < acc.m for m in ctx.draws) or funded_before
    if not _is_floating(t) and t.original_balance is not None and elapsed > 0 and not drawn_before:
        rate_stepped_before = any(s.kind == "rate" and s.effective <= acc.accrual_start for s in t.rate_steps)
        if not rate_stepped_before or not ctx.recast:  # no recast: the step changes interest, not the payment
            return size_payment(t.original_balance.value, t.note_rate.value, ctx.n_total, ctx.p, ctx.sizing,
                                ctx.round_cents)
    return size_payment(balance, rate, ctx.n_total - elapsed, ctx.p, ctx.sizing, ctx.round_cents)


def _assumed_principal(ctx: _Ctx, acc: Accrual, balance: float, rate: float, st: _State) -> float:
    """Principal of an assumed-rate floater: the level-loan principal at the assumed rate, fixed at the first
    amortizing row and re-sized after a scheduled draw (plan 3.4).  ``P_a`` is sized on the balance over the periods
    left at the assumed rate."""
    elapsed = ctx.elapsed.get(acc.m, 0)
    if st.fa is None or st.drew:
        if st.fa is None:
            ra = ctx.terms.assumed_amort_rate.value if ctx.terms.assumed_amort_rate is not None else rate
            factor = 365.0 / 360.0 if ctx.sizing is PaymentSizing.ACTUAL_365_360 else 1.0
            ra_p = ra * factor * ctx.p / 12.0
        else:
            ra, ra_p = st.fa[4], st.fa[2]
        n_left = ctx.n_total - elapsed
        pa = size_payment(balance, ra, n_left, ctx.p, ctx.sizing, ctx.round_cents)
        st.fa = (balance, pa, ra_p, elapsed, ra)
    b0, pa, ra_p, e0, _ra = st.fa
    i = elapsed - e0
    return max(0.0, (pa - ra_p * b0) * (1.0 + ra_p) ** i)


def _table_principal(ctx: _Ctx, acc: Accrual, balance: float, interest: float) -> float:
    row = ctx.table.get(acc.due)
    if row is None:
        return 0.0
    if row.principal is not None:
        return row.principal
    if row.payment is not None:
        return row.payment - interest
    if row.balance is not None:
        return balance - row.balance
    return 0.0


def _accruals(t: LoanTerms, p: int, maturity: date, *, max_periods: int | None = None) -> tuple[Accrual, ...]:
    funding = t.funding_date.value if t.funding_date is not None else None
    ipc = bool(t.interest_paid_at_closing.value) if t.interest_paid_at_closing is not None else False
    return timeline(t.first_payment_date.value, p, maturity, funding, ipc, max_periods=max_periods)


def _pricer(inp: LoanInput, t: LoanTerms, p: int, accruals: tuple[Accrual, ...], bumps: tuple[tuple[date, float], ...]):
    if not _is_floating(t):
        return FixedPricer(t)
    view = CurveView(inp.curve) if inp.curve is not None else None
    reset_months = t.reset_months.value if t.reset_months is not None else p
    reset_periods = max(1, reset_months // p)
    prime = inp.settings.prime_proxy_spread
    return FloatingPricer(terms=t, curve=view, accruals={a.m: a for a in accruals}, reset_periods=reset_periods,
                          prime_spread=prime, bumps=bumps)


def _check(inp: LoanInput) -> None:
    t = inp.terms
    missing = _missing_terms(t, inp.settings.prime_proxy_spread, inp.curve is not None or (
        t.index is not None and t.index.value is RateIndex.OTHER) or not _is_floating(t))
    if missing:
        raise IncompleteTerms(missing)


def _schedule(inp: LoanInput, ext: _Ext) -> LoanSchedule:
    """The schedule of ``inp`` up to ``ext.maturity`` with the extension boundaries of ``ext`` applied."""
    t = inp.terms
    p = t.payment_months.value
    maturity = ext.maturity
    balance_date = t.balance_date.value
    if maturity <= balance_date:
        opening = t.current_balance.value if t.current_balance is not None else t.original_balance.value
        rate = t.note_rate.value if t.note_rate is not None else 0.0
        row = LoanPeriod(k=1, accrual_start=balance_date, accrual_end=maturity, due_date=maturity, days=0,
                         year_frac=0.0, index_rate=None, rate=rate, begin_balance=opening, interest=0.0,
                         principal=0.0, balloon=opening, draw=0.0, payment=opening, end_balance=0.0, kind="final",
                         rate_source="note", fee=None)
        return LoanSchedule(periods=(row,), payment_amount=None, balloon=opening, maturity_date=maturity,
                            total_interest=0.0, total_principal=0.0, opening_balance=opening, opening_date=balance_date,
                            contractual_balance_at_opening=None)

    max_total = max(inp.settings.max_rows * 2, 1200)
    try:
        accruals = _accruals(t, p, maturity, max_periods=max_total)
    except ValueError:
        raise IncompleteTerms((f"maturity_date: payment calendar exceeds limit ({max_total} total periods)",)) from None
    past = [a for a in accruals if a.due <= balance_date]
    ahead = [a for a in accruals if a.due > balance_date]
    if len(ahead) > inp.settings.max_rows:  # exact forecast row count, including any final stub
        raise IncompleteTerms((f"maturity_date: {len(ahead)} periods exceed settings max_rows {inp.settings.max_rows}",))
    if any(a.accrual_end < a.accrual_start for a in ahead):
        raise IncompleteTerms(("maturity_date: before the first accrual start",))
    ctx = _ctx(t, inp.settings.round_payment_cents, maturity, p)
    ctx.draws = _draws(t, balance_date, accruals)
    for d, pct, _bump in ext.boundaries:  # the fee is paid on the first payment date on or after the extension date
        if pct is None:
            continue
        acc = next((a for a in accruals if a.due >= d), None)
        if acc is not None:
            ctx.fees[acc.m] = pct
    bumps = tuple((d, bump) for d, _pct, bump in ext.boundaries if bump is not None)
    pricer = _pricer(inp, t, p, accruals, bumps)
    elapsed = 0
    for acc in accruals:
        ctx.io[acc.m] = _is_io(t, acc, p)
        ctx.elapsed[acc.m] = elapsed
        if not ctx.io[acc.m]:
            elapsed += 1

    contractual: float | None = None
    if t.original_balance is not None:  # the roll-forward from origination to the balance date (V-LN-06 check)
        orig = t.original_balance.value
        # its own pricer: the past periods' curve facts (a window moved before the curve date) are not forward facts
        past_pricer = _pricer(inp, t, p, accruals, bumps)
        contractual = _run(ctx, past, orig, _State(), past_pricer)[1] if past else orig

    opening = t.current_balance.value if t.current_balance is not None else contractual
    if opening is None:
        raise IncompleteTerms(("current_balance or original_balance with funding",))

    st = _State()
    if ctx.sizing is PaymentSizing.STATED and t.amort_type.value is not AmortType.INTEREST_ONLY:
        st.payment_amount = t.stated_payment.value
    rows, _end = _run(ctx, ahead, opening, st, pricer)
    notes = tuple(sorted(pricer.notes)) if hasattr(pricer, "notes") else ()
    base = pricer.base_spread(rows[0].accrual_start) if rows and hasattr(pricer, "base_spread") else None
    return LoanSchedule(
        periods=tuple(rows), payment_amount=st.payment_amount, balloon=sum(r.balloon for r in rows),
        maturity_date=maturity, total_interest=sum(r.interest for r in rows),
        total_principal=sum(r.principal for r in rows), opening_balance=opening, opening_date=balance_date,
        contractual_balance_at_opening=contractual, spread_base=base, curve_notes=notes,
    )


def build_schedule(inp: LoanInput) -> LoanSchedule:
    """The forecast schedule of ``inp`` up to the base case maturity: the contractual maturity, moved by each
    exercised extension option (its fee and spread step apply from its date).

    Raises ``IncompleteTerms`` (with the missing names) when a schedule cannot be built.  A loan whose effective
    maturity is on or before its balance date gets one row that pays the balance due (``matured``, plan 3.1).
    """
    _check(inp)
    ext = _extension_plan(inp.terms, [o for o in inp.terms.extensions if o.exercised])
    return _schedule(inp, ext)


def build_extended(inp: LoanInput) -> LoanSchedule | None:
    """The fully extended schedule (P5): every extension option taken, to the last extension maturity, with its fee
    as a cash flow and its spread step applied.  ``None`` when the loan has no extension options or its base maturity
    is already past (nothing to extend)."""
    t = inp.terms
    if not t.extensions:
        return None
    _check(inp)
    ext = _extension_plan(t, list(t.extensions))
    base = _extension_plan(t, [o for o in t.extensions if o.exercised])  # inside an exercised extension term counts
    if base.maturity <= t.balance_date.value:
        return None
    return _schedule(inp, ext)


def extended_maturity(t: LoanTerms) -> date:
    """The last maturity of the fully extended scenario, or the contractual maturity when there are no options.
    Used to trim the curve so a floater's extended schedule has forwards out to that date."""
    if t.maturity_date is None:
        raise IncompleteTerms(("maturity_date",))
    if not t.extensions:
        return t.maturity_date.value
    try:
        return _extension_plan(t, list(t.extensions)).maturity
    except IncompleteTerms:  # an option without months or a date: the schedule reports it; trim to the base maturity
        return t.maturity_date.value


__all__ = ["build_extended", "build_schedule", "extended_maturity", "size_payment"]
