"""The loan-terms upload template: download, fill, parse; cell-level errors; versions; marked files (plan 4.1, 6.2)."""

from __future__ import annotations

import io
from datetime import date, datetime

import openpyxl

from avm.ingest import loan_template as lt


def _fill(data: bytes, sheets: dict[str, list[dict]]) -> bytes:
    """Write rows into a downloaded template: each dict maps a column code (row 1) to a value."""
    wb = openpyxl.load_workbook(io.BytesIO(data))
    for sheet, rows in sheets.items():
        ws = wb[sheet]
        codes = {str(c.value): c.column for c in ws[1] if c.value}
        for i, row in enumerate(rows, start=3):
            for code, value in row.items():
                ws.cell(i, codes[code], value)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


FIXED = {
    "loan_id": "100234", "lender": "Example Life Co", "note_date": "2021-11-10", "original_balance": 25_000_000,
    "current_balance": 24_310_550.12, "balance_date": "2026-10-31", "funding_date": "2021-11-15",
    "first_payment_date": "2022-01-01", "maturity_date": "2031-12-01", "rate_type": "fixed", "note_rate": 0.0575,
    "day_count": "actual_360", "amort_type": "level_payment", "amort_months": 360, "payment_sizing": "thirty_360",
    "recourse": "non_recourse", "carve_outs": "yes", "lockbox": "springing",
}


def _good_bytes() -> bytes:
    return _fill(lt.template_bytes(), {
        "Loans": [FIXED],
        "Rate steps": [{"loan_id": "100234", "effective_date": "2027-01-01", "kind": "rate", "value": 0.06}],
        "Amortization": [{"loan_id": "100234", "due_date": "2027-02-01", "principal": 31250}],
        "Extensions": [{"loan_id": "100234", "seq": 1, "months": 12, "fee_pct": 0.0025, "notice_days": 60,
                        "exercised": "no"}],
        "Prepayment": [
            {"loan_id": "100234", "seq": 1, "start_date": "2021-11-15", "end_date": "2023-12-31", "type": "lockout"},
            {"loan_id": "100234", "seq": 2, "start_date": "2024-01-01", "end_date": "2031-08-31",
             "type": "yield_maintenance", "ym_index": "treasury", "ym_min_pct": 0.01},
        ],
        "Funding": [{"loan_id": "100234", "date": "2027-06-01", "amount": 1500000, "purpose": "ti_lc",
                     "status": "scheduled"}],
        "Reserves": [{"loan_id": "100234", "kind": "replacement", "monthly_deposit": 4167, "current_balance": 150000,
                      "balance_date": "2026-10-31"}],
        "Covenants": [{"loan_id": "100234", "purpose": "cash_sweep_trigger", "metric": "dscr_ncf", "test": "min",
                       "threshold": 1.15, "test_frequency": "quarterly", "income_basis": "t12",
                       "debt_service_basis": "actual", "consequence": "cash_sweep"}],
        "Hedges": [{"loan_id": "100234", "strike": 0.045, "notional": 25_000_000, "expiry": "2027-12-01",
                    "index": "term_sofr_1m", "provider": "Example Bank"}],
    })


def test_download_round_trip_reads_every_group():
    r = lt.parse_template(_good_bytes(), source_file="loan_terms.xlsx")
    assert r.ok and r.version == "v1" and r.order == ("100234",)
    t = r.loans["100234"]
    assert t.note_rate.value == 0.0575 and t.note_rate.unit == "rate"
    assert t.note_rate.prov.source_type.value == "loan_template"
    assert t.note_rate.prov.locator == "Loans!row 3"
    assert t.maturity_date.value == date(2031, 12, 1)
    assert t.current_balance.value == 24_310_550.12
    assert t.day_count.value.value == "actual_360" and t.rate_type.value.value == "fixed"
    assert t.rate_steps[0].effective == date(2027, 1, 1) and t.rate_steps[0].value == 0.06
    assert t.principal_table[0].principal == 31250.0
    assert t.extensions[0].months == 12 and t.extensions[0].exercised is False
    assert [p.type.value for p in t.prepay] == ["lockout", "yield_maintenance"]
    assert t.future_funding[0].amount == 1_500_000.0 and t.future_funding[0].status.value == "scheduled"
    assert t.reserves[0].kind.value == "replacement"
    assert t.covenants[0].metric.value == "dscr_ncf" and t.covenants[0].test == "min"
    assert t.hedge_caps[0].strike == 0.045 and t.hedge_caps[0].provider == "Example Bank"
    assert t.recourse.value.value == "non_recourse" and t.carve_outs.value is True


