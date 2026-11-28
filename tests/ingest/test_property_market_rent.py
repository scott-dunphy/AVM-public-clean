"""A single whole-property market rent in the MLA read (2026-11-27, user: a final transaction memo that prints one
market rent for the property and a range).  The figure is keyed on MetIQ's space type ``property`` only, never on the
printed label; a range is never turned into one figure.  Synthetic figures.  No model call, no network.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from avm.cli.batch import _appraisal_mla, _ftm_memo_date, indexed_market_rents_for
from avm.contracts import AppraisalExtract, Config, Manifest, PropertyType
from avm.contracts.periods import quarters_between
from avm.contracts.inputs import Assumptions
from avm.ingest import market_rent as mr
from avm.ingest.package import import_package
from avm.reference import rent_index as ri
from avm.reference.library import growth_factor
from tests.conftest import GOLDEN_DIR
from tests.ingest.test_package import _approve, _package

KEY = mr.PROPERTY_AVERAGE_KEY
LOAN = "office_001"


def _e(space_type, label, value, unit="usd_psf_year", *, name="market_rent", text=""):
    return {"name": name, "space_type": space_type, "space_type_label": label, "value": value, "text": text,
            "unit": unit, "page": 5, "quote": "q"}


# ---------------------------------------------------------------- the MLA mapping


def test_a_whole_property_market_rent_is_stored_under_the_property_key_whatever_its_label():
    for label in ("all", "Subject", ""):
        rents, warns = mr.mla_market_rents([_e("property", label, 13.83)], unit_kernel=False)
        assert warns == []
        r = rents[KEY]
        assert r.value == pytest.approx(13.83) and r.unit == "usd_psf_year" and r.average is True
        assert r.how == "whole-property market rent as printed" and r.locator == "page 5"
    monthly, _ = mr.mla_market_rents([_e("property", "all", 1.5, "usd_psf_month")], unit_kernel=False)
    assert monthly[KEY].value == pytest.approx(18.0)


def test_the_printed_property_figure_wins_over_the_computed_average_and_a_space_type_keeps_its_own():
    rents, warns = mr.mla_market_rents([_e("office", "Office", 30.0), _e("retail", "Retail", 40.0),
                                        _e("property", "all", 13.83)], unit_kernel=False)
    assert warns == []
    assert rents["office"].value == 30.0 and rents["retail"].value == 40.0
    assert rents[KEY].value == pytest.approx(13.83)  # not the 35.00 average of the two space types
    only_leased, _ = mr.mla_market_rents([_e("office", "Office", 30.0), _e("retail", "Retail", 40.0)],
                                         unit_kernel=False)
    assert only_leased[KEY].value == pytest.approx(35.0)  # no printed property figure: the average, as before


def test_a_blank_space_type_and_other_property_terms_are_still_skipped():
    rents, warns = mr.mla_market_rents([_e("", "all", 13.83), _e("", "", 13.83),
                                        _e("property", "", 0.05, "rate", name="general_vacancy_pct"),
                                        _e("residential", "1 BR", 13.83)], unit_kernel=False)
    assert rents == {} and warns == []


def test_a_range_is_never_one_figure():
    # the range as a term with no number (text): a warning, nothing stored
    rents, warns = mr.mla_market_rents([_e("property", "all", None, "text", text="$6 to $62/SF")], unit_kernel=False)
    assert rents == {}
    assert [k for k, _m in warns] == [KEY] and "not used" in warns[0][1]
    # the range as two whole-property figures: never averaged, a warning, nothing stored under the property key
    rents, warns = mr.mla_market_rents([_e("property", "low", 6.0), _e("property", "high", 62.0)], unit_kernel=False)
    assert KEY not in rents
    assert any(k == KEY and "a range is not one figure" in m and "6.00 to 62.00" in m for k, m in warns)
    # ... and the computed average of the leased space types still applies, as before
    rents, warns = mr.mla_market_rents([_e("office", "Office", 30.0), _e("property", "low", 6.0),
                                        _e("property", "high", 62.0)], unit_kernel=False)
    assert rents[KEY].value == pytest.approx(30.0) and "average" in rents[KEY].how
    # a single figure beside a range that has no figure: the single figure is the one used
    rents, warns = mr.mla_market_rents([_e("property", "all", 13.83),
                                        _e("property", "range", None, "text", text="$6-$62")], unit_kernel=False)
    assert rents[KEY].value == pytest.approx(13.83)
    assert len(warns) == 1 and "is the one used" in warns[0][1] and "not used" not in warns[0][1]


def test_a_unit_kernel_never_takes_a_whole_property_per_sf_rent():
    rents, warns = mr.mla_market_rents([_e("property", "all", 13.83)], unit_kernel=True)
    assert rents == {} and warns == []


# ---------------------------------------------------------------- the package path, as the batch wires it

FTM_ROW = {"profile_id": "P1", "label": "all", "scope": "property", "space_type": "property", "page": 5,
           "terms": [{"name": "market_rent", "value": 13.83, "unit": "usd_psf_year", "page": 5, "quote": "$13.83/SF"}]}


def _env(root, man):
    try:
        v, err = ri.load_vintage(root, man.rent_index_vintage), None
    except ri.RentIndexError as e:
        v, err = None, str(e)
    return SimpleNamespace(root=root, cfg=Config(), manifest=man, rent_index=v, rent_index_error=err)


def _run(tmp_path, pkg, units=("office", "retail")):
    """Import the package, read its MLA file as the batch does, and resolve the indexed market rents."""
    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 27))
    origin = tmp_path / "properties" / LOAN / "origination"
    ex_path = origin / "appraisal_extract.json"
    ex = AppraisalExtract.model_validate(json.loads(ex_path.read_text())) if ex_path.exists() else None
    entries = _appraisal_mla(origin / "appraisal_mla.json", None, ex.appraisal_sha256 if ex is not None else None)
    memo_date = _ftm_memo_date(origin / "appraisal_mla.json") if entries else None
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3",
                   market_rent_from_appraisal=True)
    lib = Assumptions.model_validate(
        json.loads((GOLDEN_DIR / LOAN / "engine_input.json").read_text())["assumptions"])
    py = SimpleNamespace(property_type=PropertyType.OFFICE)
    res = indexed_market_rents_for(_env(tmp_path, man), SimpleNamespace(extract=ex), entries, lib, list(units), py,
                                   "16984", date(2026, 9, 30), False, "sf", memo_date=memo_date)
    return res, lib, ex, entries


def _seed_vintage(root):
    rows = [ri.RentGrowthRow(property_type="office", geo_level="cbsa", geo_code="16984", cbsa_name=None, quarter=q,
                             rent_growth=0.01, source="synthetic") for q in quarters_between(20243, 20263)]
    ri.store(root, "2026Q3", rows, source="synthetic", upload_name=None, upload_bytes=None,
             imported_at=datetime(2026, 11, 25))


def test_the_memos_property_rent_reaches_an_unmatched_unit_type_grown_by_the_library_growth(tmp_path):
    """An appraisal with no leasing rows (it gives the date of value and office's own rent) and a memo that prints one
    whole-property market rent: retail has no figure of its own and takes the memo's, office keeps its own."""
    _seed_vintage(tmp_path)
    pkg = _package(final_transaction_memo={"file_name": "ftm.pdf", "market_leasing": [FTM_ROW]})
    res, lib, ex, entries = _run(tmp_path, pkg)
    assert [e["space_type"] for e in entries if e["name"] == "market_rent"] == ["property"]
    d0 = ex.effective_date.value
    value, unit, basis = res.values["retail"]
    g = growth_factor(lib.market_rent_growth, d0, date(2026, 10, 1))
    assert unit == "usd_psf_year" and basis.base_value == pytest.approx(13.83) and basis.base_date == d0
    assert value == pytest.approx(13.83 * g) and basis.series_source == "library market_rent_growth"
    assert any(f.unit == "retail" and "whole-property market rent as printed" in f.message for f in res.flags)
    # office has its own figure (the package's appraisal market rent, 30.00): grown by the rent index, not replaced
    o_value, _u, o_basis = res.values["office"]
    assert o_basis.base_value == 30.0 and o_basis.series_source != "library market_rent_growth"
    assert o_value == pytest.approx(30.0 * o_basis.growth_factor)


def test_a_scope_only_property_row_and_a_range_beside_the_figure(tmp_path):
    """The row as a document read writes it (scope ``property``, no space type), with the range as a term that has no
    number on a second whole-property row: the single figure is used and the flag says so."""
    rows = [{**FTM_ROW, "space_type": ""},
            {"profile_id": "P2", "label": "range", "scope": "property",
             "terms": [{"name": "market_rent", "text": "$6 to $62/SF", "unit": "text", "page": 5}]}]
    res, _lib, _ex, _entries = _run(tmp_path, _package(final_transaction_memo={"market_leasing": rows}))
    assert res.values["retail"][2].base_value == pytest.approx(13.83)
    msgs = [f.message for f in res.flags if f.unit == "retail"]
    assert any("is the one used" in m for m in msgs) and any("appraisal average used" in m for m in msgs)
    assert not any("not used" in m or "next source" in m for m in msgs)


def test_a_range_in_the_memo_is_a_warning_on_each_unit_type_without_its_own_figure(tmp_path):
    rows = [{**FTM_ROW, "profile_id": "P1", "label": "low",
             "terms": [{"name": "market_rent", "value": 6.0, "unit": "usd_psf_year", "page": 5}]},
            {**FTM_ROW, "profile_id": "P2", "label": "high",
             "terms": [{"name": "market_rent", "value": 62.0, "unit": "usd_psf_year", "page": 5}]}]
    res, _lib, _ex, _entries = _run(tmp_path, _package(final_transaction_memo={"market_leasing": rows}))
    assert "retail" not in res.values  # no figure from the range: the library rent stays
    msgs = [f.message for f in res.flags if f.unit == "retail"]
    assert len(msgs) == 1 and "a range is not one figure" in msgs[0] and res.flags[0].code == "V-IN-51"
    assert not any("a range" in f.message for f in res.flags if f.unit == "office")  # office has its own figure


def test_a_memo_only_package_grows_the_property_rent_from_the_memo_date(tmp_path):
    """No appraisal, so no date of value (user, 2026-11-27): the memo's own date is the base date."""
    pkg = _package(final_transaction_memo={"file_name": "ftm.pdf", "memo_date": {"value": "2025-06-30", "page": 1},
                                           "market_leasing": [FTM_ROW]})
    pkg.pop("appraisal")
    res, lib, ex, _entries = _run(tmp_path, pkg)
    assert ex is None
    g = growth_factor(lib.market_rent_growth, date(2025, 6, 30), date(2026, 10, 1))
    for u in ("office", "retail"):  # no unit type has a figure of its own
        value, _unit, basis = res.values[u]
        assert basis.base_date == date(2025, 6, 30) and basis.base_value == pytest.approx(13.83)
        assert value == pytest.approx(13.83 * g) and g > 1.0
    assert any("base date: the final transaction memo's date" in f.message for f in res.flags)
    from avm.cli.batch import with_indexed_market_rents

    wired = with_indexed_market_rents(lib, res, None)  # the library row's market rent is replaced (no extract on file)
    assert wired.unit_types["office"].market_rent.value == pytest.approx(13.83 * g)
    assert wired.market_rent_basis["office"].base_date == date(2025, 6, 30)


def test_a_memo_only_package_without_a_memo_date_does_not_use_the_property_rent(tmp_path):
    pkg = _package(final_transaction_memo={"file_name": "ftm.pdf", "market_leasing": [FTM_ROW]})
    pkg.pop("appraisal")
    res, _lib, _ex, _entries = _run(tmp_path, pkg)
    assert res.values == {}
    assert all("appraisal average not used: no date of value" in f.message for f in res.flags) and res.flags


def test_a_memo_older_than_the_age_limit_is_not_used(tmp_path):
    pkg = _package(final_transaction_memo={"memo_date": {"value": "2010-01-31"}, "market_leasing": [FTM_ROW]})
    pkg.pop("appraisal")
    res, _lib, _ex, _entries = _run(tmp_path, pkg)
    assert res.values == {}
    assert any("the final transaction memo is older than" in f.message for f in res.flags)


# ---------------------------------------------------------------- every scope a memo can state a market rent at

SUITES = ("S100", "S200", "S300", "S400")  # the golden office rent roll, all of unit type ``office``


def _row(pid, scope, value, *, space_type="", label=None, **kw):
    return {"profile_id": pid, "label": label or f"{scope} as printed", "scope": scope, "space_type": space_type,
            "page": 5, "terms": [{"name": "market_rent", "value": value, "unit": "usd_psf_year", "page": 5}], **kw}


def _leasing(tmp_path, pkg, *, terms_on=False, rent_on=True):
    """Import the package and resolve the per-suite leasing profiles as the batch does for a memo's MLA."""
    from avm.cli.batch import _mla_from_memo, leasing_terms_for
    from avm.contracts import RentBasis, RentRollRow
    from avm.contracts.config import MlaSettings
    from avm.ingest.mla import load_mla

    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 27))
    origin = tmp_path / "properties" / LOAN / "origination"
    ex_path = origin / "appraisal_extract.json"
    ex = AppraisalExtract.model_validate(json.loads(ex_path.read_text())) if ex_path.exists() else None
    path = origin / "appraisal_mla.json"
    doc = load_mla(path, None, ex.appraisal_sha256 if ex is not None else None)
    assert doc is not None and _mla_from_memo(path)
    d0 = ex.effective_date.value if ex is not None else _ftm_memo_date(path)
    env = SimpleNamespace(batch_dir=tmp_path / "batches" / "b1", rent_index=None, manifest=None,
                          cfg=Config().model_copy(update={"mla": MlaSettings(leasing_terms_from_appraisal=terms_on)}))
    lib = Assumptions.model_validate(
        json.loads((GOLDEN_DIR / LOAN / "engine_input.json").read_text())["assumptions"])
    rows = [RentRollRow(suite_id=s, area_sf=1000.0, tenant_name=f"T {s}", unit_type="office",
                        rent_basis=RentBasis.PSF_YEAR, rent_psf=20.0) for s in SUITES]
    profiles, info, suites, warns, _bases = leasing_terms_for(
        env, doc, lib, rows, d0, date(2026, 9, 30), rent_on, loan_id=LOAN, property_type="office", scoped_rents=True,
        library_growth_only=ex is None and d0 is not None)
    return profiles, info, suites, warns, lib, d0


