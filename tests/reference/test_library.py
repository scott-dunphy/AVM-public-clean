"""WP4 acceptance: assumption library resolution (C.8, B.14)."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from avm.contracts import (
    Assumptions,
    GrowthSchedule,
    MarketRentEntry,
    PropertyFacts,
    Provenance,
    Sourced,
)
from avm.reference import library
from avm.reference.library import AssumptionLibrary, AssumptionResolutionError

AS_OF = date(2026, 9, 30)

CATALOG = """
discount_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.03, 0.20]}
going_in_cap_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.02, 0.20]}
exit_cap_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.02, 0.20]}
selling_cost_pct: {unit: rate, direction: lower_better, applies_to: [all], required: true}
general_vacancy_pct: {unit: rate, direction: lower_better, applies_to: [all], required: true}
credit_loss_pct: {unit: rate, direction: lower_better, applies_to: [all], required: true}
stabilized_occupancy: {unit: share, direction: higher_better, applies_to: [all], required: true}
mgmt_fee_pct: {unit: rate, direction: lower_better, applies_to: [all], required: true}
reserve_rate: {unit: usd_psf, direction: lower_better, applies_to: [all], required: true}
market_rent_growth: {unit: rate, direction: higher_better, applies_to: [all], schedule: true, required: true}
opex_growth: {unit: rate, direction: lower_better, applies_to: [all], schedule: true, required: true}
tax_growth: {unit: rate, direction: lower_better, applies_to: [all], schedule: true, required: true}
market_rent: {unit: usd_psf_year, direction: higher_better, applies_to: [all], per_unit_type: true, required: true}
downtime_months: {unit: months, direction: lower_better, applies_to: [office], per_unit_type: true, required: true}
ti_new: {unit: usd_psf, direction: lower_better, applies_to: [office], per_unit_type: true, required: false}
stab_months: {unit: months, direction: lower_better, applies_to: [multifamily], required: true}
"""

HOUSE = [
    {"field": "discount_rate", "low": "0.07", "base": "0.08", "high": "0.10", "unit": "rate"},
    {"field": "going_in_cap_rate", "low": "0.06", "base": "0.065", "high": "0.075", "unit": "rate"},
    {"field": "exit_cap_rate", "base": "0.07", "unit": "rate"},
    {"field": "selling_cost_pct", "base": "0.02", "unit": "rate"},
    {"field": "general_vacancy_pct", "base": "0.05", "unit": "rate"},
    {"field": "credit_loss_pct", "base": "0.01", "unit": "rate"},
    {"field": "stabilized_occupancy", "low": "0.85", "base": "0.90", "high": "0.95", "unit": "share"},
    {"field": "mgmt_fee_pct", "base": "0.03", "unit": "rate"},
    {"field": "reserve_rate", "base": "0.25", "unit": "usd_psf"},
    {"field": "market_rent_growth", "year_index": "1", "base": "0.03", "unit": "rate"},
    {"field": "opex_growth", "year_index": "1", "base": "0.03", "unit": "rate"},
    {"field": "tax_growth", "year_index": "1", "base": "0.02", "unit": "rate"},
    {"field": "downtime_months", "base": "9", "unit": "months"},
]


def office(**kw) -> PropertyFacts:
    base = dict(property_name="t", property_type="office", nra_sf=10000, cbsa_code="12345", state="TX", quality_score=3)
    base.update(kw)
    return PropertyFacts(**base)


def level_of(a: Assumptions, field: str) -> str:
    return getattr(a, field).prov.resolution_level


def test_fallback_chain_order(make_library, office_module):
    rows = HOUSE + [
        # discount_rate at every level: CBSA+unit_type+quality must win
        {"property_type": "office", "field": "discount_rate", "base": "0.0705", "unit": "rate"},
        {"property_type": "office", "state": "TX", "field": "discount_rate", "base": "0.0704", "unit": "rate"},
        {"property_type": "office", "cbsa_code": "12345", "field": "discount_rate", "base": "0.0703", "unit": "rate"},
        {"property_type": "office", "cbsa_code": "12345", "quality": "3", "field": "discount_rate", "base": "0.0701", "unit": "rate"},
        {"property_type": "office", "cbsa_code": "99999", "field": "discount_rate", "base": "0.15", "unit": "rate"},  # other CBSA
        {"property_type": "industrial", "field": "discount_rate", "base": "0.15", "unit": "rate"},  # other type
        # going-in cap: state beats type beats house
        {"property_type": "office", "field": "going_in_cap_rate", "base": "0.066", "unit": "rate"},
        {"property_type": "office", "state": "TX", "field": "going_in_cap_rate", "base": "0.067", "unit": "rate"},
        {"property_type": "office", "state": "CA", "field": "going_in_cap_rate", "base": "0.15", "unit": "rate"},
        # exit cap: type beats house
        {"property_type": "office", "field": "exit_cap_rate", "base": "0.072", "unit": "rate"},
        # per unit type: CBSA+unit_type beats CBSA (blank unit type) beats type+unit_type
        {"property_type": "office", "unit_type": "office", "field": "downtime_months", "base": "10", "unit": "months"},
        {"property_type": "office", "cbsa_code": "12345", "field": "downtime_months", "base": "11", "unit": "months"},
        {"property_type": "office", "cbsa_code": "12345", "unit_type": "office", "field": "downtime_months", "base": "12", "unit": "months"},
        {"property_type": "office", "cbsa_code": "12345", "unit_type": "retail", "field": "downtime_months", "base": "99", "unit": "months"},
    ]
    lib = make_library(rows, CATALOG)
    a = library.resolve(office(), office_module, AS_OF, library=lib)
    assert a.discount_rate.value == 0.0701 and level_of(a, "discount_rate") == "type+cbsa+quality"
    assert a.going_in_cap_rate.value == 0.067 and level_of(a, "going_in_cap_rate") == "type+state"
    assert a.exit_cap_rate.value == 0.072 and level_of(a, "exit_cap_rate") == "type"
    assert a.selling_cost_pct.value == 0.02 and level_of(a, "selling_cost_pct") == "house"
    dt = a.unit_types["office"].downtime_months
    assert dt.value == 12 and dt.prov.resolution_level == "type+cbsa"
    # locator points at the winning spreadsheet row (header = row 1)
    assert dt.prov.locator == f"assumptions.csv row {len(HOUSE) + 13 + 1}"
    # dropping the quality row exposes the next level; dropping CBSA rows exposes state, then type
    lib2 = make_library([r for r in rows if r.get("quality") != "3"], CATALOG)
    assert library.resolve(office(), office_module, AS_OF, library=lib2).discount_rate.value == 0.0703
    a3 = library.resolve(office(cbsa_code=None), office_module, AS_OF, library=lib2)
    assert a3.discount_rate.value == 0.0704 and a3.unit_types["office"].downtime_months.value == 10
    a4 = library.resolve(office(cbsa_code=None, state="NM"), office_module, AS_OF, library=lib2)
    assert a4.discount_rate.value == 0.0705 and level_of(a4, "discount_rate") == "type"


def test_quality_positioning_and_direction(make_library, office_module):
    lib = make_library(HOUSE, CATALOG)
    r = lambda q: library.resolve(office(quality_score=q), office_module, AS_OF, library=lib)  # noqa: E731
    # lower_better (discount rate: low 0.07, base 0.08, high 0.10): favorable end is LOW
    assert r(5).discount_rate.value == pytest.approx(0.07)
    assert r(4).discount_rate.value == pytest.approx(0.075)  # halfway base -> favorable
    assert r(3).discount_rate.value == 0.08
    assert r(2).discount_rate.value == pytest.approx(0.09)  # halfway base -> unfavorable
    assert r(1).discount_rate.value == pytest.approx(0.10)
    # higher_better (stabilized occupancy 0.85/0.90/0.95): favorable end is HIGH
    assert r(5).stabilized_occupancy.value == pytest.approx(0.95)
    assert r(4).stabilized_occupancy.value == pytest.approx(0.925)
    assert r(1).stabilized_occupancy.value == pytest.approx(0.85)
    # missing low/high -> base at any quality
    assert r(5).exit_cap_rate.value == 0.07
    # resolved[] keeps low/base/high, quality and positioned value
    ra = next(x for x in r(4).resolved if x.field == "discount_rate")
    assert (ra.low, ra.base, ra.high, ra.quality_score, ra.positioned) == (0.07, 0.08, 0.10, 4.0, pytest.approx(0.075))
    assert ra.direction.value == "lower_better"
    # pure function, direction none
    assert library.position(1.0, 2.0, 3.0, 5, "none") == 2.0
    assert library.position(1.0, 2.0, 3.0, 4.5, "higher_better") == pytest.approx(2.75)


def test_quality_specific_row_overrides_positioning(make_library, office_module):
    rows = HOUSE + [
        {"property_type": "office", "field": "discount_rate", "low": "0.06", "base": "0.08", "high": "0.10", "unit": "rate"},
        {"property_type": "office", "quality": "5", "field": "discount_rate", "low": "0.05", "base": "0.0725", "high": "0.09", "unit": "rate"},
    ]
    lib = make_library(rows, CATALOG)
    a5 = library.resolve(office(quality_score=5), office_module, AS_OF, library=lib)
    assert a5.discount_rate.value == 0.0725  # quality row used at base, not positioned to its low
    assert level_of(a5, "discount_rate") == "type+quality"
    assert next(x for x in a5.resolved if x.field == "discount_rate").positioned == 0.0725
    # quality 4.6 rounds to 5 -> quality row; 4 -> generic row positioned halfway to low
    assert library.resolve(office(quality_score=4.6), office_module, AS_OF, library=lib).discount_rate.value == 0.0725
    assert library.resolve(office(quality_score=4), office_module, AS_OF, library=lib).discount_rate.value == pytest.approx(0.07)


def test_schedule_fields_by_year(make_library, office_module):
    rows = [r for r in HOUSE if r["field"] != "market_rent_growth"] + [
        {"field": "market_rent_growth", "year_index": "1", "base": "0.05", "unit": "rate"},  # house: 1 year only
        {"property_type": "office", "field": "market_rent_growth", "year_index": "1", "base": "0.01", "unit": "rate"},
        {"property_type": "office", "field": "market_rent_growth", "year_index": "2", "base": "0.02", "unit": "rate"},
        {"property_type": "office", "field": "market_rent_growth", "year_index": "4", "base": "0.04", "unit": "rate"},
    ]
    lib = make_library(rows, CATALOG)
    a = library.resolve(office(), office_module, AS_OF, library=lib)
    g = a.market_rent_growth
    assert isinstance(g, GrowthSchedule)
    assert g.values() == (0.01, 0.02, 0.02, 0.04)  # year 3 holds year 2; never mixed with house row
    assert g.rate(10) == 0.04  # last value held
    assert all(s.prov.resolution_level == "type" for s in g.rates)
    years = [x.year_index for x in a.resolved if x.field == "market_rent_growth"]
    assert years == [1, 2, 4]
    assert a.opex_growth.values() == (0.03,)


def test_missing_required_field_raises_v_in_33(make_library, module_factory):
    rows = [r for r in HOUSE if r["field"] != "discount_rate"]
    lib = make_library(rows, CATALOG)
    with pytest.raises(AssumptionResolutionError) as ei:
        library.resolve(office(), module_factory(), AS_OF, library=lib)
    flags = ei.value.flags
    assert [(f.rule_code, f.severity.value, f.field) for f in flags] == [("V-IN-33", "fail", "assumptions.discount_rate")]
    # a field the module requires but the catalog marks optional (ti_new) also fails
    lib2 = make_library(HOUSE, CATALOG)
    with pytest.raises(AssumptionResolutionError) as ei2:
        library.resolve(office(), module_factory(required_fields=("ti_new",)), AS_OF, library=lib2)
    assert {f.field for f in ei2.value.flags} == {"assumptions.unit_types.office.ti_new"}
    # a type-specific required field that does not apply to office is not required
    assert library.resolve(office(), module_factory(), AS_OF, library=lib2).stab_months is None
    # multifamily needs stab_months
    mf = PropertyFacts(property_name="m", property_type="multifamily", nra_sf=1, quality_score=3)
    with pytest.raises(AssumptionResolutionError) as ei3:
        library.resolve(mf, module_factory(key="multifamily", unit_types=("1br",)), AS_OF, library=lib2)
    assert {f.field for f in ei3.value.flags} == {"assumptions.stab_months"}
    # assumptions_as_of hides rows newer than the cutoff (reproducibility)
    with pytest.raises(AssumptionResolutionError):
        library.resolve(office(), module_factory(), AS_OF, library=lib2, assumptions_as_of=date(2026, 1, 1))


def test_market_rent_precedence(make_library, office_module):
    rows = HOUSE + [
        {"property_type": "office", "field": "market_rent", "base": "99", "unit": "usd_psf_year"},  # sector overall
        {"property_type": "office", "unit_type": "office", "field": "market_rent", "low": "28", "base": "32", "high": "36", "unit": "usd_psf_year"},
        {"property_type": "office", "unit_type": "suite", "field": "market_rent", "base": "2.5", "unit": "usd_kw_month"},
    ]
    lib = make_library(rows, CATALOG)
    a = library.resolve(office(), office_module, AS_OF, library=lib, unit_types=("office", "suite", "retail"))
    assert a.unit_types["office"].market_rent.value == 32.0
    assert a.unit_types["suite"].market_rent.value == 30.0 and a.unit_types["suite"].market_rent.unit == "usd_kw_year"
    # commercial: no unit-type row, so the sector-market row (blank unit type) applies (2026-11-24)
    assert a.unit_types["retail"].market_rent.value == 99.0
    b = library.resolve(office(), office_module, AS_OF, library=make_library(HOUSE, CATALOG), unit_types=("retail",))
    assert b.unit_types["retail"].market_rent is None  # no row at all: not a V-IN-33 failure
    cb = office().cbsa_code
    geo_rows = HOUSE + [
        {"property_type": "office", "cbsa_code": cb, "field": "market_rent", "base": "60", "unit": "usd_psf_year"},
        {"property_type": "office", "field": "market_rent", "base": "50", "unit": "usd_psf_year"},
        {"property_type": "office", "unit_type": "retail", "field": "market_rent", "base": "30", "unit": "usd_psf_year"},
        {"field": "market_rent", "base": "99", "unit": "usd_psf_year"},  # house-wide: never market rent
    ]
    c = library.resolve(office(), office_module, AS_OF, library=make_library(geo_rows, CATALOG), unit_types=("retail", "office"))
    # geography first (2026-11-25, user): the CBSA sector row beats a national unit-type row
    assert c.unit_types["retail"].market_rent.value == 60.0
    assert c.unit_types["retail"].market_rent.prov.resolution_level == "type+cbsa"
    assert c.unit_types["office"].market_rent.value == 60.0  # no office row: the CBSA sector row beats the national one
    h = library.resolve(office(), office_module, AS_OF, library=make_library(HOUSE + geo_rows[-1:], CATALOG),
                        unit_types=("office",))
    assert h.unit_types["office"].market_rent is None

    def src(v, unit="usd_psf_year", st="rent_roll"):
        return Sourced[float](value=v, unit=unit, prov=Provenance(source_type=st))

    appr = MarketRentEntry(unit_type="office", rent=src(30.0, st="appraisal"))
    growth = GrowthSchedule(rates=(src(0.10, "rate", "library"), src(0.05, "rate", "library")))
    full = dict(
        as_of=date(2026, 8, 15),
        override=src(40.0, st="override"),
        library=a.unit_types["office"].market_rent,
        appraisal=appr,
        appraisal_date=date(2024, 8, 15),
        growth=growth,
        rent_roll_market=src(29.0),
        recent_in_place=src(28.0),
        all_in_place=src(27.0),
    )
    order = ["override", "library", "appraisal_grown", "rent_roll_market", "recent_in_place", "all_in_place"]
    drop = {"override": "override", "library": "library", "appraisal_grown": "appraisal",
            "rent_roll_market": "rent_roll_market", "recent_in_place": "recent_in_place"}
    kw = dict(full)
    results = []
    for step in order:
        res = library.market_rent("office", **kw)
        results.append(res)
        assert res.step == step
        if step in drop:
            kw[drop[step]] = None
    assert [r.value.value for r in results][:2] == [40.0, 32.0]
    assert results[2].value.value == pytest.approx(30.0 * 1.10 * 1.05)  # two full years from d0
    assert [f.rule_code for r in results for f in r.flags] == ["V-IN-35", "V-IN-36", "V-IN-36"]
    assert [r.value.value for r in results][3:] == [29.0, 28.0, 27.0]
    # monthly appraisal rents are annualised
    mf = library.market_rent(
        "1br", as_of=date(2024, 8, 15), appraisal=MarketRentEntry(unit_type="1br", rent=src(1500, "usd_unit_month", "appraisal")),
        appraisal_date=date(2024, 8, 15),
    )
    assert mf.value.value == 18000 and mf.value.unit == "usd_unit_year"
    with pytest.raises(AssumptionResolutionError) as ei:
        library.market_rent("office", as_of=AS_OF)
    assert ei.value.flags[0].rule_code == "V-IN-33"


def test_stale_and_placeholder_flags(make_library, office_module):
    rows = [r for r in HOUSE if r["field"] not in ("discount_rate", "reserve_rate", "credit_loss_pct")] + [
        {"field": "discount_rate", "base": "0.08", "unit": "rate", "source_quality": "1", "as_of": "2026-06-30"},  # placeholder
        {"field": "reserve_rate", "base": "0.25", "unit": "usd_psf", "source_quality": "1", "as_of": "2026-06-30"},  # placeholder, not sensitive
        {"field": "credit_loss_pct", "base": "0.01", "unit": "rate", "as_of": "2025-06-30"},  # stale (15 months)
        {"property_type": "office", "unit_type": "office", "field": "market_rent", "base": "30", "unit": "usd_psf_year", "source_quality": "1"},
    ]
    lib = make_library(rows, CATALOG)
    res = library.resolve_with_flags(office(), office_module, AS_OF, library=lib)
    got = {(f.rule_code, f.severity.value, f.field) for f in res.flags}
    assert got == {
        ("V-IN-34", "warn", "assumptions.discount_rate"),
        ("V-IN-34", "warn", "assumptions.credit_loss_pct"),
        ("V-IN-34", "warn", "assumptions.unit_types.office.market_rent"),
    }
    stale = next(f for f in res.flags if f.field == "assumptions.credit_loss_pct")
    assert stale.observed == pytest.approx(15.0) and stale.threshold == 12.0
    assert stale.locator.startswith("assumptions.csv row ")
    # provenance carries source quality for the Summary-tab placeholder count (H.1)
    assert res.assumptions.reserve_rate.prov.source_quality == 1
    # catalog bounds breach -> V-IN-37 fail; strict resolve raises
    lib2 = make_library([r for r in HOUSE if r["field"] != "discount_rate"] + [{"field": "discount_rate", "base": "0.25", "unit": "rate"}], CATALOG)
    res2 = library.resolve_with_flags(office(), office_module, AS_OF, library=lib2)
    assert [(f.rule_code, f.severity.value) for f in res2.flags] == [("V-IN-37", "fail")]
    with pytest.raises(AssumptionResolutionError):
        library.resolve(office(), office_module, AS_OF, library=lib2)


# ---------------------------------------------------------------- golden and shipped data


REPO = Path(__file__).resolve().parents[2]
SHARED = REPO / "tests" / "golden" / "_shared"
SHIPPED = REPO / "avm_data" / "reference" / "assumptions"


def test_golden_office_assumptions_match(module_factory):
    """WP5's golden engine input: its ``assumptions`` block is ``library.resolve`` output (recipe.md)."""
    ei = json.loads((REPO / "tests" / "golden" / "office_001" / "engine_input.json").read_text())
    lib = AssumptionLibrary.load(SHARED / "assumptions.csv", SHARED / "field_catalog.yaml")
    prop = PropertyFacts.model_validate(ei["property"])
    mod = module_factory(unit_types=("office", "retail", "storage"))
    res = library.resolve_with_flags(prop, mod, date.fromisoformat(ei["as_of"]), library=lib)
    assert res.assumptions == Assumptions.model_validate(ei["assumptions"])
    assert res.flags == ()