def test_rate_as_a_whole_number_is_refused_with_the_cell_and_the_fix():
    data = _fill(lt.template_bytes(), {"Loans": [dict(FIXED, note_rate=5.75)]})
    r = lt.parse_template(data)
    assert "100234" not in r.loans
    msg = r.errors["100234"][0]
    col = openpyxl.utils.get_column_letter([c.code for c in lt.LOAN_COLUMNS].index("note_rate") + 1)
    assert msg == f"Loans!{col}3 (note_rate): 5.75 is above 0.25; enter 5.75% as 0.0575"


def test_unknown_enum_names_the_cell_and_the_allowed_values():
    data = _fill(lt.template_bytes(), {"Loans": [FIXED], "Covenants": [
        {"loan_id": "100234", "purpose": "cash_sweep_trigger", "metric": "DSCR", "test": "min", "threshold": 1.1}]})
    r = lt.parse_template(data)
    msg = r.errors["100234"][0]
    assert msg.startswith("Covenants!") and "(metric)" in msg and "'DSCR' is not one of dscr_noi" in msg


def test_bad_date_text_is_refused_not_interpreted():
    data = _fill(lt.template_bytes(), {"Loans": [dict(FIXED, maturity_date="12/2031")]})
    r = lt.parse_template(data)
    msg = r.errors["100234"][0]
    assert "Loans!" in msg and "(maturity_date)" in msg and "is not a date; use an Excel date or 2031-12-01" in msg


def test_one_loans_errors_do_not_block_the_others():
    data = _fill(lt.template_bytes(), {"Loans": [
        FIXED, dict(FIXED, loan_id="200999", note_rate=7.5)]})
    r = lt.parse_template(data)
    assert set(r.loans) == {"100234"} and "200999" in r.errors and r.order == ("100234",)


def test_child_row_for_an_unknown_loan_is_an_error_for_that_id():
    data = _fill(lt.template_bytes(), {"Loans": [FIXED], "Funding": [
        {"loan_id": "999", "date": "2027-06-01", "amount": 1, "purpose": "capex", "status": "funded"}]})
    r = lt.parse_template(data)
    assert "999" in r.errors and "is not on the Loans sheet" in r.errors["999"][0]


def test_duplicate_loan_id_and_overlapping_prepayment_are_errors():
    dup = _fill(lt.template_bytes(), {"Loans": [FIXED, FIXED]})
    assert "already on row" in lt.parse_template(dup).errors["100234"][0]
    ov = _fill(lt.template_bytes(), {"Loans": [FIXED], "Prepayment": [
        {"loan_id": "100234", "seq": 1, "start_date": "2024-01-01", "end_date": "2026-01-01", "type": "open"},
        {"loan_id": "100234", "seq": 2, "start_date": "2025-01-01", "end_date": "2027-01-01", "type": "open"}]})
    assert any("overlap" in m for m in lt.parse_template(ov).errors["100234"])


def test_excel_typed_cells_are_normalised_to_the_same_terms():
    typed = _fill(lt.template_bytes(), {"Loans": [dict(
        FIXED, loan_id=100234, note_date=datetime(2021, 11, 10), maturity_date=datetime(2031, 12, 1),
        payment_day=1.0, amort_months=360.0)]})
    plain = _fill(lt.template_bytes(), {"Loans": [FIXED]})
    a = lt.parse_template(typed).loans["100234"]
    b = lt.parse_template(plain).loans["100234"]
    assert a.loan_id == "100234" and a.maturity_date.value == b.maturity_date.value == date(2031, 12, 1)
    assert a.note_date.value == date(2021, 11, 10) and a.payment_day.value == 1


def test_formula_cell_without_a_stored_value_is_refused():
    data = _fill(lt.template_bytes(), {"Loans": [dict(FIXED, lender="=Sheet9!A1")]})
    r = lt.parse_template(data)
    assert "100234" not in r.loans
    assert "formula without a stored value; paste the value" in r.errors["100234"][0]


