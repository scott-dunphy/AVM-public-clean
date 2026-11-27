"""Hand-worked cases for the value benchmark calculation (docs/VALUE_BENCHMARK_PLAN 3.2 to 3.4): the fallback chain,
both moment methods, the quarter rule, the sigma floor and cap, and the import boundary of the new modules."""

from __future__ import annotations

import ast
import math
from pathlib import Path
from statistics import NormalDist

import pytest

from avm.contracts import Config
from avm.contracts.benchmark import ValueBenchmark, ValueBenchmarkSettings
from avm.reference import value_benchmark as vb
from tests.benchmark_helpers import cell_rows

ROOT = Path(__file__).resolve().parents[2]


def _vintage(tmp_path, rows, quarters_label="2026Q3"):
    vb.store(tmp_path / "vb", quarters_label, rows, built_at="2026-11-25T00:00:00+00:00", source="test")
    return vb.load(tmp_path / "vb")


def _cell(level, code, band, n, mean, sd, *, q=20263, sub="", ptype="Office", log=True, cvint=""):
    cv = sd / mean
    sig = math.sqrt(math.log(1 + cv * cv))
    return vb.CellRow(basis="sf", property_type=ptype, property_subtype=sub, geo_level=level, geo_code=code,
                      cbsa_vintage=cvint, age_band=band, yyyyq=q, prop_count=n, sum_mv=mean * 1e6, sum_qty=1e6,
                      mean=mean, sd=sd, ln_mean=math.log(mean) - sig * sig / 2 if log else None,
                      ln_sd=sig if log else None)


# ---------------------------------------------------------------- chain order (3.2, CBSA only)

CBSA = "99901"  # the CBSA of the synthetic vintage (tests/benchmark_helpers.py)


def _target(ptype="Office", sub=None, year=None, cbsa=CBSA):
    return vb.Target(basis="sf", property_type=ptype, property_subtype=sub, geo=vb.GeoKeys(cbsa=cbsa),
                     year_built=year)


def test_chain_order_with_subtype_and_year_built():
    ch = vb.chain(_target(sub="Office: Suburban", year=2005))
    assert [(s.rank, s.geo_level, s.property_subtype or "type", s.age_band) for s in ch] == [
        (0, "cbsa", "Office: Suburban", "2000_2009"), (1, "cbsa", "Office: Suburban", "2000_plus"),
        (2, "cbsa", "Office: Suburban", "all"), (3, "cbsa", "type", "2000_2009"),
        (4, "cbsa", "type", "2000_plus"), (5, "cbsa", "type", "all")]


def test_chain_skips_age_bands_when_year_blank_and_type_step_for_mall():
    assert {s.age_band for s in vb.chain(_target("Retail", "Retail: Mall"))} == {"all"}
    mall = vb.chain(_target("Retail", "Retail: Mall"))
    assert {s.property_subtype for s in mall} == {"Retail: Mall"}  # mall never uses the Retail type cell


def test_no_cbsa_means_no_steps_and_no_fallback_geography():
    assert vb.chain(_target(cbsa=None)) == ()
    t = vb.Target(basis="sf", property_type="Office", property_subtype=None, geo=vb.GeoKeys(cbsa=None, division="SW",
                                                                                             region="S"), year_built=None)
    assert vb.chain(t) == ()  # division and region are never read (user decision 2026-11-25)


def test_chain_ranks_keep_their_place_when_a_step_is_skipped():
    assert [s.rank for s in vb.chain(_target(sub=None, year=None))] == [5]  # type, all ages


# ---------------------------------------------------------------- choice and trail (3.2)


