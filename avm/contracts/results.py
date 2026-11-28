"""``EngineResult`` and its children (C.10), plus batch output records.

``EngineResult`` is the content of ``output/bridge/{loan_id}.json``; it embeds
the ``EngineInput`` under ``inputs`` so reporting needs nothing else.  All
amounts are unrounded floats except fields named ``*_rounded``.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import ClassVar

from pydantic import Field, model_validator

from avm.contracts.base import Contract, Retired, additive_field
from avm.contracts.benchmark import ValueBenchmark
from avm.contracts.enums import (
    Approach,
    BridgeMode,
    CapSource,
    DiscountTiming,
    IndexBasis,
    LoanStatus,
    ReviewGate,
)
from avm.contracts.flags import ReviewSignoff, SeriousFlag, ValidationFlag
from avm.contracts.inputs import Bucket, EngineInput, NcreifCut
from avm.contracts.loan import DebtResult

SCHEDULE_LINE_IDS: tuple[str, ...] = (
    "potential_rent",
    "turnover_vacancy",
    "base_rent",
    "free_rent",
    "recoveries",
    "power_reimbursement",
    "general_vacancy",
    "credit_loss",
    "egi",
    "management_fee",
    "total_opex",
    "recoverable_opex",
    # recovery-basis pool (each line x gross-up factor), present only with a gross-up convention (B.5, RECOVERIES.md 3)
    "recoverable_opex_grossed",
    # memo, inside "recoveries": lines recovered on their own outside the pool (recovery.pass_through, 2026-11-23)
    "recoveries_pass_through",
    "noi",
    "ti",
    "lc",
    "reserves",
    "capital_items",
    "cash_flow",
    "occupancy",
    "occ_in_place",
    "occ_rolled",
    "discount_factor",
    "pv",
    # unit-kernel display lines (F CashFlow tab): gross potential rent, loss to lease
    "gpr",
    "loss_to_lease",
)
"""Fixed schedule line ids (C.10). Dynamic ids: ``other_income.<code>``, ``opex.<code>``."""

SCHEDULE_LINE_PREFIXES: tuple[str, ...] = ("other_income.", "opex.")


# ---------------------------------------------------------------- meta and schedule


class RunMeta(Contract):
    """``meta`` block. ``run_at`` is stamped by the CLI (the engine has no clock)."""

    loan_id: str
    as_of: date
    engine_version: str
    input_hash: str
    config_hash: str | None = None
    run_at: datetime | None = None
    status: LoanStatus
    # serious-flag review gate (additive; stamped by the batch CLI, never by the engine)
    review_status: ReviewGate | None = additive_field(default=None)
    """``FINAL`` or ``NEEDS_REVIEW`` (``avm.validation.review_gate``)."""
    serious_flags: tuple[SeriousFlag, ...] = additive_field(default=())
    review_signoff: ReviewSignoff | None = additive_field(default=None)
    """The human sign-off that made a loan with serious flags ``FINAL`` (same ``input_hash``)."""


class SchedulePeriod(Contract):
    """Projection period row: ``{t, start, end, year}`` (``end`` inclusive)."""

    t: int = Field(ge=1)
    start: date
    end: date
    year: int = Field(ge=1)


class Schedule(Contract):
    """Period-by-period lines, each a tuple of length K.

    ``discount_factor`` and ``pv`` are 0.0 for the forward periods N+1..K.
    """

    periods: tuple[SchedulePeriod, ...]
    lines: dict[str, tuple[float, ...]]

    @model_validator(mode="after")
    def _shape(self) -> "Schedule":
        k = len(self.periods)
        for name, vals in self.lines.items():
            if name not in SCHEDULE_LINE_IDS and not name.startswith(SCHEDULE_LINE_PREFIXES):
                raise ValueError(f"unknown schedule line id {name!r}")
            if len(vals) != k:
                raise ValueError(f"line {name!r} has {len(vals)} values, expected {k}")
        return self


class RolloverRow(Contract):
    """One cohort generation (B.2). Generation 0 is the in-place lease.

    ``start_month``/``expiry_month`` are months from ``analysis_start``;
    ``expiry_month`` is ``None`` when the lease runs past the horizon (BEYOND,
    i.e. ``+inf``).  ``start_rent`` = ``S_g`` $/qty/yr (generation 0: in-place
    rent per qty).  ``ti``/``lc`` are total $ booked in period ``per(s_g)``.
    """

    cohort_id: str
    unit_type: str
    bucket: Bucket
    generation: int = Field(ge=0)
    area: float = Field(ge=0)
    start_month: float
    expiry_month: float | None = None
    start_rent: float
    renewal_prob: float = Field(ge=0, le=1)
    ti: float = 0.0
    lc: float = 0.0
    downtime_months: float = 0.0
    term_months: float | None = None
    free_rent_months: float = 0.0
    booked_period: int | None = None


# ---------------------------------------------------------------- approaches


class DcfResult(Contract):
    """Return of ``engine.dcf.value`` and the ``dcf`` block (B.7, C.10).

    With ``reversion_net`` given, ``exit_cap``/``noi_terminal``/``tv_gross``
    are ``None``.  ``implied_going_in_cap`` is filled by ``value_loan`` (the
    kernel does not see NOI).
    """

    discount_rate: float
    exit_cap: float | None = None
    selling_cost: float = 0.0
    noi_terminal: float | None = None
    tv_gross: float | None = None
    tv_net: float
    pv_terminal: float
    pv_cash_flows: float
    value: float
    terminal_share: float
    implied_going_in_cap: float | None = None
    timing: DiscountTiming = DiscountTiming.END
    delta: float = 1.0
    hold_periods: int = Field(ge=1)
    discount_factors: tuple[float, ...] = ()
    pv: tuple[float, ...] = ()
    hold_extension_years: int = additive_field(default=0, ge=0)
    """Years added to the set hold (2026-11-24, user): 1 when the forward year's NOI fell more than
    ``Settings.hold_extension_noi_drop`` below the final hold year's, so the sale is a year later and is priced on the
    year after that; ``hold_periods`` already includes them."""


class InPlaceRevenue(Contract):
    """Module output for B.8 / B.9 in-place revenue (before recoveries, which the
    engine adds from B.5 at as-of occupancy).

    ``rent`` = sum of in-place annual contract rent (leased) or occupied units x
    in-place rent x 12 (unit).  ``other_income`` = base-period other income
    (unrestated).  ``quantity`` = NRA (SF) or units; ``occupancy`` physical.

    ``power_reimbursement`` (additive, I1): in-place data-center power
    reimbursement (B.5 power block), owned by the module.  The engine falls
    back to ``components["power_reimbursement"]`` and then to its own
    statement-level formula when it is ``None``.
    """

    rent: float
    other_income: float = 0.0
    occupied_quantity: float = Field(ge=0)
    quantity: float = Field(gt=0)
    occupancy: float = Field(ge=0, le=1)
    components: dict[str, float] = Field(default_factory=dict)
    power_reimbursement: float | None = additive_field(default=None)


class InPlaceResult(Contract):
    """``in_place`` block (B.8). ``value`` is ``None`` when ``noi_in_place <= 0``."""

    rev_components: dict[str, float]
    rev_in_place: float
    credit_loss: float
    management_fee: float
    fixed_opex: float
    noi_in_place: float
    noi_t12: float | None = None
    cap_rate: float
    cap_source: CapSource
    cap_deduct: float = 0.0
    value: float | None = None
    occupancy: float = Field(ge=0, le=1)
    quantity: float = Field(gt=0)
    other_income_base: float = 0.0
    noi_capitalized: float | None = additive_field(None)
    """NOI the direct cap divides by the cap rate (before reserves): the latest trailing-12 NOI (2026-11-23); ``None``
    when there is none (no operating statement): ``noi_in_place`` is capitalized."""
    noi_basis: str | None = additive_field(None)
    """Where ``noi_capitalized`` comes from, e.g. "trailing 12 months 2025-10-01 to 2026-09-30 (stated)"."""

    @property
    def noi_for_cap(self) -> float:
        """The NOI capitalized: ``noi_capitalized``, else ``noi_in_place``."""
        return self.noi_capitalized if self.noi_capitalized is not None else self.noi_in_place


class IndexResult(Contract):
    """``indexing`` block (B.10).

    Day-count convention (proposed by WP0, used by the golden hand calcs;
    WP3 confirms or raises a contract change): the appraisal value is as of
    the end of ``d0`` and the valuation as of the end of ``as_of``, so
    ``w0 = (last day of q0 - d0).days / days in q0`` and
    ``w1 = ((as_of - first day of q1).days + 1) / days in q1``.  Same quarter:
    exponent ``(as_of - d0).days / days in q0`` (= ``w0 + w1 - 1``).
    ``a_q``/``income_q`` are the raw quarterly series for ``quarters``;
    ``I`` is the cumulative income return (reported only).
    ``value = value_market = v0 * A``: market value change only (no NOI growth, no property adjustment).
    """

    v0: float
    d0: date
    cut: NcreifCut
    basis: IndexBasis = IndexBasis.CAPITAL_RETURN
    quarters: tuple[int, ...]
    a_q: tuple[float, ...]
    income_q: tuple[float, ...]
    w0: float
    w1: float
    A: float
    I: float  # noqa: E741  (plan symbol)
    lag_quarters: int = 0
    value_market: float
    value: float


class ApproachValue(Retired, Contract):
    """Input to ``reconcile``: one approach's point value (B.11).  No range since 2026-11-21."""

    retired_keys: ClassVar[frozenset[str]] = frozenset({"low", "high"})

    approach: Approach
    value: float


