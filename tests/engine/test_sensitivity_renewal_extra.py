"""The renewal tornado shock moves the retail anchor renewal extra too, so the module does not put the unshocked value
back when it fills the unit types (loan-area review; avm/engine/sensitivity.py renewal_probability)."""

from __future__ import annotations

import pytest

from avm.engine import sensitivity
from avm.engine.types import registry
from tests.types.test_retail import retail_input


def _anchor(inp):
    return registry.get("retail").fill_unit_type_assumptions(inp).assumptions.unit_types["anchor"].renewal_probability.value


def test_the_anchor_extra_moves_with_the_renewal_shock():
    inp = retail_input(anchor_renewal_probability=0.9)
    assert _anchor(inp) == pytest.approx(0.9)
    assert _anchor(sensitivity.renewal_probability(inp, -0.10)) == pytest.approx(0.8)
    assert _anchor(sensitivity.renewal_probability(inp, 0.10)) == pytest.approx(1.0)  # clipped at 1


def test_no_anchor_extra_is_left_alone():
    inp = retail_input()
    out = sensitivity.renewal_probability(inp, -0.10)
    assert "anchor_renewal_probability" not in out.assumptions.extra
