"""Folder batches: settings in the app, no manifest.yaml / loans.csv, collateral only (2026-11-22, user).

Fake AI backend only (``app.state.prepare_provider_factory``); no network."""

from __future__ import annotations

import importlib.util
import json
import socket
from pathlib import Path

import pytest

from avm.web.folder_batch import property_id, saved_name
from tests.ingest.collateral_fakes import fake_factory, office_backend, write_office_docs

_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_folder_batch",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)

SETTINGS = {"as_of": "2025-12-31", "frequency": "annual", "hold_years": 10, "discount_timing": "end",
            "ncreif_vintage": "2026Q3"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a folder batch test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def setup(tmp_path):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    folder = tmp_path / "Portfolio Q4"
    write_office_docs(folder / "Test Office Tower (A)")
    (folder / "Empty Building").mkdir()
    (folder / "stray.pdf").write_bytes(b"%PDF-1.4 stray")
    (folder / ".DS_Store").write_bytes(b"x")
    app = create_app(data_root=root)
    app.state.prepare_provider_factory = fake_factory(root, office_backend())
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c, app, root, folder


def test_names():
    assert property_id("Test Office Tower (A)") == "Test-Office-Tower-A"
    assert property_id("  &&  ") == "property"
    assert saved_name("2025/T12 (final).PDF") == "2025 - T12 _final_.pdf"
    assert saved_name("#1 rent roll.xlsx") == "_1 rent roll.xlsx"


def _approve(c, label):
    """The documents a fresh scan says MetIQ would read (what the page shows the person to approve)."""
    return c.post(f"/api/folder-batches/{label}/scan", json={}).json()["to_read_sha256"]


def _wait(app, label):
    job = app.state.folder_jobs[label]
    job.thread.join(timeout=120)
    return job.view()


def test_scan_approve_run_without_manifest_or_loans_csv(setup):
    c, app, root, folder = setup
    assert c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": "relative/path"}).status_code == 400
    assert c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder), "hold_years": 99}).status_code == 400
    r = c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder)})
    assert r.status_code == 200, r.text
    # a file batch's name cannot be reused
    assert c.post(f"/api/folder-batches/{cli_conf.LABEL}", json={**SETTINGS, "folder": str(folder)}).status_code == 409

    s = c.post("/api/folder-batches/pf-q4/scan", json={}).json()
    assert [p["loan_id"] for p in s["properties"]] == ["Empty-Building", "Test-Office-Tower-A"]
    assert s["loose_files"] == ["stray.pdf"]
    tower = s["properties"][1]
    assert {f["file"]: f["status"] for f in tower["files"]} == {
        "fake_appraisal_summary.pdf": "new", "fake_operating_statement.pdf": "new", "fake_rent_roll.xlsx": "new",
        "notes.txt": "new"}
    assert s["to_read"] == 4 and tower["to_read"] == 4

    assert len(s["to_read_sha256"]) == 4
    # nothing paid without approval
    r = c.post("/api/folder-batches/pf-q4/run", json={"approve_sha256": []})
    assert r.status_code == 409 and "approve" in r.json()["detail"]
    assert not (root / "collateral" / "Test-Office-Tower-A").exists()

    r = c.post("/api/folder-batches/pf-q4/run", json={"approve_sha256": _approve(c, "pf-q4")})
    assert r.status_code == 202, r.text
    j = _wait(app, "pf-q4")
    assert j["state"] == "done", j
    st = {p["loan_id"]: p["status"] for p in j["properties"]}
    assert st == {"Empty-Building": "skipped", "Test-Office-Tower-A": "valued"}
    (loan,) = j["loans"]
    assert loan["loan_id"] == "Test-Office-Tower-A" and loan["value_reconciled"]
    assert c.get(loan["workbook_url"]).status_code == 200

    b = root / "batches" / "pf-q4"
    assert not (b / "manifest.yaml").exists() and not (b / "loans.csv").exists()
    rm = json.loads((b / "output" / "run_manifest.json").read_text())
    assert rm["reference_vintages"]["source_folder"] == str(folder.resolve())
    assert rm["reference_vintages"]["hold_years"] == "10"
    # the user's folder is never written
    assert sorted(p.name for p in (folder / "Test Office Tower (A)").iterdir()) == [
        "fake_appraisal_summary.pdf", "fake_operating_statement.pdf", "fake_rent_roll.xlsx", "notes.txt"]

    # a second scan: everything saved and read before, so a run needs no approval
    s2 = c.post("/api/folder-batches/pf-q4/scan", json={}).json()
    assert s2["to_read"] == 0 and {f["status"] for f in s2["properties"][1]["files"]} == {"saved"}
    # the property is listed with its MetIQ name, and its valuation is on the monitor (no loan terms)
    names = {x["loan_id"]: x for x in c.get("/api/loans").json()["loans"]}
    assert names["Test-Office-Tower-A"]["batch"] == "pf-q4"
    v = c.get("/api/monitor/loans/Test-Office-Tower-A/valuations").json()["runs"]
    assert v and "ltv" not in v[0] and "debt_yield" not in v[0]
    # the existing batch page path values the folder batch with its app settings too
    r = c.post("/api/runs/batch", json={"batch": "pf-q4", "as_of": "2025-12-31"})
    assert r.status_code == 201, r.text
    # and one property on its own
    r = c.post("/api/runs/single", json={"batch": "pf-q4", "loan_id": "Test-Office-Tower-A", "as_of": "2025-12-31"})
    assert r.status_code == 201, r.text


