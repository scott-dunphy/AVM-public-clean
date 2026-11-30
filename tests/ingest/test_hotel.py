"""Hotel inputs from the loan package's hotel section (2026-11-27): the hotel_keys row, the hotel rules, and the cash
flow that follows (room revenue once, no tenant mechanics, fees on their own lines, the reserve deducted once).
Synthetic data only (``tests/ingest/hotel_fixtures.py``)."""

from __future__ import annotations

import json
from datetime import date

import pytest
import yaml

from avm.cli.batch import load_hotel
from avm.contracts import (
    Config,
    LineCode,
    LoanRow,
    PropertyType,
    PropertyYaml,
    ResolvedAssumption,
    Severity,
)
from avm.engine.run import value_loan
from avm.ingest import build_engine_input, standardize
from avm.ingest.assemble import AssemblyError
from avm.ingest.package import PackageError, import_package, parse_package
from avm.validation.review_gate import review_status, serious_flags
from tests.ingest import hotel_fixtures as hx
from tests.ingest.helpers import LABEL, catalog, manifest
from tests.types.conftest import assumptions, sched

AS_OF = date(2026, 9, 30)


def _assumptions(**over):
    kw = dict(discount_rate=0.105, going_in_cap_rate=0.085, exit_cap_rate=0.09, stabilized_occupancy=0.76,
              general_vacancy_pct=0.0, credit_loss_pct=0.0, stab_months=12, rate_growth=sched(0.03), reserve_rate=900.0)
    kw.update(over)
    return assumptions(**kw)


def _assemble(tmp_path, pkg: dict | None = None, *, assumptions_=None, cfg: Config | None = None, tables_extra=None,
              manifest_=None, series=None, overrides=None):
    root = tmp_path / "avm_data"
    import_package(root, LABEL, json.dumps(pkg or hx.hotel_package()), today=date(2026, 11, 27))
    b = root / "batches" / LABEL
    tables = {"operations": standardize(b / "operations" / f"{hx.LOAN}.csv", "operations", data_root=root,
                                        loan_id=hx.LOAN)}
    tables.update(tables_extra or {} if not callable(tables_extra) else {})
    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / hx.LOAN / "property.yaml").read_text()))
    loan = LoanRow(loan_id=hx.LOAN, property_name="Synthetic hotel", property_type="hotel", servicer="package",
                   as_of=AS_OF)
    tables.update(tables_extra(root) if callable(tables_extra) else {})
    return build_engine_input(loan, tables, py, None, assumptions_ or _assumptions(), series, overrides, cfg or Config(),
                              manifest=manifest_ or manifest(), catalog=catalog(), hotel=load_hotel(b, hx.LOAN))


def _period(pkg: dict) -> dict:
    return pkg["hotel"]["periods"][0]


def _codes(flags, severity: Severity | None = None) -> set[str]:
    return {f.rule_code for f in flags if severity is None or f.severity is severity}


# ---------------------------------------------------------------- the hotel row


def test_keys_occupancy_and_adr_make_the_one_unit_row_and_nothing_comes_from_a_rent_roll(tmp_path):
    inp, flags = _assemble(tmp_path)
    assert inp.property.property_type is PropertyType.HOTEL
    (row,) = inp.unit_mix
    assert (row.unit_type, row.units) == ("hotel_keys", hx.KEYS)
    assert row.occupancy_rate == pytest.approx(hx.OCC) and row.occupied == round(hx.KEYS * hx.OCC)
    assert row.in_place_monthly == pytest.approx(hx.ADR * 365 / 12)
    # no leased or rent-roll path: no suites, cohorts or tenants
    assert inp.rent_roll == () and inp.cohorts == () and inp.tenants == ()
    assert inp.base_period.occupancy == pytest.approx(hx.OCC)  # room-night occupancy, not a lease occupancy
    assert not _codes(flags, Severity.FAIL) - {"V-APP-01"}


def test_keys_never_land_in_square_feet(tmp_path):
    inp, _ = _assemble(tmp_path)
    assert inp.property.nra_sf is None and inp.property.unit_count == hx.KEYS
    py = yaml.safe_load((tmp_path / "avm_data" / "properties" / hx.LOAN / "property.yaml").read_text())
    assert "nra_sf" not in py


