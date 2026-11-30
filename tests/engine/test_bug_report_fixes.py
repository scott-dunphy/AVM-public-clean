"""Regression tests for property-engine fixes (November 2026 audit):
horizon-end downtime vacancy, rolled free-rent escalation & clamping, tenant stop
calibration skipping starts_later/fixed tenants, data center power single-scaling,
negative-EGI management fee floor, ncreif_cap_delta/origination-after-as-of gating,
retail junior_anchor parent override inheritance, seniors occupied_units, unit-kernel
tornado drivers, and V-EN-24 year labeling under FINAL_YEAR.
"""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import (
    Approach,
    Assumptions,
    BasePeriod,
    BasePeriodSource,
    Cohort,
    EngineInput,
    ExtractedBy,
    GeoLevel,
    GrowthSchedule,
    IndexSeries,
    LineCode,
    NcreifCut,
    NoiBasis,
    OpexLine,
    Origination,
    PropertyFacts,
    PropertyType,
    Provenance,
    RecoveryCalibration,
    RecoverySource,
    RecoveryStructure,
    RentStep,
    Settings,
    SourceType,
    Sourced,
    TenantTerms,
    TerminalNoiBasis,
    UnitTypeAssumptions,
    UnitTypeRow,
)
from avm.engine import cashflow, direct_cap, revenue_leased, sensitivity
from avm.engine.grid import build_grid
from avm.engine.run import value_loan
from avm.engine.types import data_center, retail, seniors
from avm.validation import run_engine
from tests.engine.test_hold_extension import golden_office_input

PROV = Provenance(source_type=SourceType.LIBRARY, extracted_by=ExtractedBy.DETERMINISTIC)


def _sv(v: float, u: str = "rate") -> Sourced[float]:
    return Sourced(value=v, unit=u, prov=PROV)


def _gs(r: float) -> GrowthSchedule:
    return GrowthSchedule(rates=(_sv(r),))


def _office_base(**over) -> EngineInput:
    uta = UnitTypeAssumptions(
        unit_type="office",
        market_rent=_sv(50.0, "usd_psf_year"),
        renewal_probability=_sv(0.0, "share"),
        downtime_months=_sv(9.0, "months"),
        term_new_months=_sv(60.0, "months"),
        term_renewal_months=_sv(60.0, "months"),
        free_rent_new_months=_sv(10.0, "months"),
        free_rent_renewal_months=_sv(0.0, "months"),
        lease_escalation_pct=_sv(0.03, "rate"),
        in_place_escalation_pct=_sv(0.0, "rate"),
    )
    assump = Assumptions(
        discount_rate=_sv(0.08),
        going_in_cap_rate=_sv(0.065),
        exit_cap_rate=_sv(0.07),
        selling_cost_pct=_sv(0.02, "share"),
        general_vacancy_pct=_sv(0.10, "share"),
        credit_loss_pct=_sv(0.0, "share"),
        stabilized_occupancy=_sv(0.90, "share"),
        mgmt_fee_pct=_sv(0.03, "share"),
        reserve_rate=_sv(0.25, "usd_psf_year"),
        market_rent_growth=_gs(0.0),
        opex_growth=_gs(0.03),
        tax_growth=_gs(0.03),
        unit_types={"office": uta},
    )
    defaults = dict(
        loan_id="BUG1",
        as_of=date(2026, 9, 30),
        analysis_start=date(2026, 10, 1),
        property=PropertyFacts(property_name="Test Office", property_type=PropertyType.OFFICE, nra_sf=10_000.0),
        settings=Settings(hold_years=10),
        cohorts=(
            Cohort(cohort_id="office|11", unit_type="office", bucket=11, area=10_000.0,
                   annual_rent=500_000.0, months_to_expiry=126.0),
        ),
        assumptions=assump,
        opex_lines=(OpexLine(code=LineCode.GENERAL_ADMIN, label="GA", base_amount=100_000.0,
                             statement_amount=100_000.0, recoverable=True),),
        base_period=BasePeriod(start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=1.0,
                               source=BasePeriodSource.TRAILING_12, recoveries=50_000.0),
        recovery=RecoveryCalibration(structure=RecoveryStructure.BASE_YEAR, efficiency=0.5,
                                     source=RecoverySource.OPERATING_STATEMENT,
                                     reimb_hist=50_000.0, rec_opex_hist=100_000.0, occ_hist=1.0),
        weights={Approach.DCF: 1.0, Approach.CAP: 0.0, Approach.INDEX: 0.0},
    )
    defaults.update(over)
    return EngineInput(**defaults)


