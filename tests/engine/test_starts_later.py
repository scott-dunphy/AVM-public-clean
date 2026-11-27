"""Leases signed but not started at as-of (2026-11-23, user: "it is vacant until the lease starts")."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import months_between
from avm.engine.run import value_loan
from tests.ingest.helpers import assemble, golden_office_input, make_data_root

LATER = "S400,Delta Dental PC,10000,{rent},psf_year,2027-02-15,2032-02-14,office,,,,,base_year,,,"


def _input(tmp_path, rent="31.00"):
    golden = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    f = next((root / "batches").glob("*/rent_roll/office_001.csv"))
    lines = [ln for ln in f.read_text().splitlines() if not ln.startswith("S400,")]
    f.write_text("\n".join(lines + [LATER.format(rent=rent)]) + "\n")
    inp, flags = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    return golden, inp, flags


def test_vacant_until_the_lease_starts(tmp_path):
    golden, inp, flags = _input(tmp_path)
    (c,) = [c for c in inp.cohorts if c.start_months is not None]
    s = months_between(date(2026, 10, 1), date(2027, 2, 15))
    assert c.cohort_id.endswith("|pre") and c.start_months == pytest.approx(s) and c.annual_rent == 310_000
    assert not any(x.bucket == "VACANT" for x in inp.cohorts)
    res, res0 = value_loan(inp, sensitivities=False), value_loan(golden, sensitivities=False)
    # not in place: in-place rent and occupancy as when the suite was vacant
    assert res.in_place.rev_components["contract_rent"] == res0.in_place.rev_components["contract_rent"]
    assert res.in_place.occupancy == pytest.approx(0.8)
    sch, a = res.schedule.lines, inp.assumptions
    mkt = a.unit_types["office"].market_rent.value
    occ_ip0 = [x for x in res0.schedule.lines["occ_in_place"]]
    # year 1: in place from s (7.5 of 12 months), vacant before it at market rent (turnover vacancy memo)
    assert sch["occ_in_place"][0] == pytest.approx(occ_ip0[0] + 10_000 * (12 - s) / (12 * 50_000))
    pre_rows = [g for g in res.rollover if g.cohort_id == c.cohort_id and g.generation == 0]
    assert pre_rows[0].start_month == pytest.approx(s)
    tv_pre = 10_000 * mkt / 12 * s
    assert sch["turnover_vacancy"][0] >= tv_pre - 1e-6
    assert any(f.rule_code == "V-IN-09" and "vacant until then" in f.message for f in flags)


def test_no_printed_rent_leases_at_market_from_the_start(tmp_path):
    _, inp, _ = _input(tmp_path, rent="")
    res = value_loan(inp, sensitivities=False)
    (g0,) = [g for g in res.rollover if g.cohort_id.endswith("|pre") and g.generation == 0]
    assert g0.start_rent == pytest.approx(inp.assumptions.unit_types["office"].market_rent.value)


def test_unstarted_tenant_is_not_calibrated(tmp_path):
    _, inp, _ = _input(tmp_path)
    later = [t for t in inp.tenants if t.starts_later]
    assert len(later) == 1 and later[0].suite_ids == ("S400",)
    res = value_loan(inp, sensitivities=False)
    if res.tenant_recoveries is not None:
        assert res.tenant_recoveries.occupancy == pytest.approx(0.8)
