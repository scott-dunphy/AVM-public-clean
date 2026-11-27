"""Loan terms in a batch: the template attaches schedules, never changes valuations, and partial reruns refuse
exactly the loans whose terms changed (plan 5.3, 1, 6.2 'tests/cli/test_batch.py')."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import openpyxl
import pytest

from avm.cli.batch import BatchError, run_batch
from avm.ingest import loan_template as lt
from tests.cli.conftest import LABEL, make_root

TERMS = {
    "office_001": {"lender": "Golden Lender", "original_balance": 7_500_000, "current_balance": 6_900_000,
                   "balance_date": "2026-09-30", "funding_date": "2024-09-15", "first_payment_date": "2024-10-15",
                   "maturity_date": "2034-09-15", "rate_type": "fixed", "note_rate": 0.0575,
                   "day_count": "thirty_360", "amort_type": "level_payment", "amort_months": 360,
                   "payment_sizing": "thirty_360", "recourse": "non_recourse"},
    "multifamily_001": {"lender": "Golden Lender", "original_balance": 15_000_000, "current_balance": 14_000_000,
                        "balance_date": "2026-09-30", "funding_date": "2024-11-20",
                        "first_payment_date": "2024-12-20", "maturity_date": "2034-11-20", "rate_type": "fixed",
                        "note_rate": 0.0525, "day_count": "actual_360", "amort_type": "interest_only",
                        "recourse": "non_recourse"},
}


def _template(root: Path, rows: dict[str, dict], *, sheet_rows: dict | None = None) -> None:
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    ws = wb["Loans"]
    codes = {str(c.value): c.column for c in ws[1] if c.value}
    for i, (lid, vals) in enumerate(rows.items()):
        ws.cell(3 + i, codes["loan_id"], lid)
        for code, value in vals.items():
            ws.cell(3 + i, codes[code], value)
    buf = io.BytesIO()
    wb.save(buf)
    (root / "batches" / LABEL / "loan_terms.xlsx").write_bytes(buf.getvalue())


def _csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _out(root: Path) -> Path:
    return root / "batches" / LABEL / "output"


@pytest.fixture
def clock():
    from tests.cli.conftest import FIXED_RUN_AT

    return lambda: FIXED_RUN_AT


@pytest.fixture
def plain(tmp_path, clock):
    root = make_root(tmp_path / "plain")
    run_batch(root, LABEL, clock=clock)
    return root


def test_no_template_leaves_every_output_as_before(plain, tmp_path, clock):
    out = _out(plain)
    assert not (out / "loan_schedules.csv").exists()
    rows = _csv_rows(out / "valuations.csv")
    assert all(r["debt_status"] == "" for r in rows)
    assert all(not (out / "bridge" / f"{r['loan_id']}.json").read_text().count('"debt"') for r in rows)


def test_template_for_two_loans_attaches_schedules_and_keeps_every_valuation(plain, tmp_path, clock):
    root = make_root(tmp_path / "with")
    _template(root, TERMS)
    run_batch(root, LABEL, clock=clock)
    base = {r["loan_id"]: r for r in _csv_rows(_out(plain) / "valuations.csv")}
    got = {r["loan_id"]: r for r in _csv_rows(_out(root) / "valuations.csv")}
    for lid in base:
        for col in ("status", "value_reconciled", "value_cap", "value_dcf", "input_hash", "n_fail", "n_warn"):
            assert got[lid][col] == base[lid][col], (lid, col)
    assert got["office_001"]["debt_status"] in {"ok", "ok_with_warnings"}
    assert got["multifamily_001"]["debt_status"] in {"ok", "ok_with_warnings"}
    assert got["mall_001"]["debt_status"] == "no_terms"
    assert got["office_001"]["loan_rate"] == "0.0575" and got["office_001"]["loan_input_hash"]
    sched = _csv_rows(_out(root) / "loan_schedules.csv")
    assert {r["loan_id"] for r in sched} == {"office_001", "multifamily_001"}
    first = next(r for r in sched if r["loan_id"] == "office_001" and r["k"] == "1")
    assert first["due_date"] == "2026-10-15" and float(first["interest"]) == pytest.approx(6_900_000 * 0.0575 / 12, rel=1e-6)
    # a V-LN flag never changes the valuation status
    mf = json.loads((_out(root) / "bridge" / "multifamily_001.json").read_text())
    assert mf["meta"]["status"] == json.loads((_out(plain) / "bridge" / "multifamily_001.json").read_text())["meta"]["status"]


def test_template_errors_mark_the_loan_incomplete_and_leave_the_valuation(plain, tmp_path, clock):
    root = make_root(tmp_path / "errs")
    bad = dict(TERMS, office_001=dict(TERMS["office_001"], note_rate=5.75))
    _template(root, bad)
    run_batch(root, LABEL, clock=clock)
    rows = {r["loan_id"]: r for r in _csv_rows(_out(root) / "valuations.csv")}
    base = {r["loan_id"]: r for r in _csv_rows(_out(plain) / "valuations.csv")}
    assert rows["office_001"]["debt_status"] == "incomplete"
    assert rows["office_001"]["status"] == base["office_001"]["status"]
    assert rows["office_001"]["value_reconciled"] == base["office_001"]["value_reconciled"]
    flags = _csv_rows(_out(root) / "validation.csv")
    assert any(f["loan_id"] == "office_001" and f["rule_code"] == "V-LN-15" for f in flags)


def test_partial_rerun_refuses_only_the_loan_whose_terms_changed(tmp_path, clock):
    root = make_root(tmp_path / "partial")
    _template(root, TERMS)
    run_batch(root, LABEL, clock=clock)
    changed = dict(TERMS, multifamily_001=dict(TERMS["multifamily_001"], note_rate=0.0550))
    _template(root, changed)
    with pytest.raises(BatchError) as e:
        run_batch(root, LABEL, loans=["office_001"], clock=clock)
    msg = str(e.value)
    assert "multifamily_001" in msg and "office_001" not in msg.split("changed")[0]


def test_partial_rerun_keeps_unchanged_schedules_byte_for_byte(tmp_path, clock):
    root = make_root(tmp_path / "keep")
    _template(root, TERMS)
    run_batch(root, LABEL, clock=clock)
    before = (_out(root) / "loan_schedules.csv").read_text()
    run_batch(root, LABEL, loans=["office_001"], clock=clock)
    after = (_out(root) / "loan_schedules.csv").read_text()
    kept_before = [ln for ln in before.splitlines() if ln.startswith("multifamily_001,")]
    kept_after = [ln for ln in after.splitlines() if ln.startswith("multifamily_001,")]
    assert kept_before and kept_before == kept_after


def test_schedule_failure_does_not_fail_the_valuation(plain, tmp_path, clock, monkeypatch):
    root = make_root(tmp_path / "boom")
    _template(root, TERMS)
    from avm.cli import loan_stage

    def boom(*a, **k):
        raise RuntimeError("calculator exploded")

    monkeypatch.setattr(loan_stage, "run", boom)
    run_batch(root, LABEL, clock=clock)
    rows = {r["loan_id"]: r for r in _csv_rows(_out(root) / "valuations.csv")}
    base = {r["loan_id"]: r for r in _csv_rows(_out(plain) / "valuations.csv")}
    assert rows["office_001"]["status"] == base["office_001"]["status"]
    assert rows["office_001"]["value_reconciled"] == base["office_001"]["value_reconciled"]
    errs = [json.loads(x) for x in (_out(root) / "errors.log").read_text().splitlines() if x.strip()]
    assert any(e["stage"] == "loan" and e["exception"] == "RuntimeError" for e in errs)


def test_manifest_records_the_loan_input_hashes(tmp_path, clock):
    root = make_root(tmp_path / "man")
    _template(root, TERMS)
    run_batch(root, LABEL, clock=clock)
    man = json.loads((_out(root) / "run_manifest.json").read_text())
    assert set(man["loan_input_hashes"]) == {"office_001", "multifamily_001"}
    by_id = {lo["loan_id"]: lo for lo in man["loans"]}
    assert by_id["office_001"]["loan_input_hash"] == man["loan_input_hashes"]["office_001"]
    assert "loan_input_hash" not in by_id["mall_001"]  # no terms: the additive field is left out


def test_file_level_template_error_refuses_every_loan_of_the_batch(plain, tmp_path, clock):
    root = make_root(tmp_path / "filelevel")
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    del wb["Funding"]
    _template(root, TERMS)
    buf = io.BytesIO()
    wb.save(buf)
    (root / "batches" / LABEL / "loan_terms.xlsx").write_bytes(buf.getvalue())
    run_batch(root, LABEL, clock=clock)
    rows = {r["loan_id"]: r for r in _csv_rows(_out(root) / "valuations.csv")}
    assert rows["office_001"]["debt_status"] == "incomplete" and rows["multifamily_001"]["debt_status"] == "incomplete"
    flags = _csv_rows(_out(root) / "validation.csv")
    assert any(f["rule_code"] == "V-LN-15" and "Funding" in f["message"] for f in flags)
