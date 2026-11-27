"""Property-type module protocol, ``RevenueSchedule``, and the fixed function
signatures between engine work packages (B.14, G).

Wave-1 packages code against these Protocols; stubs and fakes must satisfy
them.  Changing a signature here is a contract change.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Literal, Protocol, runtime_checkable

from pydantic import Field, model_validator

from avm.contracts.base import Contract, additive_field
from avm.contracts.config import IndexConfig, Settings
from avm.contracts.enums import Approach, DiscountTiming, PropertyType, RecoveryStructure
from avm.contracts.flags import ValidationFlag
from avm.contracts.inputs import EngineInput, IndexSeries, Origination
from avm.contracts.periods import Grid
from avm.contracts.results import (
    ApproachValue,
    BridgeResult,
    DcfResult,
    EngineResult,
    IndexResult,
    InPlaceResult,
    InPlaceRevenue,
    ReconResult,
    RolloverRow,
)

_PER_PERIOD = (
    "base_rent",
    "free_rent",
    "turnover_vacancy",
    "ti",
    "lc",
    "occupancy",
    "occ_in_place",
    "occ_rolled",
)


class QuantityGroup(Contract):
    """A second (or further) quantity group of a module (B.2 quantity note; additive, I1).

    No built-in module uses a second group since data centers moved to the SF
    basis (one SF group); the field stays for additive compatibility.  The
    ``RevenueSchedule`` occupancy lines are the *primary* group's; each
    further group reports its own quantity and physical occupancy here.
    """

    quantity: float = Field(gt=0)
    quantity_unit: Literal["sf", "unit", "kw"]
    occupancy: tuple[float, ...]
    occ_in_place: tuple[float, ...]
    occ_rolled: tuple[float, ...]


class RevenueSchedule(Contract):
    """Revenue-side output of a module, every list of length K (B.14).

    * ``base_rent``, ``free_rent`` (deducted in EGI), ``turnover_vacancy``
      (downtime + structural vacancy at market; unit kernels: physical vacancy).
    * ``other_income_lines``: ``code -> per-period $`` for module-generated
      income (storage ancillary, seniors care/community fees, mall specialty);
      ``EngineInput.other_income_lines`` are projected by the engine, not here.
    * ``ti``/``lc``: leasing capital (unit kernels put turn cost in ``ti``).
    * ``occupancy`` = ``occ_in_place + occ_rolled`` (physical; B.2/B.9).
    * ``generations``: rollover rows (empty for unit kernels).
    * ``power_reimbursement`` and ``power_scale`` only for data centers
      (``power_scale_t = SF_leased_t / SF_leased_base``, the factor on the power
      opex line and its reimbursement, B.5).
    * ``gpr``/``loss_to_lease`` only for multifamily (display).

    Additive fields (I1, docs/CONTRACT_CHANGES.md):

    * ``superseded_income_codes``: codes of ``EngineInput.other_income_lines``
      the engine must **not** project because the module models that income
      itself (storage ancillary, seniors care, multifamily RUBS).  In-place
      other income (B.8) still uses every input line's statement amount.
    * ``groups``: further quantity groups keyed by name (``"sf"``), each with
      its own quantity and occupancy; the top-level occupancy lines and
      ``quantity`` stay the primary group's.
    """

    base_rent: tuple[float, ...]
    free_rent: tuple[float, ...]
    turnover_vacancy: tuple[float, ...]
    other_income_lines: dict[str, tuple[float, ...]] = Field(default_factory=dict)
    ti: tuple[float, ...]
    lc: tuple[float, ...]
    occupancy: tuple[float, ...]
    occ_in_place: tuple[float, ...]
    occ_rolled: tuple[float, ...]
    generations: tuple[RolloverRow, ...] = ()
    quantity: float = Field(gt=0)
    power_reimbursement: tuple[float, ...] | None = None
    power_scale: tuple[float, ...] | None = None
    gpr: tuple[float, ...] | None = None
    loss_to_lease: tuple[float, ...] | None = None
    superseded_income_codes: tuple[str, ...] = additive_field(default=())
    groups: dict[str, QuantityGroup] = additive_field(default_factory=dict)

    @model_validator(mode="after")
    def _lengths(self) -> "RevenueSchedule":
        k = len(self.base_rent)
        series = {n: getattr(self, n) for n in _PER_PERIOD}
        series.update({f"other_income.{c}": v for c, v in self.other_income_lines.items()})
        for n in ("power_reimbursement", "power_scale", "gpr", "loss_to_lease"):
            if getattr(self, n) is not None:
                series[n] = getattr(self, n)
        for g, grp in self.groups.items():
            for n in ("occupancy", "occ_in_place", "occ_rolled"):
                series[f"groups.{g}.{n}"] = getattr(grp, n)
        for name, vals in series.items():
            if len(vals) != k:
                raise ValueError(f"{name} has length {len(vals)}, expected {k}")
        return self

    @property
    def k(self) -> int:
        """Number of periods."""
        return len(self.base_rent)


@runtime_checkable
class PropertyTypeModule(Protocol):
    """A property type plug-in (B.14), registered in ``engine.types.registry``."""

    key: PropertyType
    kernel: Literal["leased", "unit"]
    quantity_unit: Literal["sf", "unit", "kw"]
    recovery_structure_default: RecoveryStructure
    ncreif_type: str
    ncreif_subtype: str | None
    unit_types: tuple[str, ...]
    required_fields: tuple[str, ...]
    base_weights: dict[Approach, float]

    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule: ...

    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue: ...

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]: ...


# ---------------------------------------------------------------- fixed cross-WP signatures


class LeasedRevenueBuilder(Protocol):
    """``engine.revenue_leased.build(inp, grid, unit_types)`` (WP1, used by WP2)."""

    def __call__(self, inp: EngineInput, grid: Grid, unit_types: tuple[str, ...]) -> RevenueSchedule: ...


class DcfValueFn(Protocol):
    """``engine.dcf.value`` (WP1; used directly by Tier A parity).

    Exactly one of (``noi_terminal`` + ``exit_cap``) or ``reversion_net``.
    ``timing`` may be ``monthly`` here (parity only).
    """

    def __call__(
        self,
        cash_flows: Sequence[float],
        r: float,
        delta: float,
        timing: DiscountTiming | str,
        *,
        noi_terminal: float | None = None,
        exit_cap: float | None = None,
        selling_cost: float = 0.0,
        reversion_net: float | None = None,
    ) -> DcfResult: ...


class IndexValueFn(Protocol):
    """``engine.indexing.index_value`` (WP3)."""

    def __call__(
        self,
        orig: Origination,
        series: IndexSeries,
        as_of: date,
        cfg: IndexConfig,
    ) -> IndexResult: ...


class ReconcileFn(Protocol):
    """``engine.reconcile.reconcile`` (WP3). Missing approaches are absent from ``values``."""

    def __call__(
        self,
        values: dict[Approach, ApproachValue],
        weights: dict[Approach, float],
        confidence: dict[Approach, float],
        cfg: Settings,
    ) -> ReconResult: ...


class BridgeBuildFn(Protocol):
    """``engine.bridge.build`` (WP3).

    ``appreciation`` is the index factor ``A`` needed by the two-step fallback
    (``V_0 * (A - 1)``); ``None`` when no index result exists.
    """

    def __call__(
        self,
        orig: Origination,
        in_place: InPlaceResult,
        v: float,
        dcap_ncreif: float,
        *,
        appreciation: float | None = None,
    ) -> BridgeResult: ...


class ValueLoanFn(Protocol):
    """``engine.run.value_loan`` (WP1): pure, deterministic."""

    def __call__(self, inp: EngineInput) -> EngineResult: ...


__all__ = [
    "BridgeBuildFn",
    "DcfValueFn",
    "IndexValueFn",
    "LeasedRevenueBuilder",
    "PropertyTypeModule",
    "QuantityGroup",
    "ReconcileFn",
    "RevenueSchedule",
    "ValueLoanFn",
]
