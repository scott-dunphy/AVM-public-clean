"""Schema of a parity fixture, ``tests/parity/fixtures/{id}.yaml`` (plan G, WP8).

A fixture is a transcription of one published appraisal DCF from a primary filing.
The plan's keys (``id, source_url, accession, property_type, valuation_date,
analysis_start, tier, published{...}, rent_roll[], opex_year1{}, market{},
opendcf_reference_value``) keep their names and nesting so WP8b reads them as
given.  Keys added by WP8a for the transcription record:

``name``                 property name as printed
``source``               local copy (``file`` in ``tests/parity/source/``, its
                         ``sha256``), ``pages`` (1-based PDF pages holding every
                         transcribed figure; required for PDF sources), a human
                         ``locator``, appraiser and DCF software as printed
``fiscal_year_end_month`` month the appraisal's projection years end
``published.exit_cap_decimals``  decimals of the printed exit cap percent
``published.noi_terminal`` printed forward NOI, only when the annual NOI row
                         does not print the year after the hold
``published.value_basis`` which printed number ``value`` is (matrix cell, ...)
``published.concluded_value`` the rounded opinion printed for the approach
``published.cross_check`` printed figures kept for checks only (e.g. a printed
                         resale when the fixture is routed through forward NOI)
``published.value_matrix`` other printed matrix cells
``assumptions``          property-level DCF assumptions as printed
``evidence``             every scalar figure used, with its exact printed form
``errata``               printing errors found in the source
``unconfirmed``          figures left null because the source does not confirm them
``replay``               documented reason when the printed cash flows do not
                         replay to ``value`` under the plain conventions

Money is whole dollars as printed; deductions in ``annual`` series are positive
magnitudes except ``cash_flow`` and ``noi``, which keep their printed sign.
Rates are decimal fractions (``0.1025``).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from avm.contracts import (
    DiscountTiming,
    LineCode,
    PropertyType,
    RecoveryStructure,
    RentBasis,
    RentRollRow,
    TerminalNoiBasis,
)

ACCESSION_PATTERN = r"^\d{10}-\d{2}-\d{6}$"

ANNUAL_SERIES = (
    "noi", "cash_flow", "base_rent", "recoveries", "ti", "lc",
    "potential_gross_revenue", "other_income", "vacancy", "credit_loss", "egi",
    "opex", "reserves", "capital_items", "capital",
)  # fmt: skip
"""Allowed keys of ``published.annual``.  ``capital`` = total leasing and capital
costs printed between NOI and cash flow (TI + LC + reserves + capital items)."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class SourceRecord(_Strict):
    authority: Literal["SEC", "TASE"]
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pages: list[int] | None = None
    locator: str
    form: str | None = None
    exhibit: str | None = None
    appraiser: str | None = None
    software: str | None = None


class Evidence(_Strict):
    field: str
    printed: str
    page: int | None = None
    note: str | None = None


class MatrixCell(_Strict):
    discount_rate: float
    exit_cap: float | None = None
    value: float


class Published(_Strict):
    value: float = Field(gt=0)
    value_basis: str
    concluded_value: float | None = None
    discount_rate: float = Field(gt=0, lt=1)
    discount_rate_decimals: int = Field(ge=0, le=4)
    exit_cap: float | None = Field(default=None, gt=0, lt=1)
    exit_cap_decimals: int | None = Field(default=None, ge=0, le=4)
    selling_cost: float | None = Field(default=None, ge=0, lt=1)
    reversion_net: float | None = None
    noi_terminal: float | None = None
    hold_years: int = Field(ge=1, le=20)
    timing: DiscountTiming
    terminal_basis: TerminalNoiBasis
    annual: dict[str, list[float | None]]
    cross_check: dict[str, Any] = Field(default_factory=dict)
    value_matrix: list[MatrixCell] = Field(default_factory=list)

    @field_validator("annual")
    @classmethod
    def _annual_keys(cls, v: dict[str, list[float | None]]) -> dict[str, list[float | None]]:
        unknown = set(v) - set(ANNUAL_SERIES)
        if unknown:
            raise ValueError(f"unknown annual series {sorted(unknown)}; allowed {ANNUAL_SERIES}")
        for key in ("noi", "cash_flow"):
            if key not in v or not v[key] or any(x is None for x in v[key]):
                raise ValueError(f"annual.{key} is required and complete")
        return v

    @model_validator(mode="after")
    def _terminal_path(self) -> Published:
        n = self.hold_years
        if len(self.annual["cash_flow"]) != n:
            raise ValueError(f"annual.cash_flow has {len(self.annual['cash_flow'])} values, hold_years={n}")
        for key, series in self.annual.items():
            if len(series) not in (n, n + 1):
                raise ValueError(f"annual.{key} must have hold_years or hold_years+1 values")
        if (self.exit_cap is None) != (self.exit_cap_decimals is None):
            raise ValueError("exit_cap and exit_cap_decimals go together")
        if self.reversion_net is not None:
            if self.noi_terminal is not None:
                raise ValueError("exactly one terminal path: reversion_net or forward NOI + exit_cap")
        else:
            if self.exit_cap is None:
                raise ValueError("without reversion_net the fixture needs exit_cap")
            if self.terminal_noi() is None:
                raise ValueError("without reversion_net the fixture needs the terminal NOI")
        if self.timing is DiscountTiming.MONTHLY and self.reversion_net is None and self.exit_cap is None:
            raise ValueError("monthly fixtures need a terminal")
        return self

    def terminal_noi(self) -> float | None:
        """NOI capitalized at exit for the forward-NOI path (None when routed via reversion_net)."""
        if self.reversion_net is not None:
            return None
        if self.noi_terminal is not None:
            return self.noi_terminal
        noi = self.annual["noi"]
        n = self.hold_years
        if self.terminal_basis is TerminalNoiBasis.FORWARD:
            return noi[n] if len(noi) > n else None
        return noi[n - 1]


