"""WP7a acceptance: unit-kernel CashFlow rows (F: GPR, loss to lease, vacancy, concessions in place of rollover rows)."""

from __future__ import annotations

import openpyxl


def _labels(ws):
    return [r[0] for r in ws.iter_rows(values_only=True) if r[0]]


def test_multifamily_cashflow_rows(written, variant_results):
    wb = openpyxl.load_workbook(written["multifamily"])
    labels = _labels(wb["CashFlow"])
    order = ["Gross potential rent", "Loss to lease", "Vacancy", "Concessions", "Base rent"]
    idx = [labels.index(x) for x in order]
    assert idx == sorted(idx)
    assert "Turnover vacancy" not in labels and "Free rent" not in labels
    assert "Other income: utility_reimbursement" in labels
    # live formulas into the unit-revenue block on the Rollover tab
    ws = wb["CashFlow"]
    gpr_row = [c for row in ws.iter_rows() for c in row if c.value == "Gross potential rent"][0].row
    first = ws.cell(gpr_row, 4).value
    assert isinstance(first, str) and first.startswith("=Rollover!")
    ro = _labels(wb["Rollover"])
    assert "Generations" not in ro and "Occupancy occ_t" in ro and "Loss to lease by unit type" in ro
    assert "Unit mix (unit kernel, B.9)" in _labels(wb["RentRoll"])
    # cached values are the engine's lines
    wv = openpyxl.load_workbook(written["multifamily"], data_only=True)["CashFlow"]
    gpr = [wv.cell(gpr_row, 4 + t).value for t in range(len(variant_results["multifamily"].schedule.periods))]
    assert gpr == list(variant_results["multifamily"].schedule.lines["gpr"])


def test_office_cashflow_uses_rollover_rows(written):
    labels = _labels(openpyxl.load_workbook(written["office"])["CashFlow"])
    assert "Turnover vacancy" in labels and "Free rent" in labels and "Gross potential rent" not in labels
    assert "Generations" in _labels(openpyxl.load_workbook(written["office"])["Rollover"])
