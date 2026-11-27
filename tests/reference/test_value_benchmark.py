"""Market value benchmark: fallback chain, minimum count, quarter choice, lognormal range and the immutable store.

Expected numbers are worked by hand in the comments (z = 1.2815516 at the 10th and 90th percentiles; exp(0.6407758)
= 1.8980; for plain moments with mean 100 and sd 50, cv = 0.5, sigma = sqrt(ln 1.25), median = 100 / sqrt(1.25)).
No network: the store writes under pytest's tmp_path.
"""

from __future__ import annotations

import math

import pytest

from avm.reference import value_benchmark as vb

Z_90 = 1.2815515655446006  # standard normal 90th percentile


def cell(*, ptype="Office", sub="", level=vb.GEO_CBSA, code="31084", band=vb.AGE_ALL, q=20263, n=20,
         basis=vb.BASIS_SF, mean=300.0, sd=150.0, ln_mean=None, ln_sd=None) -> vb.CellRow:
    cvint = vb.CBSA_VINTAGE_2020 if level == vb.GEO_CBSA else ""
    return vb.CellRow(basis=basis, property_type=ptype, property_subtype=sub, geo_level=level, geo_code=code,
                      cbsa_vintage=cvint, age_band=band, yyyyq=q, prop_count=n, sum_mv=1_000_000.0 * n,
                      sum_qty=3_000.0 * n, mean=mean, sd=sd, ln_mean=ln_mean, ln_sd=ln_sd)


def vintage_of(rows, *, label="2026Q3", tmp_path) -> vb.Vintage:
    vb.store(tmp_path, label, rows, built_at="2026-11-25T09:00:00+00:00", source="test")
    v = vb.load(tmp_path, label)
    assert v is not None
    return v


# ---------------------------------------------------------------- chain order (plan 3.2)


def test_chain_full_order_for_subtype_with_year_inside_the_cbsa():
    """CBSA only (user decision 2026-11-25): subtype then type, each at the band, the wide band, all ages."""
    t = vb.Target("sf", "Office", "Office: Suburban", vb.GeoKeys("31084", "PA", "E"), 1995)
    steps = vb.chain(t)
    assert [s.rank for s in steps] == [0, 1, 2, 3, 4, 5]
    assert [(s.geo_level, s.property_subtype, s.age_band) for s in steps] == [
        (vb.GEO_CBSA, "Office: Suburban", "1980_1999"), (vb.GEO_CBSA, "Office: Suburban", "pre2000"),
        (vb.GEO_CBSA, "Office: Suburban", vb.AGE_ALL), (vb.GEO_CBSA, "", "1980_1999"), (vb.GEO_CBSA, "", "pre2000"),
        (vb.GEO_CBSA, "", vb.AGE_ALL)]  # fmt: skip
    assert all(s.cbsa_vintage == vb.CBSA_VINTAGE_2020 and s.geo_code == "31084" for s in steps)


def test_chain_blank_year_and_no_cbsa_give_only_what_exists():
    t = vb.Target("sf", "Industrial", None, vb.GeoKeys("31084", "PA", "E"), None)
    assert [(s.rank, s.geo_level, s.age_band) for s in vb.chain(t)] == [(5, vb.GEO_CBSA, vb.AGE_ALL)]
    no_cbsa = vb.Target("sf", "Industrial", None, vb.GeoKeys(None, "PA", "E"), None)
    assert vb.chain(no_cbsa) == ()  # division and region are never read


def test_mall_never_uses_the_type_cell():
    t = vb.Target("sf", "Retail", vb.MALL_SUBTYPE, vb.GeoKeys("31084", "PA", "E"), None)
    steps = vb.chain(t)
    assert steps and all(s.property_subtype == vb.MALL_SUBTYPE for s in steps)


# ---------------------------------------------------------------- selection and the minimum count (plan 3.2)