class MarketEntry(BaseModel):
    """Appraisal's leasing assumptions for one unit type.  Listed keys are the
    common ones; anything else the report prints may be added (extra allowed)."""

    model_config = ConfigDict(extra="allow", frozen=True, allow_inf_nan=False)

    market_rent: float | None = None
    rent_basis: RentBasis | None = None
    market_rent_growth: list[float] | float | None = None
    renewal_prob: float | None = Field(default=None, ge=0, le=1)
    downtime_months: float | None = None
    term_years: float | None = None
    free_rent_new_months: float | None = None
    free_rent_renewal_months: float | None = None
    ti_new_psf: float | None = None
    ti_renewal_psf: float | None = None
    lc_new_pct: float | None = None
    lc_renewal_pct: float | None = None
    escalation_pct: float | None = None
    recovery_type: RecoveryStructure | None = None
    notes: str | None = None


class Fixture(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    source_url: str = Field(pattern=r"^https://")
    accession: str | None
    source: SourceRecord
    property_type: PropertyType
    valuation_date: date
    analysis_start: date
    fiscal_year_end_month: int | None = Field(default=None, ge=1, le=12)
    tier: Literal["A", "B"]
    published: Published
    rent_roll: list[RentRollRow] = Field(default_factory=list)
    superseded_suites: list[str] = Field(default_factory=list)
    """suite_ids of printed leases replaced by another row for the same space (relocations);
    excluded from the rent-roll area total."""
    rent_check_waiver: str | None = None
    """Why the rent roll's annual contract rent cannot be compared with year-1 base rent."""
    nra_sf: float | None = None
    unit_count: int | None = None
    opex_year1: dict[LineCode, float] = Field(default_factory=dict)
    opex_year1_components: dict[LineCode, list[float]] = Field(default_factory=dict)
    """Printed lines summed into one ``opex_year1`` code (each found in the source; sum must equal)."""
    market: dict[str, MarketEntry] = Field(default_factory=dict)
    assumptions: dict[str, Any] = Field(default_factory=dict)
    evidence: list[Evidence]
    errata: list[str] = Field(default_factory=list)
    unconfirmed: list[str] = Field(default_factory=list)
    replay: dict[str, str] | None = None
    derived: dict[str, str] = Field(default_factory=dict)
    """Figures not printed as such but obtained by +/- of printed figures, keyed by dotted path
    (e.g. ``published.annual.cash_flow[9]: "35,678,451 - 33,716,055"``).  Each operand must be
    found in the source and the expression must equal the fixture value."""
    notes: list[str] = Field(default_factory=list)
    opendcf_reference_value: float | None = None

    @model_validator(mode="after")
    def _rules(self) -> Fixture:
        import re

        if self.source.authority == "SEC":
            if self.accession is None or not re.match(ACCESSION_PATTERN, self.accession):
                raise ValueError("SEC fixtures need an accession number NNNNNNNNNN-NN-NNNNNN")
        if self.source.file.endswith(".pdf") and not self.source.pages:
            raise ValueError("PDF sources must list the pages holding the transcribed figures")
        if abs((self.analysis_start - self.valuation_date).days) > 366:
            raise ValueError("analysis_start more than a year from the valuation date")
        # analysis_start may precede the date of value: appraisers often start the
        # software cash flow at the fiscal month containing or before it (Royal Ridge).
        p = self.published
        required = ["published.value", "published.discount_rate"]
        required += ["published.exit_cap"] if p.exit_cap is not None else []
        required += ["published.selling_cost"] if p.selling_cost else []
        required += ["published.reversion_net"] if p.reversion_net is not None else []
        required += ["published.noi_terminal"] if p.noi_terminal is not None else []
        have = {e.field for e in self.evidence}
        missing = [f for f in required if f not in have]
        if missing:
            raise ValueError(f"evidence missing for {missing}")
        for code, parts in self.opex_year1_components.items():
            if code not in self.opex_year1 or abs(sum(parts) - self.opex_year1[code]) > 0.5:
                raise ValueError(f"opex_year1_components[{code}] must sum to opex_year1[{code}]")
        if self.tier == "B":
            if not self.rent_roll:
                raise ValueError("Tier B fixtures need the published rent roll")
            if not self.market:
                raise ValueError("Tier B fixtures need the appraisal's market leasing assumptions")
            if not self.opex_year1:
                raise ValueError("Tier B fixtures need year-1 expenses")
            if "recoveries" not in p.annual and "recoveries" not in self.unconfirmed:
                raise ValueError("Tier B fixtures need annual.recoveries (or list it as unconfirmed)")
        return self