def test_trail_records_below_minimum_then_masked_band(tmp_path):
    rows = [_cell(vb.GEO_CBSA, CBSA, "2000_2009", 4, 300.0, 120.0, cvint="2020"),
            _cell(vb.GEO_CBSA, CBSA, vb.AGE_ALL, 40, 280.0, 90.0, cvint="2020")]
    v = _vintage(tmp_path, rows)
    c = vb.select_cell(v, _target(year=2005), 20263, min_count=10)
    assert c.cell.age_band == "all" and c.level_rank == 5
    assert [(s.age_band, s.reason) for s in c.trail] == [("2000_2009", "below_min"), ("2000_plus", "masked")]


def test_no_usable_cbsa_cell_gives_no_value_and_the_cells_tried(tmp_path):
    v = _vintage(tmp_path, [_cell(vb.GEO_CBSA, CBSA, vb.AGE_ALL, 6, 250.0, 80.0, cvint="2020"),
                            _cell(vb.GEO_NATIONAL, "US", vb.AGE_ALL, 900, 250.0, 80.0)])
    t = _target()
    assert vb.select_cell(v, t, 20263, min_count=10) is None  # below the minimum: not used, no thin fallback
    bm = vb.compute(v, t, as_of_yyyyq=20263, quantity=1e5, quantity_source="x", settings=ValueBenchmarkSettings(),
                    dcf_value=1e7, reconciled_value=1e7, loan_balance=None)
    assert bm.status == "no_data" and bm.value is None and bm.low is None and bm.high is None
    assert bm.note == f"no NCREIF data for CBSA {CBSA}"
    assert bm.cbsa_code == CBSA and [t.reason for t in bm.trail] == ["below_min"]
    assert bm.position is None and bm.ratio is None


def test_no_cell_in_cbsa_without_a_cbsa_on_the_property(tmp_path):
    v = _vintage(tmp_path, [_cell(vb.GEO_NATIONAL, "US", vb.AGE_ALL, 900, 250.0, 80.0)])
    bm = vb.compute(v, _target(cbsa=None), as_of_yyyyq=20263, quantity=1e5, quantity_source="x",
                    settings=ValueBenchmarkSettings(), dcf_value=None, reconciled_value=None, loan_balance=None)
    assert bm.status == "no_data" and bm.note == "no NCREIF data: the property has no CBSA" and bm.trail == ()


# ---------------------------------------------------------------- lognormal range (2.2)


def test_plain_moments_hand_worked(tmp_path):
    mean, sd = 300.0, 120.0
    v = _vintage(tmp_path, [_cell(vb.GEO_CBSA, CBSA, "all", 50, mean, sd, log=False, cvint="2020")])
    t = _target()
    bm = vb.compute(v, t, as_of_yyyyq=20263, quantity=1000.0, quantity_source="x", settings=ValueBenchmarkSettings(),
                    dcf_value=300_000.0, reconciled_value=300_000.0, loan_balance=None)
    sig = math.sqrt(math.log(1 + (sd / mean) ** 2))
    mu = math.log(mean) - sig * sig / 2
    assert bm.moments == "plain" and bm.sigma_raw == pytest.approx(sig) and bm.mu == pytest.approx(mu)
    assert bm.per_quantity_median == pytest.approx(math.exp(mu))
    z = NormalDist().inv_cdf(0.10)
    assert bm.per_quantity_low == pytest.approx(math.exp(mu + z * sig))
    assert bm.value == pytest.approx(math.exp(mu) * 1000.0)
    assert bm.position == "inside" and bm.percentile == pytest.approx(0.5, abs=0.2)


def test_log_moments_use_the_stored_values_and_the_floor(tmp_path):
    cell = _cell(vb.GEO_CBSA, CBSA, "all", 50, 300.0, 120.0, cvint="2020")
    tight = cell.__class__(**{**cell.__dict__, "ln_sd": 0.10})  # narrower than the floor
    v = _vintage(tmp_path, [tight])
    t = _target()
    bm = vb.compute(v, t, as_of_yyyyq=20263, quantity=1.0, quantity_source="x", settings=ValueBenchmarkSettings(),
                    dcf_value=None, reconciled_value=None, loan_balance=None)
    assert bm.moments == "log" and bm.sigma_raw == pytest.approx(0.10)
    assert bm.sigma == pytest.approx(0.25)  # floor (ValueBenchmarkSettings.sigma_floor)
    assert bm.mu == pytest.approx(cell.ln_mean)
    assert bm.position is None  # no DCF value: no position


