"""Anchored retail on the SYNTHETIC 5555 fixture (plan 2026-11-26): roles anchor / junior anchor / inline / pad.

Asserts the profile overlay on the retail unit types' library rows, the role join (exact enum equality) and the inline
renewal, downtime, TI and LC conversions.  No model call; no client data.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from avm.contracts.enums import SourceType
from avm.contracts.inputs import Sourced, UnitTypeAssumptions
from avm.contracts.provenance import Provenance
from avm.ingest import mla

FIX = Path(__file__).parent / "fixtures" / "retail_5555_synthetic" / "mla_v2.json"


def _base(unit_type: str) -> UnitTypeAssumptions:
    prov = Provenance(source_type=SourceType.LIBRARY)

    def s(v):
        return Sourced[float](value=float(v), unit="months", prov=prov)

    return UnitTypeAssumptions(unit_type=unit_type, renewal_probability=s(0.6), downtime_months=s(12),
                              term_new_months=s(60), term_renewal_months=s(60))


def test_retail_roles_overlay_on_their_own_library_rows():
    p = mla.parse_stored(json.loads(FIX.read_text()))
    assert p is not None and {x.space_type for x in p.profiles} == {"anchor", "junior_anchor", "inline", "pad"}
    base = {u: _base(u) for u in ("anchor", "junior_anchor", "inline", "pad")}
    out = mla.build_leasing_profiles(p, base, source_file=None)
    assert set(out) == {"R1", "R2", "R3", "R4"}
    inline = out["R3"]
    assert inline.renewal_probability.value == pytest.approx(0.65)
    assert inline.downtime_months.value == 9
    assert inline.ti_new.value == pytest.approx(20.0) and inline.ti_renewal.value == pytest.approx(5.0)
    assert inline.lc_new.value == pytest.approx(0.06)
    assert inline.term_new_months.value == 60
    assert out["R4"].term_new_months.value == 120  # pad: 10 years
    assert out["R4"].lc_new.value == pytest.approx(0.04)


def test_role_join_is_exact_equality_of_the_space_type_enum():
    p = mla.parse_stored(json.loads(FIX.read_text()))
    got = {m.suite_id: (m.profile_id, m.status) for m in mla.match_suites(p, [
        ("A1", None, "anchor"), ("I1", None, "Inline"), ("P1", None, "pad"), ("J1", None, "junior_anchor")])}
    assert got["A1"] == ("R1", "space_type")
    assert got["I1"] == ("", "none")  # case differs: not joined
    assert got["P1"] == ("R4", "space_type")
    assert got["J1"] == ("R2", "space_type")
    assert mla.match_suites(p, [("INL-1", None, "inline")])[0].profile_id == "R3"  # named suite, exact id