def _row_key(r: dict) -> tuple:
    return (r["property_type"], r["subtype"], r["cbsa_code"], r["state"], r["unit_type"], r["quality"],
            r["field"], r["year_index"], r["base"], r["unit"], r["source_quality"])  # fmt: skip


# The shipped library is admin placeholders (source_quality 1) except these deliberate, user-supplied rows.
# Any other non-placeholder row must be added here (and justified) or the test fails.
SHIPPED_NON_PLACEHOLDER_ROWS = {
    # office market rent $32/SF/yr, user-supplied 2026-11-20, not market-verified (source_quality 2)
    ("office", "", "", "", "office", "", "market_rent", "", "32", "usd_psf_year", "2"),
}

# Every shipped market_rent row as (property_type, unit_type) -> annual rent per resolution unit.
# A library unit-type market rent precedes the appraisal market rent (C.8 chain), so this set is pinned
# exactly: any added or changed shipped market rent must be a deliberate edit here.
# Monthly rows (usd_unit_month) resolve x12 to usd_unit_year.
SHIPPED_MARKET_RENTS = {
    ("office", "office"): 32.0,
    ("multifamily", "1br"): 18600.0, ("multifamily", "2br"): 25200.0,
    ("self_storage", "cc_small"): 1560.0, ("self_storage", "du_large"): 2280.0,
    ("seniors", "il"): 43200.0, ("seniors", "al"): 67200.0, ("seniors", "mc"): 91200.0,
    ("data_center", "wholesale"): 60.0, ("data_center", "colo"): 80.0, ("data_center", "powered_shell"): 15.0,
    ("mall", "anchor"): 6.0, ("mall", "inline"): 38.0, ("mall", "food_court"): 60.0,
}  # fmt: skip


