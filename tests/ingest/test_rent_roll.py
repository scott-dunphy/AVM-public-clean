from __future__ import annotations

import json
from datetime import date

import openpyxl
import pytest

from avm.contracts import Grid, PropertyType, RentRollRow, analysis_start_for
from avm.ingest import StandardizedTable, standardize, write_standardized
from avm.ingest.rent_roll import build_cohorts, build_unit_mix
from avm.ingest.type_facts import TYPE_FACTS
from tests.ingest.helpers import GOLDEN

AS_OF = date(2026, 9, 30)
GRID = Grid.build("annual", 10, analysis_start_for(AS_OF))
HDR = "suite_id,tenant_name,area_sf,rent_psf,rent_basis,lease_exp,unit_count,occupied_units,capacity_kw\n"


def _std(tmp_path, text: str, name="rr.csv") -> StandardizedTable:
    f = tmp_path / name
    f.write_text(text)
    t = standardize(f, "rent_roll")
    assert isinstance(t, StandardizedTable), t
    return t


def test_rent_basis_normalization(tmp_path):
    rows = [
        "A,T1,1000,24,psf_year,2030-12-31,,,",
        "B,T2,1000,2,psf_month,2030-12-31,,,",
        "C,T3,1000,24000,total_year,2030-12-31,,,",
        "D,T4,1000,2000,total_month,2030-12-31,,,",
        "E,T5,1000,200,unit_month,2030-12-31,12,10,",
        "F,T6,1000,20,kw_month,2030-12-31,,,100",
    ]
    t = _std(tmp_path, HDR + "\n".join(rows) + "\n")
    assert t.is_identity and not t.flags
    assert [r.normalized_annual_rent() for r in t.rows] == [24000.0] * 6
    cohorts = build_cohorts(t.rows, AS_OF, GRID, TYPE_FACTS[PropertyType.OFFICE], None)
    assert len(cohorts) == 1 and cohorts[0].annual_rent == 6 * 24000.0


def test_vacant_markers(tmp_path):
    rows = ["101,Acme,1000,24000,total_year,2030-12-31,,,", "102,vacant,500,,total_year,,,,", "103,,700,,total_year,,,,",
            "104,VACANT,300,,total_year,,,,"]
    t = _std(tmp_path, HDR + "\n".join(rows) + "\n")
    assert t.is_identity and not t.flags
    assert [r.is_vacant for r in t.rows] == [False, True, True, True]
    assert t.rows[1].tenant_name == "VACANT"
    assert t.rows[0].rent_basis.value == "total_year"
    cohorts = build_cohorts(t.rows, AS_OF, GRID, TYPE_FACTS[PropertyType.OFFICE], None)
    vac = [c for c in cohorts if c.bucket == "VACANT"]
    assert len(vac) == 1 and vac[0].area == 1500.0 and vac[0].months_to_expiry is None


@pytest.mark.parametrize("loan_id", ["office_001", "datacenter_002", "mall_001"])
def test_cohort_bucketing_and_mean_months_to_expiry(tmp_path, loan_id):
    t = standardize(GOLDEN / loan_id / "rent_roll.csv", "rent_roll")
    pt = {"office_001": PropertyType.OFFICE, "datacenter_002": PropertyType.DATA_CENTER, "mall_001": PropertyType.MALL}[loan_id]
    got = [c.model_dump(mode="json") for c in build_cohorts(t.rows, AS_OF, GRID, TYPE_FACTS[pt], None)]
    exp = json.loads((GOLDEN / loan_id / "expected_hand_calc.json").read_text())["cohorts"]
    assert len(got) == len(exp)
    for g, e in zip(got, exp):
        for k, v in e.items():
            assert g[k] == pytest.approx(v) if isinstance(v, float) else g[k] == v, (k, g, e)


def test_cohort_mean_months_mtm_and_beyond():
    def row(sid, area, exp, **kw):
        return RentRollRow(suite_id=sid, tenant_name="T" + sid, area_sf=area, rent_psf=10.0, rent_basis="psf_year", lease_exp=exp,
                           unit_type="office", **kw)

    rows = [row("1", 1000, date(2028, 3, 31), escalation_pct=0.03), row("2", 3000, date(2028, 9, 30)),  # same bucket 2
            row("3", 500, date(2025, 1, 31)), row("4", 500, None),  # expired / blank -> MTM
            row("5", 800, date(2040, 1, 31)), row("6", 200, date(2026, 9, 30)),  # beyond horizon; expires at as_of
            row("7", 100, date(2029, 1, 31), lease_start=date(2030, 1, 1))]  # start after expiry -> MTM (V-IN-09)
    cs = {c.cohort_id: c for c in build_cohorts(rows, AS_OF, GRID, TYPE_FACTS[PropertyType.OFFICE], None)}
    c2, e1 = cs["office|2"], cs["office|2|l:1"]
    # a suite with its own escalation is its own cohort (2026-11-24, user: lease by lease); the rest keep the library
    assert c2.area == 3000 and c2.months_to_expiry == pytest.approx(24) and c2.escalation_pct is None
    assert e1.area == 1000 and e1.months_to_expiry == pytest.approx(18) and e1.escalation_pct == pytest.approx(0.03)
    assert e1.suite_ids == ("1",)
    assert cs["office|MTM"].area == 1300 and cs["office|MTM"].months_to_expiry == 6.0
    assert cs["office|BEYOND"].months_to_expiry > GRID.horizon_months
    assert list(cs)[0] == "office|2|l:1"


