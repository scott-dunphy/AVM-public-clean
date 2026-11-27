"""Term builders for the loan calculator tests (no calculator code here)."""

from __future__ import annotations

from datetime import date

from avm.contracts.enums import AmortType, DayCount, PaymentSizing, RateType
from avm.contracts.loan import LoanInput, LoanSettings, LoanTerms
from avm.contracts.provenance import Sourced, default_prov


def S(value, unit: str = "x"):
    """A sourced scalar with a default provenance (the tests do not care where a value came from)."""
    return Sourced(value=value, unit=unit, prov=default_prov("test"))


def fixed_terms(**overrides) -> LoanTerms:
    """A 6.00% fixed, level-payment, 360-month loan funded 1 Jan 2026, first payment 1 Feb 2026, maturity 1 Jan 2056,
    balance as of funding.  Override any field by name (values are plain, the helper wraps them)."""
    base = dict(
        loan_id="L1",
        original_balance=S(1_000_000.0, "usd"),
        current_balance=S(1_000_000.0, "usd"),
        balance_date=S(date(2026, 1, 1), "date"),
        funding_date=S(date(2026, 1, 1), "date"),
        first_payment_date=S(date(2026, 2, 1), "date"),
        maturity_date=S(date(2056, 1, 1), "date"),
        payment_months=S(1, "months"),
        rate_type=S(RateType.FIXED, "enum"),
        note_rate=S(0.06, "rate"),
        day_count=S(DayCount.THIRTY_360, "enum"),
        amort_type=S(AmortType.LEVEL_PAYMENT, "enum"),
        amort_months=S(360, "months"),
        payment_sizing=S(PaymentSizing.THIRTY_360, "enum"),
    )
    base.update(overrides)
    return LoanTerms(**base)


def loan_input(terms: LoanTerms, *, round_cents: bool = False, analysis_start: date = date(2026, 1, 1)) -> LoanInput:
    return LoanInput(loan_id=terms.loan_id, as_of=date(2026, 1, 1), analysis_start=analysis_start, terms=terms,
                     settings=LoanSettings(round_payment_cents=round_cents))