def test_changed_document_is_kept_beside_the_earlier_version(setup):
    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")})
    assert _wait(app, "pf")["state"] == "done"
    (folder / "Test Office Tower (A)" / "notes.txt").write_text("edited")
    s = c.post("/api/folder-batches/pf/scan", json={}).json()
    notes = next(f for f in s["properties"][1]["files"] if f["file"] == "notes.txt")
    assert notes["status"] == "changed" and notes["saved_as"].startswith("notes (") and s["to_read"] == 1
    # the run reads the version in the folder now; the earlier one stays saved but is not read
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"
    assert (root / "collateral" / "Test-Office-Tower-A" / "notes.txt").is_file()
    rep = json.loads((root / "batches" / "pf" / "prepare" / "Test-Office-Tower-A" / "report.json").read_text())
    read = {r["file"] for r in rep["read"]}
    assert notes["saved_as"] in read and "notes.txt" not in read


def test_classified_but_unread_document_counts_as_a_paid_read(setup):
    """A classification alone is not a read: the scan counts the document, and a run without approval cannot read it."""
    import hashlib

    from avm.ai.prompts import TEMPLATE_FOR_TASK
    from avm.store import classifications

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")})
    assert _wait(app, "pf")["state"] == "done"
    extra = folder / "Test Office Tower (A)" / "appraisal 2024.pdf"
    extra.write_bytes(b"%PDF-1.4 another appraisal")
    sha = hashlib.sha256(extra.read_bytes()).hexdigest()
    classifications.put(app.state.db, {"sha256": sha, "doc_type": "appraisal", "reason": "test", "as_of_date": None,
                                       "as_of_quote": None, "property_type": None, "property_subtype": None,
                                       "periods": [], "file_name": extra.name, "model": "test",
                                       "template_id": TEMPLATE_FOR_TASK["classify"], "ai_run_id": None})
    s = c.post("/api/folder-batches/pf/scan", json={}).json()
    f = next(x for x in s["properties"][1]["files"] if x["file"] == extra.name)
    assert f["read_before"] is False and s["to_read"] == 1
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": []}).status_code == 409


def test_second_run_reuses_reads_and_refuses_any_unapproved_model_call(setup):
    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": []}).status_code == 202
    j = _wait(app, "pf")  # the provider for a property with nothing to read refuses every call: none was made
    assert j["state"] == "done" and j["properties"][1]["status"] == "valued", j


def test_no_loan_terms_in_a_folder_batch(setup):
    import yaml

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")})
    assert _wait(app, "pf")["state"] == "done"
    py = yaml.safe_load((root / "properties" / "Test-Office-Tower-A" / "property.yaml").read_text())
    assert py["origination"]["loan_amount"] is None  # no invented loan amount
    rows = (root / "batches" / "pf" / "output" / "valuations.csv").read_text().splitlines()
    head = rows[0].split(",")
    vals = dict(zip(head, rows[1].split(",")))
    assert vals["current_balance"] == "" and vals["ltv"] == ""


