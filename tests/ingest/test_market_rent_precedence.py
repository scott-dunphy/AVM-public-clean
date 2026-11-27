"""Unit-kernel market rent precedence (docs/MARKET_RENT_PLAN.md phase P1, 2026-11-25).

Unit kernels (multifamily, self storage, seniors; user decision 2026-11-25, reversing plan Q3): rent roll market rent >
appraisal grown by the rent index (toggle on) > library unit-type row > in-place.  An analyst override of market rent is
ignored on every unit kernel (V-IN-54).  Every unit-kernel row carries its source (plan Q15).
"""

from __future__ import annotations

from datetime import date

import yaml

from avm.contracts import MarketRentBasis, MarketRentSource, PropertyYaml, PropertyType, RentBasis, RentRollRow, UnitTypeRow
from avm.engine.types import registry
from avm.ingest.assemble import property_facts
from avm.ingest.rent_roll import build_unit_mix
from avm.ingest.type_facts import TYPE_FACTS
from avm.reference.library import resolve_with_flags
from tests.integration.pipeline import _library
from tests.ingest.helpers import GOLDEN, LABEL, assemble, make_data_root, manifest
from tests.ingest.test_overrides import GOOD

MF_1BR = "MF-1BR,VARIOUS,45000,1500,unit_month,,,1br,60,57,1550,,,,,"


def _library_assumptions(loan_id: str, unit_types: list[str]):
    man = manifest()
    py = PropertyYaml.model_validate(yaml.safe_load((GOLDEN / loan_id / "property.yaml").read_text()))
    module = registry.get(py.property_type)
    return resolve_with_flags(property_facts(py), module, man.as_of, library=_library(), unit_types=unit_types,
                              assumptions_as_of=man.assumptions_as_of).assumptions


def _assemble_mf(tmp_path, *, overrides=None, roll_edit=None):
    """Golden multifamily_001 (library 1br $1,550 and 2br $2,100 a month; the golden roll prints the same figures)."""
    root = make_data_root(tmp_path, "multifamily_001")
    if roll_edit is not None:
        rr = root / "batches" / LABEL / "rent_roll" / "multifamily_001.csv"
        rr.write_text(roll_edit(rr.read_text()))
    lib = _library_assumptions("multifamily_001", ["1br", "2br"])
    return assemble(root, "multifamily_001", lib, None, overrides=overrides)


def _assemble_unit(tmp_path, loan_id, unit_types, *, overrides=None, roll_edit=None):
    """A unit-kernel golden (storage_001, seniors_001 or multifamily_001) assembled with its library row."""
    root = make_data_root(tmp_path, loan_id)
    if roll_edit is not None:
        rr = root / "batches" / LABEL / "rent_roll" / f"{loan_id}.csv"
        rr.write_text(roll_edit(rr.read_text()))
    lib = _library_assumptions(loan_id, unit_types)
    return assemble(root, loan_id, lib, None, overrides=overrides)


def _mix(inp):
    return {u.unit_type: u for u in inp.unit_mix}


def _unit_row(suite, unit_type, units, occupied, mkt):
    return RentRollRow(suite_id=suite, tenant_name="VARIOUS", area_sf=units * 500.0, rent_psf=1000.0,
                       rent_basis=RentBasis.UNIT_MONTH, unit_type=unit_type, unit_count=units, occupied_units=occupied,
                       market_rent=mkt)


def test_an_override_never_changes_multifamily_market_rent(tmp_path):
    """2026-11-25 (user): multifamily market rent has no override or edit layer. The roll's figure wins over an
    override, and an override does not stand in for the library when the roll prints nothing."""
    inp, _ = _assemble_mf(tmp_path, overrides=[{**GOOD, "field": "unit_types.1br.market_rent", "value": 20400.0}])
    one = _mix(inp)["1br"]
    assert one.market_monthly == 1550.0 and one.market_source is MarketRentSource.RENT_ROLL_MARKET
    assert _mix(inp)["2br"].market_monthly == 2100.0

    blank = lambda t: t.replace(MF_1BR, MF_1BR.replace(",1550,", ","))  # the roll prints no market rent for 1br
    inp, _ = _assemble_mf(tmp_path / "blank", overrides=[{**GOOD, "field": "unit_types.1br.market_rent", "value": 20400.0}],
                          roll_edit=blank)
    one = _mix(inp)["1br"]
    assert one.market_monthly == 1550.0 and one.market_source is MarketRentSource.LIBRARY  # library, not the override


