"""``value_loan`` end to end: office golden, determinism, purity.

The engine golden ``tests/engine/golden/office_001_expected.json`` is produced
by integration I1 with the real WP2 office module and the WP3 indexing,
reconciliation and bridge (default dependencies, no stubs).
Regenerate: ``AVM_REGEN_ENGINE_GOLDEN=1 .venv/bin/python -m pytest tests/engine/test_run.py``.
"""

from __future__ import annotations

import builtins
import json
import math
import os
import socket
from pathlib import Path

import pytest

from avm.contracts import EngineResult
from avm.engine.run import value_loan

GOLDEN_FILE = Path(__file__).resolve().parent / "golden" / "office_001_expected.json"


def _close(a, b, path="$"):
    if isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), f"{path}: keys differ"
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), f"{path}: length differs"
        for i, (x, y) in enumerate(zip(a, b)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9), f"{path}: {a} != {b}"
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


def test_office_golden_end_to_end(office_input):
    res = value_loan(office_input)
    got = json.loads(res.model_dump_json())
    if os.environ.get("AVM_REGEN_ENGINE_GOLDEN") == "1":
        GOLDEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN_FILE.write_text(res.model_dump_json(indent=2) + "\n")
    expected = json.loads(GOLDEN_FILE.read_text())
    EngineResult.model_validate(expected)
    _close(got, expected)
    # closed-form anchors (hand calc, tests/golden/office_001/NOTES.md)
    assert res.in_place.value == pytest.approx(768_440.0 / 0.065 - 150_000.0, rel=1e-12)  # trailing-12 NOI capitalized
    assert res.schedule.lines["recoveries"][0] == pytest.approx((615_000.0 - 360_000.0) * 0.8)
    assert res.schedule.lines["base_rent"][0] == pytest.approx(1_230_000.0 + 5_000 * 32.0 / 12 * 6)
    assert res.dcf.hold_periods == 10 and len(res.schedule.periods) == 11
    assert res.schedule.lines["discount_factor"][10] == 0.0 and res.schedule.lines["pv"][10] == 0.0
    assert res.dcf.implied_going_in_cap == pytest.approx(res.schedule.lines["noi"][0] / res.dcf.value)
    assert res.dcf.noi_terminal == pytest.approx(res.schedule.lines["noi"][10])
    # real WP3 pieces are wired (hand calc B.10: tests/golden/office_001/expected_hand_calc.json)
    assert res.indexing is not None and res.indexing.value == pytest.approx(11_199_368.183232045, rel=1e-9)  # V0 x A
    assert res.bridge is not None and res.reconciliation is not None


def test_deterministic_bytes(office_input):
    a = value_loan(office_input).model_dump_json()
    b = value_loan(office_input).model_dump_json()
    assert a == b


def test_no_io(office_input, monkeypatch):
    value_loan(office_input)  # warm: lazy imports cached

    def boom(*a, **k):
        raise AssertionError("engine attempted I/O")

    monkeypatch.setattr(builtins, "open", boom)
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    res = value_loan(office_input)
    assert res.dcf.value > 0


def test_default_deps_are_the_real_modules(office_input):
    """I1: the default path resolves the WP2 registry module and the WP3 functions."""
    from avm.engine import bridge, indexing, reconcile
    from avm.engine.run import resolve_deps
    from avm.engine.types import registry

    d = resolve_deps(office_input)
    assert d.module is registry.get("office")
    assert (d.index_fn, d.reconcile_fn, d.bridge_fn) == (indexing.index_value, reconcile.reconcile, bridge.build)


@pytest.mark.parametrize("missing", ["avm.engine.types", "avm.engine.indexing", "avm.engine.reconcile", "avm.engine.bridge"])
def test_no_stub_fallback_on_default_path(office_input, monkeypatch, missing):
    """I1: a missing WP2/WP3 module is an error, never a silent stub."""
    import importlib
    import sys

    parent, _, child = missing.rpartition(".")
    monkeypatch.setitem(sys.modules, missing, None)  # import -> ImportError
    monkeypatch.delattr(importlib.import_module(parent), child, raising=False)
    with pytest.raises(ImportError):
        value_loan(office_input, sensitivities=False)


def test_unregistered_type_is_an_error(office_input):
    from avm.engine.types import registry

    with pytest.raises(KeyError):
        registry.get("not_a_type")


def test_status_and_quarterly_run(office_input, stub_deps):
    from avm.contracts import Settings

    res = value_loan(office_input, stub_deps, sensitivities=False)
    assert res.meta.status.value == "OK"  # only an info flag
    q = office_input.model_copy(update={"settings": Settings(frequency="quarterly")})
    rq = value_loan(q, stub_deps, sensitivities=False)
    assert len(rq.schedule.periods) == 44 and rq.dcf.hold_periods == 40
    assert rq.dcf.value == pytest.approx(res.dcf.value, rel=0.03)