def test_review_fixes(setup):
    """2026-11-22 code review: shared ids, case-only name clashes, a run claimed before its scan, the loan page's
    prepare, a bad property file, an approval for other documents."""
    import yaml

    c, app, root, folder = setup
    # an uploaded loan already uses the id a subfolder would get: the subfolder gets its own
    (root / "collateral" / "Test-Office-Tower-A").mkdir(parents=True)
    (root / "collateral" / "Test-Office-Tower-A" / "other.pdf").write_bytes(b"%PDF-1.4 someone else")
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    s = c.post("/api/folder-batches/pf/scan", json={}).json()
    pid = s["properties"][1]["loan_id"]
    assert pid == "Test-Office-Tower-A-2"

    # approval is for the documents shown: a swapped file is not approved
    approved = s["to_read_sha256"]
    (folder / "Test Office Tower (A)" / "notes.txt").write_text("swapped after the scan")
    r = c.post("/api/folder-batches/pf/run", json={"approve_sha256": approved})
    assert r.status_code == 409 and "not approved" in r.json()["detail"]
    assert "pf" not in app.state.folder_jobs  # the claim is released

    # a running batch refuses a second run
    from avm.web.folder_batch import Job
    app.state.folder_jobs["pf"] = Job("pf")
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": []}).status_code == 409
    del app.state.folder_jobs["pf"]

    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"

    # a name differing only in case from a saved document, with other content, is a new version, never dropped
    d = folder / "Test Office Tower (A)"
    (d / "notes.txt").rename(d / "NOTES.txt")
    (d / "NOTES.txt").write_text("third version")
    s = c.post("/api/folder-batches/pf/scan", json={}).json()
    f = next(x for x in s["properties"][1]["files"] if x["file"] == "NOTES.txt")
    assert f["status"] == "changed" and f["saved_as"] != "NOTES.txt" and "(" in f["saved_as"]

    # the loan page's prepare does not bypass the folder batch
    r = c.post(f"/api/loans/{pid}/prepare", json={"as_of": "2025-12-31"})
    assert r.status_code == 409 and "folder batch" in r.json()["detail"]

    # a property file that cannot be read is a 422 naming it, not a 500, and never silently dropped (a full run
    # would delete its earlier valuation)
    (root / "properties" / pid / "property.yaml").write_text(yaml.safe_dump({"loan_id": pid}))
    r = c.post("/api/runs/batch", json={"batch": "pf", "as_of": "2025-12-31"})
    assert r.status_code == 422 and pid in r.json()["detail"]


def test_one_property_copy_problem_fails_only_that_property(setup, monkeypatch):
    from avm.web import folder_batch as fb

    c, app, root, folder = setup
    write_office_docs(folder / "Second Building")
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    real = fb._copy

    def flaky(root_, src, f, key, write_new):
        if "Second Building" in str(src):
            raise fb.FolderBatchError("disk said no", 409)
        return real(root_, src, f, key, write_new)

    monkeypatch.setattr(fb, "_copy", flaky)
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    j = _wait(app, "pf")
    st = {p["folder_name"]: p["status"] for p in j["properties"]}
    assert j["state"] == "done" and st["Second Building"] == "failed" and st["Test Office Tower (A)"] == "valued", j


def test_too_many_files_fails_before_reading(setup, monkeypatch):
    from avm.web import folder_batch as fb

    c, app, root, folder = setup
    monkeypatch.setattr(fb, "MAX_FILES_PER_PROPERTY", 2)
    read = []
    monkeypatch.setattr(fb, "_sha", lambda p: read.append(p) or "0" * 64)
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    r = c.post("/api/folder-batches/pf/scan", json={})
    assert r.status_code == 400 and "more than 2 files" in r.json()["detail"] and read == []


EXAMPLE_PACKAGE = Path(__file__).resolve().parents[2] / "skills" / "avm-loan-package" / "references" / "example_industrial.json"


def test_json_packages_value_without_metiq(setup, monkeypatch):
    """2026-11-22, user: find the JSON loan packages made with the Claude skill in each subfolder and value from them,
    with document processing by AI off (MetIQ not yet available in the corporate environment)."""
    from avm.ai import guard

    c, app, root, folder = setup
    pkg = json.loads(EXAMPLE_PACKAGE.read_text())
    d = folder / "Warehouse S28"
    d.mkdir()
    (d / "S28_package.json").write_text(json.dumps(pkg))
    (d / "S28_rent_roll.xlsx").write_bytes(b"PK\x03\x04 not in the package")
    (d / "settings.json").write_text('{"something": "else"}')
    older = dict(pkg, as_of="2025-12-31")
    (d / "S28_package_old.json").write_text(json.dumps(older))
    app.state.prepare_provider_factory = lambda: (_ for _ in ()).throw(AssertionError("MetIQ must not be used"))
    calls = []
    real = guard.ensure_model_calls_allowed
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what) or real(what))

    c.post("/api/folder-batches/pf", json={**SETTINGS, "as_of": "2026-09-30", "folder": str(folder)})
    s = c.post("/api/folder-batches/pf/scan-json", json={}).json()
    by = {p["folder_name"]: p for p in s["properties"]}
    assert s["ready"] == 1 and s["to_read"] == 0
    w = by["Warehouse S28"]
    assert w["package"]["file"] == "S28_package.json" and w["loan_id"] == "Warehouse-S28"
    notes = " ".join(w["notes"])
    assert "not in the package" in notes and "S28_rent_roll.xlsx" in notes  # a document added after the package
    assert "imported as this folder's property id" in notes
    st = {f["file"]: f["status"] for f in w["other_json"]}
    assert st == {"settings.json": "skipped", "S28_package_old.json": "skipped"} and w["mode"] == "package"
    assert by["Test Office Tower (A)"]["mode"] is None and by["Test Office Tower (A)"]["problems"]

    r = c.post("/api/folder-batches/pf/run-json", json={})
    assert r.status_code == 202, r.text
    j = _wait(app, "pf")
    assert j["state"] == "done", j
    st = {p["folder_name"]: p["status"] for p in j["properties"]}
    # imported and valued in the run (the test library holds office assumptions only, so an industrial property
    # stops at V-IN-33 here; the import itself is what this checks)
    assert st["Test Office Tower (A)"] == "skipped" and j["run_id"], j["properties"]
    assert [x["loan_id"] for x in j["loans"]] == ["Warehouse-S28"]
    assert st["Warehouse S28"] == "valued" or "V-IN-33" in j["properties"][2]["message"], j["properties"]
    # no manifest or loans.csv, the package recorded with the file it came from
    assert not (root / "batches" / "pf" / "manifest.yaml").exists() and not (root / "batches" / "pf" / "loans.csv").exists()
    rep = json.loads((root / "batches" / "pf" / "prepare" / "Warehouse-S28" / "report.json").read_text())
    assert rep["source"]["file"]["path"] == "Warehouse S28/S28_package.json" and rep["source"]["file"]["loan_id_in_file"] == "S28"
    assert "loan_id: Warehouse-S28" in (root / "properties" / "Warehouse-S28" / "property.yaml").read_text()
    assert calls == []  # no model call was even attempted


