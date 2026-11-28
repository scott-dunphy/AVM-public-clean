"""``EngineInput`` and its children (C.9).

``EngineInput`` is everything the pure engine needs.  It is frozen, hashable
and JSON round-trippable.  ``input_hash`` is *derived* (SHA-256 of the
canonical JSON of every other field), so ``model_copy(update=...)`` can never
leave a stale hash; a JSON document carrying an ``input_hash`` that does not
match its content is rejected on load.

Units: rates are decimal fractions per year, money is USD, rents are annual
unless the name ends ``_monthly``.  "Quantity" is the module's
``quantity_unit``: SF or units (data centers run on SF; the ``kw`` enum value
is kept but the data-center module rejects kW cohorts).
"""

from __future__ import annotations

from datetime import date
from datetime import date as Date  # alias for fields literally named `date`
from typing import Any, Literal, NamedTuple

from pydantic import Field, computed_field, field_validator, model_validator
from avm.contracts.checks import Digits5, LoanId, Quarter, SnakeCode

from avm.contracts.base import Contract, additive_field, canonical_json, sha256_hex
from avm.contracts.config import ConfidenceDeduction, Settings
from avm.contracts.enums import (
    Approach,
    BasePeriodSource,
    CbsaVintage,
    CohortBucket,
    GeoLevel,
    GrowthKey,
    LineCode,
    MarketRentSource,
    NoiBasis,
    PeriodType,
    PropertyType,
    QuantityUnit,
    RecoverySource,
    RecoveryStructure,
)
from avm.contracts.files import OverrideEntry, RentRollRow
from avm.contracts.flags import ValidationFlag
from avm.contracts.library import ResolvedAssumption
from avm.contracts.provenance import Provenance, Sourced

SF = Sourced[float]
Bucket = int | Literal["BEYOND", "MTM", "VACANT"]
"""Cohort expiry bucket: analysis year 1..hold + 2 (``Grid.bucket_horizon_months``), or BEYOND / MTM / VACANT (B.2)."""


# ---------------------------------------------------------------- property and settings


class PropertyFacts(Contract):
    """Property facts from ``property.yaml`` (C.3), with CBSA resolved.

    ``nra_sf`` excludes anchor-owned area for malls (``anchor_owned_sf`` is
    information only).  ``quality_score`` is 3.0 when absent (V-IN-05).
    """

    property_name: str
    address: str | None = None
    city: str | None = None
    state: str | None = None
    zip: str | None = None
    cbsa_code: Digits5 | None = None
    property_type: PropertyType
    subtype: str | None = None
    quality_score: float = Field(default=3.0, ge=1.0, le=5.0)
    nra_sf: float | None = Field(default=None, gt=0)
    """``None`` only for a hotel whose square footage is unknown (2026-11-27); every other type has it."""
    unit_count: int | None = Field(default=None, ge=1)
    critical_kw: float | None = Field(default=None, gt=0)
    anchor_owned_sf: float = Field(default=0.0, ge=0)
    year_built: int | None = None
    year_renovated: int | None = None
    fiscal_year_end_month: int = Field(default=12, ge=1, le=12)


# ---------------------------------------------------------------- revenue inputs


class RentStep(Contract):
    """One step of a printed rent schedule (2026-11-23, user: "if we have the rent schedule from the rent roll ...
    we should use those"): from ``start_month`` (months from ``analysis_start``) the cohort's contract rent is
    ``annual_rent`` ($/yr, the cohort's whole area) until the next step; the last step escalates at the in-place rate
    every 12 months from its start."""

    start_month: float = Field(ge=0)
    annual_rent: float = Field(ge=0)
    start: date | None = None
    """The step's date (the lease start or as-of for the step in force then); ``start_month`` is computed from it."""


