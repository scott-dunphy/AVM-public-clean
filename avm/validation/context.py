"""What input rules (D.1) look at.

``InputContext`` holds only contract types and plain values, so validation
never depends on ``avm.ingest`` (ingest builds the context and calls the
runner).  Every field is optional: a rule whose data is absent stays silent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from avm.contracts import (
    AppraisalExtract,
    Assumptions,
    BasePeriod,
    FieldCatalog,
    IndexSeries,
    MappingSpec,
    OperationsRow,
    OpexLine,
    OsarExtract,
    PropertyType,
    PropertyYaml,
    RecoveryCalibration,
    RentRollRow,
    UnitTypeRow,
    ValidationFlag,
)


@dataclass
class InputContext:
    loan_id: str | None = None
    as_of: date | None = None
    hold_years: int = 10
    # files (V-IN-01..03a, 07)
    has_rent_roll: bool | None = None
    has_operations: bool | None = None
    has_osar: bool | None = None  # usable OSAR (xlsx via mapping, or reviewed PDF extract)
    standardization_flags: list[ValidationFlag] = field(default_factory=list)
    mappings_used: list[MappingSpec] = field(default_factory=list)
    # property (V-IN-04, 05)
    property_yaml: PropertyYaml | None = None
    property_yaml_present: bool | None = None
    registered_types: frozenset[str] | None = None
    cbsa_code: str | None = None  # after ZIP resolution
    kernel: str | None = None  # "leased" | "unit"
    # rent roll
    rent_roll: list[RentRollRow] = field(default_factory=list)
    rent_roll_locators: list[str | None] = field(default_factory=list)
    rent_roll_source: str | None = None
    rent_roll_date: date | None = None
    nra: float | None = None
    nra_from_rent_roll: bool = False  # assemble.effective_nra replaced the NRA with the roll's larger total area
    # operations
    operations: list[OperationsRow] = field(default_factory=list)
    operations_source: str | None = None
    base_period: BasePeriod | None = None
    statement_occupancy: float | None = None
    rent_roll_occupancy: float | None = None
    opex_lines: list[OpexLine] = field(default_factory=list)
    quantity: float | None = None  # NRA SF or units for per-quantity checks
    recovery: RecoveryCalibration | None = None
    recovery_structure: str | None = None
    osar_extract: OsarExtract | None = None
    # history recovery calibration warnings with a D code (V-IN-42..44; I1):
    # (d_code, severity, message, observed, threshold)
    recovery_warnings: list[tuple[str, str, str, float | None, float | None]] = field(default_factory=list)
    # library / NCREIF
    assumptions: Assumptions | None = None
    catalog: FieldCatalog | None = None
    unresolved_fields: list[str] = field(default_factory=list)
    # unit_type -> contracts.MarketRentSource value (library|appraisal_grown|rent_roll_market|recent_in_place|all_in_place|in_place)
    market_rent_source: dict[str, str] = field(default_factory=dict)
    unit_mix: list[UnitTypeRow] = field(default_factory=list)  # unit kernels; V-IN-50 reads the rent-roll market rows of unit kernels
    market_rent_warnings: list[str] = field(default_factory=list)  # printed roll market rents not used (V-IN-49)
    market_basis_warnings: list = field(default_factory=list)  # BasisFlag(code, unit, message, source_file): indexed appraisal market rent (V-IN-51..53)
    series: IndexSeries | None = None
    series_expected: bool = False  # an origination exists, so the index approach needs a series
    q0: int | None = None
    # hotel (V-IN-60..65, 2026-11-27): (d_code, severity, message, observed, threshold) from avm.ingest.hotel, and the
    # room revenue figures V-IN-62 compares (implied_room_revenue, room_revenue, statement_room_revenue)
    hotel_warnings: list[tuple[str, str, str, float | None, float | None]] = field(default_factory=list)
    hotel_facts: dict[str, float] = field(default_factory=dict)
    # overrides (V-IN-37, 40, 41)
    override_flags: list[ValidationFlag] = field(default_factory=list)
    # appraisal
    extract: AppraisalExtract | None = None
    extract_present: bool | None = None
    pdf_sha256: str | None = None


@dataclass
class AiRequest:
    """An offline AI call about to be made (V-AI-02; decision 5a)."""

    kind: str  # "extraction"
    loan_id: str | None = None
    file_sha256: str | None = None
    existing_extract_status: str | None = None  # status of the stored extract for this sha, if any
    existing_extract_sha256: str | None = None
    property_type: PropertyType | None = None


__all__ = ["AiRequest", "InputContext"]
