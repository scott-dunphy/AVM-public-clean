"""B.11 reconciliation (WP3)."""

from __future__ import annotations

import pytest

from avm.contracts import DEFAULT_WEIGHTS, Approach, ApproachValue, PropertyType, Settings
from avm.engine.reconcile import reconcile
from tests.conftest import GOLDEN_DIR, read_json

D, C, I = Approach.DCF, Approach.CAP, Approach.INDEX  # noqa: E741
CFG = Settings()


def av(a, v):
    return ApproachValue(approach=a, value=v)


VALUES = {D: av(D, 12_000_000), C: av(C, 11_000_000), I: av(I, 10_000_000)}
W = DEFAULT_WEIGHTS[PropertyType.OFFICE]


def test_weights_renormalize_with_confidence():
    conf = {D: 0.8, C: 0.9, I: 0.7}
    r = reconcile(VALUES, W, conf, CFG)
    raw = {k: W[k] * conf[k] for k in W}
    tot = sum(raw.values())
    rows = {a.approach: a for a in r.approaches}
    for k in W:
        assert rows[k].weight == pytest.approx(raw[k] / tot)
        assert rows[k].base_weight == W[k] and rows[k].confidence == conf[k]
    assert sum(a.weight for a in r.approaches) == pytest.approx(1.0)
    assert r.value == pytest.approx(sum(raw[k] / tot * VALUES[k].value for k in W))
    assert r.dispersion == pytest.approx(2_000_000 / r.value)
    assert r.value_rounded == CFG.rounding.round_value(r.value)
    # default confidence of 1 reproduces base weights
    r1 = reconcile(VALUES, W, {}, CFG)
    assert {a.approach: a.weight for a in r1.approaches} == pytest.approx(W)


def test_dropped_approach():
    vals = {D: VALUES[D], I: VALUES[I]}  # cap dropped (NOI_ip <= 0)
    r = reconcile(vals, W, {D: 1.0, C: 1.0, I: 1.0}, CFG)
    rows = {a.approach: a for a in r.approaches}
    assert [a.approach for a in r.approaches] == [D, C, I]
    assert rows[C].value is None and rows[C].weight == 0.0
    assert rows[D].weight == pytest.approx(W[D] / (W[D] + W[I])) and rows[I].weight == pytest.approx(W[I] / (W[D] + W[I]))
    # zero confidence also drops (V-APP-01 -> index confidence 0)
    r2 = reconcile(VALUES, W, {I: 0.0}, CFG)
    rows2 = {a.approach: a for a in r2.approaches}
    assert rows2[I].weight == 0.0 and rows2[I].value == VALUES[I].value
    assert r2.dispersion == pytest.approx(1_000_000 / r2.value)  # index excluded
    with pytest.raises(ValueError):
        reconcile({}, W, {}, CFG)
    with pytest.raises(ValueError):
        reconcile(VALUES, W, {D: 0.0, C: 0.0, I: 0.0}, CFG)


def test_no_range_and_old_results_still_load():
    """The low/high range was removed 2026-11-21; a result written before that still validates (keys dropped)."""
    from avm.contracts import ReconResult, ValuationRow

    r = reconcile(VALUES, W, {}, CFG)
    assert "low" not in r.model_dump() and all("low" not in a for a in r.model_dump()["approaches"])
    old = r.model_dump(mode="json")
    old.update(low=1.0, high=2.0)
    old["approaches"][0].update(low=1.0, high=2.0)
    assert ReconResult.model_validate(old) == r
    assert ValuationRow.model_validate({"loan_id": "L1", "status": "OK", "value_low": 1.0, "value_high": 2.0}).loan_id == "L1"


def test_single_approach():
    r = reconcile({C: VALUES[C]}, W, {}, CFG)
    assert r.value == VALUES[C].value
    assert {a.approach: a.weight for a in r.approaches} == {D: 0.0, C: 1.0, I: 0.0}
    assert r.dispersion == 0.0


def test_office_matches_sample_result():
    s = read_json(GOLDEN_DIR / "office_001" / "sample_result.json")["reconciliation"]
    vals = {Approach(a["approach"]): ApproachValue(approach=a["approach"], value=a["value"]) for a in s["approaches"]}
    r = reconcile(vals, W, {D: 1.0, C: 1.0, I: 1.0}, CFG)
    for k in ("value", "value_rounded", "dispersion"):
        assert getattr(r, k) == pytest.approx(s[k], rel=1e-12), k
