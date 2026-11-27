"""Industrial module (B.14): net recoveries, unit-type fallback."""

from __future__ import annotations

from avm.contracts import Cohort, PropertyType, RecoveryStructure
from avm.engine.types import registry
from tests.types.conftest import annual_grid, assumptions, make_input, uta


def test_default_structure_net(fake_builder):
    m = registry.get("industrial")
    assert m.recovery_structure_default is RecoveryStructure.NET
    assert m.unit_types == ("warehouse", "flex", "office")
    a = assumptions(unit_types={"warehouse": uta("warehouse", market_rent=8.0, renewal_probability=0.70,
                                                 downtime_months=6, ti_new=4.0)})  # fmt: skip
    cohorts = (
        Cohort(cohort_id="warehouse|3", unit_type="warehouse", bucket=3, area=80_000, annual_rent=640_000,
               months_to_expiry=30),
        Cohort(cohort_id="flex|VACANT", unit_type="flex", bucket="VACANT", area=20_000, annual_rent=0),
    )  # fmt: skip
    inp = make_input(PropertyType.INDUSTRIAL, assumptions_=a, cohorts=cohorts)
    rs = m.build_revenue(inp, annual_grid())
    passed, _ = fake_builder.calls[0]
    flex = passed.assumptions.unit_types["flex"]
    assert flex.market_rent.value == 8.0 and flex.renewal_probability.value == 0.70 and flex.ti_new.value == 4.0
    assert rs.base_rent[0] == 640_000.0
    assert rs.base_rent[2] == 640_000.0 * 6 / 12