def test_first_cell_meeting_minimum_wins_and_equal_counts_pass(tmp_path):
    t = vb.Target("sf", "Office", "Office: Suburban", vb.GeoKeys("31084", "PA", "E"), 1995)
    rows = [cell(ptype="Office", sub="Office: Suburban", band="1980_1999", n=9),  # rank 0: too thin
            cell(ptype="Office", sub="Office: Suburban", band="pre2000", n=10),  # rank 1: exactly the minimum
            cell(ptype="Office", band=vb.AGE_ALL, n=500)]
    v = vintage_of(rows, tmp_path=tmp_path)
    choice = vb.select_cell(v, t, 20263, min_count=10)
    assert choice is not None
    assert choice.level_rank == 1 and choice.cell.age_band == "pre2000" and choice.count == 10
    assert [(s.rank, s.reason, s.prop_count) for s in choice.trail] == [(0, "below_min", 9)]


def test_falls_to_type_all_ages_within_the_cbsa_when_subtype_cells_are_thin_or_absent(tmp_path):
    t = vb.Target("sf", "Office", "Office: Suburban", vb.GeoKeys("31084", "PA", "E"), None)
    rows = [cell(ptype="Office", sub="Office: Suburban", band=vb.AGE_ALL, n=4),  # rank 2: thin
            cell(ptype="Office", band=vb.AGE_ALL, n=50),  # rank 5: the CBSA type cell
            cell(ptype="Office", band=vb.AGE_ALL, n=900, level=vb.GEO_NATIONAL, code=vb.NATIONAL_CODE)]
    v = vintage_of(rows, tmp_path=tmp_path)
    choice = vb.select_cell(v, t, 20263, min_count=10)
    assert choice is not None and choice.level_rank == 5 and choice.cell.geo_level == vb.GEO_CBSA
    assert [(s.rank, s.reason) for s in choice.trail] == [(2, "below_min")]


def test_no_cell_meets_minimum_gives_no_choice_and_the_cells_tried(tmp_path):
    """No thin fallback (user decision 2026-11-25): no usable CBSA cell means no value."""
    t = vb.Target("sf", "Office", "Office: Suburban", vb.GeoKeys("31084", None, None), None)
    rows = [cell(ptype="Office", sub="Office: Suburban", band=vb.AGE_ALL, n=4),
            cell(ptype="Office", band=vb.AGE_ALL, n=7),
            cell(ptype="Office", band=vb.AGE_ALL, n=900, level=vb.GEO_NATIONAL, code=vb.NATIONAL_CODE)]
    v = vintage_of(rows, tmp_path=tmp_path)
    assert vb.select_cell(v, t, 20263, min_count=10) is None
    tried = vb.cbsa_trail(v, t, 20263, min_count=10)
    assert [(s.rank, s.reason, s.prop_count) for s in tried] == [(2, "below_min", 4), (5, "below_min", 7)]


def test_nothing_on_file_returns_none(tmp_path):
    t = vb.Target("sf", "Data", None, vb.GeoKeys("31084", None, None), None)
    v = vintage_of([cell(ptype="Office", band=vb.AGE_ALL)], tmp_path=tmp_path)
    assert vb.select_cell(v, t, 20263) is None


def test_cells_are_read_for_the_quarter_asked(tmp_path):
    t = vb.Target("sf", "Office", None, vb.GeoKeys("31084", None, None), None)
    rows = [cell(ptype="Office", band=vb.AGE_ALL, q=20262, n=40), cell(ptype="Office", band=vb.AGE_ALL, q=20263, n=60)]
    v = vintage_of(rows, tmp_path=tmp_path)
    assert vb.select_cell(v, t, 20262).count == 40
    assert vb.select_cell(v, t, 20263).count == 60


# ---------------------------------------------------------------- quarter choice (plan 3.3)


def test_as_of_before_first_quarter_gives_no_quarter(tmp_path):
    v = vintage_of([cell(band=vb.AGE_ALL, q=20262), cell(band=vb.AGE_ALL, q=20263)], tmp_path=tmp_path)
    assert vb.resolve_quarter(v, 20254) is None