def test_json_packages_run_needs_a_package(setup):
    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    r = c.post("/api/folder-batches/pf/run-json", json={})
    assert r.status_code == 409 and "pf" not in app.state.folder_jobs
    assert c.post("/api/folder-batches/pf/run-json", json={"x": 1}).status_code == 422



def _document_jsons(root, loan_id, folder):
    """The fake MetIQ's reads of a property's documents written as document JSONs into ``folder`` (what the skill
    would write beside each document)."""
    from avm.ingest import collateral as col
    from avm.cli.document_json import DOCUMENT_READ_FORMAT
    from avm.store.extracts import extract_store

    store = extract_store(root)
    cdir = root / "collateral" / loan_id
    for f, kind, key in (("fake_appraisal_summary.pdf", "appraisal", lambda s: s),
                         ("fake_operating_statement.pdf", "operating_statement", lambda s: col._stmt_key(s, pdf=True)),
                         ("fake_rent_roll.xlsx", "rent_roll", col._rr_key)):
        sha = col.file_sha256(cdir / f)
        read = {k: v for k, v in store.get(key(sha)).proposal.items() if k != "ai_run_id"}
        (folder / f"{f}.json").write_text(json.dumps({
            "format": DOCUMENT_READ_FORMAT, "kind": kind, "source": {"file_name": f, "sha256": sha},
            "property_type": "office", "read": read}))


