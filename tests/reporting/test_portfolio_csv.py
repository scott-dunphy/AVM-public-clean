"""WP7a acceptance: valuations.csv and validation.csv (C.10)."""

from __future__ import annotations

import csv

import pytest

from avm.contracts import VALIDATION_CSV_COLUMNS, VALUATIONS_CSV_COLUMNS, LoanStatus, ValidationFlag
from avm.reporting import portfolio_csv

# C.10 "Order in file", typed from the plan (independent of the contract constant)
PLAN_ORDER = (
    "loan_id, property_name, property_type, cbsa_code, as_of, status, value_reconciled, value_reconciled_unrounded, "
    "value_cap, value_dcf, value_indexed, weight_cap, weight_dcf, weight_index, "
    "origination_value, origination_date, change_pct, noi_in_place, noi_t12, noi_year1, cap_rate_in_place, "
    "discount_rate, exit_cap_rate, implied_going_in_cap, terminal_share, occupancy, recovery_efficiency, "
    "recovery_source, ncreif_cut, ncreif_appreciation, current_balance, ltv, value_psf, n_fail, "
    "n_warn, ai_extracted_inputs, overrides_applied, input_hash, engine_version, workbook_path, "
    "recovery_structure, recoveries_t12, recoveries_year1, recoveries_vs_t12, recoveries_appraisal, "
    "recoveries_vs_appraisal, recoveries_hold_avg, recoveries_final_year, "
    "debt_status, loan_rate, loan_rate_type, loan_day_count, loan_payment, loan_maturity, loan_balloon, "
    "debt_service_year1, loan_balance_end_hold, loan_input_hash, dscr_year1, debt_yield_year1, ltv_at_maturity, "
    "benchmark_value, benchmark_low, benchmark_high, benchmark_ratio, benchmark_percentile, benchmark_position, "
    "benchmark_cut, benchmark_level, benchmark_vintage, value_mla_crosscheck, mla_crosscheck_diff_pct, "
    "market_rent_source"
).split(", ")  # 2026-11-26: the two MLA cross-check columns (blank when the cross-check is off)


def _rows(path):
    with open(path, newline="") as fh:
        return list(csv.reader(fh))


def test_columns_exact_order(tmp_path, sample_result):
    p = tmp_path / "valuations.csv"
    portfolio_csv.append(sample_result, p, workbook_path="bridge/office_001.xlsx")
    rows = _rows(p)
    assert rows[0] == PLAN_ORDER == list(VALUATIONS_CSV_COLUMNS)
    assert len(rows) == 2 and len(rows[1]) == len(PLAN_ORDER)
    row = dict(zip(rows[0], rows[1]))
    r = sample_result
    assert row["loan_id"] == "office_001" and row["status"] == "OK"
    assert float(row["value_reconciled"]) == r.reconciliation.value_rounded == 11714000.0  # index value V0 x A (B.10 revised); cap on the T12 NOI
    assert float(row["value_reconciled_unrounded"]) == r.reconciliation.value
    assert float(row["value_dcf"]) == r.dcf.value and float(row["value_cap"]) == r.in_place.value
    assert float(row["weight_dcf"]) == 0.3 and row["recovery_source"] == "operating_statement"
    assert float(row["noi_year1"]) == r.schedule.lines["noi"][0]
    assert float(row["ltv"]) == pytest.approx(6_900_000 / r.reconciliation.value)
    assert float(row["change_pct"]) == pytest.approx(r.reconciliation.value / 11_000_000 - 1)
    assert float(row["ncreif_appreciation"]) == pytest.approx(r.indexing.A - 1)
    assert row["n_fail"] == "0" and row["n_warn"] == "0" and row["overrides_applied"] == "0"
    assert row["as_of"] == "2026-09-30" and row["origination_date"] == "2024-08-15"
    assert row["workbook_path"] == "bridge/office_001.xlsx" and row["input_hash"] == r.meta.input_hash
    # append adds rows under a single header
    portfolio_csv.append(sample_result, p)
    rows = _rows(p)
    assert len(rows) == 3 and rows.count(PLAN_ORDER) == 1