def test_square_feet_equal_to_the_keys_fail_the_loan(tmp_path):
    pkg = hx.hotel_package()
    pkg["property"]["nra_sf"] = hx.KEYS
    _, flags = _assemble(tmp_path, pkg)
    hits = [f for f in flags if f.rule_code == "V-IN-61" and f.severity is Severity.FAIL]
    assert hits and "room count is not a square footage" in hits[0].message


def test_a_known_square_footage_is_kept_apart_from_the_keys(tmp_path):
    pkg = hx.hotel_package()
    pkg["property"]["nra_sf"] = 140_000
    inp, flags = _assemble(tmp_path, pkg)
    assert inp.property.nra_sf == 140_000 and inp.unit_mix[0].units == hx.KEYS
    assert "V-IN-61" not in _codes(flags)


def test_occupancy_and_adr_are_taken_from_sold_room_nights_when_not_printed(tmp_path):
    pkg = hx.hotel_package()
    p = _period(pkg)
    del p["occupancy"], p["adr"]
    inp, flags = _assemble(tmp_path, pkg)
    row = inp.unit_mix[0]
    assert row.occupancy_rate == pytest.approx(hx.ROOMS_SOLD / (hx.KEYS * hx.DAYS))
    assert row.in_place_monthly == pytest.approx(hx.ROOM_REVENUE / hx.ROOMS_SOLD * 365 / 12)
    assert not _codes(flags, Severity.FAIL) - {"V-APP-01"}


# ---------------------------------------------------------------- missing inputs: flagged, not valued


def _no_section(pkg):
    pkg["hotel"] = {}


def _no_keys(pkg):
    del pkg["hotel"]["keys"]


def _no_period(pkg):
    _period(pkg)["period_start"], _period(pkg)["period_end"] = "2024-01-01", "2024-12-31"


def _no_occupancy(pkg):
    del _period(pkg)["occupancy"], _period(pkg)["rooms_sold"]


def _no_adr(pkg):
    del _period(pkg)["adr"], _period(pkg)["rooms_sold"]


def _no_room_revenue(pkg):
    del _period(pkg)["room_revenue"]


def _rooms_coded_as_other_income(pkg):
    for r in pkg["operations"]:
        if r["line_code"] == "base_rent":
            r["line_code"] = "other_income"


@pytest.mark.parametrize("damage", [_no_section, _no_keys, _no_period, _no_occupancy, _no_adr, _no_room_revenue,
                                    _rooms_coded_as_other_income])
def test_a_missing_required_hotel_input_is_flagged_and_not_valued(tmp_path, damage):
    pkg = hx.hotel_package()
    damage(pkg)
    with pytest.raises(AssemblyError) as e:
        _assemble(tmp_path, pkg)
    assert any(f.rule_code == "V-IN-60" and f.severity is Severity.FAIL for f in e.value.flags)


def test_a_hotel_with_no_hotel_file_is_not_valued(tmp_path):
    root = tmp_path / "avm_data"
    import_package(root, LABEL, json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    (root / "batches" / LABEL / "hotel" / f"{hx.LOAN}.json").unlink()
    b = root / "batches" / LABEL
    tables = {"operations": standardize(b / "operations" / f"{hx.LOAN}.csv", "operations", data_root=root,
                                        loan_id=hx.LOAN)}
    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / hx.LOAN / "property.yaml").read_text()))
    loan = LoanRow(loan_id=hx.LOAN, property_name="x", property_type="hotel", servicer="package", as_of=AS_OF)
    with pytest.raises(AssemblyError) as e:
        build_engine_input(loan, tables, py, None, _assumptions(), None, None, Config(), manifest=manifest(),
                           catalog=catalog(), hotel=load_hotel(b, hx.LOAN))
    assert [f.rule_code for f in e.value.flags] == ["V-IN-60"] and "no hotel section" in e.value.flags[0].message


# ---------------------------------------------------------------- inconsistent inputs and reconciliation


def test_printed_occupancy_against_sold_room_nights(tmp_path):
    pkg = hx.hotel_package()
    _period(pkg)["occupancy"]["value"] = 0.74
    _, flags = _assemble(tmp_path, pkg)
    assert "V-IN-61" in _codes(flags, Severity.FAIL)


def test_room_revenue_must_reconcile_to_keys_days_occupancy_and_adr(tmp_path):
    pkg = hx.hotel_package()
    p = _period(pkg)
    del p["rooms_sold"]
    p["adr"]["value"] = hx.ADR * 0.9  # 10% under the room revenue given
    _, flags = _assemble(tmp_path, pkg)
    hits = [f for f in flags if f.rule_code == "V-IN-62"]
    assert hits and hits[0].severity is Severity.FAIL and "keys x days x occupancy x ADR" in hits[0].message