class Cohort(Contract):
    """Leased-kernel cohort ``c`` = (unit_type, expiry bucket) (B.2).

    * ``area``: ``A_c`` in the cohort's ``quantity_unit`` (SF for every leased
      type, data center included).
    * ``annual_rent``: ``R_c``, annual contract rent at as-of (0 for VACANT).
    * ``months_to_expiry``: ``x_c``, area-weighted mean months from
      ``analysis_start`` to lease end (``periods.expiry_months``).  For MTM it
      is the MTM term (default 6).  For BEYOND it is the actual (finite)
      expiry, past the set hold plus two years; the engine treats every BEYOND
      cohort as never rolling (``x_0 = +inf``).  ``None`` only for VACANT.
    * ``renewal_prob``: suite override, ``None`` = library.
    * ``escalation_pct``: rent-roll override of ``g_ip``.
    * ``free_rent_remaining``: remaining free-rent *months* at as-of, deducted from year 1.
    * A suite carrying any of these three is a cohort of its own (``"...|l:{suite}"``, or its scheduled cohort), so
      each override is that one lease's (2026-11-24, user: "lease by lease").
    * ``cohort_id``: ``"{unit_type}|{bucket}"`` (plus ``"|kw"``/``"|sf"`` when
      a type has two quantity groups).
    """

    cohort_id: str
    unit_type: str
    bucket: Bucket
    quantity_unit: QuantityUnit = QuantityUnit.SF
    area: float = Field(ge=0)
    annual_rent: float = Field(ge=0)
    months_to_expiry: float | None = Field(default=None, ge=0)
    renewal_prob: float | None = Field(default=None, ge=0, le=1)
    escalation_pct: float | None = None
    free_rent_remaining: float = Field(default=0.0, ge=0)
    suite_ids: tuple[str, ...] = ()
    start_months: float | None = additive_field(None)
    """Leases signed but not started at as-of (2026-11-23, user: "it is vacant until the lease starts"): area-weighted
    months from ``analysis_start`` to the lease start.  The space is vacant until then (turnover vacancy at market
    rent), then leased at ``annual_rent`` (market rent at the start when the roll prints none).  Not in-place: no
    in-place rent or occupancy, not in the direct cap.  ``None`` for every lease already running."""
    rent_steps: tuple[RentStep, ...] = additive_field(default=())
    """The suite's printed rent schedule (one suite per scheduled cohort, ``"...|s:{suite}"``): replaces
    ``annual_rent`` x in-place escalation for the lease (gen 0) from its start; empty for every unscheduled cohort.
    The first step is in force at the cohort's start (as-of, or ``start_months``)."""
    leasing_profile: str | None = additive_field(None)
    """The appraisal MLA profile this cohort's leasing terms come from (``Assumptions.leasing_profiles`` key, no
    ``lp:`` prefix); ``None`` = the unit type's library terms.  Set only with ``leasing_terms_from_appraisal`` on, so
    cohort ids and input hashes are unchanged while it is off.  Cohort ids of profiled cohorts carry ``|m:{profile}``."""

    @field_validator("bucket")
    @classmethod
    def _bucket_positive(cls, v: Bucket) -> Bucket:
        if isinstance(v, int) and v < 1:
            raise ValueError("year bucket must be >= 1")
        return v

    @model_validator(mode="after")
    def _expiry_matches_bucket(self) -> "Cohort":
        if self.bucket == CohortBucket.VACANT.value:
            if self.annual_rent != 0.0:
                raise ValueError("VACANT cohort must have annual_rent 0")
        elif self.months_to_expiry is None:
            raise ValueError("occupied cohort needs months_to_expiry")
        return self


class UnitTypeRow(Contract):
    """Unit-kernel row ``u`` (B.9): multifamily unit types, storage unit types,
    seniors care levels.  Rents are $/unit/month; ``market_monthly`` is the
    resolved market/street rent (C.8 precedence)."""

    unit_type: str
    units: int = Field(ge=0)
    occupied: int = Field(ge=0)
    in_place_monthly: float = Field(ge=0)
    market_monthly: float = Field(ge=0)
    sf_per_unit: float = Field(ge=0)
    market_source: MarketRentSource | None = additive_field(None)
    """Where ``market_monthly`` came from (plan P1, 2026-11-25): written on multifamily rows only, so self storage and
    seniors input hashes do not change."""
    market_note: str | None = additive_field(None)
    """One line for the workbook: e.g. "rent roll dated 2026-09-30, 60 of 60 units"."""
    occupancy_rate: float | None = additive_field(None, ge=0, le=1)
    """The row's occupancy when it is not a whole number of units (2026-11-27): a hotel's room-night occupancy, so
    78.1% of 185 keys is carried as 78.1%, not as 144 rooms.  ``occupied`` is then the rounded count, for display."""

    @property
    def occupied_units(self) -> float:
        """Occupied units the row is valued on: ``units x occupancy_rate`` when the rate is given, else ``occupied``."""
        return self.units * self.occupancy_rate if self.occupancy_rate is not None else float(self.occupied)

    @model_validator(mode="after")
    def _occupied_le_units(self) -> "UnitTypeRow":
        if self.occupied > self.units:
            raise ValueError("occupied > units")
        return self


class SuiteRow(RentRollRow):
    """Standardized rent-roll row echoed for the RentRoll tab (F), with derived fields."""

    annual_rent: float = 0.0
    months_to_expiry: float | None = None
    bucket: Bucket | None = None
    cohort_id: str | None = None
    prov: Provenance | None = None
    start_months: float | None = additive_field(None)
    """Months from ``analysis_start`` to the lease start, for a lease that starts after as-of (``Cohort.start_months``)."""


class TenantTerms(Contract):
    """One tenant's recovery terms, its suites pooled (2026-11-23, user: "build recoveries individually by tenant (not
    by suite but tenant)").  Built in ingest from the rent roll; the engine projects each tenant's recoveries on its
    cohorts' in-place clock (``avm.engine.tenant_recoveries``).

    * ``cohort_areas``: area (SF) of the tenant's suites in each cohort, by ``cohort_id``;
    * ``structure``: the lease's recovery structure as the rent roll gives it (MetIQ), ``None`` = the building's;
    * ``base_year`` / ``expense_stop_psf`` / ``pro_rata_share`` / ``billed_recoveries``: as printed (``None`` when not):
      the stop of a base-year lease, the tenant's share of the building, recovery charges billed (annual $).
    """

    tenant: str
    suite_ids: tuple[str, ...]
    area: float = Field(ge=0)
    """SF, every leased type (a data center too, whatever its rent basis)."""
    cohort_areas: dict[str, float]
    structure: RecoveryStructure | None = None
    base_year: int | None = None
    expense_stop_psf: float | None = Field(default=None, ge=0)
    pro_rata_share: float | None = Field(default=None, ge=0, le=1)
    billed_recoveries: float | None = None
    starts_later: bool = additive_field(False)
    """The tenant's suites here are a lease not started at as-of (``Cohort.start_months``): its recoveries start with
    the lease, and it is left out of the calibration to the statement (not billed yet, not in today's occupancy)."""
    recovery_steps: tuple[RentStep, ...] = additive_field(default=())
    """The tenant's printed recovery schedule (2026-11-23): its fixed recovery charges, annual $ for the tenant from
    each step (summed over its suites and charge codes), the last held to the lease expiry.  Replaces the computed
    recoveries for its leases; not calibrated (its bill is taken out of the calibration target)."""