def test_horizon_end_downtime_is_booked_and_not_double_charged_in_gv():
    # Lease expires at month 126 with 9 months downtime -> next gen starts at 135 >= horizon (132).
    # Months 126..132 (half of year 11) must be in turnover_vacancy so 10% GV is fully offset (0).
    res = value_loan(_office_base(), sensitivities=False)
    lines = res.schedule.lines
    assert lines["occupancy"][10] == pytest.approx(0.5)
    assert lines["base_rent"][10] == pytest.approx(250_000.0)
    assert lines["turnover_vacancy"][10] == pytest.approx(250_000.0)
    assert lines["general_vacancy"][10] == pytest.approx(0.0)


def test_vacant_leaseup_past_horizon_books_structural_vacancy():
    inp = _office_base()
    uta = inp.assumptions.unit_types["office"].model_copy(update={"vacant_lease_up_months": _sv(300.0, "months")})
    inp = inp.model_copy(update={
        "assumptions": inp.assumptions.model_copy(update={"unit_types": {"office": uta}}),
        "cohorts": (
            Cohort(cohort_id="office|BEYOND", unit_type="office", bucket="BEYOND", area=5_000.0,
                   annual_rent=250_000.0, months_to_expiry=200.0),
            Cohort(cohort_id="office|VACANT", unit_type="office", bucket="VACANT", area=5_000.0, annual_rent=0.0),
        ),
    })
    det = revenue_leased.build_detail(inp, build_grid(inp.settings, inp.analysis_start))
    # All 5,000 vacant SF cannot start within 132 months -> booked as structural vacancy ($250k/yr)
    assert det.structural_vacancy[0] == pytest.approx(250_000.0)
    assert det.schedule.turnover_vacancy[0] == pytest.approx(250_000.0)


def test_rolled_free_rent_is_escalated_and_clamped_to_expiry():
    inp = _office_base()
    uta = inp.assumptions.unit_types["office"].model_copy(update={
        "downtime_months": _sv(0.0, "months"),
        "free_rent_new_months": _sv(10.0, "months"),
    })
    c = Cohort(cohort_id="office|1", unit_type="office", bucket=1, area=10_000.0,
               annual_rent=500_000.0, months_to_expiry=4.0)
    inp = inp.model_copy(update={
        "cohorts": (c,),
        "assumptions": inp.assumptions.model_copy(update={"unit_types": {"office": uta}}),
    })
    det = revenue_leased.build_detail(inp, build_grid(inp.settings, inp.analysis_start))
    # Year 2 midpoint is month 18 -> 18 - 4 = 14 -> steps=1 (1.03x); months 12..14 free rent must also be 1.03x
    assert det.schedule.free_rent[1] == pytest.approx(10_000.0 * 50.0 / 12.0 * 1.03 * 2.0)

    # Free rent exceeding lease term is clamped to expiry (never exceeds base_rent)
    uta_short = uta.model_copy(update={
        "term_new_months": _sv(6.0, "months"),
        "free_rent_new_months": _sv(12.0, "months"),
    })
    inp_short = inp.model_copy(update={
        "assumptions": inp.assumptions.model_copy(update={"unit_types": {"office": uta_short}}),
    })
    det_short = revenue_leased.build_detail(inp_short, build_grid(inp_short.settings, inp_short.analysis_start))
    for b, f in zip(det_short.schedule.base_rent, det_short.schedule.free_rent):
        assert f <= b + 1e-6


