"""Store gaps closed by WP9: admin library edits reach valuations, and run links are pinned to their files.

GAP 1: the batch reads the assumption library from ``AssumptionRepo`` at a
pinned revision and records it in ``run_manifest.json`` and the registry.
GAP 2: every output file a run wrote is recorded with its sha256; a link on
an older run reports "file changed since run" once a later run replaced it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from avm.cli.batch import run_batch
from avm.reporting import json_out
from avm.store import AssumptionRepo, Database, LocalFolder, RegistryRepo, load_catalog
from avm.store.registry import FILE_CHANGED_MESSAGE
from avm.store.sync import sync_batch
from tests.cli.conftest import GOLDENS, LABEL, make_root

T1 = datetime(2026, 11, 19, 9, 0, tzinfo=UTC)
T2 = datetime(2026, 11, 19, 10, 0, tzinfo=UTC)
T3 = datetime(2026, 11, 19, 11, 0, tzinfo=UTC)


@pytest.fixture
def root(tmp_path) -> Path:
    return make_root(tmp_path)


@pytest.fixture
def db(root) -> Database:
    return Database(root / "app.sqlite")


def _office_doc(root: Path) -> dict:
    d = json_out.read_document(root / "batches" / LABEL / "output" / "bridge" / "office_001.json")
    d["meta"].pop("run_at", None)
    return d


def _manifest(root: Path) -> dict:
    return json.loads((root / "batches" / LABEL / "output" / "run_manifest.json").read_text())


def _winning_cell(repo: AssumptionRepo, doc: dict, field: str, revision: int) -> dict:
    """Library cell that resolved ``field`` for the loan (from the value's provenance locator ``... row n``)."""
    loc = doc["inputs"]["assumptions"][field]["prov"]["locator"]
    n = int(loc.rsplit("row", 1)[1])
    return repo.grid(revision=revision)[n - 2]


def test_store_edit_changes_valuation_and_old_revision_reproduces(root, db):
    rep1 = run_batch(root, LABEL, db=db, clock=lambda: T1)
    assert rep1.library_seeded and rep1.library_revision == 1
    doc1 = _office_doc(root)
    value1 = doc1["reconciliation"]["value"]

    repo = AssumptionRepo(db, load_catalog(LocalFolder(root)))
    cell = _winning_cell(repo, doc1, "discount_rate", 1)
    assert cell["field"] == "discount_rate" and cell["low"] < 0.085 < cell["high"]
    edit = repo.edit(cell["cell_id"], {"base": 0.085}, editor="analyst", reason="synthetic edit for the batch test")
    assert edit["revision"] == 2

    rep2 = run_batch(root, LABEL, db=db, clock=lambda: T2)
    assert not rep2.library_seeded and rep2.library_revision == 2
    doc2 = _office_doc(root)
    assert doc2["inputs"]["assumptions"]["discount_rate"]["value"] == 0.085
    assert doc2["reconciliation"]["value"] != value1
    assert _manifest(root)["reference_vintages"]["assumptions_revision"] == "2"

    rep3 = run_batch(root, LABEL, db=db, library_revision=1, clock=lambda: T3)
    assert rep3.library_revision == 1
    doc3 = _office_doc(root)
    assert doc3 == doc1  # same values, same input hash, same everything but run_at
    assert _manifest(root)["reference_vintages"]["assumptions_revision"] == "1"

    reg = RegistryRepo(db)
    runs = {r["id"]: r for r in reg.runs(LABEL)}
    assert [runs[i]["library_revision"] for i in (rep1.run_id, rep2.run_id, rep3.run_id)] == [1, 2, 1]
    assert {r["library_revision_source"] for r in runs.values()} == {"manifest"}


def test_csv_edit_does_not_reach_a_seeded_store(root, db):
    """After the first run seeds the store, assumptions.csv is no longer read by batches."""
    run_batch(root, LABEL, db=db, clock=lambda: T1)  # a first run is a full run (a partial run needs an output to keep)
    v1 = _office_doc(root)["reconciliation"]["value"]
    csv_path = root / "reference" / "assumptions" / "assumptions.csv"
    text = csv_path.read_text()
    csv_path.write_text(text.replace("office,,,,,,discount_rate,,0.075,0.08,0.09", "office,,,,,,discount_rate,,0.075,0.086,0.09"))
    rep = run_batch(root, LABEL, db=db, loans=["office_001"], clock=lambda: T2)
    assert rep.library_revision == 1
    assert _office_doc(root)["reconciliation"]["value"] == v1


def test_run_files_recorded_with_sha256(root, db):
    rep = run_batch(root, LABEL, db=db, clock=lambda: T1)
    reg = RegistryRepo(db)
    files = reg.run_files(rep.run_id)
    out = root / "batches" / LABEL / "output"
    on_disk = sorted(p.relative_to(root).as_posix() for p in out.rglob("*") if p.is_file())
    assert [f["path"] for f in files] == on_disk
    for f in files:
        assert f["sha256"] == hashlib.sha256((root / f["path"]).read_bytes()).hexdigest()
        assert f["size"] == (root / f["path"]).stat().st_size
    kinds = {f["kind"] for f in files}
    assert {"workbook", "valuation_json", "valuations_csv", "validation_csv", "run_manifest", "errors_log"} <= kinds
    wbs = reg.run_files(rep.run_id, kind="workbook")
    assert sorted(f["loan_id"] for f in wbs) == sorted(GOLDENS)
    assert reg.run(rep.run_id)["library_revision"] == 1
    store = LocalFolder(root)
    links = reg.loan_files(rep.run_id, "office_001", store)
    assert links["workbook"]["path"] == f"batches/{LABEL}/output/bridge/office_001.xlsx"
    assert links["workbook"]["state"] == "ok" and links["workbook"]["message"] is None
    # a later sync of the same output registers nothing new (same run key)
    res = sync_batch(db, store, LABEL)
    assert res.run_id == rep.run_id and not res.created


def test_old_run_link_reports_file_changed(root, db):
    rep1 = run_batch(root, LABEL, db=db, clock=lambda: T1)
    repo = AssumptionRepo(db, load_catalog(LocalFolder(root)))
    cell = _winning_cell(repo, _office_doc(root), "discount_rate", 1)
    repo.edit(cell["cell_id"], {"base": 0.085}, editor="analyst", reason="move the office value")
    rep2 = run_batch(root, LABEL, db=db, clock=lambda: T2)
    reg, store = RegistryRepo(db), LocalFolder(root)
    old = reg.loan_files(rep1.run_id, "office_001", store)
    new = reg.loan_files(rep2.run_id, "office_001", store)
    assert old["workbook"]["path"] == new["workbook"]["path"]
    assert old["workbook"]["sha256"] != new["workbook"]["sha256"]
    assert old["workbook"]["state"] == "changed" and old["workbook"]["message"] == FILE_CHANGED_MESSAGE
    assert old["workbook"]["current_sha256"] == new["workbook"]["sha256"]
    assert new["workbook"]["state"] == "ok"
    # a removed file is reported as missing, not served
    (root / new["json"]["path"]).unlink()
    assert reg.loan_files(rep2.run_id, "office_001", store)["json"]["state"] == "missing"


def test_runs_registered_by_sync_have_no_file_record(db, fake, tmp_path):
    """Runs indexed from files only (no batch runner) have an empty ``run_files``: the web keeps its fallback."""
    root = fake.make_data_root(tmp_path / "data")
    res = sync_batch(db, LocalFolder(root), fake.BATCH)
    assert res.created and RegistryRepo(db).run_files(res.run_id) == []
