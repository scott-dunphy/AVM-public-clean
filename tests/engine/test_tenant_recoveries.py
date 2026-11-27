"""Tenant-by-tenant recoveries (2026-11-23, user: "build recoveries individually by tenant (not by suite but tenant)")."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import EngineInput, Grid, TenantTerms
from avm.engine import recoveries, tenant_recoveries as tr
from avm.engine.run import value_loan
from avm.ingest.assemble import _opex_by_year, _tenant_share, tenant_terms
from tests.integration import pipeline


def _inp(tmp_path, loan="office_001", **upd) -> EngineInput:
    inp = pipeline.build_input(tmp_path, loan)[0]
    if not upd:
        return inp
    d = inp.model_dump()
    d.pop("input_hash", None)
    d.update(upd)
    return EngineInput.model_validate(d)


def _bare(inp: EngineInput) -> list[dict]:
    """The tenants with every rent-roll term taken off (building terms)."""
    return [{**t.model_dump(), "structure": None, "base_year": None, "expense_stop_psf": None, "pro_rata_share": None}
            for t in inp.tenants]


@pytest.mark.parametrize("loan", ["office_001", "mall_001", "datacenter_002"])
def test_building_terms_equal_the_building_path(tmp_path, loan):
    inp = _inp(tmp_path, loan)
    inp = _inp(tmp_path / "b", loan, tenants=_bare(inp))
    res = value_loan(inp, sensitivities=False)
    t = res.tenant_recoveries
    assert t is not None and t.factor == 1.0 and not tr.any_own(inp)
    fwd = res.schedule.lines["recoveries"]
    assert tr.line(t) == pytest.approx(fwd, rel=1e-12, abs=1e-9)
    assert sum(r.by_period[0] for r in t.tenants) > 0


def test_rent_roll_structure_same_as_building_is_building_terms(tmp_path):
    """office_001's rent roll marks every lease base year, as the building: building terms, nothing moves."""
    inp = _inp(tmp_path)
    assert all(t.structure is not None for t in inp.tenants) and not tr.any_own(inp)
    res = value_loan(inp, sensitivities=False)
    assert not res.tenant_recoveries.drives and {r.terms for r in res.tenant_recoveries.tenants} == {"building"}
    assert tr.line(res.tenant_recoveries) == pytest.approx(res.schedule.lines["recoveries"], rel=1e-12)


def test_efficiency_override_keeps_the_building_path(tmp_path):
    from avm.contracts import RecoverySource

    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    rc = {**inp.recovery.model_dump(), "source": RecoverySource.OVERRIDE, "efficiency": 0.30}
    inp2 = _inp(tmp_path / "b", tenants=tn, recovery=rc)
    res = value_loan(inp2, sensitivities=False)
    assert not tr.any_own(inp2) and not res.tenant_recoveries.drives
    from avm.engine import recoveries as rec
    assert res.in_place.rev_components["recoveries"] == pytest.approx(rec.in_place(inp2, res.in_place.occupancy))


def test_stop_sources(tmp_path):
    inp = _inp(tmp_path)
    nra = inp.property.nra_sf
    grid = Grid.build(inp.settings.frequency, inp.settings.hold_years, inp.analysis_start)
    assert inp.analysis_start == date(2026, 10, 1) and grid.m == 12
    pool = [recoveries.rec_opex_base(inp) * (1.03 ** (t - 1)) for t in range(1, grid.k + 1)]
    t0 = inp.tenants[0]
    hist = tr.history_pools(inp)
    assert set(hist) == {2025, 2026}  # Oct-Sep statement years, keyed by the calendar year holding most of each

    def stop(**kw):
        return tr.tenant_stop(inp, t0.model_copy(update=kw), nra, pool, grid)

    assert stop(expense_stop_psf=6.0) == (6.0 * nra, "expense_stop")
    assert stop(base_year=2025) == (hist[2025], "statement_year")
    # calendar 2027 = months 3..15 from 2026-10-01: 9 months of analysis year 1, 3 of year 2
    assert stop(base_year=2027) == (pytest.approx(0.75 * pool[0] + 0.25 * pool[1]), "projected")
    assert stop(base_year=2026)[1] == "statement_year"  # the Oct-25..Sep-26 base period is 2026
    assert stop(base_year=2028) == (pytest.approx(0.75 * pool[1] + 0.25 * pool[2]), "projected")
    assert stop(base_year=2040)[0] == float("inf")
    g = inp.assumptions.growth("opex").rate(1)
    assert stop(base_year=2022) == (pytest.approx(hist[2025] / (1 + g) ** 3), "backcast")
    assert stop() == (recoveries.base_stop(inp), "building")