def test_failed_loan_row_has_status_and_blanks(tmp_path, variant_results):
    p = tmp_path / "valuations.csv"
    failed = variant_results["failed"]
    portfolio_csv.append(failed, p)
    portfolio_csv.append(portfolio_csv.failed_row("loan_x", "NEEDS_MAPPING", property_name="X Plaza"), p)
    rows = _rows(p)
    assert rows[0] == PLAN_ORDER
    a = dict(zip(rows[0], rows[1]))
    assert a["status"] == "FAILED_INPUT" and a["n_fail"] == "1" and a["n_warn"] == "0"
    for col in ("value_reconciled", "value_reconciled_unrounded", "value_cap", "value_dcf",
                "value_indexed", "weight_cap", "weight_dcf", "weight_index", "change_pct", "noi_in_place", "noi_year1",
                "discount_rate", "exit_cap_rate", "ltv", "value_psf", "workbook_path"):
        assert a[col] == "", col
    b = dict(zip(rows[0], rows[2]))
    assert b["loan_id"] == "loan_x" and b["status"] == LoanStatus.NEEDS_MAPPING.value
    assert b["property_name"] == "X Plaza"
    assert all(b[c] == "" for c in PLAN_ORDER if c not in ("loan_id", "status", "property_name", "n_fail", "n_warn",
                                                             "ai_extracted_inputs", "overrides_applied"))


def test_write_whole_file_and_header_guard(tmp_path, variant_results):
    p = tmp_path / "valuations.csv"
    portfolio_csv.write([variant_results["office"], variant_results["index_dropped"]], p)
    rows = _rows(p)
    assert len(rows) == 3
    assert rows[2][rows[0].index("value_indexed")] == ""
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        portfolio_csv.append(variant_results["office"], bad)


def test_validation_csv(tmp_path, variant_results):
    p = tmp_path / "validation.csv"
    portfolio_csv.append_validation(variant_results["failed"], p)
    flag = ValidationFlag(rule_code="V-EN-06", severity="warn", message="NOI differs", observed=0.12, threshold=0.1)
    portfolio_csv.append_validation([flag], p, loan_id="loan_y")
    rows = _rows(p)
    assert rows[0] == list(VALIDATION_CSV_COLUMNS)
    assert [r[:3] for r in rows[1:]] == [["office_001", "V-IN-01", "fail"], ["office_001", "V-IN-14", "info"],
                                         ["loan_y", "V-EN-06", "warn"]]
    assert rows[3][5:7] == ["0.12", "0.1"]


def test_append_failed_without_result(tmp_path, sample_result):
    """CLI path (WP9) for loans that never produced an EngineResult: only loan_id, as_of, status, message/flags."""
    from datetime import date

    v, f = tmp_path / "valuations.csv", tmp_path / "validation.csv"
    portfolio_csv.append(sample_result, v)
    portfolio_csv.append_failed(v, "loan_m", date(2026, 9, 30), LoanStatus.NEEDS_MAPPING,
                                message="No approved mapping for rent_roll.xlsx", validation_path=f)
    warn = ValidationFlag(rule_code="V-IN-07", severity="warn", message="T-12 stale")
    fail = ValidationFlag(rule_code="V-IN-01", severity="fail", message="No operations source", source_file="t12.pdf")
    portfolio_csv.append_failed(v, "loan_f", date(2026, 9, 30), "FAILED_INPUT", flags=[warn, fail],
                                validation_path=f, property_name="F Tower", current_balance=5e6)
    rows = _rows(v)
    assert rows[0] == PLAN_ORDER and len(rows) == 4 and all(len(r) == len(PLAN_ORDER) for r in rows)
    m, fl = dict(zip(PLAN_ORDER, rows[2])), dict(zip(PLAN_ORDER, rows[3]))
    assert (m["loan_id"], m["as_of"], m["status"], m["n_fail"], m["n_warn"]) == ("loan_m", "2026-09-30", "NEEDS_MAPPING", "1", "0")
    assert all(m[c] == "" for c in PLAN_ORDER
               if c not in ("loan_id", "as_of", "status", "n_fail", "n_warn", "ai_extracted_inputs", "overrides_applied"))
    assert (fl["status"], fl["n_fail"], fl["n_warn"], fl["property_name"]) == ("FAILED_INPUT", "1", "1", "F Tower")
    assert float(fl["current_balance"]) == 5e6 and fl["value_reconciled"] == "" and fl["ltv"] == ""
    vrows = _rows(f)
    assert vrows[0] == list(VALIDATION_CSV_COLUMNS)
    assert [r[:4] for r in vrows[1:]] == [["loan_m", "V-IN-03", "fail", "No approved mapping for rent_roll.xlsx"],
                                         ["loan_f", "V-IN-07", "warn", "T-12 stale"],
                                         ["loan_f", "V-IN-01", "fail", "No operations source"]]
    assert vrows[3][7] == "t12.pdf"


