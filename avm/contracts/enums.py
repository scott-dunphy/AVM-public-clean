"""Closed vocabularies shared by every layer (plan sections B and C).

All enums are ``StrEnum`` so their JSON form is the plain string given in the
plan.  Adding a member is a contract change (reviewed change to WP0).
"""

from __future__ import annotations

from enum import StrEnum


class PropertyType(StrEnum):
    """``loans.csv.property_type`` / ``property.yaml.property_type`` (C.2, C.3)."""

    OFFICE = "office"
    MULTIFAMILY = "multifamily"
    SELF_STORAGE = "self_storage"
    SENIORS = "seniors"
    HOTEL = "hotel"
    INDUSTRIAL = "industrial"
    RETAIL = "retail"
    MALL = "mall"
    DATA_CENTER = "data_center"
    OTHER = "other"


PROPERTY_SUBTYPES: dict[PropertyType, tuple[str, ...]] = {
    PropertyType.OFFICE: ("General", "Life Science (Off)", "Medical Office"),
    PropertyType.INDUSTRIAL: ("Flex", "Specialized", "Warehouse"),
    PropertyType.RETAIL: ("Street", "Strip"),
    PropertyType.MULTIFAMILY: ("Apartment", "Manufactured Housing", "Student"),
    PropertyType.SELF_STORAGE: ("Self Storage",),
    PropertyType.SENIORS: ("Seniors Housing",),
}
"""Subtypes of the assumptions library by property type (2026-11-23, user's list); ``property.yaml.subtype`` matches
library rows on exactly these strings.  A type not listed (mall, data center, other) has no subtype."""

NCREIF_SUBTYPE: dict[tuple[PropertyType, str], str] = {
    (PropertyType.OFFICE, "Life Science (Off)"): "Office: Life Science",
    (PropertyType.OFFICE, "Medical Office"): "Office: Medical Office",
    (PropertyType.INDUSTRIAL, "Warehouse"): "Industrial: Warehouse",
    (PropertyType.INDUSTRIAL, "Flex"): "Industrial: Flex",
    (PropertyType.INDUSTRIAL, "Specialized"): "Industrial: Specialized",
    (PropertyType.RETAIL, "Strip"): "Retail: Strip",
    (PropertyType.RETAIL, "Street"): "Retail: Street",
    (PropertyType.MULTIFAMILY, "Apartment"): "Residential: Apartment",
    (PropertyType.MULTIFAMILY, "Student"): "Residential: Student Housing",
    (PropertyType.MULTIFAMILY, "Manufactured Housing"): "Residential: Manufactured Housing",
}
"""Library subtype -> NCREIF NPI subtype for the index cut (2026-11-23).  Not listed (office General: CBD, suburban
and urban are separate NPI subtypes; self storage, seniors): the property type's own cut."""

LEGACY_SUBTYPES: dict[str, str | None] = {
    "Residential: Apartment": "Apartment",
    "Residential: Student Housing": "Student",
    "Residential: Manufactured Housing": "Manufactured Housing",
    "Residential: Single Family Rental": None,
    "Office: Central Business District": "General",
    "Office: Suburban": "General",
    "Office: Medical Office": "Medical Office",
}
"""Subtype labels MetIQ gave before 2026-11-23 (NCREIF-style, ``classify_document.v2``) and their library subtype
(``None``: no library subtype).  A fixed translation of the app's own former labels, for package and document JSON
files written before the change."""


def library_subtype(property_type: PropertyType | str | None, subtype: str | None) -> str | None:
    """``subtype`` as a library subtype of ``property_type``: a listed subtype as is, a former label translated;
    ``None`` when blank or ``-``.  Raises ``ValueError`` for anything else (the allowed values in the message)."""
    s = (subtype or "").strip()
    if not s or s == "-":
        return None
    s = LEGACY_SUBTYPES.get(s, s)
    if s is None:
        return None
    allowed = PROPERTY_SUBTYPES.get(PropertyType(property_type), ()) if property_type else ()
    if s not in allowed:
        raise ValueError(f"subtype {subtype!r} is not a subtype of {property_type}: use one of {list(allowed)} "
                         "or leave it out")
    return s