@pytest.mark.parametrize("scope", ["suite", "tenant", "floor", "size_band", "retail_role"])
def test_a_narrower_scope_rent_reaches_the_suites_it_is_tied_to_and_no_other(tmp_path, scope):
    """The memo's rent for a suite, tenant, floor, size band or retail role, tied to suites by their ids: those suites
    take it (leasing terms toggle off: the rent only); the others keep the unit type's market rent."""
    ftm = {"market_leasing": [_row("P1", scope, 22.0), _row("P9", "property", 13.83, space_type="property")],
           "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S100", "S300"], "tenant": "T", "page": 5}]}
    profiles, info, suites, warns, lib, d0 = _leasing(tmp_path, _package(final_transaction_memo=ftm))
    assert suites == {"S100": "P1", "S300": "P1"} and set(profiles) == {"P1"} and warns == ()
    g = growth_factor(lib.market_rent_growth, d0, date(2026, 10, 1))
    got, base = profiles["P1"], lib.unit_types["office"]
    assert got.market_rent.value == pytest.approx(22.0 * g) and info["P1"].scope == scope
    assert got.model_copy(update={"market_rent": base.market_rent}) == base  # the rent and nothing else


def test_a_space_type_rent_stays_on_the_unit_type_and_a_scope_rent_wins_for_its_suites(tmp_path):
    """Order: the suite's own scope first, then its space type, then the whole-property figure."""
    _seed_vintage(tmp_path)
    ftm = {"market_leasing": [_row("P1", "suite", 22.0), _row("P2", "space_type", 28.0, space_type="office"),
                              _row("P9", "property", 13.83, space_type="property")],
           "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S400"], "page": 5}]}
    pkg = _package(final_transaction_memo=ftm)
    pkg["appraisal"]["market_rent"] = []  # the appraisal gives no market rent of its own
    profiles, _info, suites, _w, _lib, _d0 = _leasing(tmp_path, pkg)
    assert suites == {"S400": "P1"} and profiles["P1"].market_rent.value > 22.0  # the suite's own scope
    res, _lib, _ex, _entries = _run(tmp_path, pkg, units=("office", "retail"))
    assert res.values["office"][2].base_value == pytest.approx(28.0)  # the space type's own figure
    assert res.values["retail"][2].base_value == pytest.approx(13.83)  # no figure of its own: the property's