def test_room_revenue_must_reconcile_to_the_statement(tmp_path):
    pkg = hx.hotel_package()
    for r in pkg["operations"]:
        if r["line_code"] == "base_rent":
            r["amount"] = round(hx.ROOM_REVENUE * 0.9, 2)
    _, flags = _assemble(tmp_path, pkg)
    hits = [f for f in flags if f.rule_code == "V-IN-62"]
    assert hits and "statement's rooms revenue" in hits[0].message


def test_a_leap_year_period_reconciles_on_its_own_day_count(tmp_path):
    """366 days: keys x 366 x occupancy x ADR is the room revenue; the 365-day projection is the model's, not the check's."""
    pkg = hx.hotel_package()
    p = _period(pkg)
    p["period_start"], p["period_end"] = "2023-10-01", "2024-09-30"
    sold = round(hx.KEYS * 366 * hx.OCC)
    p["rooms_sold"]["value"], p["room_revenue"]["value"] = sold, sold * hx.ADR
    for r in pkg["operations"]:
        r["period_start"], r["period_end"] = "2023-10-01", "2024-09-30"
        if r["line_code"] == "base_rent":
            r["amount"] = sold * hx.ADR
    pkg["as_of"] = "2024-09-30"
    root = tmp_path / "avm_data"
    import_package(root, LABEL, json.dumps(pkg), today=date(2026, 11, 27))
    b = root / "batches" / LABEL
    tables = {"operations": standardize(b / "operations" / f"{hx.LOAN}.csv", "operations", data_root=root,
                                        loan_id=hx.LOAN)}
    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / hx.LOAN / "property.yaml").read_text()))
    loan = LoanRow(loan_id=hx.LOAN, property_name="x", property_type="hotel", servicer="package", as_of=date(2024, 9, 30))
    _, flags = build_engine_input(loan, tables, py, None, _assumptions(), None, None, Config(), as_of=date(2024, 9, 30),
                                  catalog=catalog(), hotel=load_hotel(b, hx.LOAN))
    assert "V-IN-62" not in _codes(flags) and "V-IN-61" not in _codes(flags)


# ---------------------------------------------------------------- the cash flow


def test_room_revenue_is_counted_once_and_there_are_no_tenant_mechanics(tmp_path):
    inp, _ = _assemble(tmp_path)
    assert {l.code for l in inp.other_income_lines} == {"other_income", "parking"}  # the departments, not the rooms
    res = value_loan(inp, sensitivities=False)
    lines = res.schedule.lines
    occ1 = lines["occupancy"][0]
    assert lines["base_rent"][0] == pytest.approx(hx.KEYS * occ1 * hx.ADR * 365)
    assert lines["other_income.other_income"][0] == pytest.approx(hx.FNB, rel=0.05)
    oi = sum(v[0] for k, v in lines.items() if k.startswith("other_income."))
    assert lines["egi"][0] == pytest.approx(lines["base_rent"][0] + oi)  # nothing else: rooms once, no recoveries
    for k in ("ti", "lc", "free_rent", "recoveries"):
        assert not any(lines[k]), k
    # in place: keys x room-night occupancy x ADR x 365, the statement's rooms revenue
    assert res.in_place.rev_components["contract_rent"] == pytest.approx(hx.ROOM_REVENUE, rel=1e-3)
    assert res.in_place.occupancy == pytest.approx(hx.OCC)


def test_occupancy_is_room_night_occupancy_and_is_held_without_a_hotel_library_row(tmp_path):
    a = _assumptions()
    house = ResolvedAssumption(field="stabilized_occupancy", base=0.93, quality_score=3, positioned=0.93,
                               resolution_level="house", source="test", as_of=date(2026, 6, 30), source_quality=3)
    a = a.model_copy(update={"resolved": (house,)})
    inp, flags = _assemble(tmp_path, assumptions_=a)
    assert inp.assumptions.stabilized_occupancy.value == pytest.approx(hx.OCC)  # the house-wide 93% is not a hotel's
    res = value_loan(inp, sensitivities=False)
    assert all(o == pytest.approx(hx.OCC) for o in res.schedule.lines["occupancy"])
    assert "V-IN-65" in _codes(flags, Severity.WARN)