def test_document_jsons_folder_batch_without_metiq(setup, tmp_path, monkeypatch):
    """2026-11-22, user: read individual document JSONs in batches.  Each read comes from its JSON; the documents
    are prepared as usual (so the dashboard history is recorded) and no model is called."""
    from avm.ai import guard

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"

    # a second folder: the same documents, each with its JSON; one extra document with no JSON
    folder2 = tmp_path / "Portfolio JSON"
    d = folder2 / "Office Tower JSON"
    import shutil
    shutil.copytree(folder / "Test Office Tower (A)", d)  # the same bytes as the documents MetIQ read
    _document_jsons(root, "Test-Office-Tower-A", d)
    (d / "site_photo.pdf").write_bytes(b"%PDF-1.4 a photo, no JSON")
    app.state.prepare_provider_factory = lambda: (_ for _ in ()).throw(AssertionError("MetIQ must not be used"))
    calls = []
    real = guard.ensure_model_calls_allowed
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what) or real(what))

    c.post("/api/folder-batches/pj", json={**SETTINGS, "folder": str(folder2)})
    s = c.post("/api/folder-batches/pj/scan-json", json={}).json()
    p = s["properties"][0]
    assert p["mode"] == "document_json" and p["documents"] == 3 and len(p["reads"]) == 3, p
    assert "site_photo.pdf" in " ".join(p["notes"]) and "notes.txt" in " ".join(p["notes"])
    r = c.post("/api/folder-batches/pj/run-json", json={})
    assert r.status_code == 202, r.text
    j = _wait(app, "pj")
    assert j["state"] == "done" and j["properties"][0]["status"] == "valued", j
    assert calls == []
    pid = p["loan_id"]
    rep = json.loads((root / "batches" / "pj" / "prepare" / pid / "report.json").read_text())
    assert "read from document JSON" in " ".join(rep["notes"])
    assert len(list((root / "properties" / pid / "document_reads").glob("*.json"))) == 3
    # the same figures as the MetIQ run of the same documents
    a = (root / "batches" / "pf" / "operations" / "Test-Office-Tower-A.csv").read_text()
    b = (root / "batches" / "pj" / "operations" / f"{pid}.csv").read_text()
    assert a == b
    # the dashboard history is recorded from the JSON reads, as from MetIQ's
    for kind in ("statements", "rent-rolls"):
        def strip(o):  # when it was recorded is the only difference allowed
            if isinstance(o, dict):
                return {k: strip(v) for k, v in o.items() if k != "recorded_at"}
            return [strip(v) for v in o] if isinstance(o, list) else o
        x, y = (strip(c.get(f"/api/monitor/loans/{lid}/{kind}").json()) for lid in (pid, "Test-Office-Tower-A"))
        if x != y:
            import difflib
            raise AssertionError("\n".join(difflib.unified_diff(json.dumps(y, indent=1, sort_keys=True).splitlines(),
                                 json.dumps(x, indent=1, sort_keys=True).splitlines(), lineterm="", n=1)))
    # the loan page's overview (trailing-12, rent rolls, appraisal, rent schedule): the same figures as MetIQ's run
    def overview(lid):
        def strip_identity(o):  # the loan's id (its folder's name) and when it was recorded are the only differences
            if isinstance(o, dict):
                return {k: strip_identity(v) for k, v in o.items() if k not in ("loan_id", "recorded_at")}
            return [strip_identity(v) for v in o] if isinstance(o, list) else o
        o = c.get(f"/api/monitor/loans/{lid}").json()
        return strip_identity({k: o.get(k) for k in ("trailing_12", "rent_rolls", "appraisal", "rent_schedule")})
    x, y = overview(pid), overview("Test-Office-Tower-A")
    assert x["trailing_12"] and x["appraisal"] is not None, x
    if x != y:
        import difflib
        raise AssertionError("\n".join(difflib.unified_diff(json.dumps(y, indent=1, sort_keys=True).splitlines(),
                             json.dumps(x, indent=1, sort_keys=True).splitlines(), lineterm="", n=1)))


def test_document_json_upload_and_prepare_on_the_loan_page(setup, tmp_path, monkeypatch):
    """Single collateral: upload the documents, then their JSONs, then prepare with every read from the JSONs."""
    import base64

    from avm.ai import guard

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")})
    assert _wait(app, "pf")["state"] == "done"
    jd = tmp_path / "jsons"
    jd.mkdir()
    _document_jsons(root, "Test-Office-Tower-A", jd)

    loan = "SOLO-1"
    src = folder / "Test Office Tower (A)"
    stmt = json.loads((jd / "fake_operating_statement.pdf.json").read_text())
    r = c.post(f"/api/loans/{loan}/document-json", json=stmt)
    assert r.status_code == 409 and "upload the document first" in r.json()["detail"]
    files = [{"name": f.name, "content_base64": base64.b64encode(f.read_bytes()).decode()}
             for f in sorted(src.iterdir()) if f.suffix != ".txt"]
    assert c.post(f"/api/loans/{loan}/documents", json={"files": files}).status_code in (200, 201)
    for f in sorted(jd.iterdir()):
        assert c.post(f"/api/loans/{loan}/document-json", json=json.loads(f.read_text())).status_code == 201
    got = c.get(f"/api/loans/{loan}/document-json").json()["reads"]
    assert len(got) == 3 and all(x["document"] for x in got)
    assert c.post(f"/api/loans/{loan}/document-json", json={"format": "avm.document_read.v1"}).status_code == 422

    app.state.prepare_provider_factory = lambda: (_ for _ in ()).throw(AssertionError("MetIQ must not be used"))
    calls = []
    real = guard.ensure_model_calls_allowed
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what) or real(what))
    r = c.post(f"/api/loans/{loan}/prepare", json={"as_of": "2025-12-31", "reads": "json"})
    assert r.status_code == 201, r.text
    assert calls == [] and "read from document JSON" in " ".join(r.json()["notes"])
    assert c.post(f"/api/loans/{loan}/prepare", json={"as_of": "2025-12-31", "reads": "x"}).status_code == 400


