from __future__ import annotations

from datetime import date

from avm.contracts import Approach, SourceType
from avm.ingest.overrides import validate_overrides
from tests.ingest.helpers import AS_OF, assemble, golden_office_input, make_data_root

GOOD = {"field": "assumptions.exit_cap_rate", "value": 0.0825, "reason": "Broker opinion of value 2026-09, ref 4471",
        "expires": date(2027, 3, 31), "author": "jdoe", "created": date(2026, 10, 2)}


def test_requires_reason_and_expires():
    bad = [{k: v for k, v in GOOD.items() if k != "reason"}, {k: v for k, v in GOOD.items() if k != "expires"},
           {**GOOD, "reason": "short"}, {**GOOD, "field": "assumptions.no_such_field"}, {**GOOD, "author": ""}, "not a mapping"]
    ovs = validate_overrides(bad, AS_OF, loan_id="L1")
    assert ovs.entries == ()
    assert [f.rule_code for f in ovs.flags] == ["V-IN-40"] * 6
    assert all(f.severity.value == "fail" for f in ovs.flags)
    assert "reason" in ovs.flags[0].message and "expires" in ovs.flags[1].message and "unknown field" in ovs.flags[3].message
    assert validate_overrides([GOOD], AS_OF).flags == ()


def test_expired_fails(tmp_path):
    ovs = validate_overrides([{**GOOD, "expires": date(2026, 9, 29)}], AS_OF, loan_id="office_001")
    assert ovs.entries == () and [(f.rule_code, f.severity.value) for f in ovs.flags] == [("V-IN-41", "fail")]
    g = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif, overrides=[{**GOOD, "expires": date(2026, 9, 29)}])
    assert "V-IN-41" in {f.rule_code for f in flags} and inp.assumptions.exit_cap() == 0.07 and inp.overrides == ()


def test_override_recorded_in_provenance(tmp_path):
    g = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    ovs = [GOOD,
           {**GOOD, "field": "unit_types.office.renewal_probability", "value": 0.5},
           {**GOOD, "field": "opex.insurance.base_amount", "value": 60000},
           {**GOOD, "field": "weights.index", "value": 0.10},
           {**GOOD, "field": "capital_items", "value": [{"date": "2027-03-31", "amount": 50000, "description": "Lobby"}]},
           {**GOOD, "field": "recovery.efficiency", "value": 0.45}]
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif, overrides=ovs)
    ec = inp.assumptions.exit_cap_rate
    assert ec.value == 0.0825 and ec.prov.source_type is SourceType.OVERRIDE
    assert ec.prov.note == GOOD["reason"] and ec.prov.reviewed_by == "jdoe" and ec.prov.reviewed_at == date(2026, 10, 2)
    assert [r for r in inp.assumptions.resolved if r.field == "exit_cap_rate"][0].overridden
    assert inp.assumptions.unit_types["office"].renewal_probability.prov.source_type is SourceType.OVERRIDE
    ins = [ln for ln in inp.opex_lines if ln.code.value == "insurance"][0]
    assert ins.base_amount == 60000 and ins.prov.source_type is SourceType.OVERRIDE
    assert inp.weights[Approach.INDEX] == 0.10
    assert inp.capital_items[-1].description == "Lobby" and inp.capital_items[-1].prov.source_type is SourceType.OVERRIDE
    assert inp.recovery.efficiency == 0.45 and inp.recovery.source.value == "override"
    assert len(inp.overrides) == 6
    # 8.25% exit cap is outside the library range [6.5%, 8%]: V-IN-37 warn
    v37 = [f for f in flags if f.rule_code == "V-IN-37"]
    assert v37 and v37[0].severity.value == "warn"