def test_a_hotel_library_occupancy_is_used_when_there_is_one(tmp_path):
    a = _assumptions()
    own = ResolvedAssumption(field="stabilized_occupancy", base=0.76, quality_score=3, positioned=0.76,
                             resolution_level="type", source="test", as_of=date(2026, 6, 30), source_quality=3)
    inp, flags = _assemble(tmp_path, assumptions_=a.model_copy(update={"resolved": (own,)}))
    assert inp.assumptions.stabilized_occupancy.value == pytest.approx(0.76) and "V-IN-65" not in _codes(flags)


def test_fees_stay_on_their_own_lines(tmp_path):
    inp, flags = _assemble(tmp_path)
    by = {l.code: l for l in inp.opex_lines}
    assert by[LineCode.MANAGEMENT_FEE].pct_of_egi == pytest.approx(0.03)  # the statement's own fee rate
    assert by[LineCode.FRANCHISE_FEE].statement_amount == pytest.approx(hx.FRANCHISE_FEE)
    assert by[LineCode.INCENTIVE_FEE].statement_amount == pytest.approx(hx.INCENTIVE_FEE)
    assert by[LineCode.FRANCHISE_FEE].pct_of_egi is None and by[LineCode.INCENTIVE_FEE].pct_of_egi is None
    assert "V-IN-63" not in _codes(flags)


def test_fees_added_into_one_line_need_review(tmp_path):
    pkg = hx.hotel_package()
    lumped = hx.MGMT_FEE + hx.FRANCHISE_FEE + hx.INCENTIVE_FEE
    pkg["operations"] = [r for r in pkg["operations"] if r["line_code"] not in ("franchise_fee", "incentive_fee")]
    for r in pkg["operations"]:
        if r["line_code"] == "management_fee":
            r["amount"] = lumped
    inp, flags = _assemble(tmp_path, pkg)
    msgs = [f.message for f in flags if f.rule_code == "V-IN-63"]
    assert any("added together" in m for m in msgs) and any("no franchise_fee line" in m for m in msgs)
    assert all(f.severity is Severity.WARN for f in flags if f.rule_code == "V-IN-63")
    ser = serious_flags(flags)
    assert any(s.rule_code == "V-IN-63" and s.criterion == 5 for s in ser)
    assert review_status(ser).value == "NEEDS_REVIEW"


def test_the_ffe_reserve_is_the_hotels_own_and_is_deducted_once(tmp_path):
    cfg = Config()
    inp, flags = _assemble(tmp_path, cfg=cfg)
    assert LineCode.RESERVES not in {l.code for l in inp.opex_lines}  # never an expense
    assert inp.assumptions.reserve_rate.value == pytest.approx(hx.FFE / hx.KEYS)  # per key per year, from the section
    assert "V-IN-64" not in _codes(flags)
    res = value_loan(inp, sensitivities=False)
    lines = res.schedule.lines
    # the DCF: one reserve line below NOI, equal to the hotel's reserve (grown with expenses), and nothing in opex
    assert lines["reserves"][0] == pytest.approx(hx.FFE, rel=0.04)
    assert lines["cash_flow"][0] == pytest.approx(lines["noi"][0] - lines["reserves"][0] - lines["capital_items"][0])
    assert not any(k.startswith("opex.reserve") for k in lines)
    assert sum(lines[k][0] for k in lines if k.startswith("opex.")) + lines["management_fee"][0] == \
        pytest.approx(lines["total_opex"][0])
    # industry standard (USALI): hotels default to cap_noi_net_of_reserves=True so both Direct Cap and DCF exit
    # capitalize true Hotel NOI (EBITDA less FF&E reserve), deducting the reserve exactly once
    assert inp.settings.cap_noi_net_of_reserves is True
    assert inp.base_period.noi == pytest.approx(hx.NOI)
    cap = inp.assumptions.going_in_cap_rate.value
    assert res.in_place.value == pytest.approx((hx.NOI - hx.FFE) / cap, rel=1e-6)
    assert res.dcf.noi_terminal == pytest.approx(lines["noi"][-1] - lines["reserves"][-1], rel=1e-6)
    # explicit override to cap_noi_net_of_reserves=False still capitalizes before reserves when requested
    inp_gross = inp.model_copy(update={"settings": inp.settings.model_copy(update={"cap_noi_net_of_reserves": False})})
    res_gross = value_loan(inp_gross, sensitivities=False)
    assert res_gross.in_place.value == pytest.approx(hx.NOI / cap, rel=1e-6)