class ReconApproach(Retired, Contract):
    """One row of the reconciliation table."""

    retired_keys: ClassVar[frozenset[str]] = frozenset({"low", "high"})

    approach: Approach
    value: float | None
    base_weight: float
    confidence: float = Field(ge=0, le=1)
    weight: float = Field(ge=0, le=1)


class ReconResult(Retired, Contract):
    """``reconciliation`` block (B.11).  The low/high range was removed 2026-11-21 (user: "remove low and high")."""

    retired_keys: ClassVar[frozenset[str]] = frozenset({"low", "high"})

    approaches: tuple[ReconApproach, ...]
    value: float
    value_rounded: float
    dispersion: float


class BridgeState(Contract):
    """Arguments of the bridge state function ``F(occ, rev_occ, other, opex, cap)`` (B.12)."""

    occ: float
    rev_occ: float
    other: float
    opex: float
    cap: float
    quantity: float


class BridgeStep(Contract):
    """One bridge step. ``amount_rounded`` is whole dollars (step 6 residual-rounded)."""

    n: int = Field(ge=1)
    label: str
    amount: float
    amount_rounded: float
    cumulative: float


class BridgeResult(Contract):
    """``bridge`` block (B.12). ``check`` = sum of rounded steps - (round(V) - round(V_0)); must be 0."""

    mode: BridgeMode
    steps: tuple[BridgeStep, ...]
    v0: float
    v1: float
    check: float
    state0: BridgeState | None = None
    state1: BridgeState | None = None
    dcap_ncreif: float | None = None


