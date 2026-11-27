"""Merge of the loan-terms layers, defaults and ``LoanInput`` assembly (docs/LOAN_SCHEDULE_PLAN.md 4).

Precedence per field: page edit (override), upload template, defaults.  MetIQ reads no loan documents.  A scalar takes the first
layer that has it; a child group (a tuple) takes the first layer that has any row.  A lower-ranked value that differs
from the one used is recorded as a ``TermConflict`` (never used, V-LN-08).  Defaults are applied last, each recorded
with its name so V-LN-03 can list them.  Pure data handling: no model call, no file access.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from typing import Any

from avm.contracts.enums import AmortType, BusinessDayRule, FloatingAmortBasis, PaymentSizing, RateType
from avm.contracts.loan import LoanInput, LoanSettings, LoanTerms, TermConflict
from avm.contracts.periods import add_months, analysis_start_for
from avm.contracts.provenance import Sourced, default_prov
from avm.ingest.loan_template import field_unit

SCALAR_FIELDS = tuple(f for f in LoanTerms.model_fields if f not in ("loan_id", "rate_steps", "principal_table",
                                                                     "extensions", "prepay", "future_funding",
                                                                     "reserves", "covenants", "hedge_caps"))
CHILD_FIELDS = ("rate_steps", "principal_table", "extensions", "prepay", "future_funding", "reserves", "covenants",
                "hedge_caps")


@dataclass(frozen=True)
class Layer:
    name: str
    terms: LoanTerms | None


def _scalar_value(v: Any) -> Any:
    return v.value if isinstance(v, Sourced) else v


def merge(loan_id: str, layers: list[Layer]) -> tuple[LoanTerms, tuple[TermConflict, ...]]:
    """Merged terms of ``loan_id`` from ``layers`` (highest precedence first) and the conflicts among them."""
    present = [layer for layer in layers if layer.terms is not None]
    kw: dict[str, Any] = {"loan_id": loan_id}
    conflicts: list[TermConflict] = []
    for f in SCALAR_FIELDS:
        chosen: tuple[str, Any] | None = None
        for layer in present:
            v = getattr(layer.terms, f)
            if v is None:
                continue
            if chosen is None:
                chosen = (layer.name, v)
            elif _scalar_value(v) != _scalar_value(chosen[1]):
                conflicts.append(TermConflict(field=f, used_source=chosen[0], other_source=layer.name,
                                              used_value=str(_scalar_value(chosen[1])),
                                              other_value=str(_scalar_value(v))))
        if chosen is not None:
            kw[f] = chosen[1]
    for f in CHILD_FIELDS:
        for layer in present:
            items = getattr(layer.terms, f)
            if items:
                kw[f] = items
                break
    return LoanTerms(**kw), tuple(conflicts)


def _first_payment(funding: date, payment_day: int) -> date:
    """The first ``payment_day`` on or after the funding date, moved on by a month when it is not after funding."""
    last = monthrange(funding.year, funding.month)[1]
    cand = date(funding.year, funding.month, min(payment_day, last))
    if cand <= funding:
        cand = add_months(cand, 1)
    return cand


def apply_defaults(terms: LoanTerms, as_of: date, settings: LoanSettings) -> tuple[LoanTerms, tuple[str, ...]]:
    """Fill the blank fields the calculation needs (plan 4.4); returns the terms and the names filled.

    The current balance is never filled here: when it is blank the schedule rolls the original balance forward from
    origination (the engine does that), which is recorded by ``V-LN-03`` as well.
    """
    filled: list[str] = []
    upd: dict[str, Any] = {}

    def fill(name: str, value: Any, note: str) -> None:
        upd[name] = Sourced(value=value, unit=_unit(name), prov=default_prov(note))
        filled.append(name)

    floating = terms.rate_type is not None and terms.rate_type.value is RateType.FLOATING
    if terms.rate_type is None:
        fill("rate_type", RateType.FIXED, "rate type defaulted to fixed")
    if terms.day_count is None:
        fill("day_count", settings.default_day_count_floating if floating else settings.default_day_count_fixed,
             "day count defaulted by rate type (plan 4.4)")
    if terms.payment_months is None:
        fill("payment_months", 1, "monthly payments")
    if terms.payment_day is None:
        fill("payment_day", settings.default_payment_day, "payment day defaulted")
    if terms.balance_date is None:
        fill("balance_date", as_of, "balance date defaulted to the as-of date")
    if terms.business_day_rule is None:
        fill("business_day_rule", BusinessDayRule.NONE, "no business-day adjustment modelled")
    if terms.interest_paid_at_closing is None:
        fill("interest_paid_at_closing", False, "interest not settled at closing")
    if terms.multiple_notes is None:
        fill("multiple_notes", False, "single note")
    if terms.amort_type is None:
        at = AmortType.LEVEL_PAYMENT if terms.amort_months is not None else AmortType.INTEREST_ONLY
        fill("amort_type", at, "amortization defaulted from amortization months")
    at_now = (upd.get("amort_type") or terms.amort_type).value
    if at_now is not AmortType.INTEREST_ONLY and terms.payment_sizing is None:
        stated = terms.stated_payment is not None
        fill("payment_sizing", PaymentSizing.STATED if stated else PaymentSizing.THIRTY_360,
             "payment sizing defaulted (30/360, or stated when a payment is given)")
    if terms.first_payment_date is None and terms.funding_date is not None:
        pday = terms.payment_day.value if terms.payment_day is not None else settings.default_payment_day
        fill("first_payment_date", _first_payment(terms.funding_date.value, pday),
             "first payment on the payment day after funding")
    if terms.recast_on_step is None:
        fill("recast_on_step", True, "recast on rate steps (plan 3.3)")
    if floating:
        if terms.reset_months is None:
            fill("reset_months", 1, "monthly reset")
        if terms.lookback_days is None:
            fill("lookback_days", 0, "no lookback")
        if terms.floating_amort_basis is None and at_now is not AmortType.INTEREST_ONLY:
            fill("floating_amort_basis", FloatingAmortBasis.FIXED_AT_ASSUMED_RATE, "fixed at the initial rate (plan 3.4)")
    return terms.model_copy(update=upd), tuple(filled)


def _unit(name: str) -> str:
    """The unit of a defaulted scalar: the template's unit for that field (one table, so hashes agree)."""
    return field_unit(name)


def build_loan_input(terms: LoanTerms, as_of: date, settings: LoanSettings) -> LoanInput:
    """The hashed ``LoanInput`` of ``terms``: analysis start from the as-of date, the same rule as the engine input."""
    return LoanInput(loan_id=terms.loan_id, as_of=as_of, analysis_start=analysis_start_for(as_of), terms=terms,
                     curve=None, settings=settings)


def missing_required(terms: LoanTerms) -> tuple[str, ...]:
    """Names of the terms a schedule needs that are still blank after defaults (a V-LN-02 list, plan 4.4)."""
    miss: list[str] = []
    if terms.maturity_date is None:
        miss.append("maturity_date")
    if terms.first_payment_date is None:
        miss.append("first_payment_date")
    if terms.current_balance is None and terms.original_balance is None:
        miss.append("current_balance or original_balance")
    if terms.rate_type is None or (terms.rate_type.value is RateType.FIXED and terms.note_rate is None):
        miss.append("note_rate")
    return tuple(miss)


__all__ = ["CHILD_FIELDS", "Layer", "SCALAR_FIELDS", "apply_defaults", "build_loan_input", "merge", "missing_required"]