def test_unknown_version_is_refused_and_a_marked_file_is_recognised():
    data = lt.template_bytes()
    wb = openpyxl.load_workbook(io.BytesIO(data))
    wb["Read me"]["B1"] = "v9"
    buf = io.BytesIO()
    wb.save(buf)
    r = lt.parse_template(buf.getvalue())
    assert r.loans == {} and "not supported" in r.file_errors[0]
    assert lt.is_template(data)
    assert not lt.is_template(b"not a workbook")


def test_not_the_marker_is_not_a_template():
    wb = openpyxl.Workbook()
    buf = io.BytesIO()
    wb.save(buf)
    assert not lt.is_template(buf.getvalue())
    assert "not a loan-terms template" in lt.parse_template(buf.getvalue()).file_errors[0]


def test_missing_column_code_is_a_file_error():
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    ws = wb["Loans"]
    ws.cell(1, 1).value = "loan_identifier"
    buf = io.BytesIO()
    wb.save(buf)
    r = lt.parse_template(buf.getvalue())
    assert any("loan_id" in m for m in r.file_errors)


def test_blank_template_has_every_sheet_and_code():
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    assert {"Read me", "Loans", "Lists", "Rate steps", "Amortization", "Extensions", "Prepayment", "Funding",
            "Reserves", "Covenants", "Hedges"} <= set(wb.sheetnames)
    codes = [c.value for c in wb["Loans"][1]]
    assert codes == [c.code for c in lt.LOAN_COLUMNS]


def _without_sheet(data: bytes, name: str) -> bytes:
    wb = openpyxl.load_workbook(io.BytesIO(data))
    del wb[name]
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_missing_loans_sheet_is_a_file_error_not_an_exception():
    r = lt.parse_template(_without_sheet(lt.template_bytes(), "Loans"))
    assert r.loans == {} and any("'Loans' sheet" in m for m in r.file_errors)


def test_missing_child_sheet_is_a_file_error_not_an_exception():
    r = lt.parse_template(_without_sheet(_good_bytes(), "Funding"))
    assert any("'Funding' sheet" in m for m in r.file_errors)


def test_unassigned_child_column_rejects_the_file():
    wb = openpyxl.load_workbook(io.BytesIO(_good_bytes()))
    wb["Funding"].cell(1, wb["Funding"].max_column + 1).value = "mystery"
    buf = io.BytesIO()
    wb.save(buf)
    r = lt.parse_template(buf.getvalue())
    assert any("mystery" in m for m in r.file_errors)


def test_size_limit_is_checked_before_the_workbook_is_read(monkeypatch):
    monkeypatch.setattr(lt, "MAX_XLSX_BYTES", 10)
    r = lt.parse_template(lt.template_bytes())
    assert r.loans == {} and "byte limit" in r.file_errors[0]
    assert lt.is_template(lt.template_bytes()) is False


def test_cell_limit_is_checked_before_the_workbook_is_read(monkeypatch):
    monkeypatch.setattr(lt, "MAX_XLSX_CELLS", 5)
    r = lt.parse_template(lt.template_bytes())
    assert "MAX_XLSX_CELLS" in r.file_errors[0]


def test_units_come_from_the_column_table():
    assert lt.field_unit("note_rate") == "rate"
    assert lt.field_unit("maturity_date") == "date"
    r = lt.parse_template(_good_bytes())
    assert r.loans["100234"].maturity_date.unit == lt.field_unit("maturity_date")


def test_ratio_columns_carry_the_ratio_unit_and_say_decimal_ratio():
    """Review 2026-11-25: a ratio column (max_ltv, on a child sheet) showed the unit usd; it is a decimal ratio (0.65)."""
    from avm.ingest import loan_template as lt

    every = [*lt.LOAN_COLUMNS, *(x for _, _, cols in lt.CHILD_SHEETS.values() for x in cols)]
    ltv = next(c for c in every if c.code == "max_ltv")
    assert ltv.unit == "ratio"
    assert "decimal ratio (0.65)" in lt._describe(ltv)
    rate = next(c for c in every if c.code == "min_debt_yield")
    assert rate.unit == "rate"  # the other num columns keep their units
    balance = next(c for c in every if c.kind == "num" and not c.rate and not c.ratio)
    assert balance.unit == "usd" and "USD" in lt._describe(balance)