def test_tenant_stop_calibration_skips_starts_later_and_fixed_tenants():
    c_in = Cohort(cohort_id="office|5", unit_type="office", bucket=5, area=5_000.0,
                  annual_rent=250_000.0, months_to_expiry=60.0)
    c_fut = Cohort(cohort_id="office|6", unit_type="office", bucket=6, area=5_000.0,
                   annual_rent=250_000.0, months_to_expiry=72.0, start_months=12.0)
    t_in = TenantTerms(tenant="InPlaceNet", suite_ids=("100",), area=5_000.0,
                       cohort_areas={"office|5": 5_000.0}, structure=RecoveryStructure.NET)
    t_fut = TenantTerms(tenant="FutureBY", suite_ids=("200",), area=5_000.0,
                        cohort_areas={"office|6": 5_000.0}, structure=RecoveryStructure.BASE_YEAR,
                        base_year=2023, billed_recoveries=0.0, starts_later=True)
    inp = _office_base(
        cohorts=(c_in, c_fut),
        tenants=(t_in, t_fut),
        base_period=BasePeriod(start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=0.5,
                               source=BasePeriodSource.TRAILING_12, recoveries=55_000.0),
        recovery=RecoveryCalibration(structure=RecoveryStructure.BASE_YEAR, efficiency=0.5,
                                     source=RecoverySource.OPERATING_STATEMENT,
                                     reimb_hist=55_000.0, rec_opex_hist=100_000.0, occ_hist=0.5),
    )
    res = value_loan(inp, sensitivities=False)
    fut = next(r for r in res.tenant_recoveries.tenants if r.tenant == "FutureBY")
    # Future tenant's stop is backcast (not overwritten by $0 billed_recoveries, and not shifted to 0 by calibration)
    assert res.tenant_recoveries.stop_shift == 0.0
    assert fut.stop_source == "backcast"
    assert fut.stop_estimated is None
    assert fut.stop == pytest.approx(100_000.0 / (1.03 ** 3))

    # Fixed recovery-schedule tenant with a base_year is also skipped by stop calibration
    t_fix = TenantTerms(
        tenant="SchedBY", suite_ids=("200",), area=5_000.0, cohort_areas={"office|6": 5_000.0},
        structure=RecoveryStructure.BASE_YEAR, base_year=2023,
        recovery_steps=(RentStep(start_month=0.0, annual_rent=10_000.0),),
    )
    c_in2 = c_fut.model_copy(update={"start_months": None})
    inp_fix = inp.model_copy(update={
        "cohorts": (c_in, c_in2),
        "tenants": (t_in, t_fix),
        "base_period": inp.base_period.model_copy(update={"occupancy": 1.0, "recoveries": 70_000.0}),
        "recovery": inp.recovery.model_copy(update={"occ_hist": 1.0, "reimb_hist": 70_000.0}),
    })
    res_fix = value_loan(inp_fix, sensitivities=False)
    assert res_fix.tenant_recoveries.stop_shift == 0.0


def test_data_center_power_not_double_scaled_with_variable_share():
    uta_dc = UnitTypeAssumptions(
        unit_type="wholesale", market_rent=_sv(100.0, "usd_psf_year"), renewal_probability=_sv(0.0, "share"),
        downtime_months=_sv(6.0, "months"), term_new_months=_sv(60.0, "months"), term_renewal_months=_sv(60.0, "months"),
        vacant_lease_up_months=_sv(12.0, "months"),
    )
    assump = _office_base().assumptions.model_copy(update={
        "stabilized_occupancy": _sv(0.95, "share"),
        "opex_growth": _gs(0.0),
        "tax_growth": _gs(0.0),
        "unit_types": {"wholesale": uta_dc},
    })
    inp = _office_base(
        property=PropertyFacts(property_name="DC", property_type=PropertyType.DATA_CENTER, nra_sf=10_000.0),
        cohorts=(
            Cohort(cohort_id="wholesale|BEYOND", unit_type="wholesale", bucket="BEYOND", area=5_000.0,
                   annual_rent=500_000.0, months_to_expiry=200.0),
            Cohort(cohort_id="wholesale|VACANT", unit_type="wholesale", bucket="VACANT", area=5_000.0, annual_rent=0.0),
        ),
        assumptions=assump,
        opex_lines=(OpexLine(code=LineCode.POWER, label="Power", base_amount=100_000.0,
                             statement_amount=100_000.0, recoverable=False, variable_share=1.0),),
        base_period=BasePeriod(start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=0.5,
                               source=BasePeriodSource.TRAILING_12),
        recovery=RecoveryCalibration(structure=RecoveryStructure.NET, efficiency=1.0,
                                     source=RecoverySource.OPERATING_STATEMENT,
                                     power_pass_through=True, eff_power=1.0, power_markup=0.0),
    )
    grid = build_grid(inp.settings, inp.analysis_start)
    rev = data_center.MODULE.build_revenue(inp, grid)
    cf = cashflow.build(inp, grid, rev)
    assert cf.lines["opex.power"][1] == pytest.approx(190_000.0)
    assert cf.lines["power_reimbursement"][1] == pytest.approx(190_000.0)