UNIT_KERNEL_TYPES = frozenset({PropertyType.MULTIFAMILY, PropertyType.SELF_STORAGE, PropertyType.SENIORS,
                               PropertyType.HOTEL})
"""Property types run on the unit-occupancy kernel (B.9, B.14); every other type is leased.  Mirrors the engine
modules' ``kernel`` ClassVar (pinned by a test)."""
ROLL_MARKET_FIRST_TYPES = UNIT_KERNEL_TYPES
"""Unit kernels whose unit-type market rent comes from the rent roll first, then the appraisal grown by the rent index
(toggle on), then the library unit-type row, then in-place rent; an analyst override of market rent is ignored (V-IN-54).
Every unit kernel, multifamily, self storage and seniors (plan P1, 2026-11-25; user decision 2026-11-25 reversed plan
Q3, which had kept storage and seniors on override, library, then roll)."""


class Kernel(StrEnum):
    """Revenue kernel a property-type module uses (B.2 leased, B.9 unit)."""

    LEASED = "leased"
    UNIT = "unit"


class QuantityUnit(StrEnum):
    """Quantity in which areas and per-quantity parameters are expressed (B.2)."""

    SF = "sf"
    UNIT = "unit"
    KW = "kw"


class RentBasis(StrEnum):
    """Rent-roll ``rent_basis`` (C.2); normalization to annual rent is in C.2."""

    PSF_YEAR = "psf_year"
    PSF_MONTH = "psf_month"
    TOTAL_YEAR = "total_year"
    TOTAL_MONTH = "total_month"
    UNIT_MONTH = "unit_month"
    KW_MONTH = "kw_month"


class Frequency(StrEnum):
    """Projection period length (B.1)."""

    ANNUAL = "annual"
    QUARTERLY = "quarterly"

    @property
    def months(self) -> int:
        """Months per period ``m``: 12 or 3."""
        return 12 if self is Frequency.ANNUAL else 3


class DiscountTiming(StrEnum):
    """Discount timing (B.7). ``monthly`` exists for Tier A parity only."""

    END = "end"
    MID = "mid"
    MONTHLY = "monthly"


class TerminalNoiBasis(StrEnum):
    """Which NOI is capitalized at exit (B.7)."""

    FORWARD = "forward"
    FINAL_YEAR = "final_year"


class RecoveryStructure(StrEnum):
    """Forward recovery structure (B.5).

    ``net``, ``base_year``, ``gross`` and ``none`` are the values allowed in
    ``property.yaml`` and in the rent-roll ``recovery_type`` column.
    ``other_income`` is the unit-kernel structure (multifamily, storage,
    seniors).  Data-center power pass-through is *in addition to* ``net`` and
    is signalled by ``RecoveryCalibration.power_pass_through``.
    """

    NET = "net"
    BASE_YEAR = "base_year"
    GROSS = "gross"
    NONE = "none"
    OTHER_INCOME = "other_income"


class RecoverySource(StrEnum):
    """Where the recovery efficiency came from (B.5 source order)."""

    OPERATING_STATEMENT = "operating_statement"
    OSAR = "osar"
    TOTAL_EXPENSE_RATIO = "total_expense_ratio"
    """Recoverable opex not broken out: trailing-year recoveries / total expenses (fee excluded) x occupancy."""
    APPRAISAL = "appraisal"
    ADMIN_DEFAULT = "admin_default"
    OVERRIDE = "override"


class BasePeriodSource(StrEnum):
    """Base-period selection outcome (B.4)."""

    OVERRIDE = "override"
    TRAILING_12 = "trailing_12"
    OSAR_NORMALIZED = "osar_normalized"
    APPRAISAL = "appraisal"


