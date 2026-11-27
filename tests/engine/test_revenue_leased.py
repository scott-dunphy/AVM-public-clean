"""B.2 leased revenue kernel: single-lease hand calculation, occupancy, escalation."""

from __future__ import annotations

import pytest

from avm.engine import revenue_leased
from avm.engine.grid import build_grid


def _run(inp):
    return revenue_leased.build(inp, build_grid(inp.settings, inp.analysis_start))


def test_single_lease_hand_calc(h):
    """One 10,000 SF lease at $25/SF expiring month 30; hand-computed table, annual grid, K = 11.

    Library: MR 30, g_mkt 3%, g_ip 2%, g_new 2.5%, p 0.6, d 10, T 60/60, TI 50/20, LC .06/.03,
    FR 4/2, g_lc = opex growth 3%.
    Blends: d_b = 4, T_b = 60, fr_b = 2.8, ti_b = 32, lc_blend = 0.042.
    Gen 1: s = 34, x = 94, S1 = 30 * 1.03^2 (per(30) = 3).  Gen 2: s = 98, x = 158, S2 = 30 * 1.03^7 (per(94) = 8).
    Gen 3 would start at 162 >= 132: not generated.
    """
    inp = h.make_input()
    s = _run(inp)
    A, R, MR = 10_000.0, 250_000.0, 30.0
    S1, S2 = MR * 1.03**2, MR * 1.03**7
    mo1, mo2 = A * S1 / 12, A * S2 / 12  # monthly rent of each generation before escalation
    exp_base = [
        R,
        R * 1.02,
        R / 12 * 1.02**2 * 6 + mo1 * 2,  # in place 24-30; gen 1 34-36, steps 0
        mo1 * 12,  # mid 42: steps 0
        mo1 * 1.025 * 12,  # mid 54: steps 1
        mo1 * 1.025**2 * 12,
        mo1 * 1.025**3 * 12,
        mo1 * 1.025**4 * 10,  # gen 1 84-94, mid 90: steps 4
        mo2 * 10,  # gen 2 98-108, mid 102: steps 0
        mo2 * 1.025 * 12,
        mo2 * 1.025**2 * 12,
    ]
    exp_free = [0, 0, mo1 * 2, mo1 * 0.8, 0, 0, 0, 0, mo2 * 2.8, 0, 0]
    exp_down = [0, 0, A * MR * 1.03**2 / 12 * 4, 0, 0, 0, 0, A * MR * 1.03**7 / 12 * 2, A * MR * 1.03**8 / 12 * 2, 0, 0]
    avg_esc = (1.025**5 - 1) / (0.025 * 5)
    exp_ti = [0, 0, A * 32 * 1.03**2, 0, 0, 0, 0, 0, A * 32 * 1.03**8, 0, 0]
    exp_lc = [0, 0, A * MR * 1.03**2 * 5 * avg_esc * 0.042, 0, 0, 0, 0, 0, A * MR * 1.03**7 * 5 * avg_esc * 0.042, 0, 0]
    exp_occ = [1, 1, 8 / 12, 1, 1, 1, 1, 10 / 12, 10 / 12, 1, 1]
    for name, got, exp in [
        ("base_rent", s.base_rent, exp_base),
        ("free_rent", s.free_rent, exp_free),
        ("turnover_vacancy", s.turnover_vacancy, exp_down),
        ("ti", s.ti, exp_ti),
        ("lc", s.lc, exp_lc),
        ("occupancy", s.occupancy, exp_occ),
    ]:
        assert len(got) == 11
        for t, (g, e) in enumerate(zip(got, exp), 1):
            assert g == pytest.approx(e, rel=1e-9, abs=1e-9), f"{name} period {t}: {g} != {e}"
    assert [g.generation for g in s.generations] == [0, 1, 2]


def test_occupancy_is_area_time_weighted(h):
    cs = (
        h.cohort("office|3", 10_000.0, 250_000.0, 30.0),
        h.cohort("office|BEYOND", 5_000.0, 125_000.0, 200.0, bucket="BEYOND"),
        h.cohort("office|VACANT", 5_000.0, 0.0, None),
    )
    # occ* 0.75: lease-up = max(0, 15,000 - 15,000) = 0 -> 5,000 SF structural
    inp = h.make_input(cohorts=cs, nra=20_000.0, a=h.assumptions(stabilized_occupancy=h.S(0.75)))
    s = _run(inp)
    assert s.occupancy[0] == pytest.approx(15_000 / 20_000)
    assert s.occupancy[2] == pytest.approx((10_000 * 8 + 5_000 * 12) / (12 * 20_000))
    assert s.occ_in_place[2] == pytest.approx((10_000 * 6 + 5_000 * 12) / (12 * 20_000))
    assert s.occ_rolled[2] == pytest.approx(10_000 * 2 / (12 * 20_000))
    for o, a, b in zip(s.occupancy, s.occ_in_place, s.occ_rolled):
        assert o == pytest.approx(a + b)
    # structural vacancy at market every period
    assert s.turnover_vacancy[0] == pytest.approx(5_000 * 30.0)
    assert s.turnover_vacancy[1] == pytest.approx(5_000 * 30.0 * 1.03)


def test_in_place_escalation_default_and_override(h):
    default = _run(h.make_input())
    assert default.base_rent[1] == pytest.approx(250_000.0 * 1.02)
    over = _run(h.make_input(cohorts=(h.cohort("office|3", 10_000.0, 250_000.0, 30.0, escalation_pct=0.05),)))
    assert over.base_rent[1] == pytest.approx(250_000.0 * 1.05)
    assert over.base_rent[0] == pytest.approx(250_000.0)


def test_free_rent_remaining_in_year_one(h):
    s = _run(h.make_input(cohorts=(h.cohort("office|3", 10_000.0, 240_000.0, 30.0, free_rent_remaining=3.0),)))
    assert s.free_rent[0] == pytest.approx(240_000.0 / 12 * 3)


def test_in_place_revenue_leased(office_input):
    ip = revenue_leased.in_place_revenue(office_input)
    assert (ip.rent, ip.occupied_quantity, ip.quantity, ip.occupancy) == (1_230_000.0, 40_000.0, 50_000.0, 0.8)
    assert ip.other_income == 60_000.0