class SensitivityGrid(Contract):
    """Two-way grid: ``values[i][j]`` at ``row_values[i]`` x ``col_values[j]``."""

    row_label: str
    col_label: str
    row_values: tuple[float, ...]
    col_values: tuple[float, ...]
    values: tuple[tuple[float | None, ...], ...]

    @model_validator(mode="after")
    def _shape(self) -> "SensitivityGrid":
        if len(self.values) != len(self.row_values) or any(len(r) != len(self.col_values) for r in self.values):
            raise ValueError("grid shape mismatch")
        return self


class TornadoRow(Contract):
    """One-at-a-time full re-run (B.13)."""

    driver: str
    case: str
    value_dcf: float | None
    value: float | None
    delta_dcf: float | None
    delta_value: float | None


class IndexAltRow(Contract):
    """Alternative indexed value (B.13 ``index_alt``)."""

    label: str
    value: float | None
    cut: str | None = None


class Sensitivities(Contract):
    """``sensitivities`` block (B.13)."""

    dcf_grid: SensitivityGrid | None = None
    cap_grid: SensitivityGrid | None = None
    tornado: tuple[TornadoRow, ...] = ()
    index_alt: tuple[IndexAltRow, ...] = ()


class TenantRecoveryRow(Contract):
    """One tenant's projected recoveries (in place, until its cohorts' leases roll; 2026-11-23).

    ``terms``: ``rent_roll`` (the tenant's own structure, share, stop or base year from the rent roll) or
    ``building`` (the building-level efficiency / stop, as the B.5 path).  ``stop`` = annual whole-building stop of a
    base-year lease, from ``stop_source`` (``expense_stop`` printed $/SF x NRA, ``statement_year`` the statement's
    pool of the base year, ``projected`` the model's pool of that analysis year, ``backcast`` the earliest known pool
    taken back at opex growth, ``forward`` the latest known pool carried forward, ``building`` the building stop,
    ``billed`` the base-period pool less the tenant's billed recoveries / share).  ``by_period`` is after calibration.

    ``stop_estimated``: the estimated stop (backcast, forward, building) before the calibration moved it by
    ``TenantRecoveries.stop_shift``; ``stop`` is then ``MAX(0, stop_estimated - stop_shift)``."""

    tenant: str
    suite_ids: tuple[str, ...]
    area: float
    share: float
    structure: str
    terms: str
    base_year: int | None = None
    stop: float | None = None
    stop_estimated: float | None = additive_field(default=None)
    stop_source: str | None = None
    billed: float | None = None
    base_annual: float = 0.0
    """Uncalibrated recoveries at the base-period pool, in place (the calibration build)."""
    by_period: tuple[float, ...]