def test_a_unit_type_rent_is_matched_on_the_unit_type_label(tmp_path):
    """Scope ``unit_type`` (apartments, storage): the unit kernel's market rent by its label, per unit per month."""
    from avm.ingest.collateral import _unit_type_key

    row = {"profile_id": "P1", "label": "1 BR", "scope": "unit_type", "page": 5,
           "terms": [{"name": "market_rent", "value": 1850.0, "unit": "usd_unit_month", "page": 5}]}
    import_package(tmp_path, "b1", json.dumps(_package(final_transaction_memo={"market_leasing": [row]})),
                   approve_extract=_approve, today=date(2026, 11, 27))
    origin = tmp_path / "properties" / LOAN / "origination"
    ex = AppraisalExtract.model_validate(json.loads((origin / "appraisal_extract.json").read_text()))
    entries = _appraisal_mla(origin / "appraisal_mla.json", None, ex.appraisal_sha256)
    rents, warns = mr.mla_market_rents(entries, unit_kernel=True)
    assert warns == [] and rents[_unit_type_key("1 BR")].value == pytest.approx(1850.0)


def test_scope_rents_need_the_market_rent_toggle_and_a_base_date(tmp_path):
    ftm = {"market_leasing": [_row("P1", "floor", 22.0)],
           "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S100"], "page": 5}]}
    assert _leasing(tmp_path / "a", _package(final_transaction_memo=ftm), rent_on=False)[:3] == ({}, {}, {})
    # memo only, with its date: grown from the memo date by the library growth
    pkg = _package(final_transaction_memo={**ftm, "memo_date": {"value": "2025-06-30"}})
    pkg.pop("appraisal")
    profiles, _i, suites, _w, lib, d0 = _leasing(tmp_path / "b", pkg)
    assert d0 == date(2025, 6, 30) and suites == {"S100": "P1"}
    g = growth_factor(lib.market_rent_growth, d0, date(2026, 10, 1))
    assert profiles["P1"].market_rent.value == pytest.approx(22.0 * g)
    # memo only, no date: not used, and said so
    pkg = _package(final_transaction_memo=ftm)
    pkg.pop("appraisal")
    profiles, _i, suites, warns, _lib, d0 = _leasing(tmp_path / "c", pkg)
    assert d0 is None and profiles == {} and suites == {} and "no memo date" in warns[0][1]


