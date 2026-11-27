"""Recovery and base-year stop calibration without leases.

Infers the recovery structure of a leased property from its operating history
(quarterly / annual statements, OSAR normalized years as fallback), cross-checks
it against the origination appraisal, and projects recoveries forward with stop
resets at the rollover dates implied by the current rent roll.

Model (all amounts annualised; ``x`` per building SF, ``y`` per leased SF)::

    x_t = (12/months_t) * RecOpexGrossed_t / NRA
    y_t = (12/months_t) * PassThroughRecoveries_t / (occ_t * NRA)
    y_t = b * x_t + a          a = -b * S_eff

NNN / efficiency: ``a = 0`` and ``b = e``.  Base-year stop: ``a < 0``,
``S_eff = -a / b``.  Gross: ``y = 0``.

Primary estimate is always the history; the appraisal is a cross-check and a
fallback for an unidentified stop.  Every number carries its source in
``RecoveryCalibrationRecord.sources``.  See ``docs/RECOVERIES.md``.

Only ``avm.contracts`` and the standard library are imported.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from avm.contracts import (
    AppraisalExtract,
    LineCode,
    OperationsRow,
    PeriodType,
    Provenance,
    RecoveryCalibration,
    RecoveryCalibrationSettings,
    RecoverySource,
    RecoveryStructure,
    RentRollRow,
    Section,
    Severity,
    SourceType,
    ValidationFlag,
    add_months,
    fiscal_year_bounds,
    period_length_months,
)
from avm.contracts.inputs import EFF_MAX, EFF_MIN
from avm.calibration._stats import WlsFit, f_sf, mean, stdev, t_sf2, wls

# ---------------------------------------------------------------- constants

METHOD_GROSS = "gross"
METHOD_NET = "net_efficiency"
METHOD_BASE_YEAR = "base_year_stop"
METHOD_BASE_YEAR_APPRAISAL = "base_year_appraisal_stop"
METHOD_EFF_STOP_UNIDENTIFIED = "efficiency_stop_unidentified"
METHOD_EFF_CAP = "efficiency_cap_suspected"
METHOD_INSUFFICIENT = "insufficient_data"

STOP_IDENTIFIED = "identified"
STOP_ABSENT = "absent"
STOP_UNIDENTIFIED = "unidentified"
STOP_APPRAISAL = "appraisal"
STOP_NOT_APPLICABLE = "not_applicable"

# Warning codes.  Plan D has no rule for drift, caps, appraisal variance of
# recoveries or admin fees, so named codes are used; ``d_rule_code`` carries
# the plan-D code where one genuinely applies (V-IN-20, V-IN-21, V-IN-24).
W_NO_RECOVERY = "REC-NO-RECOVERY"
W_STOP_UNIDENTIFIED = "REC-STOP-UNIDENTIFIED"
W_STOP_FROM_APPRAISAL = "REC-STOP-FROM-APPRAISAL"
W_STOP_DRIFT = "REC-STOP-DRIFT"
W_CAP = "REC-CAP-PROBABLE"
W_CAP_OR_DRIFT = "REC-CAP-OR-DRIFT"
W_APPRAISAL_VARIANCE = "REC-APPRAISAL-VARIANCE"
W_PERIOD_EXCLUDED = "REC-PERIOD-EXCLUDED"
W_MISSING_QUARTER = "REC-MISSING-QUARTER"
W_ANNUAL_NOT_TIED = "REC-ANNUAL-NOT-TIED"
W_ADMIN_FEE = "REC-ADMIN-FEE-SEPARATED"
W_ADMIN_FEE_RATE = "REC-ADMIN-FEE-RATE-MISMATCH"
W_MGMT_FEE = "REC-MGMT-FEE-RECOVERABLE"
W_INSUFFICIENT = "REC-INSUFFICIENT-HISTORY"
W_YEAR_MISALIGNED = "REC-YEAR-MISALIGNED"
W_EFF_BAND = "REC-EFF-OUT-OF-BAND"
W_CENSORED = "REC-CENSORED"
W_STRUCTURE = "REC-STRUCTURE-DISAGREES"
W_OSAR = "REC-OSAR-FALLBACK"
W_KINK = "REC-BASE-YEAR-IN-FIT"
W_OSAR_POOLED = "REC-OSAR-POOLED"

WARNING_CODES: dict[str, str] = {
    W_NO_RECOVERY: "No recovery income in the history: gross / no recovery structure (not an error).",
    W_STOP_UNIDENTIFIED: "Base-year stop cannot be estimated from the history (flat expenses, too few periods or a suspected cap).",
    W_STOP_FROM_APPRAISAL: "History cannot identify the stop; the appraisal's stated stop is used instead.",
    W_STOP_DRIFT: "The effective stop shifted during the history (base years reset as leases rolled).",
    W_CAP: "Recoveries grew slower than expenses in high-growth years: a probable expense cap; no stop is fitted.",
    W_CAP_OR_DRIFT: "A level shift in recoveries could be a cap or a stop reset; the rent roll has no lease starts to tell them apart.",
    W_APPRAISAL_VARIANCE: "Calibrated recovery ratio or stop differs from the appraisal by more than the configured tolerance.",
    W_PERIOD_EXCLUDED: "A statement period was excluded from the calibration (reason recorded).",
    W_MISSING_QUARTER: "A quarter is missing from the statement sequence; it is not filled.",
    W_ANNUAL_NOT_TIED: "An annual statement does not tie to the sum of its quarters; the annual is excluded.",
    W_ADMIN_FEE: "An administrative fee inside recoveries was separated before calibration.",
    W_ADMIN_FEE_RATE: "Admin fee shown on the statement implies a different rate than the appraisal states.",
    W_MGMT_FEE: "The appraisal says the management fee is recoverable; it is still kept out of the pool (engine B.5 pool has no fee, PLAN H.3).",
    W_INSUFFICIENT: "Too little usable history for the regression; efficiency only.",
    W_YEAR_MISALIGNED: "Annual statements cover fiscal years that straddle recovery years and cannot be realigned without quarters.",
    W_EFF_BAND: "Calibrated efficiency is outside the plan V-IN-24 band for the structure.",
    W_CENSORED: "Periods with zero recoveries (expenses at or below the stop) were left out of the linear fit.",
    W_STRUCTURE: "History-implied structure differs from property.yaml / rent roll; history is used.",
    W_OSAR: "No usable actual statements; OSAR normalized periods were used.",
    W_OSAR_POOLED: "OSAR normalized periods added to the recovery calibration where no operating statement period covers them (user, 2026-11-27).",
    W_KINK: "Base-year periods of newly started leases had to stay in the fit; the stop may be biased and its SE understated.",
}


_REIMB_CODES = frozenset({LineCode.EXPENSE_REIMBURSEMENT, LineCode.ADMIN_FEE_REIMBURSEMENT})

DEFAULT_RECOVERABLE: dict[str, bool] = {
    "real_estate_taxes": True,
    "insurance": True,
    "utilities": True,
    "repairs_maintenance": True,
    "payroll": True,
    "janitorial": True,
    "other_opex": True,
    "general_admin": False,
    "marketing": False,
    "dietary": False,
    "power": False,
    "management_fee": False,
}
FIXED_LINES_FOR_GROSS_UP = {"real_estate_taxes", "insurance"}
OPEX_LINE_CODES = set(DEFAULT_RECOVERABLE)


# ---------------------------------------------------------------- inputs


_SETTINGS = RecoveryCalibrationSettings()


@dataclass(frozen=True)
class RecoveryCalibrationConfig:
    """Thresholds. Load from the ``recovery_calibration:`` block of ``config/avm.yaml``
    with :meth:`from_mapping` (the ``Config`` contract has no such block yet)."""

    min_fit_points: int = 6
    min_x_cv: float = 0.01
    max_stop_rel_se: float = 0.25
    t_crit: float = 2.5
    gross_threshold: float = 0.02
    tie_tolerance: float = 0.005
    censor_share: float = 0.02
    # the defaults the avm.yaml ``recovery_calibration:`` block exposes come from its contract (one source)
    appraisal_eff_tolerance_rel: float = _SETTINGS.appraisal_eff_tolerance_rel
    appraisal_stop_tolerance_rel: float = _SETTINGS.appraisal_stop_tolerance_rel
    eff_band_net: tuple[float, float] = _SETTINGS.eff_band_net
    eff_band_base_year: tuple[float, float] = _SETTINGS.eff_band_base_year
    drift_alpha: float = _SETTINGS.drift_alpha
    drift_min_shift_psf: float = 0.15
    drift_min_shift_rel: float = 0.03
    min_segment_points: int = 4
    max_breaks: int = 3
    lease_start_match_months: float = 6.0
    lease_start_min_share: float = 0.05
    cap_growth_min: float = 0.06
    rolling_window: int = 8
    fit_granularity: str = "auto"  # auto | quarterly | recovery_year
    min_recovery_years_for_year_fit: int = 6
    exclude_base_year_periods: bool = True

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None) -> "RecoveryCalibrationConfig":
        if not data:
            return cls()
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown recovery_calibration keys: {sorted(unknown)}")
        kw = {k: (tuple(v) if isinstance(v, list) else v) for k, v in data.items()}
        return cls(**kw)


class AppraisalTermsError(ValueError):
    """Appraisal recovery terms outside their range (raised before calibration; never swallowed as 'unusable history')."""


@dataclass(frozen=True)
class AppraisalRecoveryTerms:
    """Recovery facts from the appraisal that ``AppraisalExtract`` (C.4) cannot hold.

    ``stated_stop_psf`` is the blended expense stop per building SF per year;
    ``stated_base_year`` is a recovery-year label whose history expense becomes
    the stop when no dollar stop is printed.  Gross-up: variable expenses are
    grossed up to ``gross_up_occupancy`` when actual occupancy is lower;
    ``variable_share`` applies to every recoverable line except taxes and
    insurance unless ``variable_share_by_line`` says otherwise.  Year-1 fields
    are used when no ``AppraisalExtract`` is given.  ``locators`` maps field
    name to a page reference for provenance.
    """

    stated_stop_psf: float | None = None
    stated_base_year: int | None = None
    gross_up_occupancy: float | None = None
    variable_share: float = 0.0
    variable_share_by_line: Mapping[str, float] = field(default_factory=dict)
    mgmt_fee_recoverable: bool = False
    admin_fee_rate: float = 0.0
    admin_fee_in_recoveries: bool = True
    recovery_year_basis: str = "calendar"  # calendar | fiscal
    recoverable_by_line: Mapping[str, bool] = field(default_factory=dict)
    year1_recoveries: float | None = None
    year1_recoverable_opex: float | None = None
    year1_occupancy: float | None = None
    locators: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Shares and occupancies are fractions: a percent-entered 95 must fail loudly, not gross the pool up 100x."""
        checks = {"gross_up_occupancy": self.gross_up_occupancy, "variable_share": self.variable_share,
                  "admin_fee_rate": self.admin_fee_rate, "year1_occupancy": self.year1_occupancy}
        checks.update({f"variable_share_by_line[{k}]": v for k, v in self.variable_share_by_line.items()})
        bad = {k: v for k, v in checks.items() if v is not None and not 0.0 <= v <= 1.0}
        if bad:
            raise AppraisalTermsError(f"appraisal recovery terms must be shares in [0, 1] (e.g. 0.95, not 95): {bad}")