# ---------------------------------------------------------------- assumptions


class GrowthSchedule(Contract):
    """Annual growth rates for analysis years 1..n; the last value is held (B.1).

    ``G(t) = prod_{k=2..y(t)} (1 + g_k)``: the year-1 rate ``g_1`` does not
    enter ``G`` (year 1 = 1.0) but is the rate used for B.4 restatement.
    """

    rates: tuple[Sourced[float], ...] = Field(min_length=1)

    def rate(self, year: int) -> float:
        """``g_year`` (1-based), holding the last value."""
        if year < 1:
            raise ValueError("year must be >= 1")
        return self.rates[min(year, len(self.rates)) - 1].value

    def values(self) -> tuple[float, ...]:
        """Plain float rates."""
        return tuple(r.value for r in self.rates)


class UnitTypeAssumptions(Contract):
    """Library leasing parameters for one leased unit type ``u`` (B.2).

    Money per quantity unit (SF; data centers too).  ``market_rent`` = ``MR_u``
    $/qty/yr at as-of: library rows in a monthly unit are multiplied by 12 by
    the library resolver (WP4), which then records ``Sourced.unit`` as the
    yearly unit.  A per-kW unit on a data-center rate is an input error.  ``lc_*`` are shares of term rent; ``ti_*`` $/qty; terms, downtime,
    free rent, lease-up and MTM in months.  ``None`` = not resolved (allowed
    only for fields the module does not list in ``required_fields``).
    """

    unit_type: str
    market_rent: SF | None = None  # always $/qty/YEAR; the resolver (WP4) converts monthly library units (x12)
    renewal_probability: SF | None = None
    downtime_months: SF | None = None
    term_new_months: SF | None = None
    term_renewal_months: SF | None = None
    ti_new: SF | None = None
    ti_renewal: SF | None = None
    lc_new: SF | None = None
    lc_renewal: SF | None = None
    free_rent_new_months: SF | None = None
    free_rent_renewal_months: SF | None = None
    renewal_rent_adjustment: SF | None = None
    in_place_escalation_pct: SF | None = None
    lease_escalation_pct: SF | None = None
    vacant_lease_up_months: SF | None = None
    mtm_term_months: SF | None = None


class MarketRentStep(Contract):
    """One period of the rent growth chain behind an indexed appraisal market rent (2026-11-25; the workbook shows each
    period as a live row).  ``kind`` is ``actual`` (an uploaded quarter, ``rate`` its quarterly growth) or ``extension``
    (a quarter past the series end, ``rate`` the library year-1 rate).  The period's factor is ``(1 + rate) ** fraction``
    with ``fraction = days_in_window / period_days``; ``period_days`` is the quarter's days, or 365.25 for an extension."""

    quarter: int
    """``yyyyq`` of the period."""
    kind: Literal["actual", "extension"]
    rate: float
    start: Date
    """First day of the period."""
    end_excl: Date
    """The day after the period's last day."""
    days_in_window: int
    period_days: float


class MarketRentBasis(Contract):
    """How an indexed appraisal market rent was built (plan 3.6, P3; additive).

    ``base_value`` is the appraisal's market rent in the unit the engine reads: annual per quantity unit for a leased
    type, monthly per unit for a unit kernel.  ``market_rent = base_value x growth_factor`` with no rounding of the
    product (the factor is rounded once, to six places).  Written only for a unit type whose market rent came from
    the indexed appraisal figure, so every other input hash is unchanged.
    """

    base_value: float
    base_unit: str
    base_date: date
    growth_to: date
    growth_factor: float
    """``round(G, 6)`` from ``avm.reference.rent_index.growth_factor``."""
    series_source: str
    cut: str
    """Human description of the series used, e.g. ``uploaded CBSA 16984``."""
    last_quarter: int | None = None
    extension_months: float = 0.0
    extension_rate: float | None = None
    locator: str | None = None
    raw_text: str | None = None
    mla_label: str | None = None
    property_type: str | None = additive_field(default=None)
    """Property type whose uploaded series was used (2026-11-25 workbook)."""
    rent_index_vintage: str | None = additive_field(default=None)
    """The rent growth index vintage the factor was read from (``2026Q4``)."""
    rent_index_level: str | None = additive_field(default=None)
    """The geography level of the series used (``cbsa``)."""
    rent_index_geo: str | None = additive_field(default=None)
    """The geography code of the series used (the CBSA code)."""
    steps: tuple[MarketRentStep, ...] = additive_field(default=())
    """The growth chain period by period: actual quarters, then extension quarters.  Empty when the figure is not grown
    (date of value after the analysis start: ``unadjusted_reason``)."""
    unadjusted_reason: str | None = additive_field(default=None)
    """Why the figure is used with factor 1 (the date of value is after the analysis start)."""


class BasisFlag(NamedTuple):
    """One V-IN-51..53 message about an indexed appraisal market rent (plan 3.9): the rule code, the unit type it is about
    (``""`` for a loan-level message), the message, and the document it points at (the appraisal extract, the MLA read or
    the rent index vintage; ``None`` when there is none)."""

    code: str
    unit: str
    message: str
    source_file: str | None = None