# ---------------------------------------------------------------- quarters (3.3)


def test_quarter_rule(tmp_path):
    rows = cell_rows(log_moments=True)
    v = _vintage(tmp_path, rows)
    t = _target()
    inside = vb.compute(v, t, as_of_yyyyq=20262, quantity=1e5, quantity_source="x", settings=ValueBenchmarkSettings(),
                        dcf_value=None, reconciled_value=None, loan_balance=None)
    assert inside.quarter == 20262 and inside.lag_quarters == 0
    after = vb.compute(v, t, as_of_yyyyq=20264, quantity=1e5, quantity_source="x", settings=ValueBenchmarkSettings(),
                       dcf_value=None, reconciled_value=None, loan_balance=None)
    assert after.quarter == 20263 and after.lag_quarters == 1
    assert after.note and "after the last quarter on file" in after.note
    before = vb.compute(v, t, as_of_yyyyq=20251, quantity=1e5, quantity_source="x", settings=ValueBenchmarkSettings(),
                        dcf_value=None, reconciled_value=None, loan_balance=None)
    assert before.status == "no_data" and "before the first quarter" in before.note


# ---------------------------------------------------------------- settings and contract


def test_config_hash_unchanged_at_defaults():
    dump = Config().model_dump(mode="json")
    assert "value_benchmark" not in dump  # additive: left out while at the defaults (no config hash moves)


def test_benchmark_json_round_trips_without_cell_figures(tmp_path):
    from avm.cli.benchmark_stage import for_output
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    t = _target()
    bm = vb.compute(v, t, as_of_yyyyq=20263, quantity=1e5, quantity_source="x",
                    settings=ValueBenchmarkSettings(embed_cell=False), dcf_value=3e7, reconciled_value=3e7,
                    loan_balance=None)
    out = for_output(bm)
    loaded = ValueBenchmark.model_validate_json(out.model_dump_json())
    assert loaded.value == out.value and loaded.per_quantity_median is None and loaded.mu is None


# ---------------------------------------------------------------- import boundary (plan 6, P2)

NEW_MODULES = ("avm/contracts/benchmark.py", "avm/reference/value_benchmark.py", "avm/cli/benchmark_stage.py",
               "avm/validation/rules_benchmark.py", "avm/reporting/benchmark_tab.py")
NETWORK = ("requests", "httpx", "urllib", "socket", "http", "aiohttp", "anthropic", "openai")


@pytest.mark.parametrize("rel", NEW_MODULES)
def test_new_modules_import_no_network(rel):
    tree = ast.parse((ROOT / rel).read_text())
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    bad = [n for n in names if n.split(".")[0] in NETWORK]
    assert not bad, bad


# ---------------------------------------------------------------- review 2026-11-25: crosswalk, spread figures

def _xwalk(cbsa, vintage, ncreif, *, division=None):
    from avm.contracts import CbsaNcreifRow, CbsaVintage
    return CbsaNcreifRow(cbsa_code=cbsa, cbsa_vintage=CbsaVintage(vintage), ncreif_cbsa_or_div=ncreif,
                         ncreif_division="SW", ncreif_region="S", state="TX", metro_division_code=division)