def test_leases_ending_in_the_two_years_after_the_hold_keep_their_own_cohorts():
    """2026-11-24: the hold may be extended a year and the year after that is capitalized, so a lease ending in year
    hold + 2 is a year bucket that rolls, not BEYOND (start 2026-10-01: month 138 ends 2038-03-31, 145 is 2038-10-31)."""
    def row(sid, exp):
        return RentRollRow(suite_id=sid, tenant_name="T" + sid, area_sf=1000, rent_psf=10.0, rent_basis="psf_year",
                           lease_exp=exp, unit_type="office")

    assert GRID.bucket_horizon_months == 144
    cs = {c.cohort_id: c for c in build_cohorts([row("1", date(2037, 3, 31)), row("2", date(2038, 3, 31)),
                                                 row("3", date(2038, 9, 30)), row("4", date(2038, 10, 31))],
                                                AS_OF, GRID, TYPE_FACTS[PropertyType.OFFICE], None)}
    assert cs["office|11"].suite_ids == ("1",)
    assert cs["office|12"].suite_ids == ("2", "3")
    assert cs["office|BEYOND"].suite_ids == ("4",)


def test_a_suite_with_its_own_renewal_or_free_rent_is_its_own_cohort():
    """2026-11-24, user: lease by lease for renewal probability and free rent too, never one suite's value averaged
    over (and so set for) the whole cohort."""
    def row(sid, **kw):
        return RentRollRow(suite_id=sid, tenant_name="T" + sid, area_sf=1000, rent_psf=10.0, rent_basis="psf_year",
                           lease_exp=date(2028, 6, 30), unit_type="office", **kw)

    cs = {c.cohort_id: c for c in build_cohorts([row("1", renewal_prob=0.9), row("2", free_rent_months=3.0), row("3")],
                                                AS_OF, GRID, TYPE_FACTS[PropertyType.OFFICE], None)}
    assert set(cs) == {"office|2|l:1", "office|2|l:2", "office|2"}
    assert cs["office|2|l:1"].renewal_prob == 0.9 and cs["office|2|l:2"].free_rent_remaining == 3.0
    assert cs["office|2"].renewal_prob is None and cs["office|2"].free_rent_remaining == 0.0


def test_unit_mix_matches_hand_calc():
    t = standardize(GOLDEN / "multifamily_001" / "rent_roll.csv", "rent_roll")
    mix = build_unit_mix(t.rows, TYPE_FACTS[PropertyType.MULTIFAMILY], None)
    exp = json.loads((GOLDEN / "multifamily_001" / "expected_hand_calc.json").read_text())["unit_mix"]
    # the hand calc has the figures; the source label and note (every unit kernel, 2026-11-25) are checked apart
    figures = [{k: v for k, v in r.model_dump(mode="json").items() if k not in ("market_source", "market_note")}
               for r in mix.rows]
    assert figures == exp
    assert set(mix.market_source.values()) == {"rent_roll_market"}


def test_provenance_cell_locator(tmp_path):
    t = _std(tmp_path, HDR + "A,Acme,1000,24,psf_year,2030-12-31,,,\nB,Beta,500,30,psf_year,2031-06-30,,,\n")
    rec = {(r.row_key, r.column): r for r in t.provenance}
    r = rec[("B", "area_sf")]
    assert r.locator == "C3" and r.raw_text == "500" and r.file_sha256 == t.file_sha256 and r.table == "rent_roll"
    assert r.mapping_id == "system.rent_roll.identity" and r.mapping_version == 1
    assert t.row_provs[1].locator == "row 3"
    # xlsx: sheet-qualified cell references, header found below a title row
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Acme Servicing rent roll as of 9/30/2026"])
    ws.append(["suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_exp"])
    ws.append(["A", "Acme", 1000, 24, "psf_year", date(2030, 12, 31)])
    wb.save(tmp_path / "rr.xlsx")
    tx = standardize(tmp_path / "rr.xlsx", "rent_roll")
    rx = {(r.row_key, r.column): r for r in tx.provenance}
    assert rx[("A", "lease_exp")].locator == "Rent Roll!F3"
    assert tx.rows[0].lease_exp == date(2030, 12, 31) and tx.row_provs[0].locator == "Rent Roll!row 3"
    out = write_standardized(t, tmp_path / "standardized" / "L1")
    lines = (out.parent / "provenance.jsonl").read_text().splitlines()
    assert len(lines) == len(t.provenance) and json.loads(lines[0])["table"] == "rent_roll"