def test_no_reserve_in_the_section_uses_the_library_rate_and_needs_review(tmp_path):
    pkg = hx.hotel_package()
    del _period(pkg)["ffe_reserve"]
    inp, flags = _assemble(tmp_path, pkg)
    assert inp.assumptions.reserve_rate.value == 900.0
    assert "V-IN-64" in _codes(flags, Severity.WARN)
    assert any(s.rule_code == "V-IN-64" for s in serious_flags(flags))


def test_a_noi_printed_after_the_reserve_is_restated_before_it(tmp_path):
    pkg = hx.hotel_package()
    for r in pkg["operations"]:
        if r["line_code"] == "noi":
            r["amount"] = round(hx.NOI - hx.FFE, 2)
    inp, _ = _assemble(tmp_path, pkg)
    assert inp.base_period.noi == pytest.approx(hx.NOI)
    rep = json.loads((tmp_path / "avm_data" / "batches" / LABEL / "prepare" / hx.LOAN / "report.json").read_text())
    assert any("NOI printed after the capital lines" in n for n in rep["notes"])


def test_a_reserve_coded_as_an_expense_is_still_a_capital_line(tmp_path):
    pkg = hx.hotel_package()
    for r in pkg["operations"]:
        if r["line_code"] == "reserves":
            r["section"] = "opex"
    inp, _ = _assemble(tmp_path, pkg)
    assert LineCode.RESERVES not in {l.code for l in inp.opex_lines}
    assert value_loan(inp, sensitivities=False).schedule.lines["reserves"][0] == pytest.approx(hx.FFE, rel=0.04)


def test_house_wide_rates_on_a_hotel_need_review(tmp_path):
    rows = tuple(ResolvedAssumption(field=f, base=0.08, quality_score=3, positioned=0.08, resolution_level=lvl,
                                    source="test", as_of=date(2026, 6, 30), source_quality=3)
                 for f, lvl in (("discount_rate", "house"), ("exit_cap_rate", "house"), ("going_in_cap_rate", "type")))
    _, flags = _assemble(tmp_path, assumptions_=_assumptions().model_copy(update={"resolved": rows}))
    (hit,) = [f for f in flags if f.rule_code == "V-IN-65"]
    assert "discount_rate, exit_cap_rate" in hit.message and "going_in_cap_rate" not in hit.message


def _override(field: str, value: float) -> dict:
    return {"field": field, "value": value, "reason": "hotel test: the loan's own rate", "expires": date(2030, 1, 1),
            "author": "tester", "created": date(2026, 11, 28)}


def test_a_rate_the_loan_overrides_is_not_flagged_as_house_wide(tmp_path):
    """2026-11-28 (hotel test HTL-T1): the overrides are applied after the hotel step, so V-IN-65 said the house-wide
    discount and cap rates "are used" and the occupancy "is held" while the loan ran on its overrides."""
    rows = tuple(ResolvedAssumption(field=f, base=v, quality_score=3, positioned=v, resolution_level="house",
                                    source="test", as_of=date(2026, 6, 30), source_quality=3)
                 for f, v in (("discount_rate", 0.08), ("exit_cap_rate", 0.07), ("going_in_cap_rate", 0.065),
                              ("stabilized_occupancy", 0.92)))
    a = _assumptions().model_copy(update={"resolved": rows})
    ovs = [_override("assumptions.discount_rate", 0.09), _override("assumptions.exit_cap_rate", 0.08),
           _override("assumptions.stabilized_occupancy", 0.80)]
    inp, flags = _assemble(tmp_path, assumptions_=a, overrides=ovs)
    (hit,) = [f for f in flags if f.rule_code == "V-IN-65"]  # only the rate still taken from the house-wide row
    assert "going_in_cap_rate" in hit.message
    assert "discount_rate" not in hit.message and "exit_cap_rate" not in hit.message and "held" not in hit.message
    assert inp.assumptions.stabilized_occupancy.value == pytest.approx(0.80)
    assert inp.assumptions.discount_rate.value == pytest.approx(0.09)
    # with no override the same library still flags all three rates and holds the occupancy
    _, flags0 = _assemble(tmp_path / "plain", assumptions_=a)
    msgs = [f.message for f in flags0 if f.rule_code == "V-IN-65"]
    assert len(msgs) == 2 and any("discount_rate" in m for m in msgs) and any("held" in m for m in msgs)


