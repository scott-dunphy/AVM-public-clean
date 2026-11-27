"""Seniors housing module (B.9): care levels, care income, community fees, variable expenses."""

from __future__ import annotations

import pytest

from avm.contracts import IncomeLine, LineCode, OpexLine, PropertyType, Severity, UnitTypeRow
from avm.engine.grid import build_grid
from avm.engine.types import registry
from tests.types.conftest import START, annual_grid, assumptions, make_input, make_result, sched

MIX = (  # golden seniors_001
    UnitTypeRow(unit_type="il", units=40, occupied=36, in_place_monthly=3500, market_monthly=3600, sf_per_unit=600),
    UnitTypeRow(unit_type="al", units=60, occupied=51, in_place_monthly=5500, market_monthly=5600, sf_per_unit=800),
    UnitTypeRow(unit_type="mc", units=20, occupied=17, in_place_monthly=7500, market_monthly=7600, sf_per_unit=450),
)


def opex(share=0.0):
    return tuple(OpexLine(code=c, label=c.value, base_amount=a, statement_amount=a, variable_share=s)
                 for c, a, s in ((LineCode.PAYROLL, 2_800_000, share), (LineCode.DIETARY, 600_000, share),
                                 (LineCode.UTILITIES, 300_000, share), (LineCode.REAL_ESTATE_TAXES, 200_000, 0.0)))  # fmt: skip


def sn_input(*, share=0.0, income=()):
    a = assumptions(stabilized_occupancy=0.88, stab_months=24, rate_growth=sched(0.035), care_pct=0.10,
                    fee_per_move_in=3000, turnover_rate=0.40, reserve_rate=400, variable_share_default=0.45)  # fmt: skip
    return make_input(PropertyType.SENIORS, nra=81_000, prop={"unit_count": 120}, assumptions_=a, unit_mix=MIX,
                      opex_lines=opex(share), other_income_lines=income, base_occ=0.87)  # fmt: skip


def level(o0, t_mid):
    return o0 + (0.88 - o0) * min(1.0, t_mid / 24)


def test_care_levels_and_variable_expense_flag():
    m = registry.get("seniors")
    assert m.unit_types == ("il", "al", "mc")
    inp = sn_input(income=(IncomeLine(code="other_income", label="Care", base_amount=618_000,
                                      statement_amount=600_000, gap_months=12),))  # fmt: skip
    grid = annual_grid()
    levels = m.care_level_occupancy(inp, grid)
    assert levels["il"][0] == pytest.approx(level(0.9, 6)) and levels["il"][0] < 0.9  # IL trends down to 0.88
    assert levels["al"][0] == pytest.approx(level(0.85, 6)) and levels["al"][0] > 0.85
    assert levels["mc"][2] == pytest.approx(0.88)
    rs = m.build_revenue(inp, grid)
    base1 = sum(u.units * level(u.occupied / u.units, 6) * u.in_place_monthly * 12 for u in MIX)
    assert rs.base_rent[0] == pytest.approx(base1)
    assert rs.base_rent[1] == pytest.approx(sum(u.units * level(u.occupied / u.units, 18) * u.in_place_monthly * 12
                                                for u in MIX) * 1.035)  # fmt: skip
    vac1 = sum(u.units * (1 - level(u.occupied / u.units, 6)) * u.in_place_monthly * 12 for u in MIX)
    assert rs.turnover_vacancy[0] == pytest.approx(vac1)
    assert rs.occupancy[0] == pytest.approx(sum(u.units * level(u.occupied / u.units, 6) for u in MIX) / 120)
    assert rs.other_income_lines["care"] == pytest.approx(tuple(0.10 * b for b in rs.base_rent))
    assert m.superseded_income_codes(inp) == frozenset({"other_income"})
    ip = m.in_place_revenue(inp)  # golden hand calc
    assert (ip.rent, ip.other_income, ip.quantity) == (6_408_000.0, 600_000.0, 120)
    # variable expense: labor/dietary/utilities arriving with share 0 get the 0.45 default and a warning
    assert m.variable_share_defaults(inp) == {LineCode.PAYROLL: 0.45, LineCode.DIETARY: 0.45, LineCode.UTILITIES: 0.45}
    flags = m.type_checks(inp, make_result(inp))
    assert [(f.rule_code, f.severity) for f in flags] == [("V-EN-12", Severity.INFO), ("V-EN-12", Severity.WARN)]
    assert "going concern" in flags[0].message and flags[1].field == "opex_lines.variable_share"
    ok = sn_input(share=0.45)
    assert m.variable_share_defaults(ok) == {}
    assert [f.severity for f in m.type_checks(ok, make_result(ok))] == [Severity.INFO]
    # margin check on the result schedule
    k = grid.k
    low = make_result(ok, {"noi": (1_000_000.0,) * k, "egi": (7_000_000.0,) * k})
    (_, margin) = m.type_checks(ok, low)
    assert margin.field == "noi_margin" and margin.observed == pytest.approx(1 / 7) and margin.threshold == 0.20
    fine = make_result(ok, {"noi": (2_000_000.0,) * k, "egi": (7_000_000.0,) * k})
    assert len(m.type_checks(ok, fine)) == 1


def test_community_fees():
    m = registry.get("seniors")
    rs = m.build_revenue(sn_input(), annual_grid())
    occ_units1 = sum(u.units * level(u.occupied / u.units, 6) for u in MIX)
    assert rs.other_income_lines["community_fees"][0] == pytest.approx(3000 * occ_units1 * 0.40)
    assert rs.other_income_lines["community_fees"][-1] == pytest.approx(3000 * 120 * 0.88 * 0.40)  # no growth
    q = m.build_revenue(sn_input(), build_grid("quarterly", START, 10))
    occ_q1 = sum(u.units * level(u.occupied / u.units, 1.5) for u in MIX)
    assert q.other_income_lines["community_fees"][0] == pytest.approx(3000 * occ_q1 * 0.40 * 0.25)
