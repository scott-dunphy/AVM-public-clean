"""Office module (B.14): base_year default, delegation to the leased kernel."""

from __future__ import annotations

from avm.contracts import RecoveryStructure
from avm.engine.types import registry
from tests.conftest import GOLDEN_DIR
from tests.types.conftest import annual_grid

from avm.contracts import EngineInput


def golden_office() -> EngineInput:
    return EngineInput.model_validate_json((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())


def test_default_structure_base_year(fake_builder):
    m = registry.get("office")
    assert m.recovery_structure_default is RecoveryStructure.BASE_YEAR
    inp = golden_office()
    assert inp.recovery.structure is m.recovery_structure_default  # golden property.yaml agrees
    grid = annual_grid()
    rs = m.build_revenue(inp, grid)
    (passed, unit_types), = fake_builder.calls
    assert unit_types == ("office", "retail", "storage")
    assert passed is inp  # every cohort unit type already resolved: input handed over untouched
    assert rs.k == grid.k and rs.quantity == inp.property.nra_sf
    assert m.recoverable_opex_codes(inp) == tuple(l.code for l in inp.opex_lines if l.recoverable)


def test_office_in_place_matches_golden_hand_calc():
    m = registry.get("office")
    ip = m.in_place_revenue(golden_office())
    assert ip.rent == 1_230_000.0
    assert ip.other_income == 60_000.0
    assert ip.quantity == 50_000.0 and ip.occupancy == 0.8
