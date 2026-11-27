"""B.3 / B.6 identities and the quarterly-vs-annual aggregation check."""

from __future__ import annotations

import pytest

from avm.contracts import Settings
from avm.engine import cashflow, revenue_leased
from avm.engine.grid import build_grid


def _build(inp):
    grid = build_grid(inp.settings, inp.analysis_start)
    det = revenue_leased.build_detail(inp, grid)
    return grid, det, cashflow.build(inp, grid, det.schedule).lines


def test_egi_identity(office_input):
    _, _, L = _build(office_input)
    oi = [sum(v[t] for k, v in L.items() if k.startswith("other_income.")) for t in range(11)]
    a = office_input.assumptions
    for t in range(11):
        basis = L["potential_rent"][t] + L["recoveries"][t] + oi[t]
        assert L["potential_rent"][t] == pytest.approx(L["base_rent"][t] + L["turnover_vacancy"][t], abs=0.01)
        assert L["general_vacancy"][t] == pytest.approx(max(0.0, a.general_vacancy_pct.value * basis - L["turnover_vacancy"][t]), abs=0.01)
        assert L["credit_loss"][t] == pytest.approx(a.credit_loss_pct.value * (basis - L["turnover_vacancy"][t]), abs=0.01)
        egi = L["base_rent"][t] - L["free_rent"][t] + L["recoveries"][t] + oi[t] - L["general_vacancy"][t] - L["credit_loss"][t]
        assert L["egi"][t] == pytest.approx(egi, abs=0.01)
        opx = sum(v[t] for k, v in L.items() if k.startswith("opex.")) + L["management_fee"][t]
        assert L["total_opex"][t] == pytest.approx(opx, abs=0.01)
        assert L["noi"][t] == pytest.approx(L["egi"][t] - L["total_opex"][t], abs=0.01)
        cf = L["noi"][t] - L["ti"][t] - L["lc"][t] - L["reserves"][t] - L["capital_items"][t]
        assert L["cash_flow"][t] == pytest.approx(cf, abs=0.01)
    # year-1 hand checks on the golden: reserves 0.25 * 50,000; roof in period 1; parking restated 61,800
    assert L["reserves"][0] == pytest.approx(12_500.0)
    assert L["capital_items"][:2] == [150_000.0, 0.0]
    assert L["other_income.parking"][0] == pytest.approx(61_800.0)


def test_general_vacancy_offset_by_turnover(h):
    # half the building structurally vacant: turnover vacancy far exceeds gv * basis
    cs = (h.cohort("office|BEYOND", 5_000.0, 150_000.0, 200.0, bucket="BEYOND"), h.cohort("office|VACANT", 5_000.0, 0.0, None))
    inp = h.make_input(cohorts=cs, a=h.assumptions(stabilized_occupancy=h.S(0.5)))
    _, _, L = _build(inp)
    assert all(g == 0.0 for g in L["general_vacancy"])
    # fully leased: GV is the plain allowance
    _, _, L2 = _build(h.make_input(cohorts=(cs[0].model_copy(update={"area": 10_000.0}),)))
    assert L2["general_vacancy"][0] == pytest.approx(0.05 * 150_000.0)
    assert all(g >= 0 for g in L2["general_vacancy"])


def _annualize(vals, per_year=4):
    return [sum(vals[i : i + per_year]) for i in range(0, len(vals), per_year)]


def test_quarterly_sums_to_annual_linear_lines(office_input):
    _, det_a, La = _build(office_input)
    q_inp = office_input.model_copy(update={"settings": Settings(frequency="quarterly")})
    grid_q, det_q, Lq = _build(q_inp)
    assert grid_q.k == 44
    exact = {
        "base_rent_g0": (det_a.base_rent_g0, det_q.base_rent_g0),
        "turnover_vacancy": (La["turnover_vacancy"], Lq["turnover_vacancy"]),
        "reserves": (La["reserves"], Lq["reserves"]),
        "ti": (La["ti"], Lq["ti"]),
        "lc": (La["lc"], Lq["lc"]),
    }
    exact.update({k: (La[k], Lq[k]) for k in La if k.startswith("opex.")})
    for name, (ann, qtr) in exact.items():
        for y, (a, q) in enumerate(zip(ann, _annualize(qtr)), 1):
            assert q == pytest.approx(a, rel=1e-9, abs=1e-6), f"{name} year {y}"
    # step/max lines: only required to be close (not asserted equal)
    for name in ("noi", "egi"):
        for a, q in zip(La[name], _annualize(Lq[name])):
            assert q == pytest.approx(a, rel=0.01)
