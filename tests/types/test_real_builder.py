"""I1: the leased-type modules against the real WP1 builder (``engine.revenue_leased.build``).

The other WP2 tests use ``FakeLeasedBuilder`` (in-place leases only, no
rollover).  Here the same inputs, with a complete leasing parameter set, run
through the real builder (recorded, not faked) and the structural contract
between WP1 and WP2 is checked: what the module hands the builder, the data
center's single SF group, power ownership, superseded income.
"""

from __future__ import annotations

import pytest

from avm.contracts import Cohort, IncomeLine, LineCode, PropertyType, QuantityUnit
from avm.engine import revenue_leased
from avm.engine.run import value_loan
from avm.engine.types import base, registry
from tests.types.conftest import annual_grid, assumptions, make_input, uta
from tests.types.test_data_center import dc_input
from tests.types.test_mall import mall_input

LEASING = dict(
    renewal_probability=0.65, downtime_months=6.0, term_new_months=60.0, term_renewal_months=60.0, ti_new=20.0,
    ti_renewal=8.0, lc_new=0.05, lc_renewal=0.025, free_rent_new_months=2.0, free_rent_renewal_months=1.0,
    renewal_rent_adjustment=0.0, in_place_escalation_pct=0.02, lease_escalation_pct=0.025, vacant_lease_up_months=12.0,
    mtm_term_months=6.0,
)  # fmt: skip


def complete(inp, *, skip: tuple[str, ...] = ()):
    """Fill every missing leasing field of every unit-type row with ``LEASING`` (library stand-in)."""
    table = {}
    for u, row in inp.assumptions.unit_types.items():
        if u in skip:
            table[u] = row
            continue
        fill = {k: getattr(uta(u, **{k: v}), k) for k, v in LEASING.items() if getattr(row, k) is None}
        table[u] = row.model_copy(update=fill)
    return inp.model_copy(update={"assumptions": inp.assumptions.model_copy(update={"unit_types": table})})


class RealRecorder:
    def __init__(self) -> None:
        self.calls = []

    def __call__(self, inp, grid, unit_types):
        self.calls.append((inp, unit_types))
        return revenue_leased.build(inp, grid, unit_types)


@pytest.fixture
def real_builder():
    rec = RealRecorder()
    prev = base.set_leased_builder(rec)
    yield rec
    base.set_leased_builder(prev)


def test_default_builder_is_wp1():
    assert base.leased_builder() is revenue_leased.build


def test_data_center_sf_group_with_real_builder(real_builder):
    m = registry.get("data_center")
    inp = complete(dc_input())
    rs = m.build_revenue(inp, annual_grid())
    (passed, unit_types), = real_builder.calls
    assert unit_types == ("wholesale", "colo", "powered_shell")
    assert passed.property.nra_sf == 120_000.0 and all(c.quantity_unit is QuantityUnit.SF for c in passed.cohorts)
    assert rs.quantity == 120_000.0
    assert rs.power_scale == pytest.approx(tuple(o * 120_000.0 / 75_000.0 for o in rs.occupancy))
    assert rs.generations, "real builder rolls the colo cohort over"
    assert all(0.0 <= o <= 1.0 + 1e-12 for o in rs.occupancy)
    # in-place year-1 rent of the two leases is inside base rent (vacant lease-up adds on top)
    assert rs.base_rent[0] >= 5_100_000.0 * (1 - 1e-12)


def test_data_center_powered_shell_in_the_sf_group_with_real_builder(real_builder):
    m = registry.get("data_center")
    rs = m.build_revenue(complete(dc_input(shell=True), skip=()), annual_grid())
    (passed, _), = real_builder.calls
    assert passed.property.nra_sf == 140_000.0 and rs.quantity == 140_000.0 and rs.groups == {}
    assert rs.occupancy[0] >= 95_000 / 140_000 - 1e-12  # the BEYOND shell lease stays in place


def test_power_is_one_formula_two_owners():
    """Engine owns the power cost line, the module owns the reimbursement: ratio = eff_power x (1 + markup)."""
    inp = complete(dc_input(eff_power=1.05, markup=0.0))
    res = value_loan(inp, sensitivities=False)
    L = res.schedule.lines
    for t in range(len(L["power_reimbursement"])):
        assert L["power_reimbursement"][t] == pytest.approx(L["opex.power"][t] * 1.05, rel=1e-12)
    assert L["recoverable_opex"][0] == pytest.approx(L["opex.real_estate_taxes"][0])  # power not in the pool
    assert res.in_place.rev_components["power_reimbursement"] == pytest.approx(3_150_000.0)


def test_mall_anchor_owned_excluded_with_real_builder(real_builder):
    m = registry.get("mall")
    rs = m.build_revenue(complete(mall_input()), annual_grid())
    passed, _ = real_builder.calls[0]
    assert passed.property.nra_sf == 200_000 and rs.quantity == 200_000
    assert rs.occupancy[0] <= 1.0


def test_industrial_unit_type_fallback_with_real_builder(real_builder):
    m = registry.get("industrial")
    a = assumptions(unit_types={"warehouse": uta("warehouse", market_rent=8.0, **LEASING)})
    cohorts = (
        Cohort(cohort_id="warehouse|3", unit_type="warehouse", bucket=3, area=80_000, annual_rent=640_000,
               months_to_expiry=30),
        Cohort(cohort_id="flex|VACANT", unit_type="flex", bucket="VACANT", area=20_000, annual_rent=0),
    )  # fmt: skip
    inp = make_input(PropertyType.INDUSTRIAL, assumptions_=a, cohorts=cohorts)
    rs = m.build_revenue(inp, annual_grid())
    passed, _ = real_builder.calls[0]
    assert passed.assumptions.unit_types["flex"].downtime_months.value == 6.0  # filled from warehouse
    # year 1: the in-place lease (escalation steps at analysis anniversaries) plus flex lease-up
    assert rs.base_rent[0] >= 640_000.0


@pytest.mark.parametrize("ptype,code", [(PropertyType.SELF_STORAGE, "ancillary"), (PropertyType.SENIORS, "care")])
def test_superseded_income_not_double_counted(ptype, code):
    """Storage ancillary / seniors care replace the input other-income lines (I1 wiring)."""
    from tests.types.test_seniors import sn_input
    from tests.types.test_storage import st_input

    inp = st_input() if ptype is PropertyType.SELF_STORAGE else sn_input()
    line = IncomeLine(code="other_income", label="Other income", base_amount=99_999.0, statement_amount=99_999.0,
                      gap_months=0, growth_key="other_income")  # fmt: skip
    inp = inp.model_copy(update={"other_income_lines": (line,)})
    rs = registry.get(ptype).build_revenue(inp, annual_grid())
    assert "other_income" in rs.superseded_income_codes
    res = value_loan(inp, sensitivities=False)
    assert "other_income.other_income" not in res.schedule.lines
    assert f"other_income.{code}" in res.schedule.lines
    # in-place (B.8) still uses the statement amount of every input line
    assert res.in_place.other_income_base == pytest.approx(99_999.0)
