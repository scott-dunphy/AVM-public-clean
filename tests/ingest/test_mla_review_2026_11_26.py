"""Regression tests for the MLA ingest review findings (2026-11-26): the rent roll hash in the match file, the average
rents' extract gates, stepped commissions in $/SF and with no stepped year in the term, the average's basis filter, the
duplicate profiles across parts, and the legacy / recovery rows of the loan package.  No model call, no network."""

from __future__ import annotations

import csv
import json
from datetime import date

import pytest

from avm.cli.prepare_ai import _join_mla
from avm.contracts.config import MarketRentSettings
from avm.contracts.prepare import MlaAssignment, MlaProfile, MlaProposalV2, MlaTerm
from avm.ingest import market_rent as mr
from avm.ingest import mla
from avm.ingest.package import appraisal_mla, parse_package
from avm.ingest.readers import file_sha256
from avm.reference import rent_index as ri
from tests.ingest.test_mla_profiles import _uta


def _p(pid, st="office", *, label=None, scope="space_type", basis="dcf_input", area=None):
    return MlaProfile(profile_id=pid, label=label or pid, scope=scope, space_type=st, basis=basis, area_sf=area)


def _t(pid, name, value, unit, *, from_year=None, to_year=None):
    return MlaTerm(profile_id=pid, name=name, value=value, unit=unit, from_year=from_year, to_year=to_year, page=12,
                   quote="printed")


# ---------------------------------------------------------------- 1. the match file's rent roll hash (prepare)


