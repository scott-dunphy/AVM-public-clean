"""Document history (2026-11-22): every rent roll is read once and kept; the valuation uses the latest on or before
the as-of date; tenants (leased types only), rent-roll snapshots, statement periods and appraisal figures go to the
app store (``avm.store.history``).  Fake AI backend only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import openpyxl
import pytest

from avm.store.db import Database
from avm.store.history import record_history
from tests.ingest.collateral_fakes import write_office_docs
from tests.ingest.test_collateral import AS_OF, LOAN, office_backend, run_prepare  # noqa: F401 - fixtures below
from tests.ingest.test_collateral import _no_network, root  # noqa: F401


def write_roll(path: Path, rows: list[tuple]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Synthetic rent roll (invented)"])
    ws.append([])
    ws.append(["Suite", "Tenant", "Area (SF)", "Rent ($/SF/yr)", "Annual Rent ($)", "Lease Start", "Lease Expiry",
               "Recovery Type"])
    for r in rows:
        ws.append(list(r))
    ws.append([None, "Total", sum(r[2] for r in rows), None, sum(r[4] for r in rows)])
    wb.save(path)


@pytest.fixture
def three_rolls(root):
    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    (cdir / "fake_rent_roll.xlsx").rename(cdir / "fake_rent_roll_asof_2025-12-31.xlsx")
    write_roll(cdir / "fake_rent_roll_asof_2024-12-31.xlsx",
               [("OL-8", "Oldco Gamma LP", 6000, 22, 132000, "2020-01-01", "2026-12-31", "Net")])
    write_roll(cdir / "fake_rent_roll_asof_2026-06-30.xlsx",
               [("NW-9", "Newco Delta Ltd", 7000, 30, 210000, "2026-03-01", "2033-02-28", "Net")])
    return root


def test_latest_roll_on_or_before_as_of_feeds_the_valuation(three_rolls):
    res = run_prepare(three_rolls, office_backend())
    csv = (three_rolls / "batches" / "prep_test" / "rent_roll" / f"{LOAN}.csv").read_text()
    assert "Fakeco Alpha" in csv and "Oldco" not in csv and "Newco" not in csv
    assert "DOC-DUPLICATE" not in [w["code"] for w in res.report["warnings"]]


def test_every_roll_is_kept_with_its_tenants(three_rolls):
    res = run_prepare(three_rolls, office_backend())
    rolls = {r["snapshot"]["as_of_date"]: r for r in res.history["rent_rolls"]}
    assert set(rolls) == {"2024-12-31", "2025-12-31", "2026-06-30"}
    assert [t["tenant_name"] for t in rolls["2024-12-31"]["tenants"]] == ["Oldco Gamma LP"]
    assert rolls["2026-06-30"]["tenants"][0]["rent_annual"] == 210000
    assert rolls["2026-06-30"]["tenants"][0]["lease_exp"] == "2033-02-28"


def test_rolls_are_read_once(three_rolls):
    backend = office_backend()
    run_prepare(three_rolls, backend)
    assert sum(r["task"] == "extract_rent_roll" for r in backend.requests) == 3
    n = len(backend.requests)
    run_prepare(three_rolls, backend)
    assert len(backend.requests) == n  # the second prepare reuses every stored read


def test_history_is_recorded_and_replaced(three_rolls, tmp_path):
    res = run_prepare(three_rolls, office_backend())
    db = Database(tmp_path / "h" / "app.sqlite")
    n = record_history(db, LOAN, res.history)
    assert n["rent_roll_snapshots"] == 3 and n["rent_roll_tenants"] >= 4
    assert n["appraisal_facts"] == 1 and res.history["appraisal"]["file_name"]
    record_history(db, LOAN, res.history)  # recording again replaces, never duplicates
    con = sqlite3.connect(db.path)
    assert con.execute("SELECT count(*) FROM rent_roll_snapshots").fetchone()[0] == 3
    names = {r[0] for r in con.execute("SELECT tenant_name FROM rent_roll_tenants WHERE status = 'occupied'")}
    assert {"Oldco Gamma LP", "Newco Delta Ltd", "Fakeco Alpha LLC"} <= names
    occ = con.execute("SELECT as_of_date, occupancy FROM rent_roll_snapshots ORDER BY as_of_date").fetchall()
    assert [d for d, _ in occ] == ["2024-12-31", "2025-12-31", "2026-06-30"]
    assert con.execute("SELECT count(*) FROM statement_periods").fetchone()[0] == n["statement_periods"]


def test_statement_periods_carry_noi(root):
    write_office_docs(root / "collateral" / LOAN)
    res = run_prepare(root, office_backend())
    periods = res.history["statement_periods"]
    assert periods, "the fixture statement has a dated column"
    p = periods[0]
    assert p["months"] == 12 and p["noi"] == pytest.approx(p["egi"] - p["opex"], abs=1.0)
    assert any(ln["line_code"] == "base_rent" for ln in p["lines"])


def test_no_tenants_for_apartments():
    from avm.contracts.prepare import RentRollEntry
    from avm.ingest.collateral import roll_history

    rows = [RentRollEntry(row_no=1, status="occupied", suite_id="1BR", unit_type="1BR", unit_count=10, occupied_units=9,
                          rent_monthly=1500)]
    h = roll_history("mf.xlsx", "a" * 64, "2026-09-30", rows, nra_sf=None, unit_mode=True)
    assert h["tenants"] == []
    assert h["snapshot"]["unit_count"] == 10 and h["snapshot"]["occupancy"] == pytest.approx(0.9)


def test_duplicate_uploads_and_row_numbers_are_recorded_once(tmp_path):
    """The same file uploaded twice (one sha256) and a read whose row numbers repeat never break the primary keys
    (2026-11-22, code review)."""
    snap = {"file_sha256": "b" * 64, "file_name": "rr.xlsx", "as_of_date": "2026-09-30", "row_count": 2}
    tenants = [{"row_no": 1, "suite_id": "100", "tenant_name": "A", "status": "occupied"},
               {"row_no": 1, "suite_id": "200", "tenant_name": "B", "status": "occupied"}]
    period = {"file_sha256": "c" * 64, "file_name": "t12.xlsx", "col": 0, "label": "T12", "period_start": "2025-10-01", "period_end": "2026-09-30",
              "months": 12, "basis": "actual", "egi": 1.0, "opex": 0.0, "noi": 1.0,
              "lines": [{"line_code": "base_rent", "line_label": "Rent", "section": "revenue", "amount": 1.0}]}
    history = {"rent_rolls": [{"snapshot": snap, "tenants": tenants}, {"snapshot": dict(snap, file_name="copy.xlsx"),
                                                                       "tenants": tenants}],
               "statement_periods": [period, dict(period)]}
    n = record_history(Database(tmp_path / "app.sqlite"), LOAN, history)
    assert n["rent_roll_snapshots"] == 1 and n["rent_roll_tenants"] == 2 and n["statement_periods"] == 1


def test_a_history_failure_is_a_warning(three_rolls, monkeypatch):
    import json

    import avm.store.history as h
    from avm.cli.offline import prepare_loan_inputs

    def boom(*a, **k):
        raise sqlite3.IntegrityError("UNIQUE constraint failed")

    monkeypatch.setattr(h, "record_history", boom)
    from tests.ingest.test_collateral import fake_factory

    monkeypatch.delenv("AVM_DB_PATH", raising=False)
    res = prepare_loan_inputs(three_rolls, "prep_test", LOAN, as_of=AS_OF, today=__import__("datetime").date(2026, 1, 15),
                              provider_factory=fake_factory(three_rolls, office_backend()))
    codes = [w["code"] for w in res.report["warnings"]]
    assert "HISTORY-NOT-RECORDED" in codes
    saved = json.loads((three_rolls / res.report_path).read_text())
    assert "HISTORY-NOT-RECORDED" in [w["code"] for w in saved["warnings"]]