class LeasingProfileInfo(Contract):
    """Provenance of one appraisal leasing profile (``Assumptions.leasing_profile_info``): not an engine input."""

    label: str
    base_unit_type: str
    scope: str
    space_type: str = ""
    basis: str = "dcf_input"
    matched_suites: tuple[str, ...] = ()
    match_status: str = ""
    page: int | None = None
    source: str = ""
    """What the profile's terms are: ``profile`` (matched printed terms), ``space_type_average`` or
    ``property_average`` (the unmatched-suite fallback, user rule 2026-11-26)."""


class Assumptions(Contract):
    """Resolved assumption set (B.14 parameter sets, C.8 resolution).

    Common scalars are required; type-specific ones are optional.  Every value
    is ``Sourced`` with ``prov.resolution_level`` set by the library resolver.
    ``exit_cap_rate`` may instead be given as ``going_in_cap_rate +
    exit_cap_spread`` (B.7); use ``exit_cap()``.
    Growth schedules are looked up with ``growth(key)`` which applies the
    documented fallbacks.  ``extra`` holds information-only or future
    type-specific values (``clear_height_ft``...).  ``resolved`` carries
    low/base/high and positioning for display.
    """

    # common (B.14)
    discount_rate: SF
    going_in_cap_rate: SF
    exit_cap_rate: SF | None = None
    exit_cap_spread: SF | None = None
    selling_cost_pct: SF
    general_vacancy_pct: SF
    credit_loss_pct: SF
    stabilized_occupancy: SF
    mgmt_fee_pct: SF
    # minimum management fee rate (admin library, by property type; 2026-11-20): phi = max(fee rate, floor)
    mgmt_fee_floor_pct: SF | None = additive_field(None)
    reserve_rate: SF  # $ per quantity unit per year (SF or unit; data center per SF)
    market_rent_growth: GrowthSchedule
    opex_growth: GrowthSchedule
    tax_growth: GrowthSchedule
    insurance_growth: GrowthSchedule | None = None
    utilities_growth: GrowthSchedule | None = None
    leasing_cost_growth: GrowthSchedule | None = None
    rate_growth: GrowthSchedule | None = None
    other_income_growth: GrowthSchedule | None = None
    market_recovery_efficiency: SF | None = None
    # leased kernel, per unit type (keys = unit_type)
    unit_types: dict[str, UnitTypeAssumptions] = Field(default_factory=dict)
    # unit kernel (B.9)
    ltl_burnoff_months: SF | None = None
    stab_months: SF | None = None
    concession_pct: SF | None = None
    turnover_rate: SF | None = None
    turn_cost_per_unit: SF | None = None
    other_income_per_unit: SF | None = None
    moveout_monthly: SF | None = None
    ecri_annual: SF | None = None
    move_in_discount: SF | None = None
    anc_pct: SF | None = None
    care_pct: SF | None = None
    fee_per_move_in: SF | None = None
    variable_share_default: SF | None = None
    # mall checks (B.14)
    sales_psf: SF | None = None
    occupancy_cost_ceiling: SF | None = None
    # unit kernel market rent per unit type, $/unit/yr (additive, I1; C.8 precedence step 1 for B.9)
    unit_market_rent: dict[str, SF] = additive_field(default_factory=dict)
    extra: dict[str, SF] = Field(default_factory=dict)
    resolved: tuple[ResolvedAssumption, ...] = ()
    market_rent_basis: dict[str, MarketRentBasis] = additive_field(default_factory=dict)
    """Per unit type, only when its market rent is the indexed appraisal figure (plan 3.6, P3)."""
    leasing_profiles: dict[str, UnitTypeAssumptions] = additive_field(default_factory=dict)
    """Appraisal MLA leasing profiles, keyed by profile id: the base unit type's resolved library row with the profile's
    printed terms laid over it.  Empty while ``leasing_terms_from_appraisal`` is off."""
    leasing_profile_info: dict[str, LeasingProfileInfo] = additive_field(default_factory=dict)
    """Where each profile in ``leasing_profiles`` came from (label, scope, matched suites, page), for the reports."""
    suite_match_status: dict[str, str] = additive_field(default_factory=dict)
    """Per suite id that takes an appraisal profile: how it was matched, one suite at a time (the RentRoll "Match
    basis" column): the match status (``named_suite``, ``named_tenant``, ``floor``, ``size_band``, ``space_type``,
    ``retail_role``, ``inferred``), ``none`` for a suite on its space type's average, or ``average`` in average mode.
    Provenance only, not an engine input; empty while ``leasing_terms_from_appraisal`` is off."""

    @model_validator(mode="after")
    def _exit_cap_given(self) -> "Assumptions":
        if self.exit_cap_rate is None and self.exit_cap_spread is None:
            raise ValueError("exit_cap_rate or exit_cap_spread required")
        for key, uta in self.unit_types.items():
            if uta.unit_type != key:
                raise ValueError(f"unit_types key {key!r} != unit_type {uta.unit_type!r}")
        return self

    def exit_cap(self) -> float:
        """Exit cap rate: ``exit_cap_rate`` if given, else going-in cap + spread."""
        if self.exit_cap_rate is not None:
            return self.exit_cap_rate.value
        assert self.exit_cap_spread is not None
        return self.going_in_cap_rate.value + self.exit_cap_spread.value

    def growth(self, key: GrowthKey | str) -> GrowthSchedule | None:
        """Growth schedule for a key, with fallbacks; ``None`` for ``none`` (G = 1).

        ``opex``->opex_growth; ``tax``->tax_growth; ``insurance``,
        ``utilities``, ``leasing_cost``->their own schedule else opex_growth;
        ``market_rent``->market_rent_growth; ``rate``, ``other_income``->their
        own schedule else market_rent_growth.
        """
        k = GrowthKey(key)
        if k is GrowthKey.NONE:
            return None
        if k is GrowthKey.OPEX:
            return self.opex_growth
        if k is GrowthKey.TAX:
            return self.tax_growth
        if k is GrowthKey.MARKET_RENT:
            return self.market_rent_growth
        own = {
            GrowthKey.INSURANCE: self.insurance_growth,
            GrowthKey.UTILITIES: self.utilities_growth,
            GrowthKey.LEASING_COST: self.leasing_cost_growth,
            GrowthKey.RATE: self.rate_growth,
            GrowthKey.OTHER_INCOME: self.other_income_growth,
        }[k]
        if own is not None:
            return own
        return self.growth(self.growth_fallback(k))

    @staticmethod
    def growth_fallback(key: GrowthKey | str) -> GrowthKey:
        """Schedule a key falls back to when its own is not set: ``rate``/``other_income`` -> ``market_rent``;
        every other key -> ``opex``.  The one policy for ``growth`` and the workbook's Assumptions tab."""
        return GrowthKey.MARKET_RENT if GrowthKey(key) in (GrowthKey.RATE, GrowthKey.OTHER_INCOME) else GrowthKey.OPEX


