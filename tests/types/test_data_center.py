"""Data center module on the SF basis (B.2 quantity, B.5 power pass-through)."""

from __future__ import annotations

import pytest

from avm.contracts import Cohort, LineCode, OpexLine, PropertyType, QuantityUnit
from avm.engine.types import registry
from tests.types.conftest import annual_grid, assumptions, make_input, uta

SF = QuantityUnit.SF
POWER_BASE = 3_000_000.0 * 1.03  # restated to year-1 level (gap 12, utilities growth 0.03)


def dc_input(*, pass_through=True, power_recoverable=False, shell=False, eff_power=1.05, markup=None, crit=4000.0):
    a = assumptions(unit_types={
        "wholesale": uta("wholesale", market_rent=60.0, renewal_probability=0.8, ti_new=5.0),
        "colo": uta("colo", market_rent=80.0),
        "powered_shell": uta("powered_shell", market_rent=15.0),
    })  # fmt: skip
    cohorts = [  # golden datacenter_002 (SF basis: area_sf)
        Cohort(cohort_id="wholesale|5", unit_type="wholesale", bucket=5, quantity_unit=SF, area=45_000,
               annual_rent=2_700_000, months_to_expiry=51),
        Cohort(cohort_id="colo|2", unit_type="colo", bucket=2, quantity_unit=SF, area=30_000, annual_rent=2_400_000,
               months_to_expiry=21),
        Cohort(cohort_id="wholesale|VACANT", unit_type="wholesale", bucket="VACANT", quantity_unit=SF, area=45_000,
               annual_rent=0),
    ]  # fmt: skip
    nra = 120_000
    if shell:
        cohorts.append(Cohort(cohort_id="powered_shell|BEYOND", unit_type="powered_shell", bucket="BEYOND",
                              quantity_unit=SF, area=20_000, annual_rent=300_000, months_to_expiry=200))  # fmt: skip
        nra += 20_000
    opex = (
        OpexLine(code=LineCode.REAL_ESTATE_TAXES, label="Taxes", base_amount=408_000, statement_amount=400_000,
                 gap_months=12, recoverable=True, growth_key="tax"),
        OpexLine(code=LineCode.POWER, label="Power", base_amount=POWER_BASE, statement_amount=3_000_000,
                 gap_months=12, recoverable=power_recoverable, growth_key="utilities"),
    )  # fmt: skip
    rec = {"power_pass_through": pass_through, "eff_power": eff_power, "power_markup": markup}
    return make_input(PropertyType.DATA_CENTER, nra=nra, prop={"critical_kw": crit}, assumptions_=a,
                      cohorts=tuple(cohorts), opex_lines=opex, recovery=rec, base_occ=0.625)  # fmt: skip


def test_sf_rent_basis(fake_builder):
    m = registry.get("data_center")
    assert m.quantity_unit == "sf"
    inp = dc_input()
    rs = m.build_revenue(inp, annual_grid())
    (passed, unit_types), = fake_builder.calls
    assert unit_types == ("wholesale", "colo", "powered_shell")
    assert passed.property.nra_sf == 120_000.0  # NRA in SF; critical kW is not a driver
    assert all(c.quantity_unit is SF for c in passed.cohorts)
    assert rs.quantity == 120_000.0
    assert rs.base_rent[0] == 5_100_000.0  # contract rent, annual dollars
    assert rs.occupancy[0] == pytest.approx(75_000 / 120_000)
    assert rs.power_scale[0] == pytest.approx(1.0)  # leased SF_1 / in-place leased SF
    ip = m.in_place_revenue(inp)
    assert (ip.rent, ip.quantity, ip.occupied_quantity, ip.occupancy) == (5_100_000.0, 120_000.0, 75_000.0, 0.625)
    assert ip.components["power_reimbursement"] == pytest.approx(3_150_000.0)  # golden hand calc


def test_powered_shell_is_in_the_same_sf_group(fake_builder):
    m = registry.get("data_center")
    rs = m.build_revenue(dc_input(shell=True), annual_grid())
    (passed, _), = fake_builder.calls
    assert passed.property.nra_sf == 140_000.0
    assert [c.unit_type for c in passed.cohorts][-1] == "powered_shell"
    assert rs.base_rent[0] == 5_100_000.0 + 300_000.0
    assert rs.occupancy[0] == pytest.approx(95_000 / 140_000)
    assert rs.quantity == 140_000.0 and rs.groups == {}


def test_power_pass_through_scales_with_leased_sf(fake_builder):
    m = registry.get("data_center")
    grid = annual_grid()
    rs = m.build_revenue(dc_input(), grid)
    sf2 = 45_000 + 30_000 * 9 / 12  # colo expires at month 21 (no rollover in the fake builder)
    assert rs.power_scale[1] == pytest.approx(sf2 / 75_000)
    assert rs.power_reimbursement[0] == pytest.approx(POWER_BASE * 1.05)
    assert rs.power_reimbursement[1] == pytest.approx(POWER_BASE * 1.03 * (sf2 / 75_000) * 1.05)
    assert rs.power_reimbursement[3] == pytest.approx(POWER_BASE * 1.03**3 * (45_000 / 75_000) * 1.05)
    # markup applies on top of efficiency; defaults are eff 1.0, markup 0
    rs_m = m.build_revenue(dc_input(eff_power=None, markup=0.10), grid)
    assert rs_m.power_reimbursement[0] == pytest.approx(POWER_BASE * 1.10)
    rs_d = m.build_revenue(dc_input(eff_power=None), grid)
    assert rs_d.power_reimbursement[0] == pytest.approx(POWER_BASE)
    # pass-through off: no power line, no in-place component
    inp_off = dc_input(pass_through=False)
    assert m.build_revenue(inp_off, grid).power_reimbursement is None
    assert m.build_revenue(inp_off, grid).power_scale is None
    assert "power_reimbursement" not in m.in_place_revenue(inp_off).components


def test_power_scale_with_nothing_leased_uses_nra(fake_builder):
    m = registry.get("data_center")
    inp = dc_input()
    vacant = tuple(c.model_copy(update={"bucket": "VACANT", "cohort_id": f"{c.unit_type}|VACANT{i}", "annual_rent": 0.0,
                                        "months_to_expiry": None}) for i, c in enumerate(inp.cohorts))  # fmt: skip
    inp = inp.model_copy(update={"cohorts": vacant})
    assert m.sf_leased_base(inp) == 120_000.0


def test_power_excluded_from_recoverable_pool():
    m = registry.get("data_center")
    assert m.recoverable_opex_codes(dc_input(power_recoverable=True)) == (LineCode.REAL_ESTATE_TAXES,)
    assert m.recoverable_opex_codes(dc_input(power_recoverable=True, pass_through=False)) == (
        LineCode.REAL_ESTATE_TAXES, LineCode.POWER)  # fmt: skip
