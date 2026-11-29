"""Run configuration (``reference/config/avm.yaml``, C.5) and the engine settings.

The engine may not import ``avm.reference``, so every configuration value the
engine needs reaches it through ``EngineInput.settings`` (a ``Settings``).
``Config`` is the full file model loaded by ``avm.reference.config.load``;
``Config.settings()`` projects it onto ``Settings``.

Defaults are the plan defaults (B.1, B.7, B.10, B.11, B.14, H.2).
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import Field, model_validator

from avm.contracts.base import Contract, additive_field
from avm.contracts.benchmark import ValueBenchmarkSettings
from avm.contracts.loan import LoanSettings
from avm.contracts.enums import (
    Approach,
    DiscountTiming,
    Frequency,
    IndexBasis,
    PropertyType,
    Severity,
    TerminalNoiBasis,
)


class IndexConfig(Contract):
    """NCREIF indexing parameters (B.10, B.11, H.1)."""

    basis: IndexBasis = IndexBasis.MVI
    """NCREIF MVI (user decision, STEP C); a series without MVI falls back to capital_return, shown on
    ``IndexResult.basis`` and the Indexing tab's configured-basis row."""
    min_prop_count: int = 20
    sigma_base: float = 0.05
    sigma_per_year: float = 0.02
    sigma_cap: float = 0.25
    """``sigma_*``: retired 2026-11-21 with the valuation range (user: "remove low and high").  Accepted and
    ignored, like ``ai.redact_numbers``: they sit in ``EngineInput.settings`` and so in every ``input_hash``."""
    max_lag_quarters: int = 2
    embed_series: bool = False


def excel_round(x: float, digits: int = 0) -> float:
    """Excel ``ROUND(x, digits)``: halves away from zero (user decision), on the decimal value Excel holds.

    Excel keeps 15 significant digits, so the float is read as its 15-significant-digit decimal
    (``2.675 -> 2.68``, ``-2.5 -> -3``, ``1235 at -1 -> 1240``) rather than its exact binary
    value (which would make ``2.675`` a hair below the tie). This is the single Python
    implementation of the workbook's ``ROUND``; the engine bridge and ``RoundingConfig`` use it.
    Non-finite input is returned unchanged; ``-0.0`` is normalised to ``0.0``.
    """
    x = float(x)
    if not math.isfinite(x):
        return x
    d = Decimal(format(x, ".15g"))
    r = abs(d).quantize(Decimal(1).scaleb(-int(digits)), rounding=ROUND_HALF_UP)
    return float(r if d >= 0 else -r) + 0.0


class RoundingConfig(Contract):
    """Presentation rounding (B.1, H.2 #13): Excel ``ROUND(x, -3)`` at or above $1m, else ``-2``
    (halves away from zero, ``excel_round``)."""

    threshold: float = 1_000_000.0
    digits_at_or_above: int = -3
    digits_below: int = -2

    def round_value(self, x: float) -> float:
        """Rounded presentation value of a dollar amount."""
        digits = self.digits_at_or_above if abs(x) >= self.threshold else self.digits_below
        return excel_round(x, digits)


class ConfidenceDeduction(Contract):
    """``confidence_deductions`` row: a flag reduces one approach's confidence (B.11)."""

    flag_code: str
    approach: Approach
    deduction: float = Field(ge=0.0, le=1.0)


class RuleSetting(Contract):
    """Per-rule override in ``validation:`` (C.5)."""

    severity: Severity | None = None
    threshold: float | None = None
    threshold_low: float | None = additive_field(default=None)
    """Lower edge of a band rule (V-IN-50: default 0.70); ``threshold`` is its upper edge. Left out of the dump when unset,
    so no existing config hash moves (2026-11-25 review)."""


AI_BACKEND_KEYS = ("replay_dir", "effort", "effort_by_template", "model_by_template", "max_tokens", "fallbacks",
                   "timeout", "use_batch", "batch_poll_seconds", "batch_max_wait_seconds")