class TenantRecoveries(Contract):
    """Tenant-by-tenant recoveries (``avm.engine.tenant_recoveries``): ``recoveries`` line = ``factor`` x sum of the
    tenants' in-place rows + ``rolled`` (space after its lease rolls, at the market terms of the building path).

    ``factor`` ties the tenant build to the statement: (statement recoveries / base-period occupancy) / (tenant build
    at the base-period pool / rent-roll occupancy), clamped to [``FACTOR_MIN``, ``FACTOR_MAX``]; 1 when every tenant is
    on building terms (then the line equals the B.5 building path) or there is no statement figure."""

    tenants: tuple[TenantRecoveryRow, ...]
    rolled: tuple[float, ...]
    factor: float
    factor_raw: float | None = None
    target: float | None = None
    """Statement recoveries per occupied share x rent-roll occupancy (annual): what the base build is scaled to."""
    base_build: float = 0.0
    stop_shift: float = additive_field(default=0.0)
    """Calibration (2026-11-23, user agreed: stops, not a multiplier): every estimated stop is lowered by this amount
    (raised when negative), floored at 0, until the tenants at ``RecOpex_base`` equal ``target``.  ``factor`` is the
    residual multiplier when the stops cannot close the gap (net leases, stops at 0)."""
    pass_through_base: float = additive_field(default=0.0)
    """Annual pass-through recoveries at the base-period level, fully occupied (``recovery.pass_through``: sum of
    statement amount x e).  Tenant rows exclude them; a tenant's billed recoveries include its share of them."""
    base_build_estimated: float | None = additive_field(default=None)
    """The tenants at ``RecOpex_base`` with the estimated stops, before the calibration (V-EN-19 compares it with
    ``target``)."""
    occupancy: float = 0.0
    """Tenants' SF / NRA SF (rent-roll occupancy)."""
    in_place: float = 0.0
    """Annual in-place recoveries at the base-period pool, every tenant in place: ``factor`` x ``base_build`` when
    calibrated.  The direct cap takes it at the as-of occupancy (x ``InPlaceResult.occupancy`` / ``occupancy``)."""
    fixed_in_place: float = additive_field(default=0.0)
    """Annual recoveries in force at as-of of the tenants on a printed recovery schedule (2026-11-23): not calibrated,
    taken out of ``target``, added to ``in_place``."""
    note: str | None = None
    drives: bool = False
    """True when these rows make the ``recoveries`` line and the in-place recoveries (some tenant on rent-roll terms,
    no efficiency override); otherwise they are shown beside the building path."""