def test_json_scan_survives_odd_json_and_names_an_unusable_document(setup, tmp_path):
    """2026-11-22 code review: a .json whose "format" is not text does not break the scan; a document the scan
    cannot use (here: its content does not match its type) is named with the reason, not called missing."""
    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"
    folder2 = tmp_path / "Odd"
    d = folder2 / "Office Odd"
    import shutil
    shutil.copytree(folder / "Test Office Tower (A)", d)
    _document_jsons(root, "Test-Office-Tower-A", d)
    (d / "config.json").write_text(json.dumps({"format": None}))
    (d / "other.json").write_text(json.dumps({"format": 2}))
    # a "PDF" that is not one, with a document JSON naming it
    from avm.cli.document_json import DOCUMENT_READ_FORMAT
    fake = d / "broken.pdf"
    fake.write_bytes(b"not a pdf at all")
    import hashlib
    body = json.loads((d / "fake_rent_roll.xlsx.json").read_text())
    body["source"] = {"file_name": "broken.pdf", "sha256": hashlib.sha256(fake.read_bytes()).hexdigest()}
    (d / "broken.pdf.json").write_text(json.dumps({**body, "format": DOCUMENT_READ_FORMAT}))
    c.post("/api/folder-batches/po", json={**SETTINGS, "folder": str(folder2)})
    r = c.post("/api/folder-batches/po/scan-json", json={})
    assert r.status_code == 200, r.text
    p = r.json()["properties"][0]
    assert {x["file"] for x in p["other_json"]} >= {"config.json", "other.json"}
    msg = " ".join(p["problems"])
    assert "broken.pdf is in the folder but cannot be used: content does not match its type" in msg, msg


def test_json_prepare_does_not_stop_metiq_on_other_threads(monkeypatch):
    """2026-11-22 code review: MetIQ off for one JSON run, not for the whole server."""
    import threading

    from avm.ai import guard

    seen = {}
    with guard.no_model_calls_on_this_thread():
        assert guard.model_calls_forbidden()
        t = threading.Thread(target=lambda: seen.setdefault("other", guard.model_calls_forbidden()))
        t.start()
        t.join()
    assert seen == {"other": False} and not guard.model_calls_forbidden()


# ---------------------------------------------------------------- skip, try again, retry later; Excel download
# 2026-11-23, user: "a batch run should continue and skip loans with errors and then continue later to try to fix the
# errors" and "download the results of a batch run of valuations from the 'Valuations' tab into Excel".

def _count_prepares(monkeypatch, fail_first: set[str] | None = None, error: type[BaseException] | None = None):
    """Wrap prepare: records each property prepared; the first prepare of each id in ``fail_first`` raises ``error``."""
    import avm.cli.offline as offline

    real = offline.prepare_loan_inputs
    calls: list[str] = []
    pending = set(fail_first or ())

    def wrapped(root, label, loan_id, **kw):
        calls.append(loan_id)
        if loan_id in pending:
            pending.discard(loan_id)
            raise error("MetIQ did not answer")  # type: ignore[misc]
        return real(root, label, loan_id, **kw)

    monkeypatch.setattr(offline, "prepare_loan_inputs", wrapped)
    return calls


def test_transient_metiq_failure_is_tried_again_after_the_others(setup, monkeypatch):
    from avm.ai.errors import BackendError
    from avm.web import folder_batch as fb

    c, app, root, folder = setup
    monkeypatch.setattr(fb, "RETRY_PAUSE_SECONDS", 0)
    write_office_docs(folder / "Second Building")
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    calls = _count_prepares(monkeypatch, {"Second-Building"}, BackendError)
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    j = _wait(app, "pf")
    assert calls == ["Second-Building", "Test-Office-Tower-A", "Second-Building"]
    st = {p["loan_id"]: p["status"] for p in j["properties"]}
    assert st == {"Empty-Building": "skipped", "Second-Building": "valued", "Test-Office-Tower-A": "valued"}, j


def test_a_document_problem_is_not_tried_again_in_the_run(setup, monkeypatch):
    from avm.web import folder_batch as fb

    c, app, root, folder = setup
    monkeypatch.setattr(fb, "RETRY_PAUSE_SECONDS", 0)
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    calls = _count_prepares(monkeypatch, {"Test-Office-Tower-A"}, ValueError)
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    j = _wait(app, "pf")
    assert calls == ["Test-Office-Tower-A"] and j["state"] == "failed"
    assert {p["loan_id"]: p["status"] for p in j["properties"]}["Test-Office-Tower-A"] == "failed"