"""``ai:`` keys read raw by the AI backends (``avm.ai.backends``), not part of ``Config``.

``avm.reference.config`` drops them before validating ``Config``, so a config that sets
one still loads for valuation and its ``config_hash`` does not depend on them.
"""


class AiSettings(Contract):
    """``ai:`` block (E.2, H.2 #10). Batch runs never call a provider."""

    enabled: bool = False
    backend: str = "null"
    redact_numbers: bool = False
    allow_document_text: bool = False
    store_requests: bool = True
    model: str | None = additive_field(default=None)
    """Provider model id (offline AI commands only; no default id, E.2). Additive, I1."""


class RecoveryCalibrationSettings(Contract):
    """``recovery_calibration:`` block (avm.calibration.recovery tolerances; additive, I1).

    The tolerances that decide the REC-* / V-IN-42..44 flags.  Every other
    ``RecoveryCalibrationConfig`` threshold may be given in ``other`` (same
    key names; validated by ``RecoveryCalibrationConfig.from_mapping``).
    """

    enabled: bool = True
    appraisal_eff_tolerance_rel: float = Field(default=0.15, ge=0)
    appraisal_stop_tolerance_rel: float = Field(default=0.15, ge=0)
    eff_band_net: tuple[float, float] = (0.30, 1.05)
    eff_band_base_year: tuple[float, float] = (0.0, 0.60)
    drift_alpha: float = Field(default=0.01, gt=0, lt=1)
    other: dict[str, float | int | str | bool] = Field(default_factory=dict)

    def as_mapping(self) -> dict[str, object]:
        """Keys for ``RecoveryCalibrationConfig.from_mapping``."""
        out: dict[str, object] = dict(self.other)
        out.update(
            appraisal_eff_tolerance_rel=self.appraisal_eff_tolerance_rel,
            appraisal_stop_tolerance_rel=self.appraisal_stop_tolerance_rel,
            eff_band_net=tuple(self.eff_band_net),
            eff_band_base_year=tuple(self.eff_band_base_year),
            drift_alpha=self.drift_alpha,
        )
        return out


def _w(dcf: float, cap: float, index: float) -> dict[Approach, float]:
    return {Approach.DCF: dcf, Approach.CAP: cap, Approach.INDEX: index}


DEFAULT_WEIGHTS: dict[PropertyType, dict[Approach, float]] = {
    PropertyType.OFFICE: _w(0.30, 0.40, 0.30),
    PropertyType.INDUSTRIAL: _w(0.30, 0.40, 0.30),
    PropertyType.RETAIL: _w(0.30, 0.40, 0.30),
    PropertyType.MALL: _w(0.30, 0.40, 0.30),
    PropertyType.DATA_CENTER: _w(0.30, 0.40, 0.30),
    PropertyType.MULTIFAMILY: _w(0.30, 0.40, 0.30),
    PropertyType.SELF_STORAGE: _w(0.30, 0.40, 0.30),
    PropertyType.SENIORS: _w(0.30, 0.40, 0.30),
    PropertyType.HOTEL: _w(0.55, 0.45, 0.00),  # no NCREIF hotel index (user, 2026-11-27): index weight 0
    PropertyType.OTHER: _w(0.30, 0.40, 0.30),  # H.2 #16: treated like a net-leased type
}
"""Base weights dcf/cap/index by type (B.14 table).  30% DCF, 40% direct cap, 30% index for every type with an
index approach (user, 2026-11-28); hotel keeps no index weight."""

DEFAULT_CONFIDENCE_DEDUCTIONS: tuple[ConfidenceDeduction, ...] = (
    ConfidenceDeduction(flag_code="V-IN-24", approach=Approach.DCF, deduction=0.10),
    ConfidenceDeduction(flag_code="V-IN-24", approach=Approach.CAP, deduction=0.10),
    ConfidenceDeduction(flag_code="V-IN-36", approach=Approach.DCF, deduction=0.20),
    ConfidenceDeduction(flag_code="V-IN-32", approach=Approach.INDEX, deduction=0.30),
    ConfidenceDeduction(flag_code="V-APP-01", approach=Approach.INDEX, deduction=1.00),
)
"""Examples listed in B.11; NOI_ip <= 0 setting cap confidence to 0 is engine logic."""