def _shipped_rows() -> list[dict]:
    with (SHIPPED / "assumptions.csv").open() as f:
        return list(csv.DictReader(f))


@pytest.mark.parametrize(
    ("ptype", "unit_types"),
    [
        ("office", ("office",)),
        ("industrial", ("warehouse",)),
        ("retail", ("anchor", "inline")),
        ("mall", ("anchor", "inline")),
        ("data_center", ("wholesale",)),
        ("multifamily", ("1br",)),
        ("self_storage", ("cc_small",)),
        ("seniors", ("al",)),
        ("other", ("other",)),
    ],
)
def test_shipped_placeholder_library_resolves(ptype, unit_types, module_factory):
    """Shipped rows are admin placeholders (source_quality 1) apart from ``SHIPPED_NON_PLACEHOLDER_ROWS``;
    the shipped market rents are exactly ``SHIPPED_MARKET_RENTS``; every type and unit type resolves without
    a fail, and a resolved library market rent is the pinned value."""
    lib = AssumptionLibrary.load(SHIPPED / "assumptions.csv", SHIPPED / "field_catalog.yaml")
    rows = _shipped_rows()
    assert rows
    non_placeholder = {_row_key(r) for r in rows if r["source_quality"] != "1"}
    assert non_placeholder == SHIPPED_NON_PLACEHOLDER_ROWS
    mr_rows = [r for r in rows if r["field"] == "market_rent"]
    assert len(mr_rows) == len(SHIPPED_MARKET_RENTS)
    assert {(r["property_type"], r["unit_type"]) for r in mr_rows} == set(SHIPPED_MARKET_RENTS)
    prop = PropertyFacts(property_name="p", property_type=ptype, nra_sf=1000, quality_score=3)
    res = library.resolve_with_flags(
        prop, module_factory(key=ptype, unit_types=unit_types), AS_OF, library=lib, unit_types=unit_types
    )
    assert not [f for f in res.flags if f.severity.value == "fail"]
    assert {f.field for f in res.flags} >= {"assumptions.discount_rate", "assumptions.going_in_cap_rate"}
    assert set(res.assumptions.unit_types) == set(unit_types)
    for u in unit_types:
        mr = res.assumptions.unit_types[u].market_rent
        assert (mr.value if mr is not None else None) == SHIPPED_MARKET_RENTS.get((ptype, u))


