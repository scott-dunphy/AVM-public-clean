"""Retail module (B.14): anchor vs inline leasing parameters."""

from __future__ import annotations

from avm.contracts import Cohort, IncomeLine, PropertyType
from avm.engine.types import registry
from tests.types.conftest import annual_grid, assumptions, make_input, uta

LEASING = ("renewal_probability", "downtime_months", "term_new_months", "term_renewal_months", "ti_new", "ti_renewal")


def retail_input(**extra):
    a = assumptions(
        unit_types={
            "anchor": uta("anchor", market_rent=12.0, renewal_probability=0.80, downtime_months=12,
                          term_new_months=120, term_renewal_months=120, ti_new=15, ti_renewal=0),
            "inline": uta("inline", market_rent=30.0, renewal_probability=0.65, downtime_months=9,
                          term_new_months=60, term_renewal_months=60, ti_new=25, ti_renewal=5, lc_new=0.06),
        },
        extra=extra,
    )  # fmt: skip
    cohorts = (
        Cohort(cohort_id="anchor|8", unit_type="anchor", bucket=8, area=60_000, annual_rent=720_000, months_to_expiry=90),
        Cohort(cohort_id="junior_anchor|4", unit_type="junior_anchor", bucket=4, area=20_000, annual_rent=300_000,
               months_to_expiry=40),
        Cohort(cohort_id="inline|2", unit_type="inline", bucket=2, area=15_000, annual_rent=450_000, months_to_expiry=20),
        Cohort(cohort_id="pad|6", unit_type="pad", bucket=6, area=5_000, annual_rent=200_000, months_to_expiry=70),
    )  # fmt: skip
    return make_input(PropertyType.RETAIL, assumptions_=a, cohorts=cohorts)


def vals(row):
    return tuple(getattr(row, f).value for f in LEASING)


def test_anchor_vs_inline_parameters(fake_builder):
    m = registry.get("retail")
    inp = retail_input()
    m.build_revenue(inp, annual_grid())
    (passed, unit_types), = fake_builder.calls
    assert unit_types == ("anchor", "junior_anchor", "inline", "pad")
    ut = passed.assumptions.unit_types
    assert vals(ut["anchor"]) == (0.80, 12, 120, 120, 15, 0)
    assert vals(ut["inline"]) == (0.65, 9, 60, 60, 25, 5)
    # junior anchors borrow from anchors, pads from inline
    assert vals(ut["junior_anchor"]) == vals(ut["anchor"])
    assert vals(ut["pad"]) == vals(ut["inline"])
    assert ut["pad"].market_rent.value == 30.0 and ut["junior_anchor"].market_rent.value == 12.0
    # fields absent on the anchor row fall back to the type-level (inline) row
    assert ut["anchor"].lc_new.value == 0.06
    # the original input is not mutated
    assert set(inp.assumptions.unit_types) == {"anchor", "inline"}


def test_anchor_renewal_probability_extra_and_pct_rent(fake_builder):
    m = registry.get("retail")
    inp = retail_input(anchor_renewal_probability=0.9, pct_rent_base=50_000)
    grid = annual_grid()
    rs = m.build_revenue(inp, grid)
    passed, _ = fake_builder.calls[0]
    assert passed.assumptions.unit_types["anchor"].renewal_probability.value == 0.9
    assert passed.assumptions.unit_types["inline"].renewal_probability.value == 0.65
    assert rs.other_income_lines["percentage_rent"] == (50_000.0,) * grid.k  # flat growth
    # an input percentage_rent line wins: nothing generated
    line = IncomeLine(code="percentage_rent", label="Pct", base_amount=1.0, statement_amount=1.0)
    rs2 = m.build_revenue(inp.model_copy(update={"other_income_lines": (line,)}), grid)
    assert "percentage_rent" not in rs2.other_income_lines