def test_negative_egi_management_fee_floored_at_zero():
    inp = _office_base(
        cohorts=(
            Cohort(cohort_id="office|1", unit_type="office", bucket=1, area=10_000.0,
                   annual_rent=100_000.0, months_to_expiry=12.0, free_rent_remaining=12.0),
        ),
        assumptions=_office_base().assumptions.model_copy(update={"credit_loss_pct": _sv(0.05, "share")}),
        recovery=RecoveryCalibration(structure=RecoveryStructure.GROSS, efficiency=0.0,
                                     source=RecoverySource.ADMIN_DEFAULT),
    )
    grid = build_grid(inp.settings, inp.analysis_start)
    rev = revenue_leased.build(inp, grid)
    cf = cashflow.build(inp, grid, rev)
    assert cf.lines["egi"][0] < 0.0
    assert cf.lines["management_fee"][0] == 0.0

    # direct_cap floors management fee at 0 if rev - cl < 0 (e.g., negative other income)
    ip_rev = revenue_leased.in_place_revenue(inp).model_copy(update={"rent": 0.0, "other_income": -50_000.0})
    ip_res = direct_cap.value(inp, ip_rev)
    assert ip_res.management_fee == 0.0


def test_ncreif_cap_delta_never_runs_backwards_and_future_origination_is_gated():
    ser = IndexSeries(
        vintage="2026Q3",
        cut=NcreifCut(property_type="Office", geo_level=GeoLevel.NATIONAL, geo_code="US", level_rank=0, description="US"),
        quarters=(20261, 20262, 20263),
        income_return=(0.01, 0.01, 0.01),
        capital_return=(0.0, 0.0, 0.0),
        price_change=(0.0, 0.0, 0.0),
        cap_rate=(0.05, 0.06, 0.07),
        prop_count=(50, 50, 50),
        last_published=20262,
    )
    # origination quarter 2026Q3 > last_published 2026Q2 -> must return None (not -0.01)
    assert direct_cap.ncreif_cap_delta(ser, date(2026, 8, 1), date(2026, 9, 30)) is None
    # origination after as_of -> must return None
    assert direct_cap.ncreif_cap_delta(ser.model_copy(update={"last_published": 20263}),
                                       date(2026, 9, 30), date(2026, 6, 30)) is None

    # In value_loan: origination after as_of skips index & bridge, sets index_error, and returns empty index_alt
    future_orig = Origination(
        value=_sv(10_000_000.0, "usd"), date=date(2026, 12, 1), noi=_sv(600_000.0, "usd"),
        noi_basis=NoiBasis.STABILIZED, cap_rate=_sv(0.06), occupancy=_sv(0.95, "share"), quantity=10_000.0,
    )
    inp = _office_base(
        origination=future_orig,
        ncreif=ser.model_copy(update={"last_published": 20263}),
        weights={Approach.DCF: 0.5, Approach.CAP: 0.25, Approach.INDEX: 0.25},
    )
    res = value_loan(inp, sensitivities=True)
    assert res.indexing is None
    assert res.bridge is None
    assert res.index_error is not None and "after the as-of date" in res.index_error
    assert res.sensitivities.index_alt == ()


