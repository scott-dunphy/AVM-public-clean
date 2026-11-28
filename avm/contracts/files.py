"""Canonical on-disk formats shared between ingest, AI, CLI and tests.

C.2 batch files (manifest, loans.csv, rent_roll, operations, overrides),
C.3 ``property.yaml``, C.4 ``appraisal_extract.json``, C.6 mapping YAML,
C.8b OSAR metadata and PDF extracts.  Row models read blank CSV cells as
``None``.  Parsing/normalisation logic lives in ``avm.ingest``; these models
only fix the shape.
"""

from __future__ import annotations

from datetime import date, datetime
from datetime import date as Date  # alias for fields literally named `date`
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator
from avm.contracts.checks import Digits5, LoanId, Quarter, is_batch_label as _batch_label_shape

from avm.contracts.base import Contract, FileRow, additive_field
from avm.contracts.enums import (
    DiscountTiming,
    DocType,
    Frequency,
    LineCode,
    MappingStatus,
    NoiBasis,
    PeriodType,
    PropertyType,
    RecoveryStructure,
    RentBasis,
    ReviewStatus,
    Section,
    Transform,
)
from avm.contracts.provenance import Sourced

LOAN_ID_PATTERN = r"^[A-Za-z0-9_-]+$"
BATCH_LABEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]*$"
"""A batch label is a folder name under ``batches/``: a letter or digit, then letters, digits, ``_`` or ``-``
(no dot, so no ``.``/``..``; no path separators)."""
MAX_BATCH_LABEL_CHARS = 80
"""Long enough for the web's default single-loan label ``loan_{id}`` with a 64-character loan id."""


def is_batch_label(label: object) -> bool:
    """The one batch-label rule, shared by run-batch/value-loan, prepare (CLI and web) and the web routes."""
    return (isinstance(label, str) and len(label) <= MAX_BATCH_LABEL_CHARS
            and _batch_label_shape(label))
VACANT_TENANT = "VACANT"


# ---------------------------------------------------------------- C.2 batch files


class Manifest(Contract):
    """``batches/{as_of_label}/manifest.yaml`` (C.2)."""

    as_of_label: str
    as_of: date
    frequency: Frequency = Frequency.ANNUAL
    hold_years: int = Field(default=10, ge=1, le=30)  # same bounds as Settings: assemble applies these unvalidated
    discount_timing: DiscountTiming = DiscountTiming.END
    ncreif_vintage: Quarter
    recoveries_t12_ratio: bool = additive_field(default=False)
    """Recoveries at the trailing-12 ratio instead of modeled (``Settings.recoveries_t12_ratio``)."""
    market_rent_from_appraisal: bool | None = additive_field(default=None)
    """Per-batch toggle for the indexed appraisal market rent (plan 3.7, P3). ``None`` = the Config default. Not a
    ``_vintages`` key: flipping it reruns only the loans whose market rent changes."""
    leasing_terms_from_appraisal: bool | None = additive_field(default=None)
    """Per-batch toggle for the appraisal leasing terms per matched MLA profile (``mla.leasing_terms_from_appraisal``).
    ``None`` = the Config default. Set only with the folder batch's setting; the loan's inputs change where it applies."""
    mla_mode: Literal["by_suite", "average"] | None = additive_field(default=None)
    """Per-batch appraisal leasing mode (``mla.mla_mode``). ``None`` = the Config default."""
    cap_noi_source: Literal["osar", "operating_statement"] | None = additive_field(default=None)
    """Per-batch NOI the direct cap capitalizes (``Settings.cap_noi_source``). ``None`` = the Config default."""
    rent_index_vintage: Quarter | None = additive_field(default=None)
    """Optional pin of the rent growth index vintage (plan 3.4), a quarter label such as 2026Q4 (checked: a path is never
    built from it). ``None`` = the latest on file."""
    assumptions_as_of: date | None = None
    rate_curve_date: date | None = additive_field(default=None)
    """Pins the forward curve of floating loans (docs/LOAN_SCHEDULE_PLAN.md 4.5); ``None`` = latest on file."""
    paths: dict[str, str] = Field(default_factory=dict)
    ai: dict[str, Any] = Field(default_factory=lambda: {"enabled": False})
    created_by: str | None = None
    created_at: datetime | None = None

    @model_validator(mode="after")
    def _timing(self) -> "Manifest":
        if self.discount_timing is DiscountTiming.MONTHLY:  # Settings forbids it too (parity replay only)
            raise ValueError("discount_timing 'monthly' is for dcf.value parity replay only")
        return self