# ---------------------------------------------------------------- output records


@dataclass(frozen=True)
class RecoveryWarning:
    code: str
    severity: str  # fail | warn | info
    message: str
    field: str | None = None
    observed: float | None = None
    threshold: float | None = None
    period_start: date | None = None
    period_end: date | None = None
    d_rule_code: str | None = None


@dataclass(frozen=True)
class PeriodObservation:
    start: date
    end: date
    months: float
    kind: str  # quarter | annual
    period_type: str
    recoveries_reported: float
    admin_fee: float
    admin_fee_basis: str | None
    recoveries_pass_through: float
    recoverable_opex: float
    recoverable_opex_grossed: float
    management_fee: float
    management_fee_in_pool: bool
    non_recoverable_opex: float
    occupancy: float
    x_psf: float
    y_psf_leased: float
    recovery_year: int | None
    in_fit: bool = True
    fit_note: str | None = None


@dataclass(frozen=True)
class ExcludedPeriod:
    start: date
    end: date
    reason: str
    code: str


@dataclass(frozen=True)
class RecoveryYear:
    label: int
    start: date
    end: date
    months_used: float
    complete: bool
    source: str  # quarters | annual
    recoveries_pass_through: float
    admin_fee: float
    recoverable_opex: float
    recoverable_opex_grossed: float
    occupancy: float
    x_psf: float
    y_psf_leased: float


@dataclass(frozen=True)
class StopSegment:
    start: date
    end: date
    n_points: int
    intercept: float
    s_eff: float | None
    s_eff_se: float | None
    attribution: str | None = None  # first segment None; later: reset | cap | unattributed


@dataclass(frozen=True)
class RollingWindowFit:
    start: date
    end: date
    n_points: int
    b: float
    a: float
    s_eff: float | None


@dataclass(frozen=True)
class AppraisalCrossCheck:
    e_appraisal: float | None
    e_calibrated_at_appraisal_level: float | None
    e_variance: float | None
    e_variance_rel: float | None
    e_tolerance_rel: float
    e_within_tolerance: bool | None
    stop_appraisal: float | None
    stop_appraisal_basis: str | None
    stop_calibrated: float | None
    stop_variance_rel: float | None
    stop_tolerance_rel: float
    stop_within_tolerance: bool | None
    appraisal_expense_psf: float | None


@dataclass(frozen=True)
class TrailingWindow:
    start: date
    end: date
    basis: str  # four_quarters | annual | latest_available
    recoveries_reported: float
    admin_fee: float
    recoveries_pass_through: float
    recoverable_opex: float
    recoverable_opex_grossed: float
    management_fee: float
    occupancy: float
    efficiency: float
    efficiency_se: float | None
    occupancy_pool_weighted: float | None = None
    """``sum(pool_g_q * occ_q) / sum(pool_g_q)``: with it, ``recoveries / (pool_g * this)`` is exactly ``efficiency``."""


@dataclass(frozen=True)
class RecoveryCalibrationRecord:
    """Per-loan recovery calibration.  Serialisable (``to_dict`` / ``to_json`` /
    ``from_dict``) for the loan JSON and the workbook.  Consumed by WP1 (engine
    recoveries, via :meth:`to_contract` plus the stop schedule) and WP7."""

    loan_id: str
    method: str
    method_reason: str
    structure: str
    source: str  # operating_statement | osar | appraisal | admin_default
    recovery_year_basis: str
    fiscal_year_end_month: int
    fit_granularity: str | None
    nra_sf: float
    efficiency: float
    efficiency_se: float | None
    efficiency_regression: float | None
    b: float | None
    b_se: float | None
    a: float | None
    a_se: float | None
    s_eff: float | None
    s_eff_se: float | None
    stop_status: str
    stop_source: str | None
    stop_reason: str
    x_cv: float | None
    n_fit_points: int
    drift_flag: bool
    segments: tuple[StopSegment, ...]
    rolling_windows: tuple[RollingWindowFit, ...]
    cap_flag: bool
    cap_evidence: tuple[str, ...]
    cap_or_drift_ambiguous: bool
    admin_fee_rate: float
    mgmt_fee_recoverable: bool
    gross_up_occupancy: float | None
    gross_up_shares: Mapping[str, float]  # line code -> gross-up variable share (empty without a gross-up convention)
    projection_stop_policy: str
    t12: TrailingWindow | None
    appraisal: AppraisalCrossCheck | None
    periods_used: tuple[PeriodObservation, ...]
    periods_excluded: tuple[ExcludedPeriod, ...]
    recovery_years: tuple[RecoveryYear, ...]
    warnings: tuple[RecoveryWarning, ...]
    sources: Mapping[str, str]

    # ---- serialisation
    def to_dict(self) -> dict[str, Any]:
        return _jsonable(asdict(self))

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "RecoveryCalibrationRecord":
        return _from_dict(cls, d)

    def warning_codes(self) -> set[str]:
        return {w.code for w in self.warnings}

    # ---- contract bridge
    def to_contract(self) -> RecoveryCalibration:
        """The B.5 contract the engine reads today.

        ``efficiency`` is the trailing-window ratio (equivalent efficiency at the
        current expense level).  The contract cannot carry ``b``, ``S_eff`` or the
        stop schedule; B.5 ``base_year`` derives ``Stop_0 = RecOpex*(1-eff)``,
        which equals this calibration only when ``b == 1``.
        """
        structure = RecoveryStructure(self.structure)
        src = RecoverySource(self.source) if self.source in RecoverySource._value2member_map_ else RecoverySource.OPERATING_STATEMENT
        t = self.t12
        eff = min(EFF_MAX, max(EFF_MIN, self.efficiency))
        prov = Provenance(
            source_type=SourceType.DERIVED,
            derived_from=(
                "operations.expense_reimbursement",
                "operations.recoverable_opex",
                "operations.occupancy_pct",
            ),
            note=f"avm.calibration.recovery method={self.method}",
        )
        return RecoveryCalibration(
            structure=structure,
            efficiency=eff,
            source=src,
            reimb_hist=t.recoveries_pass_through if t else None,
            rec_opex_hist=t.recoverable_opex if t else None,
            occ_hist=t.occupancy if t else None,
            prov=prov,
        )

    def to_validation_flags(self, loan_id: str | None = None) -> list[ValidationFlag]:
        """Warnings that map onto a plan-D rule, as ``ValidationFlag``s.

        Named ``REC-*`` warnings without a D code are not representable
        (``RULE_CODE_PATTERN``) and stay in ``warnings`` only.
        """
        out = []
        for w in self.warnings:
            if not w.d_rule_code:
                continue
            out.append(
                ValidationFlag(
                    rule_code=w.d_rule_code,
                    severity=Severity(w.severity),
                    message=f"[{w.code}] {w.message}",
                    field=w.field,
                    observed=w.observed,
                    threshold=w.threshold,
                    loan_id=loan_id or self.loan_id,
                    locator=(f"{w.period_start}..{w.period_end}" if w.period_start else None),
                )
            )
        return out


def _jsonable(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, date):
        return o.isoformat()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o


def _from_dict(cls: type, d: Mapping[str, Any]) -> Any:
    import typing

    hints = typing.get_type_hints(cls)
    kw = {}
    for f in fields(cls):
        v = d.get(f.name)
        kw[f.name] = _coerce(hints[f.name], v)
    return cls(**kw)


def _coerce(tp: Any, v: Any) -> Any:
    import types
    import typing

    if v is None:
        return None
    origin = typing.get_origin(tp)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        return _coerce(args[0], v)
    if origin is tuple:
        args = typing.get_args(tp)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_coerce(args[0], x) for x in v)
        return tuple(_coerce(a, x) for a, x in zip(args, v))
    if origin in (Mapping, dict) or tp is Mapping:
        return dict(v)
    if tp is date:
        return date.fromisoformat(v)
    if isinstance(tp, type) and is_dataclass(tp):
        return _from_dict(tp, v)
    return v


# ---------------------------------------------------------------- period assembly


@dataclass
class _RawPeriod:
    start: date
    end: date
    period_type: str
    rows: list[OperationsRow]


def _recoverable(code: str, row_flag: bool | None, terms: AppraisalRecoveryTerms) -> bool:
    if code == LineCode.MANAGEMENT_FEE.value:
        return False  # never in the pool: the engine's B.5 RecOpex has no fee (PLAN B.5, H.3), so the stop is fitted without it
    if code in terms.recoverable_by_line:
        return bool(terms.recoverable_by_line[code])
    if row_flag is not None:
        return bool(row_flag)
    return DEFAULT_RECOVERABLE.get(code, False)