class GrowthKey(StrEnum):
    """Names of growth schedules on ``Assumptions`` (see ``Assumptions.growth``).

    ``opex``/``tax``/``insurance``/``utilities``/``none`` are the opex keys in
    B.4; the others are used by income lines and leasing costs.
    """

    OPEX = "opex"
    TAX = "tax"
    INSURANCE = "insurance"
    UTILITIES = "utilities"
    MARKET_RENT = "market_rent"
    LEASING_COST = "leasing_cost"
    RATE = "rate"
    OTHER_INCOME = "other_income"
    NONE = "none"


class Approach(StrEnum):
    """Valuation approaches reconciled in B.11."""

    DCF = "dcf"
    CAP = "cap"
    INDEX = "index"


class Severity(StrEnum):
    """Validation severity (D)."""

    FAIL = "fail"
    WARN = "warn"
    INFO = "info"


class SourceType(StrEnum):
    """Provenance ``source_type`` (C.11)."""

    RENT_ROLL = "rent_roll"
    OPERATIONS = "operations"
    OSAR = "osar"
    APPRAISAL = "appraisal"
    LIBRARY = "library"
    NCREIF = "ncreif"
    OVERRIDE = "override"
    PROPERTY_YAML = "property_yaml"
    DEFAULT = "default"
    DERIVED = "derived"
    LOAN_TEMPLATE = "loan_template"
    """Loan terms from the upload template (``avm.loan_terms_template.v1``; P1)."""


class ExtractedBy(StrEnum):
    """Provenance ``extracted_by`` (C.11)."""

    DETERMINISTIC = "deterministic"
    AI = "ai"
    MANUAL = "manual"


class PeriodType(StrEnum):
    """Operations ``period_type`` (C.2)."""

    ACTUAL = "actual"
    BUDGET = "budget"
    NORMALIZED = "normalized"
    APPRAISAL = "appraisal"


class Section(StrEnum):
    """Operations ``section`` (C.2)."""

    REVENUE = "revenue"
    OPEX = "opex"
    CAPITAL = "capital"
    SUBTOTAL = "subtotal"


class LineCode(StrEnum):
    """Canonical chart of accounts for operations rows (C.2).

    ``occupancy`` is the optional carrier row for ``occupancy_pct``.
    """

    BASE_RENT = "base_rent"
    EXPENSE_REIMBURSEMENT = "expense_reimbursement"
    PERCENTAGE_RENT = "percentage_rent"
    PARKING = "parking"
    UTILITY_REIMBURSEMENT = "utility_reimbursement"
    POWER_REIMBURSEMENT = "power_reimbursement"
    OTHER_INCOME = "other_income"
    VACANCY_LOSS = "vacancy_loss"
    CREDIT_LOSS = "credit_loss"
    CONCESSIONS = "concessions"
    EGI = "egi"
    REAL_ESTATE_TAXES = "real_estate_taxes"
    INSURANCE = "insurance"
    UTILITIES = "utilities"
    POWER = "power"
    REPAIRS_MAINTENANCE = "repairs_maintenance"
    PAYROLL = "payroll"
    MANAGEMENT_FEE = "management_fee"
    GENERAL_ADMIN = "general_admin"
    MARKETING = "marketing"
    JANITORIAL = "janitorial"
    DIETARY = "dietary"
    OTHER_OPEX = "other_opex"
    TOTAL_OPEX = "total_opex"
    NOI = "noi"
    TI = "ti"
    LC = "lc"
    CAPEX = "capex"
    RESERVES = "reserves"
    NCF = "ncf"
    OCCUPANCY = "occupancy"
    DSCR = "dscr"
    """Debt service coverage ratio carrier row (OSAR; a ratio, not $; additive, I1)."""
    ADMIN_FEE_REIMBURSEMENT = "admin_fee_reimbursement"
    """Administrative / overhead fee billed to tenants on top of recoveries, printed as its own line (2026-11-21:
    MetIQ codes it; recovery calibration splits it from pass-through without reading labels).  Part of the
    reimbursements wherever ``expense_reimbursement`` is summed."""
    TAX_REIMBURSEMENT = "tax_reimbursement"
    """Real estate tax recoveries printed as their own line (2026-11-23, Frisco review: taxes recovered in full while
    the other operating expenses are on base-year stops).  Part of the reimbursements wherever
    ``expense_reimbursement`` is summed; recovery calibration takes it as the taxes' own pass-through
    (``RecoveryCalibration.pass_through``) and leaves taxes out of the stop pool."""
    FRANCHISE_FEE = "franchise_fee"
    """A hotel's franchise (brand, royalty, program) fees printed as their own line (2026-11-27, hotel review): an
    expense line of its own, never part of the management fee.  A loan package may use it; MetIQ's statement read does
    not (``avm.ai.documents.STATEMENT_CODES`` leaves it out, so no prompt or schema sent to MetIQ changes)."""
    INCENTIVE_FEE = "incentive_fee"
    """A hotel's incentive management fee printed as its own line (2026-11-27): an expense line of its own, never part
    of the base management fee.  Package only, as ``franchise_fee``."""


