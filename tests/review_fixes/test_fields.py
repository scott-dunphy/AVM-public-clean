"""Regression tests for the field-catalog review fixes (key ``fields``).

1. V-IN-23 (opex per SF / unit) and the V-EN-13 value band read resolved fields ``opex_psf`` /
   ``opex_per_unit`` / ``value_psf`` / ``value_per_unit``; they now exist in the shipped catalog with
   placeholder rows per type, and the rules resolve and fire through the real library path.
2. Market rent: unit kernels are bounded per unit per month, leased kernels per SF per year; the
   resolver's own bounds check and V-IN-37 compare in the same units.
3. One market-rent source label set (``MarketRentSource``).
4. ``reference.config`` validates rule codes with ``re.fullmatch``.
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from avm.contracts import (
    MARKET_RENT_FROM_APPRAISAL,
    MARKET_RENT_FROM_IN_PLACE,
    EngineResult,
    FieldCatalogEntry,
    LineCode,
    MarketRentSource,
    OpexLine,
    PropertyFacts,
    Severity,
    to_catalog_unit,
)
from avm.reference import config as ref_config
from avm.reference import library
from avm.reference.library import AssumptionLibrary
from avm.validation import InputContext, run_engine, run_input

REPO = Path(__file__).resolve().parents[2]
SHIPPED = REPO / "avm_data" / "reference" / "assumptions"
GOLDEN = REPO / "tests" / "golden"
AS_OF = date(2026, 9, 30)

LEASED = ("office", "industrial", "retail", "mall", "data_center")
UNIT = ("multifamily", "self_storage", "seniors")
DEFAULT_UT = {"office": "office", "industrial": "warehouse", "retail": "inline", "mall": "inline", "data_center": "wholesale",
              "multifamily": "1br", "self_storage": "cc_small", "seniors": "al"}


def _lib() -> AssumptionLibrary:
    return AssumptionLibrary.load(SHIPPED / "assumptions.csv", SHIPPED / "field_catalog.yaml")


def _module(ptype: str):
    return SimpleNamespace(key=ptype, unit_types=(DEFAULT_UT[ptype],), required_fields=(),
                           kernel="unit" if ptype in UNIT else "leased")


def _resolve(ptype: str, **prop):
    facts = PropertyFacts(property_name="p", property_type=ptype, nra_sf=prop.pop("nra_sf", 100000), quality_score=3, **prop)
    return library.resolve_with_flags(facts, _module(ptype), AS_OF, library=_lib(), unit_types=(DEFAULT_UT[ptype],))


def _codes(flags, code):
    return [f for f in flags if f.rule_code == code]


# ---------------------------------------------------------------- 1. catalog fields and seed rows


def test_catalog_has_band_fields_with_units_and_bounds():
    cat = _lib().catalog
    want = {"opex_psf": ("usd_psf_year", LEASED), "value_psf": ("usd_psf", LEASED),
            "opex_per_unit": ("usd_unit", UNIT), "value_per_unit": ("usd_unit", UNIT)}
    for f, (unit, types) in want.items():
        e = cat.fields[f]
        assert e.unit.value == unit and e.bounds is not None and not e.required and not e.per_unit_type
        assert set(types) <= set(e.applies_to) and not set(e.applies_to) & set(UNIT if types == LEASED else LEASED)


def test_seed_rows_are_labelled_placeholders_with_bands_inside_bounds():
    cat = _lib().catalog
    with (SHIPPED / "assumptions.csv").open() as f:
        rows = [r for r in csv.DictReader(f) if r["field"] in ("opex_psf", "opex_per_unit", "value_psf", "value_per_unit")]
    seen = {(r["property_type"], r["field"]) for r in rows}
    assert seen == {(t, f) for t in LEASED for f in ("opex_psf", "value_psf")} | {(t, f) for t in UNIT for f in ("opex_per_unit", "value_per_unit")}
    for r in rows:
        assert r["source_quality"] == "1" and "placeholder" in r["source"] and "not market data" in r["source"]
        lo, base, hi = float(r["low"]), float(r["base"]), float(r["high"])
        blo, bhi = cat.fields[r["field"]].bounds
        assert blo <= lo <= base <= hi <= bhi
        assert r["unit"] == cat.fields[r["field"]].unit.value


@pytest.mark.parametrize("ptype", LEASED + UNIT)
def test_band_fields_resolve_for_every_type(ptype):
    res = _resolve(ptype, unit_count=100 if ptype in UNIT else None)
    assert not [f for f in res.flags if f.severity is Severity.FAIL]
    got = {r.field for r in res.assumptions.resolved if r.low is not None and r.high is not None}
    assert ({"opex_per_unit", "value_per_unit"} if ptype in UNIT else {"opex_psf", "value_psf"}) <= got
    assert not ({"opex_psf", "value_psf"} if ptype in UNIT else {"opex_per_unit", "value_per_unit"}) & got


# ---------------------------------------------------------------- V-IN-23 through the real library


def _opex(total: float) -> list[OpexLine]:
    return [OpexLine(code=LineCode.REAL_ESTATE_TAXES, label="taxes", base_amount=total, statement_amount=total),
            OpexLine(code=LineCode.MANAGEMENT_FEE, label="mgmt", base_amount=9e9, statement_amount=9e9, pct_of_egi=0.03)]


def test_v_in_23_office_per_sf_in_band_passes_out_of_band_warns():
    a = _resolve("office").assumptions  # office band 8-18 $/SF/yr -> warn outside [4, 27]
    ctx = dict(assumptions=a, quantity=100000.0, nra=100000.0, kernel="leased")
    assert _codes(run_input(InputContext(opex_lines=_opex(1_200_000), **ctx)), "V-IN-23") == []  # $12/SF; fee line excluded
    assert _codes(run_input(InputContext(opex_lines=_opex(2_650_000), **ctx)), "V-IN-23") == []  # $26.50 < 27
    hit = _codes(run_input(InputContext(opex_lines=_opex(3_000_000), **ctx)), "V-IN-23")
    assert [h.severity for h in hit] == [Severity.WARN] and hit[0].field == "opex_psf" and hit[0].observed == pytest.approx(30.0)
    low = _codes(run_input(InputContext(opex_lines=_opex(300_000), **ctx)), "V-IN-23")
    assert low and "per SF" in low[0].message


def test_v_in_23_multifamily_per_unit_in_band_passes_out_of_band_warns():
    a = _resolve("multifamily", nra_sf=87000, unit_count=100).assumptions  # band 4,000-10,000 -> [2,000, 15,000]
    ctx = dict(assumptions=a, quantity=100.0, nra=87000.0, kernel="unit")
    assert _codes(run_input(InputContext(opex_lines=_opex(780_000), **ctx)), "V-IN-23") == []
    hit = _codes(run_input(InputContext(opex_lines=_opex(1_600_000), **ctx)), "V-IN-23")
    assert hit and hit[0].field == "opex_per_unit" and "per unit" in hit[0].message and hit[0].observed == pytest.approx(16000)
    # a unit kernel with no unit count falls back to NRA SF: never compared to a per-unit band
    sf = dict(ctx, quantity=87000.0)
    assert _codes(run_input(InputContext(opex_lines=_opex(1_600_000), **sf)), "V-IN-23") == []


@pytest.mark.parametrize(("ptype", "opex", "qty"), [("self_storage", 170_000, 300), ("seniors", 4_780_000, 120), ("data_center", 4_200_000, 120000)])
def test_v_in_23_golden_shaped_properties_sit_inside_the_bands(ptype, opex, qty):
    unit = ptype in UNIT
    a = _resolve(ptype, nra_sf=81000 if unit else qty, unit_count=qty if unit else None).assumptions
    ctx = InputContext(assumptions=a, quantity=float(qty), nra=81000.0 if unit else float(qty), kernel="unit" if unit else "leased",
                       opex_lines=_opex(opex))
    assert _codes(run_input(ctx), "V-IN-23") == []


# ---------------------------------------------------------------- V-EN-13 value band through the real library


def _result_with_value(value: float) -> EngineResult:
    res = EngineResult.model_validate_json((GOLDEN / "office_001" / "sample_result.json").read_text())
    a = _resolve("office", nra_sf=res.inputs.property.nra_sf).assumptions
    inp = res.inputs.model_copy(update={"assumptions": res.inputs.assumptions.model_copy(update={"resolved": a.resolved}),
                                        "origination": None})
    return res.model_copy(update={"inputs": inp, "reconciliation": res.reconciliation.model_copy(update={"value": value})})


def test_v_en_13_value_per_sf_band_fires():
    # office band $100-$600/SF on 50,000 SF
    assert _codes(run_engine(_result_with_value(11_917_383.37)), "V-EN-13") == []
    hi = _codes(run_engine(_result_with_value(35_000_000)), "V-EN-13")
    assert [h.severity for h in hi] == [Severity.WARN] and hi[0].field == "value_psf" and hi[0].observed == pytest.approx(700)
    assert _codes(run_engine(_result_with_value(4_000_000)), "V-EN-13")


# ---------------------------------------------------------------- 2. market-rent units


def test_market_rent_bounds_by_unit():
    e = _lib().catalog.fields["market_rent"]
    assert e.bounds_for("usd_unit_month") == (0.0, 25000.0)
    assert e.bounds_for("usd_psf_year") == (0.0, 2500.0)
    assert e.bounds_for("usd_kw_month") == (0.0, 1000.0)
    assert e.bounds_for("usd_psf") == e.bounds  # no per-unit entry: the envelope
    assert FieldCatalogEntry(unit="rate", bounds=(0, 1)).bounds_for("usd_unit_month") == (0, 1)
    assert to_catalog_unit(120_000.0, "usd_unit_year") == (10_000.0, "usd_unit_month")
    assert to_catalog_unit(32.0, "usd_psf_year") == (32.0, "usd_psf_year")


MF_CATALOG = """
market_rent: {unit: usd_psf_year, direction: higher_better, applies_to: [all], per_unit_type: true, required: true, bounds: [0.0, 25000.0], bounds_by_unit: {usd_psf_year: [0.0, 2500.0], usd_unit_month: [0.0, 25000.0]}}
"""


@pytest.fixture
def mf_library(tmp_path):
    cols = ("property_type", "subtype", "cbsa_code", "state", "unit_type", "quality", "field", "year_index",
            "low", "base", "high", "unit", "source", "as_of", "source_quality", "notes")

    def _m(rent: float, unit: str = "usd_unit_month"):
        p = tmp_path / "assumptions.csv"
        with p.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
            w.writeheader()
            w.writerow({c: "" for c in cols} | {"property_type": "multifamily", "unit_type": "1br", "field": "market_rent",
                                                 "base": str(rent), "unit": unit, "source": "t", "as_of": "2026-06-30",
                                                 "source_quality": "3"})
        c = tmp_path / "field_catalog.yaml"
        c.write_text(MF_CATALOG)
        return AssumptionLibrary.load(p, c)

    return _m


def _bound_flags(lib, rent):
    """(resolver V-IN-37 fails, validation V-IN-37 hits) for one apartment monthly rent."""
    from avm.contracts import Assumptions, UnitTypeAssumptions

    r = library._Resolver(lib, PropertyFacts(property_name="p", property_type="multifamily", nra_sf=1000, unit_count=10, quality_score=3),
                          AS_OF, None, 12.0)
    got = r.sourced("market_rent", "1br", "assumptions.unit_types.1br.market_rent")
    assert got[0].unit == "usd_unit_year" and got[0].value == pytest.approx(rent * 12)
    resolver = [f for f in r.flags if f.rule_code == "V-IN-37"]
    a = Assumptions.model_construct(resolved=tuple(r.resolved), unit_types={"1br": UnitTypeAssumptions(unit_type="1br", market_rent=got[0])},
                                    unit_market_rent={"1br": got[0]}, extra={})
    rule = _codes(run_input(InputContext(assumptions=a, catalog=lib.catalog)), "V-IN-37")
    return resolver, rule


@pytest.mark.parametrize("rent", [1550.0, 9000.0, 24999.0, 25000.0])
def test_apartment_rent_inside_monthly_bound_passes_both_checks(mf_library, rent):
    # 9,000/month annualises to 108,000: the old V-IN-37 (annual vs [0, 100000]) failed it while the resolver passed it
    resolver, rule = _bound_flags(mf_library(rent), rent)
    assert resolver == [] and rule == []


@pytest.mark.parametrize("rent", [25001.0, 30000.0])
def test_apartment_rent_above_monthly_bound_fails_both_checks(mf_library, rent):
    resolver, rule = _bound_flags(mf_library(rent), rent)
    assert [f.severity for f in resolver] == [Severity.FAIL] and "usd_unit_month" in resolver[0].message
    assert [h.severity for h in rule] == [Severity.FAIL]
    assert rule[0].observed == pytest.approx(rent) and "usd_unit_month" in rule[0].message


def test_leased_market_rent_stays_per_sf_per_year(tmp_path):
    from avm.contracts import Assumptions, UnitTypeAssumptions

    p = tmp_path / "a.csv"
    p.write_text("property_type,subtype,cbsa_code,state,unit_type,quality,field,year_index,low,base,high,unit,source,as_of,source_quality,notes\n"
                 "office,,,,office,,market_rent,,,3000,,usd_psf_year,t,2026-06-30,3,\n")
    c = tmp_path / "c.yaml"
    c.write_text(MF_CATALOG)
    lib = AssumptionLibrary.load(p, c)
    r = library._Resolver(lib, PropertyFacts(property_name="p", property_type="office", nra_sf=1000, quality_score=3), AS_OF, None, 12.0)
    got = r.sourced("market_rent", "office", "assumptions.unit_types.office.market_rent")
    assert got[0].value == 3000 and [f.rule_code for f in r.flags] == ["V-IN-37"]  # $3,000/SF/yr > 2,500
    a = Assumptions.model_construct(resolved=tuple(r.resolved), unit_types={"office": UnitTypeAssumptions(unit_type="office", market_rent=got[0])},
                                    unit_market_rent={}, extra={})
    hit = _codes(run_input(InputContext(assumptions=a, catalog=lib.catalog)), "V-IN-37")
    assert hit and hit[0].observed == 3000


def test_shipped_unit_kernel_market_rents_resolve_without_bound_flags():
    for ptype in UNIT:
        res = _resolve(ptype, unit_count=100)
        assert not _codes(res.flags, "V-IN-37")
        ctx = InputContext(assumptions=res.assumptions, catalog=_lib().catalog)
        assert not _codes(run_input(ctx), "V-IN-37")


# ---------------------------------------------------------------- 3. market-rent source labels


def test_market_rent_source_labels_are_one_set():
    assert {s.value for s in MARKET_RENT_FROM_IN_PLACE} == {"recent_in_place", "all_in_place", "in_place"}
    assert {s.value for s in MARKET_RENT_FROM_APPRAISAL} == {"appraisal_grown", "appraisal"}
    from avm.contracts import Provenance, Sourced

    src = Sourced[float](value=28.0, unit="usd_psf_year", prov=Provenance(source_type="rent_roll"))
    steps = [library.market_rent("o", as_of=AS_OF, recent_in_place=src).step, library.market_rent("o", as_of=AS_OF, all_in_place=src).step]
    assert steps == [MarketRentSource.RECENT_IN_PLACE, MarketRentSource.ALL_IN_PLACE]
    # every in-place label the producers emit (library steps, ingest's "in_place") still raises V-IN-36, nothing else does
    for lab in ("recent_in_place", "all_in_place", "in_place"):
        assert _codes(run_input(InputContext(market_rent_source={"1BR": lab})), "V-IN-36")
    for lab in ("library", "rent_roll_market", "override", "in_place_recent", "in_place_all"):
        assert not _codes(run_input(InputContext(market_rent_source={"1BR": lab})), "V-IN-36")
    assert _codes(run_input(InputContext(market_rent_source={"1BR": MarketRentSource.APPRAISAL_GROWN})), "V-IN-35")


# ---------------------------------------------------------------- 4. rule-code keys use fullmatch


def test_config_rule_code_keys_fullmatch():
    assert ref_config.from_dict({"validation": {"V-IN-01": {}}})
    for bad in ("V-IN-01\n", "V-IN-01x2", "V-IN-011"):
        with pytest.raises(ref_config.ConfigError):
            ref_config.from_dict({"validation": {bad: {}}})


@pytest.mark.parametrize("quality", [1.0, 5.0])
@pytest.mark.parametrize("ptype", UNIT)
def test_positioned_monthly_rent_at_a_band_end_is_not_outside_its_range(ptype, quality):
    """Quality 1/5 positions the rent exactly on low/high: the x12 / 12 round trip must not push it outside."""
    facts = PropertyFacts(property_name="p", property_type=ptype, nra_sf=1000, unit_count=100, quality_score=quality)
    res = library.resolve_with_flags(facts, _module(ptype), AS_OF, library=_lib(), unit_types=(DEFAULT_UT[ptype],))
    assert not _codes(run_input(InputContext(assumptions=res.assumptions, catalog=_lib().catalog)), "V-IN-37")


def test_non_round_monthly_rent_on_its_band_ends(tmp_path):
    from avm.contracts import Assumptions, UnitTypeAssumptions

    p = tmp_path / "a.csv"
    p.write_text("property_type,subtype,cbsa_code,state,unit_type,quality,field,year_index,low,base,high,unit,source,as_of,source_quality,notes\n"
                 "multifamily,,,,1br,,market_rent,,1234.57,1500.01,1777.77,usd_unit_month,t,2026-06-30,3,\n")
    c = tmp_path / "c.yaml"
    c.write_text(MF_CATALOG)
    lib = AssumptionLibrary.load(p, c)
    for q in (1.0, 5.0):
        r = library._Resolver(lib, PropertyFacts(property_name="p", property_type="multifamily", nra_sf=1000, unit_count=10,
                                                 quality_score=q), AS_OF, None, 12.0)
        got = r.sourced("market_rent", "1br", "assumptions.unit_types.1br.market_rent")
        a = Assumptions.model_construct(resolved=tuple(r.resolved), unit_types={"1br": UnitTypeAssumptions(unit_type="1br", market_rent=got[0])},
                                        unit_market_rent={"1br": got[0]}, extra={})
        assert not _codes(run_input(InputContext(assumptions=a, catalog=lib.catalog)), "V-IN-37")
