"""Engine vs the closed-form hand calculations in tests/golden/*/expected_hand_calc.json.

Items covered: B.8 in-place block (all six loans), vacant split (leased loans),
in-place recoveries and the base-year stop, growth index, office cohorts and
capital-item timing.  For loans without an assembled ``engine_input.json``
the input is built from the golden folder's files (conftest), carrying only
what B.8 reads; unit-kernel in-place rent is taken from the hand calc
(``InPlaceRevenue`` is a WP2 module output).
"""

from __future__ import annotations

import json

import pytest

from avm.contracts import InPlaceRevenue, Settings
from avm.engine import direct_cap, recoveries, revenue_leased, rollover
from avm.engine.grid import build_grid, month_of_date
from avm.engine.growth import growth_path

from pathlib import Path

GOLDEN = Path(__file__).resolve().parent.parent / "golden"

LEASED = ("office_001", "datacenter_002", "mall_001")
UNIT = ("multifamily_001", "storage_001", "seniors_001")


def _hand(loan):
    return json.loads((GOLDEN / loan / "expected_hand_calc.json").read_text())


def _check_in_place(ip, exp):
    assert ip.rev_components.keys() == exp["rev_components"].keys()
    for k, v in exp["rev_components"].items():
        assert ip.rev_components[k] == pytest.approx(v, rel=1e-9), k
    for k in ("rev_in_place", "credit_loss", "management_fee", "fixed_opex", "noi_in_place", "noi_t12", "cap_rate", "cap_deduct", "value"):
        assert getattr(ip, k) == pytest.approx(exp[k], rel=1e-9), k
    assert ip.cap_source.value == exp.get("cap_source", "library")
    assert (ip.noi_in_place - ip.noi_t12) / abs(ip.noi_t12) == pytest.approx(exp["noi_ip_vs_t12"], rel=1e-9)
    assert Settings().rounding.round_value(ip.value) == exp["value_rounded"]


@pytest.mark.parametrize("loan", LEASED)
def test_leased_in_place_block(loan, office_input, golden_in_place):
    hand = _hand(loan)
    inp = office_input if loan == "office_001" else golden_in_place(loan, hand)
    ip_rev = revenue_leased.in_place_revenue(inp)
    assert ip_rev.occupancy == pytest.approx(hand["occupancy"], rel=1e-12)
    assert ip_rev.rent == pytest.approx(hand["total_annual_rent"], rel=1e-12)
    ip = direct_cap.value(inp, ip_rev)
    _check_in_place(ip, hand["in_place"])
    assert recoveries.in_place(inp, ip_rev.occupancy) == pytest.approx(hand["recovery"]["recoveries_ip"], rel=1e-12)


@pytest.mark.parametrize("loan", UNIT)
def test_unit_in_place_block(loan, golden_in_place):
    hand = _hand(loan)
    inp = golden_in_place(loan, hand)
    exp = hand["in_place"]
    units = inp.property.unit_count
    ip_rev = InPlaceRevenue(
        rent=exp["rev_components"]["contract_rent"],
        other_income=sum(line.statement_amount for line in inp.other_income_lines),
        occupied_quantity=hand["occupancy"] * units,
        quantity=units,
        occupancy=hand["occupancy"],
    )
    _check_in_place(direct_cap.value(inp, ip_rev), exp)


@pytest.mark.parametrize("loan", LEASED)
def test_vacant_split(loan, office_input, golden_in_place):
    hand = _hand(loan)
    inp = office_input if loan == "office_001" else golden_in_place(loan, hand)
    det = revenue_leased.build_detail(inp, build_grid(inp.settings, inp.analysis_start))
    group = revenue_leased.primary_group(det.group_quantity)
    assert sum(det.lease_up[group].values()) == pytest.approx(hand["vacant_split"]["lease_up"], rel=1e-12)
    assert sum(det.structural[group].values()) == pytest.approx(hand["vacant_split"]["structural"], rel=1e-12, abs=1e-9)
    lu, st = rollover.split_vacant(inp.cohorts, det.group_quantity[group], inp.assumptions.stabilized_occupancy.value)
    assert sum(lu.values()) == pytest.approx(hand["vacant_split"]["lease_up"], rel=1e-12)


def test_office_cohorts_growth_stop_and_capital_month(office_input):
    hand = _hand("office_001")
    for c, e in zip(office_input.cohorts, hand["cohorts"]):
        assert (c.cohort_id, c.area, c.annual_rent, c.months_to_expiry) == (e["cohort_id"], e["area"], e["annual_rent"], e["months_to_expiry"])
    grid = build_grid(office_input.settings, office_input.analysis_start)
    assert list(growth_path(office_input.assumptions.market_rent_growth, grid)) == pytest.approx(hand["growth_index_market_rent_annual"], rel=1e-12)
    rc = hand["recovery"]
    assert recoveries.rec_opex_base(office_input) == rc["rec_opex_hist"]
    assert recoveries.rec_opex_base(office_input) * (1 - office_input.recovery.efficiency) == pytest.approx(rc["stop_0"])
    assert month_of_date(office_input.capital_items[0].date, grid) == pytest.approx(hand["capital_item_month"], rel=1e-12)
    # restated base amounts drive year 1 of the schedule
    for line in office_input.opex_lines:
        r = hand["restated"][line.code.value]
        assert line.base_amount == pytest.approx(r["base_amount"], rel=1e-12)