def _variable_share(code: str, terms: AppraisalRecoveryTerms) -> float:
    if code in terms.variable_share_by_line:
        return float(terms.variable_share_by_line[code])
    if code in FIXED_LINES_FOR_GROSS_UP:
        return 0.0
    return terms.variable_share


def _gross_up_shares(operations: Sequence[OperationsRow], terms: AppraisalRecoveryTerms) -> dict[str, float]:
    """Gross-up variable share of every recoverable opex line code in the history (non-zero only); empty without a convention."""
    if terms.gross_up_occupancy is None:
        return {}
    codes = {r.line_code.value for r in operations
             if r.section is Section.OPEX and _recoverable(r.line_code.value, r.recoverable, terms)}
    out = {c: _variable_share(c, terms) for c in sorted(codes)}
    return {c: v for c, v in out.items() if v > 0}


def _recovery_year_window(label: int, basis: str, fye: int) -> tuple[date, date]:
    if basis == "fiscal":
        return fiscal_year_bounds(label, fye)
    return date(label, 1, 1), date(label, 12, 31)


def _recovery_year_label(d: date, basis: str, fye: int) -> int:
    if basis == "fiscal":
        return d.year + 1 if d.month > fye else d.year
    return d.year


@dataclass
class _Assembly:
    obs: list[PeriodObservation]
    excluded: list[ExcludedPeriod]
    warnings: list[RecoveryWarning]
    any_reimbursement: bool
    source: str


def _assemble(
    ops: Sequence[OperationsRow],
    nra: float,
    terms: AppraisalRecoveryTerms,
    basis: str,
    fye: int,
    cfg: RecoveryCalibrationConfig,
) -> _Assembly:
    warnings: list[RecoveryWarning] = []
    excluded: list[ExcludedPeriod] = []
    # tax recoveries printed on their own (LineCode.TAX_REIMBURSEMENT) count only in a period whose pool has the taxes
    # in it; taxes recovered on their own (RecoveryCalibration.pass_through) are kept out of both (2026-11-23, review)
    reimb_codes = _REIMB_CODES | {LineCode.TAX_REIMBURSEMENT}

    def counted(rows: list[OperationsRow]) -> frozenset:
        taxes_in = any(r.line_code is LineCode.REAL_ESTATE_TAXES and _recoverable(r.line_code.value, r.recoverable, terms)
                       for r in rows)
        return reimb_codes if taxes_in else _REIMB_CODES

    def group(ptype: PeriodType) -> list[_RawPeriod]:
        by: dict[tuple[date, date], _RawPeriod] = {}
        for r in ops:
            if r.period_type is not ptype:
                continue
            k = (r.period_start, r.period_end)
            by.setdefault(k, _RawPeriod(r.period_start, r.period_end, ptype.value, [])).rows.append(r)
        return [by[k] for k in sorted(by)]

    # operating statement periods first; OSAR normalized periods are added where no statement period overlaps them
    # (user, 2026-11-27: "we can also use the OSAR statements in addition to the operating statements"). Where both
    # cover a period the statement wins.  Only OSAR periods: source OSAR (the old fallback, unchanged).
    raws = group(PeriodType.ACTUAL)
    source = RecoverySource.OPERATING_STATEMENT.value
    osar_only: list[_RawPeriod] = []
    for r in sorted(group(PeriodType.NORMALIZED), key=lambda r: (-(r.end - r.start).days, r.start)):
        overlaps_statement = any(r.start <= a.end and a.start <= r.end for a in raws)
        overlaps_osar = any(r.start <= k.end and k.start <= r.end for k in osar_only)
        if not overlaps_statement and not overlaps_osar:  # the longest of each run of overlapping OSAR periods wins
            osar_only.append(r)
    if not raws and osar_only:
        raws, source = osar_only, RecoverySource.OSAR.value
        warnings.append(RecoveryWarning(W_OSAR, "warn", WARNING_CODES[W_OSAR]))
    elif not raws:
        source = RecoverySource.OSAR.value  # no history at all: the source is reported as before (OSAR)
    elif osar_only:
        raws = sorted(raws + osar_only, key=lambda r: r.start)
        warnings.append(RecoveryWarning(W_OSAR_POOLED, "warn", WARNING_CODES[W_OSAR_POOLED]))

    any_reimb = any(
        r.line_code in reimb_codes for p in raws for r in p.rows
    )

    def excl(p_start: date, p_end: date, reason: str, code: str, d_rule: str | None = None, sev: str = "warn") -> None:
        excluded.append(ExcludedPeriod(p_start, p_end, reason, code))
        warnings.append(
            RecoveryWarning(code, sev, reason, period_start=p_start, period_end=p_end, d_rule_code=d_rule)
        )

    built: list[tuple[_RawPeriod, PeriodObservation | None, float, float]] = []
    for p in raws:
        months = period_length_months(p.start, p.end)
        if abs(months - 3) < 0.2:
            kind = "quarter"
        elif abs(months - 12) < 0.3:
            kind = "annual"
        else:
            excl(p.start, p.end, f"unsupported period length ({months:.1f} months); aggregate to quarters upstream", W_PERIOD_EXCLUDED)
            continue
        reimb_rows = [r for r in p.rows if r.line_code in counted(p.rows)]
        reported = sum(r.amount for r in reimb_rows)
        opex_rows = [r for r in p.rows if r.section is Section.OPEX and r.line_code.value in OPEX_LINE_CODES]
        pool_raw = sum(r.amount for r in opex_rows if _recoverable(r.line_code.value, r.recoverable, terms))
        neg = [r for r in reimb_rows if r.amount < 0]
        if neg:
            built.append((p, None, reported, pool_raw))
            excl(
                p.start,
                p.end,
                f"negative recovery line ({neg[0].line_label}: {neg[0].amount:,.0f}); probably a reconciliation credit; excluded, not netted",
                W_PERIOD_EXCLUDED,
            )
            continue
        if any_reimb and not reimb_rows:
            built.append((p, None, reported, pool_raw))
            excl(p.start, p.end, "no expense_reimbursement line in this period while other periods have one", W_PERIOD_EXCLUDED)
            continue
        occs = [r.occupancy_pct for r in p.rows if r.occupancy_pct is not None]
        occ_rows = [r.occupancy_pct for r in p.rows if r.line_code is LineCode.OCCUPANCY and r.occupancy_pct is not None]
        occ = occ_rows[0] if occ_rows else (max(set(occs), key=occs.count) if occs else None)
        if occ is None or occ <= 0:
            built.append((p, None, reported, pool_raw))
            excl(p.start, p.end, "no physical occupancy for the period", W_PERIOD_EXCLUDED)
            continue
        if pool_raw <= 0:
            built.append((p, None, reported, pool_raw))
            excl(p.start, p.end, "no recoverable operating expense lines", W_PERIOD_EXCLUDED)
            continue
        # admin fee
        # MetIQ codes a separately printed admin fee (no label matching, 2026-11-21)
        admin_rows = [r for r in reimb_rows if r.line_code is LineCode.ADMIN_FEE_REIMBURSEMENT]
        if admin_rows:
            admin = sum(r.amount for r in admin_rows)
            admin_basis = "separate_line"
        elif terms.admin_fee_rate > 0 and terms.admin_fee_in_recoveries:
            admin = reported * terms.admin_fee_rate / (1.0 + terms.admin_fee_rate)
            admin_basis = "embedded_rate"
        else:
            admin, admin_basis = 0.0, None
        pass_through = reported - admin
        mgmt = sum(r.amount for r in opex_rows if r.line_code is LineCode.MANAGEMENT_FEE)
        nonrec = sum(r.amount for r in opex_rows if not _recoverable(r.line_code.value, r.recoverable, terms))
        g = terms.gross_up_occupancy
        if g is not None and occ < g:
            # v = variable share of the line at full occupancy: actual = full*((1-v)+v*occ),
            # grossed = full*((1-v)+v*G)
            pool_g = 0.0
            for r in opex_rows:
                if _recoverable(r.line_code.value, r.recoverable, terms):
                    v = _variable_share(r.line_code.value, terms)
                    pool_g += r.amount * ((1 - v) + v * g) / ((1 - v) + v * occ)
        else:
            pool_g = pool_raw
        ann = 12.0 / months
        o = PeriodObservation(
            start=p.start,
            end=p.end,
            months=months,
            kind=kind,
            period_type=p.period_type,
            recoveries_reported=reported,
            admin_fee=admin,
            admin_fee_basis=admin_basis,
            recoveries_pass_through=pass_through,
            recoverable_opex=pool_raw,
            recoverable_opex_grossed=pool_g,
            management_fee=mgmt,
            management_fee_in_pool=False,  # PLAN H.3: never in the pool
            non_recoverable_opex=nonrec,
            occupancy=occ,
            x_psf=ann * pool_g / nra,
            y_psf_leased=ann * pass_through / (occ * nra),
            recovery_year=None,
        )
        built.append((p, o, reported, pool_raw))

    # missing quarters in the quarterly sequence (all quarterly statements, used or not)
    q_periods = sorted([(p.start, p.end) for p, _, _, _ in built if abs(period_length_months(p.start, p.end) - 3) < 0.2])
    for (s0, e0), (s1, _e1) in zip(q_periods, q_periods[1:]):
        s = e0 + timedelta(days=1)
        while s < s1:
            e = add_months(s, 3) - timedelta(days=1)
            excl(s, e, "missing quarter: no statement for this quarter; not filled or interpolated", W_MISSING_QUARTER, d_rule="V-IN-21")
            s = e + timedelta(days=1)

    # annual vs quarters
    quarters = [(p, o, rep, pool) for p, o, rep, pool in built if abs(period_length_months(p.start, p.end) - 3) < 0.2]
    final: list[PeriodObservation] = []
    for p, o, rep, pool in built:
        if o is None:
            continue
        if o.kind == "annual":
            inside = [q for q in quarters if q[0].start >= p.start and q[0].end <= p.end]
            if len(inside) == 4:
                qr = sum(q[2] for q in inside)
                qp = sum(q[3] for q in inside)
                dr = abs(rep - qr) / max(abs(qr), 1e-9) if (rep or qr) else 0.0
                dp = abs(pool - qp) / max(abs(qp), 1e-9)
                if dr > cfg.tie_tolerance or dp > cfg.tie_tolerance:
                    excl(
                        p.start,
                        p.end,
                        f"annual does not tie to its four quarters (recoveries diff {dr:.2%}, recoverable opex diff {dp:.2%}); annual excluded, quarters kept",
                        W_ANNUAL_NOT_TIED,
                        d_rule="V-IN-20",
                    )
                else:
                    excluded.append(
                        ExcludedPeriod(p.start, p.end, "annual ties to its quarters; quarters used, annual not double counted", "REC-REDUNDANT")
                    )
                continue
            if inside:
                excl(p.start, p.end, f"annual overlaps {len(inside)} quarterly statement(s) only; quarters used, annual not split", W_PERIOD_EXCLUDED, sev="info")
                continue
        final.append(o)

    # recovery-year label
    out = []
    for o in final:
        lab = _recovery_year_label(o.start, basis, fye)
        ws, we = _recovery_year_window(lab, basis, fye)
        inside = o.start >= ws and o.end <= we
        out.append(_replace(o, recovery_year=lab if inside else None))
    return _Assembly(out, excluded, warnings, any_reimb, source)