def test_prepare_writes_the_sha_of_the_rent_roll_csv_it_writes_and_batch_accepts_the_match(tmp_path):
    """The batch compares the match file's rent_roll_sha256 with the sha of batches/{batch}/rent_roll/{loan}.csv; prepare
    must write that file's bytes' sha (it wrote the source document's before, so the match was always ignored)."""
    import importlib.util
    from pathlib import Path

    from tests.ingest.collateral_fakes import office_backend, write_office_docs
    from tests.ingest.test_collateral import BATCH, LOAN, codes, run_prepare

    conf_spec = importlib.util.spec_from_file_location(
        "avm_cli_conftest_for_mla_review", Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
    cli_conf = importlib.util.module_from_spec(conf_spec)
    conf_spec.loader.exec_module(cli_conf)
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()
    reply = {"found": True, "note": "", "assignments": [], "profiles": [
        {"profile_id": "P1", "label": "Suite 100", "scope": "suite", "space_type": "office", "basis": "dcf_input",
         "floors": "", "size_min_sf": "", "size_max_sf": "", "area_sf": "", "page": 1, "quote": "Suite 100 column"},
        {"profile_id": "P2", "label": "Suite 200", "scope": "suite", "space_type": "office", "basis": "dcf_input",
         "floors": "", "size_min_sf": "", "size_max_sf": "", "area_sf": "", "page": 1, "quote": "Suite 200 column"}],
        "terms": [{"profile_id": pid, "name": "market_rent", "value": v, "unit": "usd_psf_year", "from_year": 0,
                   "to_year": 0, "page": 1, "quote": f"{pid} market rent"} for pid, v in (("P1", "25"), ("P2", "26"))]}
    backend.answers["extract_appraisal_mla"] = reply
    backend.answers["match_mla_profiles"] = {"note": "", "matches": [
        {"suite_id": "100", "profile_id": "P1", "status": "named_suite", "note": ""}]}
    res = run_prepare(root, backend)
    assert "APP-MLA-MATCH-UNREAD" not in codes(res)
    b = root / "batches" / BATCH
    mf = b / "standardized" / LOAN / "mla_match.json"
    doc = json.loads(mf.read_text())
    csv_path = b / "rent_roll" / f"{LOAN}.csv"
    assert doc["rent_roll_sha256"] == file_sha256(csv_path)
    ex = json.loads((root / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())
    assert doc["appraisal_sha256"] == ex["appraisal_sha256"]
    ids = [r["suite_id"] for r in csv.DictReader(csv_path.open(newline="", encoding="utf-8"))]
    rows, note = mla.load_match_file(mf, ids, appraisal_sha256=doc["appraisal_sha256"],
                                     rent_roll_sha256=file_sha256(csv_path))
    assert note is None and rows and rows[0].suite_id == "100" and rows[0].profile_id == "P1"


# ---------------------------------------------------------------- 2. average rents gated like a grown figure


def _avg_rent(value=30.0):
    return mr.AppraisalRent(value, "usd_psf_year", "Office average", "page 47", "avg", "average of 2 columns",
                            average=True)


def _vintage():
    rs = tuple(ri.RentGrowthRow(property_type="office", geo_level="cbsa", geo_code="16984", cbsa_name=None,
                                quarter=q, rent_growth=0.01, source="test") for q in range(20251, 20264))
    from datetime import datetime
    meta = ri.VintageMeta(vintage="2026Q3", sha256="0" * 64, rows=len(rs), first_quarter=min(r.quarter for r in rs),
                          last_quarter=max(r.quarter for r in rs), source="test", upload_name=None, upload_sha256=None,
                          imported_at=datetime(2026, 11, 25).isoformat())
    return ri.RentIndexVintage.from_rows(meta, rs)


def _avg_run(**kw):
    args = dict(units=["office"], rents_by_unit={"office": _avg_rent()}, mla_file_present=True,
                extract_reviewed=True, has_extract=True, d0=date(2025, 6, 30), as_of=date(2026, 6, 30),
                analysis_start=date(2026, 6, 30), property_type="office", cbsa_code="16984", vintage=_vintage(),
                extension_rate=0.03, settings=MarketRentSettings(), unit_kernel=False,
                library_growth=lambda a, b: 1.04)
    args.update(kw)
    return mr.indexed_market_rents(**args)


def test_average_rent_with_a_good_extract_is_grown_by_the_library():
    res = _avg_run()
    assert res.values["office"][0] == pytest.approx(30.0 * 1.04)
    assert res.values["office"][2].series_source == "library market_rent_growth"


@pytest.mark.parametrize("kw, reason", [
    (dict(has_extract=False), "no appraisal extract on file"),
    (dict(extract_reviewed=False), "the appraisal extract is not reviewed"),
    (dict(d0=date(2010, 1, 1)), "the appraisal is older than"),
])
def test_average_rent_with_a_bad_extract_gives_v_in_51_and_the_library_applies(kw, reason):
    res = _avg_run(**kw)
    assert res.values == {}
    assert [f.code for f in res.flags] == ["V-IN-51"] and reason in res.flags[0].message


# ---------------------------------------------------------------- 3 and 4. stepped commissions


def _uta_office():
    return {"office": _uta()}


def _stepped_profile(steps, *, term=60, rent=None, extra=()):
    p = MlaProposalV2(found=True, profiles=(_p("P1"),), terms=(
        _t("P1", "term_new_months", float(term), "months"), *steps, *extra))
    return p, ({"P1": rent} if rent is not None else None)


def test_stepped_dollar_per_sf_commissions_are_converted_to_rates_before_collapsing():
    # $2.50/SF and $3.00/SF commissions over a 5-year term at $25/SF: rates 0.02 and 0.024 (not 2.5 and 3.0)
    steps = (_t("P1", "lc_new", 2.5, "usd_psf", from_year=1, to_year=2),
             _t("P1", "lc_new", 3.0, "usd_psf", from_year=3, to_year=5))
    p, rent = _stepped_profile(steps, term=60, rent=25.0)
    skipped: list[str] = []
    out = mla.build_leasing_profiles(p, _uta_office(), source_file=None, rent_psf_by_profile=rent, skipped=skipped)
    got = out["P1"].lc_new.value
    want = mla.stepped_lc_rate([(2.5 / (25 * 5), 1, 2), (3.0 / (25 * 5), 3, 5)], 5, 0.0)
    assert got == pytest.approx(want) and got < 0.1
    assert skipped == []


def test_stepped_dollar_per_sf_commission_with_no_rent_is_skipped_with_a_note():
    steps = (_t("P1", "lc_new", 2.5, "usd_psf", from_year=1, to_year=5),)
    p, _ = _stepped_profile(steps, term=60)
    skipped: list[str] = []
    out = mla.build_leasing_profiles(p, _uta_office(), source_file=None, skipped=skipped)
    assert out["P1"].lc_new == _uta_office()["office"].lc_new  # the library applies
    assert skipped and "lc_new" in skipped[0] and "no market rent" in skipped[0]


def test_stepped_commission_with_no_step_inside_the_term_does_not_fail_the_loan():
    steps = (_t("P1", "lc_new", 0.04, "rate", from_year=7, to_year=10),)  # the term is 5 years: no step inside it
    p, _ = _stepped_profile(steps, term=60)
    skipped: list[str] = []
    out = mla.build_leasing_profiles(p, _uta_office(), source_file=None, skipped=skipped)  # must not raise
    assert "P1" in out and out["P1"].lc_new == _uta_office()["office"].lc_new
    assert len(skipped) == 1 and "no stepped year inside the term" in skipped[0] and "lc_new" in skipped[0]


def test_stepped_commission_still_collapses_when_a_step_is_inside_the_term():
    steps = (_t("P1", "lc_new", 0.04, "rate", from_year=1, to_year=5),)
    p, _ = _stepped_profile(steps, term=60)
    out = mla.build_leasing_profiles(p, _uta_office(), source_file=None)
    assert out["P1"].lc_new.value == pytest.approx(0.04)


# ---------------------------------------------------------------- 5. the average skips narrative conclusions


def test_collapse_to_average_leaves_out_conclusion_profiles_when_dcf_inputs_exist():
    p = MlaProposalV2(found=True, profiles=(_p("P1", basis="dcf_input"), _p("P2", basis="dcf_input"),
                                            _p("P3", basis="conclusion")),
                      terms=(_t("P1", "market_rent", 20.0, "usd_psf_year"), _t("P2", "market_rent", 24.0,
                                                                              "usd_psf_year"),
                             _t("P3", "market_rent", 40.0, "usd_psf_year")))
    avg = mla.collapse_to_average(p)
    rent = {t.name: t for t in avg.terms if t.profile_id == "avg:office"}["market_rent"]
    assert rent.value == pytest.approx(22.0)
    assert avg.profiles[0].label == "average of 2 profiles"


def test_collapse_to_average_still_uses_a_conclusion_only_space_type():
    p = MlaProposalV2(found=True, profiles=(_p("P1", "retail", basis="conclusion"),),
                      terms=(_t("P1", "market_rent", 40.0, "usd_psf_year"),))
    avg = mla.collapse_to_average(p)
    assert [t.value for t in avg.terms if t.profile_id == "avg:retail"] == [40.0]


# ---------------------------------------------------------------- 6. duplicate profiles across parts


def test_join_keeps_one_profile_per_label_space_type_and_scope_across_parts():
    part1 = MlaProposalV2(found=True, profiles=(_p("c1-P1", label="Suite 100", scope="suite"),),
                          terms=(_t("c1-P1", "market_rent", 25.0, "usd_psf_year"),))
    part2 = MlaProposalV2(found=True, profiles=(_p("c2-P1", label="Suite 100", scope="suite"),
                                                _p("c2-P2", label="Suite 200", scope="suite")),
                          terms=(_t("c2-P1", "market_rent", 99.0, "usd_psf_year"),
                                 _t("c2-P2", "market_rent", 26.0, "usd_psf_year")),
                          assignments=(MlaAssignment(profile_id="c2-P1", suite="100", page=3, quote="100"),))
    joined = _join_mla([part1, part2])
    assert [p.profile_id for p in joined.profiles] == ["c1-P1", "c2-P2"]
    assert [(t.profile_id, t.value) for t in joined.terms] == [("c1-P1", 25.0), ("c2-P2", 26.0)]
    assert [a.profile_id for a in joined.assignments] == ["c1-P1"]  # the repeat's suite names the kept profile


def test_join_keeps_profiles_that_differ_in_scope_or_space_type():
    a = MlaProposalV2(found=True, profiles=(_p("c1-P1", "office", label="Office"),))
    b = MlaProposalV2(found=True, profiles=(_p("c2-P1", "retail", label="Office"),
                                            _p("c2-P2", "office", label="Office", scope="floor")))
    assert [p.profile_id for p in _join_mla([a, b]).profiles] == ["c1-P1", "c2-P1", "c2-P2"]


# ---------------------------------------------------------------- 7. legacy and recovery rows of the package


def _mla_of(pkg) -> MlaProposalV2:
    doc = appraisal_mla(pkg, "a" * 64)
    return MlaProposalV2.model_validate({k: doc[k] for k in ("found", "note", "profiles", "terms", "assignments")})


def _pkg_with(market_leasing, **app_upd):
    from tests.ingest.test_package import _package

    pkg = _package()
    pkg["appraisal"].update(market_leasing=market_leasing, **app_upd)
    return parse_package(json.dumps(pkg))


def test_two_legacy_rows_of_one_unit_type_keep_the_last_and_do_not_duplicate_the_recovery_term():
    pkg = _pkg_with([{"unit_type": "office", "recovery_structure": "net", "page": 40, "quote": "NNN"},
                     {"unit_type": "office", "recovery_structure": "gross", "page": 41, "quote": "Gross"}])
    p = _mla_of(pkg)  # must not raise
    recs = [(t.profile_id, t.name, t.text) for t in p.terms if t.name == "recovery_structure"]
    assert recs == [("v1:1", "recovery_structure", "gross")]


def test_a_v2_row_with_a_row_level_and_a_term_recovery_structure_gives_one_term():
    pkg = _pkg_with([{"profile_id": "P1", "label": "Office", "scope": "space_type", "space_type": "office",
                      "recovery_structure": "net", "page": 40, "quote": "Office column",
                      "terms": [{"name": "recovery_structure", "text": "base_year", "unit": "text", "page": 40,
                                 "quote": "base year"}]}])
    p = _mla_of(pkg)  # must not raise
    recs = [(t.profile_id, t.from_year, t.text) for t in p.terms if t.name == "recovery_structure"]
    assert recs == [("P1", None, "base_year")]
