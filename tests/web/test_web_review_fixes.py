"""Web review fixes (2026-11-25): the folder-batch save takes the body the Batches page sends; the package import and
the batch run refuse a folder batch; an assumption edit refuses a non-number base; the upload is capped at one
workbook; the monitor's lease buckets name undated leases.

Fake AI backend only (``app.state.prepare_provider_factory``); no network."""

from __future__ import annotations

import base64
import importlib.util
import json
import socket
from pathlib import Path

import pytest

from tests.ingest.collateral_fakes import fake_factory, office_backend, write_office_docs

_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_web_review",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)

SETTINGS = {"as_of": "2025-12-31", "frequency": "annual", "hold_years": 10, "discount_timing": "end",
            "ncreif_vintage": "2026Q3"}
PID = "Test-Office-Tower-A"  # the loan id a folder batch gives the first subfolder


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a web review test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def setup(tmp_path):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    folder = tmp_path / "Portfolio Q4"
    write_office_docs(folder / "Test Office Tower (A)")
    app = create_app(data_root=root)
    app.state.prepare_provider_factory = fake_factory(root, office_backend())
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c, app, root, folder


def _wait(app, label):
    job = app.state.folder_jobs[label]
    job.thread.join(timeout=120)
    return job.view()


def test_folder_batch_save_takes_the_body_folder_batch_js_sends(setup):
    """folder_batch.js sends market_rent_from_appraisal on every save (null: the Config default); it was a 422."""
    c, _app, _root, folder = setup
    body = {"folder": str(folder), "as_of": "2025-12-31", "hold_years": 10, "frequency": "annual",
            "discount_timing": "end", "ncreif_vintage": "2026Q3", "recovery_mode": "modeled",
            "market_rent_from_appraisal": None}
    r = c.post("/api/folder-batches/pf", json=body)
    assert r.status_code == 200, r.text
    for value in (True, False):
        r = c.post("/api/folder-batches/pf", json={**body, "market_rent_from_appraisal": value})
        assert r.status_code == 200, r.text
    r = c.post("/api/folder-batches/pf", json={**body, "not_a_setting": 1})
    assert r.status_code == 422 and "not_a_setting" in r.json()["detail"]


def test_package_refuses_a_folder_batch_like_prepare(setup):
    c, app, _root, folder = setup
    assert c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)}).status_code == 200
    s = c.post("/api/folder-batches/pf/scan", json={}).json()
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": s["to_read_sha256"]}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"  # the folder batch now lists PID with a prepare report

    r = c.post(f"/api/loans/{PID}/package", content=json.dumps({"loan_id": PID}).encode(),
               headers={"Content-Type": "application/json"})
    assert r.status_code == 409 and "folder batch pf" in r.json()["detail"], r.text


def test_runs_batch_refuses_a_running_folder_batch(setup):
    from avm.web.folder_batch import Job

    c, app, _root, _folder = setup
    app.state.folder_jobs["pf"] = Job("pf")  # state "running"
    r = c.post("/api/runs/batch", json={"batch": "pf", "as_of": "2025-12-31"})
    assert r.status_code == 409 and "running" in r.json()["detail"]
    del app.state.folder_jobs["pf"]


def test_assumption_edit_refuses_a_null_base(setup):
    """The page sends a non-number as null; it was dropped and the version saved without the base it showed."""
    c, _app, _root, _folder = setup
    r = c.post("/api/assumptions/1/versions", json={"editor": "Test Person", "reason": "fix", "base": None})
    assert r.status_code == 422 and "base" in r.json()["detail"]


def test_assumption_upload_is_capped_at_one_workbook(setup, monkeypatch):
    c, _app, _root, _folder = setup
    monkeypatch.setattr("avm.ingest.readers.MAX_XLSX_BYTES", 100)
    body = {"editor": "Test Person", "reason": "fix", "file_name": "t.xlsx", "dry_run": True,
            "content_base64": base64.b64encode(b"x" * 200).decode()}
    r = c.post("/api/assumptions/upload", json=body)
    assert r.status_code == 413, r.text


def test_undated_leases_are_their_own_bucket():
    from avm.monitor.metrics import lease_rollover

    rows = [{"status": "occupied", "rent_annual": 100.0, "area_sf": 1000, "lease_exp": None},
            {"status": "occupied", "rent_annual": 50.0, "area_sf": 500, "lease_exp": "2027-06-30"}]
    years = {y["year"]: y for y in lease_rollover(rows, "202611")["by_year"]}
    assert set(years) == {"no date", "2027"}
    assert years["no date"]["rent"] == 100.0 and years["no date"]["sf"] == 1000
