"""Regression tests for the review of the indexed appraisal market rent work (P2-P4; 2026-11-25 review, findings 1-10).

Synthetic vintages, MLA entries and paths only.  No model call, no network, no NCREIF.  Expected values are worked by hand
in the comments.
"""

from __future__ import annotations

import pickle
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from avm.cli import batch as cb
from avm.contracts import Assumptions, Config, Manifest
from avm.contracts.enums import MarketRentSource
from avm.contracts.inputs import BasisFlag
from avm.contracts.config import MarketRentSettings
from avm.ingest import assemble
from avm.ingest import market_rent as mr
from avm.ingest.collateral import _unit_type_key
from avm.reference import rent_index as ri
from avm.web.assumptions_used import market_rent_label


def _vintage(rows, label: str = "2026Q3") -> ri.RentIndexVintage:
    """``rows``: (property_type, cbsa, yyyyq, growth)."""
    rs = tuple(ri.RentGrowthRow(property_type=p, geo_level="cbsa", geo_code=c, cbsa_name=None, quarter=q,
                                rent_growth=g, source="test") for p, c, q, g in rows)
    meta = ri.VintageMeta(vintage=label, sha256="0" * 64, rows=len(rs), first_quarter=min(r.quarter for r in rs),
                          last_quarter=max(r.quarter for r in rs), source="test", upload_name=None,
                          upload_sha256=None, imported_at=datetime(2026, 11, 25).isoformat())
    return ri.RentIndexVintage.from_rows(meta, rs)


def _quarters(first: int, last: int) -> list[int]:
    from avm.contracts.periods import quarters_between

    return list(quarters_between(first, last))


def _rent(value: float = 30.0, unit: str = "usd_psf_year", label: str = "Office") -> mr.AppraisalRent:
    return mr.AppraisalRent(value, unit, label, "page 47", "Office 30.00", "MLA column")


def _run(vintage, *, d0, as_of, analysis_start, cbsa="16984", units=("office",), rents=None, **kw):
    rents = rents if rents is not None else {u: _rent() for u in units}
    args = dict(units=list(units), rents_by_unit=rents, mla_file_present=True, extract_reviewed=True,
                has_extract=True, d0=d0, as_of=as_of, analysis_start=analysis_start, property_type="office",
                cbsa_code=cbsa, vintage=vintage, extension_rate=0.03, settings=MarketRentSettings(), unit_kernel=False)
    args.update(kw)
    return mr.indexed_market_rents(**args)


# ---------------------------------------------------------------- 1. date of value after the analysis start


def test_date_of_value_after_analysis_start_is_used_unadjusted_with_v_in_51_and_never_raises():
    v = _vintage([("office", "16984", 20253, 0.01)])
    res = _run(v, d0=date(2026, 2, 1), as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1))
    value, unit, basis = res.values["office"]
    assert value == 30.0 and basis.growth_factor == 1.0  # factor 1.0: nothing is grown
    assert basis.base_date == date(2026, 2, 1) and basis.growth_to == date(2026, 1, 1)
    [flag] = res.flags
    assert flag.code == "V-IN-51" and flag.unit == "office"
    assert "date of value after analysis start; not grown" in flag.message


# ---------------------------------------------------------------- 2. series ends before the date-of-value quarter


def test_series_ending_before_the_date_of_value_quarter_is_extension_from_d0():
    # the series ends 2025Q1; d0 = 2025-07-01 is in 2025Q3, so the whole window 2025-07-01 .. 2026-01-01 is extension
    # at the year-1 rate: 184 days, 3% a year.  Two quarters (2025Q3, 2025Q4): within the cap, no cap warning.
    v = _vintage([("office", "16984", 20251, 0.01)])
    g = ri.growth_factor(v, "office", "16984", date(2025, 7, 1), date(2026, 1, 1), extension_rate=0.03)
    assert g.factor == round(1.03 ** (184 / 365.25), 6)
    assert g.factor is not None and g.extended_quarters == 2
    assert g.warnings == ()
    assert g.skipped_cuts == ()


def test_window_wholly_after_a_short_series_is_extended_over_the_cap_with_a_warning_not_a_gap():
    # d0 = 2025-07-01 .. 2026-07-01 is four quarters past a 2025Q1 series end: over the cap of 2 quarters, so a warning,
    # and the figure is still used (plan Q10: warn past 2 quarters)
    v = _vintage([("office", "16984", 20251, 0.01)])
    g = ri.growth_factor(v, "office", "16984", date(2025, 7, 1), date(2026, 7, 1), extension_rate=0.03)
    assert g.factor is not None and g.extended_quarters == 4
    assert any("extended at the library's year-1 rent growth" in w for w in g.warnings)