# ---------------------------------------------------------------- operations


class OpexLine(Contract):
    """Base-period operating expense line (B.4).

    ``base_amount`` is annual $ at the analysis-year-1 price level:
    ``statement_amount * (1 + g_1)^(gap_months/12)`` where ``g_1`` is year 1
    of ``Assumptions.growth(growth_key)``.  ``variable_share`` scales with
    occupancy.  A line with ``pct_of_egi`` set (management fee) is computed as
    ``pct_of_egi * EGI`` and is never in the recoverable pool;
    its ``base_amount`` is then informational.  ``code`` is unique per input.
    """

    code: LineCode
    label: str
    base_amount: float
    statement_amount: float
    gap_months: float = 0.0
    recoverable: bool = False
    recoverable_basis: str | None = additive_field(default=None)
    """Where ``recoverable`` came from: ``statement`` (the statement marks the line), ``default`` (field-catalog default
    for the property type: the statement does not say), ``total_expense_ratio`` (every fixed line pooled), ``override``."""
    growth_key: GrowthKey = GrowthKey.OPEX
    variable_share: float = Field(default=0.0, ge=0.0, le=1.0)
    pct_of_egi: float | None = Field(default=None, ge=0.0, le=1.0)
    prov: Provenance | None = None

    @model_validator(mode="after")
    def _fee_not_recoverable(self) -> "OpexLine":
        if self.pct_of_egi is not None and self.recoverable:
            raise ValueError("pct_of_egi line cannot be recoverable (B.5)")
        return self


class IncomeLine(Contract):
    """Other-income line (B.3): ``OtherIncome_t = base_amount * Delta * G(growth_key, t)``.

    ``code`` is the schedule suffix (``other_income.<code>``): e.g.
    ``parking``, ``percentage_rent``, ``other_income``, ``specialty_leasing``,
    ``utility_reimbursement`` (RUBS, computed by the engine for unit types),
    ``ancillary``, ``care``, ``community_fees``.  ``base_amount`` is restated
    to year-1 level like ``OpexLine``.
    """

    code: SnakeCode
    label: str
    base_amount: float
    statement_amount: float
    gap_months: float = 0.0
    growth_key: GrowthKey = GrowthKey.OTHER_INCOME
    prov: Provenance | None = None


class CapNoi(Contract):
    """The trailing-12-month NOI the direct cap capitalizes when it is not the base period's own (2026-11-23, user:
    "for the direct cap we should use the most recent trailing twelve months available even if it is inferred";
    "Don't change anything in the DCF"): a later (or inferred) trailing 12 months than the DCF's base period, or the
    base period's NOI derived when the statement prints no NOI line.

    ``method``: ``stated`` (a 12-month period as printed), or how ``avm.ingest.ttm`` combined the periods (``chain``,
    ``ytd_swap``, ``blended``, ``annualized``).  ``source``: ``operating_statement`` or ``osar``."""

    noi: float
    start: date
    end: date
    method: str = "stated"
    source: str = "operating_statement"


class BasePeriod(Contract):
    """Selected base period (B.4). ``occupancy`` is physical, by area (or units)."""

    start: date
    end: date
    occupancy: float = Field(ge=0, le=1)
    noi: float | None = None
    egi: float | None = None
    total_opex: float | None = None
    period_type: PeriodType = PeriodType.ACTUAL
    source: BasePeriodSource
    fiscal_year_label: int | None = None
    recoveries: float | None = additive_field(default=None)
    """Recovery income the base period reports (expense reimbursements including a printed admin fee), annual: the
    figure the recovery tie-out (V-EN-18) compares the model's year 1 with.  Recorded only."""
    other_reimbursements: dict[str, float] = additive_field(default_factory=dict)
    """Revenue lines that read as tenant reimbursements but are not in the recoveries line (e.g. ``utility_reimbursement``,
    projected as other income; ``power_reimbursement`` off a data center, not modelled), by line code, annual.
    Recorded only (V-EN-18)."""


