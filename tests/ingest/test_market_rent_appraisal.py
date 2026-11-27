"""Indexed appraisal market rent (plan 3, P3; unit kernels P4): the MLA mapping, the growth and the warnings.

Synthetic rent growth vintages and MLA entries only.  No model call, no network, no NCREIF.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from avm.contracts import MarketRentBasis
from avm.contracts.config import MarketRentSettings
from avm.ingest import market_rent as mr
from avm.ingest.collateral import _unit_type_key
from avm.reference import rent_index as ri


def _vintage(rows: list[tuple[str, str, int, float]], label: str = "2026Q3") -> ri.RentIndexVintage:
    """``rows``: (property_type, cbsa, yyyyq, growth)."""
    rs = tuple(ri.RentGrowthRow(property_type=p, geo_level="cbsa", geo_code=c, cbsa_name=None, quarter=q,
                                rent_growth=g, source="test") for p, c, q, g in rows)
    meta = ri.VintageMeta(vintage=label, sha256="0" * 64, rows=len(rs), first_quarter=min(r.quarter for r in rs),
                          last_quarter=max(r.quarter for r in rs), source="test", upload_name=None,
                          upload_sha256=None, imported_at=datetime(2026, 11, 25).isoformat())
    return ri.RentIndexVintage.from_rows(meta, rs)


def _mla(space_type, label, value, unit, *, name="market_rent", page=47, quote="q"):
    return {"name": name, "space_type": space_type, "space_type_label": label, "value": value, "unit": unit,
            "page": page, "quote": quote}


# ---------------------------------------------------------------- MLA mapping (plan 3.2)


def test_one_column_per_space_type_is_used_as_printed_per_sf_year():
    rents, warns = mr.mla_market_rents([_mla("office", "Office", "32.50", "usd_psf_year")], unit_kernel=False)
    assert warns == []
    assert rents["office"].value == pytest.approx(32.5)
    assert rents["office"].unit == "usd_psf_year"
    assert rents["office"].locator == "page 47"


def test_per_sf_month_is_annualised_by_arithmetic():
    rents, _ = mr.mla_market_rents([_mla("retail", "Retail", "2.50", "usd_psf_month")], unit_kernel=False)
    assert rents["retail"].value == pytest.approx(30.0)
    assert rents["retail"].unit == "usd_psf_year"


def test_several_columns_with_areas_are_area_weighted():
    entries = [
        _mla("office", "Office A", "40", "usd_psf_year"), _mla("office", "Office B", "20", "usd_psf_year"),
        _mla("office", "Office A", "10000", "usd_sf", name="area_sf"), _mla("office", "Office B", "30000", "usd_sf", name="area_sf"),
    ]
    rents, warns = mr.mla_market_rents(entries, unit_kernel=False)
    assert rents["office"].value == pytest.approx((40 * 10000 + 20 * 30000) / 40000)
    assert "area-weighted" in rents["office"].how
    assert warns == []


def test_several_columns_no_areas_close_values_average_with_warning():
    entries = [_mla("office", "A", "30", "usd_psf_year"), _mla("office", "B", "31", "usd_psf_year")]
    rents, warns = mr.mla_market_rents(entries, unit_kernel=False)
    assert rents["office"].value == pytest.approx(30.5)
    assert any("simple average" in m for _, m in warns)


def test_several_columns_no_areas_far_apart_average_used_with_warning():
    entries = [_mla("office", "A", "30", "usd_psf_year"), _mla("office", "B", "50", "usd_psf_year")]
    rents, warns = mr.mla_market_rents(entries, unit_kernel=False)
    assert rents["office"].value == pytest.approx(40.0)
    assert any("appraisal average used" in m and "range" in m for _, m in warns)


def test_text_unit_and_unfitting_unit_are_not_used():
    rents, warns = mr.mla_market_rents([_mla("office", "Office", "$0.50/SF annually", "text")], unit_kernel=False)
    assert rents == {} and warns
    rents, warns = mr.mla_market_rents([_mla("warehouse", "Warehouse", "5", "usd_unit_month")], unit_kernel=False)
    assert rents == {} and any("does not fit" in m or "unit" in m for _, m in warns)


def test_a_data_center_priced_per_kw_has_no_fitting_mla_unit():
    rents, _ = mr.mla_market_rents([_mla("office", "Office", "32", "usd_psf_year")], unit_kernel=False,
                                   quantity_basis="kw")
    assert rents == {}


def test_unit_kernel_matches_identical_label_keys_only():
    entries = [_mla("residential", "1BR/1BA", "1800", "usd_unit_month"), _mla("residential", "A1", "1750", "usd_unit_month")]
    rents, _ = mr.mla_market_rents(entries, unit_kernel=True)
    assert rents[_unit_type_key("A1")].value == pytest.approx(1750.0)
    assert _unit_type_key("1BR/1BA") in rents


# ---------------------------------------------------------------- growth (plan 3.5)


def test_whole_quarters_growth_by_hand():
    v = _vintage([("office", "16984", 20253, 0.01), ("office", "16984", 20254, 0.02)])
    res = mr.indexed_market_rents(
        units=["office"], rents_by_unit={"office": mr.AppraisalRent(30.0, "usd_psf_year", "Office", "page 47", "q", "x")},
        mla_file_present=True, extract_reviewed=True, has_extract=True, d0=date(2025, 7, 1), as_of=date(2025, 12, 31),
        analysis_start=date(2026, 1, 1), property_type="office", cbsa_code="16984", vintage=v, extension_rate=0.03,
        settings=MarketRentSettings(), unit_kernel=False)
    value, unit, basis = res.values["office"]
    assert basis.growth_factor == pytest.approx(round(1.01 * 1.02, 6))
    assert value == pytest.approx(30.0 * round(1.01 * 1.02, 6))
    assert unit == "usd_psf_year"
    assert basis.base_value == 30.0 and basis.base_date == date(2025, 7, 1)
    assert not [f for f in res.flags if f.code == "V-IN-52"]


def test_series_ending_early_is_extended_and_named_v_in_52():
    v = _vintage([("office", "16984", 20253, 0.01), ("office", "16984", 20254, 0.02)])
    res = mr.indexed_market_rents(
        units=["office"], rents_by_unit={"office": mr.AppraisalRent(30.0, "usd_psf_year", "Office", None, None, "x")},
        mla_file_present=True, extract_reviewed=True, has_extract=True, d0=date(2025, 7, 1), as_of=date(2026, 3, 31),
        analysis_start=date(2026, 4, 1), property_type="office", cbsa_code="16984", vintage=v, extension_rate=0.03,
        settings=MarketRentSettings(), unit_kernel=False)
    _, _, basis = res.values["office"]
    expected = 1.01 * 1.02 * (1.03 ** (90 / 365.25))
    assert basis.growth_factor == pytest.approx(round(expected, 6), abs=1e-6)
    assert any(f.code == "V-IN-52" for f in res.flags)


def test_no_series_for_the_cbsa_falls_back_with_v_in_51():
    v = _vintage([("office", "16984", 20253, 0.01)])
    res = mr.indexed_market_rents(
        units=["office"], rents_by_unit={"office": mr.AppraisalRent(30.0, "usd_psf_year", "Office", None, None, "x")},
        mla_file_present=True, extract_reviewed=True, has_extract=True, d0=date(2025, 7, 1), as_of=date(2025, 12, 31),
        analysis_start=date(2026, 1, 1), property_type="office", cbsa_code="99999", vintage=v, extension_rate=0.03,
        settings=MarketRentSettings(), unit_kernel=False)
    assert "office" not in res.values
    assert [f.code for f in res.flags] == ["V-IN-51"]


def test_unreviewed_extract_and_old_appraisal_and_no_vintage_each_fall_back():
    v = _vintage([("office", "16984", 20253, 0.01)])
    base = dict(units=["office"], rents_by_unit={"office": mr.AppraisalRent(30.0, "usd_psf_year", "Office", None, None, "x")},
                mla_file_present=True, has_extract=True, d0=date(2025, 7, 1), as_of=date(2025, 12, 31),
                analysis_start=date(2026, 1, 1), property_type="office", cbsa_code="16984", extension_rate=0.03,
                settings=MarketRentSettings(), unit_kernel=False)
    for kwargs in ({"extract_reviewed": False, "vintage": v},
                   {"extract_reviewed": True, "vintage": None}):
        res = mr.indexed_market_rents(**base, **kwargs)
        assert res.values == {} and res.flags and res.flags[0].code == "V-IN-51"
    old = dict(base, extract_reviewed=True, vintage=v, d0=date(2010, 1, 1))
    res = mr.indexed_market_rents(**old)
    assert res.values == {} and "older than 10 years" in res.flags[0].message


def test_factor_outside_the_band_is_used_with_v_in_53():
    v = _vintage([("office", "16984", 20253, 1.5)])  # 150% in a quarter: a bad series, still used and named
    res = mr.indexed_market_rents(
        units=["office"], rents_by_unit={"office": mr.AppraisalRent(30.0, "usd_psf_year", "Office", None, None, "x")},
        mla_file_present=True, extract_reviewed=True, has_extract=True, d0=date(2025, 7, 1), as_of=date(2025, 12, 31),
        analysis_start=date(2026, 1, 1), property_type="office", cbsa_code="16984", vintage=v, extension_rate=0.03,
        settings=MarketRentSettings(), unit_kernel=False)
    assert "office" in res.values
    assert any(f.code == "V-IN-53" for f in res.flags)


def test_basis_round_trips_and_note_names_the_factor():
    b = MarketRentBasis(base_value=30.0, base_unit="usd_psf_year", base_date=date(2025, 7, 1), growth_to=date(2026, 1, 1),
                        growth_factor=1.0302, series_source="upload", cut="uploaded CBSA 16984")
    assert MarketRentBasis.model_validate_json(b.model_dump_json()) == b
    assert "x1.030200" in mr.indexed_source_note(b)


# ---------------------------------------------------------------- toggle, contracts, hashes (plan 3.7, 3.6)


def test_the_toggle_is_the_batch_value_else_the_config_default():
    from types import SimpleNamespace

    from avm.cli.batch import market_rent_indexed_on
    from avm.contracts import Config, Manifest

    cfg = Config()
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3")
    env = lambda m: SimpleNamespace(manifest=m, cfg=cfg)  # noqa: E731
    assert market_rent_indexed_on(env(man)) is False  # Config default: off
    assert market_rent_indexed_on(env(man.model_copy(update={"market_rent_from_appraisal": True}))) is True
    cfg_on = cfg.model_copy(update={"market_rent": cfg.market_rent.model_copy(update={"from_appraisal": True})})
    assert market_rent_indexed_on(SimpleNamespace(manifest=man, cfg=cfg_on)) is True
    assert market_rent_indexed_on(SimpleNamespace(manifest=man.model_copy(update={"market_rent_from_appraisal": False}),
                                                  cfg=cfg_on)) is False


def test_the_new_settings_and_fields_are_left_out_of_the_dumps_at_their_defaults():
    from avm.contracts import Config, Manifest

    cfg_dump = Config().model_dump(mode="json")
    assert "market_rent" not in cfg_dump  # config_hash unchanged at the defaults
    assert "market_rent" in Config(market_rent={"from_appraisal": True}).model_dump(mode="json")
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3").model_dump(mode="json")
    assert "market_rent_from_appraisal" not in man and "rent_index_vintage" not in man