def test_window_past_a_short_series_without_an_extension_rate_is_not_used_and_does_not_raise():
    v = _vintage([("office", "16984", 20251, 0.01)])
    g = ri.growth_factor(v, "office", "16984", date(2025, 7, 1), date(2026, 1, 1), extension_rate=None)
    assert g.factor is None and g.factor_exact is None
    assert any("no extension rate" in w for w in g.warnings)


def test_a_series_that_covers_d0_with_a_gap_still_falls_back_as_before():
    v = _vintage([("office", "16984", 20250, 0.01), ("office", "16984", 20254, 0.01)])  # 2025Q1-Q3 missing
    g = ri.growth_factor(v, "office", "16984", date(2025, 1, 1), date(2026, 1, 1), extension_rate=0.03)
    assert g.factor is None and any("missing" in w for w in g.warnings)


# ---------------------------------------------------------------- 3. roll-covered units get no basis messages


def test_roll_covered_units_drop_their_messages_by_structured_unit_not_text():
    mix = SimpleNamespace(market_source={
        "1BR": MarketRentSource.RENT_ROLL_MARKET.value,
        "2BR": MarketRentSource.LIBRARY.value,
    })
    # a message whose text starts with the roll-covered unit's name but names another unit in its unit field is kept:
    # the unit field decides, never the text
    spoof = BasisFlag("V-IN-51", "2BR", "1BR: appraisal market rent not used: x", None)
    assert not assemble._roll_covered(spoof, mix)
    assert assemble._roll_covered(BasisFlag("V-IN-53", "1BR", "1BR: growth factor 2.4 outside the band", None), mix)
    assert assemble._roll_covered(BasisFlag("V-IN-51", "1BR", "1BR: age", None), mix)
    assert not assemble._roll_covered(BasisFlag("V-IN-51", "2BR", "2BR: not used", None), mix)
    assert not assemble._roll_covered(BasisFlag("V-IN-53", "", "loan-level message", None), mix)  # loan-level: kept
    assert not assemble._roll_covered(BasisFlag("V-IN-53", "1BR", "1BR", None), None)


def test_the_age_warning_is_named_per_unit_so_a_fully_roll_covered_loan_gets_none():
    # a 2020 date of value is older than the 5-year warning age at 2025-12-31 and within the 10-year limit; the series
    # covers 2020Q2 onward at 1% a quarter, so the figure is used with the age warning (V-IN-53) on its unit
    rows = [("office", "16984", q, 0.01) for q in _quarters(20202, 20254)]
    v = _vintage(rows)
    res = _run(v, d0=date(2020, 6, 1), as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1), units=("1BR",))
    assert [(f.code, f.unit) for f in res.flags if f.code == "V-IN-53"] == [("V-IN-53", "1BR")]
    assert all(f.unit for f in res.flags)  # no loan-level message to leak past the roll filter


# ---------------------------------------------------------------- 4. the vintage is resolved once per batch


def _seed(root, rows, label="2026Q3"):
    recs = [ri.RentGrowthRow(property_type="office", geo_level="cbsa", geo_code="16984", cbsa_name=None, quarter=q,
                             rent_growth=0.01, source="synthetic") for q in rows]
    ri.store(root, label, recs, source="synthetic", upload_name=None, upload_bytes=None,
             imported_at=datetime(2026, 11, 25))


def _batch_env(root, man):
    return cb.BatchEnv(root, "lbl", man, Config(), None, None, datetime(2026, 11, 25, tzinfo=UTC))


def test_batch_env_resolves_the_vintage_once_and_the_manifest_records_that_one(tmp_path):
    _seed(tmp_path, [20241, 20242])
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    assert env.rent_index is not None and env.rent_index.meta.vintage == "2026Q3"
    assert cb._rent_index_used(env) == {"vintage": "2026Q3", "sha256": env.rent_index.meta.sha256,
                                        "source": "synthetic"}
    # the same object reaches a worker process: the env pickles with its vintage in it
    again = pickle.loads(pickle.dumps(env))
    assert again.rent_index.meta.sha256 == env.rent_index.meta.sha256


def test_toggle_off_resolves_nothing_and_records_nothing(tmp_path):
    _seed(tmp_path, [20241])
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=False)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    assert env.rent_index is None and env.rent_index_error is None and cb._rent_index_used(env) == {}


# ---------------------------------------------------------------- 5. a missing or locked vintage file is a named warning