def test_history_pool_on_the_engine_basis(tmp_path):
    """The statement-year stop pools what the engine pools: an override making taxes non-recoverable drops them."""
    inp = _inp(tmp_path)
    hist = tr.history_pools(inp)
    lines = [ln.model_dump() for ln in inp.opex_lines]
    for ln in lines:
        if ln["code"] == "real_estate_taxes":
            ln["recoverable"] = False
    inp2 = _inp(tmp_path / "b", opex_lines=lines)
    taxes = inp.recovery.opex_by_year["2025"]["real_estate_taxes"]
    assert tr.history_pools(inp2)[2025] == pytest.approx(hist[2025] - taxes)


def test_calibration_and_direct_cap(tmp_path):
    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    tn[1].update(structure="gross")
    inp2 = _inp(tmp_path / "b", tenants=tn)
    res = value_loan(inp2, sensitivities=False)
    t = res.tenant_recoveries
    rc, bp = inp2.recovery, inp2.base_period
    reimb = rc.reimb_hist if rc.reimb_hist is not None else bp.recoveries
    occ_h = rc.occ_hist if rc.occ_hist is not None else bp.occupancy
    assert t.target == pytest.approx(reimb / occ_h * t.occupancy)
    assert t.factor == pytest.approx(t.target / t.base_build)
    assert res.in_place.rev_components["recoveries"] == pytest.approx(t.factor * t.base_build)
    gross = next(r for r in t.tenants if r.structure == "gross")
    assert gross.by_period == tuple(0.0 for _ in gross.by_period) and gross.terms == "rent_roll"
    assert res.schedule.lines["recoveries"] == pytest.approx(tr.line(t))


def test_factor_is_clamped(tmp_path):
    inp = _inp(tmp_path)
    tn = [{**t.model_dump(), "structure": "gross"} for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.001)  # tiny build: raw factor far above 4
    res = value_loan(_inp(tmp_path / "b", tenants=tn), sensitivities=False)
    t = res.tenant_recoveries
    assert t.factor_raw > tr.FACTOR_MAX and t.factor == tr.FACTOR_MAX and "clamped" in t.note


def test_tenants_must_cover_the_leased_cohorts(tmp_path):
    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants][1:]  # one tenant missing
    inp2 = _inp(tmp_path / "b", tenants=tn)
    assert not tr.covers(inp2)
    res = value_loan(inp2, sensitivities=False)
    assert res.tenant_recoveries is None and not tr.any_own(inp2)


def test_tenant_terms_pool_suites_by_tenant(tmp_path):
    inp = _inp(tmp_path)
    s0 = inp.rent_roll[0]
    a = s0.model_copy(update={"suite_id": "A1", "tenant_name": "Acme  Corp", "area_sf": 1000.0, "recovery_type": "net",
                              "base_year": 2024, "pro_rata_share": 0.01, "recoveries_annual": 1200.0})
    b = s0.model_copy(update={"suite_id": "A2", "tenant_name": "acme corp", "area_sf": 3000.0, "recovery_type": "base_year",
                              "pro_rata_share": 0.03, "recoveries_annual": 0.0})
    c = s0.model_copy(update={"suite_id": "V", "tenant_name": "VACANT"})
    cohorts = [inp.cohorts[0].model_copy(update={"cohort_id": s0.cohort_id})]
    (t,) = tenant_terms((a, b, c), cohorts)
    assert isinstance(t, TenantTerms) and t.suite_ids == ("A1", "A2") and t.area == 4000.0
    assert t.structure.value == "base_year"  # the largest suite's
    assert t.base_year == 2024 and t.pro_rata_share == pytest.approx(0.04) and t.billed_recoveries == 1200.0
    assert t.cohort_areas == {s0.cohort_id: 4000.0}
    assert tenant_terms((a,), [inp.cohorts[0].model_copy(update={"cohort_id": "other|1"})]) == ()