class NoiBasis(StrEnum):
    """Appraisal ``noi_basis`` (C.4)."""

    YEAR1_DCF = "year1_dcf"
    STABILIZED = "stabilized"
    IN_PLACE = "in_place"


class ReviewStatus(StrEnum):
    """Appraisal / PDF-OSAR extract status (C.4, C.8b)."""

    DRAFT = "draft"
    REVIEWED = "reviewed"


class ReviewGate(StrEnum):
    """Serious-flag review gate of a valued loan (``avm.validation.review_gate``).

    ``FINAL``: no serious flag, the valuation stands without human sign-off.
    ``NEEDS_REVIEW``: valued, but pending a human sign-off (``avm extract-approve``).
    """

    FINAL = "FINAL"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class MappingStatus(StrEnum):
    """Mapping YAML status (C.6)."""

    PROPOSED = "proposed"
    APPROVED = "approved"
    RETIRED = "retired"


class DocType(StrEnum):
    """Mapped document types (C.6)."""

    RENT_ROLL = "rent_roll"
    OPERATIONS = "operations"
    OSAR = "osar"


class Transform(StrEnum):
    """Closed list of mapping transforms (C.6). No expressions."""

    NUMBER = "number"
    DATE = "date"
    PERCENT = "percent"
    STRIP = "strip"
    UPPER = "upper"
    CONST = "const"
    SCALE = "scale"


class LoanStatus(StrEnum):
    """Per-loan run status (C.10)."""

    OK = "OK"
    OK_WITH_WARNINGS = "OK_WITH_WARNINGS"
    NEEDS_MAPPING = "NEEDS_MAPPING"
    FAILED_INPUT = "FAILED_INPUT"
    FAILED_ENGINE = "FAILED_ENGINE"


FAILED_STATUSES = frozenset({LoanStatus.NEEDS_MAPPING, LoanStatus.FAILED_INPUT, LoanStatus.FAILED_ENGINE})
"""Statuses with no ``EngineResult`` (the loan was not valued)."""


class Direction(StrEnum):
    """Quality-positioning direction of a library field (B.14, C.8a)."""

    HIGHER_BETTER = "higher_better"
    LOWER_BETTER = "lower_better"
    NONE = "none"


class AssumptionUnit(StrEnum):
    """``assumptions.csv.unit`` (C.8)."""

    RATE = "rate"
    USD_PSF_YEAR = "usd_psf_year"
    USD_UNIT_MONTH = "usd_unit_month"
    USD_KW_MONTH = "usd_kw_month"
    USD_PSF = "usd_psf"
    MONTHS = "months"
    SHARE = "share"
    USD_UNIT = "usd_unit"
    USD_KW = "usd_kw"