def test_a_missing_vintage_csv_is_a_rent_index_error_not_an_os_error(tmp_path):
    _seed(tmp_path, [20241])
    (ri.vintage_dir(tmp_path) / "2026Q3.csv").unlink()  # the sidecar stays: the file is gone
    with pytest.raises(ri.RentIndexError, match="cannot be read"):
        ri.load_vintage(tmp_path, "2026Q3")


def test_the_batch_names_the_read_failure_per_loan_and_the_manifest_does_not_raise(tmp_path):
    _seed(tmp_path, [20241])
    (ri.vintage_dir(tmp_path) / "2026Q3.csv").unlink()
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    assert env.rent_index is None and "cannot be read" in env.rent_index_error
    assert cb._rent_index_used(env) == {}  # never raises
    extract = SimpleNamespace(extract=None)
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None)
    py = SimpleNamespace(property_type=SimpleNamespace(value="office"))
    res = cb.indexed_market_rents_for(env, extract, ({"name": "market_rent", "space_type": "office", "value": "30",
                                                       "unit": "usd_psf_year"},), lib, ["office"], py, "16984",
                                      date(2026, 9, 30), False, "sf")
    assert res.values == {} and [f.code for f in res.flags] == ["V-IN-51"]
    assert "rent growth index not used" in res.flags[0].message and "cannot be read" in res.flags[0].message


def test_a_pinned_vintage_not_on_file_is_named_and_the_run_manifest_is_empty(tmp_path):
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True,
                   rent_index_vintage="2019Q1")
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    assert env.rent_index is None and "not on file" in env.rent_index_error
    assert cb._rent_index_used(env) == {}


# ---------------------------------------------------------------- 7. no MLA read or no matching column: V-IN-51


def test_a_unit_with_no_mla_column_or_label_match_is_named_v_in_51():
    v = _vintage([("office", "16984", 20253, 0.01)])
    res = _run(v, d0=date(2025, 7, 1), as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1),
               units=("office", "retail"), rents={"office": _rent()})
    # the office figure's own V-IN-52 (series ends before the analysis start) is not this test's concern
    assert [(f.code, f.unit) for f in res.flags if f.code == "V-IN-51"] == [("V-IN-51", "retail")]
    assert "no MLA column or extract figure matches" in res.flags[0].message
    assert set(res.values) == {"office"}


def test_a_loan_with_no_mla_read_gets_no_message_and_its_hash_does_not_move(tmp_path):
    """2026-11-25 narrowing of finding 7: no MLA read on the loan means the toggle is irrelevant to it.  No V-IN-51, no
    change to the library row, so the loan's input flags and input hash are the same with the toggle on or off."""
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    py = SimpleNamespace(property_type=SimpleNamespace(value="office"))
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None)
    res = cb.indexed_market_rents_for(env, SimpleNamespace(extract=None), (), lib, ["office", "retail"], py, "16984",
                                      date(2026, 9, 30), False, "sf")
    assert res.flags == () and res.values == {}
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None, market_rent_basis={})
    assert cb.with_indexed_market_rents(lib, res, None) is lib  # the library object is unchanged: same inputs, same hash


def test_a_loan_with_an_mla_read_names_a_unit_type_with_no_matching_column(tmp_path):
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    py = SimpleNamespace(property_type=SimpleNamespace(value="office"))
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None)
    mla = ({"name": "market_rent", "space_type": "office", "space_type_label": "Office", "value": "30",
            "unit": "usd_psf_year", "page": 47, "quote": "Office 30"},)
    res = cb.indexed_market_rents_for(env, SimpleNamespace(extract=None), mla, lib, ["office", "retail"], py, "16984",
                                      date(2026, 9, 30), False, "sf")
    # 2026-11-26 (user): a unit type with no column takes the property-wide appraisal average, grown by the library
    # growth; with no date of value (no extract) an average cannot be grown, so it is named and the next source applies
    no_col = [f for f in res.flags if "no MLA column or extract figure matches" in f.message]
    assert no_col == []
    assert "retail" not in res.values
    assert any(f.unit == "retail" and "appraisal average not used: no date of value" in f.message for f in res.flags)