def _replace(o: Any, **kw: Any) -> Any:
    from dataclasses import replace

    return replace(o, **kw)


def _recovery_years(obs: Sequence[PeriodObservation], basis: str, fye: int, nra: float) -> list[RecoveryYear]:
    labels = sorted({o.recovery_year for o in obs if o.recovery_year is not None})
    out = []
    for lab in labels:
        ws, we = _recovery_year_window(lab, basis, fye)
        qs = [o for o in obs if o.recovery_year == lab and o.kind == "quarter"]
        ann = [o for o in obs if o.recovery_year == lab and o.kind == "annual"]
        use = qs if qs else ann
        src = "quarters" if qs else "annual"
        months = sum(o.months for o in use)
        if months <= 0:
            continue
        rp = sum(o.recoveries_pass_through for o in use)
        fee = sum(o.admin_fee for o in use)
        pool = sum(o.recoverable_opex for o in use)
        pool_g = sum(o.recoverable_opex_grossed for o in use)
        occ = sum(o.occupancy * o.months for o in use) / months
        # leased-SF denominator summed period by period (occupancy weighted by months)
        leased_sf_years = sum(o.occupancy * nra * o.months / 12.0 for o in use)
        out.append(
            RecoveryYear(
                label=lab,
                start=ws,
                end=we,
                months_used=months,
                complete=months >= 11.9,
                source=src,
                recoveries_pass_through=rp,
                admin_fee=fee,
                recoverable_opex=pool,
                recoverable_opex_grossed=pool_g,
                occupancy=occ,
                x_psf=(12.0 / months) * pool_g / nra,
                y_psf_leased=rp / leased_sf_years,
            )
        )
    return out


# ---------------------------------------------------------------- estimation helpers


def _trailing(obs: Sequence[PeriodObservation]) -> TrailingWindow | None:
    qs = sorted([o for o in obs if o.kind == "quarter"], key=lambda o: o.start)
    window: list[PeriodObservation] | None = None
    for i in range(len(qs) - 4, -1, -1):
        cand = qs[i : i + 4]
        if all(cand[k + 1].start == cand[k].end + timedelta(days=1) for k in range(3)):
            window = cand
            break
    basis = "four_quarters"
    if window is None:
        anns = sorted([o for o in obs if o.kind == "annual"], key=lambda o: o.end)
        if anns:
            window, basis = [anns[-1]], "annual"
        elif qs:
            window, basis = qs[-4:], "latest_available"
        else:
            return None
    rep = sum(o.recoveries_reported for o in window)
    fee = sum(o.admin_fee for o in window)
    rp = sum(o.recoveries_pass_through for o in window)
    pool = sum(o.recoverable_opex for o in window)
    pool_g = sum(o.recoverable_opex_grossed for o in window)
    months = sum(o.months for o in window)
    occs = {o.occupancy for o in window}
    occ = occs.pop() if len(occs) == 1 else sum(o.occupancy * o.months for o in window) / months
    denom = sum(o.recoverable_opex_grossed * o.occupancy for o in window)
    eff = rp / denom if denom > 0 else 0.0
    se = None
    if len(window) >= 2:
        ratios = [o.recoveries_pass_through / (o.recoverable_opex_grossed * o.occupancy) for o in window]
        se = stdev(ratios) / math.sqrt(len(ratios))
    occ_w = denom / pool_g if pool_g > 0 else occ
    return TrailingWindow(window[0].start, window[-1].end, basis, rep, fee, rp, pool, pool_g, sum(o.management_fee for o in window), occ, eff, se,
                          occ_w)


def _seg_design(xs: Sequence[float], breaks: Sequence[int]) -> list[list[float]]:
    bs = sorted(breaks)
    rows = []
    for i, x in enumerate(xs):
        seg = sum(1 for b in bs if i >= b)
        rows.append([x] + [1.0 if seg == k else 0.0 for k in range(len(bs) + 1)])
    return rows


def _seg_fit(xs, ys, ws, breaks) -> WlsFit:
    return wls(_seg_design(xs, breaks), ys, ws)


def _stop_from(b: float, a: float, var_a: float, var_b: float, cov_ab: float) -> tuple[float | None, float | None]:
    if b <= 1e-12:
        return None, None
    s = -a / b
    # delta method: dS/da = -1/b, dS/db = a/b^2
    var = var_a / b**2 + a**2 * var_b / b**4 - 2 * a * cov_ab / b**3
    return s, math.sqrt(max(0.0, var))


def _binary_segmentation(xs, ys, ws, cfg: RecoveryCalibrationConfig, forced: Sequence[int] = ()) -> tuple[list[int], WlsFit]:
    """Common-slope fit with intercept shifts.  ``forced`` breaks (lease starts on
    the rent roll) are always in the model; further breaks are added by binary
    segmentation while an F-test (``drift_alpha``) and a materiality threshold pass."""
    n = len(xs)
    breaks: list[int] = sorted(set(forced))
    try:
        cur = _seg_fit(xs, ys, ws, breaks)
    except (ZeroDivisionError, ValueError):
        breaks = []
        cur = _seg_fit(xs, ys, ws, breaks)
    tss = sum(y * y for y in ys)
    ymean = mean(ys)
    for _ in range(cfg.max_breaks):
        if cur.ssr <= 1e-18 * max(tss, 1e-300):
            break
        bounds = [0] + sorted(breaks) + [n]
        best: tuple[float, int, WlsFit] | None = None
        for lo, hi in zip(bounds, bounds[1:]):
            for k in range(lo + cfg.min_segment_points, hi - cfg.min_segment_points + 1):
                try:
                    f = _seg_fit(xs, ys, ws, breaks + [k])
                except (ZeroDivisionError, ValueError):
                    continue
                if best is None or f.ssr < best[0]:
                    best = (f.ssr, k, f)
        if best is None:
            break
        ssr_new, k, f = best
        dof = f.dof
        if dof <= 0:
            break
        if ssr_new <= 1e-18 * tss:
            pval = 0.0
        else:
            F = (cur.ssr - ssr_new) / (ssr_new / dof)
            pval = f_sf(F, 1, dof)
        nb = sorted(breaks + [k])
        seg_idx = nb.index(k)
        shift = f.coef[1 + seg_idx + 1] - f.coef[1 + seg_idx]
        material = abs(shift) >= max(cfg.drift_min_shift_psf, cfg.drift_min_shift_rel * abs(ymean))
        if pval < cfg.drift_alpha and material:
            breaks = nb
            cur = f
        else:
            break
    return sorted(breaks), cur


# ---------------------------------------------------------------- main entry point


