"""The appraisal leasing settings through the web (2026-11-26): a folder batch saved with them persists and reads back,
its runs use them, and a single run honours them.  Mirrors ``market_rent_from_appraisal``.  Fake AI backend only; no
network, no model."""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path
from types import SimpleNamespace

import pytest

from avm.contracts import Config
from avm.contracts.config import MlaSettings

from tests.cli.test_batch_mla_crosscheck import _mla
from tests.ingest.collateral_fakes import fake_factory, office_backend, write_office_docs

_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_mla_wiring",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)

SETTINGS = {"as_of": "2025-12-31", "frequency": "annual", "hold_years": 10, "discount_timing": "end",
            "ncreif_vintage": "2026Q3", "recovery_mode": "modeled"}
LABEL = "2026Q3"
STATIC = Path(__file__).resolve().parents[2] / "avm" / "web" / "static"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in an MLA wiring test")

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


def _db(app, root):
    from avm.store import Database

    return app.state.db if hasattr(app.state, "db") else Database(root / "app.sqlite")


def test_folder_batch_save_persists_and_reads_back_both_settings(setup):
    from avm.web.folder_batch import FolderBatchRepo

    c, app, root, folder = setup
    body = {**SETTINGS, "folder": str(folder), "leasing_terms_from_appraisal": True, "mla_mode": "average"}
    r = c.post("/api/folder-batches/pf-mla", json=body)
    assert r.status_code == 200, r.text
    m = FolderBatchRepo(_db(app, root)).settings("pf-mla").manifest("pf-mla")
    assert m.leasing_terms_from_appraisal is True and m.mla_mode == "average"
    listed = next(b for b in c.get("/api/folder-batches").json()["batches"] if b["label"] == "pf-mla")
    assert listed["leasing_terms_from_appraisal"] is True and listed["mla_mode"] == "average"
    # left out: the saved values stay; null: the Config default
    c.post("/api/folder-batches/pf-mla", json={**SETTINGS, "folder": str(folder)})
    m = FolderBatchRepo(_db(app, root)).settings("pf-mla").manifest("pf-mla")
    assert m.leasing_terms_from_appraisal is True and m.mla_mode == "average"
    c.post("/api/folder-batches/pf-mla", json={**body, "leasing_terms_from_appraisal": None, "mla_mode": None})
    m = FolderBatchRepo(_db(app, root)).settings("pf-mla").manifest("pf-mla")
    assert m.leasing_terms_from_appraisal is None and m.mla_mode is None
    # bad values are refused
    assert c.post("/api/folder-batches/pf-mla", json={**body, "mla_mode": "both"}).status_code == 400
    assert c.post("/api/folder-batches/pf-mla", json={**body, "leasing_terms_from_appraisal": "yes"}).status_code == 400


def test_the_folder_batch_list_sends_the_toggles_as_true_false_or_null(setup):
    # regression (review 2026-11-26): the raw SQLite INTEGER 1/0 reached folder_batch.js, which read it as unset
    from avm.web.folder_batch import FolderBatchRepo

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf-off", json={**SETTINGS, "folder": str(folder), "market_rent_from_appraisal": False,
                                               "leasing_terms_from_appraisal": None})
    c.post("/api/folder-batches/pf-on", json={**SETTINGS, "folder": str(folder), "market_rent_from_appraisal": True,
                                              "leasing_terms_from_appraisal": False})
    by = {b["label"]: b for b in c.get("/api/folder-batches").json()["batches"]}
    assert by["pf-off"]["market_rent_from_appraisal"] is False and by["pf-off"]["leasing_terms_from_appraisal"] is None
    assert by["pf-on"]["market_rent_from_appraisal"] is True and by["pf-on"]["leasing_terms_from_appraisal"] is False
    # a re-save that sends the listed values back keeps them (the JS sends what it read)
    c.post("/api/folder-batches/pf-on", json={**SETTINGS, "folder": str(folder),
                                              "market_rent_from_appraisal": by["pf-on"]["market_rent_from_appraisal"],
                                              "leasing_terms_from_appraisal": by["pf-on"]["leasing_terms_from_appraisal"]})
    m = FolderBatchRepo(_db(app, root)).settings("pf-on").manifest("pf-on")
    assert m.market_rent_from_appraisal is True and m.leasing_terms_from_appraisal is False


def test_a_folder_batch_run_uses_the_saved_settings(setup):
    from avm.cli.batch import leasing_terms_on, mla_mode_of
    from avm.web.folder_batch import batch_source

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf-run", json={**SETTINGS, "folder": str(folder),
                                              "leasing_terms_from_appraisal": False, "mla_mode": "by_suite"})
    src = batch_source(_db(app, root), root, "pf-run")
    assert src.manifest.leasing_terms_from_appraisal is False and src.manifest.mla_mode == "by_suite"

    # what a run of that batch sees: its manifest over a Config that says the other way
    cfg = Config().model_copy(update={"mla": MlaSettings(leasing_terms_from_appraisal=True, mla_mode="average")})
    env = SimpleNamespace(manifest=src.manifest, cfg=cfg)
    assert leasing_terms_on(env) is False  # the batch's False beats the Config's True
    assert mla_mode_of(env) == "by_suite"  # the batch's mode beats the Config's average


def test_a_single_run_honours_the_toggles(tmp_path):
    from avm.cli.batch import value_one

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    _mla(root)
    o, _rev = value_one(root, LABEL, "office_001", leasing_terms_from_appraisal=True, mla_mode="average")
    assert o.mla_mode_crosscheck is not None and o.mla_mode_crosscheck["main_mode"] == "average"
    o2, _ = value_one(root, LABEL, "office_001", leasing_terms_from_appraisal=False)
    assert o2.mla_mode_crosscheck is None  # the run's False: no leasing profiles, no cross-check


def test_the_single_run_refuses_bad_values(setup):
    c, app, root, folder = setup
    c.post("/api/folder-batches/pf-s", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/runs/single", json={"loan_id": "office_001", "batch": "pf-s",
                                            "mla_mode": "bogus"}).status_code == 400
    assert c.post("/api/runs/single", json={"loan_id": "office_001", "batch": "pf-s",
                                            "leasing_terms_from_appraisal": "yes"}).status_code == 400


def test_folder_batch_js_reads_a_stored_1_or_0_as_true_or_false():
    # regression (review 2026-11-26): folder_batch.js saw a raw SQLite INTEGER 1/0 as unset. The asFlag line of the
    # real file is evaluated in node.
    import json
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node not installed")
    js = (STATIC / "folder_batch.js").read_text(encoding="utf-8")
    line = next(ln.strip() for ln in js.splitlines() if ln.strip().startswith("const asFlag"))
    script = f"{line}\nconsole.log(JSON.stringify([1, 0, true, false, null, 'on'].map(asFlag)));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [True, False, True, False, None, None]
