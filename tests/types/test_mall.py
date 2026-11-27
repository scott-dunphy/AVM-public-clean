"""Mall module (B.14): anchor-owned area excluded, occupancy-cost check."""

from __future__ import annotations

from avm.contracts import Cohort, PropertyType, Severity
from avm.engine.types import registry
from tests.types.conftest import annual_grid, assumptions, make_input, make_result, uta


def mall_input(*, sales_psf=450.0, ceiling=0.15, extra_area=0.0, **extra):
    a = assumptions(
        unit_types={"anchor": uta("anchor", market_rent=6.0), "inline": uta("inline", market_rent=38.0),
                    "food_court": uta("food_court", market_rent=60.0)},
        sales_psf=sales_psf, occupancy_cost_ceiling=ceiling, extra=extra,
    )  # fmt: skip
    cohorts = (  # golden mall_001 cohorts
        Cohort(cohort_id="anchor|8", unit_type="anchor", bucket=8, area=100_000 + extra_area, annual_rent=600_000,
               months_to_expiry=88),
        Cohort(cohort_id="inline|2", unit_type="inline", bucket=2, area=40_000, annual_rent=1_400_000, months_to_expiry=15),
        Cohort(cohort_id="inline|3", unit_type="inline", bucket=3, area=30_000, annual_rent=1_200_000, months_to_expiry=33),
        Cohort(cohort_id="food_court|2", unit_type="food_court", bucket=2, area=10_000, annual_rent=600_000,
               months_to_expiry=18),
        Cohort(cohort_id="inline|VACANT", unit_type="inline", bucket="VACANT", area=20_000, annual_rent=0),
    )  # fmt: skip
    return make_input(PropertyType.MALL, nra=200_000, prop={"anchor_owned_sf": 150_000}, assumptions_=a,
                      cohorts=cohorts)  # fmt: skip


def test_anchor_owned_excluded_from_nra(fake_builder):
    m = registry.get("mall")
    inp = mall_input()
    ip = m.in_place_revenue(inp)
    assert ip.quantity == 200_000  # not 350,000
    assert ip.occupied_quantity == 180_000 and ip.occupancy == 0.9
    assert ip.rent == 3_800_000.0
    rs = m.build_revenue(inp, annual_grid())
    passed, _ = fake_builder.calls[0]
    assert passed.property.nra_sf == 200_000
    assert rs.quantity == 200_000
    assert rs.occupancy[0] == 180_000 / 200_000
    assert m.type_checks(inp, make_result(inp)) == []
    # anchor-owned boxes left in the rent roll -> warn
    bad = mall_input(extra_area=150_000)
    flags = m.type_checks(bad, make_result(bad))
    assert [f.field for f in flags] == ["property.nra_sf"]


def test_occupancy_cost_flag():
    m = registry.get("mall")
    k = annual_grid().k
    lines = {"base_rent": (3_800_000.0,) * k, "recoveries": (1_102_500.0,) * k, "occupancy": (0.9,) * k}
    inp = mall_input()
    res = make_result(inp, lines)
    oc = m.occupancy_cost(inp, res)
    assert oc == (3_800_000.0 + 1_102_500.0) / (450.0 * 180_000)  # ~0.0605, below 0.15
    assert m.type_checks(inp, res) == []
    low_sales = mall_input(sales_psf=150.0)
    flags = m.type_checks(low_sales, make_result(low_sales, lines))
    assert len(flags) == 1
    f = flags[0]
    assert f.rule_code == "V-EN-12" and f.severity is Severity.WARN
    assert f.observed == (3_800_000.0 + 1_102_500.0) / (150.0 * 180_000) and f.threshold == 0.15
    # without a schedule the in-place figures are used
    assert m.occupancy_cost(low_sales, make_result(low_sales)) == 3_800_000.0 / (150.0 * 180_000)
    # no sales data: no check
    assert m.type_checks(mall_input(sales_psf=None, ceiling=None), res) == []


def test_specialty_leasing_line_grows_at_other_income(fake_builder):
    m = registry.get("mall")
    rs = m.build_revenue(mall_input(specialty_leasing_income=80_000), annual_grid())
    spec = rs.other_income_lines["specialty_leasing"]
    assert spec[0] == 80_000.0 and spec[1] == 80_000.0 * 1.03  # other_income falls back to market rent growth
