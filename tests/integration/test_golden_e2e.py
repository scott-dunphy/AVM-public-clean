"""I1: the six golden loans end to end from raw files, no stubs.

raw rent roll / operations / property.yaml / appraisal extract + synthetic
library and NCREIF series -> ``reference`` -> ``ingest.assemble`` ->
``engine.run.value_loan`` (default dependencies = WP2 registry + WP3) ->
``validation.run_engine``.

* Engine goldens: ``tests/engine/golden/{loan}_expected.json``
  (regenerate: ``AVM_REGEN_ENGINE_GOLDEN=1 .venv/bin/python -m pytest tests/integration``).
* Hand calcs (independent arithmetic, WP0): ``tests/golden/{loan}/expected_hand_calc.json``.
  Asserted here: the B.8 in-place block, the B.10 indexing products and value,
  the recovery calibration (structure, efficiency, eff_util, Stop_0) and the
  leased cohorts.  Not asserted here (covered by WP5/WP1 tests or display
  only): ``restated``, ``vacant_split``, ``value_market``, ``value_rounded``.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest

from avm.contracts import EngineInput, EngineResult
from avm.engine import recoveries
from avm.engine.run import resolve_deps, value_loan
from avm.engine.stubs import LeasedStubModule
from avm.validation import run_engine
from tests.integration.pipeline import GOLDENS, build_input
from tests.ingest.helpers import GOLDEN

ENGINE_GOLDEN = Path(__file__).resolve().parents[1] / "engine" / "golden"
REL = 1e-9


def _close(a, b, path="$"):
    if isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), f"{path}: keys differ {set(a) ^ set(b)}"
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), f"{path}: length differs"
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert math.isclose(a, b, rel_tol=REL, abs_tol=1e-9), f"{path}: {a} != {b}"
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, tuple[EngineInput, EngineResult]]:
    out = {}
    for loan in GOLDENS:
        inp, _ = build_input(tmp_path_factory.mktemp(loan), loan)
        out[loan] = (inp, value_loan(inp))
    return out


def test_office_raw_input_equals_wp0_golden(runs):
    inp, _ = runs["office_001"]
    golden = EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())
    assert inp.input_hash == golden.input_hash


@pytest.mark.parametrize("loan", GOLDENS)
def test_no_stub_on_default_path(runs, loan):
    inp, res = runs[loan]
    d = resolve_deps(inp)
    assert not isinstance(d.module, LeasedStubModule)
    assert d.module.key == inp.property.property_type
    assert res.indexing is not None and res.bridge is not None and res.reconciliation is not None


@pytest.mark.parametrize("loan", GOLDENS)
def test_engine_golden(runs, loan):
    _, res = runs[loan]
    f = ENGINE_GOLDEN / f"{loan}_expected.json"
    if os.environ.get("AVM_REGEN_ENGINE_GOLDEN") == "1":
        f.write_text(res.model_dump_json(indent=2) + "\n")
    expected = json.loads(f.read_text())
    EngineResult.model_validate(expected)
    _close(json.loads(res.model_dump_json()), expected)


@pytest.mark.parametrize("loan", GOLDENS)
def test_matches_hand_calc(runs, loan):
    inp, res = runs[loan]
    hand = json.loads((GOLDEN / loan / "expected_hand_calc.json").read_text())
    ip, h = res.in_place, hand["in_place"]
    for k in ("cap_rate", "credit_loss", "fixed_opex", "management_fee", "noi_in_place", "rev_in_place", "value", "cap_deduct"):
        assert getattr(ip, k) == pytest.approx(h[k], rel=REL), k
    assert ip.cap_source.value == h.get("cap_source", ip.cap_source.value)
    assert ip.noi_t12 == pytest.approx(h["noi_t12"], rel=REL)
    for k, v in h["rev_components"].items():
        assert ip.rev_components[k] == pytest.approx(v, rel=REL, abs=1e-9), k
    assert ip.occupancy == pytest.approx(hand["occupancy"], rel=REL)
    ix, hx = res.indexing, hand["indexing"]
    for k in ("A", "w0", "w1", "value"):
        assert getattr(ix, k) == pytest.approx(hx[k], rel=REL), k
    hr = hand["recovery"]
    assert inp.recovery.structure.value == hr["structure"]
    assert inp.recovery.efficiency == pytest.approx(hr["efficiency"], rel=REL)
    if "eff_util" in hr:
        assert inp.recovery.eff_util == pytest.approx(hr["eff_util"], rel=REL)
    if "stop_0" in hr:
        assert recoveries.base_stop(inp) == pytest.approx(hr["stop_0"], rel=REL)
    for hc in hand.get("cohorts", ()):
        c = next(c for c in inp.cohorts if c.cohort_id == hc["cohort_id"] or c.cohort_id.startswith(hc["cohort_id"] + "|"))
        assert (c.area, c.annual_rent) == pytest.approx((hc["area"], hc["annual_rent"]), rel=REL)
        if hc["months_to_expiry"] is not None:
            assert c.months_to_expiry == pytest.approx(hc["months_to_expiry"], rel=REL)


def test_office_dcf_anchors(runs):
    """Office year-1 closed forms (tests/golden/office_001/NOTES.md); DCF itself has no hand calc."""
    _, res = runs["office_001"]
    L = res.schedule.lines
    assert L["recoveries"][0] == pytest.approx((615_000.0 - 360_000.0) * 0.8)  # restated pool - Stop_0, x occ_ip
    assert L["base_rent"][0] == pytest.approx(1_230_000.0 + 5_000 * 32.0 / 12 * 6)
    assert res.dcf.noi_terminal == pytest.approx(L["noi"][10])


@pytest.mark.parametrize("loan", GOLDENS)
def test_engine_and_validation_flags_not_duplicated(runs, loan):
    _, res = runs[loan]
    extra = run_engine(res)
    engine_codes = {(f.rule_code, f.loan_id) for f in res.flags if f.rule_code.startswith("V-EN-")}
    assert not {(f.rule_code, f.loan_id) for f in extra} & engine_codes


def test_v_en_12_engine_is_authoritative(runs):
    """Storage in-place 40% above street: the module flags it once; validation adds no second V-EN-12."""
    inp, _ = runs["storage_001"]
    mix = tuple(u.model_copy(update={"in_place_monthly": u.market_monthly * 1.4}) for u in inp.unit_mix)
    res = value_loan(inp.model_copy(update={"unit_mix": mix}), sensitivities=False)
    mod = [f for f in res.flags if f.rule_code == "V-EN-12"]
    assert mod and all(f.loan_id == inp.loan_id for f in mod)
    assert not [f for f in run_engine(res) if f.rule_code == "V-EN-12"]
    # fallback: a result whose module emitted nothing still gets the validation rule
    bare = res.model_copy(update={"flags": tuple(f for f in res.flags if f.rule_code != "V-EN-12")})
    assert [f.rule_code for f in run_engine(bare)].count("V-EN-12") == len(mod)