class LoanRow(FileRow):
    """One row of ``loans.csv`` (C.2)."""

    loan_id: LoanId
    property_name: str
    property_type: PropertyType
    servicer: str
    as_of: date | None = None
    current_balance: float | None = None
    maturity_date: date | None = None
    include: bool = True
    rent_roll_date: date | None = additive_field(default=None)
    """Date the rent roll was run (V-IN-13); optional ``loans.csv`` column (additive, I1)."""

    @model_validator(mode="before")
    @classmethod
    def _include_default(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("include") in (None, ""):
            data = {**data, "include": True}
        return data


UNNAMED_TENANT = "TENANT"
"""Tenant name the prepare step writes for an occupied suite whose roll prints no tenant (blank means vacant)."""


def tenant_key(name: str | None) -> str:
    """The key that pools one tenant's suites: the name with case and spacing ignored; ``""`` for no name or the
    ``TENANT`` placeholder (unnamed suites are never pooled together; 2026-11-23 code review)."""
    k = " ".join((name or "").split()).casefold()
    return "" if k == UNNAMED_TENANT.casefold() else k


class RentRollRow(FileRow):
    """Canonical rent-roll row (C.2).

    ``tenant_name`` ``VACANT`` (any case) or blank = vacant.  ``rent_psf`` is
    in the unit given by ``rent_basis``.  Annual rent normalisation:
    ``R = rent * {psf_year: area; psf_month: 12*area; total_year: 1;
    total_month: 12; unit_month: 12*occupied_units; kw_month: 12*capacity_kw}``.
    """

    suite_id: str
    tenant_name: str | None = None
    area_sf: float = Field(gt=0)
    rent_psf: float | None = None
    rent_basis: RentBasis
    lease_start: date | None = None
    lease_exp: date | None = None
    unit_type: str | None = None
    unit_count: int | None = Field(default=None, ge=1)
    occupied_units: int | None = Field(default=None, ge=0)
    market_rent: float | None = None
    capacity_kw: float | None = Field(default=None, ge=0)
    recovery_type: RecoveryStructure | None = None
    escalation_pct: float | None = None
    free_rent_months: float | None = Field(default=None, ge=0)
    renewal_prob: float | None = Field(default=None, ge=0, le=1)
    # recovery terms as the rent roll prints them (2026-11-23: tenant-by-tenant recoveries); recorded additively
    base_year: int | None = additive_field(default=None, ge=1900, le=2200)
    pro_rata_share: float | None = additive_field(default=None, ge=0, le=1)
    expense_stop_psf: float | None = additive_field(default=None, ge=0)
    recoveries_annual: float | None = additive_field(default=None)
    """Recovery charges billed, annual $ (the rent roll's recovery charge codes, added up by MetIQ)."""

    @property
    def is_vacant(self) -> bool:
        """True when the tenant is blank or ``VACANT`` (case-insensitive)."""
        return self.tenant_name is None or self.tenant_name.strip().upper() == VACANT_TENANT

    def normalized_annual_rent(self) -> float:
        """Annual contract rent ``R`` per the C.2 normalisation (0.0 when vacant/blank)."""
        if self.is_vacant or self.rent_psf is None:
            return 0.0
        basis = self.rent_basis
        if basis is RentBasis.PSF_YEAR:
            return self.rent_psf * self.area_sf
        if basis is RentBasis.PSF_MONTH:
            return self.rent_psf * 12.0 * self.area_sf
        if basis is RentBasis.TOTAL_YEAR:
            return self.rent_psf
        if basis is RentBasis.TOTAL_MONTH:
            return self.rent_psf * 12.0
        if basis is RentBasis.UNIT_MONTH:
            occ = self.occupied_units if self.occupied_units is not None else (self.unit_count or 1)
            return self.rent_psf * 12.0 * occ
        if basis is RentBasis.KW_MONTH:
            return self.rent_psf * 12.0 * (self.capacity_kw or 0.0)
        raise ValueError(basis)  # pragma: no cover


OPERATIONS_DEDUCTION_CODES = frozenset({LineCode.VACANCY_LOSS, LineCode.CREDIT_LOSS, LineCode.CONCESSIONS})
"""Revenue deductions: the only operations amounts held as positive magnitudes (every consumer subtracts them).
``avm.validation.ops_checks.DEDUCTION_CODES`` is built from this set."""


class OperationsRow(FileRow):
    """Canonical operations row, long format (C.2).

    ``amount`` keeps the sign printed on the statement (a credit inside a revenue or expense category is negative;
    NOI can be negative), except deduction lines (``vacancy_loss``, ``credit_loss``, ``concessions``), which are
    positive magnitudes that consumers subtract (2026-11-21, "Store negatives as negatives").  The row itself takes
    the absolute value of a deduction amount, so every source (an operations CSV written with ``vacancy_loss``
    -50000 before this rule, a mapping, an OSAR, a MetIQ read) is read the same way.
    """

    period_start: date
    period_end: date
    period_type: PeriodType
    line_code: LineCode
    line_label: str
    section: Section
    amount: float
    recoverable: bool | None = None
    occupancy_pct: float | None = Field(default=None, ge=0, le=1)

    @field_validator("amount")
    @classmethod
    def _deduction_magnitude(cls, v: float, info: Any) -> float:
        return abs(v) if info.data.get("line_code") in OPERATIONS_DEDUCTION_CODES else v

    @model_validator(mode="after")
    def _dates(self) -> "OperationsRow":
        if self.period_end < self.period_start:
            raise ValueError("period_end before period_start")
        return self


class OverrideEntry(Contract):
    """One entry of ``overrides/{loan_id}.yaml`` (C.2). All four audit keys are required."""

    field: str
    value: Any
    reason: str = Field(min_length=10)
    expires: date
    author: str = Field(min_length=1)
    created: date


# ---------------------------------------------------------------- C.3 property.yaml


class CapitalItemSpec(Contract):
    """``property.yaml.capital_items[]``: dated nominal capital spend."""

    date: Date
    amount: float
    description: str


class OriginationSpec(Contract):
    """``property.yaml.origination``."""

    loan_amount: float | None = None
    date: Date | None = None


class PropertyYaml(Contract):
    """``properties/{loan_id}/property.yaml`` (C.3)."""

    loan_id: LoanId
    property_name: str
    address: str
    city: str
    state: str
    zip: str
    cbsa_code: Digits5 | None = None
    property_type: PropertyType
    subtype: str | None = None
    quality_score: float | None = Field(default=None, ge=1, le=5)
    nra_sf: float | None = Field(default=None, gt=0)
    """Building square feet.  Required for every property type but a hotel, whose square footage may be unknown: it is
    then left out, never filled with a room count or a placeholder (2026-11-27)."""
    unit_count: int | None = Field(default=None, ge=1)  # PropertyFacts bounds, so a bad file fails at load
    critical_kw: float | None = Field(default=None, gt=0)
    anchor_owned_sf: float | None = Field(default=None, ge=0)
    year_built: int | None = None
    year_renovated: int | None = None
    fiscal_year_end_month: int = Field(default=12, ge=1, le=12)
    recovery_structure: RecoveryStructure | None = None
    capital_items: tuple[CapitalItemSpec, ...] = ()
    origination: OriginationSpec | None = None

    @model_validator(mode="after")
    def _nra_unless_hotel(self) -> "PropertyYaml":
        if self.nra_sf is None and self.property_type is not PropertyType.HOTEL:
            raise ValueError("nra_sf is required (only a hotel may leave its square footage out)")
        return self


# ---------------------------------------------------------------- C.4 appraisal extract


class MarketRentEntry(Contract):
    """Appraisal market rent for one unit type."""

    unit_type: str
    rent: Sourced[float]


class PublishedDcf(Contract):
    """Appraisal's printed DCF (C.4 ``published_dcf``)."""

    years: tuple[int, ...]
    noi: Sourced[tuple[float, ...]]
    cash_flow: Sourced[tuple[float, ...]]
    reversion: Sourced[float] | None = None
    value: Sourced[float]


class AppraisalExtract(Contract):
    """``origination/appraisal_extract.json`` (C.4). Every leaf value is ``Sourced``.

    Only ``status == reviewed`` extracts may feed a valuation (V-APP-01).
    """

    status: ReviewStatus
    reviewed_by: str | None = None
    reviewed_at: date | None = None
    appraisal_sha256: str
    effective_date: Sourced[date]
    appraiser: Sourced[str]
    value_as_is: Sourced[float]
    value_as_stabilized: Sourced[float] | None = None
    cap_rate: Sourced[float]
    discount_rate: Sourced[float] | None = None
    exit_cap_rate: Sourced[float] | None = None
    noi: Sourced[float]
    noi_basis: NoiBasis
    egi: Sourced[float] | None = None
    base_rent: Sourced[float] | None = None
    recoveries: Sourced[float] | None = None
    other_income: Sourced[float] | None = None
    vacancy_pct: Sourced[float]
    total_opex: Sourced[float] | None = None
    recoverable_opex: Sourced[float] | None = None
    occupancy: Sourced[float]
    market_rent: tuple[MarketRentEntry, ...] = ()
    market_rent_growth: Sourced[float] | None = None
    renewal_probability: Sourced[float] | None = None
    downtime_months: Sourced[float] | None = None
    ti_new: Sourced[float] | None = None
    lc_new: Sourced[float] | None = None
    nra_sf: Sourced[float] | None = None
    """Left out only by a hotel's appraisal that prints no square footage (2026-11-27)."""
    published_dcf: PublishedDcf | None = None
    # recovery terms (additive, I1; feed avm.calibration.recovery AppraisalRecoveryTerms)
    expense_stop_psf: Sourced[float] | None = additive_field(default=None)
    """Blended expense stop, $ per building SF per year."""
    base_year: Sourced[int] | None = additive_field(default=None)
    """Stated base (recovery) year whose expense level is the stop."""
    gross_up_occupancy: Sourced[float] | None = additive_field(default=None)
    """Variable expenses grossed up to this occupancy for recoveries."""
    gross_up_variable_share: Sourced[float] | None = additive_field(default=None)
    admin_fee_pct: Sourced[float] | None = additive_field(default=None)
    """Admin / CAM fee on recoveries (share)."""
    admin_fee_in_recoveries: bool | None = additive_field(default=None)
    """True when the recoveries line already includes the admin fee."""
    mgmt_fee_recoverable: bool | None = additive_field(default=None)

    @model_validator(mode="after")
    def _reviewed_has_reviewer(self) -> "AppraisalExtract":
        if self.status is ReviewStatus.REVIEWED and (not self.reviewed_by or self.reviewed_at is None):
            raise ValueError("reviewed extract needs reviewed_by and reviewed_at")
        return self


# ---------------------------------------------------------------- C.8b OSAR


class OsarMeta(Contract):
    """``standardized/{loan_id}/osar_meta.json`` (C.8b)."""

    statement_date: date
    period_start: date
    period_end: date
    occupancy_pct: float = Field(ge=0, le=1)
    dscr_noi: float | None = None
    dscr_ncf: float | None = None
    servicer: str
    normalized_available: bool
    source_file: str
    file_sha256: str
    mapping_id: str | None = None
    mapping_version: int | None = None


class OsarExtractLine(Contract):
    """One line of a PDF OSAR extract."""

    line_code: LineCode
    period_start: date
    period_end: date
    period_type: PeriodType
    amount: Sourced[float]


class OsarExtract(Contract):
    """``standardized/{loan_id}/osar_extract.json`` for PDF OSARs (C.8b)."""

    status: ReviewStatus
    reviewed_by: str | None = None
    reviewed_at: date | None = None
    osar_sha256: str
    lines: tuple[OsarExtractLine, ...]


# ---------------------------------------------------------------- C.6 mapping YAML


class Fingerprint(Contract):
    """How a canonical file is recognised: its required column names (2026-11-21: only the built-in identity
    mapping remains; any other layout goes to MetIQ)."""

    required_headers: tuple[str, ...] = ()


class ColumnSpec(Contract):
    """Canonical field <- source column (or constant) with a closed transform."""

    source: str | None = None
    const: Any = None
    transform: Transform | None = None
    date_format: str | None = None
    scale: float | None = None

    @model_validator(mode="after")
    def _source_or_const(self) -> "ColumnSpec":
        if (self.source is None) == (self.const is None):
            raise ValueError("exactly one of source or const")
        return self


class MappingProvenance(Contract):
    """Who proposed and approved a mapping."""

    proposed_by: Literal["ai", "human", "system-alias"]
    ai_run_id: str | None = None
    approved_by: str | None = None
    approved_at: date | None = None
    sample_file_sha256: str | None = None
    validation_report: str | None = None


class MappingSpec(Contract):
    """How a canonical file's columns are read (C.6): the built-in identity mapping (``system.{doc_type}.identity``)."""

    mapping_id: str
    version: int = Field(ge=1)
    doc_type: DocType
    status: MappingStatus
    fingerprint: Fingerprint
    columns: dict[str, ColumnSpec] = Field(default_factory=dict)
    vacant_markers: tuple[str, ...] = ()
    transforms_allowed: tuple[Transform, ...] = tuple(Transform)
    provenance: MappingProvenance


class ScheduleStep(Contract):
    """One dated charge of a suite's printed schedule, as the rent roll prints it (2026-11-23, user: "if we have the
    rent schedule from the rent roll, including the recoveries, then we should use those").

    ``kind`` ``rent`` (base rent from ``start``) or ``recovery`` (a fixed recovery charge from ``start``).  ``amount``
    in ``basis`` units for THIS suite (a charge printed for several suites is split by the reader and the split
    explained in ``note``).  ``status``: ``explicit`` (the roll says what it is), ``ambiguous`` (a guess: the suite's
    schedule is not used, the default roll rent and escalation are; ``note`` gives the other reading), ``confirmed``
    (an ambiguous step a person accepted by editing the file)."""

    suite_id: str
    kind: Literal["rent", "recovery"]
    start: Date
    amount: float = Field(ge=0)
    end: Date | None = None
    """The printed last day of the step when the roll prints one: the code bills nothing after it unless a later step
    of the code starts (a lease that ends and a successor lease printed under another code)."""
    code: str | None = None
    """The printed charge code ("RNT", "CAM", "RET"): each code is its own step series (a CAM step replaces the CAM
    charge, not the tax charge); ``None`` = one series for the kind."""
    basis: RentBasis
    status: Literal["explicit", "ambiguous", "confirmed"] = "explicit"
    page: int | None = None
    quote: str | None = None
    note: str | None = None


class ScheduleLeaseEnd(Contract):
    """The date a suite's schedule shows its lease running to when later than the printed expiry (an extension or a
    signed successor lease the expiry column does not show yet)."""

    suite_id: str
    through: Date
    status: Literal["explicit", "ambiguous", "confirmed"] = "explicit"
    quote: str | None = None
    note: str | None = None


class RentSchedule(Contract):
    """``rent_schedule/{loan_id}.json`` beside a batch's rent roll: the printed rent and recovery schedules."""

    format: Literal["avm.rent_schedule.v1"] = "avm.rent_schedule.v1"
    steps: tuple[ScheduleStep, ...] = ()
    lease_through: tuple[ScheduleLeaseEnd, ...] = ()
    source_file: str | None = None
    file_sha256: str | None = None


__all__ = [
    "UNNAMED_TENANT",
    "tenant_key",
    "AppraisalExtract",
    "BATCH_LABEL_PATTERN",
    "CapitalItemSpec",
    "ColumnSpec",
    "Fingerprint",
    "LOAN_ID_PATTERN",
    "LoanRow",
    "MAX_BATCH_LABEL_CHARS",
    "Manifest",
    "MappingProvenance",
    "MappingSpec",
    "MarketRentEntry",
    "OperationsRow",
    "OriginationSpec",
    "OsarExtract",
    "OsarExtractLine",
    "OsarMeta",
    "OverrideEntry",
    "PropertyYaml",
    "PublishedDcf",
    "RentRollRow",
    "RentSchedule",
    "ScheduleLeaseEnd",
    "ScheduleStep",
    "VACANT_TENANT",
    "is_batch_label",
]