def test_with_the_leasing_terms_toggle_on_a_scope_profile_with_no_space_type_takes_its_suites_unit_type(tmp_path):
    ftm = {"market_leasing": [_row("P1", "tenant", 22.0)],
           "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S200"], "tenant": "Beta", "page": 5}]}
    profiles, info, suites, _w, _lib, _d0 = _leasing(tmp_path, _package(final_transaction_memo=ftm), terms_on=True)
    assert suites == {"S200": "P1"} and info["P1"].base_unit_type == "office"


def test_a_memo_only_space_type_rent_is_grown_from_the_memo_date(tmp_path):
    pkg = _package(final_transaction_memo={"memo_date": {"value": "2025-06-30"},
                                           "market_leasing": [_row("P2", "space_type", 28.0, space_type="office")]})
    pkg.pop("appraisal")
    res, lib, _ex, _entries = _run(tmp_path, pkg, units=("office",))
    value, _unit, basis = res.values["office"]
    g = growth_factor(lib.market_rent_growth, date(2025, 6, 30), date(2026, 10, 1))
    assert basis.base_value == pytest.approx(28.0) and value == pytest.approx(28.0 * g)


def test_a_typed_scope_rent_stays_out_of_its_space_types_own_figure(tmp_path):
    """A suite rent that also names its space type, beside a rent for the space type itself: the other suites take the
    space type's figure as printed, not an average with the suite's."""
    ftm = {"market_leasing": [_row("P1", "suite", 22.0, space_type="office", area_sf=1000),
                              _row("P2", "space_type", 28.0, space_type="office", area_sf=3000)],
           "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S400"], "page": 5}]}
    pkg = _package(final_transaction_memo=ftm)
    pkg["appraisal"]["market_rent"] = []
    _seed_vintage(tmp_path)
    res, _lib, _ex, entries = _run(tmp_path, pkg, units=("office",))
    assert res.values["office"][2].base_value == pytest.approx(28.0)
    assert {e["scope"] for e in entries} == {"suite", "space_type"}
    # with no rent for the space type itself, the scope rents are its average, as before
    rents, _w = mr.mla_market_rents([{**_e("office", "A", 22.0), "scope": "floor"},
                                     {**_e("office", "B", 28.0), "scope": "floor"}], unit_kernel=False)
    assert rents["office"].value == pytest.approx(25.0)