def test_a_gap_in_an_ncreif_hotel_series_is_not_a_failed_approach(tmp_path):
    """2026-11-28 (hotel test HTL-T1): a hotel has no index approach, so a series on file for the NCREIF Hotel type
    (here with quarters missing before its last published quarter) raises no V-IN-30 and is not passed on."""
    from avm.contracts import IndexSeries, NcreifCut

    series = IndexSeries(
        vintage="2026Q3", quarters=(20224,), income_return=(0.01,), capital_return=(0.0,), price_change=(0.0,),
        cap_rate=(0.07,), prop_count=(40,), last_published=20263,
        cut=NcreifCut(property_type="Hotel", geo_level="national", geo_code="US", level_rank=0, description="Hotel"))
    inp, flags = _assemble(tmp_path, series=series)
    assert "V-IN-30" not in _codes(flags) and inp.ncreif is None


# ---------------------------------------------------------------- the package


def test_a_hotel_package_needs_the_hotel_section_and_has_no_rent_roll_rows():
    pkg = hx.hotel_package()
    assert parse_package(json.dumps(pkg)).hotel.keys.value == hx.KEYS
    no_section = {k: v for k, v in pkg.items() if k != "hotel"}
    with pytest.raises(PackageError, match="needs the hotel section"):
        parse_package(json.dumps(no_section))
    placeholder = {"suite_id": "1", "tenant_name": "Hotel operator", "area_sf": 185, "rent_basis": "total_year"}
    with pytest.raises(PackageError, match="no rent roll rows"):
        parse_package(json.dumps({**pkg, "rent_roll": [placeholder]}))


def test_only_a_hotel_may_leave_out_the_rent_roll_or_the_square_feet():
    pkg = hx.hotel_package()
    office = {**pkg, "property": {**pkg["property"], "property_type": "office", "nra_sf": 50_000}}
    with pytest.raises(PackageError, match="only a hotel package has a hotel section"):
        parse_package(json.dumps(office))
    office.pop("hotel")
    with pytest.raises(PackageError, match="at least one row"):
        parse_package(json.dumps(office))
    office["property"].pop("nra_sf")
    with pytest.raises(PackageError, match="nra_sf is required"):
        parse_package(json.dumps(office))


