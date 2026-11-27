"""Review fixes (reporting): the recalculated workbook matches the engine.

Each case edits the office_001 engine input (or the multifamily variant) into a
shape the layout formulas got wrong, runs the engine, builds the layout and
evaluates it with the pure-Python evaluator (what Excel/LibreOffice compute on
recalculation, not the cached engine values).
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from avm.contracts import EngineInput, add_months
from avm.engine.run import value_loan
from avm.reporting import layout

ROOT = Path(__file__).resolve().parents[2]
OFFICE = ROOT / "tests" / "golden" / "office_001" / "engine_input.json"


def _office() -> dict:
    d = json.loads(OFFICE.read_text())
    d.pop("input_hash", None)
    return d


def _run(d: dict):
    res = value_loan(EngineInput.model_validate(d), sensitivities=False)
    b = layout.build(res)
    vals = b.evaluate("pure")
    return res, b, vals


def _row(b, vals, key: str, n: int) -> list[float]:
    s, r, c = b.resolve(key)
    return [vals[(s, r, c + t)] for t in range(n)]


def test_capital_items_past_dated_and_beyond_horizon_book_like_engine():
    d = _office()
    a0 = EngineInput.model_validate(d).analysis_start
    d["capital_items"] = [
        {"date": add_months(a0, -2).isoformat(), "amount": 100000.0, "description": "past"},
        {"date": add_months(a0, 12 * 20).isoformat(), "amount": 777.0, "description": "beyond"},
    ]
    res, b, vals = _run(d)
    eng = list(res.schedule.lines["capital_items"])
    assert eng[0] == pytest.approx(100000.0) and sum(eng) == pytest.approx(100000.0)
    assert _row(b, vals, "cf.capital_items", len(eng)) == pytest.approx(eng)
    assert b.named_values(vals)["Val_DCF"] == pytest.approx(res.dcf.value, rel=1e-9)


def test_capital_items_placeholder_books_nothing():
    d = _office()
    d["capital_items"] = []
    res, b, vals = _run(d)
    eng = list(res.schedule.lines["capital_items"])
    assert _row(b, vals, "cf.capital_items", len(eng)) == pytest.approx([0.0] * len(eng))


def test_unit_kernel_quantity_prefers_unit_mix_over_unit_count():
    spec = importlib.util.spec_from_file_location("_reporting_fixtures", ROOT / "tests" / "reporting" / "conftest.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    d = mod.multifamily_dict()["inputs"]
    d.pop("input_hash", None)
    d["property"]["unit_count"] = sum(u["units"] for u in d["unit_mix"]) + 10
    res, b, vals = _run(d)
    assert _row(b, vals, "cf.reserves", 1)[0] == pytest.approx(res.schedule.lines["reserves"][0])
    s, r, c = b.resolve("dc.value")
    assert vals[(s, r, c)] == pytest.approx(res.dcf.value, rel=1e-9)


def test_generation0_free_rent_carries_in_place_escalation():
    d = _office()
    tgt = next(c for c in d["cohorts"]
               if c["bucket"] not in ("VACANT", "MTM", "BEYOND") and (c["months_to_expiry"] or 0) > 30)
    tgt["free_rent_remaining"] = 18.0
    for s in d["rent_roll"]:
        if s["suite_id"] in tgt["suite_ids"]:
            s["free_rent_months"] = 18.0
    res, b, vals = _run(d)
    eng = list(res.schedule.lines["free_rent"])
    assert eng[1] > 0
    assert _row(b, vals, "cf.free_rent", len(eng)) == pytest.approx(eng)


def test_index_single_quarter_with_publication_lag():
    d = _office()
    d["origination"]["date"] = "2026-04-20"
    s = d["ncreif"]
    n = s["quarters"].index(20262) + 1
    for k in ("quarters", "income_return", "capital_return", "price_change", "cap_rate", "prop_count", "mvi"):
        if s.get(k) is not None:
            s[k] = s[k][:n]
    s["last_published"] = 20262
    d["settings"]["index"]["embed_series"] = True
    res, b, vals = _run(d)
    ix = res.indexing
    assert ix.quarters == (20262,) and ix.lag_quarters > 0
    nv = b.named_values(vals)
    assert nv["Idx_A"] == pytest.approx(ix.A, rel=1e-12)
    assert nv["Val_Index"] == pytest.approx(ix.value, rel=1e-12)
    assert nv["Checks_AllPass"] is True


def test_retail_anchor_renewal_probability_extra_is_the_value_used():
    t = OFFICE.read_text().replace('"office|', '"anchor|').replace('"unit_type": "office"', '"unit_type": "anchor"')
    d = json.loads(t)
    d.pop("input_hash", None)
    d["property"]["property_type"] = "retail"
    d["property"]["subtype"] = None
    ut = d["assumptions"]["unit_types"]
    ut["anchor"] = {**ut.pop("office"), "unit_type": "anchor"}
    d["assumptions"]["extra"]["anchor_renewal_probability"] = {
        "value": 0.95, "unit": "share", "prov": {"source_type": "library", "locator": "x"}}
    res, b, vals = _run(d)
    assert {round(r.renewal_prob, 6) for r in res.rollover if r.bucket != "VACANT"} == {0.95}
    nv = b.named_values(vals)
    assert nv["Val_DCF"] == pytest.approx(res.dcf.value, rel=1e-9)
    assert nv["Checks_AllPass"] is True


def test_index_single_quarter_same_quarter_weight_cached_as_used():
    d = _office()
    d["as_of"] = "2026-09-15"  # mid-quarter, so (as_of - d0) differs from the rest of q0 (ix.w0)
    d["origination"]["date"] = "2026-08-10"  # same quarter as as_of (20263, published)
    d["settings"]["index"]["embed_series"] = True
    res, b, vals = _run(d)
    ix = res.indexing
    assert ix.quarters == (20263,) and ix.lag_quarters == 0
    s, r, c = b.resolve("ixq")
    cell = b.sheets[s].cells[(r, c + 7)]  # weight column
    assert cell.engine == pytest.approx(vals[(s, r, c + 7)], abs=1e-15)
    nv = b.named_values(vals)
    assert nv["Idx_A"] == pytest.approx(ix.A, rel=1e-12)
    assert nv["Checks_AllPass"] is True
