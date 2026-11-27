"""Loan terms, loan input, forecast loan schedule and debt result (docs/LOAN_SCHEDULE_PLAN.md section 2).

Loan terms are a separate contract from ``EngineInput``: a terms edit must not change ``EngineInput.input_hash``
(and so must not void a valuation sign-off).  The hashed unit is ``LoanInput``; its ``loan_input_hash`` is the
sha256 of its canonical JSON with every ``prov`` key removed (values and units only), so re-uploading a template
changes the hash only for loans whose values changed (plan 2.3).

Every scalar is ``Sourced[T] | None``; a defaulted scalar carries ``default_prov``.  Child rows carry one optional
``prov`` each.  The coverage, refinance and rating slots of ``DebtResult`` are reserved (plan section 7): typed
``None`` until P6 defines them.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import Field

from avm.contracts.base import Contract, additive_field, canonical_json, sha256_hex
from avm.contracts.enums import (
    AmortType,
    BusinessDayRule,
    CashManagement,
    CovenantConsequence,
    CovenantMetric,
    CovenantPurpose,
    DayCount,
    DebtServiceBasis,
    DebtStatus,
    DrawPurpose,
    DrawStatus,
    FloatingAmortBasis,
    Frequency,
    IncomeBasis,
    Lockbox,
    PaymentSizing,
    PrepayType,
    RateIndex,
    RateType,
    Recourse,
    ReserveKind,
    SweepApplication,
)
from avm.contracts.flags import ValidationFlag
from avm.contracts.provenance import Provenance, Sourced

PROV_KEY = "prov"
"""The provenance key. ``loan_input_hash`` drops every occurrence (plan 2.3)."""

SDate = Sourced[date] | None
SFloat = Sourced[float] | None
SInt = Sourced[int] | None
SBool = Sourced[bool] | None
SStr = Sourced[str] | None


# ---------------------------------------------------------------- child rows (one provenance each)


class RateStep(Contract):
    """A rate or spread step: from ``effective`` the coupon (``kind=rate``) or the spread (``kind=spread``) is ``value``."""

    effective: date
    kind: Literal["rate", "spread"]
    value: float
    prov: Provenance | None = None


class PrincipalRow(Contract):
    """One row of an explicit principal table; the table gives principal, payment or balance (one kind per loan)."""

    due_date: date
    principal: float | None = None
    payment: float | None = None
    balance: float | None = None
    prov: Provenance | None = None


class ExtensionOption(Contract):
    """An extension option. ``exercised`` moves the base maturity to ``new_maturity_date`` (or ``months`` later)."""

    seq: int
    months: int | None = None
    new_maturity_date: date | None = None
    fee_pct: float | None = None
    notice_days: int | None = None
    min_dscr: float | None = None
    min_debt_yield: float | None = None
    max_ltv: float | None = None
    spread_step: float | None = None
    cap_required: bool | None = None
    exercised: bool = False
    conditions_text: str | None = None
    prov: Provenance | None = None


class PrepayPeriod(Contract):
    """One prepayment period (step-down penalties are consecutive ``fixed_pct`` rows)."""

    seq: int
    start_date: date
    end_date: date
    type: PrepayType
    pct: float | None = None
    ym_index: str | None = None
    ym_spread: float | None = None
    ym_min_pct: float | None = None
    note: str | None = None
    prov: Provenance | None = None


class Draw(Contract):
    """A future-funding draw. ``scheduled`` draws enter the balance once modelled (P5); ``conditional`` do not."""

    date: date
    amount: float
    purpose: DrawPurpose
    status: DrawStatus
    conditions_text: str | None = None
    prov: Provenance | None = None


class Reserve(Contract):
    """A reserve or holdback. Never part of the loan schedule; cash-flow effects are P6."""

    kind: ReserveKind
    initial_deposit: float | None = None
    monthly_deposit: float | None = None
    cap: float | None = None
    current_balance: float | None = None
    balance_date: date | None = None
    release_metric: CovenantMetric | None = None
    release_threshold: float | None = None
    release_conditions_text: str | None = None
    prov: Provenance | None = None


class Covenant(Contract):
    """A covenant or cash-management trigger. Tested in P6 only."""

    purpose: CovenantPurpose
    metric: CovenantMetric
    test: Literal["min", "max"]
    threshold: float
    test_frequency: str | None = None
    income_basis: IncomeBasis | None = None
    debt_service_basis: DebtServiceBasis | None = None
    consequence: CovenantConsequence | None = None
    cure_text: str | None = None
    prov: Provenance | None = None


class HedgeCap(Contract):
    """An interest-rate cap held by the borrower (data only; it never changes the loan's contractual rate)."""

    strike: float
    notional: float
    start: date | None = None
    expiry: date
    index: RateIndex | None = None
    provider: str | None = None
    prov: Provenance | None = None


# ---------------------------------------------------------------- loan terms


class LoanTerms(Contract):
    """Every term of one loan, merged from the layers of plan section 4 (precedence: override, template, defaults;
    MetIQ reads no loan documents).  All groups are stored from P1 even where a calculation does not use them yet (plan 2.2)."""

    loan_id: str
    # identity
    lender: SStr = None
    note_date: SDate = None
    multiple_notes: SBool = None
    notes: SStr = None
    # balance
    original_balance: SFloat = None
    current_balance: SFloat = None
    balance_date: SDate = None
    funding_date: SDate = None
    # dates
    first_payment_date: SDate = None
    maturity_date: SDate = None
    payment_day: SInt = None
    payment_months: SInt = None
    business_day_rule: Sourced[BusinessDayRule] | None = None
    interest_paid_at_closing: SBool = None
    # rate
    rate_type: Sourced[RateType] | None = None
    note_rate: SFloat = None
    day_count: Sourced[DayCount] | None = None
    rate_steps: tuple[RateStep, ...] = ()
    default_rate: SFloat = None
    # floating
    index: Sourced[RateIndex] | None = None
    spread: SFloat = None
    index_floor: SFloat = None
    all_in_floor: SFloat = None
    rate_cap: SFloat = None
    reset_months: SInt = None
    lookback_days: SInt = None
    current_index_rate: SFloat = None
    current_all_in_rate: SFloat = None
    # amortization
    amort_type: Sourced[AmortType] | None = None
    io_months: SInt = None
    io_end_date: SDate = None
    amort_months: SInt = None
    payment_sizing: Sourced[PaymentSizing] | None = None
    stated_payment: SFloat = None
    floating_amort_basis: Sourced[FloatingAmortBasis] | None = None
    assumed_amort_rate: SFloat = None
    fixed_principal_amount: SFloat = None
    principal_table: tuple[PrincipalRow, ...] = ()
    recast_on_step: SBool = None
    # extensions
    extensions: tuple[ExtensionOption, ...] = ()
    # prepayment
    prepay: tuple[PrepayPeriod, ...] = ()
    exit_fee_pct: SFloat = None
    prepay_notice_days: SInt = None
    partial_prepay_allowed: SBool = None
    # future funding
    future_funding: tuple[Draw, ...] = ()
    total_commitment: SFloat = None
    unfunded_fee_pct: SFloat = None
    # reserves and holdbacks
    reserves: tuple[Reserve, ...] = ()
    # covenants and cash management
    covenants: tuple[Covenant, ...] = ()
    lockbox: Sourced[Lockbox] | None = None
    cash_management: Sourced[CashManagement] | None = None
    sweep_application: Sourced[SweepApplication] | None = None
    # hedges
    hedge_caps: tuple[HedgeCap, ...] = ()
    # recourse
    recourse: Sourced[Recourse] | None = None
    guarantor: SStr = None
    guaranty_text: SStr = None
    carve_outs: SBool = None


class LoanSource(Contract):
    """A file that contributed terms (the loan-terms template)."""

    file: str
    sha256: str
    role: str


class TermConflict(Contract):
    """A field where a lower-ranked source differs from the value used (plan 4; never used, raises V-LN-08)."""

    field: str
    used_source: str
    other_source: str
    used_value: str
    other_value: str


class LoanTermsFile(Contract):
    """``batches/{label}/loan_terms/{loan_id}.yaml``: the per-loan layers that are not the template (plan 2.2)."""

    format: Literal["avm.loan_terms.v1"] = "avm.loan_terms.v1"
    loan_id: str
    as_of: date
    overrides: LoanTerms | None = None
    sources: tuple[LoanSource, ...] = ()
    conflicts: tuple[TermConflict, ...] = ()


# ---------------------------------------------------------------- hashed loan input


class RatePoint(Contract):
    """One row of a discount-factor curve: ``DF(date)`` (Actual/360 continuous spot, plan 4.5).  Forward rates are
    computed from these in the engine; the file's own forward column is not used."""

    date: date
    df: float


class RateCurve(Contract):
    """A dated SOFR discount-factor curve, embedded (trimmed) in the ``LoanInput`` of each floating loan (plan 4.5)."""

    curve: str  # the snapshot family, e.g. "sofr"
    curve_date: date
    source: str
    fetched_at: datetime | None = None
    file_sha256: str | None = None
    points: tuple[RatePoint, ...] = ()


class LoanSettings(Contract):
    """``Config.loan``: loan-calculation settings (defaults keep ``config_hash`` unchanged, plan 4 and 2.3)."""

    default_day_count_fixed: DayCount = DayCount.THIRTY_360
    default_day_count_floating: DayCount = DayCount.ACTUAL_360
    default_payment_day: int = 1
    round_payment_cents: bool = True
    attribution: Literal["accrual_end"] = "accrual_end"
    curve_max_age_days: int = 45
    extrapolation: Literal["flat"] = "flat"
    prime_proxy_spread: float | None = None
    max_rows: int = 600


class LoanInput(Contract):
    """The hashed input of one loan's schedule: merged terms, the curve for floating loans, settings."""

    loan_id: str
    as_of: date
    analysis_start: date
    terms: LoanTerms
    curve: RateCurve | None = None
    settings: LoanSettings = Field(default_factory=LoanSettings)


def without_provenance(obj: Any) -> Any:
    """``obj`` (plain JSON data) with every ``prov`` key removed, at any depth."""
    if isinstance(obj, dict):
        return {k: without_provenance(v) for k, v in obj.items() if k != PROV_KEY}
    if isinstance(obj, list):
        return [without_provenance(v) for v in obj]
    return obj


def loan_input_hash(inp: LoanInput) -> str:
    """sha256 of the canonical JSON of ``inp`` with provenance removed (values and units only, plan 2.3)."""
    return sha256_hex(canonical_json(without_provenance(inp.model_dump(mode="json"))))


# ---------------------------------------------------------------- results


class LoanPeriod(Contract):
    """One row of the forecast schedule (plan 2.3)."""

    k: int
    accrual_start: date
    accrual_end: date
    due_date: date
    days: int
    year_frac: float
    index_rate: float | None = None
    rate: float
    begin_balance: float
    interest: float
    principal: float
    balloon: float
    draw: float
    payment: float
    end_balance: float
    kind: Literal["io", "pi", "fixed_principal", "table", "final"]
    rate_source: Literal["note", "step", "curve", "proxy", "flat", "given"]
    fee: float | None = additive_field(default=None)
    """An extension fee paid on this row (fully extended schedule, P5): a cash flow outside ``payment``."""


class LoanSchedule(Contract):
    """The forecast schedule of one loan (plan 2.3)."""

    periods: tuple[LoanPeriod, ...] = ()
    payment_amount: float | None = None
    balloon: float = 0.0
    maturity_date: date
    total_interest: float = 0.0
    total_principal: float = 0.0
    opening_balance: float
    opening_date: date
    contractual_balance_at_opening: float | None = None
    spread_base: float | None = None
    """Floating loans: the spread the workbook starts from (the Prime proxy spread when the index is Prime; the loan
    spread otherwise; 0 for an all-in proxy).  Informational; the rows are the result."""
    curve_notes: tuple[str, ...] = ()
    """Floating loans: facts the rules layer reports as V-LN-10 (``proxy:<index>``, ``window_moved``,
    ``extrapolated``, ``rate_step_ignored``).  Not hashed; the schedule is recomputed from the input."""


class DebtByPeriod(Contract):
    """Debt cash flow of one DCF grid period ``t`` (the loan rows attributed to it, plan 3.5)."""

    t: int
    debt_service: float
    interest: float
    principal: float
    balloon: float
    end_balance: float


class DebtAligned(Contract):
    """The schedule aligned to the effective DCF grid (plan 3.5)."""

    frequency: Frequency
    hold_years: int
    analysis_start: date
    pre_grid: DebtByPeriod | None = None
    periods: tuple[DebtByPeriod, ...] = ()
    balance_at_horizon: float | None = None
    matures_in_period: int | None = None


class PrepayQuote(Contract):
    """Cost to prepay the loan on one date (P5, engine ``prepay.prepay_cost``).  ``status``: ``ok``, ``locked_out``,
    ``not_computed`` (yield maintenance, defeasance, other), ``no_period`` (no prepayment period on the date) or
    ``no_balance`` (on or after maturity).  Premium and total are ``None`` when they are not computed."""

    on: date
    status: str
    balance: float | None = None
    period_type: str | None = None
    premium_pct: float | None = None
    premium: float | None = None
    exit_fee: float | None = None
    total: float | None = None
    note: str | None = None


class DebtResult(Contract):
    """``EngineResult.debt``: the loan's schedule and its status.  A debt status is never a valuation status: every
    loan rule is WARN at most (plan 0).  ``coverage``, ``refinance`` and ``rating`` are reserved (plan section 7)."""

    status: DebtStatus
    loan_input_hash: str | None = None
    inputs: LoanInput | None = None
    schedule: LoanSchedule | None = None
    aligned: DebtAligned | None = None
    flags: tuple[ValidationFlag, ...] = ()
    extended_schedule: LoanSchedule | None = additive_field(default=None)
    prepay: tuple[PrepayQuote, ...] = additive_field(default_factory=tuple)
    """Prepayment cost at each anniversary of funding before maturity (P5)."""
    """The fully extended scenario (P5): every extension option taken, fees and spread steps applied.  ``schedule``
    stays the base case (current or exercised maturity)."""
    notes: tuple[str, ...] = additive_field(default_factory=tuple)
    """Why part of the result is not built, e.g. ``extended scenario not built: ...`` when an extension option has no
    months or date (review 2026-11-25).  Reported by V-LN-14 (warn); the base schedule stands."""
    coverage: None = additive_field(default=None)
    refinance: None = additive_field(default=None)
    rating: None = additive_field(default=None)


__all__ = [
    "Covenant",
    "Draw",
    "DebtAligned",
    "DebtByPeriod",
    "DebtResult",
    "ExtensionOption",
    "HedgeCap",
    "LoanInput",
    "LoanPeriod",
    "LoanSchedule",
    "LoanSettings",
    "LoanSource",
    "LoanTerms",
    "LoanTermsFile",
    "PrepayPeriod",
    "PrincipalRow",
    "RateCurve",
    "RatePoint",
    "RateStep",
    "Reserve",
    "TermConflict",
    "loan_input_hash",
    "without_provenance",
]