SENIORS_MARGIN_BAND = (0.20, 0.45)
"""Seniors year-1 NOI margin sanity band (engine seniors module flag and V-EN-12)."""
STORAGE_STREET_PREMIUM_LIMIT = 0.25
"""Self-storage in-place rent above street (market) by more than this share is flagged (engine storage module, V-EN-12)."""

EFF_MIN, EFF_MAX = 0.0, 1.10
"""Bounds of a recovery efficiency (B.5 clamp; also the sensitivity clip and the calibration clamps)."""


class RecoveryCalibration(Contract):
    """Calibrated recovery inputs (B.5; computed by ``ingest.calibration``).

    ``efficiency`` = ``Reimb_hist / (RecOpex_hist * occ_hist)`` clamped to
    [0, 1.10].  ``eff_market`` defaults to ``efficiency``.
    ``power_pass_through`` turns on the data-center power block
    (``eff_power``, ``power_markup``; power excluded from ``RecOpex``).
    ``eff_util`` is the RUBS efficiency for unit types.

    Additive (I1; from ``avm.calibration.recovery`` via ingest, appraisal as
    fallback; all omitted from the JSON / hash while ``None``):

    * ``base_stop``: whole-building annual expense stop at the base-period
      expense level ($/yr), ``S_eff * NRA``.  When set, B.5 ``base_year``
      uses it as ``Stop_0`` instead of ``RecOpex_base * (1 - efficiency)``.
    * ``stop_share``: slope ``b`` of the stop fit = share of leased area on
      pass-through leases; in-place base-year recoveries are
      ``b * max(0, RecOpex_t - Stop_0 * Delta) * occ_ip_t``; rolled
      generations carry the same blended ``b`` (docs/RECOVERIES.md section 9).
      ``None`` = 1.
    * ``calibration_method``, ``stop_source``: labels from the calibration
      record (``base_year_stop``, ``appraisal`` ...), information only.
    * ``gross_up_occupancy``, ``gross_up_shares``: the appraisal's gross-up
      convention, on the same basis the calibration fitted ``base_stop`` /
      ``efficiency`` (docs/RECOVERIES.md section 3).  Line ``l`` (code in
      ``gross_up_shares``, share ``v_l`` of the line that varies with
      occupancy) enters the recovery pool as
      ``Opex_l · ((1 − v_l) + v_l · max(G, occ)) / ((1 − v_l) + v_l · occ)``
      (factor 1 at or above ``G`` and for lines not listed).  ``None`` / empty:
      no gross-up, the pool is the plain B.5 ``RecOpex``.
    """

    structure: RecoveryStructure
    efficiency: float = Field(ge=EFF_MIN, le=EFF_MAX)
    eff_market: float | None = Field(default=None, ge=EFF_MIN, le=EFF_MAX)
    source: RecoverySource
    reimb_hist: float | None = None
    rec_opex_hist: float | None = None
    occ_hist: float | None = Field(default=None, ge=0, le=1)
    eff_util: float | None = Field(default=None, ge=0)
    power_pass_through: bool = False
    pass_through: dict[str, float] = additive_field(default_factory=dict)
    """Opex lines recovered on their own, outside the recoverable pool (2026-11-23): line code -> share of the line
    recovered per occupied share, ``Rec_pt_t = sum_l Opex_l,t x e_l x w_t``, ``w_t`` = occupancy less rolled space
    whose market structure is stated gross / none.  Set for ``real_estate_taxes`` when the statement prints tax
    recoveries as their own line and they are billed net: ``e = tax recoveries / (taxes x occ)`` >=
    ``NET_EVIDENCE_EFF``, clamped [0, 1.10] (a lower share is an escalation over a tax base: taxes stay in the pool,
    on its stops and their reset).  ``reimb_hist`` / ``rec_opex_hist`` / the stops are then without those lines."""
    eff_power: float | None = Field(default=None, ge=0)
    power_markup: float | None = None
    prov: Provenance | None = None
    base_stop: float | None = additive_field(default=None, ge=0)
    stop_share: float | None = additive_field(default=None, ge=0, le=1.10)
    calibration_method: str | None = additive_field(default=None)
    stop_source: str | None = additive_field(default=None)
    gross_up_occupancy: float | None = additive_field(default=None, ge=0, le=1)
    gross_up_shares: dict[str, float] = additive_field(default_factory=dict)
    tenant_factor_scale: float | None = additive_field(default=None, ge=0)
    """Multiplies the tenant-by-tenant calibration factor (``None`` = 1).  Set only by the B.13 recovery-efficiency
    shock: the tenant build recalibrates to the statement, which would otherwise absorb an efficiency shift."""
    opex_by_year: dict[str, dict[str, float]] = additive_field(default_factory=dict)
    """Opex by line code (management fee left out) of each full actual statement year, by calendar year (the year
    holding most of the 12 months): the stop of a tenant whose base year the statement covers, pooled by the engine
    as the base period (recoverable lines after overrides, gross-up at ``occupancy_by_year``)."""
    occupancy_by_year: dict[str, float] = additive_field(default_factory=dict)
    """The occupancy those statement years print (the gross-up of their pool)."""
    structure_basis: str | None = additive_field(default=None)
    """Where ``structure`` came from: ``property_yaml``, ``rent_roll`` (the leased area's majority structure as the
    rent roll prints it), ``appraisal`` (its market leasing assumption), ``statement`` (a base-year type default turned
    net: the statement recovers ``NET_EVIDENCE_EFF`` or more of the pool), ``type_default`` (the property type's
    default), ``history`` (identified by the operating history), ``unit_kernel``."""
    market_structure: dict[str, RecoveryStructure] = additive_field(default_factory=dict)
    """Recovery structure of space after its lease rolls (market and renewal leases), by unit type (2026-11-23, user:
    "not every property uses a base stop structure").  A unit type not listed rolls at ``structure``.  Empty: every
    rolled lease at ``structure`` (the B.5 formulas unchanged)."""
    market_structure_basis: dict[str, str] = additive_field(default_factory=dict)
    """Where each ``market_structure`` came from: ``appraisal`` (the appraisal's market leasing assumptions, as MetIQ
    classified the printed recovery type) or ``rent_roll`` (that unit type's majority on the rent roll; not used when
    the operating history identified the building's structure)."""

    @field_validator("gross_up_shares")
    @classmethod
    def _shares_are_shares(cls, v: dict[str, float]) -> dict[str, float]:
        bad = {k: s for k, s in v.items() if not 0.0 <= s <= 1.0}
        if bad:
            raise ValueError(f"gross_up_shares must be in [0, 1]: {bad}")
        return v

    @property
    def eff_mkt(self) -> float:
        """Market efficiency for rolled space (defaults to ``efficiency``)."""
        return self.efficiency if self.eff_market is None else self.eff_market


