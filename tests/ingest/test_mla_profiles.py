"""MLA v2 profiles: v1 adaptation, average mode, the per-suite fallback order and the profile overlay (plan 2026-11-26)."""

from __future__ import annotations

import json

import pytest

from avm.contracts.inputs import Sourced, UnitTypeAssumptions
from avm.contracts.prepare import MlaAssignment, MlaMatch, MlaProfile, MlaProposalV2, MlaTerm
from avm.ingest import mla


def _p(pid: str, st: str, *, basis: str = "dcf_input", area: float | None = None, scope: str = "space_type",
       label: str | None = None) -> MlaProfile:
    return MlaProfile(profile_id=pid, label=label or pid, scope=scope, space_type=st, basis=basis, area_sf=area)


def _t(pid: str, name: str, value: float | None, unit: str, *, from_year: int | None = None,
       to_year: int | None = None) -> MlaTerm:
    return MlaTerm(profile_id=pid, name=name, value=value, unit=unit, from_year=from_year, to_year=to_year, page=154,
                   quote="printed")


def _proposal(profiles, terms=(), found=True) -> MlaProposalV2:
    return MlaProposalV2(found=found, profiles=tuple(profiles), terms=tuple(terms))


def _uta(**kw) -> UnitTypeAssumptions:
    base = {"unit_type": "office", "renewal_probability": 0.6, "downtime_months": 9, "term_renewal_months": 60}
    base.update(kw)
    for k, v in list(base.items()):
        if k != "unit_type" and v is not None and not isinstance(v, Sourced):
            base[k] = Sourced[float](value=float(v), unit="months", prov=_prov())
    return UnitTypeAssumptions(**base)


def test_v1_adapts_to_profiles_once_per_label_and_space_type():
    doc = {
        "found": True,
        "entries": [
            {"space_type_label": "Suite A", "space_type": "office", "name": "market_rent", "value": 25.0,
             "unit": "usd_psf_year", "page": 33, "quote": "25"},
            {"space_type_label": "Suite A", "space_type": "office", "name": "area_sf", "value": 1000,
             "unit": "sf", "page": 33, "quote": "1,000"},
            {"space_type_label": "", "space_type": "property", "name": "general_vacancy_pct", "value": 0.05,
             "unit": "rate", "page": 37, "quote": "5%"},
        ],
    }
    p = mla.adapt_v1(doc)
    assert [x.profile_id for x in p.profiles] == ["v1:1", "v1:2"]
    assert {x.basis for x in p.profiles} == {"legacy"}
    assert p.profiles[1].scope == "property"
    assert len(p.terms) == 3 and p.assignments == ()


def test_average_is_area_weighted_when_every_profile_has_an_area():
    p = _proposal(
        [_p("P1", "office", area=1000), _p("P2", "office", area=3000)],
        [_t("P1", "market_rent", 20.0, "usd_psf_year"), _t("P2", "market_rent", 24.0, "usd_psf_year")],
    )
    avg = mla.average_rents(p)
    assert avg["office"].value == pytest.approx((20 * 1000 + 24 * 3000) / 4000)
    assert avg["property"].value == pytest.approx(avg["office"].value)


def test_average_is_simple_without_areas_and_converts_monthly():
    p = _proposal(
        [_p("P1", "retail"), _p("P2", "retail", area=500)],
        [_t("P1", "market_rent", 2.0, "usd_psf_month"), _t("P2", "market_rent", 30.0, "usd_psf_year")],
    )
    assert mla.average_rents(p)["retail"].value == pytest.approx((24.0 + 30.0) / 2)


def test_average_prefers_dcf_input_profiles_and_skips_unit_scope():
    p = _proposal(
        [_p("P1", "office", basis="dcf_input"), _p("P2", "office", basis="conclusion"),
         _p("P3", "residential", scope="unit_type")],
        [_t("P1", "market_rent", 20.0, "usd_psf_year"), _t("P2", "market_rent", 40.0, "usd_psf_year"),
         _t("P3", "market_rent", 1500.0, "usd_unit_month")],
    )
    avg = mla.average_rents(p)
    assert avg["office"].profile_ids == ("P1",)
    assert "residential" not in avg