class Settings(Contract):
    """Engine settings carried on ``EngineInput.settings`` (C.9)."""

    frequency: Frequency = Frequency.ANNUAL
    hold_years: int = Field(default=10, ge=1, le=30)
    discount_timing: DiscountTiming = DiscountTiming.END
    terminal_noi_basis: TerminalNoiBasis = TerminalNoiBasis.FORWARD
    cap_noi_net_of_reserves: bool = False
    range_step_bp: float = 50.0
    min_range: float = 0.05
    """``range_step_bp`` / ``min_range``: retired 2026-11-21 with the valuation range.  Accepted and ignored; kept
    because they are part of every ``input_hash`` (removing them would void every review sign-off)."""
    index: IndexConfig = IndexConfig()
    rounding: RoundingConfig = RoundingConfig()
    recoveries_t12_ratio: bool = additive_field(default=False)
    """Run setting (2026-11-23, user): ``True`` projects recoveries at the trailing-12 ratio, recoveries / operating
    expenses excluding the management fee (per occupied share), on every fixed expense line, instead of the modeled
    recovery structure and calibration (rent-roll terms, stops, tenant by tenant, taxes on their own).  Leased kernels
    only."""
    cap_noi_source: Literal["osar", "operating_statement"] = additive_field(default="operating_statement")
    """NOI the direct cap capitalizes (user, 2026-11-27): ``osar`` = the most recent OSAR trailing 12 months NOI,
    ``operating_statement`` = the latest operating statement trailing 12 months (the engine's base period when it is
    the latest).  Per run from the Value a Loan page (manifest ``cap_noi_source``)."""
    hold_extension_noi_drop: float | None = additive_field(default=None, ge=0.0, le=1.0)
    """Run setting (2026-11-24, user): when the forward year's NOI (the year after the hold, the one capitalized at
    exit) is more than this share below the final hold year's NOI, the hold is extended by one year, so a big
    rollover in that year sits inside the hold and the exit is priced on the year after it.  ``None`` = off (inputs
    prepared before the setting existed); ``Config`` gives 0.30.  Forward terminal basis only; extended once."""

    @model_validator(mode="after")
    def _timing(self) -> "Settings":
        if self.discount_timing is DiscountTiming.MONTHLY:
            raise ValueError("discount_timing 'monthly' is for dcf.value parity replay only")
        return self


class MarketRentSettings(Contract):
    """``market_rent:`` block (plan 3.7, 3.6; P3, additive). Left out of ``config_hash`` while at the defaults."""

    from_appraisal: bool = False
    """Toggle: the appraisal's MLA market rent, grown by the uploaded rent index, beats the library (default off)."""
    max_appraisal_age_years: int = Field(default=10, ge=1, le=30)
    """Oldest appraisal whose market rent the indexed path grows forward (Q6). The 3-year cap stays for the forecast gap fill."""
    warn_appraisal_age_years: int = Field(default=5, ge=1, le=30)
    min_obs: int = Field(default=20, ge=1)
    """RESERVED: read by nothing (2026-11-25 review).  The NCREIF cut's minimum observation count is not applied from
    this setting; kept so that ``avm.yaml`` files that set it still load (``extra`` keys are refused)."""
    max_extension_quarters: int = Field(default=2, ge=0)
    factor_band: tuple[float, float] = (0.60, 2.00)
    embed_series: bool = False
    """RESERVED: read by nothing (2026-11-25 review).  Quarterly index values are NOT withheld by this setting; the
    series stays in the output, which is what the code has always done.  The licence switch is ``index.embed_series``
    (``IndexConfig``).  Kept so that ``avm.yaml`` files that set it still load."""