MONTHLY_TO_ANNUAL_UNIT: dict[str, str] = {
    AssumptionUnit.USD_UNIT_MONTH.value: "usd_unit_year",
    AssumptionUnit.USD_KW_MONTH.value: "usd_kw_year",
}
"""Monthly market-rent units and the annual unit the resolved value carries (x12, C.8).

Unit-kernel market rents (multifamily, self storage, seniors) are expressed and
bounded per unit per month; leased kernels per SF per year (data center may use
per kW per month).  ``Sourced`` market rents are always annual, so checks
against monthly bounds divide the ``*_year`` value back by 12.
"""

ANNUAL_TO_MONTHLY_UNIT: dict[str, str] = {v: k for k, v in MONTHLY_TO_ANNUAL_UNIT.items()}


class MarketRentSource(StrEnum):
    """Where a unit type's market rent came from (C.8 precedence; V-IN-35, V-IN-36).

    The one label set shared by ``reference.library.market_rent`` (its
    ``MarketRentResult.step``), ingest's unit mix / rent-roll fallbacks and
    the V-IN-35/36 rules.
    """

    OVERRIDE = "override"
    LIBRARY = "library"
    APPRAISAL_GROWN = "appraisal_grown"
    APPRAISAL = "appraisal"
    APPRAISAL_INDEXED = "appraisal_indexed"
    """The appraisal's market rent (MLA) grown to the analysis start by the uploaded quarterly rent growth index
    (plan P3, toggle on). Not a V-IN-35 source: the growth is actual, not the library's forecast."""
    RENT_ROLL_MARKET = "rent_roll_market"
    RECENT_IN_PLACE = "recent_in_place"
    """In-place rent of leases started in the last 24 months (V-IN-36)."""
    ALL_IN_PLACE = "all_in_place"
    """In-place rent of all leases (V-IN-36)."""
    IN_PLACE = "in_place"
    """In-place rent, recency not distinguished (ingest unit mix, rent-roll fallback; V-IN-36)."""


MARKET_RENT_FROM_APPRAISAL = frozenset({MarketRentSource.APPRAISAL_GROWN, MarketRentSource.APPRAISAL})
"""Sources that raise V-IN-35."""
MARKET_RENT_FROM_IN_PLACE = frozenset({MarketRentSource.RECENT_IN_PLACE, MarketRentSource.ALL_IN_PLACE, MarketRentSource.IN_PLACE})
"""Sources that raise V-IN-36."""


class GeoLevel(StrEnum):
    """NCREIF ``geo_level`` (C.7)."""

    NATIONAL = "national"
    REGION = "region"
    DIVISION = "division"
    CBSA = "cbsa"


class CbsaVintage(StrEnum):
    """Census CBSA vintage (C.7, C.8a)."""

    V2010 = "2010"
    V2020 = "2020"


class IndexBasis(StrEnum):
    """Appreciation series used for indexing (B.10)."""

    CAPITAL_RETURN = "capital_return"
    PRICE_CHANGE = "price_change"
    MVI = "mvi"
    """NCREIF Market Value Index: (SUM(MV) - SUM(MVLag1) + SUM(PSales)) / SUM(MVLag1), MVIFLAG = 1."""


class BridgeMode(StrEnum):
    """Value-bridge mode (B.12)."""

    FULL = "full"
    NOI_COLLAPSED = "noi_collapsed"
    TWO_STEP = "two_step"


class CapSource(StrEnum):
    """Where the in-place cap rate came from (B.8)."""

    LIBRARY = "library"
    ORIGINATION_PLUS_NCREIF = "origination_plus_ncreif"
    OVERRIDE = "override"


class CohortBucket(StrEnum):
    """Non-year expiry buckets (B.2). Year buckets are plain ints 1..K*Delta."""

    BEYOND = "BEYOND"
    MTM = "MTM"
    VACANT = "VACANT"


# ---------------------------------------------------------------- loan terms (docs/LOAN_SCHEDULE_PLAN.md 2.1)