def test_import_writes_the_hotel_file_and_no_rent_roll(tmp_path):
    res = import_package(tmp_path, "b1", json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    paths = {w["path"] for w in res.written}
    assert f"batches/b1/hotel/{hx.LOAN}.json" in paths
    assert not any("rent_roll" in p or "rent_schedule" in p for p in paths)
    h = load_hotel(tmp_path / "batches" / "b1", hx.LOAN)
    assert h.keys.value == hx.KEYS and h.periods[0].adr.quote == "ADR $180.00" and len(h.file_sha256) == 64
    snap = res.history["rent_rolls"][0]["snapshot"]
    assert snap["unit_count"] == hx.KEYS and snap["occupancy"] == pytest.approx(hx.OCC) and snap["nra_sf"] is None
    assert res.history["rent_rolls"][0]["tenants"] == []


def test_a_rent_roll_left_by_an_earlier_import_is_not_used(tmp_path):
    root = tmp_path / "avm_data"
    rr = root / "batches" / LABEL / "rent_roll"
    rr.mkdir(parents=True)
    (rr / f"{hx.LOAN}.csv").write_text("suite_id,tenant_name,area_sf,rent_psf,rent_basis,lease_start,lease_exp\n"
                                       "1,Hotel operator,185,0,total_year,2020-01-01,2026-10-31\n")
    stale = {"rent_roll": standardize(rr / f"{hx.LOAN}.csv", "rent_roll", data_root=root, loan_id=hx.LOAN)}
    inp, flags = _assemble(tmp_path, tables_extra=stale)
    assert inp.rent_roll == () and inp.cohorts == () and inp.unit_mix[0].units == hx.KEYS
    warn = [f for f in flags if f.rule_code == "V-IN-61"]
    assert warn and warn[0].severity is Severity.WARN and "not used" in warn[0].message
    lines = value_loan(inp, sensitivities=False).schedule.lines
    assert not any(lines["ti"]) and not any(lines["lc"])


# ---------------------------------------------------------------- a leased loan is unchanged


def test_a_leased_loan_is_unchanged_and_never_reads_a_hotel_file():
    """The golden office loan assembles to its stored input hash (sign-offs are keyed to it), with or without a hotel
    file passed in: no other property type reads one."""
    import tempfile
    from pathlib import Path

    from avm.contracts import HotelInputs
    from tests.ingest.helpers import assemble, golden_office_input, make_data_root

    g = golden_office_input()
    with tempfile.TemporaryDirectory() as d:
        root = make_data_root(Path(d), "office_001")
        inp, _ = assemble(root, "office_001", g.assumptions, g.ncreif)
        stray, _ = assemble(root, "office_001", g.assumptions, g.ncreif,
                            hotel=HotelInputs.model_validate(hx.hotel_section()))
    assert inp.input_hash == g.input_hash == stray.input_hash
    assert inp.property.nra_sf == g.property.nra_sf


# ---------------------------------------------------------------- the store, the skill


def test_a_hotel_import_records_its_history_and_reimport_keeps_one_snapshot(tmp_path):
    from avm.cli.offline import classify_db, import_loan_package

    res = import_loan_package(tmp_path, "b1", json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    assert not any("HISTORY-NOT-RECORDED" in w for w in res.warnings)
    rep = json.loads((tmp_path / res.report_path).read_text())
    assert rep["history_recorded"]["rent_roll_snapshots"] == 1 and rep["history_recorded"]["statement_periods"] == 1
    import_loan_package(tmp_path, "b1", json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    with classify_db(tmp_path).read() as con:
        rows = con.execute("SELECT unit_count, occupancy, nra_sf FROM rent_roll_snapshots WHERE loan_id = ?",
                           (hx.LOAN,)).fetchall()
    assert [tuple(r) for r in rows] == [(hx.KEYS, pytest.approx(hx.OCC), None)]


def test_the_skill_ships_a_hotel_example_its_checker_passes(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    skill = Path(__file__).resolve().parents[2] / "skills" / "avm-loan-package"
    ex = skill / "references" / "example_hotel.json"
    pkg = parse_package(ex.read_bytes())
    assert pkg.property.property_type is PropertyType.HOTEL and pkg.rent_roll == () and pkg.property.nra_sf is None

    def check(p):
        return subprocess.run([sys.executable, str(skill / "references" / "validate_package.py"), str(p)],
                              capture_output=True, text=True, timeout=60)

    ok = check(ex)
    assert ok.returncode == 0 and "Hotel: 185 keys" in ok.stdout, ok.stdout + ok.stderr
    bad = json.loads(ex.read_text())
    bad["property"]["nra_sf"] = 185  # keys copied into the square feet
    bad["rent_roll"] = [{"suite_id": "1", "tenant_name": "Operator", "area_sf": 185, "rent_basis": "total_year"}]
    bad["hotel"]["periods"][0]["adr"]["value"] = 120.0
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(bad))
    out = check(p)
    assert out.returncode == 1
    for want in ("a room count is not a square footage", "no rent roll rows", "more than 2% apart"):
        assert want in out.stdout, out.stdout
    text = (skill / "SKILL.md").read_text()
    assert "## `hotel` (hotels only, required for a hotel)" in text and "Keys are never square feet" in text


# ---------------------------------------------------------------- the NOI the direct cap uses, and the base period


@pytest.mark.parametrize("net", [False, True])
def test_the_statement_cap_noi_is_before_the_reserve_however_the_statement_prints_it(tmp_path, net):
    """Default cap NOI source (the operating statement): an NOI printed after the reserve is restated at import, so the
    capitalised NOI is before the reserve and the reserve comes off at most once (the ``cap_noi_net_of_reserves`` setting)."""
    pkg = hx.hotel_package()
    for r in pkg["operations"]:
        if r["line_code"] == "noi":
            r["amount"] = round(hx.NOI - hx.FFE, 2)
    inp, flags = _assemble(tmp_path, pkg)
    inp = inp.model_copy(update={"settings": inp.settings.model_copy(update={"cap_noi_net_of_reserves": net})})
    res = value_loan(inp, sensitivities=False)
    cap = inp.assumptions.going_in_cap_rate.value
    assert res.in_place.value == pytest.approx((hx.NOI - (hx.FFE if net else 0.0)) / cap, rel=1e-6)
    assert "V-IN-64" not in _codes(flags)


def test_an_osar_cap_noi_on_a_hotel_needs_review(tmp_path):
    """Cap NOI source ``osar``: the OSAR's NOI is the servicer's and is not restated at import, so it is named for
    review (V-IN-64) rather than trusted to be before the reserve."""
    def osar(root):
        d = root / "batches" / LABEL / "osar"
        d.mkdir(parents=True, exist_ok=True)
        ops = (root / "batches" / LABEL / "operations" / f"{hx.LOAN}.csv").read_text()
        (d / f"{hx.LOAN}.csv").write_text(ops)
        return {"osar": standardize(d / f"{hx.LOAN}.csv", "osar", data_root=root, loan_id=hx.LOAN)}

    man = manifest().model_copy(update={"cap_noi_source": "osar"})
    inp, flags = _assemble(tmp_path, tables_extra=osar, manifest_=man)
    assert inp.cap_noi is not None and inp.cap_noi.source == "osar"
    hit = [f for f in flags if f.rule_code == "V-IN-64"]
    assert hit and hit[0].severity is Severity.WARN and "OSAR" in hit[0].message
    assert any(s.rule_code == "V-IN-64" for s in serious_flags(flags))


def _columns(cols) -> dict:
    """The fixture hotel with one statement column and one hotel period per ``(start, end, share of the year)``."""
    pkg = hx.hotel_package()
    ops, periods = [], []
    for a, b, share in cols:
        for r in hx.operations():
            ops.append({**r, "period_start": a, "period_end": b, "amount": round(r["amount"] * share, 2)})
        p = json.loads(json.dumps(_period(pkg)))
        p.update(period_start=a, period_end=b)
        del p["occupancy"], p["adr"]  # sold room nights and room revenue only: rates are not averaged
        for k in ("rooms_sold", "room_revenue", "management_fee", "franchise_fee", "incentive_fee", "ffe_reserve"):
            p[k]["value"] = round(p[k]["value"] * share, 2)
        periods.append(p)
    pkg["operations"], pkg["hotel"]["periods"] = ops, periods
    return pkg


QUARTERS = (("2025-10-01", "2025-12-31", 0.22), ("2026-01-01", "2026-03-31", 0.20), ("2026-04-01", "2026-06-30", 0.28),
            ("2026-07-01", "2026-09-30", 0.30))


def test_quarterly_columns_add_up_to_the_base_period(tmp_path):
    """Four quarters and no twelve-month column: sold room nights and room revenue are added up, and occupancy and ADR
    follow from the sums (never an average of the quarters' rates)."""
    inp, flags = _assemble(tmp_path, _columns(QUARTERS))
    row = inp.unit_mix[0]
    sold = sum(round(hx.ROOMS_SOLD * q, 2) for *_, q in QUARTERS)
    rev = sum(round(hx.ROOM_REVENUE * q, 2) for *_, q in QUARTERS)
    assert row.units == hx.KEYS and row.occupancy_rate == pytest.approx(sold / (hx.KEYS * 365))
    assert row.in_place_monthly == pytest.approx(rev / sold * 365 / 12)
    assert inp.assumptions.reserve_rate.value == pytest.approx(hx.FFE / hx.KEYS, rel=1e-6)
    assert not _codes(flags, Severity.FAIL) - {"V-APP-01"}


def test_quarters_without_sold_room_nights_are_not_averaged(tmp_path):
    pkg = _columns(QUARTERS)
    for p in pkg["hotel"]["periods"]:
        del p["rooms_sold"]
        p["occupancy"] = {"value": hx.OCC, "page": 3, "quote": "Occupancy"}
        p["adr"] = {"value": hx.ADR, "page": 3, "quote": "ADR"}
    with pytest.raises(AssemblyError) as e:
        _assemble(tmp_path, pkg)
    assert any(f.rule_code == "V-IN-60" and "none that add up to it" in f.message for f in e.value.flags)


def test_a_stated_year_is_the_base_period_when_year_to_date_columns_sit_beside_it(tmp_path):
    """A full year plus this and last year's year-to-date columns: the stated year is the base period and its hotel
    period is used as printed; the year-to-date columns only move the direct cap's trailing-12 NOI."""
    cols = (("2025-01-01", "2025-12-31", 1.0), ("2025-01-01", "2025-09-30", 0.74), ("2026-01-01", "2026-09-30", 0.76))
    inp, flags = _assemble(tmp_path, _columns(cols))
    assert (inp.base_period.start, inp.base_period.end) == (date(2025, 1, 1), date(2025, 12, 31))
    assert inp.unit_mix[0].occupancy_rate == pytest.approx(hx.ROOMS_SOLD / (hx.KEYS * 365))
    assert not _codes(flags, Severity.FAIL) - {"V-APP-01"}