def test_opex_by_year_from_full_actual_years():
    from avm.contracts import LineCode, OperationsRow, PeriodType, Section

    def row(start, end, code, amt, pt=PeriodType.ACTUAL, occ=0.9):
        return OperationsRow(period_start=start, period_end=end, period_type=pt, line_code=code, line_label=code.value,
                             section=Section.OPEX, amount=amt, recoverable=True, occupancy_pct=occ)

    rows = [row(date(2024, 1, 1), date(2024, 12, 31), LineCode.REAL_ESTATE_TAXES, 100.0),
            row(date(2024, 1, 1), date(2024, 12, 31), LineCode.GENERAL_ADMIN, 50.0),
            row(date(2024, 1, 1), date(2024, 12, 31), LineCode.MANAGEMENT_FEE, 30.0),
            row(date(2025, 1, 1), date(2025, 12, 31), LineCode.REAL_ESTATE_TAXES, 110.0, occ=0.8),
            row(date(2025, 1, 1), date(2025, 12, 31), LineCode.REAL_ESTATE_TAXES, 999.0, PeriodType.BUDGET),
            row(date(2026, 1, 1), date(2026, 6, 30), LineCode.REAL_ESTATE_TAXES, 60.0)]
    by, occ = _opex_by_year(rows)
    assert by == {"2024": {"real_estate_taxes": 100.0, "general_admin": 50.0}, "2025": {"real_estate_taxes": 110.0}}
    assert occ == {"2024": 0.9, "2025": 0.8}


def test_tenant_share_printed_once_or_per_suite(tmp_path):
    class R:
        def __init__(self, s):
            self.pro_rata_share = s

    assert _tenant_share([R(0.3), R(0.3)]) == 0.3  # the tenant's share repeated on each suite
    assert _tenant_share([R(0.1), R(0.2)]) == pytest.approx(0.3)
    assert _tenant_share([R(0.6), R(0.5)]) is None  # above 100%: no share
    assert _tenant_share([R(None)]) is None


def test_unnamed_suites_are_never_one_tenant(tmp_path):
    from avm.contracts.files import UNNAMED_TENANT

    inp = _inp(tmp_path)
    s0 = inp.rent_roll[0]
    rows = [s0.model_copy(update={"suite_id": f"U{i}", "tenant_name": UNNAMED_TENANT, "area_sf": 100.0}) for i in range(3)]
    out = tenant_terms(rows, [inp.cohorts[0].model_copy(update={"cohort_id": s0.cohort_id})])
    assert [t.suite_ids for t in out] == [("U0",), ("U1",), ("U2",)]


def test_recovery_shock_moves_the_tenant_factor_bounded(tmp_path):
    from avm.engine import sensitivity

    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    inp2 = _inp(tmp_path / "b", tenants=tn)
    low = inp2.model_copy(update={"recovery": inp2.recovery.model_copy(update={"efficiency": 0.02})})
    up = sensitivity.recovery_efficiency(low, 0.10)
    assert up.recovery.efficiency == pytest.approx(0.12)  # still shifted: it moves the rolled space
    assert up.recovery.tenant_factor_scale == pytest.approx(1.2)
    assert sensitivity.recovery_efficiency(low, -0.10).recovery.tenant_factor_scale == pytest.approx(0.8)
    base = value_loan(inp2, sensitivities=False).tenant_recoveries
    shocked = value_loan(sensitivity.recovery_efficiency(inp2, 0.10), sensitivities=False).tenant_recoveries
    # the in-place total stays pinned to the statement, times the bounded scale
    assert shocked.in_place == pytest.approx(base.in_place * (1 + 0.10 / max(inp2.recovery.efficiency, 0.5)))


def test_covers_counts_every_leased_cohort_whatever_its_rent(tmp_path):
    """Code review: a leased cohort at zero rent (a pooled tenant's floor billed on another suite) is checked too."""
    inp = _inp(tmp_path)
    c0 = inp.cohorts[0]
    extra = c0.model_copy(update={"cohort_id": "office|MTM0", "annual_rent": 0.0, "months_to_expiry": 6.0,
                                  "area": 500.0, "bucket": 1})
    tn = [t.model_dump() for t in inp.tenants]
    tn[0]["cohort_areas"] = {**tn[0]["cohort_areas"], "office|MTM0": 500.0}
    tn[0]["area"] += 500.0
    d = _inp(tmp_path / "b", tenants=tn).model_dump()
    d.pop("input_hash", None)
    d["cohorts"] = [c.model_dump() for c in inp.cohorts] + [extra.model_dump()]
    inp2 = EngineInput.model_validate(d)
    assert tr.covers(inp2)
    d["tenants"][0]["cohort_areas"].pop("office|MTM0")
    d["tenants"][0]["area"] -= 500.0
    assert not tr.covers(EngineInput.model_validate(d))  # the zero-rent cohort's area is not on any tenant