def test_failed_row_guards():
    with pytest.raises(ValueError):
        portfolio_csv.failed_row("loan_ok", "OK")
    with pytest.raises(ValueError):  # a bare message needs a rule code unless the status implies one (NEEDS_MAPPING)
        portfolio_csv.failed_flags("loan_f", "FAILED_INPUT", message="bad file")
    (flag,) = portfolio_csv.failed_flags("loan_f", "FAILED_INPUT", message="bad file", rule_code="V-IN-02")
    assert flag.loan_id == "loan_f" and flag.rule_code == "V-IN-02" and flag.severity.value == "fail"
    assert portfolio_csv.failed_row("loan_e", "FAILED_ENGINE").status is LoanStatus.FAILED_ENGINE


# ---------------------------------------------------------------- spreadsheet formula guard (S5)


def test_formula_text_cells_are_neutralised_and_numbers_untouched(tmp_path):
    """Text starting with = + - @ tab or CR gets a leading apostrophe; numbers (incl. negative) stay numeric."""
    evil = '=HYPERLINK("http://x.example","click")'
    rows = [
        portfolio_csv.failed_row("loan_a", "FAILED_INPUT", property_name=evil, current_balance=-5.5),
        portfolio_csv.failed_row("loan_b", "FAILED_INPUT", property_name="@SUM(A1:A2)", cbsa_code="-12"),
        portfolio_csv.failed_row("loan_c", "FAILED_INPUT", property_name="+1+1", property_type="\tcmd"),
        portfolio_csv.failed_row("loan_d", "FAILED_INPUT", property_name="-Riverside Plaza"),
        portfolio_csv.failed_row("loan_e", "FAILED_INPUT", property_name="Plain Name"),
    ]
    path = portfolio_csv.write(rows, tmp_path / "valuations.csv")
    raw = _rows(path)
    cols = {c: i for i, c in enumerate(raw[0])}
    body = raw[1:]
    assert body[0][cols["property_name"]] == "'" + evil
    assert body[1][cols["property_name"]] == "'@SUM(A1:A2)"
    assert body[1][cols["cbsa_code"]] == "-12"  # numeric-looking text is not a formula: left alone
    assert body[2][cols["property_name"]] == "'+1+1"
    assert body[2][cols["property_type"]] == "'\tcmd"
    assert body[3][cols["property_name"]] == "'-Riverside Plaza"
    assert body[4][cols["property_name"]] == "Plain Name"
    assert body[0][cols["current_balance"]] == "-5.5"  # a float is never guarded
    assert not any(c.startswith("=") for r in body for c in r)


def test_guard_round_trips_through_read(tmp_path):
    names = ["=SUM(A1)", "-Riverside Plaza", "@handle", "plain", "'quoted"]
    rows = [portfolio_csv.failed_row(f"loan_{i}", "FAILED_INPUT", property_name=n) for i, n in enumerate(names)]
    path = portfolio_csv.write(rows, tmp_path / "valuations.csv")
    assert [r["property_name"] for r in portfolio_csv.read(path)] == names


def test_fmt_cell_guard_rules():
    assert portfolio_csv.fmt_cell("=1+1") == "'=1+1"
    assert portfolio_csv.fmt_cell("-3") == "-3"
    assert portfolio_csv.fmt_cell(-3) == "-3"
    assert portfolio_csv.fmt_cell(-0.05) == "-0.05"
    assert portfolio_csv.fmt_cell(None) == ""