def test_fallback_order_matched_then_sole_then_average_then_property_then_library():
    p = _proposal([_p("P1", "office"), _p("P2", "office"), _p("P3", "industrial")],
                  [_t("P1", "market_rent", 20.0, "usd_psf_year"), _t("P2", "market_rent", 22.0, "usd_psf_year"),
                   _t("P3", "market_rent", 9.0, "usd_psf_year")])
    avgs = mla.average_rents(p)
    matched = MlaMatch(suite_id="101", profile_id="P2", status="named_suite")
    assert mla.resolve_source(matched, "office", p, avgs) == ("profile", "P2")
    none = MlaMatch(suite_id="101", profile_id="", status="none")
    assert mla.resolve_source(none, "office", p, avgs) == ("space_type_average", "office")
    assert mla.resolve_source(none, "industrial", p, avgs) == ("profile", "P3")  # the sole profile of its type
    assert mla.resolve_source(none, "retail", p, avgs) == ("property_average", "property")
    only_retail = _proposal([_p("P9", "retail")])
    assert mla.resolve_source(None, "office", only_retail, {}) == ("library", "")
    assert mla.resolve_source(None, "office", None, {}) == ("library", "")


def test_overlay_converts_years_renewal_adjustment_absorption_and_ti_growth():
    terms = {
        "term_new_months": _t("P1", "term_new_months", 10, "years"),
        "term_renewal_months": _t("P1", "term_renewal_months", 5, "years"),
        "downtime_months": _t("P1", "downtime_months", 6, "months"),
        "renewal_probability": _t("P1", "renewal_probability", 0.7, "rate"),
        "ti_new": _t("P1", "ti_new", 10.0, "usd_psf"),
        "absorption_months": _t("P1", "absorption_months", 12, "months"),
        "market_rent_renewal": _t("P1", "market_rent_renewal", 27.0, "usd_psf_year"),
    }
    out = mla.overlay_profile(_uta(), terms, source_file="origination/appraisal_mla.json", rent_psf_year=30.0,
                              rent_growth=1.0, ti_growth=1.1)
    assert out.term_new_months.value == 120
    assert out.term_renewal_months.value == 60
    assert out.downtime_months.value == 6
    assert out.renewal_probability.value == pytest.approx(0.7)
    assert out.ti_new.value == pytest.approx(11.0)
    assert out.vacant_lease_up_months.value == 12
    assert out.renewal_rent_adjustment.value == pytest.approx(27.0 / 30.0 - 1.0)
    assert out.market_rent.value == pytest.approx(30.0)
    assert out.ti_new.prov.resolution_level == "appraisal_mla_profile"


def test_months_to_lease_start_is_doubled_and_psf_lc_needs_the_caller():
    terms = {
        "months_to_lease_start": _t("P1", "months_to_lease_start", 4, "months"),
        "lc_new": _t("P1", "lc_new", 5.0, "usd_psf"),
    }
    out = mla.overlay_profile(_uta(), terms, source_file=None)
    assert out.vacant_lease_up_months.value == 8
    assert out.lc_new is None  # a $/SF commission is converted by the caller, not laid over as a rate


def test_lc_conversions():
    assert mla.lc_rate_from_psf(5.0, 25.0, 5) == pytest.approx(0.04)
    collapsed = mla.stepped_lc_rate([(0.06, 1, 5), (0.03, 6, 10)], term_years=10, escalation=0.0)
    assert collapsed == pytest.approx((0.06 * 5 + 0.03 * 5) / 10)
    with pytest.raises(ValueError):
        mla.lc_rate_from_psf(5.0, 0.0, 5)


def test_load_mla_gates_on_sha_and_read_flags(tmp_path):
    from avm.ingest.readers import file_sha256

    pdf = tmp_path / "appraisal.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake")
    sha = file_sha256(pdf)
    doc = {"appraisal_sha256": sha, "read": True, "found": True,
           "entries": [{"space_type_label": "Suite A", "space_type": "office", "name": "market_rent", "value": 25.0,
                        "unit": "usd_psf_year", "page": 33, "quote": "25"}]}
    path = tmp_path / "appraisal_mla.json"
    path.write_text(json.dumps(doc))
    assert mla.load_mla(path, pdf) is not None
    doc["appraisal_sha256"] = "0" * 64
    path.write_text(json.dumps(doc))
    assert mla.load_mla(path, pdf) is None  # another appraisal's read
    doc["appraisal_sha256"] = sha
    doc["read"] = False
    path.write_text(json.dumps(doc))
    assert mla.load_mla(path, pdf) is None


def test_source_wrapper_is_sourced_for_engine_fields():
    s = mla._sourced(1.0, "rate", None, "origination/appraisal_mla.json", "note")
    assert isinstance(s, Sourced) and s.unit == "rate"


def _prov():
    from avm.contracts.enums import SourceType
    from avm.contracts.provenance import Provenance

    return Provenance(source_type=SourceType.LIBRARY)


