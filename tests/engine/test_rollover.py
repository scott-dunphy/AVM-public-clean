"""B.2 rollover generations and vacant split."""

from __future__ import annotations

import math

import pytest

from avm.contracts import Settings
from avm.engine import revenue_leased, rollover
from avm.engine.grid import build_grid


def _lp(h, **kw):
    return rollover.leasing_params(h.uta(**kw))


def test_generations_chain(h):
    # 5-year lease (expires month 60), p = 0.65, d = 9, T_new 84 / T_ren 60, MR 32, g_mkt 3%; 20-year hold so 3 rollovers fit
    lp = _lp(h, market_rent=32.0, renewal_probability=0.65, downtime_months=9.0, term_new_months=84.0, term_renewal_months=60.0)
    grid = build_grid(Settings(hold_years=20), h.make_input().analysis_start)  # K = 21, horizon 252
    c = h.cohort("office|5", 10_000.0, 300_000.0, 60.0)
    gens = rollover.cohort_generations(c, lp, grid, [0.03], [0.03])
    d_b = 0.35 * 9  # 3.15
    T_b = 0.65 * 60 + 0.35 * 84  # 68.4
    s1, x1 = 60 + d_b, 60 + d_b + T_b  # 63.15, 131.55
    s2, x2 = x1 + d_b, x1 + d_b + T_b  # 134.70, 203.10
    s3, x3 = x2 + d_b, x2 + d_b + T_b  # 206.25, 274.65 ; s4 = 277.8 >= 252 stops
    assert [g.g for g in gens] == [0, 1, 2, 3]
    assert gens[0].expiry == 60.0
    for g, (s, x) in zip(gens[1:], [(s1, x1), (s2, x2), (s3, x3)]):
        assert g.start == pytest.approx(s, abs=1e-12)
        assert g.expiry == pytest.approx(x, abs=1e-12)
        assert g.downtime == pytest.approx(d_b, abs=1e-12)
    # S_g = MR * G(g_mkt, per(x_{g-1})): per(60) = 6 -> year 6; per(131.55) = 11; per(203.1) = 17
    assert gens[1].start_rent == pytest.approx(32 * 1.03**5, rel=1e-12)
    assert gens[2].start_rent == pytest.approx(32 * 1.03**10, rel=1e-12)
    assert gens[3].start_rent == pytest.approx(32 * 1.03**16, rel=1e-12)
    assert [g.booked_period for g in gens[1:]] == [6, 12, 18]


def test_blended_downtime_and_term(h):
    lp = _lp(
        h,
        renewal_probability=0.7,
        downtime_months=6.0,
        term_new_months=84.0,
        term_renewal_months=60.0,
        free_rent_new_months=6.0,
        free_rent_renewal_months=3.0,
        ti_new=60.0,
        ti_renewal=20.0,
        lc_new=0.06,
        lc_renewal=0.03,
        renewal_rent_adjustment=-0.05,
    )
    b = rollover.blend(lp, 0.7)
    assert b.downtime == pytest.approx(0.3 * 6)
    assert b.term == pytest.approx(0.7 * 60 + 0.3 * 84)
    assert b.free == pytest.approx(0.7 * 3 + 0.3 * 6)
    assert b.ti == pytest.approx(0.7 * 20 + 0.3 * 60)
    assert b.rent_factor == pytest.approx(0.7 * 0.95 + 0.3)
    assert b.lc_factor == pytest.approx(0.7 * 0.95 * 0.03 + 0.3 * 0.06)
    # p = 0 (lease-up first generation) with downtime override
    b0 = rollover.blend(lp, 0.0, downtime=5.0)
    assert (b0.downtime, b0.term, b0.free, b0.ti, b0.rent_factor, b0.lc_factor) == (5.0, 84.0, 6.0, 60.0, 1.0, 0.06)