def test_property_cbsa_maps_to_the_2020_ncreif_code_then_the_2010_crosswalk():
    from avm.reference.geo import Geo
    geo = Geo(crosswalk_rows=[
        _xwalk("99901", "2020", "99901"),                  # 2020: the cells are keyed by it
        _xwalk("88801", "2010", "99902"),                  # 2010 code: its 2020 code is 99902
        _xwalk("77701", "2010", "77703"), _xwalk("77701", "2020", "77702"),  # 2020 wins over 2010
    ])
    assert vb.ncreif_cbsa(geo, "99901") == "99901"
    assert vb.ncreif_cbsa(geo, "88801") == "99902"
    assert vb.ncreif_cbsa(geo, "77701") == "77702"


def test_metro_division_keys_its_cells_by_the_parent_cbsa():
    from avm.reference.geo import Geo
    geo = Geo(crosswalk_rows=[_xwalk("66601", "2020", "66602", division="66602")])
    assert vb.ncreif_cbsa(geo, "66601") == "66601"


def test_cbsa_not_on_the_crosswalk_or_without_one_gives_no_steps():
    from avm.reference.geo import Geo
    geo = Geo(crosswalk_rows=[_xwalk("99901", "2020", "99901")])
    assert vb.ncreif_cbsa(geo, "12345") is None
    assert vb.ncreif_cbsa(None, "12345") == "12345"  # no crosswalk file on the root: the code is its own (_geo_codes)
    t = vb.Target(basis="sf", property_type="Office", property_subtype=None,
                  geo=vb.GeoKeys(cbsa=vb.ncreif_cbsa(geo, "12345")), year_built=2005)
    assert vb.chain(t) == ()


def test_chain_comment_and_docs_are_cbsa_only_ranks_0_to_5():
    # the chain is 6 slots (subtype or type, three age steps each), never 24
    t = vb.Target(basis="sf", property_type="Retail", property_subtype="Retail: Strip", geo=vb.GeoKeys(cbsa=CBSA),
                  year_built=2005)
    assert sorted({s.rank for s in vb.chain(t)}) == [0, 1, 2, 3, 4, 5]


def test_cell_without_spread_figures_is_skipped_with_reason_not_raised(tmp_path):
    """A cell with blank sd and ln_sd is skipped like below_min: the trail says ``no_spread``, nothing raises."""
    no_spread = vb.CellRow(basis="sf", property_type="Office", property_subtype="", geo_level=vb.GEO_CBSA,
                           geo_code=CBSA, cbsa_vintage="2020", age_band=vb.AGE_ALL, yyyyq=20263, prop_count=50,
                           sum_mv=3e8, sum_qty=1e6, mean=None, sd=None, ln_mean=None, ln_sd=None)
    v = _vintage(tmp_path, [no_spread])
    bm = vb.compute(v, _target(), as_of_yyyyq=20263, quantity=1e5, quantity_source="t",
                    settings=ValueBenchmarkSettings(), dcf_value=None, reconciled_value=None, loan_balance=None)
    assert bm.status == "no_data" and bm.note == f"no NCREIF data for CBSA {CBSA}"
    assert [(t.reason, t.age_band) for t in bm.trail] == [("no_spread", "all")]


def test_no_spread_cell_is_passed_over_for_a_usable_type_cell(tmp_path):
    no_spread = vb.CellRow(basis="sf", property_type="Retail", property_subtype="Retail: Strip", geo_level=vb.GEO_CBSA,
                           geo_code=CBSA, cbsa_vintage="2020", age_band=vb.AGE_ALL, yyyyq=20263, prop_count=50,
                           sum_mv=3e8, sum_qty=1e6, mean=None, sd=None, ln_mean=None, ln_sd=None)
    typ = _cell("cbsa", CBSA, vb.AGE_ALL, 50, 220.0, 80.0, ptype="Retail", cvint="2020")
    v = _vintage(tmp_path, [no_spread, typ])
    choice = vb.select_cell(v, _target(ptype="Retail", sub="Retail: Strip"), 20263)
    assert choice is not None and choice.cell.property_subtype == ""
    assert [(t.rank, t.reason) for t in choice.trail] == [(2, "no_spread")]  # subtype, all ages: rank 2