def _uta_office(**kw) -> UnitTypeAssumptions:
    base = _uta(**kw)
    return base.model_copy(update={"market_rent": Sourced[float](value=20.0, unit="usd_psf_year", prov=_prov())})


def test_match_is_exact_equality_only_no_case_or_space_normalisation():
    p = MlaProposalV2(found=True, profiles=(_p("P1", "office"), _p("P2", "office")),
                      assignments=(MlaAssignment(profile_id="P1", suite="S100", page=1, quote="x"),))
    got = {m.suite_id: m.status for m in mla.match_suites(p, [("s100", None, "office"), (" S100", None, "office")])}
    assert got == {"s100": "none", " S100": "none"}
    got = {m.suite_id: m.status for m in mla.match_suites(p, [("S100", None, "Office")])}
    assert got == {"S100": "named_suite"}


def test_match_named_suite_then_sole_space_type_then_none():
    p = MlaProposalV2(
        found=True,
        profiles=(_p("P1", "office", area=1000), _p("P2", "office", area=2000), _p("P3", "retail")),
        assignments=(
            MlaAssignment(profile_id="P2", suite="202", page=156, quote="x"),
            MlaAssignment(profile_id="P1", tenant="Tenant Z", page=157, quote="y"),
        ),
    )
    got = {m.suite_id: (m.profile_id, m.status) for m in mla.match_suites(p, [
        ("202", None, "office"), ("9", "Tenant Z", "office"), ("7", None, "retail"), ("8", None, "office")])}
    # a printed name such as "202 and 205" is matched by MetIQ's match step, not by this deterministic join
    assert got["202"] == ("P2", "named_suite")
    # tenant names are not joined in code (user rule 2026-11-26): MetIQ's match file does that
    assert got["9"] == ("", "none")
    assert got["7"] == ("P3", "space_type")
    assert got["8"] == ("", "none")


def test_collapse_to_average_is_one_profile_per_space_type_with_averaged_terms():
    p = _proposal(
        [_p("P1", "office", area=1000), _p("P2", "office", area=3000)],
        [_t("P1", "term_new_months", 120, "months"), _t("P2", "term_new_months", 60, "months"),
         _t("P1", "renewal_probability", 0.7, "rate"), _t("P2", "renewal_probability", 0.5, "rate")],
    )
    avg = mla.collapse_to_average(p)
    assert [x.profile_id for x in avg.profiles] == ["avg:office"]
    tm = {t.name: t.value for t in avg.terms}
    assert tm["term_new_months"] == pytest.approx((120 * 1000 + 60 * 3000) / 4000)
    assert tm["renewal_probability"] == pytest.approx((0.7 * 1000 + 0.5 * 3000) / 4000)
    assert avg.assignments == ()


def test_build_leasing_profiles_overlays_each_profile_on_its_base_row():
    p = _proposal(
        [_p("P1", "office"), _p("P2", "office")],
        [_t("P1", "term_new_months", 120, "months"), _t("P2", "term_new_months", 60, "months"),
         _t("P1", "lc_new", 0.04, "rate"), _t("P2", "lc_new", 5.0, "usd_psf")],
    )
    out = mla.build_leasing_profiles(p, {"office": _uta_office()}, source_file="x.json",
                                     rent_psf_by_profile={"P1": 28.75}, rent_growth=1.1, ti_growth=1.0)
    assert set(out) == {"P1", "P2"}
    assert out["P1"].term_new_months.value == 120 and out["P2"].term_new_months.value == 60
    assert out["P1"].market_rent.value == pytest.approx(28.75 * 1.1)
    assert out["P2"].market_rent.value == pytest.approx(20.0)  # no rent for P2: the library row keeps its rent
    assert out["P1"].lc_new.value == pytest.approx(0.04)
    # $/SF commission: 5.00 over a 5-year term at the library rent of 20 (no profile rent) cannot convert: left out
    assert out["P2"].lc_new is None


def test_stepped_lc_is_collapsed_with_escalation_weights():
    p = _proposal(
        [_p("P1", "office")],
        [_t("P1", "term_new_months", 120, "months"),
         MlaTerm(profile_id="P1", name="lc_new", value=0.06, unit="rate", from_year=1, to_year=5, page=166, quote="6%"),
         MlaTerm(profile_id="P1", name="lc_new", value=0.03, unit="rate", from_year=6, to_year=10, page=166,
                 quote="3%")],
    )
    out = mla.build_leasing_profiles(p, {"office": _uta_office()}, source_file=None)
    assert out["P1"].lc_new.value == pytest.approx((0.06 * 5 + 0.03 * 5) / 10)


