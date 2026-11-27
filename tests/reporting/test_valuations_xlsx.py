"""The Valuations tab's Excel download (2026-11-23, user)."""

from __future__ import annotations

import io
from datetime import datetime

from openpyxl import load_workbook

from avm.reporting.valuations_xlsx import workbook_bytes


def test_numbers_dates_and_text_never_formulas():
    rows = [{"loan_id": "L1", "property_name": "=HYPERLINK(\"http://x\")", "property_type": "office",
             "cbsa_code": "35620", "as_of": "2025-12-31", "status": "ok", "value_dcf": 100.0, "value_cap": None,
             "value_indexed": "", "value_reconciled": 1234567.0, "change_pct": -0.05, "ltv": 0.6, "n_fail": 0,
             "n_warn": 2}]
    flags = [{"loan_id": "L1", "severity": "warn", "rule_code": "R1", "message": "+cmd", "observed": 1.5},
             {"loan_id": "L1", "severity": "info", "rule_code": "R2", "message": "info only"},
             {"loan_id": "L2", "severity": "fail", "rule_code": "R3", "message": "not listed"}]
    wb = load_workbook(io.BytesIO(workbook_bytes({"id": 7, "batch_label": "b"}, rows, flags)))
    ws = wb["Valuations"]
    name = ws["B2"]
    assert name.value == "=HYPERLINK(\"http://x\")" and name.data_type == "s"
    assert ws["E2"].value == datetime(2025, 12, 31) and ws["E2"].number_format == "yyyy-mm-dd"
    assert ws["J2"].value == 1234567.0 and ws["K2"].value == -0.05 and ws["K2"].number_format == "0.0%"
    assert ws["H2"].value is None
    assert ws["A3"].value == "Total" and ws["J3"].data_type == "f"
    checks = list(wb["Checks"].iter_rows(min_row=2, values_only=True))
    assert [c[2] for c in checks] == ["R1"] and checks[0][3] == "+cmd"
    assert "Not valued" not in wb.sheetnames


def test_empty_run():
    wb = load_workbook(io.BytesIO(workbook_bytes({"id": 1}, [], [], [{"loan_id": "P", "status": "failed",
                                                                        "message": "why"}])))
    assert wb.sheetnames == ["Valuations", "Not valued", "Checks", "Run"]


def test_recoveries_sheet_lists_every_leased_loan():
    rows = [{"loan_id": "O1", "property_name": "Office", "property_type": "office", "recovery_structure": "base_year",
             "recovery_source": "operating_statement", "recovery_efficiency": 0.8, "recoveries_t12": 300000.0,
             "recoveries_year1": 210000.0, "recoveries_vs_t12": -0.3},
            {"loan_id": "M1", "property_type": "multifamily", "recovery_structure": "other_income"},
            {"loan_id": "OLD", "property_type": "office"}]  # valued before the tie-out existed
    wb = load_workbook(io.BytesIO(workbook_bytes({"id": 2}, rows, [])))
    assert wb.sheetnames == ["Valuations", "Recoveries", "Checks", "Run"]
    got = list(wb["Recoveries"].iter_rows(min_row=2, values_only=True))
    assert [g[0] for g in got] == ["O1", "OLD"]  # an older run's leased loan shows, with blanks
    assert got[0][6] == 300000.0 and got[0][8] == 210000.0 and got[0][9] == -0.3
