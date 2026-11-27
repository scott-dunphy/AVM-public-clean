"""Loan terms and schedule in the store (migration 13): recorded per (loan, batch), replaced on a rerun, read back
newest first; a carried loan (no debt in the run) keeps its rows.  Temp database only."""

from __future__ import annotations

from avm.monitor.detail import loan as loan_detail
from avm.store.loan_records import read_loan, record_loan
from avm.store.migrations import MIGRATIONS


def _rows(n: int) -> list[dict]:
    return [{"k": k, "due": f"2027-{k:02d}-01", "accrual_start": f"2026-{k:02d}-01", "accrual_end": f"2027-{k:02d}-01",
             "days": 30, "rate": 0.06, "begin": 1000.0 - k, "interest": 5.0, "principal": 1.0, "balloon": 0.0,
             "payment": 6.0, "end": 999.0 - k} for k in range(1, n + 1)]


def test_migration_13_creates_the_two_tables(db):
    assert MIGRATIONS[-1].version == 18  # migration 18 (final transaction memo kind) follows migration 17 (loan input versions), which follows migration 16 (folder batch leasing terms and MLA mode)
    with db.read() as con:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert {"loan_terms", "loan_schedule"} <= names


def test_a_rerun_replaces_the_batch_and_keeps_other_batches(db):
    kw = dict(debt_status="ok", loan_input_hash="h", terms={"note_rate": {"value": 0.06}}, payment=6.0, balloon=0.0,
              maturity="2027-12-01", reviewed_by=None, reviewed_at=None)
    record_loan(db, "office_001", "2026Q3", schedule=_rows(3), **kw)
    record_loan(db, "office_001", "2026Q4", schedule=_rows(2), **kw)
    record_loan(db, "office_001", "2026Q3", schedule=_rows(5), **kw)  # the rerun replaces only 2026Q3
    got = read_loan(db, "office_001")
    by = {g["batch"]: g for g in got}
    assert set(by) == {"2026Q3", "2026Q4"}
    assert len(by["2026Q3"]["schedule"]) == 5 and len(by["2026Q4"]["schedule"]) == 2
    assert by["2026Q3"]["terms"]["note_rate"]["value"] == 0.06


def test_a_loan_with_no_schedule_records_its_status_only(db):
    record_loan(db, "office_002", "2026Q3", debt_status="incomplete", loan_input_hash=None, terms=None, payment=None,
                balloon=None, maturity=None, reviewed_by=None, reviewed_at=None, schedule=[])
    (g,) = read_loan(db, "office_002")
    assert g["debt_status"] == "incomplete" and g["schedule"] == [] and g["terms"] == {}


def test_monitor_detail_returns_the_batches(db):
    record_loan(db, "office_003", "2026Q3", debt_status="ok", loan_input_hash="h", terms={}, payment=None, balloon=0.0,
                maturity="2030-01-01", reviewed_by="Reviewer", reviewed_at="2026-11-25", schedule=_rows(1))
    d = loan_detail(db, "office_003")
    assert d["loan_id"] == "office_003" and d["batches"][0]["reviewed_by"] == "Reviewer"
    assert d["batches"][0]["schedule"][0]["k"] == 1