def test_an_mla_warning_is_the_units_reason_and_is_not_repeated(tmp_path):
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    py = SimpleNamespace(property_type=SimpleNamespace(value="office"))
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None)
    mla = ({"name": "market_rent", "space_type": "retail", "space_type_label": "Retail", "value": "2.50",
            "unit": "text", "page": 3, "quote": "Retail 2.50"},)
    res = cb.indexed_market_rents_for(env, SimpleNamespace(extract=None), mla, lib, ["retail"], py, "16984",
                                      date(2026, 9, 30), False, "sf", origin_dir=None)
    assert [(f.code, f.unit) for f in res.flags] == [("V-IN-51", "retail")]  # one message: the MLA read's own reason
    assert "not used" in res.flags[0].message and "no MLA read" not in res.flags[0].message


# ---------------------------------------------------------------- 8. unit kernels key on the normalised label both sides


def test_extract_market_rents_for_a_unit_kernel_keys_on_the_normalised_label_and_matches_the_lookup():
    e = SimpleNamespace(unit_type="1 BR / 1 BA", rent=SimpleNamespace(value=1500.0, unit="usd_unit_month", prov=None))
    out = mr.extract_market_rents([e], unit_kernel=True)
    assert list(out) == [_unit_type_key("1 BR / 1 BA")] and out[_unit_type_key("1 BR / 1 BA")].value == 1500.0
    # a leased type keys on the exact unit type
    lease = SimpleNamespace(unit_type="Office A", rent=SimpleNamespace(value=30.0, unit="usd_psf_year", prov=None))
    assert list(mr.extract_market_rents([lease], unit_kernel=False)) == ["Office A"]


def test_a_unit_kernel_extract_figure_is_found_for_a_differently_spelled_rent_roll_unit(tmp_path):
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    env = cb.resolve_rent_index(_batch_env(tmp_path, man))
    from avm.contracts import ReviewStatus

    e = SimpleNamespace(unit_type="1BR", rent=SimpleNamespace(value=1500.0, unit="usd_unit_month", prov=None))
    ex = SimpleNamespace(market_rent=[e], status=ReviewStatus.REVIEWED,
                         effective_date=SimpleNamespace(value=date(2025, 7, 1)))
    extract = SimpleNamespace(extract=ex)
    py = SimpleNamespace(property_type=SimpleNamespace(value="multifamily"))
    lib = SimpleNamespace(unit_types={}, market_rent_growth=None)
    res = cb.indexed_market_rents_for(env, extract, (), lib, ["1 BR"], py, "16984", date(2026, 9, 30), True, "sf")
    # the extract's 1BR figure is matched to "1 BR" (one key both sides): the only reason is the missing index
    assert [(f.code, f.unit) for f in res.flags] == [("V-IN-51", "1 BR")]
    assert "no rent growth index on file" in res.flags[0].message  # the figure was found


# ---------------------------------------------------------------- 9. the warnings point at the appraisal and the index


def test_v_in_51_to_53_hits_name_their_own_document():
    from avm.validation.rules_input import v_in_51, v_in_52, v_in_53

    ctx = SimpleNamespace(market_basis_warnings=[
        BasisFlag("V-IN-51", "office", "office: not used", "properties/L1/origination/appraisal_mla.json"),
        BasisFlag("V-IN-52", "office", "office: extended", "reference/rent_index/2026Q3.csv"),
        BasisFlag("V-IN-53", "office", "office: band", "properties/L1/origination/appraisal_extract.json"),
    ])
    [h51], [h52], [h53] = v_in_51(ctx, None), v_in_52(ctx, None), v_in_53(ctx, None)
    assert h51.source_file == "properties/L1/origination/appraisal_mla.json"
    assert h52.source_file == "reference/rent_index/2026Q3.csv"
    assert h53.source_file == "properties/L1/origination/appraisal_extract.json"


def test_the_leased_unit_extract_warning_names_the_extract_and_not_the_rent_roll(tmp_path):
    v = _vintage([("office", "16984", 20253, 0.01)])
    res = _run(v, d0=None, as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1))  # no date of value
    assert res.flags and res.flags[0].code == "V-IN-51"
    res2 = _run(v, d0=date(2025, 7, 1), as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1),
                extract_source="properties/L1/origination/appraisal_extract.json", extract_reviewed=False)
    assert res2.flags[0].source_file == "properties/L1/origination/appraisal_extract.json"


def test_appraisal_indexed_has_a_readable_used_label():
    from avm.ingest.rent_roll import _USED_LABEL

    assert _USED_LABEL[MarketRentSource.APPRAISAL_INDEXED] == "appraisal, grown by the rent index"


# ---------------------------------------------------------------- 6. vintage labels are quarters on every route