class EngineResult(Contract):
    """``value_loan`` output = ``bridge/{loan_id}.json`` (C.10).

    Approach blocks are ``None`` when not produced (status or missing input).
    """

    meta: RunMeta
    inputs: EngineInput
    schedule: Schedule | None = None
    rollover: tuple[RolloverRow, ...] = ()
    dcf: DcfResult | None = None
    in_place: InPlaceResult | None = None
    indexing: IndexResult | None = None
    reconciliation: ReconResult | None = None
    bridge: BridgeResult | None = None
    sensitivities: Sensitivities = Sensitivities()
    flags: tuple[ValidationFlag, ...] = ()
    tenant_recoveries: TenantRecoveries | None = additive_field(default=None)
    debt: DebtResult | None = additive_field(default=None)
    """Loan schedule (docs/LOAN_SCHEDULE_PLAN.md 2.4). Set by the batch after the engine; ``value_loan`` never sets it."""
    benchmark: ValueBenchmark | None = additive_field(default=None)
    """NCREIF value benchmark cross-check (docs/VALUE_BENCHMARK_PLAN.md). Set by the batch after the engine, never part of
    ``EngineInput``; it changes no value, status, confidence or review gate."""
    index_error: str | None = additive_field(default=None)
    """Why the index approach was not computed (its builder raised): the message, for V-EN-23 (warn; the approach is
    skipped, weight 0).  ``None`` when the index was built or was not asked for."""

    @model_validator(mode="after")
    def _hash_echo(self) -> "EngineResult":
        if self.meta.input_hash != self.inputs.input_hash:
            raise ValueError("meta.input_hash != inputs.input_hash")
        if self.meta.loan_id != self.inputs.loan_id:
            raise ValueError("meta.loan_id != inputs.loan_id")
        return self


# ---------------------------------------------------------------- batch outputs


VALUATIONS_CSV_COLUMNS: tuple[str, ...] = (
    "loan_id", "property_name", "property_type", "cbsa_code", "as_of", "status",
    "value_reconciled", "value_reconciled_unrounded",
    "value_cap", "value_dcf", "value_indexed", "weight_cap", "weight_dcf", "weight_index",
    "origination_value", "origination_date", "change_pct", "noi_in_place", "noi_t12",
    "noi_year1", "cap_rate_in_place", "discount_rate", "exit_cap_rate",
    "implied_going_in_cap", "terminal_share", "occupancy", "recovery_efficiency",
    "recovery_source", "ncreif_cut", "ncreif_appreciation",
    "current_balance", "ltv", "value_psf", "n_fail", "n_warn", "ai_extracted_inputs",
    "overrides_applied", "input_hash", "engine_version", "workbook_path",
    "recovery_structure", "recoveries_t12", "recoveries_year1", "recoveries_vs_t12", "recoveries_appraisal",
    "recoveries_vs_appraisal", "recoveries_hold_avg", "recoveries_final_year",
    "debt_status", "loan_rate", "loan_rate_type", "loan_day_count", "loan_payment", "loan_maturity",
    "loan_balloon", "debt_service_year1", "loan_balance_end_hold", "loan_input_hash",
    "dscr_year1", "debt_yield_year1", "ltv_at_maturity",
    "benchmark_value", "benchmark_low", "benchmark_high", "benchmark_ratio", "benchmark_percentile",
    "benchmark_position", "benchmark_cut", "benchmark_level", "benchmark_vintage",
    "value_mla_crosscheck", "mla_crosscheck_diff_pct", "market_rent_source",
)  # fmt: skip
"""Exact column order of ``output/valuations.csv`` (C.10)."""