def test_cohort_split_by_profile_and_unchanged_without_it():
    from avm.ingest.rent_roll import cohort_id_of
    from avm.contracts.files import RentRollRow
    from datetime import date

    from avm.contracts.enums import RentBasis

    row = RentRollRow(suite_id="101", area_sf=1000, tenant_name="A", lease_exp=date(2030, 1, 1),
                      rent_basis=RentBasis.PSF_YEAR)
    assert cohort_id_of(row, date(2026, 1, 1), "office", "3") == cohort_id_of(row, date(2026, 1, 1), "office", "3", False, None)
    assert cohort_id_of(row, date(2026, 1, 1), "office", "3", False, "P1") == cohort_id_of(
        row, date(2026, 1, 1), "office", "3") + "|m:P1"


def test_engine_cohort_takes_its_profile_for_every_generation():
    from avm.engine.revenue_leased import _params
    from avm.engine.rollover import leasing_params

    class _Asm:
        unit_types = {"office": _uta_office(term_new_months=60)}
        leasing_profiles = {"P1": _uta_office(term_new_months=120)}

    class _Inp:
        assumptions = _Asm()

    assert _params(_Inp(), "office", (), None).term_new == 60
    assert _params(_Inp(), "office", (), "P1").term_new == 120
    assert leasing_params(_uta_office(term_new_months=120)).term_new == 120


def test_match_file_ignored_when_the_appraisal_or_the_rent_roll_differs(tmp_path):
    f = tmp_path / "mla_match.json"
    rows = [{"suite_id": "S100", "profile_id": "P1", "status": "named_suite", "note": ""}]
    f.write_text(json.dumps({"schema": "avm.mla_match.v1", "appraisal_sha256": "A" * 64,
                             "rent_roll_sha256": "R" * 64, "rows": rows}))
    got, note = mla.load_match_file(f, ["S100"], appraisal_sha256="A" * 64, rent_roll_sha256="R" * 64)
    assert [m.profile_id for m in got] == ["P1"] and note is None
    got, note = mla.load_match_file(f, ["S100"], appraisal_sha256="B" * 64, rent_roll_sha256="R" * 64)
    assert got is None and "appraisal" in note
    got, note = mla.load_match_file(f, ["S100"], appraisal_sha256="A" * 64, rent_roll_sha256="X" * 64)
    assert got is None and "rent roll" in note
    # no sha on the file at all: cannot be checked, so not used
    f.write_text(json.dumps({"schema": "avm.mla_match.v1", "rows": rows}))
    got, note = mla.load_match_file(f, ["S100"], appraisal_sha256="A" * 64)
    assert got is None and note is not None
    assert mla.load_match_file(tmp_path / "missing.json", ["S100"]) == (None, None)


def test_v2_read_feeds_the_market_rent_reader_through_its_entries_view(tmp_path):
    from avm.cli.batch import _appraisal_mla
    from avm.ingest.market_rent import mla_market_rents
    from avm.ingest.readers import file_sha256  # noqa: F401

    ex_sha = "E" * 64
    doc = {"read": True, "found": True, "appraisal_sha256": ex_sha, "entries": [],
           "profiles": [{"profile_id": "P1", "label": "Office A", "scope": "space_type", "space_type": "office",
                         "basis": "dcf_input", "area_sf": 1000, "page": 33, "quote": "A"},
                        {"profile_id": "P2", "label": "Office B", "scope": "space_type", "space_type": "office",
                         "basis": "dcf_input", "area_sf": 3000, "page": 34, "quote": "B"},
                        {"profile_id": "P3", "label": "Concl", "scope": "space_type", "space_type": "office",
                         "basis": "conclusion", "page": 35, "quote": "C"}],
           "terms": [{"profile_id": "P1", "name": "market_rent", "value": 20.0, "unit": "usd_psf_year", "page": 33,
                      "quote": "20"},
                     {"profile_id": "P2", "name": "market_rent", "value": 24.0, "unit": "usd_psf_year", "page": 34,
                      "quote": "24"},
                     {"profile_id": "P3", "name": "market_rent", "value": 90.0, "unit": "usd_psf_year", "page": 35,
                      "quote": "90"}],
           "assignments": []}
    path = tmp_path / "appraisal_mla.json"
    path.write_text(json.dumps(doc))
    entries = _appraisal_mla(path, None, ex_sha)
    assert entries and not any(e.get("space_type_label") == "Concl" for e in entries)  # DCF inputs preferred
    rents, _w = mla_market_rents(entries, unit_kernel=False)
    assert rents["office"].value == pytest.approx((20 * 1000 + 24 * 3000) / 4000)
