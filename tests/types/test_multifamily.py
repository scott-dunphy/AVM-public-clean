"""Multifamily module (B.9 unit kernel, B.5 RUBS as other income)."""

from __future__ import annotations

import pytest

from avm.contracts import IncomeLine, LineCode, OpexLine, PropertyType, RecoveryStructure, UnitTypeRow
from avm.engine.grid import build_grid
from avm.engine.types import registry
from tests.types.conftest import START, annual_grid, assumptions, make_input

MIX = (  # golden multifamily_001
    UnitTypeRow(unit_type="1br", units=60, occupied=57, in_place_monthly=1500, market_monthly=1550, sf_per_unit=750),
    UnitTypeRow(unit_type="2br", units=40, occupied=37, in_place_monthly=2000, market_monthly=2100, sf_per_unit=1050),
)
LTL_YEAR = (60 * 50 + 40 * 100) * 12.0  # 84,000
GPR_YEAR = (60 * 1550 + 40 * 2100) * 12.0  # 2,124,000


def mf_input(*, occ_star=0.94, stab=12, mix=MIX, eff_util=None, opex=(), income=(), **extra):
    a = assumptions(stabilized_occupancy=occ_star, stab_months=stab, ltl_burnoff_months=12, concession_pct=0.01,
                    turnover_rate=0.5, turn_cost_per_unit=1200, reserve_rate=300, **extra)  # fmt: skip
    return make_input(PropertyType.MULTIFAMILY, nra=87_000, prop={"unit_count": 100}, assumptions_=a, unit_mix=mix,
                      recovery={"eff_util": eff_util}, opex_lines=opex, other_income_lines=income,
                      base_occ=0.94)  # fmt: skip


def test_loss_to_lease_burns_off():
    m = registry.get("multifamily")
    rs = m.build_revenue(mf_input(), annual_grid())
    assert rs.gpr[0] == pytest.approx(GPR_YEAR)
    assert rs.loss_to_lease[0] == pytest.approx(LTL_YEAR * 0.5)  # mid-year 6 of 12 months
    assert rs.loss_to_lease[1:] == (0.0,) * (rs.k - 1)
    assert rs.gpr[1] == pytest.approx(GPR_YEAR * 1.03)
    q = m.build_revenue(mf_input(), build_grid("quarterly", START, 10))
    for t, f in enumerate((0.875, 0.625, 0.375, 0.125)):
        assert q.loss_to_lease[t] == pytest.approx(LTL_YEAR * 0.25 * f)
    assert q.loss_to_lease[4:] == (0.0,) * (q.k - 4)
    assert sum(q.loss_to_lease) == pytest.approx(rs.loss_to_lease[0])


def test_occupancy_path_to_stabilized():
    m = registry.get("multifamily")
    mix = (UnitTypeRow(unit_type="1br", units=100, occupied=90, in_place_monthly=1500, market_monthly=1500,
                       sf_per_unit=800),)  # fmt: skip
    rs = m.build_revenue(mf_input(occ_star=0.95, stab=24, mix=mix), annual_grid())
    assert rs.occupancy[:3] == pytest.approx((0.9 + 0.05 * 6 / 24, 0.9 + 0.05 * 18 / 24, 0.95))
    assert rs.occupancy[-1] == pytest.approx(0.95)
    assert rs.occ_in_place == rs.occupancy and set(rs.occ_rolled) == {0.0}
    q = m.build_revenue(mf_input(occ_star=0.95, stab=24, mix=mix), build_grid("quarterly", START, 10))
    assert q.occupancy[0] == pytest.approx(0.9 + 0.05 * 1.5 / 24)
    assert q.occupancy[8] == pytest.approx(0.95)
    # revenue identities (B.9)
    gpr = 100 * 1500 * 12.0
    for t in range(rs.k):
        g = 1.03 ** max(0, t)
        vac = (1 - rs.occupancy[t]) * gpr * g  # no loss to lease: ip == mr
        assert rs.turnover_vacancy[t] == pytest.approx(vac)
        assert rs.base_rent[t] == pytest.approx(gpr * g - vac)
        assert rs.free_rent[t] == pytest.approx(0.01 * (gpr * g - vac))
        assert rs.ti[t] == pytest.approx(1200 * 100 * rs.occupancy[t] * 0.5 * g)
    assert rs.quantity == 100 and rs.generations == ()
    # stabilized from the start
    assert m.build_revenue(mf_input(occ_star=0.95, stab=0, mix=mix), annual_grid()).occupancy[0] == 0.95


def test_rubs_in_other_income_not_recoveries():
    m = registry.get("multifamily")
    assert m.recovery_structure_default is RecoveryStructure.OTHER_INCOME
    eff = 45_000 / (90_000 * 0.94)  # golden eff_util
    util = OpexLine(code=LineCode.UTILITIES, label="Utilities", base_amount=92_700, statement_amount=90_000,
                    gap_months=12, growth_key="utilities")  # fmt: skip
    income = (
        IncomeLine(code="other_income", label="Fees", base_amount=61_800, statement_amount=60_000, gap_months=12),
        IncomeLine(code="utility_reimbursement", label="RUBS", base_amount=46_350, statement_amount=45_000,
                   gap_months=12),
    )  # fmt: skip
    inp = mf_input(eff_util=eff, opex=(util,), income=income)
    rs = m.build_revenue(inp, annual_grid())
    rubs = rs.other_income_lines["utility_reimbursement"]
    assert rubs[0] == pytest.approx(92_700 * 0.94 * eff)
    assert rubs[1] == pytest.approx(92_700 * 1.03 * 0.94 * eff)
    assert "recoveries" not in rs.model_dump()
    assert m.superseded_income_codes(inp) == frozenset({"utility_reimbursement"})  # engine skips the input line
    assert m.recoverable_opex_codes(inp) == ()
    # variable utilities scale with occupancy / base occupancy
    util_v = util.model_copy(update={"variable_share": 1.0})
    rs_v = m.build_revenue(mf_input(eff_util=eff, opex=(util_v,), occ_star=0.97, stab=0), annual_grid())
    assert rs_v.other_income_lines["utility_reimbursement"][0] == pytest.approx(92_700 * (0.97 / 0.94) * 0.97 * eff)
    # no calibrated eff_util: no RUBS line, nothing superseded
    plain = mf_input(opex=(util,), income=income)
    assert m.build_revenue(plain, annual_grid()).other_income_lines == {}
    assert m.superseded_income_codes(plain) == frozenset()
    # in-place (B.8, golden hand calc)
    ip = m.in_place_revenue(inp)
    assert (ip.rent, ip.other_income, ip.quantity, ip.occupancy) == (1_914_000.0, 105_000.0, 100, 0.94)


def test_fees_per_unit_only_without_input_lines():
    m = registry.get("multifamily")
    rs = m.build_revenue(mf_input(other_income_per_unit=50.0), annual_grid())
    assert rs.other_income_lines["fees"][0] == pytest.approx(50.0 * 100 * 0.94 * 12)
    line = IncomeLine(code="other_income", label="Fees", base_amount=1.0, statement_amount=1.0)
    rs2 = m.build_revenue(mf_input(other_income_per_unit=50.0, income=(line,)), annual_grid())
    assert "fees" not in rs2.other_income_lines
