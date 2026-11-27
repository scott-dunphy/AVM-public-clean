"""Sweep over combined structures (no LibreOffice): the calculator's invariants hold for every combination that
builds (plan 6.2, test_properties).  Each combination is one schedule; the invariants are checked row by row."""

from __future__ import annotations

import itertools
from datetime import date, timedelta

import pytest

from avm.contracts import DayCount, RateStep, add_months
from avm.contracts.enums import AmortType, FloatingAmortBasis, PaymentSizing, RateIndex, RateType
from avm.contracts.loan import RateCurve, RatePoint
from avm.engine.loan.schedule import build_schedule
from tests.engine.loan.helpers import S, fixed_terms, loan_input

AS_OF = date(2026, 10, 15)
AF = date(2026, 10, 1)  # the analysis start for AS_OF in the tests (balance date and first accrual are on it)


def _curve(rate: float = 0.04) -> RateCurve:
    pts = [(AF, 1.0)]
    for i in range(480):
        a, b = add_months(AF, i), add_months(AF, i + 1)
        pts.append((b, pts[-1][1] / (1 + rate * (b - a).days / 360)))
    return RateCurve(curve="sofr", curve_date=AF, source="sweep", points=tuple(RatePoint(date=d, df=df) for d, df in pts))


def _combos():
    """(name, terms, curve): fixed and floating, level / IO / partial IO / fixed principal, steps, stubs, mid-life,
    quarterly, and the four day counts."""
    out = []
    dcs = (DayCount.THIRTY_360, DayCount.ACTUAL_360, DayCount.ACTUAL_365F, DayCount.ACTUAL_ACTUAL)
    for dc, io, mid, stub, q in itertools.product(dcs, (0, 24), (False, True), (False, True), (False, True)):
        over = dict(day_count=S(dc, "enum"))
        if io:
            over["io_months"] = S(io, "months")
        if mid:  # the balance is reported before the analysis start; the original balance is larger
            over.update(balance_date=S(add_months(AF, -6), "date"), original_balance=S(1_100_000.0, "usd"),
                        current_balance=S(1_000_000.0, "usd"), first_payment_date=S(add_months(AF, -5), "date"),
                        funding_date=S(add_months(AF, -36), "date"))
        if stub:  # funded on a month end, first payment on the next month end
            over.update(funding_date=S(date(2026, 9, 30), "date"), first_payment_date=S(date(2026, 10, 31), "date"),
                        balance_date=S(date(2026, 9, 30), "date"))
        if q:
            over.update(payment_months=S(3, "months"), amort_months=S(360, "months"))
        out.append((f"fixed|{dc.value}|io{io}|mid{int(mid)}|stub{int(stub)}|q{int(q)}", fixed_terms(**over), None))
    steps = (RateStep(effective=add_months(AF, 36), kind="rate", value=0.07),)
    for io in (0, 24):
        over = dict(rate_steps=steps, recast_on_step=S(True, "bool"))
        if io:
            over["io_months"] = S(io, "months")
        out.append((f"step|io{io}", fixed_terms(**over), None))
    fl_idx = [RateIndex.TERM_SOFR_1M, RateIndex.TERM_SOFR_3M, RateIndex.SOFR_COMPOUNDED, RateIndex.SOFR_30D_AVG,
              RateIndex.PRIME, RateIndex.OTHER]
    for idx, io, basis in itertools.product(fl_idx, (0, 12), (FloatingAmortBasis.RECAST_EACH_RESET,
                                                              FloatingAmortBasis.FIXED_AT_ASSUMED_RATE)):
        over = dict(rate_type=S(RateType.FLOATING, "enum"), index=S(idx, "enum"), note_rate=None,
                    floating_amort_basis=S(basis, "enum"), day_count=S(DayCount.ACTUAL_360, "enum"),
                    reset_months=S(3 if idx is RateIndex.TERM_SOFR_3M else 1, "months"),
                    lookback_days=S(5, "days"))
        if idx is RateIndex.OTHER:
            over.update(current_all_in_rate=S(0.06, "rate"))
        elif idx is RateIndex.PRIME:
            over.update(current_index_rate=S(0.07, "rate"))
        else:
            over.update(spread=S(0.02, "rate"), index_floor=S(0.01, "rate"), rate_cap=S(0.07, "rate"))
        if io:
            over["io_months"] = S(io, "months")
        out.append((f"float|{idx.value}|io{io}|{basis.value}", fixed_terms(**over), _curve()))
    return out


COMBOS = _combos()


def _check(name: str, sch) -> None:
    rows = sch.periods
    assert rows, name
    assert rows[-1].kind == "final" and rows[-1].end_balance == pytest.approx(0.0, abs=1e-6), name
    total = sum(r.principal + r.balloon for r in rows)
    assert total == pytest.approx(sch.opening_balance, abs=1e-3 * max(1.0, sch.opening_balance)), name
    prev = sch.opening_balance
    for r in rows:
        assert r.begin_balance == pytest.approx(prev, abs=1e-6), name
        assert r.payment == pytest.approx(r.interest + r.principal + r.balloon, abs=1e-6), name
        assert r.end_balance >= -1e-6 and r.end_balance <= r.begin_balance + 1e-6, name
        assert r.interest >= -1e-9 and r.principal >= -1e-9, name
        assert r.rate >= -1e-9, name
        if r.kind == "io":
            assert r.principal == 0.0, name
        prev = r.end_balance


@pytest.mark.parametrize("name, terms, curve", COMBOS, ids=[c[0] for c in COMBOS])
def test_every_combination_keeps_the_calculator_invariants(name, terms, curve):
    inp = loan_input(terms, analysis_start=AF)
    if curve is not None:
        inp = inp.model_copy(update={"curve": curve})
    _check(name, build_schedule(inp))


def test_act_360_total_interest_is_at_least_the_thirty_360_total():
    # plan 6.2: the same level loan accrued on Actual/360 pays at least as much interest as on 30/360
    a = build_schedule(loan_input(fixed_terms(day_count=S(DayCount.THIRTY_360, "enum")), analysis_start=AF))
    b = build_schedule(loan_input(fixed_terms(day_count=S(DayCount.ACTUAL_360, "enum")), analysis_start=AF))
    assert b.total_interest >= a.total_interest


def test_io_interest_is_linear_in_the_rate():
    def io_interest(rate):
        t = fixed_terms(note_rate=S(rate, "rate"), amort_type=S(AmortType.INTEREST_ONLY, "enum"), amort_months=None,
                        payment_sizing=None)
        return build_schedule(loan_input(t, analysis_start=AF)).total_interest

    assert io_interest(0.08) == pytest.approx(2 * io_interest(0.04), rel=1e-9)


def test_the_schedule_is_identical_for_the_same_input_twice():
    t = fixed_terms(io_months=S(12, "months"))
    a = build_schedule(loan_input(t, analysis_start=AF))
    b = build_schedule(loan_input(t, analysis_start=AF))
    assert a == b