class MlaSettings(Contract):
    """``mla:`` block (appraisal MLA v2, plan 2026-11-26; additive). Left out of ``config_hash`` while at the defaults."""

    leasing_terms_from_appraisal: bool = False
    """Toggle: the appraisal's leasing terms per matched profile (renewal probability, downtime, term, TI, LC, free
    rent, escalation, renewal rent adjustment, absorption) beat the library.  Separate from
    ``market_rent.from_appraisal`` (default off)."""
    mla_mode: Literal["by_suite", "average"] = "by_suite"
    """``by_suite``: each suite takes its matched profile.  ``average``: one appraisal average per space type.  The
    other mode is always run as a cross-check (value difference recorded; V-IN-58 when it exceeds the warn pct)."""
    mla_mode_crosscheck_warn_pct: float = Field(default=0.05, ge=0.0, le=1.0)


class Config(Contract):
    """Full ``config/avm.yaml`` (C.5)."""

    hold_years: int = 10
    frequency: Frequency = Frequency.ANNUAL
    discount_timing: DiscountTiming = DiscountTiming.END
    terminal_noi_basis: TerminalNoiBasis = TerminalNoiBasis.FORWARD
    cap_noi_net_of_reserves: bool = False
    range_step_bp: float = 50.0
    min_range: float = 0.05
    hold_extension_noi_drop: float | None = additive_field(default=0.30, ge=0.0, le=1.0)
    """See ``Settings.hold_extension_noi_drop``; ``null`` in ``avm.yaml`` turns it off."""
    loan: LoanSettings = additive_field(default_factory=LoanSettings)
    """Loan-schedule settings (docs/LOAN_SCHEDULE_PLAN.md 2.3); left out of ``config_hash`` while at the defaults."""
    index: IndexConfig = IndexConfig()
    weights: dict[PropertyType, dict[Approach, float]] = Field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    confidence_deductions: tuple[ConfidenceDeduction, ...] = DEFAULT_CONFIDENCE_DEDUCTIONS
    validation: dict[str, RuleSetting] = Field(default_factory=dict)
    rounding: RoundingConfig = RoundingConfig()
    ai: AiSettings = AiSettings()
    recovery_calibration: RecoveryCalibrationSettings = Field(default_factory=RecoveryCalibrationSettings)
    market_rent: MarketRentSettings = additive_field(default_factory=MarketRentSettings)
    """Indexed appraisal market rent settings (plan 3.6-3.7, P3); left out of ``config_hash`` at the defaults."""
    mla: MlaSettings = additive_field(default_factory=MlaSettings)
    """Appraisal MLA leasing-terms settings (plan 2026-11-26); left out of ``config_hash`` at the defaults."""
    value_benchmark: ValueBenchmarkSettings = additive_field(default_factory=ValueBenchmarkSettings)
    """NCREIF value benchmark settings (docs/VALUE_BENCHMARK_PLAN.md 5.1); left out of ``config_hash`` at the defaults."""

    def settings(self) -> Settings:
        """Project onto the engine ``Settings``."""
        return Settings(
            frequency=self.frequency,
            hold_years=self.hold_years,
            discount_timing=self.discount_timing,
            terminal_noi_basis=self.terminal_noi_basis,
            cap_noi_net_of_reserves=self.cap_noi_net_of_reserves,
            range_step_bp=self.range_step_bp,
            min_range=self.min_range,
            hold_extension_noi_drop=self.hold_extension_noi_drop,
            index=self.index,
            rounding=self.rounding,
        )


__all__ = [
    "AiSettings",
    "Config",
    "ConfidenceDeduction",
    "DEFAULT_CONFIDENCE_DEDUCTIONS",
    "DEFAULT_WEIGHTS",
    "IndexConfig",
    "RecoveryCalibrationSettings",
    "RoundingConfig",
    "RuleSetting",
    "Settings",
    "excel_round",
]