def test_retry_later_prepares_only_what_was_not_valued(setup, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from openpyxl import load_workbook
    import io

    from avm.web import create_app
    from avm.web import folder_batch as fb

    c, app, root, folder = setup
    write_office_docs(folder / "Second Building")
    (folder / "Second Building" / "notes.txt").write_text("second building: site visit notes")  # a paid read
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    real = fb._copy

    def broken(root_, src, f, key, write_new):
        if "Second Building" in str(src):
            raise fb.FolderBatchError("disk said no", 409)
        return real(root_, src, f, key, write_new)

    monkeypatch.setattr(fb, "_copy", broken)
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    first = _wait(app, "pf")
    assert {p["loan_id"]: p["status"] for p in first["properties"]} == {
        "Empty-Building": "skipped", "Second-Building": "failed", "Test-Office-Tower-A": "valued"}

    # the Valuations tab download: the run's rows as numbers, and the properties it left out with why
    x = c.get(f"/api/runs/{first['run_id']}/valuations.xlsx")
    assert x.status_code == 200 and x.headers["content-disposition"].startswith("attachment")
    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames[:3] == ["Valuations", "Recoveries", "Not valued"]
    rec = wb["Recoveries"]
    rec_row = {h.value: c_.value for h, c_ in zip(rec[1], rec[2])}
    assert rec_row["Loan"] == "Test-Office-Tower-A" and rec_row["Structure"] and rec_row["Model year 1"] is not None
    ws = wb["Valuations"]
    head = [c_.value for c_ in ws[1]]
    row = {h: c_.value for h, c_ in zip(head, ws[2])}
    assert row["Loan"] == "Test-Office-Tower-A" and isinstance(row["Reconciled"], (int, float)) and row["Reconciled"] > 0
    nv = {r[0]: r[3] for r in wb["Not valued"].iter_rows(min_row=2, values_only=True)}
    assert set(nv) == {"Empty-Building", "Second-Building"} and "disk said no" in nv["Second-Building"]
    assert c.get(f"/api/runs/{first['run_id']}/valuations.xlsx?sort=nope").status_code == 400

    # the app restarts: the last run is still there to continue from
    monkeypatch.setattr(fb, "_copy", real)
    app2 = create_app(data_root=root)
    from tests.ingest.collateral_fakes import fake_factory, office_backend
    app2.state.prepare_provider_factory = fake_factory(root, office_backend())
    with TestClient(app2, base_url="http://127.0.0.1") as c2:
        assert c2.get("/api/folder-batches/pf/job").json()["run_id"] == first["run_id"]
        s = c2.post("/api/folder-batches/pf/scan", json={"retry_failed": True}).json()
        assert [p["loan_id"] for p in s["properties"]] == ["Empty-Building", "Second-Building"]
        assert [k["loan_id"] for k in s["kept"]] == ["Test-Office-Tower-A"] and s["to_read"] > 0
        # nothing paid without approval, on a retry too
        r = c2.post("/api/folder-batches/pf/run", json={"approve_sha256": [], "retry_failed": True})
        assert r.status_code == 409
        calls = _count_prepares(monkeypatch)
        r = c2.post("/api/folder-batches/pf/run", json={"approve_sha256": s["to_read_sha256"], "retry_failed": True})
        assert r.status_code == 202, r.text
        j = _wait(app2, "pf")
        assert calls == ["Second-Building"]  # the valued property is not prepared (or read) again
        assert {p["loan_id"]: p["status"] for p in j["properties"]} == {
            "Test-Office-Tower-A": "valued", "Empty-Building": "skipped", "Second-Building": "valued"}, j
        assert {ln["loan_id"] for ln in j["loans"]} == {"Test-Office-Tower-A", "Second-Building"}
        # the settings changed: a retry would value kept properties at another date, so it is refused
        c2.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder), "as_of": "2026-03-31"})
        r = c2.post("/api/folder-batches/pf/scan", json={"retry_failed": True})
        assert r.status_code == 409 and "settings changed" in r.json()["detail"]


def test_retry_from_json_files_keeps_the_valued_and_calls_no_model(setup, monkeypatch):
    """The corporate path (MetIQ off): a property left out for want of its JSON is retried once the JSON is in the
    folder; the property valued before is kept, not imported or prepared again."""
    import avm.ingest.package as package_mod

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    first = _wait(app, "pf")
    assert {p["loan_id"]: p["status"] for p in first["properties"]} == {
        "Empty-Building": "skipped", "Test-Office-Tower-A": "valued"}

    d = folder / "Warehouse S28"  # its loan package made with the skill and put in the folder afterwards
    d.mkdir()
    (d / "S28_package.json").write_text(EXAMPLE_PACKAGE.read_text())
    app.state.prepare_provider_factory = lambda: (_ for _ in ()).throw(AssertionError("MetIQ must not be used"))
    imported: list[str] = []
    real_import = package_mod.import_package
    monkeypatch.setattr(package_mod, "import_package",
                        lambda root_, label, raw, **kw: imported.append(json.loads(raw)["loan_id"])
                        or real_import(root_, label, raw, **kw))
    prepared = _count_prepares(monkeypatch)

    s = c.post("/api/folder-batches/pf/scan-json", json={"retry_failed": True}).json()
    assert [p["loan_id"] for p in s["properties"]] == ["Empty-Building", "Warehouse-S28"] and s["ready"] == 1
    assert [k["loan_id"] for k in s["kept"]] == ["Test-Office-Tower-A"]
    assert c.post("/api/folder-batches/pf/run-json", json={"retry_failed": "yes"}).status_code == 422
    r = c.post("/api/folder-batches/pf/run-json", json={"retry_failed": True})
    assert r.status_code == 202, r.text
    j = _wait(app, "pf")
    assert j["state"] == "done" and j["mode"] == "json" and j["retry"], j
    assert imported == ["Warehouse-S28"] and prepared == []
    st = {p["loan_id"]: p["status"] for p in j["properties"]}
    assert st["Test-Office-Tower-A"] == "valued" and st["Empty-Building"] == "skipped"
    assert {x["loan_id"] for x in j["loans"]} == {"Test-Office-Tower-A", "Warehouse-S28"}


