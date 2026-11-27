"""Loan packages record their history in the app store (2026-11-26): the loan page's tabs (statements, rent rolls,
the overview's rent schedule) read it.  Fake AI backend only; no network."""

from __future__ import annotations

import csv
import json

import yaml

from avm.ingest.package import PACKAGE_FORMAT
from tests.ingest.test_package import GOLDEN, _package
from tests.web.test_folder_batch import EXAMPLE_PACKAGE, SETTINGS, _approve, _wait, setup  # noqa: F401  (fixture)


def _minimal(loan: str = "min_1") -> dict:
    """The smallest valid package: one rent roll row and one operations row."""
    prop = {**yaml.safe_load((GOLDEN / "property.yaml").read_text()), "loan_id": loan}
    rows = lambda name: [{k: v for k, v in r.items() if v != ""} for r in csv.DictReader((GOLDEN / name).open())][:1]  # noqa: E731
    return {"format": PACKAGE_FORMAT, "loan_id": loan, "as_of": "2026-09-30",
            "property": json.loads(json.dumps(prop, default=str)), "rent_roll": rows("rent_roll.csv"),
            "operations": rows("operations.csv")}


def test_package_upload_records_the_history_the_tabs_read(client):
    r = client.post("/api/loans/office_001/package", json=_package())
    assert r.status_code == 201, r.text
    st = client.get("/api/monitor/loans/office_001/statements").json()
    assert st["files"] and st["files"][0]["lines"], st
    rr = client.get("/api/monitor/loans/office_001/rent-rolls").json()
    assert rr["rolls"] and rr["rolls"][0]["tenants"], rr
    one = client.get("/api/monitor/loans/office_001").json()
    assert one["trailing_12"] and one["rent_rolls"] and one["appraisal"], sorted(one)
    assert one["rent_schedule"] == []


def test_a_minimal_package_gives_empty_lists_and_no_schedule(client):
    body = _minimal()
    assert client.post("/api/loans/min_1/package", json=body).status_code == 201
    for path in ("statements", "rent-rolls"):
        assert client.get(f"/api/monitor/loans/min_1/{path}").status_code == 200
    one = client.get("/api/monitor/loans/min_1").json()
    assert one["rent_schedule"] == [] and not one.get("appraisal")
    assert client.get("/api/monitor/loans/min_1/statements").status_code == 200


def test_folder_run_json_with_the_example_package_records_statements_rolls_and_schedule(setup, tmp_path):  # noqa: F811
    c, app, root, folder = setup
    pkg = json.loads(EXAMPLE_PACKAGE.read_text())
    sid = pkg["rent_roll"][0]["suite_id"]
    pkg["rent_schedule"] = {"steps": [{"suite_id": sid, "kind": "rent", "start": "2025-01-01", "amount": 9.0,
                                       "basis": "psf_year", "status": "explicit"}]}
    d = folder / "Warehouse S28"
    d.mkdir()
    (d / "S28_package.json").write_text(json.dumps(pkg))
    c.post("/api/folder-batches/pf", json={**SETTINGS, "as_of": "2026-09-30", "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run-json", json={}).status_code == 202
    _wait(app, "pf")
    lid = "Warehouse-S28"
    st = c.get(f"/api/monitor/loans/{lid}/statements").json()
    assert st["files"] and st["files"][0]["periods"] and st["files"][0]["lines"], st
    assert st["trailing_12_ends"], st
    rr = c.get(f"/api/monitor/loans/{lid}/rent-rolls").json()
    assert rr["rolls"] and rr["rolls"][0]["tenants"], rr
    one = c.get(f"/api/monitor/loans/{lid}").json()
    assert one["rent_schedule"] and one["rent_schedule"][0]["suite_id"] == sid, one["rent_schedule"]
    rep = json.loads((root / "batches" / "pf" / "prepare" / lid / "report.json").read_text())
    assert rep["history_recorded"]["rent_roll_snapshots"] == 1


def test_a_kept_package_loan_gets_its_history_on_a_folder_retry(setup):  # noqa: F811
    """A loan valued from its package in an earlier folder run, and imported before the history was recorded, is kept by
    a retry: its history is recorded then, from the stored package, and the retry values it as before."""
    from avm.cli.offline import classify_db

    c, app, root, folder = setup
    d = folder / "Office Pkg"
    d.mkdir()
    (d / "pkg.json").write_text(json.dumps(_package()))
    c.post("/api/folder-batches/pf", json={**SETTINGS, "as_of": "2026-09-30", "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run-json", json={}).status_code == 202
    first = _wait(app, "pf")
    lid = next(p["loan_id"] for p in first["properties"] if p["folder_name"] == "Office Pkg")
    assert next(p for p in first["properties"] if p["loan_id"] == lid)["status"] == "valued", first["properties"]
    with classify_db(root).write() as con:  # as if imported before the history was recorded
        for t in ("rent_roll_snapshots", "rent_roll_tenants", "statement_periods", "statement_lines", "appraisal_facts"):
            con.execute(f"DELETE FROM {t} WHERE loan_id = ?", (lid,))
    rep_path = root / "batches" / "pf" / "prepare" / lid / "report.json"
    rep = json.loads(rep_path.read_text())
    rep.pop("history_recorded", None)
    rep_path.write_text(json.dumps(rep))
    assert c.get(f"/api/monitor/loans/{lid}/statements").json()["files"] == []

    new = folder / "Warehouse S28"  # a property the retry has to prepare (a retry with none is refused, 409)
    new.mkdir()
    (new / "S28_package.json").write_text(EXAMPLE_PACKAGE.read_text())
    assert c.post("/api/folder-batches/pf/run-json", json={"retry_failed": True}).status_code == 202
    second = _wait(app, "pf")
    assert second["state"] == "done" and second["retry"], second
    assert next(p for p in second["properties"] if p["loan_id"] == lid)["status"] == "valued"
    assert c.get(f"/api/monitor/loans/{lid}/statements").json()["files"], "history not recorded on the retry"
    assert json.loads(rep_path.read_text())["history_recorded"]["rent_roll_snapshots"] == 1