def test_the_manifest_refuses_a_vintage_that_is_not_a_quarter_label():
    base = dict(as_of_label="2026-09-30", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3")
    assert Manifest(**base, rent_index_vintage="2026Q4").rent_index_vintage == "2026Q4"
    for bad in ("../../x", '2026Q4"', "2026q4"):
        with pytest.raises(ValueError):
            Manifest(**base, rent_index_vintage=bad)


def test_load_vintage_refuses_a_path_before_it_reads_anything(tmp_path):
    with pytest.raises(ri.RentIndexError, match="quarter label"):
        ri.load_vintage(tmp_path, "../../x")
    assert ri.load_meta(tmp_path, "../../x") is None


# ---------------------------------------------------------------- 10. the effective toggle is shown


def test_the_effective_market_rent_setting_is_on_off_or_config_default():
    assert market_rent_label(True) == "on"
    assert market_rent_label(False) == "off"
    assert market_rent_label(None) == "config default"


def test_folder_batch_settings_show_the_toggle_and_a_retry_ignores_it_when_the_earlier_run_predates_it():
    from avm.web import folder_batch as fb

    s = fb.Settings(folder="f", as_of=date(2026, 9, 30), frequency="annual", hold_years=10, discount_timing="end",
                    ncreif_vintage="2026Q3", market_rent_from_appraisal=None)
    # the scan summary reads booleans (folder_batch.js useSummary): true / false / null, not the label words
    assert fb._settings_dict(s)["market_rent_from_appraisal"] is None
    s_on = fb.Settings(**{**s.__dict__, "market_rent_from_appraisal": True})
    assert fb._settings_dict(s_on)["market_rent_from_appraisal"] is True
    s_off = fb.Settings(**{**s.__dict__, "market_rent_from_appraisal": False})
    assert fb._settings_dict(s_off)["market_rent_from_appraisal"] is False


def test_the_run_page_resolves_the_effective_setting_from_run_batch_and_config(tmp_path):
    from avm.web.app import _market_rent_setting

    assert _market_rent_setting(tmp_path, "lbl", None, True) == "on"  # the run's own
    assert _market_rent_setting(tmp_path, "lbl", SimpleNamespace(manifest=SimpleNamespace(
        market_rent_from_appraisal=False)), None) == "off"  # the batch's
    # no run or batch setting: the Config default (off in the shipped config)
    got = _market_rent_setting(tmp_path, "lbl", SimpleNamespace(manifest=SimpleNamespace(
        market_rent_from_appraisal=None)), None)
    assert got == f"config default ({'on' if Config().market_rent.from_appraisal else 'off'})"


# ---------------------------------------------------------------- the growth chain, period by period (workbook, 2026-11-25)


def test_the_period_steps_multiply_back_to_the_factor_and_cover_the_window_exactly():
    # d0 = 2025-05-10 (52 days of 2025Q2 in the window), series ends 2025Q4, analysis start 2026-07-01: two extension
    # quarters.  The window is 2025-05-10 .. 2026-06-30 inclusive: 417 days.
    v = _vintage([("office", "16984", q, 0.01 * (i + 1) / 10) for i, q in enumerate(
        [20241, 20242, 20243, 20244, 20251, 20252, 20253, 20254])])
    res = _run(v, d0=date(2025, 5, 10), as_of=date(2026, 6, 30), analysis_start=date(2026, 7, 1), extension_rate=0.03)
    _, _, basis = res.values["office"]
    assert [s.quarter for s in basis.steps] == [20252, 20253, 20254, 20261, 20262]
    assert [s.kind for s in basis.steps] == ["actual"] * 3 + ["extension"] * 2
    assert sum(s.days_in_window for s in basis.steps) == (date(2026, 7, 1) - date(2025, 5, 10)).days
    assert basis.steps[0].days_in_window == 52 and basis.steps[0].period_days == 91.0  # 2025Q2: May 10 .. Jun 30
    product = 1.0
    for s in basis.steps:
        product *= (1.0 + s.rate) ** (s.days_in_window / s.period_days)
    assert round(product, 6) == basis.growth_factor
    assert basis.rent_index_vintage == "2026Q3" and basis.rent_index_level == "cbsa" and basis.rent_index_geo == "16984"
    assert basis.property_type == "office"


def test_an_unadjusted_figure_has_no_steps_and_says_why():
    v = _vintage([("office", "16984", 20253, 0.01)])
    res = _run(v, d0=date(2026, 2, 1), as_of=date(2025, 12, 31), analysis_start=date(2026, 1, 1))
    _, _, basis = res.values["office"]
    assert basis.steps == () and basis.growth_factor == 1.0
    assert "after the analysis start" in basis.unadjusted_reason