def test_rent_roll_market_rent_beats_a_matching_library_row(tmp_path):
    """Multifamily: the roll's printed $1,700 beats the library's $1,550 for 1br."""
    inp, _ = _assemble_mf(tmp_path, roll_edit=lambda t: t.replace(MF_1BR, MF_1BR.replace(",1550,", ",1700,")))
    one = _mix(inp)["1br"]
    assert one.market_monthly == 1700.0
    assert one.market_source is MarketRentSource.RENT_ROLL_MARKET
    assert one.market_note == "rent roll, 60 of 60 units"


def test_multifamily_rows_carry_the_source_and_the_dump_shows_it(tmp_path):
    inp, _ = _assemble_mf(tmp_path)
    assert {u.market_source for u in inp.unit_mix} == {MarketRentSource.RENT_ROLL_MARKET}
    assert inp.model_dump(mode="json")["unit_mix"][0]["market_source"] == "rent_roll_market"


def test_rent_roll_market_rent_beats_the_library_for_self_storage():
    """2026-11-25 (user): self storage takes the roll first, as multifamily.  The roll's $170 beats the library's $130; the
    rows carry the source and the note (plan Q15, reversed)."""
    lib = _library_assumptions("storage_001", ["cc_small", "du_large"])
    rows = [_unit_row("S-1", "cc_small", 10, 9, 170.0), _unit_row("S-2", "du_large", 5, 5, 0.0)]
    mix = build_unit_mix(rows, TYPE_FACTS[PropertyType.SELF_STORAGE], lib)
    by = {r.unit_type: r for r in mix.rows}
    assert by["cc_small"].market_monthly == 170.0 and mix.market_source["cc_small"] == "rent_roll_market"
    assert by["cc_small"].market_source is MarketRentSource.RENT_ROLL_MARKET
    assert by["cc_small"].market_note == "rent roll, 10 of 10 units"
    # a printed zero is not a market rent: the library row applies, as for multifamily
    assert by["du_large"].market_monthly == 190.0 and by["du_large"].market_source is MarketRentSource.LIBRARY


def test_rent_roll_market_rent_beats_the_library_for_seniors():
    """2026-11-25 (user): seniors housing takes the roll first, as multifamily."""
    lib = _library_assumptions("seniors_001", ["il", "al"])
    rows = [_unit_row("SN-1", "il", 40, 36, 3700.0), _unit_row("SN-2", "al", 60, 51, 0.0)]
    mix = build_unit_mix(rows, TYPE_FACTS[PropertyType.SENIORS], lib)
    by = {r.unit_type: r for r in mix.rows}
    assert by["il"].market_monthly == 3700.0 and by["il"].market_source is MarketRentSource.RENT_ROLL_MARKET
    assert by["al"].market_source is MarketRentSource.LIBRARY


def test_storage_and_seniors_take_the_indexed_appraisal_between_the_roll_and_the_library():
    """Toggle on: the indexed appraisal figure sits after the roll and before the library for every unit kernel."""
    lib = _library_assumptions("storage_001", ["cc_small"])
    basis = MarketRentBasis(base_value=125.0, base_unit="usd_unit_month", base_date=date(2025, 7, 1),
                            growth_to=date(2026, 1, 1), growth_factor=1.02, series_source="upload",
                            cut="uploaded CBSA 16984")
    indexed = {"cc_small": (125.0 * 1.02, basis)}
    no_roll = build_unit_mix([_unit_row("S-1", "cc_small", 10, 9, None)], TYPE_FACTS[PropertyType.SELF_STORAGE], lib,
                             indexed=indexed)
    assert no_roll.market_source["cc_small"] == MarketRentSource.APPRAISAL_INDEXED.value
    assert no_roll.basis["cc_small"] == basis


def test_an_override_of_storage_market_rent_is_ignored_and_flagged(tmp_path):
    """2026-11-25 (user): an override of unit-kernel market rent is ignored for self storage as for multifamily: the
    roll's figure is used and V-IN-54 names the override."""
    rr = lambda t: t.replace(",130,", ",170,")  # the roll prints $170 for cc_small
    inp, flags = _assemble_unit(tmp_path, "storage_001", ["cc_small", "du_large"],
                                overrides=[{**GOOD, "field": "unit_types.cc_small.market_rent", "value": 9000.0}],
                                roll_edit=rr)
    one = _mix(inp)["cc_small"]
    assert one.market_monthly == 170.0 and one.market_source is MarketRentSource.RENT_ROLL_MARKET
    v54 = [f for f in flags if f.rule_code == "V-IN-54"]
    assert len(v54) == 1 and "cc_small" in v54[0].message