def test_a_whole_property_conclusion_is_kept_beside_an_untyped_dcf_input_profile():
    from avm.contracts.prepare import MlaProfile, MlaProposalV2, MlaTerm
    from avm.ingest.mla import to_entries

    p = MlaProposalV2(found=True, profiles=(
        MlaProfile(profile_id="P1", label="1st Floor", scope="floor", basis="dcf_input"),
        MlaProfile(profile_id="P2", label="all", scope="property", basis="conclusion")), terms=(
        MlaTerm(profile_id="P2", name="market_rent", value=13.83, unit="usd_psf_year", page=5, quote="q"),))
    rents, _w = mr.mla_market_rents(to_entries(p), unit_kernel=False)
    assert rents[KEY].value == pytest.approx(13.83)


def test_a_memo_only_package_is_valued_end_to_end_with_its_rents(tmp_path, monkeypatch):
    """The loan loop itself: import a memo-only package, run the batch with the market rent toggle on (leasing terms
    toggle off).  The floor's suite takes the floor rent, the unit type the whole-property rent, both from the memo date."""
    import yaml

    from avm.cli.batch import run_batch
    from tests.cli import conftest as cc

    monkeypatch.setenv("AVM_NO_MODEL_CALLS", "1")
    root = cc.make_root(tmp_path, ())
    pkg = _package(final_transaction_memo={
        "memo_date": {"value": "2025-06-30"},
        "market_leasing": [_row("P1", "floor", 22.0), _row("P9", "property", 13.83, space_type="property")],
        "mla_assignments": [{"profile_id": "P1", "suite_ids": ["S400"], "page": 5}]})
    pkg.pop("appraisal")
    import_package(root, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 27))
    mp = root / "batches" / "b1" / "manifest.yaml"
    man = yaml.safe_load(mp.read_text())
    man["market_rent_from_appraisal"] = True
    mp.write_text(yaml.safe_dump(man))
    run_batch(root, "b1", clock=lambda: cc.FIXED_RUN_AT)
    inp = json.loads((root / "batches" / "b1" / "output" / "engine_input" / f"{LOAN}.json").read_text())
    a = inp["assumptions"]
    basis = a["market_rent_basis"]["office"]
    assert basis["base_value"] == pytest.approx(13.83) and basis["base_date"] == "2025-06-30"
    g = basis["growth_factor"]
    assert g > 1.0 and a["unit_types"]["office"]["market_rent"]["value"] == pytest.approx(13.83 * g, rel=1e-5)
    assert a["leasing_profiles"]["P1"]["market_rent"]["value"] == pytest.approx(22.0 * g, rel=1e-5)
    assert {c["suite_ids"][0]: c.get("leasing_profile") for c in inp["cohorts"]} == {
        "S100": None, "S200": None, "S300": None, "S400": "P1"}
    # the rent's provenance names the memo, so the UI shows FTM rather than Appraisal (2026-11-27)
    assert a["unit_types"]["office"]["market_rent"]["prov"]["derived_from"][0] == "final_transaction_memo.market_rent"
