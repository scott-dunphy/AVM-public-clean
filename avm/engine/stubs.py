"""Stand-ins for WP2/WP3 pieces until integration I1 (G, WP1 "stubs until merged").

* ``LeasedStubModule``: a ``PropertyTypeModule`` for any leased type that
  delegates to ``revenue_leased.build`` / ``revenue_leased.in_place_revenue``.
* ``stub_reconcile``: minimal B.11 reconciliation with the ``ReconcileFn``
  signature (weights x confidence renormalized, weighted range with the
  minimum width, dispersion).
* There are no index or bridge stubs: without WP3 those blocks are ``None``.

Since I1 ``engine.run`` always resolves the real ``types.registry`` module and
the WP3 functions; nothing here is used on the default path.  These remain
only for explicit test injection (``engine.run.no_deps``).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from avm.contracts import (
    DEFAULT_WEIGHTS,
    Approach,
    ApproachValue,
    EngineInput,
    EngineResult,
    Grid,
    InPlaceRevenue,
    PropertyType,
    ReconApproach,
    ReconResult,
    RecoveryStructure,
    RevenueSchedule,
    Settings,
    ValidationFlag,
)
from avm.engine import revenue_leased


@dataclass
class LeasedStubModule:
    """Leased ``PropertyTypeModule`` stand-in (any leased type; no type checks)."""

    key: PropertyType = PropertyType.OFFICE
    kernel: str = "leased"
    quantity_unit: str = "sf"
    recovery_structure_default: RecoveryStructure = RecoveryStructure.NET
    ncreif_type: str = "Office"
    ncreif_subtype: str | None = None
    unit_types: tuple[str, ...] = ()
    required_fields: tuple[str, ...] = ()
    base_weights: dict[Approach, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.base_weights:
            self.base_weights = dict(DEFAULT_WEIGHTS.get(self.key, DEFAULT_WEIGHTS[PropertyType.OTHER]))

    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule:
        return revenue_leased.build(inp, grid, self.unit_types)

    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue:
        return revenue_leased.in_place_revenue(inp)

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        return []


ORDER = (Approach.DCF, Approach.CAP, Approach.INDEX)


def stub_reconcile(
    values: dict[Approach, ApproachValue],
    weights: dict[Approach, float],
    confidence: dict[Approach, float],
    cfg: Settings,
) -> ReconResult:
    """Minimal B.11: ``w_k = w0_k·s_k / Σ w0_j·s_j`` over the approaches present."""
    eff = {k: weights.get(k, 0.0) * confidence.get(k, 1.0) for k in values}
    tot = sum(eff.values())
    if not values or tot <= 0:
        raise ValueError("no approach with positive weight")
    w = {k: e / tot for k, e in eff.items()}
    v = sum(w[k] * values[k].value for k in values)
    vals = [values[k].value for k in values]
    rows = tuple(
        ReconApproach(
            approach=k,
            value=values[k].value if k in values else None,
            base_weight=weights.get(k, 0.0),
            confidence=min(1.0, max(0.0, confidence.get(k, 1.0))) if k in values else 0.0,
            weight=w.get(k, 0.0),
        )
        for k in ORDER
    )
    return ReconResult(
        approaches=rows,
        value=v,
        value_rounded=cfg.rounding.round_value(v),
        dispersion=(max(vals) - min(vals)) / v if v != 0 else 0.0,
    )


__all__ = ["LeasedStubModule", "stub_reconcile"]