def test_as_of_inside_the_file_reads_that_quarter(tmp_path):
    v = vintage_of([cell(band=vb.AGE_ALL, q=20262), cell(band=vb.AGE_ALL, q=20263)], tmp_path=tmp_path)
    got = vb.resolve_quarter(v, 20262)
    assert got is not None and got.yyyyq == 20262 and got.lag_quarters == 0 and got.note is None


def test_as_of_after_the_file_reads_last_quarter_with_lag(tmp_path):
    v = vintage_of([cell(band=vb.AGE_ALL, q=20262), cell(band=vb.AGE_ALL, q=20263)], tmp_path=tmp_path)
    got = vb.resolve_quarter(v, 20265)  # 2026Q5 is two quarters after 2026Q3
    assert got is not None and got.yyyyq == 20263 and got.lag_quarters == 2 and "2 quarter" in (got.note or "")


def test_as_of_in_a_gap_takes_the_quarter_before_and_says_so(tmp_path):
    # The file holds 2025Q4 and 2026Q3 only; as-of 2026Q2 falls in the gap and reads 2025Q4, two quarters back.
    v = vintage_of([cell(band=vb.AGE_ALL, q=20254), cell(band=vb.AGE_ALL, q=20263)], tmp_path=tmp_path)
    got = vb.resolve_quarter(v, 20262)
    assert got is not None and got.yyyyq == 20254 and got.lag_quarters == 2 and got.note


# ---------------------------------------------------------------- lognormal range (plan 2.2)


def test_log_moments_range_by_hand():
    # ln_mean = ln 100 -> median 100. sigma 0.5 -> P10 = 100 e^(-0.5 z) = 52.69, P90 = 100 e^(0.5 z) = 189.80.
    c = cell(ln_mean=math.log(100.0), ln_sd=0.5)
    r = vb.lognormal_range(c)
    assert r.median == pytest.approx(100.0, rel=1e-12)
    assert r.sigma == pytest.approx(0.5)
    assert r.low == pytest.approx(52.688, abs=0.01)
    assert r.high == pytest.approx(189.795, abs=0.01)
    assert r.percentile_of(100.0) == pytest.approx(0.5)


def test_plain_moments_range_by_hand():
    # mean 100, sd 50: cv 0.5, sigma = sqrt(ln 1.25) = 0.47238; mu = ln 100 - sigma^2 / 2, so median = 100 / sqrt(1.25)
    c = cell(mean=100.0, sd=50.0)
    r = vb.lognormal_range(c)
    assert r.sigma == pytest.approx(math.sqrt(math.log(1.25)))
    assert r.median == pytest.approx(89.4427, abs=1e-4)
    assert r.low == pytest.approx(48.8238, abs=1e-3)
    assert r.high == pytest.approx(163.8545, abs=1e-3)


def test_sigma_is_floored_and_capped():
    assert vb.lognormal_range(cell(ln_mean=5.0, ln_sd=0.10)).sigma == pytest.approx(vb.DEFAULT_SIGMA_FLOOR)
    assert vb.lognormal_range(cell(ln_mean=5.0, ln_sd=2.00)).sigma == pytest.approx(vb.DEFAULT_SIGMA_CAP)


def test_percentile_of_a_value_is_the_normal_cdf_of_its_log():
    r = vb.lognormal_range(cell(ln_mean=math.log(100.0), ln_sd=0.5))
    # value at P90 must map back to 0.90
    assert r.percentile_of(r.high) == pytest.approx(0.90, abs=1e-9)
    assert r.percentile_of(0.0) == 0.0


def test_value_range_multiplies_per_quantity_by_quantity():
    choice = vb.CellChoice(cell=cell(ln_mean=math.log(100.0), ln_sd=0.5), level_rank=5)
    out = vb.value_range(choice, 2_000.0)  # 2,000 SF
    assert out["median"] == pytest.approx(200_000.0)
    assert out["low"] == pytest.approx(52.688 * 2_000.0, abs=20.0)
    with pytest.raises(ValueError):
        vb.value_range(choice, 0.0)