class ValuationRow(Retired, Contract):
    """One row of ``valuations.csv``; ``None`` = blank. Field order = column order."""

    retired_keys: ClassVar[frozenset[str]] = frozenset({"value_low", "value_high"})

    loan_id: str
    property_name: str | None = None
    property_type: str | None = None
    cbsa_code: str | None = None
    as_of: date | None = None
    status: LoanStatus
    value_reconciled: float | None = None
    value_reconciled_unrounded: float | None = None
    value_cap: float | None = None
    value_dcf: float | None = None
    value_indexed: float | None = None
    weight_cap: float | None = None
    weight_dcf: float | None = None
    weight_index: float | None = None
    origination_value: float | None = None
    origination_date: date | None = None
    change_pct: float | None = None
    noi_in_place: float | None = None
    noi_t12: float | None = None
    noi_year1: float | None = None
    cap_rate_in_place: float | None = None
    discount_rate: float | None = None
    exit_cap_rate: float | None = None
    implied_going_in_cap: float | None = None
    terminal_share: float | None = None
    occupancy: float | None = None
    recovery_efficiency: float | None = None
    recovery_source: str | None = None
    ncreif_cut: str | None = None
    ncreif_appreciation: float | None = None
    current_balance: float | None = None
    ltv: float | None = None
    value_psf: float | None = None
    n_fail: int = 0
    n_warn: int = 0
    ai_extracted_inputs: int = 0
    overrides_applied: int = 0
    input_hash: str | None = None
    engine_version: str | None = None
    workbook_path: str | None = None
    recovery_structure: str | None = None
    recoveries_t12: float | None = None
    recoveries_year1: float | None = None
    recoveries_vs_t12: float | None = None
    recoveries_appraisal: float | None = None
    recoveries_vs_appraisal: float | None = None
    recoveries_hold_avg: float | None = None
    recoveries_final_year: float | None = None
    debt_status: str | None = None
    loan_rate: float | None = None
    loan_rate_type: str | None = None
    loan_day_count: str | None = None
    loan_payment: float | None = None
    loan_maturity: date | None = None
    loan_balloon: float | None = None
    debt_service_year1: float | None = None
    loan_balance_end_hold: float | None = None
    loan_input_hash: str | None = None
    dscr_year1: float | None = None
    """Reserved (plan section 7): blank until P6."""
    debt_yield_year1: float | None = None
    """Reserved (plan section 7): blank until P6."""
    ltv_at_maturity: float | None = None
    """Reserved (plan section 7): blank until P6."""
    benchmark_value: float | None = None
    """NCREIF value benchmark (plan 5.2; optional: files written before it still load)."""
    benchmark_low: float | None = None
    benchmark_high: float | None = None
    benchmark_ratio: float | None = None
    benchmark_percentile: float | None = None
    benchmark_position: str | None = None
    benchmark_cut: str | None = None
    benchmark_level: int | None = None
    benchmark_vintage: str | None = None
    value_mla_crosscheck: float | None = additive_field(default=None)
    """The other appraisal leasing mode's reconciled value (2026-11-26); blank when the cross-check is off."""
    mla_crosscheck_diff_pct: float | None = additive_field(default=None)
    market_rent_source: str | None = additive_field(default=None)
    """Where the loan's market rents came from: Library, Appraisal, FTM, Override, Rent roll, or Mixed (2026-11-27)."""
    """(other mode - this mode) / this mode; blank when the cross-check is off."""


class ErrorLogRecord(Contract):
    """One line of ``output/errors.log``."""

    ts: datetime
    loan_id: str | None
    stage: str
    exception: str
    message: str
    traceback: str