def calibrate_recoveries(
    loan_id: str,
    operations: Sequence[OperationsRow],
    *,
    nra_sf: float,
    structure_hint: RecoveryStructure | str | None = None,
    fiscal_year_end_month: int = 12,
    appraisal: AppraisalExtract | None = None,
    appraisal_terms: AppraisalRecoveryTerms | None = None,
    rent_roll: Sequence[RentRollRow] | None = None,
    config: RecoveryCalibrationConfig | None = None,
) -> RecoveryCalibrationRecord:
    """Calibrate the recovery structure of one loan from its operating history.

    ``operations`` are canonical C.2 rows (``actual`` preferred, OSAR
    ``normalized`` as fallback).  ``structure_hint`` is ``property.yaml``
    ``recovery_structure``.  ``rent_roll`` supplies lease starts (stop-reset
    attribution) and is optional.
    """
    cfg = config or RecoveryCalibrationConfig()
    terms = appraisal_terms or AppraisalRecoveryTerms()
    hint = RecoveryStructure(structure_hint) if structure_hint else None
    basis = terms.recovery_year_basis
    if basis not in ("calendar", "fiscal"):
        raise ValueError("recovery_year_basis must be calendar or fiscal")
    fye = fiscal_year_end_month
    nra = float(nra_sf)
    if nra <= 0:
        raise ValueError("nra_sf must be > 0")

    if hint is RecoveryStructure.OTHER_INCOME:
        raise ValueError("other_income structure (unit types): utility reimbursement is calibrated as RUBS (B.5), not here")
    asm = _assemble(operations, nra, terms, basis, fye, cfg)
    warnings = list(asm.warnings)
    sources: dict[str, str] = {}
    obs = asm.obs
    years = _recovery_years(obs, basis, fye, nra)
    t12 = _trailing(obs)

    if terms.mgmt_fee_recoverable:
        warnings.append(RecoveryWarning(W_MGMT_FEE, "info", WARNING_CODES[W_MGMT_FEE], field="management_fee"))
    sources["recoverable_pool"] = (
        "operations opex lines flagged recoverable (row flag, else line-code default); management fee excluded"
        + (" (appraisal says recoverable; not in the engine pool, PLAN H.3)" if terms.mgmt_fee_recoverable else "")
        + "; capital, leasing, bad debt never included"
    )
    if terms.gross_up_occupancy is not None:
        sources["gross_up"] = (
            f"appraisal convention: variable share grossed up to {terms.gross_up_occupancy:.0%} occupancy"
            + (f" ({terms.locators['gross_up_occupancy']})" if "gross_up_occupancy" in terms.locators else "")
        )
    admin_obs = [o for o in obs if o.admin_fee > 0]
    if admin_obs:
        tot_fee = sum(o.admin_fee for o in admin_obs)
        basis_s = sorted({o.admin_fee_basis or "" for o in admin_obs})
        warnings.append(
            RecoveryWarning(
                W_ADMIN_FEE,
                "info",
                f"admin fee {tot_fee:,.0f} separated from recoveries ({', '.join(basis_s)}) before calibration",
                field="expense_reimbursement",
                observed=tot_fee,
            )
        )
        sources["admin_fee"] = ", ".join(basis_s)
        sep = [o for o in admin_obs if o.admin_fee_basis == "separate_line" and o.recoveries_pass_through > 0]
        if sep and terms.admin_fee_rate > 0:
            implied = sum(o.admin_fee for o in sep) / sum(o.recoveries_pass_through for o in sep)
            if abs(implied - terms.admin_fee_rate) > 0.02:
                warnings.append(
                    RecoveryWarning(W_ADMIN_FEE_RATE, "warn", f"statement admin fee implies {implied:.1%}, appraisal states {terms.admin_fee_rate:.1%}", observed=implied, threshold=terms.admin_fee_rate)
                )

    # calendar alignment of annual-only histories
    misaligned = [o for o in obs if o.kind == "annual" and o.recovery_year is None]
    if misaligned:
        warnings.append(
            RecoveryWarning(
                W_YEAR_MISALIGNED,
                "warn",
                f"{len(misaligned)} annual statement(s) straddle {basis} recovery years; not prorated; used only for the efficiency ratio",
                period_start=misaligned[0].start,
                period_end=misaligned[0].end,
            )
        )

    common = dict(
        loan_id=loan_id,
        recovery_year_basis=basis,
        fiscal_year_end_month=fye,
        nra_sf=nra,
        admin_fee_rate=terms.admin_fee_rate,
        mgmt_fee_recoverable=terms.mgmt_fee_recoverable,
        gross_up_occupancy=terms.gross_up_occupancy,
        gross_up_shares=_gross_up_shares(operations, terms),
        periods_excluded=tuple(asm.excluded),
        recovery_years=tuple(years),
    )

    # ---------------- no usable data
    if not obs or t12 is None:
        warnings.append(RecoveryWarning(W_INSUFFICIENT, "warn", "no usable statement periods; efficiency from appraisal if available", d_rule_code="V-IN-24"))
        app = _appraisal_check(None, None, None, None, nra, appraisal, terms, cfg, years, sources)
        e = app.e_appraisal if app and app.e_appraisal is not None else 0.0
        return RecoveryCalibrationRecord(
            method=METHOD_INSUFFICIENT,
            method_reason="no usable operating history",
            structure=(hint or RecoveryStructure.NET).value,
            source=RecoverySource.APPRAISAL.value if app and app.e_appraisal is not None else RecoverySource.ADMIN_DEFAULT.value,
            fit_granularity=None,
            efficiency=e,
            efficiency_se=None,
            efficiency_regression=None,
            b=None, b_se=None, a=None, a_se=None,
            s_eff=terms.stated_stop_psf,
            s_eff_se=None,
            stop_status=STOP_APPRAISAL if terms.stated_stop_psf is not None else STOP_UNIDENTIFIED,
            stop_source="appraisal" if terms.stated_stop_psf is not None else None,
            stop_reason="no usable history",
            x_cv=None,
            n_fit_points=0,
            drift_flag=False, segments=(), rolling_windows=(),
            cap_flag=False, cap_evidence=(), cap_or_drift_ambiguous=False,
            projection_stop_policy="reset_at_rollover",
            t12=None,
            appraisal=app,
            periods_used=tuple(obs),
            warnings=tuple(warnings),
            sources=sources,
            **common,
        )

    sources["efficiency"] = (
        f"{asm.source} {t12.start}..{t12.end} ({t12.basis}): pass-through recoveries / (recoverable opex"
        + (" grossed up" if terms.gross_up_occupancy is not None else "")
        + " x physical occupancy)"
    )

    # ---------------- gross
    denom_all = sum(o.recoverable_opex_grossed * o.occupancy for o in obs)
    ratio_all = sum(o.recoveries_pass_through for o in obs) / denom_all if denom_all > 0 else 0.0
    if not asm.any_reimbursement or ratio_all < cfg.gross_threshold:
        warnings.append(
            RecoveryWarning(W_NO_RECOVERY, "info", WARNING_CODES[W_NO_RECOVERY], field="expense_reimbursement", observed=ratio_all, threshold=cfg.gross_threshold)
        )
        if hint in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR):
            warnings.append(RecoveryWarning(W_STRUCTURE, "info", f"history shows no recoveries; property.yaml says {hint.value}", d_rule_code=None))
        app = _appraisal_check(0.0, None, None, None, nra, appraisal, terms, cfg, years, sources)
        if app is not None and app.e_within_tolerance is False:
            warnings.append(_app_warning(app))
        return RecoveryCalibrationRecord(
            method=METHOD_GROSS,
            method_reason=f"recoveries are {ratio_all:.2%} of recoverable opex x occupancy (< {cfg.gross_threshold:.0%}): no recovery structure",
            structure=RecoveryStructure.GROSS.value,
            source=asm.source,
            fit_granularity=None,
            efficiency=0.0,
            efficiency_se=0.0,
            efficiency_regression=None,
            b=0.0, b_se=None, a=None, a_se=None,
            s_eff=None, s_eff_se=None,
            stop_status=STOP_NOT_APPLICABLE, stop_source=None,
            stop_reason="gross: no pass-through",
            x_cv=None, n_fit_points=0,
            drift_flag=False, segments=(), rolling_windows=(),
            cap_flag=False, cap_evidence=(), cap_or_drift_ambiguous=False,
            projection_stop_policy="none",
            t12=_replace(t12, efficiency=0.0),
            appraisal=app,
            periods_used=tuple(obs),
            warnings=tuple(warnings),
            sources=sources,
            **common,
        )

    # ---------------- regression points
    complete_years = [y for y in years if y.complete]
    granularity = cfg.fit_granularity
    if granularity == "auto":
        granularity = "recovery_year" if len(complete_years) >= cfg.min_recovery_years_for_year_fit and not any(o.kind == "quarter" for o in obs) else "quarterly"
    if granularity == "recovery_year":
        pts = [(y.start, y.end, y.x_psf, y.y_psf_leased, 1.0) for y in complete_years]
    else:
        pts = [(o.start, o.end, o.x_psf, o.y_psf_leased, o.months / 3.0) for o in sorted(obs, key=lambda o: o.start)]
    # censoring: zero-recovery periods sit at/below the stop and are off the line
    ymed = sorted(p[3] for p in pts)[len(pts) // 2] if pts else 0.0
    cens = [p for p in pts if p[3] <= cfg.censor_share * ymed]
    pts = [p for p in pts if p[3] > cfg.censor_share * ymed]
    # base-year quarters of leases that started inside the history: that cohort's
    # recoveries sit at the kink max(0, x - stop) and bend the line; leave them out
    kink: dict[tuple[date, date], str] = {}
    if rent_roll and cfg.exclude_base_year_periods:
        leased_total = sum(r.area_sf for r in rent_roll if not r.is_vacant)
        for r in rent_roll:
            if r.is_vacant or r.lease_start is None or leased_total <= 0:
                continue
            share = r.area_sf / leased_total
            if share < cfg.lease_start_min_share:
                continue
            lab = _recovery_year_label(r.lease_start, basis, fye)
            for p in pts:
                if _recovery_year_label(p[0], basis, fye) == lab and p[1] >= r.lease_start:
                    kink[(p[0], p[1])] = f"base year of lease {r.suite_id} starting {r.lease_start} ({share:.0%} of leased area): recoveries at the stop kink"
        if kink and len(pts) - len(kink) >= cfg.min_fit_points:
            pts = [p for p in pts if (p[0], p[1]) not in kink]
        elif kink:
            warnings.append(
                RecoveryWarning(
                    W_KINK,
                    "warn",
                    f"{len(kink)} base-year period(s) of leases that started in the history kept in the fit (too few periods otherwise); stop may be biased and its SE understated",
                    observed=float(len(kink)),
                )
            )
            kink = {}
    used_obs = []
    cens_keys = {(p[0], p[1]) for p in cens}
    for o in obs:
        if (o.start, o.end) in cens_keys:
            used_obs.append(_replace(o, in_fit=False, fit_note="censored: zero recoveries (at or below stop)"))
        elif (o.start, o.end) in kink:
            used_obs.append(_replace(o, in_fit=False, fit_note=kink[(o.start, o.end)]))
        else:
            used_obs.append(o)
    if cens:
        warnings.append(RecoveryWarning(W_CENSORED, "info", f"{len(cens)} period(s) with zero recoveries left out of the fit", observed=float(len(cens))))

    xs = [p[2] for p in pts]
    ys = [p[3] for p in pts]
    ws = [p[4] for p in pts]
    n = len(pts)
    x_cv = stdev(xs) / mean(xs) if n >= 2 and mean(xs) > 0 else None

    e_reg = e_reg_se = None
    if n >= 2:
        try:
            f_origin = wls([[x] for x in xs], ys, ws)
            e_reg, e_reg_se = f_origin.coef[0], f_origin.se(0)
        except (ZeroDivisionError, ValueError):
            e_reg = None

    b = b_se = a = a_se = s_eff = s_eff_se = None
    segments: list[StopSegment] = []
    rolling: list[RollingWindowFit] = []
    drift = False
    cap = False
    ambiguous = False
    cap_evidence: list[str] = []
    stop_status = STOP_UNIDENTIFIED
    stop_reason = ""
    method = METHOD_NET
    method_reason = ""

    lease_starts = []
    leased_area = 0.0
    if rent_roll:
        for r in rent_roll:
            if not r.is_vacant:
                leased_area += r.area_sf
                if r.lease_start is not None:
                    lease_starts.append((r.lease_start, r.area_sf))
    have_lease_starts = bool(lease_starts)

    if n < cfg.min_fit_points:
        stop_reason = f"only {n} usable period(s) (< {cfg.min_fit_points}): regression not run"
        warnings.append(RecoveryWarning(W_INSUFFICIENT, "warn", stop_reason, observed=float(n), threshold=float(cfg.min_fit_points)))
        method = METHOD_EFF_STOP_UNIDENTIFIED
        method_reason = stop_reason
    elif x_cv is None or x_cv < cfg.min_x_cv:
        stop_reason = f"expense per SF barely moves (cv {x_cv or 0:.2%} < {cfg.min_x_cv:.0%}): stop not identifiable from history"
        method = METHOD_EFF_STOP_UNIDENTIFIED
        method_reason = stop_reason
        try:
            f0 = wls([[x, 1.0] for x in xs], ys, ws)
            b, a = f0.coef
            b_se, a_se = f0.se(0), f0.se(1)
        except (ZeroDivisionError, ValueError):
            pass
    else:
        forced: list[int] = []
        if lease_starts and leased_area > 0:
            for d, area in lease_starts:
                if area / leased_area < cfg.lease_start_min_share:
                    continue
                k = next((i for i, p in enumerate(pts) if p[0] >= d), None)
                if k is not None and 0 < k < n:
                    forced.append(k)
        breaks, fit = _binary_segmentation(xs, ys, ws, cfg, forced)
        forced_set = set(forced)
        k = len(breaks)
        b = fit.coef[0]
        b_se = fit.se(0)
        a = fit.coef[1 + k]
        a_se = fit.se(1 + k)
        s_eff, s_eff_se = _stop_from(b, a, fit.cov[1 + k][1 + k], fit.cov[0][0], fit.cov[0][1 + k])
        bounds = [0] + breaks + [n]
        for si, (lo, hi) in enumerate(zip(bounds, bounds[1:])):
            ai = fit.coef[1 + si]
            s_i, se_i = _stop_from(b, ai, fit.cov[1 + si][1 + si], fit.cov[0][0], fit.cov[0][1 + si])
            attribution = None
            if si > 0:
                shift = ai - fit.coef[si]
                material = abs(shift) >= max(cfg.drift_min_shift_psf, cfg.drift_min_shift_rel * abs(mean(ys)))
                if lo in forced_set:
                    var_sh = fit.cov[1 + si][1 + si] + fit.cov[si][si] - 2 * fit.cov[si][1 + si]
                    se_sh = math.sqrt(max(0.0, var_sh))
                    significant = se_sh <= 0 or abs(shift) / se_sh >= cfg.t_crit
                    attribution = "reset" if (material and significant) else "lease_start_no_shift"
                else:
                    attribution = _attribute_break(pts[lo - 1][0], pts[lo][0], lease_starts, leased_area, years, cfg)
            segments.append(StopSegment(pts[lo][0], pts[hi - 1][1], hi - lo, ai, s_i, se_i, attribution))
        # rolling windows (diagnostic)
        W = cfg.rolling_window
        if n >= W:
            for lo in range(0, n - W + 1, max(1, W // 2)):
                try:
                    fw = wls([[x, 1.0] for x in xs[lo : lo + W]], ys[lo : lo + W], ws[lo : lo + W])
                except (ZeroDivisionError, ValueError):
                    continue
                bw, aw = fw.coef
                rolling.append(RollingWindowFit(pts[lo][0], pts[lo + W - 1][1], W, bw, aw, (-aw / bw) if bw > 1e-12 else None))
        atts = [s.attribution for s in segments[1:]]
        if any(t == "reset" for t in atts):
            drift = True
        if any(t == "cap" for t in atts):
            cap = True
            cap_evidence.append("level drop in recoveries at a high-expense-growth year with no lease starts")
        # whole-sample signs of a cap: concavity / positive intercept
        cap_sig = _cap_signals(xs, ys, ws, breaks, fit, years, cfg)
        if cap_sig:
            cap = True
            cap_evidence.extend(cap_sig)
        if any(t == "unattributed" for t in atts) and not cap:
            # a level shift with no matching lease start and no high-growth year:
            # cap and reset cannot be told apart from aggregates alone
            ambiguous = True
        if abs(a) <= 1e-6 * max(abs(mean(ys)), 1e-9):
            t_a = 0.0
        elif a_se and a_se > 0:
            t_a = a / a_se
        else:
            t_a = math.copysign(math.inf, a)
        if cap:
            stop_status = STOP_UNIDENTIFIED
            stop_reason = "probable expense cap: recoveries bend below the linear pass-through; stop not fitted"
            method = METHOD_EFF_CAP
            method_reason = stop_reason
            s_eff = s_eff_se = None
        elif abs(t_a) < cfg.t_crit:
            stop_status = STOP_ABSENT
            stop_reason = f"intercept {a:.3f} $/SF not distinguishable from zero (t={t_a:.2f}): no stop, efficiency structure"
            method = METHOD_NET
            method_reason = f"unconstrained fit b={b:.3f}, a={a:.3f} (t={t_a:.2f}); refit through the origin: b=e={e_reg:.4f}; net efficiency"
            b, b_se, a, a_se = e_reg, e_reg_se, 0.0, None
            s_eff = s_eff_se = None
            if drift or ambiguous:
                # level shifts without a stop are not stop drift (segments kept as diagnostics)
                stop_reason += "; level shifts seen but no stop structure, drift not flagged"
                drift = ambiguous = False
        elif a > 0:
            cap = True
            cap_evidence.append(f"positive intercept {a:.3f} $/SF (t={t_a:.1f}): recoveries less responsive than a pass-through")
            stop_status = STOP_UNIDENTIFIED
            stop_reason = "positive intercept: cap or fixed recoveries; stop not fitted"
            method = METHOD_EFF_CAP
            method_reason = stop_reason
            s_eff = s_eff_se = None
        elif s_eff is None or s_eff_se is None or (s_eff > 0 and s_eff_se > cfg.max_stop_rel_se * s_eff):
            stop_status = STOP_UNIDENTIFIED
            stop_reason = f"stop estimate too uncertain (S_eff={s_eff}, se={s_eff_se})"
            method = METHOD_EFF_STOP_UNIDENTIFIED
            method_reason = stop_reason
            s_eff = None
        else:
            stop_status = STOP_IDENTIFIED
            stop_reason = (
                f"intercept {a:.3f} $/SF (t={t_a:.1f}) with expense cv {x_cv:.1%}: S_eff={s_eff:.3f} +/- {s_eff_se:.3f} $/SF"
                + (f"; latest of {len(segments)} segments" if len(segments) > 1 else "")
            )
            method = METHOD_BASE_YEAR
            method_reason = f"negative intercept identifies a blended base-year stop; pass-through share b={b:.3f}"
            sources["s_eff"] = f"{asm.source} regression of recovery per leased SF on recoverable expense per SF, {pts[0][0]}..{pts[-1][1]}"
        if drift:
            warnings.append(
                RecoveryWarning(
                    W_STOP_DRIFT,
                    "warn",
                    f"effective stop shifted at {', '.join(str(s.start) for s in segments[1:] if s.attribution == 'reset')} (lease starts on the rent roll); latest segment used, forward stops reset at rollover",
                    field="s_eff",
                )
            )
        if cap:
            warnings.append(RecoveryWarning(W_CAP, "warn", W_CAP_MSG(cap_evidence), field="s_eff"))
        if ambiguous and not cap:
            warnings.append(RecoveryWarning(W_CAP_OR_DRIFT, "warn", WARNING_CODES[W_CAP_OR_DRIFT], field="s_eff"))
            drift = True

    # ---------------- fallback to the appraisal stop
    stop_source = "history" if stop_status == STOP_IDENTIFIED else None
    app_stop, app_stop_basis = _appraisal_stop(terms, years)
    wants_stop = hint is RecoveryStructure.BASE_YEAR or app_stop is not None
    if stop_status == STOP_UNIDENTIFIED and wants_stop:
        if app_stop is not None and t12.recoverable_opex_grossed > 0:
            ann = 12.0 / max(1e-9, period_length_months(t12.start, t12.end))
            x12 = t12.recoverable_opex_grossed / nra * ann
            y12 = t12.recoveries_pass_through / (t12.occupancy * nra) * ann
            if x12 > app_stop:
                b = min(EFF_MAX, max(EFF_MIN, y12 / (x12 - app_stop)))
                a = -b * app_stop
                b_se = a_se = None
            s_eff, s_eff_se = app_stop, None
            stop_status, stop_source = STOP_APPRAISAL, "appraisal"
            method = METHOD_BASE_YEAR_APPRAISAL
            method_reason = f"{stop_reason}; appraisal stop {app_stop:.3f} $/SF used ({app_stop_basis})"
            sources["s_eff"] = f"appraisal: {app_stop_basis}"
            sources["b"] = "trailing window recoveries / (expense - appraisal stop)"
            warnings.append(RecoveryWarning(W_STOP_FROM_APPRAISAL, "warn", method_reason, field="s_eff", observed=app_stop, d_rule_code="V-IN-24"))
        else:
            warnings.append(
                RecoveryWarning(
                    W_STOP_UNIDENTIFIED,
                    "warn",
                    f"{stop_reason}; no appraisal stop available; efficiency only (no stop invented)",
                    field="s_eff",
                )
            )

    # ---------------- structure
    if method in (METHOD_BASE_YEAR, METHOD_BASE_YEAR_APPRAISAL):
        structure = RecoveryStructure.BASE_YEAR
    elif method == METHOD_NET:
        structure = RecoveryStructure.NET
    else:
        structure = hint if hint in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR) else RecoveryStructure.NET
    if hint is not None and hint in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR, RecoveryStructure.GROSS, RecoveryStructure.NONE) and hint is not structure:
        warnings.append(RecoveryWarning(W_STRUCTURE, "info", f"history implies {structure.value}; property.yaml says {hint.value}; history used"))
    if rent_roll:
        types = [(r.recovery_type, r.area_sf) for r in rent_roll if not r.is_vacant and r.recovery_type is not None]
        if types:
            tot = sum(a_ for _, a_ in types)
            off = sum(a_ for t_, a_ in types if t_ is not structure)
            if tot > 0 and off / tot > 0.30:
                warnings.append(RecoveryWarning(W_STRUCTURE, "warn", f"rent-roll recovery_type disagrees with calibrated {structure.value} for {off / tot:.0%} of leased area", observed=off / tot, threshold=0.30, d_rule_code="V-IN-25"))

    # ---------------- efficiency band (plan V-IN-24)
    lo, hi = cfg.eff_band_base_year if structure is RecoveryStructure.BASE_YEAR else cfg.eff_band_net
    if not lo <= t12.efficiency <= hi:
        warnings.append(RecoveryWarning(W_EFF_BAND, "warn", f"efficiency {t12.efficiency:.3f} outside [{lo}, {hi}] for {structure.value}", field="efficiency", observed=t12.efficiency, threshold=hi, d_rule_code="V-IN-24"))

    # ---------------- appraisal cross-check
    app = _appraisal_check(t12.efficiency, b, a, s_eff if stop_status == STOP_IDENTIFIED else None, nra, appraisal, terms, cfg, years, sources, structure=structure)
    if app is not None and (app.e_within_tolerance is False or app.stop_within_tolerance is False):
        warnings.append(_app_warning(app))

    if b is not None:
        sources.setdefault("b", f"{asm.source} regression slope, {pts[0][0]}..{pts[-1][1]}" if pts else "n/a")

    return RecoveryCalibrationRecord(
        method=method,
        method_reason=method_reason,
        structure=structure.value,
        source=asm.source,
        fit_granularity=granularity,
        efficiency=t12.efficiency,
        efficiency_se=t12.efficiency_se,
        efficiency_regression=e_reg,
        b=b,
        b_se=b_se,
        a=a,
        a_se=a_se,
        s_eff=s_eff,
        s_eff_se=s_eff_se,
        stop_status=stop_status,
        stop_source=stop_source,
        stop_reason=stop_reason,
        x_cv=x_cv,
        n_fit_points=n,
        drift_flag=drift,
        segments=tuple(segments),
        rolling_windows=tuple(rolling),
        cap_flag=cap,
        cap_evidence=tuple(cap_evidence),
        cap_or_drift_ambiguous=ambiguous,
        projection_stop_policy="reset_at_rollover" if structure is RecoveryStructure.BASE_YEAR else "none",
        t12=t12,
        appraisal=app,
        periods_used=tuple(used_obs),
        warnings=tuple(warnings),
        sources=sources,
        **common,
    )


def W_CAP_MSG(evidence: Sequence[str]) -> str:
    return WARNING_CODES[W_CAP] + " Evidence: " + "; ".join(evidence)


def _attribute_break(t_prev: date, t: date, lease_starts, leased_area, years: Sequence[RecoveryYear], cfg: RecoveryCalibrationConfig) -> str:
    """Attribute an intercept shift between the fit points starting ``t_prev`` and ``t``:
    lease starts in that gap (+/- the match window) -> reset; otherwise a high
    expense-growth year at ``t`` -> cap; else unattributed."""
    if lease_starts and leased_area > 0:
        lo = add_months(t_prev, -int(cfg.lease_start_match_months))
        hi = add_months(t, int(cfg.lease_start_match_months))
        near = sum(a for d, a in lease_starts if lo <= d <= hi)
        if near / leased_area >= cfg.lease_start_min_share:
            return "reset"
    g = _growth_at(t, years)
    if g is not None and g >= cfg.cap_growth_min:
        return "cap"
    return "unattributed"


def _growth_at(t: date, years: Sequence[RecoveryYear]) -> float | None:
    ys = sorted([y for y in years if y.complete], key=lambda y: y.label)
    for prev, cur in zip(ys, ys[1:]):
        if cur.start <= t <= cur.end and prev.x_psf > 0 and cur.label == prev.label + 1:
            return cur.x_psf / prev.x_psf - 1.0
    return None


def _cap_signals(xs, ys, ws, breaks, fit: WlsFit, years: Sequence[RecoveryYear], cfg: RecoveryCalibrationConfig) -> list[str]:
    """Cap evidence that survives the segmented fit: significant concavity in
    recovery vs expense together with a high-growth year in which the
    recovery-per-SF ratio fell."""
    out: list[str] = []
    n = len(xs)
    if n < cfg.min_fit_points + 2:
        return out
    rows = [r + [x * x] for r, x in zip(_seg_design(xs, breaks), xs)]
    try:
        q = wls(rows, ys, ws)
    except (ZeroDivisionError, ValueError):
        return out
    c = q.coef[-1]
    se_c = q.se(len(q.coef) - 1)
    concave = c < 0 and se_c > 0 and c / se_c < -cfg.t_crit and t_sf2(c / se_c, q.dof) < cfg.drift_alpha
    ys_ = sorted([y for y in years if y.complete], key=lambda y: y.label)
    hi_growth_drop = []
    for prev, cur in zip(ys_, ys_[1:]):
        if cur.label != prev.label + 1 or prev.x_psf <= 0 or prev.y_psf_leased <= 0:
            continue
        gx = cur.x_psf / prev.x_psf - 1
        gy = cur.y_psf_leased / prev.y_psf_leased - 1
        if gx >= cfg.cap_growth_min and gy < gx - 0.25 * gx:
            hi_growth_drop.append(f"{cur.label}: expense +{gx:.1%}, recovery/leased SF +{gy:.1%}")
    if concave and hi_growth_drop:
        out.append(f"concave recovery response (quadratic t={c / se_c:.1f})")
        out.extend(hi_growth_drop)
    return out


# ---------------------------------------------------------------- appraisal


def _appraisal_stop(terms: AppraisalRecoveryTerms, years: Sequence[RecoveryYear]) -> tuple[float | None, str | None]:
    if terms.stated_stop_psf is not None:
        loc = terms.locators.get("stated_stop_psf", "appraisal")
        return terms.stated_stop_psf, f"stated stop {terms.stated_stop_psf:.2f} $/SF ({loc})"
    if terms.stated_base_year is not None:
        for y in years:
            if y.label == terms.stated_base_year and y.complete:
                return y.x_psf, f"stated base year {y.label}: history recoverable expense {y.x_psf:.2f} $/SF"
    return None, None


def _appraisal_check(
    e_cal: float | None,
    b: float | None,
    a: float | None,
    s_eff: float | None,
    nra: float,
    appraisal: AppraisalExtract | None,
    terms: AppraisalRecoveryTerms,
    cfg: RecoveryCalibrationConfig,
    years: Sequence[RecoveryYear],
    sources: dict[str, str],
    structure: RecoveryStructure | None = None,
) -> AppraisalCrossCheck | None:
    rec = pool = occ = None
    locs: list[str] = []
    if appraisal is not None:
        if appraisal.recoveries is not None:
            rec = appraisal.recoveries.value
            locs.append(f"recoveries {appraisal.recoveries.prov.locator or ''}")
        if appraisal.recoverable_opex is not None:
            pool = appraisal.recoverable_opex.value
            locs.append(f"recoverable_opex {appraisal.recoverable_opex.prov.locator or ''}")
        occ = 1.0 - appraisal.vacancy_pct.value
        locs.append(f"1 - vacancy_pct {appraisal.vacancy_pct.prov.locator or ''}")
    if terms.year1_recoveries is not None:
        rec = terms.year1_recoveries
    if terms.year1_recoverable_opex is not None:
        pool = terms.year1_recoverable_opex
    if terms.year1_occupancy is not None:
        occ = terms.year1_occupancy
    app_stop, app_stop_basis = _appraisal_stop(terms, years)
    if rec is None and app_stop is None:
        return None
    e_app = None
    x_app = None
    # taxes recovered on their own are out of the pool while the appraisal's figures include them: no like-for-like
    # efficiency to compare (2026-11-23, review)
    taxes_out = terms.recoverable_by_line.get(LineCode.REAL_ESTATE_TAXES.value) is False
    if rec is not None and pool and occ and not taxes_out:
        rec_pt = rec / (1.0 + terms.admin_fee_rate) if terms.admin_fee_rate > 0 and terms.admin_fee_in_recoveries else rec
        e_app = rec_pt / (pool * occ)
        x_app = pool / nra
        sources["appraisal_efficiency"] = "appraisal year-1: " + "; ".join(locs) + " (B.5 source 3 formula)"
    e_cmp = None
    if e_app is not None and e_cal is not None:
        if b is not None and a is not None and s_eff is not None and x_app:
            e_cmp = (b * x_app + a) / x_app  # calibrated structure evaluated at the appraisal's expense level
        else:
            e_cmp = e_cal
    var = (e_cmp - e_app) if (e_cmp is not None and e_app is not None) else None
    var_rel = (e_cmp / e_app - 1.0) if (var is not None and e_app) else None
    within = None if var is None else (abs(var_rel) <= cfg.appraisal_eff_tolerance_rel if var_rel is not None else abs(var) < 1e-9)
    s_var = None
    s_within = None
    if app_stop is not None and s_eff is not None and app_stop > 0:
        s_var = (s_eff - app_stop) / app_stop
        s_within = abs(s_var) <= cfg.appraisal_stop_tolerance_rel
    return AppraisalCrossCheck(
        e_appraisal=e_app,
        e_calibrated_at_appraisal_level=e_cmp,
        e_variance=var,
        e_variance_rel=var_rel,
        e_tolerance_rel=cfg.appraisal_eff_tolerance_rel,
        e_within_tolerance=within,
        stop_appraisal=app_stop,
        stop_appraisal_basis=app_stop_basis,
        stop_calibrated=s_eff,
        stop_variance_rel=s_var,
        stop_tolerance_rel=cfg.appraisal_stop_tolerance_rel,
        stop_within_tolerance=s_within,
        appraisal_expense_psf=x_app,
    )


def _app_warning(app: AppraisalCrossCheck) -> RecoveryWarning:
    parts = []
    if app.e_within_tolerance is False:
        parts.append(f"recovery ratio calibrated {app.e_calibrated_at_appraisal_level:.3f} vs appraisal {app.e_appraisal:.3f} (diff {app.e_variance:+.3f}, {app.e_variance_rel:+.1%} vs tol {app.e_tolerance_rel:.0%})")
    if app.stop_within_tolerance is False:
        parts.append(f"stop calibrated {app.stop_calibrated:.2f} vs appraisal {app.stop_appraisal:.2f} $/SF ({app.stop_variance_rel:+.1%}, tol {app.stop_tolerance_rel:.0%})")
    obs = app.e_variance_rel if app.e_within_tolerance is False else app.stop_variance_rel
    thr = app.e_tolerance_rel if app.e_within_tolerance is False else app.stop_tolerance_rel
    return RecoveryWarning(W_APPRAISAL_VARIANCE, "warn", "; ".join(parts) + "; history kept as primary", field="recovery", observed=obs, threshold=thr)


# ---------------------------------------------------------------- forward projection


@dataclass(frozen=True)
class ProjectedCohort:
    suite_id: str
    area_sf: float
    stop_in_place: float | None
    stop_basis: str
    rollover_dates: tuple[date, ...]


@dataclass(frozen=True)
class RecoveryProjection:
    years: tuple[int, ...]
    pass_through: tuple[float, ...]
    admin_fee: tuple[float, ...]
    total: tuple[float, ...]
    blended_stop: tuple[float | None, ...]
    cohorts: tuple[ProjectedCohort, ...]
    notes: tuple[str, ...]


def project_recoveries(
    record: RecoveryCalibrationRecord,
    *,
    years: Sequence[int],
    expense_psf: Mapping[int, float],
    occupancy: Mapping[int, float] | None = None,
    rent_roll: Sequence[RentRollRow] | None = None,
    as_of: date | None = None,
    renewal_term_years: float = 5.0,
    hold_stop_constant: bool = False,
) -> RecoveryProjection:
    """Project recoveries by recovery year.

    ``expense_psf`` maps recovery-year label -> recoverable expense per building
    SF (grossed up per the same convention as the calibration); history years
    may be included and are used for stops of leases that started in them.
    ``occupancy`` maps year -> physical occupancy (default: rent-roll occupancy).

    Base-year: each in-place lease keeps its stop until ``lease_exp``; the next
    generation's base year is the recovery year of its commencement and its stop
    is that year's expense per SF (B.5 reset); generations repeat every
    ``renewal_term_years``.  In-place stops: a lease that started in a history
    year gets that year's expense as its stop; the rest share the blended stop
    that keeps the area-weighted average equal to ``S_eff``.
    """
    ys = tuple(years)
    hist_x = {y.label: y.x_psf for y in record.recovery_years if y.complete}
    xmap = {**hist_x, **dict(expense_psf)}
    nra = record.nra_sf
    notes: list[str] = []
    fee = record.admin_fee_rate
    leases = [r for r in (rent_roll or []) if not r.is_vacant]
    leased = sum(r.area_sf for r in leases)
    occ_now = leased / nra if leases else (record.t12.occupancy if record.t12 else 1.0)
    occ = {y: (occupancy or {}).get(y, occ_now) for y in ys}
    basis = record.recovery_year_basis

    fye = record.fiscal_year_end_month

    def label(d: date) -> int:
        return _recovery_year_label(d, basis, fye)

    def year_bounds(y: int) -> tuple[date, date]:
        return _recovery_year_window(y, basis, fye)

    if record.structure in (RecoveryStructure.GROSS.value, RecoveryStructure.NONE.value):
        z = tuple(0.0 for _ in ys)
        return RecoveryProjection(ys, z, z, z, tuple(None for _ in ys), (), ("gross: no recoveries",))

    if record.structure != RecoveryStructure.BASE_YEAR.value or record.s_eff is None or record.b is None:
        e = record.efficiency
        pt = tuple(e * xmap[y] * nra * occ[y] for y in ys)
        fees = tuple(p * fee for p in pt)
        return RecoveryProjection(ys, pt, fees, tuple(p + f for p, f in zip(pt, fees)), tuple(None for _ in ys), (), (f"net efficiency e={e:.4f}",))

    b, S = record.b, record.s_eff
    if not leases:
        # no rent roll: hold the blended stop (cannot place rollovers)
        notes.append("no rent roll: blended stop held constant (no rollover schedule)")
        pt = tuple(b * max(0.0, xmap[y] - S) * nra * occ[y] for y in ys)
        fees = tuple(p * fee for p in pt)
        return RecoveryProjection(ys, pt, fees, tuple(p + f for p, f in zip(pt, fees)), tuple(S for _ in ys), (), tuple(notes))

    # in-place stop allocation
    known: dict[str, float] = {}
    for r in leases:
        if r.lease_start is not None:
            lab = label(r.lease_start)
            if lab in hist_x:
                known[r.suite_id] = hist_x[lab]
    a_known = sum(r.area_sf for r in leases if r.suite_id in known)
    a_unk = leased - a_known
    s_known = sum(known[r.suite_id] * r.area_sf for r in leases if r.suite_id in known)
    if a_unk > 1e-9:
        s_u = (S * leased - s_known) / a_unk
        if s_u < 0 or s_u > max(xmap.values()):
            notes.append(f"stop allocation inconsistent (blended remainder {s_u:.2f}); S_eff used for every lease")
            known, s_u = {}, S
    else:
        s_u = S
        if abs(s_known / leased - S) > 0.05 * max(S, 1e-9):
            notes.append(f"stops from lease starts average {s_known / leased:.2f} vs S_eff {S:.2f}; lease-start stops used")
    cohorts: list[ProjectedCohort] = []
    gens: list[tuple[float, list[tuple[date, date, float]]]] = []  # area, [(start, end, stop)]
    horizon_end = year_bounds(ys[-1])[1] if ys else date.max
    start0 = as_of or (year_bounds(ys[0])[0] - timedelta(days=1))
    for r in leases:
        stop0 = known.get(r.suite_id, s_u)
        g: list[tuple[date, date, float]] = []
        exp = r.lease_exp if r.lease_exp is not None else start0
        if hold_stop_constant:
            g.append((date.min, date.max, stop0))
        else:
            g.append((date.min, max(exp, start0), stop0))
            s = max(exp, start0) + timedelta(days=1)
            while s <= horizon_end:
                e = add_months(s, int(round(12 * renewal_term_years))) - timedelta(days=1)
                base_lab = label(s)
                if base_lab not in xmap:
                    raise ValueError(f"expense_psf missing for base year {base_lab}")
                g.append((s, e, xmap[base_lab]))
                s = e + timedelta(days=1)
        gens.append((r.area_sf, g))
        cohorts.append(
            ProjectedCohort(
                r.suite_id,
                r.area_sf,
                stop0,
                "lease_start_history" if r.suite_id in known else "blended_remainder",
                tuple(x[0] for x in g[1:]),
            )
        )

    pt_list, stops = [], []
    for y in ys:
        ws_, we_ = year_bounds(y)
        days = (we_ - ws_).days + 1
        tot = 0.0
        sw = 0.0
        for area, g in gens:
            for gs, ge, stp in g:
                lo, hi = max(gs, ws_), min(ge, we_)
                if hi < lo:
                    continue
                frac = ((hi - lo).days + 1) / days
                tot += b * area * max(0.0, xmap[y] - stp) * frac
                sw += area * stp * frac
        scale = occ[y] / occ_now if occ_now > 0 else 0.0
        pt_list.append(tot * scale)
        stops.append(sw / leased)
    pt = tuple(pt_list)
    fees = tuple(p * fee for p in pt)
    return RecoveryProjection(ys, pt, fees, tuple(p + f for p, f in zip(pt, fees)), tuple(stops), tuple(cohorts), tuple(notes))


__all__ = [
    "AppraisalCrossCheck",
    "AppraisalRecoveryTerms",
    "AppraisalTermsError",
    "ExcludedPeriod",
    "PeriodObservation",
    "ProjectedCohort",
    "RecoveryCalibrationConfig",
    "RecoveryCalibrationRecord",
    "RecoveryProjection",
    "RecoveryWarning",
    "RecoveryYear",
    "RollingWindowFit",
    "StopSegment",
    "TrailingWindow",
    "WARNING_CODES",
    "calibrate_recoveries",
    "project_recoveries",
]
