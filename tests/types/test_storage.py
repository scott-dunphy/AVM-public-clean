"""Self-storage module (B.9): in-place rate roll to street, ECRI, churn, ancillary."""

from __future__ import annotations

import pytest

from avm.contracts import IncomeLine, PropertyType, Severity, UnitTypeRow
from avm.engine.grid import build_grid
from avm.engine.types import registry
from tests.types.conftest import START, annual_grid, assumptions, make_input, make_result

MIX = (  # golden storage_001
    UnitTypeRow(unit_type="cc_small", units=200, occupied=180, in_place_monthly=120, market_monthly=130, sf_per_unit=75),
    UnitTypeRow(unit_type="du_large", units=100, occupied=88, in_place_monthly=200, market_monthly=190, sf_per_unit=300),
)


def st_input(*, mix=MIX, growth=0.03, ecri=0.08, disc=0.10, stab=18, occ_star=0.90, income=()):
    a = assumptions(growth=growth, stabilized_occupancy=occ_star, stab_months=stab, moveout_monthly=0.06,
                    ecri_annual=ecri, move_in_discount=disc, anc_pct=0.05, reserve_rate=0.15)  # fmt: skip
    return make_input(PropertyType.SELF_STORAGE, nra=45_000, prop={"unit_count": 300}, assumptions_=a, unit_mix=mix,
                      other_income_lines=income, base_occ=0.89)  # fmt: skip


def test_in_place_rate_converges_to_street():
    m = registry.get("self_storage")
    one = (UnitTypeRow(unit_type="cc_small", units=100, occupied=90, in_place_monthly=100, market_monthly=130,
                       sf_per_unit=75),)  # fmt: skip
    grid = build_grid("annual", START, 30)
    path = m.in_place_rate_paths(st_input(mix=one, growth=0.0, ecri=0.0), grid)["cc_small"]
    target = 130 * 0.9  # street net of move-in discount
    assert all(a < b for a, b in zip(path, path[1:]))  # monotone toward street
    assert path[-1] == pytest.approx(target, abs=1e-6)
    # with ECRI the fixed point is churn*s*(1-d) / (1 - (1-churn)(1+ecri))
    churn = 1 - 0.94**12
    path_e = m.in_place_rate_paths(st_input(mix=one, growth=0.0, ecri=0.08), grid)["cc_small"]
    assert path_e[-1] == pytest.approx(churn * target / (1 - (1 - churn) * 1.08), rel=1e-9)


def test_ecri_and_churn_hand_calc():
    m = registry.get("self_storage")
    # annual: churn = 1 - 0.94^12 = 0.524036...
    c = 1 - 0.94**12
    ip1 = (1 - c) * 120 * 1.08 + c * 130 * 0.9
    ip2 = (1 - c) * ip1 * 1.08 + c * 130 * 1.03 * 0.9
    du1 = (1 - c) * 200 * 1.08 + c * 190 * 0.9
    paths = m.in_place_rate_paths(st_input(), annual_grid())
    assert paths["cc_small"][:2] == pytest.approx((ip1, ip2), rel=1e-12)
    assert paths["du_large"][0] == pytest.approx(du1, rel=1e-12)
    rs = m.build_revenue(st_input(), annual_grid())
    occ1 = 268 / 300 + (0.90 - 268 / 300) * 6 / 18
    assert rs.occupancy[0] == pytest.approx(occ1)
    assert rs.base_rent[0] == pytest.approx((200 * ip1 + 100 * du1) * occ1 * 12)
    assert rs.turnover_vacancy[0] == pytest.approx((200 * 130 + 100 * 190) * (1 - occ1) * 12)
    assert rs.free_rent == (0.0,) * rs.k and rs.ti == (0.0,) * rs.k
    # quarterly: churn over 3 months, ECRI pro rata
    cq = 1 - 0.94**3
    q1 = (1 - cq) * 120 * (1 + 0.08 * 0.25) + cq * 130 * 0.9
    q2 = (1 - cq) * q1 * (1 + 0.08 * 0.25) + cq * 130 * 0.9
    q5 = m.in_place_rate_paths(st_input(), build_grid("quarterly", START, 10))["cc_small"]
    assert q5[:2] == pytest.approx((q1, q2), rel=1e-12)


def test_ancillary_pct():
    m = registry.get("self_storage")
    income = (IncomeLine(code="other_income", label="Ancillary", base_amount=25_750, statement_amount=25_000,
                         gap_months=12),)  # fmt: skip
    inp = st_input(income=income)
    rs = m.build_revenue(inp, annual_grid())
    assert rs.other_income_lines["ancillary"] == pytest.approx(tuple(0.05 * b for b in rs.base_rent))
    assert m.superseded_income_codes(inp) == frozenset({"other_income"})  # modelled, not projected twice
    ip = m.in_place_revenue(inp)  # golden hand calc
    assert (ip.rent, ip.other_income, ip.quantity) == (470_400.0, 25_000.0, 300)
    assert rs.quantity == 45_000  # reserves are per SF for storage


def test_in_place_above_street_flag():
    m = registry.get("self_storage")
    inp = st_input()
    assert m.type_checks(inp, make_result(inp)) == []
    hot = (UnitTypeRow(unit_type="cc_small", units=10, occupied=9, in_place_monthly=170, market_monthly=130,
                       sf_per_unit=75),)  # fmt: skip
    bad = st_input(mix=hot)
    (f,) = m.type_checks(bad, make_result(bad))
    assert f.rule_code == "V-EN-12" and f.severity is Severity.WARN and f.observed == pytest.approx(170 / 130 - 1)