class CapitalItem(Contract):
    """Scheduled capital item: dated nominal $ (property.yaml / overrides)."""

    date: Date
    amount: float
    description: str
    prov: Provenance | None = None


# ---------------------------------------------------------------- origination and NCREIF


class Origination(Contract):
    """Origination facts from a *reviewed* appraisal extract (B.10, B.12).

    ``None`` on ``EngineInput`` when there is no reviewed extract (V-APP-01).
    Revenue components feed bridge state 0; ``rent_and_recoveries_net`` is
    rent + recoveries net of vacancy/credit loss (``None`` -> NOI-collapsed bridge).
    """

    value: SF
    date: Date
    noi: SF
    noi_basis: NoiBasis
    cap_rate: SF
    occupancy: SF
    quantity: float = Field(gt=0)  # NRA SF, or units, at origination
    rent_and_recoveries_net: SF | None = None
    base_rent: SF | None = None
    recoveries: SF | None = None
    other_income: SF | None = None
    egi: SF | None = None
    vacancy_pct: SF | None = None
    total_opex: SF | None = None
    discount_rate: SF | None = None
    exit_cap_rate: SF | None = None


class NcreifCut(Contract):
    """Which NCREIF cut a series comes from (B.10 resolution)."""

    property_type: str
    property_subtype: str | None = None
    geo_level: GeoLevel
    geo_code: str
    cbsa_vintage: CbsaVintage = CbsaVintage.V2020
    level_rank: int = Field(ge=0)  # 0 = most specific level in the B.10 chain
    description: str


class IndexSeries(Contract):
    """Quarterly NCREIF series for one cut, quarters ``q0..q_last`` (C.7, B.10).

    All tuples have the same length as ``quarters`` (``yyyyq`` ints, ascending).
    ``fallbacks`` holds the next cuts down the chain (B.13 ``index_alt``).
    """

    vintage: Quarter
    cut: NcreifCut
    quarters: tuple[int, ...]
    income_return: tuple[float, ...]
    capital_return: tuple[float, ...]
    price_change: tuple[float, ...]
    cap_rate: tuple[float, ...]
    prop_count: tuple[int, ...]
    last_published: int
    mvi: tuple[float, ...] | None = Field(default=None, exclude_if=lambda v: v is None)
    """NCREIF MVI per quarter, or ``None`` when the series file has no MVI for every quarter of this cut.
    Left out of the dump when ``None`` so a series without MVI keeps its ``input_hash``."""
    skipped_cuts: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    """More specific cuts passed over because the series file has some but not all of the needed quarters
    (e.g. a quarter left out of the build as invalid). Flagged by V-IN-32; left out of the dump when empty."""
    fallbacks: tuple["IndexSeries", ...] = ()
    prov: Provenance | None = None

    @model_validator(mode="after")
    def _lengths(self) -> "IndexSeries":
        n = len(self.quarters)
        for name in ("income_return", "capital_return", "price_change", "cap_rate", "prop_count", "mvi"):
            if getattr(self, name) is not None and len(getattr(self, name)) != n:
                raise ValueError(f"{name} length != quarters length")
        if list(self.quarters) != sorted(self.quarters):
            raise ValueError("quarters must be ascending")
        return self


class LoanFacts(Contract):
    """Loan facts (``loans.csv``): used for LTV only."""

    servicer: str | None = None
    current_balance: float | None = None
    maturity_date: date | None = None
    origination_loan_amount: float | None = None


# ---------------------------------------------------------------- EngineInput


def _drop_label(obj: Any, key: str) -> Any:
    """``obj`` with every ``key`` removed at any depth (a label that is not part of the input's hash)."""
    if isinstance(obj, dict):
        return {k: _drop_label(v, key) for k, v in obj.items() if k != key}
    if isinstance(obj, list):
        return [_drop_label(v, key) for v in obj]
    return obj