def test_subtype_missing_in_market_falls_back_to_the_type_in_that_market(make_library):
    """2026-11-25, user: strip retail in Sacramento with no strip-retail row there uses retail for Sacramento,
    not strip retail nationally or retail nationally (geography ranks before subtype)."""
    from tests.reference.conftest import fake_module

    retail = fake_module(key="retail", ncreif_type="Retail", unit_types=("retail",))
    rows = HOUSE + [
        {"property_type": "retail", "field": "discount_rate", "base": "0.081", "unit": "rate"},
        {"property_type": "retail", "subtype": "strip", "field": "discount_rate", "base": "0.082", "unit": "rate"},
        {"property_type": "retail", "cbsa_code": "40900", "field": "discount_rate", "base": "0.0703", "unit": "rate"},
        {"property_type": "retail", "cbsa_code": "40900", "subtype": "power", "field": "discount_rate", "base": "0.15", "unit": "rate"},
        # a strip row in the market wins over the market's type row
        {"property_type": "retail", "field": "exit_cap_rate", "cbsa_code": "40900", "base": "0.071", "unit": "rate"},
        {"property_type": "retail", "field": "exit_cap_rate", "cbsa_code": "40900", "subtype": "strip", "base": "0.073", "unit": "rate"},
        # market rent: the national retail rent (even with a unit type, even strip) loses to retail for Sacramento
        {"property_type": "retail", "unit_type": "retail", "field": "market_rent", "base": "20", "unit": "usd_psf_year"},
        {"property_type": "retail", "subtype": "strip", "unit_type": "retail", "field": "market_rent", "base": "21", "unit": "usd_psf_year"},
        {"property_type": "retail", "cbsa_code": "40900", "field": "market_rent", "base": "30", "unit": "usd_psf_year"},
    ]
    lib = make_library(rows, CATALOG)
    p = PropertyFacts(property_name="t", property_type="retail", subtype="strip", nra_sf=10000, cbsa_code="40900",
                      state="CA", quality_score=3)
    a = library.resolve(p, retail, AS_OF, library=lib)
    assert a.discount_rate.value == 0.0703 and level_of(a, "discount_rate") == "type+cbsa"
    assert a.exit_cap_rate.value == 0.073
    rent = a.unit_types["retail"].market_rent if a.unit_types.get("retail") and a.unit_types["retail"].market_rent \
        else a.unit_market_rent["retail"]
    assert rent.value == 30 and rent.prov.resolution_level == "type+cbsa"


def test_market_rent_chain_for_leased_kernels_and_storage_has_no_roll_first_layer():
    """Plan P1 (2026-11-25): multifamily market rent is not resolved here (``build_unit_mix`` holds that precedence; see
    tests/ingest/test_market_rent_precedence.py).  Here: override, then library, then the roll."""
    from avm.contracts import MarketRentSource, Provenance, Sourced

    def src(v, unit="usd_unit_year", st="rent_roll"):
        return Sourced[float](value=v, unit=unit, prov=Provenance(source_type=st))

    kw = dict(as_of=date(2026, 8, 15), library=src(18600.0, st="library"), rent_roll_market=src(20400.0))
    assert library.market_rent("cc_small", **kw).step is MarketRentSource.LIBRARY
    ov = src(19200.0, st="override")
    assert library.market_rent("cc_small", override=ov, **kw).step is MarketRentSource.OVERRIDE
    no_lib = {k: v for k, v in kw.items() if k != "library"}
    assert library.market_rent("cc_small", **no_lib).step is MarketRentSource.RENT_ROLL_MARKET
    assert library.market_rent("cc_small", **no_lib).value.value == 20400.0