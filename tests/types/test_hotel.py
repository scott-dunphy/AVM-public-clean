"""Hotel module (B.9 unit kernel): rooms revenue from keys, occupancy and ADR; going-concern flag; no hotel index."""

from __future__ import annotations

import pytest

from avm.contracts import PropertyType, Severity, UnitTypeRow
from avm.engine.types import registry
from tests.types.conftest import annual_grid, assumptions, make_input, make_result, sched

KEYS, OCC0, ADR = 150, 0.80, 200.0
MIX = (UnitTypeRow(unit_type="hotel_keys", units=KEYS, occupied=round(KEYS * OCC0), in_place_monthly=ADR * 365 / 12,
                   market_monthly=ADR * 365 / 12, sf_per_unit=0),)


def hotel_input(**over):
    a = assumptions(stabilized_occupancy=0.70, stab_months=12, rate_growth=sched(0.03), reserve_rate=1_200)
    return make_input(PropertyType.HOTEL, nra=52_500, prop={"unit_count": KEYS}, assumptions_=a, unit_mix=MIX,
                      opex_lines=(), other_income_lines=(), base_occ=OCC0, **over)


def test_hotel_is_registered_as_a_unit_kernel_with_the_carrier_unit_type():
    m = registry.get("hotel")
    assert m.key is PropertyType.HOTEL and m.kernel == "unit"
    assert m.unit_types == ("hotel_keys",)
    assert m.ncreif_type == "Hotel" and m.ncreif_subtype is None


def test_rooms_revenue_is_keys_times_occupancy_times_adr_times_365():
    m = registry.get("hotel")
    grid = annual_grid()
    rs = m.build_revenue(hotel_input(), grid)
    # occupancy ramps from 0.80 to 0.70 over 12 months: year-1 period midpoint is 6 months -> 0.70 (already at stab)
    occ1 = 0.80 + (0.70 - 0.80) * min(1.0, 6 / 12)
    assert rs.base_rent[0] == pytest.approx(KEYS * occ1 * ADR * 365)
    assert rs.turnover_vacancy[0] == pytest.approx(KEYS * (1 - occ1) * ADR * 365)
    # year 2 grows ADR by rate_growth
    assert rs.base_rent[1] == pytest.approx(KEYS * 0.70 * ADR * 365 * 1.03)
    assert rs.occupancy[1] == pytest.approx(0.70)


def test_no_other_income_lines_and_no_superseded_codes_in_phase_a():
    m = registry.get("hotel")
    rs = m.build_revenue(hotel_input(), annual_grid())
    assert dict(rs.other_income_lines) == {}
    assert m.superseded_income_codes(hotel_input()) == frozenset()


def test_going_concern_flag_only():
    m = registry.get("hotel")
    inp = hotel_input()
    flags = m.type_checks(inp, make_result(inp))
    assert [(f.rule_code, f.severity) for f in flags] == [("V-EN-12", Severity.INFO)]
    assert "going concern" in flags[0].message


def test_hotel_weights_have_no_index_approach():
    from avm.contracts import Approach
    from avm.contracts.config import DEFAULT_WEIGHTS

    w = DEFAULT_WEIGHTS[PropertyType.HOTEL]
    assert w[Approach.INDEX] == 0.0
    assert w[Approach.DCF] + w[Approach.CAP] == pytest.approx(1.0)