def test_every_commercial_type_builds_tenant_recoveries(tmp_path):
    """2026-11-23, user: tenant-by-tenant recoveries apply to all commercial properties (every leased type); unit
    kernels keep RUBS as other income.  Always in SF, a data center too."""
    from avm.ingest.type_facts import TYPE_FACTS

    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    leased = [k for k, f in TYPE_FACTS.items() if f.kernel.value == "leased"]
    assert {getattr(k, "value", k) for k in leased} >= {"office", "industrial", "retail", "mall", "data_center"}
    for pt in leased:  # the gate reads only the structure and NRA, never the property type
        prop = inp.property.model_copy(update={"property_type": pt})
        assert tr.applies(inp.model_copy(update={"property": prop})), pt
    assert value_loan(_inp(tmp_path / "b", tenants=tn), sensitivities=False).tenant_recoveries.drives
    for f in TYPE_FACTS.values():
        if f.kernel.value == "unit":
            assert f.recovery_structure_default.value == "other_income"  # RUBS: no tenant build


def test_gross_with_a_base_year_is_base_year(tmp_path):
    """301 E Colorado: "gross" leases printing a base year are full-service gross over a base-year stop."""
    inp = _inp(tmp_path)
    t0 = inp.tenants[0]
    assert tr._structure(inp, t0.model_copy(update={"structure": "gross", "base_year": 2025})).value == "base_year"
    assert tr._structure(inp, t0.model_copy(update={"structure": "gross", "expense_stop_psf": 8.0})).value == "base_year"
    assert tr._structure(inp, t0.model_copy(update={"structure": "gross", "base_year": None,
                                                    "expense_stop_psf": None})).value == "gross"


def test_uncalibrated_build_still_moves_under_the_recovery_shock(tmp_path):
    """Code review: no statement recoveries (factor 1) - the shock scales the rent-roll-terms rows."""
    from avm.engine import sensitivity

    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    inp2 = _inp(tmp_path / "b", tenants=tn)
    inp2 = inp2.model_copy(update={
        "recovery": inp2.recovery.model_copy(update={"reimb_hist": None}),
        "base_period": inp2.base_period.model_copy(update={"recoveries": None})})
    base = value_loan(inp2, sensitivities=False).tenant_recoveries
    assert base.factor_raw is None and base.factor == 1.0
    shocked = value_loan(sensitivity.recovery_efficiency(inp2, 0.10), sensitivities=False).tenant_recoveries
    own = [i for i, r in enumerate(base.tenants) if r.terms == "rent_roll"]
    i = own[0]
    assert sum(shocked.tenants[i].by_period) == pytest.approx(sum(base.tenants[i].by_period) * (1 + 0.10 / 0.5))


def test_rolled_space_moves_under_the_recovery_shock(tmp_path):
    from avm.engine import sensitivity

    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    inp2 = _inp(tmp_path / "b", tenants=tn)
    inp2 = inp2.model_copy(update={"recovery": inp2.recovery.model_copy(update={"structure": "net"})})  # net building
    base = value_loan(inp2, sensitivities=False).tenant_recoveries
    shocked = value_loan(sensitivity.recovery_efficiency(inp2, 0.10), sensitivities=False).tenant_recoveries
    assert sum(base.rolled) > 0 and sum(shocked.rolled) > sum(base.rolled)


def test_current_year_base_year_is_the_pool_of_that_year(tmp_path):
    """Code review: base year 2026, analysis from 2026-10-01: Jan-Sep at the base-period pool, Oct-Dec projected."""
    inp = _inp(tmp_path)
    grid = Grid.build(inp.settings.frequency, inp.settings.hold_years, inp.analysis_start)
    pool = [recoveries.rec_opex_base(inp) * 1.1] * grid.k
    a, b = tr._calendar_months(inp, 2026)
    assert (a, b) == (-9.0, 3.0)
    p = tr._calendar_pool(inp, pool, grid, a, b)
    assert p == pytest.approx(0.75 * recoveries.rec_opex_base(inp) + 0.25 * pool[0])
    assert tr._calendar_pool(inp, pool, grid, -24.0, -12.0) is None


def test_base_period_keyed_by_the_year_holding_most_of_it():
    assert tr._majority_year(date(2025, 2, 1), date(2026, 1, 31)) == 2025
    assert tr._majority_year(date(2025, 10, 1), date(2026, 9, 30)) == 2026


def test_forward_stop_between_last_statement_and_projection(tmp_path):
    inp = _inp(tmp_path)
    t0 = inp.tenants[0].model_copy(update={"base_year": 2027})
    hist = tr.history_pools(inp)
    last = max(hist)
    stop, src = tr.tenant_stop(inp, t0, inp.property.nra_sf)  # no projection given
    g = inp.assumptions.growth("opex").rate(1)
    assert src == "forward" and stop == pytest.approx(hist[last] * (1 + g) ** (2027 - last))


def test_direct_cap_at_the_as_of_occupancy(tmp_path):
    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="net", pro_rata_share=0.30)
    res = value_loan(_inp(tmp_path / "b", tenants=tn), sensitivities=False)
    t = res.tenant_recoveries
    assert t.in_place == pytest.approx(t.factor * t.base_build)
    assert res.in_place.rev_components["recoveries"] == pytest.approx(t.in_place * res.in_place.occupancy / t.occupancy)