def test_retry_keeps_only_properties_still_in_the_batch_and_a_cut_short_run_is_the_last(setup):
    from avm.web.folder_batch import load_last_run

    c, app, root, folder = setup
    c.post("/api/folder-batches/pf", json={**SETTINGS, "folder": str(folder)})
    assert c.post("/api/folder-batches/pf/run", json={"approve_sha256": _approve(c, "pf")}).status_code == 202
    assert _wait(app, "pf")["state"] == "done"
    s = c.post("/api/folder-batches/pf/scan", json={"retry_failed": True}).json()
    assert [k["loan_id"] for k in s["kept"]] == ["Test-Office-Tower-A"]
    # left out of the batch since: not kept (so not valued) by a retry
    with app.state.db.write() as con:
        con.execute("UPDATE folder_batch_properties SET include = 0 WHERE loan_id = 'Test-Office-Tower-A'")
    s = c.post("/api/folder-batches/pf/scan", json={"retry_failed": True}).json()
    assert s["kept"] == []
    # a run the app stopped in the middle is recorded from its start, and read back as stopped
    path = root / "batches" / "pf" / "last_run.json"
    d = json.loads(path.read_text())
    path.write_text(json.dumps({**d, "state": "running", "run_id": None}))
    last = load_last_run(root, "pf")
    assert last["state"] == "failed" and "stopped" in last["error"]


def test_recovery_mode_is_a_saved_run_setting(setup):
    """2026-11-23: the batch page chooses modeled recoveries or the trailing-12 ratio; it reaches the manifest."""
    from avm.store import Database
    from avm.web.folder_batch import FolderBatchRepo

    c, app, root, folder = setup
    assert c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder),
                                                     "recovery_mode": "bogus"}).status_code in (400, 422)
    r = c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder), "recovery_mode": "t12_ratio"})
    assert r.status_code == 200, r.text
    d = c.get("/api/folder-batches").json()
    assert d["defaults"]["recovery_mode"] == "modeled" and "t12_ratio" in d["choices"]["recovery_mode"]
    assert next(b for b in d["batches"] if b["label"] == "pf-q4")["recoveries_t12_ratio"] == 1
    db = app.state.db if hasattr(app.state, "db") else Database(root / "app.sqlite")
    assert FolderBatchRepo(db).settings("pf-q4").manifest("pf-q4").recoveries_t12_ratio is True
    c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder)})  # left out: the saved mode stays
    assert FolderBatchRepo(db).settings("pf-q4").manifest("pf-q4").recoveries_t12_ratio is True
    c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder), "recovery_mode": "modeled"})
    assert FolderBatchRepo(db).settings("pf-q4").manifest("pf-q4").recoveries_t12_ratio is False
    c.post("/api/folder-batches/pf-new", json={**SETTINGS, "folder": str(folder)})  # a new batch: modeled
    assert FolderBatchRepo(db).settings("pf-new").manifest("pf-new").recoveries_t12_ratio is False


def test_recovery_mode_reaches_the_valuation(setup):
    """The batch page's Recoveries choice values the loans with it: ratio-mode engine input, recorded in the run."""
    c, app, root, folder = setup
    r = c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder), "recovery_mode": "t12_ratio"})
    assert r.status_code == 200, r.text
    r = c.post("/api/folder-batches/pf-q4/run", json={"approve_sha256": _approve(c, "pf-q4")})
    assert r.status_code == 202, r.text
    assert _wait(app, "pf-q4")["state"] == "done"
    out = root / "batches" / "pf-q4" / "output"
    rm = json.loads((out / "run_manifest.json").read_text())
    assert rm["reference_vintages"]["recovery_mode"] == "t12_ratio"
    res = json.loads(next(out.rglob("bridge/Test-Office-Tower-A.json")).read_text())
    assert res["inputs"]["recovery"]["structure_basis"] == "t12_ratio"
    assert res["inputs"]["settings"]["recoveries_t12_ratio"] is True
