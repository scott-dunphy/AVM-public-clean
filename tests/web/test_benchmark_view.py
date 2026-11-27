"""The Value a Loan page's benchmark block: the view the page renders (docs/VALUE_BENCHMARK_PLAN 5.4). Nothing is
recomputed in the page; the view copies what the engine step wrote."""

from __future__ import annotations

import avm.web.assumptions_used as au
from avm.cli.benchmark_stage import for_output
from avm.reference import value_benchmark as vb
from avm.contracts.benchmark import ValueBenchmark, ValueBenchmarkSettings
from tests.benchmark_helpers import CBSA, cell_rows
from tests.reporting.conftest import restamp, sample_dict


def _result_with_benchmark(tmp_path):
    res = restamp(sample_dict())
    vb.store(tmp_path / "vb", "2026Q3", cell_rows(log_moments=True), built_at="2026-11-25T00:00:00+00:00", source="t")
    v = vb.load(tmp_path / "vb")
    t = vb.Target(basis="sf", property_type="Office", property_subtype=None, geo=vb.GeoKeys(cbsa=CBSA), year_built=None)
    bm = vb.compute(v, t, as_of_yyyyq=20263, quantity=res.inputs.property.nra_sf, quantity_source="property.yaml nra_sf",
                    settings=ValueBenchmarkSettings(), dcf_value=res.dcf.value if res.dcf else None,
                    reconciled_value=res.reconciliation.value if res.reconciliation else None, loan_balance=None)
    return res.model_copy(update={"benchmark": for_output(bm)})


def test_view_is_none_without_a_benchmark():
    assert au.benchmark_view(restamp(sample_dict())) is None
    basis = au.valuation_basis(restamp(sample_dict()))
    assert basis["benchmark"] is None
    assert "year_built" in basis["property"]


def test_view_copies_the_engine_figures(tmp_path):
    res = _result_with_benchmark(tmp_path)
    view = au.valuation_basis(res)["benchmark"]
    bm = res.benchmark
    assert view["status"] == "ok" and view["value"] == bm.value and view["low"] == bm.low and view["high"] == bm.high
    assert view["position"] == bm.position and view["cut"] == bm.cut.description
    assert view["vintage"] == "2026Q3" and view["quantity"] == res.inputs.property.nra_sf


def test_view_of_a_refused_benchmark_says_why(tmp_path):
    res = restamp(sample_dict()).model_copy(update={"benchmark": ValueBenchmark(status="no_data",
                                                                               note="value benchmark not used: x")})
    view = au.benchmark_view(res)
    assert view["status"] == "no_data" and view["note"].startswith("value benchmark not used")