def test_zero_statement_occupancy_is_not_reported():
    from avm.contracts import LineCode, OperationsRow, PeriodType, Section

    rows = [OperationsRow(period_start=date(2024, 1, 1), period_end=date(2024, 12, 31), period_type=PeriodType.ACTUAL,
                          line_code=LineCode.REAL_ESTATE_TAXES, line_label="t", section=Section.OPEX, amount=1.0,
                          recoverable=True, occupancy_pct=0.0)]
    assert _opex_by_year(rows)[1] == {}


def test_none_with_a_base_year_is_base_year_and_none_alone_is_gross(tmp_path):
    inp = _inp(tmp_path)
    t0 = inp.tenants[0]
    assert tr._structure(inp, t0.model_copy(update={"structure": "none", "base_year": 2024})).value == "base_year"
    assert tr._structure(inp, t0.model_copy(update={"structure": "none", "base_year": None,
                                                    "expense_stop_psf": None})).value == "gross"


def test_net_market_leases_on_a_base_year_building_move_with_the_recovery_shock(tmp_path):
    from avm.engine import sensitivity

    inp = _inp(tmp_path)
    ms = {c.unit_type: "net" for c in inp.cohorts}
    x = inp.model_copy(update={"recovery": inp.recovery.model_copy(update={"market_structure": ms})})
    assert sensitivity.recovery_efficiency(x, -0.05).recovery.eff_market == pytest.approx(0.95)
    assert recoveries.market_net_efficiency(x) == 1.0


def test_estimated_stops_move_until_the_tenants_equal_the_statement(tmp_path):
    """2026-11-23 (user agreed): calibrate by the stops, not by a multiplier on every row."""
    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    for t in tn:
        t.update(structure="base_year", base_year=2019)  # before the statements: backcast, an estimate
    res = value_loan(_inp(tmp_path / "b", tenants=tn), sensitivities=False)
    t = res.tenant_recoveries
    assert all(r.stop_source == "backcast" and r.stop_estimated is not None for r in t.tenants)
    assert t.base_build == pytest.approx(t.target, rel=1e-9) and t.factor == pytest.approx(1.0, rel=1e-9)
    for r in t.tenants:
        assert r.stop == pytest.approx(max(0.0, r.stop_estimated - t.stop_shift))
    assert t.base_build_estimated != pytest.approx(t.target)


def test_billed_recoveries_give_the_stop(tmp_path):
    inp = _inp(tmp_path)
    tn = [t.model_dump() for t in inp.tenants]
    tn[0].update(structure="base_year", base_year=2019, pro_rata_share=0.10, billed_recoveries=12_000.0)
    inp2 = _inp(tmp_path / "b", tenants=tn)
    t = value_loan(inp2, sensitivities=False).tenant_recoveries
    row = t.tenants[0]
    assert row.stop_source == "billed" and row.stop_estimated is None
    assert row.stop == pytest.approx(recoveries.rec_opex_base(inp2) - 12_000.0 / 0.10)


def test_residual_factor_only_when_no_stop_can_move(tmp_path):
    inp = _inp(tmp_path)
    tn = [{**t.model_dump(), "structure": "net", "pro_rata_share": 0.05} for t in inp.tenants]
    t = value_loan(_inp(tmp_path / "b", tenants=tn), sensitivities=False).tenant_recoveries
    assert t.stop_shift == 0.0 and t.factor == pytest.approx(min(4.0, max(0.25, t.target / t.base_build)))


def test_rolled_gross_space_pays_no_tax_pass_through(tmp_path):
    """Review (Fable): taxes recovered on their own are not charged to rolled space whose market structure is gross."""
    inp = _inp(tmp_path).model_copy(update={"tenants": ()})
    rc = inp.recovery.model_copy(update={"pass_through": {"real_estate_taxes": 1.0}})
    a = value_loan(inp.model_copy(update={"recovery": rc}), sensitivities=False).schedule.lines
    ms = {c.unit_type: "gross" for c in inp.cohorts}
    b = value_loan(inp.model_copy(update={"recovery": rc.model_copy(update={"market_structure": ms})}),
                   sensitivities=False).schedule.lines
    pa, pb = a["recoveries_pass_through"], b["recoveries_pass_through"]
    assert pb[0] <= pa[0] and pb[-1] < pa[-1]
    assert pb[-1] == pytest.approx(b["opex.real_estate_taxes"][-1] * b["occ_in_place"][-1])