def test_cell_without_spread_is_refused():
    with pytest.raises(vb.BenchmarkStoreError):
        vb.lognormal_range(cell(mean=None, sd=None))


# ---------------------------------------------------------------- store: immutability and integrity (plan 6, P1)


def test_round_trip_and_same_rows_again_is_a_no_op(tmp_path):
    rows = [cell(band=vb.AGE_ALL, q=20263), cell(band=vb.AGE_ALL, q=20262, ln_mean=5.0, ln_sd=0.6)]
    m1 = vb.store(tmp_path, "2026Q3", rows, built_at="t1", source="test")
    before = (tmp_path / "2026Q3.csv").read_bytes()
    m2 = vb.store(tmp_path, "2026Q3", list(reversed(rows)), built_at="t2", source="other")
    assert m2.sha256 == m1.sha256 and m2.built_at == "t1"  # the existing meta is returned, not rewritten
    assert (tmp_path / "2026Q3.csv").read_bytes() == before
    v = vb.load(tmp_path, "2026Q3")
    assert v is not None and len(v.rows) == 2 and v.meta.first_quarter == 20262 and v.meta.last_quarter == 20263
    assert v.cell(rows[1].key()).ln_mean == pytest.approx(5.0)


def test_different_rows_under_the_same_label_are_refused(tmp_path):
    vb.store(tmp_path, "2026Q3", [cell(band=vb.AGE_ALL, n=20)], built_at="t", source="test")
    with pytest.raises(vb.BenchmarkConflict):
        vb.store(tmp_path, "2026Q3", [cell(band=vb.AGE_ALL, n=21)], built_at="t", source="test")


def test_tampered_csv_is_refused_on_load(tmp_path):
    vb.store(tmp_path, "2026Q3", [cell(band=vb.AGE_ALL, n=20)], built_at="t", source="test")
    p = tmp_path / "2026Q3.csv"
    p.write_bytes(p.read_bytes().replace(b",20,", b",99,", 1))
    with pytest.raises(vb.BenchmarkStoreError, match="sha"):
        vb.load(tmp_path, "2026Q3")


def test_missing_label_is_an_error_and_no_vintage_is_none(tmp_path):
    assert vb.load(tmp_path) is None
    vb.store(tmp_path, "2026Q3", [cell(band=vb.AGE_ALL)], built_at="t", source="test")
    with pytest.raises(vb.BenchmarkStoreError):
        vb.load(tmp_path, "2025Q4")


def test_latest_vintage_and_listing_are_by_quarter(tmp_path):
    vb.store(tmp_path, "2026Q3", [cell(band=vb.AGE_ALL, q=20263)], built_at="t", source="test")
    vb.store(tmp_path, "2026Q1", [cell(band=vb.AGE_ALL, q=20261)], built_at="t", source="test")
    assert [m.vintage for m in vb.list_vintages(tmp_path)] == ["2026Q1", "2026Q3"]
    assert vb.latest_vintage(tmp_path) == "2026Q3"


def test_duplicate_cells_and_bad_geography_are_refused(tmp_path):
    c = cell(band=vb.AGE_ALL)
    with pytest.raises(vb.BenchmarkStoreError, match="duplicate"):
        vb.store(tmp_path, "2026Q3", [c, c], built_at="t", source="test")
    bad = cell(band=vb.AGE_ALL, level="zip")
    with pytest.raises(vb.BenchmarkStoreError):
        vb.store(tmp_path, "2026Q4", [bad], built_at="t", source="test")


def test_label_of_and_bad_quarter():
    assert vb.label_of(20263) == "2026Q3"
    with pytest.raises(vb.BenchmarkStoreError):
        vb.label_of(20265)
