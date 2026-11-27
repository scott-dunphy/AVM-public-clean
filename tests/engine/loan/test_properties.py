"""Invariants over seeded random fixed-rate terms (plan 6.2; no new dependency)."""

from __future__ import annotations

import random
from datetime import date

import pytest

from avm.contracts.enums import AmortType, DayCount, PaymentSizing
from avm.engine.loan.schedule import build_schedule
from tests.engine.loan.helpers import S, fixed_terms, loan_input

SEEDS = range(40)


def _random_terms(rng: random.Random):
    amort = rng.choice([AmortType.LEVEL_PAYMENT, AmortType.LEVEL_PAYMENT, AmortType.INTEREST_ONLY])
    dc = rng.choice([DayCount.THIRTY_360, DayCount.ACTUAL_360, DayCount.ACTUAL_365F, DayCount.ACTUAL_ACTUAL])
    years = rng.randint(3, 12)
    first = date(2026, rng.randint(1, 12), 1)
    maturity = date(2026 + years, first.month, 1)
    kw = dict(
        note_rate=S(round(rng.uniform(0.02, 0.09), 4), "rate"),
        day_count=S(dc, "enum"),
        amort_type=S(amort, "enum"),
        amort_months=S(rng.choice([240, 300, 360]), "months"),
        first_payment_date=S(first, "date"),
        maturity_date=S(maturity, "date"),
        funding_date=S(date(2026, 1, 1), "date"),
        balance_date=S(date(2026, 1, 1), "date"),
        original_balance=S(float(rng.randint(500, 5000)) * 1000.0, "usd"),
    )
    kw["current_balance"] = kw["original_balance"]
    if amort is AmortType.INTEREST_ONLY:
        kw["amort_months"] = None
        kw["payment_sizing"] = None
    if amort is AmortType.LEVEL_PAYMENT and rng.random() < 0.3:
        kw["io_months"] = S(rng.choice([12, 24]), "months")
    return fixed_terms(**kw)


@pytest.mark.parametrize("seed", SEEDS)
def test_balance_never_negative_and_non_increasing_without_draws(seed):
    rng = random.Random(seed)
    sch = build_schedule(loan_input(_random_terms(rng), round_cents=bool(seed % 2)))
    prev = sch.opening_balance
    for row in sch.periods:
        assert row.end_balance >= -1e-9
        assert row.end_balance <= row.begin_balance + 1e-9
        assert row.begin_balance == pytest.approx(prev, abs=1e-6)
        prev = row.end_balance


@pytest.mark.parametrize("seed", SEEDS)
def test_principal_plus_balloon_equals_opening_balance(seed):
    rng = random.Random(seed)
    sch = build_schedule(loan_input(_random_terms(rng), round_cents=bool(seed % 2)))
    total = sum(r.principal + r.balloon for r in sch.periods)
    assert total == pytest.approx(sch.opening_balance, abs=1e-6)


@pytest.mark.parametrize("seed", SEEDS)
def test_payment_equals_interest_plus_principal_plus_balloon(seed):
    rng = random.Random(seed)
    sch = build_schedule(loan_input(_random_terms(rng), round_cents=bool(seed % 2)))
    for r in sch.periods:
        assert r.payment == pytest.approx(r.interest + r.principal + r.balloon, abs=1e-9)
        assert r.end_balance == pytest.approx(r.begin_balance - r.principal - r.balloon, abs=1e-6)


@pytest.mark.parametrize("seed", SEEDS)
def test_io_interest_is_linear_in_the_rate(seed):
    rng = random.Random(1000 + seed)
    rate = round(rng.uniform(0.02, 0.07), 4)
    base = dict(amort_type=S(AmortType.INTEREST_ONLY, "enum"), amort_months=None, payment_sizing=None,
                maturity_date=S(date(2031, 1, 1), "date"), day_count=S(DayCount.ACTUAL_360, "enum"))
    one = build_schedule(loan_input(fixed_terms(note_rate=S(rate, "rate"), **base)))
    two = build_schedule(loan_input(fixed_terms(note_rate=S(2 * rate, "rate"), **base)))
    assert two.total_interest == pytest.approx(2 * one.total_interest, rel=1e-12)


@pytest.mark.parametrize("seed", SEEDS)
def test_thirty_360_fully_amortizing_balance_is_zero_at_maturity_within_a_cent(seed):
    rng = random.Random(2000 + seed)
    rate = round(rng.uniform(0.02, 0.09), 4)
    t = fixed_terms(note_rate=S(rate, "rate"), maturity_date=S(date(2056, 1, 1), "date"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert abs(sch.balloon) < 0.01


@pytest.mark.parametrize("seed", range(10))
def test_actual_360_total_interest_is_at_least_the_thirty_360_figure(seed):
    rng = random.Random(3000 + seed)
    rate = round(rng.uniform(0.03, 0.08), 4)
    thirty = build_schedule(loan_input(fixed_terms(note_rate=S(rate, "rate")), round_cents=False))
    act = build_schedule(loan_input(fixed_terms(note_rate=S(rate, "rate"), day_count=S(DayCount.ACTUAL_360, "enum")),
                                    round_cents=False))
    assert act.total_interest >= thirty.total_interest - 1e-6


def test_stated_sizing_never_sizes_a_payment():
    t = fixed_terms(payment_sizing=S(PaymentSizing.STATED, "enum"), stated_payment=S(5000.0, "usd"))
    sch = build_schedule(loan_input(t, round_cents=False))
    assert all(r.payment == pytest.approx(5000.0) or r.kind == "final" for r in sch.periods)