class DayCount(StrEnum):
    """Accrual convention of a loan (``LoanTerms.day_count``)."""

    THIRTY_360 = "thirty_360"
    ACTUAL_360 = "actual_360"
    ACTUAL_365F = "actual_365f"
    ACTUAL_ACTUAL = "actual_actual"


class RateType(StrEnum):
    """Fixed or floating coupon."""

    FIXED = "fixed"
    FLOATING = "floating"


class AmortType(StrEnum):
    """Principal pattern of a loan."""

    INTEREST_ONLY = "interest_only"
    LEVEL_PAYMENT = "level_payment"
    FIXED_PRINCIPAL = "fixed_principal"
    TABLE = "table"


class PaymentSizing(StrEnum):
    """How the level payment is sized: monthly rate R/12, R x 365/360/12, or a stated payment."""

    THIRTY_360 = "thirty_360"
    ACTUAL_365_360 = "actual_365_360"
    STATED = "stated"


class RateIndex(StrEnum):
    """Floating index of a loan."""

    TERM_SOFR_1M = "term_sofr_1m"
    TERM_SOFR_3M = "term_sofr_3m"
    SOFR_30D_AVG = "sofr_30d_avg"
    SOFR_COMPOUNDED = "sofr_compounded"
    PRIME = "prime"
    OTHER = "other"


class FloatingAmortBasis(StrEnum):
    """How the principal of an amortizing floating loan is sized."""

    RECAST_EACH_RESET = "recast_each_reset"
    FIXED_AT_ASSUMED_RATE = "fixed_at_assumed_rate"
    FIXED_PRINCIPAL = "fixed_principal"
    TABLE = "table"


class BusinessDayRule(StrEnum):
    """Pay-date rule (accrual periods are not adjusted in the MVP, plan 3.1)."""

    NONE = "none"
    FOLLOWING = "following"
    MODIFIED_FOLLOWING = "modified_following"
    PRECEDING = "preceding"


class PrepayType(StrEnum):
    """One prepayment period of a loan."""

    LOCKOUT = "lockout"
    YIELD_MAINTENANCE = "yield_maintenance"
    DEFEASANCE = "defeasance"
    FIXED_PCT = "fixed_pct"
    OPEN = "open"
    OTHER = "other"


class DrawPurpose(StrEnum):
    """Purpose of a future-funding draw."""

    TI_LC = "ti_lc"
    CAPEX = "capex"
    EARNOUT = "earnout"
    INTEREST_RESERVE = "interest_reserve"
    OTHER = "other"


class DrawStatus(StrEnum):
    """Whether a future-funding draw is funded, scheduled or conditional."""

    FUNDED = "funded"
    SCHEDULED = "scheduled"
    CONDITIONAL = "conditional"


class ReserveKind(StrEnum):
    """Reserve or holdback kind (reserves are never part of the loan schedule)."""

    TAX = "tax"
    INSURANCE = "insurance"
    REPLACEMENT = "replacement"
    TI_LC = "ti_lc"
    CAPEX = "capex"
    INTEREST = "interest"
    DEBT_SERVICE = "debt_service"
    FREE_RENT = "free_rent"
    SEASONALITY = "seasonality"
    HOLDBACK = "holdback"
    ENVIRONMENTAL = "environmental"
    DEFERRED_MAINTENANCE = "deferred_maintenance"
    OTHER = "other"


class CovenantMetric(StrEnum):
    """Metric a covenant or trigger tests."""

    DSCR_NOI = "dscr_noi"
    DSCR_NCF = "dscr_ncf"
    DEBT_YIELD_NOI = "debt_yield_noi"
    DEBT_YIELD_NCF = "debt_yield_ncf"
    LTV = "ltv"
    OCCUPANCY = "occupancy"
    OTHER = "other"