def test_printed_zero_market_rent_falls_back_to_the_library_with_a_warning(tmp_path):
    """Plan 2.3 and V-IN-49: a printed zero is not a market rent; the library row applies and the warning names it."""
    inp, flags = _assemble_mf(tmp_path, roll_edit=lambda t: t.replace(MF_1BR, MF_1BR.replace(",1550,", ",0,")))
    one = _mix(inp)["1br"]
    assert one.market_monthly == 1550.0 and one.market_source is MarketRentSource.LIBRARY
    v49 = [f for f in flags if f.rule_code == "V-IN-49"]
    assert len(v49) == 1 and "1br" in v49[0].message and "library" in v49[0].message
    assert v49[0].severity.value == "warn"


def test_rent_roll_date_is_named_in_the_note():
    mix = build_unit_mix([_unit_row("MF-1", "1br", 60, 57, 1700.0)], TYPE_FACTS[PropertyType.MULTIFAMILY], None, rent_roll_date=date(2026, 9, 30))
    assert mix.rows[0].market_note == "rent roll dated 2026-09-30, 60 of 60 units"


def test_a_roll_rent_far_from_in_place_warns_v_in_50_and_is_still_used(tmp_path):
    """1br in-place $1,500, roll asks $2,600: ratio 1.73 is outside 0.70 to 1.50. The figure is still used."""
    inp, flags = _assemble_mf(tmp_path, roll_edit=lambda t: t.replace(MF_1BR, MF_1BR.replace(",1550,", ",2600,")))
    assert _mix(inp)["1br"].market_monthly == 2600.0
    v50 = [f for f in flags if f.rule_code == "V-IN-50"]
    assert len(v50) == 1 and v50[0].severity.value == "warn" and "1br" in v50[0].message
    assert not [f for f in flags if f.rule_code == "V-IN-50" and "2br" in f.message]



def test_v_in_37_does_not_check_an_ignored_multifamily_override(tmp_path):
    """Multifamily: an override of market rent is ignored, so it is not range-checked (V-IN-37): $40,000 a year is far
    outside the library's $1,450 to $1,650 a month, and no V-IN-37 is raised for it."""
    _, flags = _assemble_mf(tmp_path, overrides=[{**GOOD, "field": "unit_types.1br.market_rent", "value": 40000.0}])
    assert not [f for f in flags if f.rule_code == "V-IN-37" and "market_rent" in f.message]


def test_valuation_page_does_not_show_an_ignored_multifamily_override_as_used(tmp_path):
    from types import SimpleNamespace

    from avm.web.assumptions_used import assumption_rows

    inp, _ = _assemble_mf(tmp_path, overrides=[{**GOOD, "field": "unit_types.1br.market_rent", "value": 20400.0}])
    rows = assumption_rows(SimpleNamespace(inputs=inp))
    mr = [r for r in rows if r["unit_type"] == "1br" and "market_rent" in r["field"]]
    assert all(r["value"] != 1700.0 for r in mr)
    assert any("not used" in r["field"] and r["value"] is None for r in mr)
    used = [r for r in rows if r["field"] == "market_rent used (unit mix)" and r["unit_type"] == "1br"]
    assert used and used[0]["value"] == 1550.0 and used[0]["source"] == "rent_roll_market"


def test_v_in_49_is_one_warning_per_unit_type_with_the_unit_count(tmp_path):
    """2026-11-25 review: a roll with hundreds of per-unit rows wrote one warning per row.  Now one per unit type, with
    the units that print no usable rent, and the source actually used: the roll's average of the other units, or the
    library."""
    lib = _library_assumptions("multifamily_001", ["1br", "2br"])
    rows = [_unit_row("A", "1br", 260, 250, 1700.0), _unit_row("B", "1br", 40, 38, 0.0),
            _unit_row("C", "2br", 10, 9, 0.0)]
    mix = build_unit_mix(rows, TYPE_FACTS[PropertyType.MULTIFAMILY], lib)
    assert len(mix.market_warnings) == 2
    by = dict(mix.market_warnings)
    assert by["1br"].startswith("40 of 300 1br units print no usable market rent")
    assert by["1br"].endswith("; average of the other 260 used")
    assert by["2br"].startswith("10 of 10 2br units print no usable market rent")
    assert by["2br"].endswith("; library used")
    assert {u.unit_type: u.market_monthly for u in mix.rows} == {"1br": 1700.0, "2br": 2100.0}