class EngineInput(Contract):
    """Everything ``engine.run.value_loan`` reads (C.9). Frozen; hash derived.

    Leased kernels use ``cohorts``; unit kernels use ``unit_mix``.
    ``weights`` are base weights by approach; ``confidence`` the pre-engine
    confidence ``s_k`` after input-flag deductions (B.11).
    ``rent_roll`` echoes the standardized suites for display only; the engine
    must not read it.  ``overrides`` are the applied override entries (C.2)
    and ``confidence_deductions`` the deductions behind ``confidence``
    (B.11); both are carried for the workbook and ``valuations.csv``.

    Immutability caveat: pydantic freezes attributes, not the ``dict`` values
    inside them, and ``model_copy`` is shallow.  Never mutate ``weights``,
    ``confidence``, ``assumptions.unit_types`` or ``extra`` in place; build a
    new model with ``model_copy(update=...)`` instead.
    """

    loan_id: LoanId
    as_of: date
    analysis_start: date
    property: PropertyFacts
    settings: Settings = Settings()
    cohorts: tuple[Cohort, ...] = ()
    unit_mix: tuple[UnitTypeRow, ...] = ()
    rent_roll: tuple[SuiteRow, ...] = ()
    tenants: tuple[TenantTerms, ...] = additive_field(default=())
    """Leased kernels: occupied suites pooled by tenant (tenant-by-tenant recoveries, 2026-11-23)."""
    assumptions: Assumptions
    opex_lines: tuple[OpexLine, ...] = ()
    other_income_lines: tuple[IncomeLine, ...] = ()
    base_period: BasePeriod
    cap_noi: CapNoi | None = additive_field(None)
    """Direct cap only: the latest trailing-12 NOI when it is not ``base_period``'s (``None``: the base period's NOI)."""
    recovery: RecoveryCalibration
    capital_items: tuple[CapitalItem, ...] = ()
    origination: Origination | None = None
    ncreif: IndexSeries | None = None
    weights: dict[Approach, float]
    confidence: dict[Approach, float] = Field(
        default_factory=lambda: {Approach.DCF: 1.0, Approach.CAP: 1.0, Approach.INDEX: 1.0}
    )
    confidence_deductions: tuple[ConfidenceDeduction, ...] = ()
    overrides: tuple[OverrideEntry, ...] = ()
    loan: LoanFacts | None = None
    input_flags: tuple[ValidationFlag, ...] = ()

    @model_validator(mode="wrap")
    @classmethod
    def _verify_claimed_hash(cls, data: Any, handler: Any) -> "EngineInput":
        claimed = None
        if isinstance(data, dict) and "input_hash" in data:
            data = dict(data)
            claimed = data.pop("input_hash")
        model = handler(data)
        if claimed is not None and claimed != model.input_hash:
            raise ValueError("input_hash does not match content (input edited after hashing?)")
        return model

    @model_validator(mode="after")
    def _checks(self) -> "EngineInput":
        if self.analysis_start <= self.as_of:
            raise ValueError("analysis_start must be after as_of")
        codes = [line.code for line in self.opex_lines]
        if len(codes) != len(set(codes)):
            raise ValueError("opex line codes must be unique")
        icodes = [line.code for line in self.other_income_lines]
        if len(icodes) != len(set(icodes)):
            raise ValueError("other-income line codes must be unique")
        ids = [c.cohort_id for c in self.cohorts]
        if len(ids) != len(set(ids)):
            raise ValueError("cohort_id must be unique")
        for name, table in (("weight", self.weights), ("confidence", self.confidence)):
            for k, v in table.items():
                if not 0.0 <= v <= 1.0:
                    raise ValueError(f"{name} for {k} outside [0, 1]")
        return self

    @computed_field  # type: ignore[prop-decorator]
    @property
    def input_hash(self) -> str:
        """SHA-256 of the canonical JSON of every field except ``input_hash`` and the index vintage label
        (``rent_index_vintage``, a label only: a new vintage makes a loan stale only when its factor or cut changes,
        MARKET_RENT_PLAN.md 3.4). The label stays in the dump and the workbook reads it."""
        return sha256_hex(canonical_json(_drop_label(self.model_dump(mode="json", exclude={"input_hash"}),
                                                     "rent_index_vintage")))

    def legacy_input_hash(self) -> str:
        """The hash before the index vintage label was left out of ``input_hash`` (review 2026-11-25): the form a sign-off
        given earlier carries.  ``signoff_applies`` accepts it, so a prior sign-off still applies to the same input.  A
        method, not a computed field: it is not in the dump, so no hash changes."""
        return sha256_hex(canonical_json(self.model_dump(mode="json", exclude={"input_hash"})))

    def __hash__(self) -> int:
        return hash(self.input_hash)


__all__ = [
    "EFF_MAX",
    "EFF_MIN",
    "SENIORS_MARGIN_BAND",
    "STORAGE_STREET_PREMIUM_LIMIT",
    "Assumptions",
    "BasisFlag",
    "MarketRentStep",
    "BasePeriod",
    "CapNoi",
    "Bucket",
    "CapitalItem",
    "Cohort",
    "EngineInput",
    "GrowthSchedule",
    "IncomeLine",
    "IndexSeries",
    "LoanFacts",
    "NcreifCut",
    "OpexLine",
    "Origination",
    "PropertyFacts",
    "RecoveryCalibration",
    "SuiteRow",
    "TenantTerms",
    "UnitTypeAssumptions",
    "MarketRentBasis",
    "UnitTypeRow",
]