def test_retail_junior_anchor_inherits_anchor_renewal_override():
    uta_in = UnitTypeAssumptions(
        unit_type="inline", market_rent=_sv(30.0, "usd_psf_year"), renewal_probability=_sv(0.65, "share"),
        downtime_months=_sv(9.0, "months"), term_new_months=_sv(60.0, "months"), term_renewal_months=_sv(60.0, "months"),
    )
    uta_an = UnitTypeAssumptions(unit_type="anchor", market_rent=_sv(15.0, "usd_psf_year"))
    base = _office_base()
    assump = base.assumptions.model_copy(update={
        "unit_types": {"inline": uta_in, "anchor": uta_an},
        "extra": {"anchor_renewal_probability": _sv(0.85, "share")},
    })
    inp = base.model_copy(update={
        "property": PropertyFacts(property_name="Ret", property_type=PropertyType.RETAIL, nra_sf=10_000.0),
        "cohorts": (
            Cohort(cohort_id="anchor|1", unit_type="anchor", bucket=1, area=5_000.0,
                   annual_rent=75_000.0, months_to_expiry=12.0),
            Cohort(cohort_id="junior_anchor|1", unit_type="junior_anchor", bucket=1, area=5_000.0,
                   annual_rent=75_000.0, months_to_expiry=12.0),
        ),
        "assumptions": assump,
    })
    filled = retail.MODULE.fill_unit_type_assumptions(inp)
    assert filled.assumptions.unit_types["anchor"].renewal_probability.value == pytest.approx(0.85)
    assert filled.assumptions.unit_types["junior_anchor"].renewal_probability.value == pytest.approx(0.85)

    # Also works when unit_types omits "anchor" entirely
    inp_no_anchor = inp.model_copy(update={
        "cohorts": (inp.cohorts[1].model_copy(update={"area": 10_000.0}),),
        "assumptions": assump.model_copy(update={"unit_types": {"inline": uta_in}}),
    })
    filled2 = retail.MODULE.fill_unit_type_assumptions(inp_no_anchor)
    assert filled2.assumptions.unit_types["junior_anchor"].renewal_probability.value == pytest.approx(0.85)


def test_seniors_uses_exact_occupancy_rate_and_unit_kernel_tornado_drivers():
    base = _office_base()
    assump = base.assumptions.model_copy(update={
        "stab_months": _sv(12.0, "months"),
        "rate_growth": _gs(0.03),
        "care_pct": _sv(0.10, "share"),
        "fee_per_move_in": _sv(2000.0, "usd_unit"),
        "turnover_rate": _sv(0.40, "share"),
        "turn_cost_per_unit": _sv(1200.0, "usd_unit"),
        "unit_types": {},
    })
    row = UnitTypeRow(unit_type="il", units=100, occupied=80, occupancy_rate=0.805,
                      in_place_monthly=4000.0, market_monthly=4000.0, sf_per_unit=800.0)
    inp = base.model_copy(update={
        "property": PropertyFacts(property_name="Sen", property_type=PropertyType.SENIORS,
                                  nra_sf=80_000.0, unit_count=100),
        "cohorts": (),
        "unit_mix": (row,),
        "assumptions": assump,
        "recovery": RecoveryCalibration(structure=RecoveryStructure.OTHER_INCOME, efficiency=0.0,
                                        source=RecoverySource.ADMIN_DEFAULT),
    })
    grid = build_grid(inp.settings, inp.analysis_start)
    # Year 1 midpoint = 6 / 12 = 0.5 -> 0.805 + (0.90 - 0.805) * 0.5 = 0.8525 (not 0.85 from rounded occupied=80)
    assert seniors.MODULE.care_level_occupancy(inp, grid)["il"][0] == pytest.approx(0.8525)

    # Tornado market_rent scales in_place_monthly for seniors and ti_lc scales turn_cost_per_unit
    mr_up = sensitivity.market_rent(inp, 1.10)
    assert mr_up.unit_mix[0].in_place_monthly == pytest.approx(4400.0)
    ti_up = sensitivity.ti_lc(inp, 1.25)
    assert ti_up.assumptions.turn_cost_per_unit.value == pytest.approx(1500.0)


def test_v_en_24_reports_final_hold_year_under_final_year_basis():
    inp = golden_office_input()
    inp = inp.model_copy(update={
        "settings": inp.settings.model_copy(update={"terminal_noi_basis": TerminalNoiBasis.FINAL_YEAR}),
        "opex_lines": tuple(ln.model_copy(update={"base_amount": ln.base_amount * 20.0}) for ln in inp.opex_lines),
    })
    res = value_loan(inp, sensitivities=False)
    (flag,) = [f for f in run_engine(res) if f.rule_code == "V-EN-24"]
    assert "(year 10)" in flag.message and "(year 11)" not in flag.message
