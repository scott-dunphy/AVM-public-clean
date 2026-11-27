"""The ``Loan`` and ``LoanSchedule`` tabs (plan 5.1).

Built for every schedule the calculator produces for fixed-rate loans (``supported``).  The formulas mirror the engine's
row loop (``avm.engine.loan.schedule._run``) branch by branch: interest-only periods, a partial interest-only period
sized on the amortizing rows, the first payment (original balance or remaining periods), recast on a rate step, rate
steps, explicit principal tables, fixed principal, and the four day counts.  Each formula is proven against the engine
by the parity suite after a LibreOffice recalculation (``tests/reporting/test_workbook_parity.py``).

Structural inputs that the engine derives from the calendar are written as input cells with that provenance: the
accrual index of the first row, the periods elapsed before it, and the last interest-only period.  The row count is the
engine's; a terms change that changes it is caught by the ``final balance is zero`` check.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, Any

from avm.contracts import AmortType, DayCount, FloatingAmortBasis, RateIndex, RateType, add_months
from avm.contracts.enums import DebtStatus
from avm.contracts.loan import DebtResult, LoanTerms
from avm.reporting.formula import (
    AND,
    DAY,
    EDATE,
    IF,
    INT,
    MAX,
    MIN,
    MONTH,
    OR,
    POWER,
    ROUND,
    SUMPRODUCT,
    YEAR,
    Ref,
    Rng,
    date_serial,
    lit,
)

if TYPE_CHECKING:
    from avm.reporting.layout import Layout

LOAN = "Loan"
SCHEDULE = "LoanSchedule"
FAR = date(9999, 12, 31)
SUPPORTED_DAY_COUNTS = (DayCount.THIRTY_360, DayCount.ACTUAL_360, DayCount.ACTUAL_365F, DayCount.ACTUAL_ACTUAL)
SUPPORTED_AMORT = (AmortType.LEVEL_PAYMENT, AmortType.INTEREST_ONLY, AmortType.FIXED_PRINCIPAL, AmortType.TABLE)


RATE_SOURCES = ("note", "step", "curve", "proxy", "flat", "given")


def _is_floating(t) -> bool:
    return t.rate_type is not None and t.rate_type.value is RateType.FLOATING


def _mode(t) -> str:
    """How principal is repaid (the same rule as the engine's ``_mode``, written here from the contracts)."""
    at = t.amort_type.value
    if at is AmortType.INTEREST_ONLY:
        return "io"
    if _is_floating(t):
        basis = t.floating_amort_basis.value if t.floating_amort_basis is not None else None
        if basis is None:
            return {AmortType.LEVEL_PAYMENT: "assumed", AmortType.FIXED_PRINCIPAL: "fixed_principal",
                    AmortType.TABLE: "table"}[at]
        return {FloatingAmortBasis.RECAST_EACH_RESET: "recast", FloatingAmortBasis.FIXED_AT_ASSUMED_RATE: "assumed",
                FloatingAmortBasis.FIXED_PRINCIPAL: "fixed_principal", FloatingAmortBasis.TABLE: "table"}[basis]
    return {AmortType.LEVEL_PAYMENT: "level", AmortType.FIXED_PRINCIPAL: "fixed_principal",
            AmortType.TABLE: "table"}[at]


def supported(debt: DebtResult | None) -> bool:
    """True when the schedule has rows and terms these formulas reproduce: fixed or floating rate (plan 3.4), any
    amortization and day count in the calculator, every rate source the engine writes, and scheduled future draws
    (P5).
    """
    if debt is None or debt.schedule is None or debt.inputs is None or not debt.schedule.periods:
        return False
    if debt.status is DebtStatus.MATURED:  # a one-row schedule that pays the balance due: no periods to reproduce
        return False
    t = debt.inputs.terms
    if t.rate_type is None or t.day_count is None or t.day_count.value not in SUPPORTED_DAY_COUNTS:
        return False
    if t.amort_type is None or t.amort_type.value not in SUPPORTED_AMORT:
        return False
    if _is_floating(t):
        if t.index is None or (t.index.value is not RateIndex.OTHER and debt.inputs.curve is None):
            return False
    elif t.rate_type.value is not RateType.FIXED or t.note_rate is None or \
            any(st.kind != "rate" for st in t.rate_steps):
        return False
    if t.amort_type.value is AmortType.LEVEL_PAYMENT and t.amort_months is None and not (
            t.payment_sizing is not None and t.payment_sizing.value.value == "stated"):
        return False
    return all(p.rate_source in RATE_SOURCES for p in debt.schedule.periods)


# ---------------------------------------------------------------- structure the engine derives from the calendar

def _months(debt: DebtResult) -> int:
    t = debt.inputs.terms
    return t.payment_months.value if t.payment_months is not None else 1


def _calendar(debt: DebtResult) -> dict[str, Any]:
    """The first row's accrual index ``m0`` (the engine's timeline index), the periods elapsed before it, and the last
    interest-only index.  Pure calendar arithmetic on the terms (the engine's own rule, ``calendar.timeline``)."""
    t, s = debt.inputs.terms, debt.schedule
    p = _months(debt)
    first = t.first_payment_date.value if t.first_payment_date is not None else s.periods[0].due_date
    due0 = s.periods[0].due_date
    m0 = 1
    while add_months(first, (m0 - 1) * p) < due0:
        m0 += 1
    amort = t.amort_type.value
    if amort is AmortType.INTEREST_ONLY:
        io_thru = 10 ** 6
    elif t.io_months is not None:
        io_thru = t.io_months.value // p
    elif t.io_end_date is not None:
        io_thru, m = 0, 1
        while add_months(first, (m - 1) * p) <= t.io_end_date.value:
            io_thru, m = m, m + 1
    else:
        io_thru = 0
    io_thru = min(io_thru, 10 ** 6)
    elapsed0 = max(0, (m0 - 1) - min(m0 - 1, io_thru)) if amort is AmortType.LEVEL_PAYMENT or \
        amort is AmortType.FIXED_PRINCIPAL or amort is AmortType.TABLE else 0
    return {"first": first, "m0": m0, "io_thru": io_thru, "elapsed0": elapsed0, "p": p}


def _margin_at(t: LoanTerms, d: date) -> float:
    """The loan's margin at ``d`` (the engine's ``FloatingPricer._base_spread`` without the Prime proxy): the spread,
    or the latest spread step on or before ``d``."""
    spread = t.spread.value if t.spread is not None else 0.0
    best: date | None = None
    for st in t.rate_steps:
        if st.kind != "spread" or st.effective > d:
            continue
        if best is None or st.effective >= best:
            best = st.effective
            spread = st.value
    return spread


def _spread_bumps(t: LoanTerms) -> list[tuple[date, float]]:
    """The extension spread steps as ``(date, added spread)``: an exercised option starts on the maturity before it
    (the engine's ``_extension_plan`` chain) and adds its ``spread_step`` from that date (plan 3.3, P5)."""
    m = t.maturity_date.value
    out: list[tuple[date, float]] = []
    for opt in sorted((o for o in t.extensions if o.exercised), key=lambda o: o.seq):
        nxt = opt.new_maturity_date if opt.new_maturity_date is not None else add_months(m, opt.months)
        if opt.spread_step is not None:
            out.append((m, opt.spread_step))
        m = nxt
    return out


def _leading_io(periods) -> int:
    n = 0
    for p in periods:
        if p.kind != "io":
            break
        n += 1
    return n


# ---------------------------------------------------------------- expression helpers

def _size(B: Any, rate: Any, n: Any, L_: Any) -> Any:
    """``size_payment``: PMT = B r / (1 - (1+r)^-n) with r = rate x (365/360 when sized actual) x months / 12; B when n
    is not positive; rounded to cents when rounding is on."""
    r = rate * IF(Ref("ln.sizing").eq("actual_365_360"), 365 / 360, 1) * Ref("ln.m") / 12
    base = IF(r.eq(0), B / n, B * r / (1 - POWER(1 + r, -n)))
    return IF(n.le(0), B, IF(Ref("ln.round").eq(1), ROUND(base, 2), base))


def _yf(c, dc_days_expr: Any, days: Any, full: Any, d360: Any) -> Any:
    """Year fraction for the day count (engine ``year_fraction``)."""
    start, end = c("start"), c("due")
    y1, y2 = YEAR(start), YEAR(end)
    seg_end = IF(y2.gt(y1), DATE_(y1 + 1, 1, 1), end)
    aa = (seg_end - start) / (DATE_(y1 + 1, 1, 1) - DATE_(y1, 1, 1)) + IF(
        y2.gt(y1), (end - DATE_(y2, 1, 1)) / (DATE_(y2 + 1, 1, 1) - DATE_(y2, 1, 1)), 0)
    return IF(Ref("ln.dc").eq(DayCount.THIRTY_360.value),
              IF(full.eq(1), Ref("ln.m") / 12, d360 / 360),
              IF(Ref("ln.dc").eq(DayCount.ACTUAL_360.value), days / 360,
                 IF(Ref("ln.dc").eq(DayCount.ACTUAL_365F.value), days / 365, aa)))


def DATE_(y: Any, m: Any, d: Any) -> Any:
    from avm.reporting.formula import DATE

    return DATE(y, m, d)


# ---------------------------------------------------------------- build

def build(L: Layout, debt: DebtResult) -> None:
    """Writes the two tabs and their named ranges onto ``L.book``.  The caller has checked ``supported``."""
    inp, s, t = debt.inputs, debt.schedule, debt.inputs.terms
    cal = _calendar(debt)
    p = cal["p"]
    n_rows = len(s.periods)
    amort = t.amort_type.value
    sizing = t.payment_sizing.value.value if t.payment_sizing is not None else "thirty_360"
    floating = _is_floating(t)
    mode = _mode(t)
    # fixed: rate steps; floating: spread steps (a rate step on a floater is ignored, V-LN-14) and the extension spread
    # steps; the other-rate proxy takes no spread at all (its rate is the all-in rate)
    proxy_other = floating and t.index.value is RateIndex.OTHER
    if floating:
        steps = [] if proxy_other else sorted((st for st in t.rate_steps if st.kind == "spread"),
                                                key=lambda x: x.effective)
        bumps = [] if proxy_other else _spread_bumps(t)
    else:
        steps = sorted(t.rate_steps, key=lambda x: x.effective)
        bumps = []
    # the engine's base spread includes the extension steps effective by the first row; the workbook adds them per row
    first_start = s.periods[0].accrual_start
    base_bumps = sum(v for d_, v in bumps if d_ <= first_start)
    spread_base_wb = (s.spread_base if s.spread_base is not None else 0.0) - base_bumps
    # Prime: the engine's base spread is the Prime proxy plus the loan margin; the proxy is what the steps add to
    prime_proxy = (spread_base_wb - _margin_at(t, first_start)) if floating and t.index.value is RateIndex.PRIME else 0.0
    n_total = (t.amort_months.value // p) if t.amort_months is not None else 0
    for name in (LOAN, SCHEDULE):
        L.book.sheet(name)
        L._rows.setdefault(name, 0)

    # ------------------------------------------------------------ Loan: inputs
    ln = LOAN
    L.title(ln, f"Loan {inp.loan_id}", "terms used by the schedule; payment, balloon and aligned debt service are live")
    L.header_row(ln, ("Input", "Value", "Source"))
    inputs = [
        ("Opening balance", "ln.open_bal", s.opening_balance, "money2"),
        ("First accrual start", "ln.start1", date_serial(s.periods[0].accrual_start), "date"),
        ("First payment date", "ln.first", date_serial(cal["first"]), "date"),
        ("Effective maturity", "ln.mat", date_serial(s.maturity_date), "date"),
        ("Note rate", "ln.rate", t.note_rate.value if t.note_rate is not None else 0.0, "rate4"),
        ("Day count", "ln.dc", t.day_count.value.value, None),
        ("Months per period", "ln.m", p, "int"),
        ("Accrual index of first row", "ln.m0", cal["m0"], "int"),
        ("Periods elapsed before first row", "ln.e0", cal["elapsed0"], "int"),
        ("Interest-only through period", "ln.io_thru", cal["io_thru"], "int"),
        ("Interest only throughout", "ln.io_all", 1 if amort is AmortType.INTEREST_ONLY else 0, "int"),
        ("Amortization", "ln.amort", amort.value, None),
        ("Amortization periods", "ln.n", n_total, "int"),
        ("Payment sizing", "ln.sizing", sizing, None),
        ("Round payment to cents", "ln.round", 1 if inp.settings.round_payment_cents else 0, "int"),
        ("Stated payment", "ln.stated", t.stated_payment.value if t.stated_payment is not None else 0.0, "money2"),
        ("Original balance", "ln.orig", t.original_balance.value if t.original_balance is not None else 0.0, "money2"),
        ("Original balance given", "ln.orig_on", 1 if (t.original_balance is not None and not floating) else 0,
         "int"),
        ("Recast on rate step", "ln.recast", 1 if (t.recast_on_step is None or t.recast_on_step.value) else 0, "int"),
        ("Fixed principal per period", "ln.fixed", t.fixed_principal_amount.value if t.fixed_principal_amount is not None else 0.0, "money2"),
        ("First step", "ln.step1", date_serial(steps[0].effective) if steps else date_serial(FAR), "date"),
    ]
    for lbl, key, val, fmt in inputs:
        r = L.next_row(ln)
        L.label(ln, r, 0, lbl)
        L.inp_cell(ln, r, 1, val, fmt, key=key)
        L.text(ln, r, 2, "from the terms and the calendar")
    if floating:
        idx_is_proxy = t.index.value in (RateIndex.PRIME, RateIndex.OTHER)
        reset_m = t.reset_months.value if t.reset_months is not None else p
        ra = t.assumed_amort_rate.value if t.assumed_amort_rate is not None else _first_amort_rate(s)
        float_inputs = [
            ("Index", "ln.index", t.index.value.value, None),
            ("Index floor", "ln.idxfloor", t.index_floor.value if (t.index_floor is not None and not
             idx_is_proxy) else -999.0, "rate4"),
            ("All-in floor", "ln.allin", t.all_in_floor.value if t.all_in_floor is not None else -999.0, "rate4"),
            ("Rate cap", "ln.cap", t.rate_cap.value if t.rate_cap is not None else 999.0, "rate4"),
            ("Spread (base)", "ln.spread", spread_base_wb, "rate4"),
            ("Prime proxy spread (added to each spread step)", "ln.pprox", prime_proxy, "rate4"),
            ("Reset periods", "ln.resetp", max(1, reset_m // p), "int"),
            ("Lookback days", "ln.lookback", t.lookback_days.value if t.lookback_days is not None else 0, "int"),
            ("Assumed amortization rate", "ln.ra", ra if ra is not None else 0.0, "rate4"),
        ]
        for lbl, key, val, fmt in float_inputs:
            r = L.next_row(ln)
            L.label(ln, r, 0, lbl)
            if fmt is None:
                L.text(ln, r, 1, str(val))
            else:
                L.inp_cell(ln, r, 1, val, fmt, key=key)
            L.text(ln, r, 2, "from the curve (plan 3.4)" if key in ("ln.spread", "ln.pprox") else "from the terms")
    for i, st in enumerate(steps, start=1):
        kind = "Spread step" if floating else "Rate step"
        for lbl, key, val, fmt in ((f"{kind} {i} effective", f"ln.se{i}", date_serial(st.effective), "date"),
                                   (f"{kind} {i} value", f"ln.sv{i}", st.value, "rate4")):
            r = L.next_row(ln)
            L.label(ln, r, 0, lbl)
            L.inp_cell(ln, r, 1, val, fmt, key=key)
    for j, (bd_, bv_) in enumerate(bumps, start=1):
        for lbl, key, val, fmt in ((f"Extension spread step {j} effective", f"ln.bd{j}", date_serial(bd_), "date"),
                                   (f"Extension spread step {j} value", f"ln.bv{j}", bv_, "rate4")):
            r = L.next_row(ln)
            L.label(ln, r, 0, lbl)
            L.inp_cell(ln, r, 1, val, fmt, key=key)
    # principal table, one line per due date: the flags say which column the engine reads (principal, payment, balance)
    table_rows = list(t.principal_table) if amort is AmortType.TABLE else []
    if table_rows:
        L.section(ln, "Principal table (engine order: principal, then payment, then balance)")
        hdr = L.next_row(ln)
        for c_, h in enumerate(("Due date", "Has principal", "Principal", "Has payment", "Payment", "Has balance",
                                "Balance")):
            L.label(ln, hdr, c_, h, kind="header")
        for i, tr in enumerate(table_rows):
            r = L.next_row(ln)
            L.inp_cell(ln, r, 0, date_serial(tr.due_date), "date", key=f"tb.due.{i + 1}")
            L.inp_cell(ln, r, 1, 1 if tr.principal is not None else 0, "int", key=f"tb.pf.{i + 1}")
            L.inp_cell(ln, r, 2, tr.principal or 0.0, "money2", key=f"tb.p.{i + 1}")
            L.inp_cell(ln, r, 3, 1 if tr.payment is not None else 0, "int", key=f"tb.yf.{i + 1}")
            L.inp_cell(ln, r, 4, tr.payment or 0.0, "money2", key=f"tb.y.{i + 1}")
            L.inp_cell(ln, r, 5, 1 if tr.balance is not None else 0, "int", key=f"tb.bf.{i + 1}")
            L.inp_cell(ln, r, 6, tr.balance or 0.0, "money2", key=f"tb.b.{i + 1}")
        nt = len(table_rows)
    else:
        nt = 0

    # ------------------------------------------------------------ Loan: payment and summary
    r = L.next_row(ln)
    L.label(ln, r, 0, "Payment for the first amortizing period")
    L.f(ln, r, 1, _sum_first_payment(n_rows), "money2", key="ln.first_pmt")
    r = L.next_row(ln)
    L.label(ln, r, 0, "Loan payment")
    if mode in ("io", "assumed") or s.payment_amount is None:
        # no level payment: interest-only, principal fixed up front, or no row amortizes (interest-only to maturity)
        pay_expr: Any = lit("")
    else:
        pay_expr = IF(OR(Ref("ln.io_all").eq(1), AND(Ref("ln.amort").ne("level_payment"),
                                                     Ref("ln.sizing").ne("stated"))), "",
                      IF(Ref("ln.sizing").eq("stated"), Ref("ln.stated"), Ref("ln.first_pmt")))
    L.f(ln, r, 1, pay_expr, "money2", key="ln.pay_out", engine=_engine_payment(s))
    r = L.next_row(ln)
    L.label(ln, r, 0, "Balloon at maturity")
    L.f(ln, r, 1, _sum("ls.ball", n_rows), "money2", key="ln.balloon", engine=s.balloon)
    r = L.next_row(ln)
    L.label(ln, r, 0, "Total interest")
    L.f(ln, r, 1, _sum("ls.int", n_rows), "money2", key="ln.tot_int", engine=s.total_interest)
    r = L.next_row(ln)
    L.label(ln, r, 0, "Maturity date")
    L.f(ln, r, 1, Ref("ln.mat"), "date", key="ln.maturity", engine=date_serial(s.maturity_date))
    r = L.next_row(ln)
    L.label(ln, r, 0, "End balance after last period")
    L.f(ln, r, 1, Ref(f"ls.end_bal.{n_rows}"), "money2", key="ln.end_out", engine=s.periods[-1].end_balance)

    # ------------------------------------------------------------ LoanSchedule rows (plan 5.1)
    sch = SCHEDULE
    L.title(sch, "Loan schedule", "one row per loan period; live formulas from the Loan tab inputs")
    L.header_row(sch, ("Period k", "Accrual index", "Grid due", "Previous grid", "Due date", "Accrual start",
                       "Days", "Full period", "Days 30/360", "Year fraction", "Rate", "Begin balance", "IO period",
                       "Periods elapsed", "Stepped", "Level payment", "First amortizing", "Interest", "Principal",
                       "Balloon", "Payment", "End balance", "Attribution date", "Index rate", "Spread", "Reset",
                       "Amortizing count", "Draw", "Drawn before"))
    first = L._rows[sch]
    L._rows[sch] = first + n_rows
    table = _TableRefs(nt)
    for i, pr in enumerate(s.periods):
        _schedule_row(L, sch, first + i, i + 1, pr, p, n_rows, amort, sizing, steps, table, mode, floating,
                      len(bumps))
    if mode == "assumed":  # the fixed principal of an assumed-rate floater (plan 3.4), from the first amortizing row
        _assumed_block(L, ln, n_rows, sizing)

    # ------------------------------------------------------------ aligned block (plan 5.1)
    grid = L.grid
    K = grid.k
    aligned = debt.aligned
    by_t = {pp.t: pp for pp in aligned.periods} if aligned is not None else {}
    r = L.next_row(ln)
    L.label(ln, r, 0, "Analysis start")
    L.inp_cell(ln, r, 1, date_serial(inp.analysis_start), "date", key="ln.as")
    r = L.next_row(ln)
    L.label(ln, r, 0, "Grid months per period")
    L.inp_cell(ln, r, 1, grid.m, "int", key="ln.gm")
    r = L.next_row(ln)
    L.label(ln, r, 0, "Horizon end (grid)")
    L.f(ln, r, 1, EDATE(Ref("ln.as"), K * grid.m), "date", key="ln.horizon")
    L.section(ln, "Aligned to the DCF grid (one column per grid period)")
    hr = L.next_row(ln)
    L.label(ln, hr, 0, "Grid period t", kind="header")
    rows = {name: L.next_row(ln) for name in ("start", "end", "ds", "int", "prin", "bal")}
    for name, text in (("start", "Period start"), ("end", "Period end"), ("ds", "Debt service"),
                       ("int", "Interest"), ("prin", "Principal"), ("bal", "End balance")):
        L.label(ln, rows[name], 0, text)
    attr = Rng(Ref("ls.attr.1"), Ref(f"ls.attr.{n_rows}"))
    pay = Rng(Ref("ls.pay.1"), Ref(f"ls.pay.{n_rows}"))
    ints = Rng(Ref("ls.int.1"), Ref(f"ls.int.{n_rows}"))
    prin = Rng(Ref("ls.prin.1"), Ref(f"ls.prin.{n_rows}"))
    ball = Rng(Ref("ls.ball.1"), Ref(f"ls.ball.{n_rows}"))
    draw = Rng(Ref("ls.draw.1"), Ref(f"ls.draw.{n_rows}"))
    for t_i in range(1, K + 1):
        L.static(ln, hr, t_i, t_i, "int")
        start = EDATE(Ref("ln.as"), (t_i - 1) * grid.m)
        end = EDATE(Ref("ln.as"), t_i * grid.m)
        inside = attr.ge(start) * attr.lt(end)
        e = by_t.get(t_i)
        L.f(ln, rows["start"], t_i, start, "date", key=f"al.s.{t_i}")
        L.f(ln, rows["end"], t_i, end, "date", key=f"al.e.{t_i}")
        L.f(ln, rows["ds"], t_i, SUMPRODUCT(inside * pay), "money2", key=f"al.ds.{t_i}",
            engine=e.debt_service if e else None)
        L.f(ln, rows["int"], t_i, SUMPRODUCT(inside * ints), "money2", engine=e.interest if e else None)
        L.f(ln, rows["prin"], t_i, SUMPRODUCT(inside * prin), "money2", engine=e.principal if e else None)
        L.f(ln, rows["bal"], t_i, Ref("ln.open_bal") - SUMPRODUCT(attr.lt(end) * (prin + ball - draw)), "money2",
            engine=e.end_balance if e else None)
    r = L.next_row(ln)
    L.label(ln, r, 0, "Loan debt service")
    total: Any = lit(0.0)
    for t_i in range(1, K + 1):
        total = total + Ref(f"al.ds.{t_i}")
    L.f(ln, r, 1, total, "money2", key="ln.ds_total",
        engine=sum(pp.debt_service for pp in aligned.periods) if aligned is not None else None)
    r = L.next_row(ln)
    L.label(ln, r, 0, "Reserved: coverage")
    L.text(ln, r, 1, "not yet modelled (plan section 7)")
    if debt.prepay:
        _prepay_table(L, ln, debt)
    if debt.extended_schedule is not None and debt.extended_schedule.periods:
        _extended_block(L, ln, debt)

    _name(L, "Loan_Payment", "ln.pay_out")
    _name(L, "Loan_Balloon", "ln.balloon")
    _name(L, "Loan_DebtService", "ln.ds_total")
    _name(L, "Loan_EndBalance", "ln.end_out")


def _prepay_table(L: Layout, ln: str, debt: DebtResult) -> None:
    """Cost to prepay at each anniversary of funding (P5).  The balance is the begin balance of the schedule row that
    covers the date (SUMPRODUCT over the rows, as the engine's ``balance_on``); the premium is the balance times the
    period's percent (an input from the engine, since the period is chosen by the terms); the exit fee is live."""
    n = len(debt.schedule.periods)
    starts = Rng(Ref("ls.start.1"), Ref(f"ls.start.{n}"))
    dues = Rng(Ref("ls.due.1"), Ref(f"ls.due.{n}"))
    begins = Rng(Ref("ls.begin.1"), Ref(f"ls.begin.{n}"))
    exit_pct = debt.inputs.terms.exit_fee_pct.value if debt.inputs.terms.exit_fee_pct is not None else 0.0
    L.section(ln, "Prepayment cost by year (cost if prepaid at each anniversary of funding; P5)")
    r = L.next_row(ln)
    L.label(ln, r, 0, "Exit fee percent")
    L.inp_cell(ln, r, 1, exit_pct, "rate4", key="pp.exit")
    hdr = L.next_row(ln)
    for c_, h in enumerate(("Anniversary", "Balance", "Status", "Period type", "Premium percent", "Premium",
                            "Exit fee", "Total", "Note")):
        L.label(ln, hdr, c_, h, kind="header")
    for i, q in enumerate(debt.prepay, start=1):
        r = L.next_row(ln)
        on = Ref(f"pp.on.{i}")
        L.inp_cell(ln, r, 0, date_serial(q.on), "date", key=f"pp.on.{i}")
        bal = IF(on.lt(Ref("ls.start.1")), Ref("ln.open_bal"),
                 SUMPRODUCT(starts.le(on) * dues.gt(on) * begins))
        L.f(ln, r, 1, bal, "money2", key=f"pp.bal.{i}", engine=q.balance)
        L.text(ln, r, 2, q.status)
        L.text(ln, r, 3, q.period_type or "")
        if q.premium_pct is not None:
            L.inp_cell(ln, r, 4, q.premium_pct, "rate4", key=f"pp.pct.{i}")
        if q.status == "ok":
            L.f(ln, r, 5, Ref(f"pp.bal.{i}") * Ref(f"pp.pct.{i}"), "money2", key=f"pp.prem.{i}", engine=q.premium)
        L.f(ln, r, 6, Ref(f"pp.bal.{i}") * Ref("pp.exit"), "money2", key=f"pp.fee.{i}",
            engine=q.exit_fee if q.exit_fee is not None else ...)
        if q.status == "ok":
            L.f(ln, r, 7, Ref(f"pp.prem.{i}") + Ref(f"pp.fee.{i}"), "money2", key=f"pp.tot.{i}", engine=q.total)
        else:
            L.text(ln, r, 7, {"locked_out": "locked out", "not_computed": "not computed"}.get(q.status, "n/a"))
        L.text(ln, r, 8, q.note or "")


def _extended_block(L: Layout, ln: str, debt: DebtResult) -> None:
    """The fully extended scenario (P5) as values only: the engine's rows, no formulas, so it is not parity-checked.
    The base case above stays the live schedule."""
    ext = debt.extended_schedule
    L.section(ln, "Fully extended scenario (values from the engine; base case above is live)")
    hdr = L.next_row(ln)
    cols = ("Due date", "Begin balance", "Rate", "Interest", "Principal", "Balloon", "Draw", "Fee", "Payment",
            "End balance")
    for c_, h in enumerate(cols):
        L.label(ln, hdr, c_, h, kind="header")
    for p_ in ext.periods:
        r = L.next_row(ln)
        L.static(ln, r, 0, date_serial(p_.due_date), "date")
        L.static(ln, r, 1, p_.begin_balance, "money2")
        L.static(ln, r, 2, p_.rate, "rate4")
        L.static(ln, r, 3, p_.interest, "money2")
        L.static(ln, r, 4, p_.principal, "money2")
        L.static(ln, r, 5, p_.balloon, "money2")
        L.static(ln, r, 6, p_.draw, "money2")
        L.static(ln, r, 7, p_.fee if p_.fee is not None else 0.0, "money2")
        L.static(ln, r, 8, p_.payment, "money2")
        L.static(ln, r, 9, p_.end_balance, "money2")


class _TableRefs:
    """The principal table's ranges on the Loan tab (empty when the loan has no table)."""

    def __init__(self, n: int) -> None:
        self.n = n

    def col(self, prefix: str) -> Rng | Any:
        if self.n == 0:
            return lit(0.0)
        return Rng(Ref(f"{prefix}.1"), Ref(f"{prefix}.{self.n}"))


def _sum_first_payment(n_rows: int) -> Any:
    """The level payment of the first amortizing row (the engine sets ``payment_amount`` there)."""
    return SUMPRODUCT(Rng(Ref("ls.first.1"), Ref(f"ls.first.{n_rows}")), Rng(Ref("ls.s.1"), Ref(f"ls.s.{n_rows}")))


def _sum(prefix: str, n: int) -> Any:
    return SUMPRODUCT(Rng(Ref(f"{prefix}.1"), Ref(f"{prefix}.{n}")))


def _name(L: Layout, name: str, key: str) -> None:
    sheet, row, col = L.book.anchors[key]
    L.book.name(name, sheet, row, col)


def _engine_payment(s) -> Any:
    return s.payment_amount if s.payment_amount is not None else ""


def _first_amort_rate(s) -> float | None:
    """The coupon of the first amortizing row (the default assumed rate of an assumed-rate floater, plan 3.4)."""
    for pr in s.periods:
        if pr.kind != "io":
            return pr.rate
    return None


def _assumed_block(L: Layout, ln: str, n_rows: int, sizing: str) -> None:
    """Loan tab cells of an assumed-rate floater: the balance at the first amortizing row (the principal basis, engine
    ``_assumed_principal``) and the level payment at the assumed rate on it.  Every row before the first amortizing row
    is interest-only with no principal, so that balance is the opening balance plus the draws before that row.  The
    draws are inputs and their running total is ``ls.dbefore``, so no cell here depends on a principal (a SUMPRODUCT
    over the principal column would close a loop through the rows that use these cells)."""
    r = L.next_row(ln)
    L.label(ln, r, 0, "Balance at the first amortizing row (principal basis)")
    fa_bal = Ref("ln.open_bal") + SUMPRODUCT(Rng(Ref("ls.first.1"), Ref(f"ls.first.{n_rows}")),
                                              Rng(Ref("ls.dbefore.1"), Ref(f"ls.dbefore.{n_rows}")))
    L.f(ln, r, 1, fa_bal, "money2", key="ln.fa_bal")
    r = L.next_row(ln)
    L.label(ln, r, 0, "Assumed-rate level payment (principal basis)")
    base = _size(Ref("ln.fa_bal"), Ref("ln.ra"), Ref("ln.n") - Ref("ln.e0"), None)
    L.f(ln, r, 1, base, "money2", key="ln.pa")


def _schedule_row(L: Layout, sch: str, r: int, k: int, pr, p: int, n_rows: int, amort, sizing: str,
                  steps, table: _TableRefs, mode: str, floating: bool, n_bumps: int = 0) -> None:
    def c(name: str, dr: int = 0) -> Ref:
        return Ref(f"ls.{name}.{k + dr}")

    L.static(sch, r, 0, k, "int")
    m = Ref("ln.m0") + (k - 1)
    L.f(sch, r, 1, m, "int", key=f"ls.m.{k}")
    grid_due = EDATE(Ref("ln.first"), (c("m") - 1) * Ref("ln.m"))
    prev_grid = EDATE(Ref("ln.first"), (c("m") - 2) * Ref("ln.m"))
    L.f(sch, r, 2, grid_due, "date", key=f"ls.grid.{k}")
    L.f(sch, r, 3, prev_grid, "date", key=f"ls.pgrid.{k}")
    # the engine caps the calendar at maturity: the last due date is the maturity, not the next calendar date
    L.f(sch, r, 4, MIN(c("grid"), Ref("ln.mat")), "date", key=f"ls.due.{k}", engine=date_serial(pr.due_date))
    start = Ref("ln.start1") if k == 1 else c("due", -1)
    L.f(sch, r, 5, start, "date", key=f"ls.start.{k}", engine=date_serial(pr.accrual_start))
    L.f(sch, r, 6, c("due") - c("start"), "int", key=f"ls.days.{k}", engine=float(pr.days))
    full = IF(AND(c("start").eq(c("pgrid")), c("due").eq(c("grid"))), 1, 0)
    L.f(sch, r, 7, full, "int", key=f"ls.full.{k}")
    d1 = MIN(DAY(c("start")), 30)
    d2 = IF(AND(DAY(c("due")).eq(31), d1.ge(30)), 30, DAY(c("due")))
    d360 = 360 * (YEAR(c("due")) - YEAR(c("start"))) + 30 * (MONTH(c("due")) - MONTH(c("start"))) + (d2 - d1)
    L.f(sch, r, 8, d360, "int", key=f"ls.d360.{k}")
    L.f(sch, r, 9, _yf(c, None, c("days"), c("full"), c("d360")), "factor", key=f"ls.yf.{k}", engine=pr.year_frac)
    # the index and spread of a floater (plan 3.4): the index is the curve's value for the reset this row holds from
    # (an input with provenance); the spread is the latest spread step, else the base spread; the rate is clamped
    if floating:
        L.inp_cell(sch, r, 23, pr.index_rate if pr.index_rate is not None else 0.0, "rate4", key=f"ls.idx.{k}")
        spread: Any = Ref("ln.spread")
        for i, _st in enumerate(steps, start=1):  # a spread step replaces the margin; Prime adds the proxy to it
            spread = IF(c("start").ge(Ref(f"ln.se{i}")), Ref(f"ln.sv{i}") + Ref("ln.pprox"), spread)
        for j in range(1, n_bumps + 1):  # extension spread steps add to the spread from their date
            spread = spread + IF(c("start").ge(Ref(f"ln.bd{j}")), Ref(f"ln.bv{j}"), 0)
        L.f(sch, r, 24, spread, "rate4", key=f"ls.spr.{k}")
        reset = IF(((c("m") - 1) - Ref("ln.resetp") * INT((c("m") - 1) / Ref("ln.resetp"))).eq(0), 1, 0)
        L.f(sch, r, 25, reset, "int", key=f"ls.reset.{k}")
        rate = MIN(Ref("ln.cap"), MAX(Ref("ln.allin"), MAX(c("idx"), Ref("ln.idxfloor")) + c("spr")))
    else:
        # fixed: the latest rate step effective on or before the accrual start, else the note rate (engine coupon_at)
        rate = Ref("ln.rate")
        for i, _st in enumerate(steps, start=1):
            rate = IF(c("start").ge(Ref(f"ln.se{i}")), Ref(f"ln.sv{i}"), rate)
    L.f(sch, r, 10, rate, "rate4", key=f"ls.rate.{k}", engine=pr.rate)
    begin = Ref("ln.open_bal") if k == 1 else c("end_bal", -1)
    L.f(sch, r, 11, begin, "money2", key=f"ls.begin.{k}", engine=pr.begin_balance)
    io = IF(c("m").le(Ref("ln.io_thru")), 1, 0)
    L.f(sch, r, 12, io, "int", key=f"ls.io.{k}")
    elapsed = Ref("ln.e0") if k == 1 else c("elapsed", -1) + 1 - c("io", -1)
    L.f(sch, r, 13, elapsed, "int", key=f"ls.elapsed.{k}")
    L.f(sch, r, 14, IF(c("start").ge(Ref("ln.step1")), 1, 0), "int", key=f"ls.stepped.{k}")
    # the payment state (level and recast modes): sized once at the first amortizing row (engine _first_payment),
    # then carried.  Fixed: re-sized on a rate change when recast is on.  Floating recast: re-sized at each reset.
    prev_s: Any = lit(0.0) if k == 1 else c("s", -1)
    n_left = Ref("ln.n") - c("elapsed")
    first_pmt = IF(AND(Ref("ln.orig_on").eq(1), c("elapsed").gt(0), c("stepped").eq(0), c("dbefore").eq(0)),
                   _size(Ref("ln.orig"), Ref("ln.rate"), Ref("ln.n"), None),
                   _size(c("begin"), c("rate"), n_left, None))
    recast_pmt = _size(c("begin"), c("rate"), n_left, None)
    drew_prev: Any = lit(False) if k == 1 else c("draw", -1).gt(0)
    if mode == "recast":
        reset_cond: Any = OR(c("reset").eq(1), drew_prev)
    else:
        rate_changed: Any = lit(False) if k == 1 else c("rate").ne(c("rate", -1))
        reset_cond = OR(AND(Ref("ln.recast").eq(1), rate_changed), drew_prev)
    level = IF(c("io").eq(1), prev_s,
               IF(Ref("ln.sizing").eq("stated"), Ref("ln.stated"),
                  IF(prev_s.eq(0), first_pmt, IF(reset_cond, recast_pmt, prev_s))))
    s_expr = level if mode in ("level", "recast") else lit(0.0)
    L.f(sch, r, 15, s_expr, "money2", key=f"ls.s.{k}")
    # the count of amortizing rows so far; the first amortizing row is where it reads 1 (engine: first_payment)
    seq_prev: Any = lit(0.0) if k == 1 else c("seq", -1)
    L.f(sch, r, 26, seq_prev + IF(c("io").eq(1), 0, 1), "int", key=f"ls.seq.{k}")
    # future funding (plan 3.3): the scheduled draw of this row is an input (the engine places it); it enters the
    # end balance and the next row's interest.  ``Drawn before`` is the running total of earlier draws.
    L.inp_cell(sch, r, 27, pr.draw, "money2", key=f"ls.draw.{k}")
    drawn_prev: Any = lit(0.0) if k == 1 else c("dbefore", -1) + c("draw", -1)
    L.f(sch, r, 28, drawn_prev, "money2", key=f"ls.dbefore.{k}")
    first_flag = IF(AND(c("io").eq(0), c("seq").eq(1)), 1, 0)
    L.f(sch, r, 16, first_flag, "int", key=f"ls.first.{k}")
    interest = c("begin") * c("rate") * c("yf")
    L.f(sch, r, 17, interest, "money2", key=f"ls.int.{k}", engine=pr.interest)
    tp = _table_principal(table, c("due"), c("int"), c("begin"))
    if mode in ("level", "recast"):
        principal = MIN(c("begin"), MAX(0, c("s") - c("int")))
    elif mode == "assumed":
        rpa = Ref("ln.ra") * IF(Ref("ln.sizing").eq("actual_365_360"), 365 / 360, 1) * Ref("ln.m") / 12
        principal = MIN(c("begin"), MAX(0, (Ref("ln.pa") - rpa * Ref("ln.fa_bal")) * POWER(1 + rpa,
                                                                                    c("elapsed") - Ref("ln.e0"))))
    elif mode == "fixed_principal":
        principal = MIN(c("begin"), Ref("ln.fixed"))
    else:
        principal = MIN(c("begin"), tp)
    L.f(sch, r, 18, IF(c("io").eq(1), 0, principal), "money2", key=f"ls.prin.{k}", engine=pr.principal)
    L.f(sch, r, 19, IF(lit(k == n_rows), c("begin") - c("prin") + c("draw"), 0), "money2", key=f"ls.ball.{k}",
        engine=pr.balloon)
    L.f(sch, r, 20, c("int") + c("prin") + c("ball"), "money2", key=f"ls.pay.{k}", engine=pr.payment)
    L.f(sch, r, 21, c("begin") - c("prin") - c("ball") + c("draw"), "money2", key=f"ls.end_bal.{k}",
        engine=pr.end_balance)
    L.f(sch, r, 22, c("due") - 1, "date", key=f"ls.attr.{k}")


def _table_principal(table: _TableRefs, due: Any, interest: Any, begin: Any) -> Any:
    """The explicit principal table for one due date, read in the engine's order: principal, then payment less the
    interest, then the balance taken off the begin balance (engine ``_table_principal``)."""
    if table.n == 0:
        return lit(0.0)
    dd = table.col("tb.due")
    pf, p_ = table.col("tb.pf"), table.col("tb.p")
    yf, y_ = table.col("tb.yf"), table.col("tb.y")
    bf, b_ = table.col("tb.bf"), table.col("tb.b")
    on = dd.eq(due)
    return (SUMPRODUCT(on * pf * p_)
            + SUMPRODUCT(on * (1 - pf) * yf * (y_ - interest))
            + SUMPRODUCT(on * (1 - pf) * (1 - yf) * bf * (begin - b_)))


def checks(L: Layout) -> list[tuple[str, Any, Any, float]]:
    """Rows for ``Checks_AllPass`` (plan 5.1).  ``...`` as the engine value means: the value must be zero within
    the tolerance."""
    n = len(L.r.debt.schedule.periods)
    attr = Rng(Ref("ls.attr.1"), Ref(f"ls.attr.{n}"))
    pay = Rng(Ref("ls.pay.1"), Ref(f"ls.pay.{n}"))
    prin = Rng(Ref("ls.prin.1"), Ref(f"ls.prin.{n}"))
    ball = Rng(Ref("ls.ball.1"), Ref(f"ls.ball.{n}"))
    draw = Rng(Ref("ls.draw.1"), Ref(f"ls.draw.{n}"))
    return [
        ("Loan: final balance is zero", Ref(f"ls.end_bal.{n}"), ..., 0.01),
        ("Loan: principal plus balloon equals opening balance plus draws",
         SUMPRODUCT(prin) + SUMPRODUCT(ball) - Ref("ln.open_bal") - SUMPRODUCT(draw), ..., 0.01),
        ("Loan: aligned debt service equals row sum inside horizon",
         Ref("ln.ds_total") - SUMPRODUCT(attr.ge(Ref("ln.as")) * attr.lt(Ref("ln.horizon")) * pay), ..., 0.01),
    ]


__all__ = ["LOAN", "SCHEDULE", "build", "checks", "supported"]