class RunManifestLoan(Contract):
    """Per-loan entry of ``run_manifest.json``."""

    loan_id: str
    status: LoanStatus
    input_hash: str | None = None
    # additive (C.9 engine input file, serious-flag review gate)
    engine_input_sha256: str | None = additive_field(default=None)
    """sha256 of ``engine_input/{loan_id}.json`` as written."""
    engine_input_redacted: bool = additive_field(default=False)
    """True: NCREIF series removed from the engine input file (H.1); the index approach cannot be re-run from it alone."""
    review_status: ReviewGate | None = additive_field(default=None)
    serious_flags: tuple[SeriousFlag, ...] = additive_field(default=())
    review_signoff: ReviewSignoff | None = additive_field(default=None)
    loan_input_hash: str | None = additive_field(default=None)
    """Hash of the loan's ``LoanInput`` (plan 2.3); ``None`` when the loan has no loan terms."""
    legacy_input_hash: str | None = additive_field(default=None)
    """``EngineInput.legacy_input_hash`` (review 2026-11-25): the input hash before the index vintage label was left out.
    A sign-off given under it still applies; ``None`` for an output written before this field."""


class RunManifest(Contract):
    """``output/run_manifest.json``."""

    batch_label: str
    started_at: datetime
    finished_at: datetime | None = None
    code_version: str
    config_hash: str | None = None
    reference_vintages: dict[str, str] = Field(default_factory=dict)
    input_hashes: dict[str, str] = Field(default_factory=dict)
    loans: tuple[RunManifestLoan, ...] = ()
    counts: dict[LoanStatus, int] = Field(default_factory=dict)
    loan_input_hashes: dict[str, str] = additive_field(default_factory=dict)
    """``loan_id`` -> ``loan_input_hash`` for the loans with loan terms (plan 2.4, row 52)."""
    rate_curves: dict[str, str] = additive_field(default_factory=dict)
    """Informational: index -> ``curve_date`` of each curve the run used (plan 4.5). Not part of ``_vintages``."""
    value_benchmark_vintages: tuple[str, ...] = additive_field(default=())
    """Informational (review 2026-11-25): the NCREIF value vintages the loans of this output carry, sorted (a partial run
    may keep loans read from an older vintage). ``()`` when no loan has a benchmark."""
    value_benchmark: dict[str, str] = additive_field(default_factory=dict)
    """Informational (docs/VALUE_BENCHMARK_PLAN.md 4.3): ``vintage``, ``sha256`` and ``quarter`` of the NCREIF value
    benchmark the run used. Not part of ``_vintages``, so a new vintage never blocks a partial run."""
    rent_index: dict[str, str] = additive_field(default_factory=dict)
    """Informational (MARKET_RENT_PLAN 3.6): ``vintage``, ``sha256`` and ``source`` of the rent index the run used.
    Written by P3 only; empty (and so left out of the JSON) until then. Not part of ``_vintages``."""
    code_hash: str | None = additive_field(default=None)
    """sha256 of the ``avm`` package source the run used (``avm.cli.batch.code_fingerprint``, 2026-11-25 review).  A
    partial run refuses when it differs from the current code's; a manifest without it (``None``) differs too, so
    the first partial run after this field existed is a full run.  Not part of ``_vintages`` or ``config_hash``."""


__all__ = [
    "ApproachValue",
    "BridgeResult",
    "BridgeState",
    "BridgeStep",
    "DcfResult",
    "EngineResult",
    "TenantRecoveries",
    "TenantRecoveryRow",
    "ErrorLogRecord",
    "IndexAltRow",
    "IndexResult",
    "InPlaceResult",
    "InPlaceRevenue",
    "ReconApproach",
    "ReconResult",
    "RolloverRow",
    "RunManifest",
    "RunManifestLoan",
    "RunMeta",
    "SCHEDULE_LINE_IDS",
    "SCHEDULE_LINE_PREFIXES",
    "Schedule",
    "SchedulePeriod",
    "SensitivityGrid",
    "Sensitivities",
    "TornadoRow",
    "VALUATIONS_CSV_COLUMNS",
    "ValuationRow",
]
