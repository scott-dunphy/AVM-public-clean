"""B.10 NCREIF indexing (WP3)."""

from __future__ import annotations

import math
from datetime import date

import pytest

from avm.contracts import Approach, IndexBasis, IndexConfig, IndexSeries
from avm.engine.indexing import (
    dcap_ncreif,
    index_alternatives,
    index_approach_value,
    index_value,
    quarter_weights,
)
from tests.conftest import GOLDEN_DIR, GOLDEN_LOANS, read_json
from tests.index.helpers import AS_OF, GOLDEN_CUTS, golden_origination, golden_series, make_orig, make_series

CFG = IndexConfig()


def test_partial_quarter_weights():
    # d0 2024-08-15 in 2024Q3 (92 days; Aug 15 -> Sep 30 = 46 days); as_of 2026-05-10 in 2026Q2 (91 days).
    d0, as_of = date(2024, 8, 15), date(2026, 5, 10)
    s = make_series(20243, 8, cap=[0.01, 0.02, 0.0, -0.01, 0.005, 0.003, 0.002, 0.004])
    r = index_value(make_orig(d0=d0), s, as_of, CFG)
    w0 = 46 / 92
    w1 = 40 / 91  # Apr 1 .. May 10 inclusive
    assert r.w0 == pytest.approx(w0, rel=1e-12)
    assert r.w1 == pytest.approx(w1, rel=1e-12)
    a = 1.01**w0 * 1.02 * 1.0 * 0.99 * 1.005 * 1.003 * 1.002 * 1.004**w1
    assert r.A == pytest.approx(a, rel=1e-12)
    assert r.quarters == s.quarters
    assert r.value_market == pytest.approx(10_000_000 * a, rel=1e-12)
    assert r.lag_quarters == 0
    # end-of-day convention boundaries
    _, _, w0e, _, _ = quarter_weights(date(2024, 9, 30), as_of, 20262)
    _, _, w0s, _, _ = quarter_weights(date(2024, 7, 1), as_of, 20262)
    assert w0e == 0.0 and w0s == pytest.approx(91 / 92)
    _, _, _, w1e, _ = quarter_weights(d0, date(2026, 6, 30), 20262)
    assert w1e == 1.0


def test_same_quarter():
    d0, as_of = date(2026, 7, 10), date(2026, 8, 20)
    s = make_series(20263, 1, cap=0.02, inc=0.012)
    r = index_value(make_orig(d0=d0), s, as_of, CFG)
    e = (as_of - d0).days / 92
    assert r.A == pytest.approx(1.02**e, rel=1e-12)
    assert r.I == pytest.approx(1.012**e - 1, rel=1e-12)
    assert e == pytest.approx(r.w0 + r.w1 - 1, rel=1e-12)
    # same day: no movement
    r0 = index_value(make_orig(d0=d0), s, d0, CFG)
    assert r0.A == 1.0 and r0.value == 10_000_000


def test_value_moves_on_appreciation_only():
    o = make_orig()
    a = index_value(o, make_series(20243, 9, inc=0.0125), AS_OF, CFG)
    b = index_value(o, make_series(20243, 9, inc=0.03), AS_OF, CFG)
    assert a.I != b.I
    assert a.value == b.value and a.A == b.A


def test_stops_at_last_published_quarter():
    # as_of 2026-08-20 (2026Q3) but the series ends 2026Q1 -> stop at 2026Q1, w1 = 1, lag 2.
    d0 = date(2024, 8, 15)
    s = make_series(20243, 7, cap=[0.01, 0.0, 0.0, 0.0, 0.0, 0.0, 0.02])
    r = index_value(make_orig(d0=d0), s, date(2026, 8, 20), CFG)
    assert r.quarters[-1] == 20261 and r.lag_quarters == 2 and r.w1 == 1.0
    assert r.A == pytest.approx(1.01 ** (46 / 92) * 1.02, rel=1e-12)
    # quarters published beyond last_published are ignored
    s2 = make_series(20243, 9, cap=[0.01, 0, 0, 0, 0, 0, 0.02, 0.5, 0.5], last_published=20261)
    assert index_value(make_orig(d0=d0), s2, date(2026, 8, 20), CFG).A == pytest.approx(r.A, rel=1e-12)
    # q0 is the last published quarter: rest of q0 only
    s3 = make_series(20243, 1, cap=0.01)
    r3 = index_value(make_orig(d0=d0), s3, date(2025, 2, 1), CFG)
    assert r3.A == pytest.approx(1.01 ** (46 / 92)) and r3.lag_quarters == 2
    # series not covering q0 raises
    with pytest.raises(ValueError, match="does not cover"):
        index_value(make_orig(d0=d0), make_series(20244, 8), AS_OF, CFG)


def test_price_change_basis():
    s = make_series(20243, 9, cap=0.002, pc=0.0035)
    o = make_orig()
    cr = index_value(o, s, AS_OF, CFG)
    pc = index_value(o, s, AS_OF, CFG.model_copy(update={"basis": IndexBasis.PRICE_CHANGE}))
    assert pc.basis is IndexBasis.PRICE_CHANGE and pc.a_q == s.price_change
    assert pc.A == pytest.approx(1.0035 ** (0.5 + 7 + 1), rel=1e-12)
    assert pc.value > cr.value


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_matches_golden_hand_calc(loan):
    exp = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")["indexing"]
    r = index_value(golden_origination(loan), golden_series(loan), AS_OF, CFG)
    for k in ("w0", "w1", "A", "value_market", "value"):
        assert getattr(r, k) == pytest.approx(exp[k], rel=1e-9, abs=1e-12), k


