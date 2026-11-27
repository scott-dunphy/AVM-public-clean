"""B.4 operating expenses."""

from __future__ import annotations

import pytest

from avm.engine import cashflow, opex, revenue_leased
from avm.engine.grid import build_grid


def _lines(inp):
    grid = build_grid(inp.settings, inp.analysis_start)
    return cashflow.build(inp, grid, revenue_leased.build(inp, grid)).lines


def test_growth_keys(h):
    a = h.assumptions(insurance_growth=h.sched(0.05), opex_growth=h.sched(0.03), tax_growth=h.sched(0.02))
    inp = h.make_input(
        a=a,
        opex_lines=(
            h.opex_line("real_estate_taxes", 100.0, growth_key="tax"),
            h.opex_line("insurance", 100.0, growth_key="insurance"),
            h.opex_line("utilities", 100.0, growth_key="utilities"),  # no own schedule -> opex
            h.opex_line("general_admin", 100.0, growth_key="none"),
        ),
    )
    L = _lines(inp)
    for t in range(11):
        assert L["opex.real_estate_taxes"][t] == pytest.approx(100 * 1.02**t)
        assert L["opex.insurance"][t] == pytest.approx(100 * 1.05**t)
        assert L["opex.utilities"][t] == pytest.approx(100 * 1.03**t)
        assert L["opex.general_admin"][t] == 100.0


def test_growth_schedule_by_year_last_value_held(h):
    inp = h.make_input(a=h.assumptions(opex_growth=h.sched(0.0, 0.10, 0.05)), opex_lines=(h.opex_line("payroll", 100.0),))
    L = _lines(inp)["opex.payroll"]
    assert L[:4] == pytest.approx([100.0, 110.0, 115.5, 121.275])


def test_variable_share_scales_with_occupancy(h):
    # BEYOND lease: occupancy 1.0 throughout; base-period occupancy 0.8; v = 0.5
    inp = h.make_input(
        cohorts=(h.cohort("office|BEYOND", 10_000.0, 1.0, 200.0, bucket="BEYOND"),),
        base_occupancy=0.8,
        opex_lines=(h.opex_line("utilities", 1_000.0, growth_key="none", variable_share=0.5),),
    )
    assert _lines(inp)["opex.utilities"][0] == pytest.approx(1_000.0 * (0.5 + 0.5 * 1.0 / 0.8))
    # quarterly: Delta = 0.25
    from avm.contracts import Settings

    q = inp.model_copy(update={"settings": Settings(frequency="quarterly")})
    assert _lines(q)["opex.utilities"][0] == pytest.approx(250.0 * (0.5 + 0.5 / 0.8))


def test_mgmt_fee_pct_of_egi(h):
    inp = h.make_input(opex_lines=(h.opex_line("insurance", 10_000.0), h.opex_line("management_fee", 1.0, pct_of_egi=0.04)))
    L = _lines(inp)
    for t in range(11):
        assert L["management_fee"][t] == pytest.approx(0.04 * L["egi"][t])
        assert L["total_opex"][t] == pytest.approx(L["opex.insurance"][t] + L["management_fee"][t])
    assert opex.fee_pct(inp) == 0.04
    # no fee line: library mgmt_fee_pct
    assert opex.fee_pct(h.make_input()) == 0.03


def test_mgmt_fee_floor_lifts_a_lower_rate(h):
    """Admin library minimum fee (2026-11-20): phi = max(fee rate, floor); a higher rate is untouched."""
    from avm.contracts.inputs import SF

    lib = lambda v: SF.model_validate({"value": v, "unit": "rate", "prov": {  # noqa: E731
        "source_type": "library", "locator": "test", "resolution_level": "type"}})
    base = h.make_input()
    floored = base.model_copy(update={"assumptions": base.assumptions.model_copy(update={"mgmt_fee_floor_pct": lib(0.04)})})
    assert opex.fee_pct(base) == 0.03 and opex.fee_pct(floored) == 0.04
    L = _lines(floored)
    assert L["management_fee"][1] == pytest.approx(0.04 * L["egi"][1])
    high = h.make_input(opex_lines=(h.opex_line("management_fee", 1.0, pct_of_egi=0.05),))
    high = high.model_copy(update={"assumptions": high.assumptions.model_copy(update={"mgmt_fee_floor_pct": lib(0.04)})})
    assert opex.fee_pct(high) == 0.05
    # no floor set: not written, so input hashes of existing loans do not move
    assert "mgmt_fee_floor_pct" not in base.assumptions.model_dump()
