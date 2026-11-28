"""Admin web app routes (FastAPI TestClient). Fake data only."""

from __future__ import annotations

import re

import pytest

from avm.web.app import FOOTER_NOTE, PAGES, STATIC_DIR

JSON = {"Content-Type": "application/json"}


def _cell_id(client, field="discount_rate", property_type="office", cbsa="99901"):
    rows = client.get("/api/assumptions", params={"property_type": property_type, "cbsa_code": cbsa,
                                                   "field": field}).json()["rows"]
    assert len(rows) == 1
    return rows[0]


# ---------------------------------------------------------------- pages and assets


@pytest.mark.parametrize("path", ["/assumptions", "/batches", "/batches/2099Q1", "/valuations", "/flags"])
def test_pages(client, path):
    r = client.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    html = r.text
    assert FOOTER_NOTE in html and "No authentication in v1" in html
    assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in html
    assert "{{FOOTER}}" not in html
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_home_redirects(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/valuations"


def test_no_external_resources_and_no_innerhtml():
    files = list(STATIC_DIR.iterdir())
    assert {p.name for p in files} >= set(PAGES.values()) | {"app.css", "app.js"}
    for p in files:
        text = p.read_text()
        # the SVG namespace name (an identifier, never fetched) is the one URL allowed (loan monitor charts)
        assert not re.search(r"https?://", text.replace('"http://www.w3.org/2000/svg"', '""')), p.name
        assert "@import" not in text and "fonts.googleapis" not in text, p.name
        assert "innerHTML" not in text and "insertAdjacentHTML" not in text and "eval(" not in text, p.name


def test_assets(client):
    assert client.get("/static/app.js").headers["content-type"].startswith("text/javascript")
    assert client.get("/static/app.css").headers["content-type"].startswith("text/css")
    assert client.get("/static/assumptions.html").status_code == 404
    assert client.get("/static/..%2Fapp.py").status_code == 404


def _css_rules(css):
    """(media query or "", selector, body) for every rule; @media blocks are flattened."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rule = re.compile(r"([^{}]+)\{([^{}]*)\}")
    out, i = [], 0
    for m in re.finditer(r"@media([^{]*)\{((?:[^{}]*\{[^{}]*\})*)\s*\}", css):
        out += [("", s.strip(), b) for s, b in rule.findall(css[i:m.start()])]
        out += [(m.group(1).strip(), s.strip(), b) for s, b in rule.findall(m.group(2))]
        i = m.end()
    out += [("", s.strip(), b) for s, b in rule.findall(css[i:])]
    return out


def test_phone_width_css():
    css = (STATIC_DIR / "app.css").read_text()
    assert "--gutter: 16px" in css and "padding: 0 var(--gutter)" in css
    assert "overflow-x: hidden" not in css  # nothing is clipped to hide overflow
    # Colours as custom properties; light only (MIM brand: Deep Teal on Bone), whatever the system theme.
    assert "--bg: #fbfaf8" in css and "color-scheme: light" in css and "prefers-color-scheme" not in css


def test_tables_scroll_inside_a_wrapper_not_the_page():
    css = (STATIC_DIR / "app.css").read_text()
    rules = _css_rules(css)
    wrap = [b for q, s, b in rules if s == ".table-wrap" and not q]
    assert wrap and "overflow-x: auto" in wrap[0] and "max-width: 100%" in wrap[0]
    # Only the wrapper scrolls sideways; html/body/main never do.
    for q, s, b in rules:
        if "overflow-x" in b:
            assert s.startswith(".table-wrap"), s
    # Sensible minimum widths so columns scroll rather than crush.
    for kind in ("grid", "valuations", "flags"):
        assert re.search(rf"table\.t-{kind}\s*\{{\s*min-width:\s*\d+px", css), kind
    # The assumption grid's label column is pinned.
    sticky = [s for q, s, b in rules if "position: sticky" in b]
    assert any(".t-grid" in s and "label" in s for s in sticky)
    js = (STATIC_DIR / "app.js").read_text()
    assert '"table-wrap"' in js and 'role: "region"' in js and 'tabindex: "0"' in js
    assert 'kind: "grid"' in (STATIC_DIR / "assumptions.js").read_text()
    assert 'cls: "label"' in (STATIC_DIR / "assumptions.js").read_text()


def test_no_breakpoint_turns_tables_into_cards():
    css = (STATIC_DIR / "app.css").read_text()
    assert not re.search(r"@media[^{]*1080px", css) and "attr(data-label)" not in css
    table_parts = re.compile(r"(^|[\s,>])(table|thead|tbody|tr|th|td)\b")
    for q, s, b in _css_rules(css):
        if "width" in q:  # any width breakpoint
            if table_parts.search(s) or ".table-wrap" in s:
                assert "display" not in b and "hidden" not in b, (q, s)
    for p in STATIC_DIR.glob("*.js"):
        assert "data-label" not in p.read_text(), p.name
    for p in STATIC_DIR.glob("*.html"):
        html = p.read_text()
        assert "@media" not in html and "<style" not in html, p.name  # all layout lives in app.css


@pytest.mark.parametrize("path", ["/assumptions", "/batches", "/batches/2099Q1", "/valuations", "/flags"])
def test_pages_load_shared_css_and_table_helper(client, path):
    html = client.get(path).text
    assert '<link rel="stylesheet" href="/static/app.css">' in html
    assert '<script src="/static/app.js"></script>' in html
    assert '<footer><div class="wrap">' in html and FOOTER_NOTE in html
    assert '<header class="top"><div class="wrap">' in html and "<nav>" in html


# ---------------------------------------------------------------- assumption library


def test_grid_and_filters(client):
    d = client.get("/api/assumptions").json()
    assert d["revision"] == 1 and d["editable"] and len(d["rows"]) == 9
    row = _cell_id(client)
    assert (row["low"], row["base"], row["high"]) == (0.07, 0.08, 0.095)
    assert row["direction"] == "lower_better" and row["source"] == "fake CBSA broker panel"
    assert row["as_of"] == "2099-01-01" and row["source_quality"] == 3 and row["version"] == 1
    house = client.get("/api/assumptions", params={"property_type": "__house__"}).json()["rows"]
    assert {r["property_type"] for r in house} == {None} and len(house) == 4
    nocbsa = client.get("/api/assumptions", params={"property_type": "office", "cbsa_code": "__none__"}).json()
    assert len(nocbsa["rows"]) == 2
    f = client.get("/api/assumptions/facets").json()
    assert f["property_types"] == ["multifamily", "office"] and f["cbsa_codes"] == ["99901"]
    assert f["revisions"][0]["revision"] == 1 and "exit_cap_rate" in f["catalog_fields"]


def test_edit_creates_version(client):
    row = _cell_id(client)
    body = {"editor": "analyst", "reason": "new broker survey", "expected_version": 1, "base": 0.0825,
            "source": "fake CBSA broker panel 2099-02", "as_of": "2099-02-01"}
    r = client.post(f"/api/assumptions/{row['cell_id']}/versions", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["version"] == 2 and r.json()["revision"] == 2
    now = _cell_id(client)
    assert now["base"] == 0.0825 and now["version"] == 2 and now["low"] == 0.07
    h = client.get(f"/api/assumptions/{row['cell_id']}/history").json()
    assert [v["version"] for v in h["versions"]] == [2, 1]
    v1 = h["versions"][1]
    assert (v1["base"], v1["source"], v1["as_of"], v1["editor"]) == (0.08, "fake CBSA broker panel", "2099-01-01", "seed")
    assert h["versions"][0]["editor"] == "analyst" and h["versions"][0]["reason"] == "new broker survey"
    assert h["edits"][0]["action"] == "new_version"
    # the earlier revision still shows the old value and is read-only
    old = client.get("/api/assumptions", params={"revision": 1, "property_type": "office", "cbsa_code": "99901",
                                                 "field": "discount_rate"}).json()
    assert old["editable"] is False and old["rows"][0]["base"] == 0.08


def test_clear_optional_values(client):
    row = _cell_id(client)
    r = client.post(f"/api/assumptions/{row['cell_id']}/versions",
                    json={"editor": "a", "reason": "drop the range", "clear": ["low", "high"]})
    assert r.status_code == 201
    now = _cell_id(client)
    assert now["low"] is None and now["high"] is None
    bad = client.post(f"/api/assumptions/{row['cell_id']}/versions",
                      json={"editor": "a", "reason": "x" * 5, "clear": ["base"]})
    assert bad.status_code == 400


def test_edit_errors(client):
    row = _cell_id(client)
    url = f"/api/assumptions/{row['cell_id']}/versions"
    assert client.post(url, json={"editor": "a", "reason": "bad range", "low": 0.5}).status_code == 400
    assert client.post(url, json={"editor": "a", "reason": "out of bounds", "base": 0.9, "high": 0.95}).status_code == 400
    assert client.post(url, json={"editor": "a", "reason": "unknown key", "field": "x"}).status_code == 422
    assert client.post(url, json={"reason": "no editor", "base": 0.081}).status_code == 422
    assert client.post("/api/assumptions/9999/versions", json={"editor": "a", "reason": "nope", "base": 0.1}).status_code == 404
    ok = client.post(url, json={"editor": "a", "reason": "fine", "base": 0.081, "expected_version": 1})
    assert ok.status_code == 201
    stale = client.post(url, json={"editor": "b", "reason": "stale", "base": 0.082, "expected_version": 1})
    assert stale.status_code == 409
    assert len(client.get(f"/api/assumptions/{row['cell_id']}/history").json()["versions"]) == 2


def test_new_row(client):
    body = {"editor": "a", "reason": "new market", "property_type": "office", "cbsa_code": "99903",
            "field": "exit_cap_rate", "low": 0.065, "base": 0.07, "high": 0.08, "unit": "rate",
            "source": "fake panel", "as_of": "2099-01-01", "source_quality": 3}
    r = client.post("/api/assumptions", json=body)
    assert r.status_code == 201
    assert client.post("/api/assumptions", json=body).status_code == 400
    assert client.get("/api/assumptions/facets").json()["cbsa_codes"] == ["99901", "99903"]


def test_writes_must_be_json_and_same_origin(client):
    row = _cell_id(client)
    url = f"/api/assumptions/{row['cell_id']}/versions"
    form = client.post(url, data={"editor": "a", "reason": "form post", "base": "0.09"})
    assert form.status_code == 415
    body = {"editor": "a", "reason": "cross site", "base": 0.09}
    assert client.post(url, json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post(url, json=body, headers={"Origin": "null"}).status_code == 403
    assert client.post(url, json=body, headers={"Origin": "http://127.0.0.1"}).status_code == 201


# ---------------------------------------------------------------- batches, runs, valuations, flags


def _run_id(client):
    batches = client.get("/api/batches").json()
    assert [b["label"] for b in batches] == ["2099Q1"]
    return batches[0]["latest_run_id"]


def test_batches_and_run_detail(client):
    b = client.get("/api/batches").json()[0]
    assert b["latest_counts"] == {"FAILED_INPUT": 1, "OK": 1, "OK_WITH_WARNINGS": 1} and b["n_runs"] == 1
    detail = client.get("/api/batches/2099Q1").json()
    assert detail["batch"]["as_of"] == "2099-03-31" and len(detail["runs"]) == 1
    d = client.get(f"/api/runs/{_run_id(client)}").json()
    assert d["run"]["flag_counts"] == {"fail": 1, "warn": 2, "info": 1}
    assert d["run"]["library_revision"] == 1
    loans = {r["loan_id"]: r for r in d["loans"]}
    assert loans["FAKE-001"]["workbook_url"] == "/files/2099Q1/bridge/FAKE-001.xlsx"
    assert loans["FAKE-001"]["json_url"] == "/files/2099Q1/bridge/FAKE-001.json"
    assert loans["FAKE-002"]["workbook_url"] is None and loans["FAKE-003"]["json_url"] is None
    assert loans["FAKE-002"]["n_warn"] == 2
    assert client.get("/api/batches/NOPE").status_code == 404
    assert client.get("/api/runs/999").status_code == 404


def test_old_run_shows_library_revision_after_edit(client):
    run_id = _run_id(client)
    row = _cell_id(client)
    client.post(f"/api/assumptions/{row['cell_id']}/versions", json={"editor": "a", "reason": "later", "base": 0.09})
    rev = client.get(f"/api/runs/{run_id}").json()["run"]["library_revision"]
    assert rev == 1
    old = client.get("/api/assumptions", params={"revision": rev, "property_type": "office", "cbsa_code": "99901",
                                                 "field": "discount_rate"}).json()["rows"][0]
    assert old["base"] == 0.08


def test_valuation_list_sort_and_filter(client):
    run_id = _run_id(client)
    d = client.get(f"/api/runs/{run_id}/valuations").json()
    assert [r["loan_id"] for r in d["rows"]] == ["FAKE-001", "FAKE-002", "FAKE-003"]
    assert d["facets"] == {"property_types": ["multifamily", "office", "self_storage"], "cbsa_codes": ["99901", "99902"]}
    s = client.get(f"/api/runs/{run_id}/valuations", params={"sort": "value_reconciled", "desc": "true"}).json()
    assert [r["loan_id"] for r in s["rows"]] == ["FAKE-002", "FAKE-001", "FAKE-003"]
    f = client.get(f"/api/runs/{run_id}/valuations", params={"property_type": "office", "cbsa_code": "99901"}).json()
    assert [r["loan_id"] for r in f["rows"]] == ["FAKE-001"]
    assert f["rows"][0]["workbook_url"] == "/files/2099Q1/bridge/FAKE-001.xlsx"
    assert client.get(f"/api/runs/{run_id}/valuations", params={"sort": "row_json; DROP TABLE x"}).status_code == 400
    full = client.get(f"/api/runs/{run_id}/valuations/FAKE-002").json()
    assert full["status"] == "OK_WITH_WARNINGS" and full["value_reconciled"] == 30_000_000.0
    assert client.get(f"/api/runs/{run_id}/valuations/NOPE-9").status_code == 404


def test_flags_report(client):
    run_id = _run_id(client)
    d = client.get(f"/api/runs/{run_id}/flags").json()
    assert [f["severity"] for f in d["flags"]] == ["fail", "warn", "warn", "info"]
    assert d["summary"][0] == {"rule_code": "V-IN-01", "severity": "fail", "n_flags": 1, "n_loans": 1}
    assert len(client.get(f"/api/runs/{run_id}/flags", params={"severity": "warn"}).json()["flags"]) == 2
    assert len(client.get(f"/api/runs/{run_id}/flags", params={"loan_id": "FAKE-001"}).json()["flags"]) == 1
    assert client.get(f"/api/runs/{run_id}/flags", params={"severity": "bad"}).status_code == 400


def test_files_are_served_read_only(client, fake):
    r = client.get("/files/2099Q1/bridge/FAKE-001.xlsx")
    assert r.status_code == 200 and r.content == fake.WORKBOOK_BYTES
    assert "spreadsheetml" in r.headers["content-type"] and "attachment" in r.headers["content-disposition"]
    j = client.get("/files/2099Q1/bridge/FAKE-001.json")
    assert j.status_code == 200 and j.json()["meta"]["loan_id"] == "FAKE-001"
    for bad in ("/files/2099Q1/bridge/FAKE-009.xlsx", "/files/2099Q1/bridge/FAKE-001.csv",
                "/files/2099Q1/bridge/..%2F..%2Fmanifest.yaml", "/files/..%2F..%2Freference/bridge/x.json",
                "/files/2099Q1/bridge/.xlsx"):
        assert client.get(bad).status_code == 404, bad
    for method in ("post", "put", "delete", "patch"):
        assert getattr(client, method)("/files/2099Q1/bridge/FAKE-001.xlsx", headers=JSON).status_code == 405


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_valuation_endpoints_are_read_only(client, method):
    run_id = _run_id(client)
    for path in (f"/api/runs/{run_id}/valuations", f"/api/runs/{run_id}/valuations/FAKE-001",
                 f"/api/runs/{run_id}/flags", f"/api/runs/{run_id}", "/api/batches", "/api/batches/2099Q1",
                 "/valuations", "/flags", "/batches/2099Q1"):
        r = getattr(client, method)(path, headers=JSON)
        assert r.status_code == 405, (method, path)


def test_only_library_routes_accept_writes(app):
    writes = sorted(
        r.path for r in app.routes
        if getattr(r, "methods", None) and set(r.methods) - {"GET", "HEAD"}
    )
    assert writes == ["/api/assumptions", "/api/assumptions/upload", "/api/assumptions/{cell_id}/versions",
                      "/api/batches/{label}/loan-terms/upload",
                      "/api/folder-batches/{label}", "/api/folder-batches/{label}/run", "/api/folder-batches/{label}/run-json",
                      "/api/folder-batches/{label}/scan", "/api/folder-batches/{label}/scan-json",
                      "/api/loans/{loan_id}/document-json",
                      "/api/loans/{loan_id}/documents", "/api/loans/{loan_id}/loan-schedule/preview",
                      "/api/loans/{loan_id}/loan-terms", "/api/loans/{loan_id}/loan-terms/upload",
                      "/api/loans/{loan_id}/package", "/api/loans/{loan_id}/prepare", "/api/loans/{loan_id}/versions/{seq}/activate",
                      "/api/ncreif/upload",
                      "/api/rent-index/upload",
                      "/api/runs/batch", "/api/runs/single"]


def test_empty_database(tmp_path, fake):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = fake.make_data_root(tmp_path / "empty", batch=False)
    with TestClient(create_app(data_root=root), base_url="http://127.0.0.1") as c:
        assert c.get("/api/batches").json() == []
        assert c.get("/api/assumptions").json()["rows"] == []
        assert c.get("/valuations").status_code == 200


# ---------------------------------------------------------------- startup safety


def test_app_refuses_synced_database(tmp_path, monkeypatch, fake):
    from avm.store import SyncedFolderError
    from avm.web import create_app

    root = fake.make_data_root(tmp_path / "OneDrive - Fake Co" / "avm_data", batch=False)
    with pytest.raises(SyncedFolderError):
        create_app(data_root=root)
    monkeypatch.setenv("AVM_ALLOW_SYNCED_DB", "1")
    assert create_app(data_root=root) is not None


def test_server_binds_loopback_by_default(monkeypatch, tmp_path, fake):
    import avm.web.__main__ as main

    calls = []
    monkeypatch.setattr(main.uvicorn, "run", lambda app, **kw: calls.append(kw))
    root = fake.make_data_root(tmp_path / "srv", batch=False)
    assert main.main(["--data-root", str(root)]) == 0
    assert calls[-1]["host"] == "127.0.0.1"
    assert main.main(["--data-root", str(root), "--host", "0.0.0.0"]) == 2
    assert len(calls) == 1


def test_db_path_env_keeps_database_local_when_documents_are_synced(tmp_path, monkeypatch, fake):
    """Production layout: documents on a synced/SharePoint mount, database on local disk via AVM_DB_PATH."""
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = fake.make_data_root(tmp_path / "OneDrive - Fake Co" / "avm_data")
    local_db = tmp_path / "local" / "app.sqlite"
    monkeypatch.setenv("AVM_DB_PATH", str(local_db))
    app = create_app(data_root=root)
    assert app.state.db.path == local_db and local_db.exists()
    assert not (root / "app.sqlite").exists()
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.get("/files/2099Q1/bridge/FAKE-001.xlsx").content == fake.WORKBOOK_BYTES


# ---------------------------------------------------------------- run-scoped (pinned) file links


def _pinned_run(app, data_root):
    """Register a second run of 2099Q1 as the batch runner does: every output file with its sha256."""
    from avm.contracts import ValuationRow
    from avm.store import LocalFolder, RegistryRepo
    from avm.store.doc_index import run_files_from_store

    reg = RegistryRepo(app.state.db)
    synced = reg.latest_run_id("2099Q1")
    rows = [ValuationRow.model_validate(reg.valuation_row(synced, r["loan_id"])) for r in reg.valuations(synced)]
    run_id, created = reg.register_run(
        "2099Q1", "2099Q1:pinned-test", valuations=rows,
        run_files=run_files_from_store(LocalFolder(data_root), "batches/2099Q1/output"))
    assert created
    return run_id


def test_pinned_run_links_resolve_for_unchanged_files(app, client, data_root, fake):
    import hashlib

    run_id = _pinned_run(app, data_root)
    d = client.get(f"/api/runs/{run_id}").json()
    assert d["files_pinned"] is True and d["files_note"] is None
    loans = {r["loan_id"]: r for r in d["loans"]}
    one = loans["FAKE-001"]
    assert one["workbook_url"] == f"/api/runs/{run_id}/files/FAKE-001.xlsx"
    assert one["workbook_path"] == "batches/2099Q1/output/bridge/FAKE-001.xlsx"
    assert one["workbook_state"] == "ok" and one["workbook_warning"] is None
    assert loans["FAKE-002"]["workbook_url"] is None and loans["FAKE-002"]["json_url"]
    assert loans["FAKE-003"]["json_url"] is None and loans["FAKE-003"]["files_pinned"] is True
    r = client.get(one["workbook_url"])
    assert r.status_code == 200 and r.content == fake.WORKBOOK_BYTES and "attachment" in r.headers["content-disposition"]
    assert client.get(one["json_url"]).json()["meta"]["loan_id"] == "FAKE-001"
    assert client.get(f"/api/runs/{run_id}/files/FAKE-003.json").status_code == 404
    assert client.get(f"/api/runs/{run_id}/files/FAKE-001.csv").status_code == 404
    assert client.get("/api/runs/999/files/FAKE-001.xlsx").status_code == 404
    # run-detail file section: every recorded file with short sha, size and state
    files = {f["path"]: f for f in d["files"]}
    wb = files["batches/2099Q1/output/bridge/FAKE-001.xlsx"]
    assert wb["sha256"] == hashlib.sha256(fake.WORKBOOK_BYTES).hexdigest()
    assert wb["sha256_short"] == wb["sha256"][:12] and wb["size"] == len(fake.WORKBOOK_BYTES)
    assert wb["state"] == "ok" and wb["message"] is None
    assert "batches/2099Q1/output/valuations.csv" in files and len(files) == 5
    v = client.get(f"/api/runs/{run_id}/valuations").json()
    assert v["files_pinned"] is True and v["rows"][0]["workbook_url"] == one["workbook_url"]


def test_pinned_run_file_changed_shows_warning_and_recorded_sha(app, client, data_root, fake):
    import hashlib

    run_id = _pinned_run(app, data_root)
    recorded = hashlib.sha256(fake.WORKBOOK_BYTES).hexdigest()
    new_bytes = b"PK\x03\x04a-later-run-wrote-this"
    (data_root / "batches/2099Q1/output/bridge/FAKE-001.xlsx").write_bytes(new_bytes)
    d = client.get(f"/api/runs/{run_id}").json()
    one = {r["loan_id"]: r for r in d["loans"]}["FAKE-001"]
    assert one["workbook_url"] is None and one["workbook_state"] == "changed"
    assert one["workbook_warning"] == "file changed since run"
    assert one["workbook_sha256"] == recorded
    assert one["json_state"] == "ok" and one["json_url"]
    wb = {f["path"]: f for f in d["files"]}["batches/2099Q1/output/bridge/FAKE-001.xlsx"]
    assert wb["state"] == "changed" and wb["message"] == "file changed since run"
    assert wb["sha256"] == recorded and wb["sha256_short"] == recorded[:12]
    assert wb["current_sha256"] == hashlib.sha256(new_bytes).hexdigest() and wb["url"] is None
    # the run-scoped route refuses rather than serving the newer file
    r = client.get(f"/api/runs/{run_id}/files/FAKE-001.xlsx")
    assert r.status_code == 409 and r.json()["detail"] == "file changed since run"
    v = client.get(f"/api/runs/{run_id}/valuations").json()
    assert {r["loan_id"]: r for r in v["rows"]}["FAKE-001"]["workbook_warning"] == "file changed since run"


def test_pinned_run_file_deleted_shows_missing(app, client, data_root):
    run_id = _pinned_run(app, data_root)
    (data_root / "batches/2099Q1/output/bridge/FAKE-001.json").unlink()
    d = client.get(f"/api/runs/{run_id}").json()
    one = {r["loan_id"]: r for r in d["loans"]}["FAKE-001"]
    assert one["json_url"] is None and one["json_state"] == "missing"
    assert one["json_warning"] == "file no longer present"
    assert one["workbook_state"] == "ok" and one["workbook_url"]
    js = {f["path"]: f for f in d["files"]}["batches/2099Q1/output/bridge/FAKE-001.json"]
    assert js["state"] == "missing" and js["message"] == "file no longer present" and js["current_sha256"] is None
    r = client.get(f"/api/runs/{run_id}/files/FAKE-001.json")
    assert r.status_code == 404 and r.json()["detail"] == "file no longer present"


def test_synced_run_without_file_record_keeps_unpinned_message(client):
    from avm.web.app import UNPINNED_NOTE

    run_id = _run_id(client)
    d = client.get(f"/api/runs/{run_id}").json()
    assert d["files_pinned"] is False and d["files"] == [] and d["files_note"] == UNPINNED_NOTE
    one = {r["loan_id"]: r for r in d["loans"]}["FAKE-001"]
    assert one["workbook_url"] == "/files/2099Q1/bridge/FAKE-001.xlsx" and one["files_pinned"] is False
    assert client.get(f"/api/runs/{run_id}/valuations").json()["files_note"] == UNPINNED_NOTE
    assert client.get(f"/api/runs/{run_id}/files/FAKE-001.xlsx").status_code == 404


def test_run_page_shows_file_section_and_warnings():
    html = (STATIC_DIR / "run.html").read_text()
    assert 'id="files"' in html and 'id="files-note"' in html
    js = (STATIC_DIR / "run.js").read_text()
    assert 'kind: "files"' in js and "sha256_short" in js and "files_note" in js
    app_js = (STATIC_DIR / "app.js").read_text()
    assert "_warning`" in app_js and "alert(" not in app_js and "confirm(" not in app_js
    assert re.search(r"table\.t-files\s*\{\s*min-width:\s*\d+px", (STATIC_DIR / "app.css").read_text())