class CovenantPurpose(StrEnum):
    """What a covenant test is for."""

    FINANCIAL_COVENANT = "financial_covenant"
    CASH_SWEEP_TRIGGER = "cash_sweep_trigger"
    CASH_TRAP_TRIGGER = "cash_trap_trigger"
    LOCKBOX_TRIGGER = "lockbox_trigger"
    EXTENSION_TEST = "extension_test"
    FUNDING_TEST = "funding_test"
    RELEASE_TEST = "release_test"


class CovenantConsequence(StrEnum):
    """What a failed covenant test does."""

    DEFAULT = "default"
    CASH_SWEEP = "cash_sweep"
    CASH_TRAP = "cash_trap"
    PAYDOWN = "paydown"
    NONE = "none"


class IncomeBasis(StrEnum):
    """Income period a covenant is tested on."""

    T12 = "t12"
    T6_ANNUALIZED = "t6_annualized"
    T3_ANNUALIZED = "t3_annualized"
    UNDERWRITTEN = "underwritten"
    OTHER = "other"


class DebtServiceBasis(StrEnum):
    """Debt service a covenant is tested on."""

    ACTUAL = "actual"
    ASSUMED_CONSTANT = "assumed_constant"
    STRESSED_RATE = "stressed_rate"


class Lockbox(StrEnum):
    """Lockbox arrangement."""

    NONE = "none"
    SOFT = "soft"
    HARD = "hard"
    SPRINGING = "springing"


class CashManagement(StrEnum):
    """Cash management arrangement."""

    NONE = "none"
    IN_PLACE = "in_place"
    SPRINGING = "springing"


class SweepApplication(StrEnum):
    """Where swept cash goes: held in reserve, or prepaid against principal (the latter reserved, P6)."""

    HOLD = "hold"
    PREPAY = "prepay"


class Recourse(StrEnum):
    """Borrower recourse."""

    FULL = "full"
    PARTIAL = "partial"
    NON_RECOURSE = "non_recourse"


class DebtStatus(StrEnum):
    """Status of the debt result of a loan (never a valuation status)."""

    OK = "ok"
    OK_WITH_WARNINGS = "ok_with_warnings"
    NO_TERMS = "no_terms"
    INCOMPLETE = "incomplete"
    MATURED = "matured"
    FAILED = "failed"


__all__ = [
    "AmortType",
    "BusinessDayRule",
    "CashManagement",
    "CovenantConsequence",
    "CovenantMetric",
    "CovenantPurpose",
    "DayCount",
    "DebtServiceBasis",
    "DebtStatus",
    "DrawPurpose",
    "DrawStatus",
    "FloatingAmortBasis",
    "IncomeBasis",
    "Lockbox",
    "PaymentSizing",
    "PrepayType",
    "RateIndex",
    "RateType",
    "Recourse",
    "ReserveKind",
    "SweepApplication",
    "library_subtype",
    "ANNUAL_TO_MONTHLY_UNIT",
    "FAILED_STATUSES",
    "MARKET_RENT_FROM_APPRAISAL",
    "MARKET_RENT_FROM_IN_PLACE",
    "LEGACY_SUBTYPES",
    "MONTHLY_TO_ANNUAL_UNIT",
    "PROPERTY_SUBTYPES",
    "ROLL_MARKET_FIRST_TYPES",
    "UNIT_KERNEL_TYPES",
    "Approach",
    "AssumptionUnit",
    "BasePeriodSource",
    "BridgeMode",
    "CapSource",
    "CbsaVintage",
    "CohortBucket",
    "DiscountTiming",
    "DocType",
    "Direction",
    "ExtractedBy",
    "Frequency",
    "GeoLevel",
    "GrowthKey",
    "IndexBasis",
    "Kernel",
    "LineCode",
    "LoanStatus",
    "MappingStatus",
    "MarketRentSource",
    "NoiBasis",
    "PeriodType",
    "PropertyType",
    "QuantityUnit",
    "RecoverySource",
    "RecoveryStructure",
    "RentBasis",
    "ReviewGate",
    "ReviewStatus",
    "Section",
    "Severity",
    "SourceType",
    "TerminalNoiBasis",
    "Transform",
]
