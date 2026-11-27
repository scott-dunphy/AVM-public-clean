"""standardize reads canonical-layout files only; every other file goes to MetIQ (2026-11-21, "all files go to MetIQ")."""

from __future__ import annotations

from datetime import date

import openpyxl
import pytest

from avm.contracts import Severity
from avm.ingest import NeedsMapping, StandardizedTable, standardize
from avm.ingest.aliases import normalize_header


def test_non_canonical_rent_roll_needs_metiq(tmp_path):
    f = tmp_path / "servicer_rr.csv"
    f.write_text("Suite,Tenant,SF,Annual Rent,Lease To\n100,Acme,1000,24000,12/31/2030\n")
    res = standardize(f, "rent_roll", loan_id="L-1")
    assert isinstance(res, NeedsMapping)
    assert res.headers == ("Suite", "Tenant", "SF", "Annual Rent", "Lease To")
    assert "prepare-loan" in res.reason and "MetIQ" in res.reason and "collateral/L-1/" in res.reason
    (flag,) = res.flags
    assert flag.rule_code == "V-IN-03" and flag.severity is Severity.FAIL and flag.loan_id == "L-1"
    assert "prepare-loan" in flag.message


def test_canonical_header_below_title_rows_is_read(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Synthetic rent roll (invented)"])
    ws.append(["as of 2026-09-30"])
    ws.append([])
    ws.append(["suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_exp"])  # row 4
    ws.append(["A", "Acme", 1000, 24, "psf_year", date(2030, 12, 31)])
    ws.append(["B", "VACANT", 500, None, "psf_year", None])
    wb.save(tmp_path / "rr.xlsx")
    t = standardize(tmp_path / "rr.xlsx", "rent_roll")
    assert isinstance(t, StandardizedTable), t
    assert t.is_identity and not t.flags and t.header_row == 4 and t.sheet_name == "Rent Roll"
    assert [r.suite_id for r in t.rows] == ["A", "B"] and t.rows[1].is_vacant
    assert t.rows[0].lease_exp == date(2030, 12, 31) and t.row_provs[0].locator == "Rent Roll!row 5"


def test_canonical_csv_header_below_title_row_is_read(tmp_path):
    f = tmp_path / "rr.csv"
    f.write_text("Rent roll (synthetic)\n\nsuite_id,tenant_name,area_sf,rent_psf,rent_basis,lease_exp\n"
                 "A,Acme,1000,24,psf_year,2030-12-31\n")
    t = standardize(f, "rent_roll")
    assert isinstance(t, StandardizedTable), t
    assert t.header_row == 3 and len(t.rows) == 1 and t.rows[0].normalized_annual_rent() == 24000.0


@pytest.mark.parametrize("raw, norm", [
    ("Suite ID", "suite id"),
    ("  Rent ($/SF/yr) ", "rent sf yr"),
    ("Área SF", "rea sf"),
    ("a__b--c", "a b c"),
    (None, ""),
])
def test_normalize_header_pinned(raw, norm):
    assert normalize_header(raw) == norm