def test_unit_market_bounds_use_the_monthly_bounds_by_unit_only_when_given():
    """2026-11-25 review: the monthly bounds come from bounds_by_unit usd_unit_month; a generic ``bounds`` (another
    unit's range) is not used for a unit-kernel rent."""
    from avm.contracts import FieldCatalog
    from avm.contracts.library import FieldCatalogEntry
    from avm.ingest.assemble import _unit_market_bounds
    from avm.ingest.rent_roll import UNIT_MARKET_RENT_MONTHLY_BOUNDS

    base = dict(unit="usd_psf_year", direction="higher_better", applies_to=["all"], per_unit_type=True, required=True)
    generic_only = FieldCatalog(fields={"market_rent": FieldCatalogEntry(**base, bounds=(0.0, 2500.0))})
    assert _unit_market_bounds(generic_only) == UNIT_MARKET_RENT_MONTHLY_BOUNDS
    with_monthly = FieldCatalog(fields={"market_rent": FieldCatalogEntry(
        **base, bounds=(0.0, 2500.0), bounds_by_unit={"usd_unit_month": (0.0, 9000.0)})})
    assert _unit_market_bounds(with_monthly) == (0.0, 9000.0)
    assert _unit_market_bounds(None) == UNIT_MARKET_RENT_MONTHLY_BOUNDS


def test_v_in_50_reads_both_band_edges_from_the_config(tmp_path):
    """2026-11-25 review: the lower edge was hard-coded at 0.70.  A ratio of 0.80 is inside the default band (0.70 to
    1.50) and outside a configured lower edge of 0.90; the upper edge is still the rule's threshold."""
    from avm.contracts import Config, RuleSetting
    from avm.validation.context import InputContext
    from avm.validation.registry import RULES, RuleParams

    row = UnitTypeRow(unit_type="1br", units=60, occupied=57, in_place_monthly=1000.0, market_monthly=800.0,
                      sf_per_unit=750.0, market_source=MarketRentSource.RENT_ROLL_MARKET)
    ctx = InputContext(unit_mix=[row])
    check = RULES["V-IN-50"].check
    assert check(ctx, RuleParams(threshold=1.50, config=Config())) == []
    cfg = Config().model_copy(update={"validation": {"V-IN-50": RuleSetting(threshold_low=0.90)}})
    hits = check(ctx, RuleParams(threshold=1.50, config=cfg))
    assert len(hits) == 1 and "band 0.90 to 1.50" in hits[0].message
    assert "V-IN-50" in RULES and RuleSetting().threshold_low is None


def test_an_ignored_multifamily_override_raises_v_in_54_as_a_warning(tmp_path):
    """2026-11-25 review: the override is dropped by design, but not silently.  V-IN-54 (warn) names it; the figure
    used is still the roll's."""
    inp, flags = _assemble_mf(tmp_path, overrides=[{**GOOD, "field": "unit_types.1br.market_rent", "value": 20400.0}])
    assert _mix(inp)["1br"].market_monthly == 1550.0  # the library figure (the golden roll prints it); the override is ignored
    v54 = [f for f in flags if f.rule_code == "V-IN-54"]
    assert len(v54) == 1 and v54[0].severity.value == "warn"
    assert "1br" in v54[0].message and "the rent roll, the indexed appraisal or the library" in v54[0].message


def test_indexed_appraisal_rent_sits_between_the_roll_and_the_library_for_multifamily(tmp_path):
    """Plan P4 (toggle on): roll market rent beats the indexed appraisal figure, which beats the library. With no roll
    figure the indexed figure is used and its basis is written; the roll figure still wins over it."""
    from avm.contracts import MarketRentBasis

    lib = _library_assumptions("multifamily_001", ["1br", "2br"])
    basis = MarketRentBasis(base_value=1900.0, base_unit="usd_unit_month", base_date=date(2025, 7, 1),
                            growth_to=date(2026, 1, 1), growth_factor=1.02, series_source="upload",
                            cut="uploaded CBSA 16984")
    indexed = {"1br": (1900.0 * 1.02, basis)}
    rows_roll = [_unit_row("S1", "1br", 60, 57, 1700.0)]
    rows_none = [_unit_row("S1", "1br", 60, 57, None)]
    facts = TYPE_FACTS[PropertyType.MULTIFAMILY]
    with_roll = build_unit_mix(rows_roll, facts, lib, indexed=indexed)
    assert with_roll.market_source["1br"] == MarketRentSource.RENT_ROLL_MARKET.value
    no_roll = build_unit_mix(rows_none, facts, lib, indexed=indexed)
    assert no_roll.market_source["1br"] == MarketRentSource.APPRAISAL_INDEXED.value
    row = next(r for r in no_roll.rows if r.unit_type == "1br")
    assert row.market_monthly == 1900.0 * 1.02 and row.market_source is MarketRentSource.APPRAISAL_INDEXED
    assert no_roll.basis["1br"] == basis
    # toggle off (no indexed figure): the library, as before
    off = build_unit_mix(rows_none, facts, lib)
    assert off.market_source["1br"] == MarketRentSource.LIBRARY.value
