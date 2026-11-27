"""Market value benchmark result and settings (docs/VALUE_BENCHMARK_PLAN.md 5.1).

``ValueBenchmark`` is the cross-check of the DCF value against an NCREIF value cell.  It sits on ``EngineResult.benchmark``
(additive, set after the engine by ``cli.benchmark_stage``); nothing in it enters ``EngineInput`` or any hash, and it
never changes the reconciled value, the status, the confidence or the review gate.  Every optional figure is blank when
it does not apply, so a result without a benchmark dumps exactly the bytes it dumped before.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from avm.contracts.base import Contract, additive_field

BenchmarkStatus = Literal["ok", "no_data", "not_applicable", "missing_quantity"]
BenchmarkBasis = Literal["sf", "unit"]
BenchmarkPosition = Literal["below", "inside", "above"]
BenchmarkSkipReason = Literal["masked", "below_min", "no_spread"]


class ValueBenchmarkSettings(Contract):
    """``value_benchmark:`` block of ``config/avm.yaml`` (plan 5.1). Left out of ``config_hash`` at the defaults."""

    enabled: bool = True
    low_percentile: float = Field(default=0.10, gt=0.0, lt=0.5)
    high_percentile: float = Field(default=0.90, gt=0.5, lt=1.0)
    min_prop_count: int = Field(default=10, ge=1)
    sigma_floor: float = Field(default=0.25, gt=0.0)
    sigma_cap: float = Field(default=1.00, gt=0.0)
    embed_cell: bool = True
    """Per-quantity cell figures are written to the workbook, JSON and CSV (user, 2026-11-25)."""

    @model_validator(mode="after")
    def _floor_not_above_cap(self) -> "ValueBenchmarkSettings":
        if self.sigma_floor > self.sigma_cap:
            raise ValueError(f"sigma_floor ({self.sigma_floor}) must not exceed sigma_cap ({self.sigma_cap})")
        return self


class BenchmarkCut(Contract):
    """The NCREIF cell the benchmark was read from (plan 3.2)."""

    property_type: str
    property_subtype: str | None = None
    geo_level: str
    """``cbsa`` (the only level used, user decision 2026-11-25)."""
    geo_code: str
    cbsa_vintage: str | None = None
    age_band: str
    level_rank: int = Field(ge=0)
    """Position in the CBSA fallback chain, ranks 0 to 5: subtype then type (not mall), each at the specific band, the
    wide band, then all ages (user decision 2026-11-25: no geographic fallback). 0 is the first choice. This is the
    ``benchmark_level`` column of ``valuations.csv``."""
    description: str
    """Plain words, e.g. ``Office: Suburban, CBSA 19100, year built 2000-2009``."""


class BenchmarkStep(Contract):
    """One step of the fallback trail that was passed over (plan 3.2): why it was not used."""

    rank: int
    geo_level: str
    geo_code: str
    property_type: str
    property_subtype: str | None = None
    age_band: str
    reason: BenchmarkSkipReason
    """``masked``: NCREIF publishes no cell here (small or suppressed). ``below_min``: the cell exists but has fewer
    properties than the minimum. ``no_spread``: the cell has no spread figures (sd or ln_sd blank), so no range can be
    made from it (skipped like ``below_min``; the trail says "no spread figures")."""
    prop_count: int | None = None


class ValueBenchmark(Contract):
    """``EngineResult.benchmark``: the NCREIF value benchmark of one loan (plan 5.1)."""

    status: BenchmarkStatus
    note: str | None = None
    """Why there is no benchmark, or why a fallback or a lag applies."""
    basis: BenchmarkBasis | None = None
    quantity: float | None = None
    quantity_source: str | None = None
    """Where the quantity came from, e.g. ``property.yaml nra_sf`` or ``property.yaml unit_count``."""
    value: float | None = None
    """Benchmark value in dollars: the median per quantity times the quantity."""
    low: float | None = None
    high: float | None = None
    p25: float | None = None
    p75: float | None = None
    per_quantity_median: float | None = additive_field(default=None)
    per_quantity_low: float | None = additive_field(default=None)
    per_quantity_high: float | None = additive_field(default=None)
    per_quantity_p25: float | None = additive_field(default=None)
    per_quantity_p75: float | None = additive_field(default=None)
    mean: float | None = additive_field(default=None)
    """Equal-weighted mean of value per quantity in the cell (the workbook shows how the range is built)."""
    sd: float | None = additive_field(default=None)
    moments: Literal["log", "plain"] | None = additive_field(default=None)
    """Which moments the cell gave: ``log`` (ln_mean, ln_sd: mu = ln_mean) or ``plain`` (mean, sd)."""
    mu: float | None = additive_field(default=None)
    sigma: float | None = additive_field(default=None)
    """Lognormal parameters used (after the floor and cap)."""
    sigma_raw: float | None = additive_field(default=None)
    z_low: float | None = additive_field(default=None)
    """Standard normal quantiles of the low and high percentiles (constants shown in the workbook)."""
    z_high: float | None = additive_field(default=None)
    dcf_value: float | None = None
    dcf_per_quantity: float | None = None
    ratio: float | None = None
    """DCF value over the benchmark median."""
    percentile: float | None = None
    """Where the DCF value per quantity sits in the cell's distribution (0 to 1)."""
    position: BenchmarkPosition | None = None
    ratio_reconciled: float | None = None
    """Reconciled value over the benchmark median. Information only."""
    cut: BenchmarkCut | None = None
    trail: tuple[BenchmarkStep, ...] = ()
    """The steps passed over (for ``ok``), or every CBSA step tried (for ``no_data``)."""
    cbsa_code: str | None = None
    """The CBSA the benchmark was read for (the only geography used; user decision 2026-11-25)."""
    prop_count: int | None = None
    quarter: int | None = None
    """``yyyyq`` of the cell read."""
    as_of_quarter: int | None = None
    lag_quarters: int | None = None
    vintage: str | None = None
    vintage_sha256: str | None = None
    occupancy: float | None = None
    """Physical occupancy at as-of (information: shown in the V-EN-21 message; NCREIF values are for operating properties)."""
    year_built: int | None = None
    year_built_source: str | None = None
    loan_balance: float | None = None
    """Current loan balance used for the LTV figures (blank without a balance)."""
    ltv_at_benchmark: float | None = None
    """Reserved for the risk rating (plan 5.6): current balance over the benchmark value."""
    ltv_at_benchmark_low: float | None = None
    embed_cell: bool = True
    """Copied from the setting so a reader knows whether the cell figures were written (plan 5.5)."""
    settings: ValueBenchmarkSettings | None = None
    """The settings the range was made with (percentiles, minimum count, sigma floor and cap)."""


__all__ = ["BenchmarkCut", "BenchmarkStep", "ValueBenchmark", "ValueBenchmarkSettings"]