def test_vacant_split_stabilized_vs_structural(h):
    cs = (
        h.cohort("office|3", 60_000.0, 1.0, 30.0),
        h.cohort("office|VACANT", 30_000.0, 0.0, None),
        h.cohort("retail|VACANT", 10_000.0, 0.0, None, unit_type="retail"),
    )
    lu, st = rollover.split_vacant(cs, 100_000.0, 0.90)
    # A_leaseup = 0.9 * 100,000 - 60,000 = 30,000, split 3:1 by vacant area
    assert lu == pytest.approx({"office": 22_500.0, "retail": 7_500.0})
    assert st == pytest.approx({"office": 7_500.0, "retail": 2_500.0})
    # already above stabilized: everything vacant is structural
    lu2, st2 = rollover.split_vacant(cs, 100_000.0, 0.55)
    assert lu2 == {"office": 0.0, "retail": 0.0}
    assert st2 == {"office": 30_000.0, "retail": 10_000.0}
    # clipped to the vacant area
    lu3, st3 = rollover.split_vacant(cs, 100_000.0, 1.10)
    assert sum(lu3.values()) == pytest.approx(40_000.0) and sum(st3.values()) == pytest.approx(0.0)


def test_lease_up_first_generation(h):
    lp = _lp(h, vacant_lease_up_months=12.0, term_new_months=84.0, ti_new=60.0, free_rent_new_months=6.0)
    grid = build_grid(Settings(), h.make_input().analysis_start)
    gens = rollover.lease_up_generations(5_000.0, lp, grid, [0.03], [0.03])
    g1 = gens[0]
    assert (g1.start, g1.expiry, g1.p, g1.free, g1.ti_psf) == (6.0, 90.0, 0.0, 6.0, 60.0)
    assert g1.start_rent == 30.0
    assert gens[1].p == pytest.approx(0.6)


def test_mtm_and_expired_treated_as_mtm(h):
    lp = _lp(h, mtm_term_months=6.0, downtime_months=10.0, renewal_probability=0.6)
    grid = build_grid(Settings(), h.make_input().analysis_start)
    mtm = h.cohort("office|MTM", 1_000.0, 25_000.0, 6.0, bucket="MTM")
    expired = h.cohort("office|1", 1_000.0, 25_000.0, 0.0, bucket=1)
    for c in (mtm, expired):
        gens = rollover.cohort_generations(c, lp, grid, [0.03], [0.03])
        assert gens[0].expiry == 6.0
        assert gens[1].start == pytest.approx(6.0 + 0.4 * 10)
        assert gens[1].p == pytest.approx(0.6)


def test_beyond_horizon_never_rolls(h):
    c = h.cohort("office|BEYOND", 10_000.0, 250_000.0, 147.0, bucket="BEYOND")
    inp = h.make_input(cohorts=(c,))
    grid = build_grid(inp.settings, inp.analysis_start)
    det = revenue_leased.build_detail(inp, grid)
    gens = det.generations["office|BEYOND"]
    assert len(gens) == 1 and math.isinf(gens[0].expiry)
    s = det.schedule
    assert all(o == pytest.approx(1.0) for o in s.occupancy)
    assert sum(s.ti) == sum(s.lc) == sum(s.turnover_vacancy) == 0.0
    assert s.base_rent[10] == pytest.approx(250_000.0 * 1.02**10, rel=1e-12)
    assert det.schedule.generations[0].expiry_month is None


def test_a_whole_month_boundary_books_in_the_period_it_starts_despite_float_noise(h):
    """Downtime 9.0 from an expiry a float-epsilon short of month 123: the generation starts at month 132 (up to 1e-14),
    which books in period 12 (months 121-132), as LibreOffice does, not period 11 (2026-11-26)."""
    from avm.engine.grid import per

    lp = _lp(h, market_rent=32.0, renewal_probability=0.65, downtime_months=9.0, term_new_months=84.0,
             term_renewal_months=60.0)
    grid = build_grid(Settings(hold_years=20), h.make_input().analysis_start)
    x0 = 122.99999999999997
    assert 122.99999999999997 + 9.0 != 132.0  # the float sum is below the whole month
    assert per(131.99999999999997, grid) == 12 and per(132.0, grid) == 12
    assert per(131.9999, grid) == 11  # a real offset below the boundary is still period 11
    # first generation with p = 0 so its downtime is exactly the 9.0 printed
    gens = rollover.chain(area=10_000.0, x0=x0, first=rollover.blend(lp, 0.0), lp=lp, grid=grid,
                          g_mkt=[0.03], g_lc=[0.03])
    assert gens[0].downtime == 9.0 and gens[0].start < 132.0 and gens[0].start > 131.9999
    assert gens[0].booked_period == 12