def test_office_matches_sample_result(office_engine_input):
    inp = office_engine_input
    sample = read_json(GOLDEN_DIR / "office_001" / "sample_result.json")
    r = index_value(inp.origination, inp.ncreif, inp.as_of, inp.settings.index)
    for k in ("A", "I", "value_market", "value", "w0", "w1"):
        assert getattr(r, k) == pytest.approx(sample["indexing"][k], rel=1e-9), k
    alts = index_alternatives(inp.origination, inp.ncreif, inp.as_of, inp.settings.index)
    exp_alt = sample["sensitivities"]["index_alt"]
    assert [a.label for a in alts[:1]] == [a["label"] for a in exp_alt]
    for a, e in zip(alts[:1], exp_alt):
        assert a.value == pytest.approx(e["value"], rel=1e-9)
    assert len(alts) == 1 + len(inp.ncreif.fallbacks[:2])
    assert dcap_ncreif(inp.ncreif, inp.origination.date, inp.as_of) == pytest.approx(sample["bridge"]["dcap_ncreif"])
    rec = {a["approach"]: a for a in sample["reconciliation"]["approaches"]}["index"]
    av = index_approach_value(r)
    assert av.approach is Approach.INDEX and av.value == pytest.approx(rec["value"], rel=1e-9)


def test_nonpositive_growth_base_raises():
    s = make_series(20243, 9, cap=-1.5)
    with pytest.raises(ValueError):
        index_value(make_orig(), s, AS_OF, CFG)
    assert math.isfinite(index_value(make_orig(), make_series(20243, 9), AS_OF, CFG).A)


# ---------------------------------------------------------------- MVI basis (STEP C)

MVI_CFG = IndexConfig(basis=IndexBasis.MVI)
CR_CFG = IndexConfig(basis=IndexBasis.CAPITAL_RETURN)


def test_default_basis_is_mvi_and_falls_back_on_series_without_mvi():
    assert IndexConfig().basis is IndexBasis.MVI
    s = make_series(20243, 9, cap=0.002, pc=0.0035)
    assert index_value(make_orig(), s, AS_OF, CFG).basis is IndexBasis.CAPITAL_RETURN


def test_mvi_basis_uses_the_mvi_series():
    s = make_series(20243, 9, cap=0.002, pc=0.0035, mvi=0.003)
    o = make_orig()
    r = index_value(o, s, AS_OF, MVI_CFG)
    assert r.basis is IndexBasis.MVI and r.a_q == s.mvi
    assert r.A == pytest.approx(1.003 ** (0.5 + 7 + 1), rel=1e-12)
    assert r.value == pytest.approx(10_000_000 * r.A, rel=1e-12)
    alts = {a.label: a.value for a in index_alternatives(o, s, AS_OF, MVI_CFG)}
    assert list(alts)[:2] == ["capital_return basis", "price_change basis"]
    assert "with property NOI adjustment" not in alts  # NOI growth / property adjustment removed
    assert alts["capital_return basis"] == pytest.approx(index_value(o, s, AS_OF, CR_CFG).value, rel=1e-12)
    assert alts["price_change basis"] == pytest.approx(10_000_000 * 1.0035 ** 8.5, rel=1e-12)
    # capital_return default, series with MVI: MVI shows as a sensitivity row
    cr_alts = [a.label for a in index_alternatives(o, s, AS_OF, CR_CFG)]
    assert cr_alts[:2] == ["price_change basis", "mvi basis"]


def test_mvi_basis_falls_back_to_capital_return_visibly():
    """No MVI in the series: capital_return is used and IndexResult.basis says so (never silent)."""
    s = make_series(20243, 9, cap=0.002, pc=0.0035)
    o = make_orig()
    r = index_value(o, s, AS_OF, MVI_CFG)
    cr = index_value(o, s, AS_OF, CR_CFG)
    assert r.basis is IndexBasis.CAPITAL_RETURN and r.value == cr.value and r.a_q == s.capital_return
    labels = [a.label for a in index_alternatives(o, s, AS_OF, MVI_CFG)]
    assert "mvi basis" not in labels and labels[0] == "price_change basis"


def test_series_without_mvi_keeps_its_dump_and_hash():
    """``mvi`` is left out of the dump when absent, so existing series (and every golden input_hash) are unchanged."""
    s = make_series(20243, 3)
    assert "mvi" not in s.model_dump(mode="json")
    with_mvi = make_series(20243, 3, mvi=0.001)
    assert with_mvi.model_dump(mode="json")["mvi"] == [0.001] * 3
    with pytest.raises(ValueError, match="mvi length"):
        IndexSeries.model_validate({**s.model_dump(mode="json"), "mvi": [0.001]})


def test_no_noi_growth_or_property_adjustment():
    """Index = V0 x A on market value changes only: no NOI growth in the series, no adj, no adjusted row."""
    assert "noi_growth" not in IndexSeries.model_fields
    o = make_orig()
    r = index_value(o, make_series(20243, 9), AS_OF, CFG)
    for k in ("noi_growth_q", "M_noi", "C", "P_noi", "adj", "adj_clamped", "value_adjusted"):
        assert not hasattr(r, k), k
    assert not {"lambda_", "adj_min", "adj_max"} & set(IndexConfig.model_fields)
    assert r.value == r.value_market == pytest.approx(o.value.value * r.A, rel=1e-12)
