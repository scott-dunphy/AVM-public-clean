"""Reconciliation of the dcf / cap / index approaches (B.11).

::

    w_k  = w0_k * s_k / sum_j w0_j * s_j          (over approaches present in ``values``)
    V    = sum_k w_k * V_k
    dispersion = (max_k V_k - min_k V_k) / V       (approaches with w_k > 0)

Base weights come from the caller (``EngineInput.weights``, filled from
``Config.weights`` / ``DEFAULT_WEIGHTS`` placeholders, B.14, H.2 #4);
confidence ``s_k`` from ``EngineInput.confidence`` after engine-side deductions.
An approach absent from ``values`` or with a value ``<= 0`` is dropped (B.8:
e.g. ``NOI_ip <= 0``, a cap or DCF value not positive after capital items, no
reviewed appraisal): it keeps a row with ``value None`` and weight 0 and the
weights renormalise over the rest.  If no approach has positive ``w0 * s`` a
``ValueError`` is raised (loan status ``FAILED_ENGINE``).  Flags V-EN-08 /
V-EN-09 / V-EN-16 are raised by the validation layer from this result
(``ReconResult`` carries no flags).

No low/high range (removed 2026-11-21, user: "remove low and high").

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from avm.contracts import Approach, ApproachValue, ReconApproach, ReconResult, Settings

APPROACH_ORDER: tuple[Approach, ...] = (Approach.DCF, Approach.CAP, Approach.INDEX)


def reconcile(
    values: dict[Approach, ApproachValue],
    weights: dict[Approach, float],
    confidence: dict[Approach, float],
    cfg: Settings,
) -> ReconResult:
    """Confidence-weighted reconciliation (B.11)."""
    keys = list(APPROACH_ORDER)
    values = {a: v for a, v in values.items() if v.value > 0.0}  # a non-positive value is a dropped approach (B.8)

    raw: dict[Approach, float] = {}
    conf: dict[Approach, float] = {}
    for a in keys:
        s = min(1.0, max(0.0, confidence.get(a, 1.0)))
        conf[a] = s
        raw[a] = weights.get(a, 0.0) * s if a in values else 0.0
    total = sum(raw.values())
    if total <= 0.0:
        raise ValueError("no valuation approach survives reconciliation (FAILED_ENGINE)")
    w = {a: raw[a] / total for a in keys}
    live = [a for a in keys if w[a] > 0.0]

    v = sum(w[a] * values[a].value for a in live)
    if v <= 0.0:
        raise ValueError(f"reconciled value is not positive ({v})")
    pts = [values[a].value for a in live]
    dispersion = (max(pts) - min(pts)) / v

    rows = tuple(
        ReconApproach(
            approach=a,
            value=values[a].value if a in values else None,
            base_weight=weights.get(a, 0.0),
            confidence=conf[a],
            weight=min(1.0, w[a]),
        )
        for a in keys
    )
    return ReconResult(
        approaches=rows,
        value=v,
        value_rounded=cfg.rounding.round_value(v),
        dispersion=dispersion,
    )


__all__ = ["APPROACH_ORDER", "reconcile"]
