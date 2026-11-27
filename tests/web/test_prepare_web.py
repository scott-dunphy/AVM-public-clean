"""Web: ``POST /api/loans/{loan_id}/prepare``, single-run workbook downloads and the prepare file route.

Fake AI backend only (``app.state.prepare_provider_factory``); no network."""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

from tests.ingest.collateral_fakes import fake_factory, office_backend, write_office_docs

_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_web_prepare",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)

LOAN = "TST-1"
JSON = {"Content-Type": "application/json"}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a web prepare test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture
def setup(tmp_path):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()
    app = create_app(data_root=root)
    app.state.prepare_provider_factory = fake_factory(root, backend)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c, root, backend


def test_prepare_then_run_single_loan_with_downloads(setup):
    c, root, backend = setup
    r = c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "new_batch", "as_of": "2025-12-31"})
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["warnings"] == [] and d["appraisal_approval"]["reviewed_by"] == "automatic"
    assert {w["path"] for w in d["written"]} >= {f"batches/new_batch/rent_roll/{LOAN}.csv",
                                                 f"batches/new_batch/operations/{LOAN}.csv", "batches/new_batch/loans.csv"}
    wb = c.get(d["workbook_url"])
    assert wb.status_code == 200 and wb.headers["content-type"] == XLSX and wb.content[:2] == b"PK"
    rep = c.get(d["report_url"])
    assert rep.status_code == 200 and rep.json()["loan_id"] == LOAN
    # the new batch and loan are listed for the page
    assert [x["loan_id"] for x in c.get("/api/batches/new_batch/loans").json()["loans"]] == [LOAN]

    run = c.post("/api/runs/single", json={"batch": "new_batch", "loan_id": LOAN, "as_of": "2025-12-31"})
    assert run.status_code == 201, run.text
    out = run.json()
    assert out["value_reconciled"] and out["workbook_url"] and out["json_url"]
    assert "/output/" not in out["workbook_url"] and out["output_folder"].startswith(f"batches/new_batch/single/{LOAN}/")
    # what the valuation used (2026-11-24, user): type, subtype, CBSA code and name, every assumption with its source
    b = out["basis"]
    assert set(b["property"]) >= {"property_type", "subtype", "cbsa_code", "cbsa_name"} and b["property"]["property_type"]
    assert b["settings"]["hold_years"] >= 1
    st = b["settings"]  # the capitalized year (2026-11-24, user): year after the hold, one later when extended
    assert st["terminal_noi_year"] == st["hold_years"] + st["hold_extension_years"] + 1 and st["terminal_noi"]
    names = {r["field"] for r in b["assumptions"]}
    assert {"discount_rate", "exit_cap_rate"} & names and all(r["source"] for r in b["assumptions"])
    x = c.get(out["workbook_url"])
    assert x.status_code == 200 and x.headers["content-type"] == XLSX and x.content[:2] == b"PK"
    j = c.get(out["json_url"])
    assert j.status_code == 200 and j.headers["content-type"].startswith("application/json")
    assert not (root / "batches" / "new_batch" / "output").exists()  # output/ belongs to batch runs

    run_folder = out["workbook_url"].split("/")[-2]
    for bad in (f"/files/new_batch/single/{LOAN}/{run_folder}/OTHER.xlsx",
                f"/files/new_batch/single/{LOAN}/{run_folder}/{LOAN}.csv",
                f"/files/new_batch/single/{LOAN}/..%2F..%2F/{LOAN}.xlsx",
                f"/files/new_batch/single/{LOAN}/2025-12-31/{LOAN}.xlsx",
                f"/files/new_batch/single/..%2Fx/{run_folder}/{LOAN}.xlsx",
                f"/files/..%2F..%2Freference/single/{LOAN}/{run_folder}/{LOAN}.xlsx",
                f"/files/new_batch/prepare/{LOAN}/manifest.yaml",
                f"/files/new_batch/prepare/{LOAN}/..%2F..%2Floans.csv",
                f"/files/new_batch/prepare/..%2F{LOAN}/report.json"):
        assert c.get(bad).status_code == 404, bad


def test_prepare_validation_and_write_guard(setup):
    c, root, _ = setup
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "../evil", "as_of": "2025-12-31"}).status_code == 400
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "ok", "as_of": "31/12/2025"}).status_code == 400
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "ok", "as_of": "2025-12-31", "x": 1}).status_code == 400
    assert c.post("/api/loans/bad%20id/prepare", json={"batch": "ok", "as_of": "2025-12-31"}).status_code == 404
    assert c.post("/api/loans/NO-DOCS/prepare", json={"batch": "ok", "as_of": "2025-12-31"}).status_code == 400
    r = c.post(f"/api/loans/{LOAN}/prepare", content=b"batch=ok", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415
    r = c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "ok", "as_of": "2025-12-31"},
               headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    assert not (root / "batches" / "ok").exists()


def test_prepare_refuses_hand_edit_with_409(setup):
    c, root, _ = setup
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "b1", "as_of": "2025-12-31"}).status_code == 201
    p = root / "batches" / "b1" / "operations" / f"{LOAN}.csv"
    p.write_text(p.read_text() + "\n")
    r = c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "b1", "as_of": "2025-12-31"})
    assert r.status_code == 409 and "edited by hand" in r.json()["detail"]


def test_batch_run_links_workbooks(setup):
    c, root, _ = setup
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "b2", "as_of": "2025-12-31"}).status_code == 201
    r = c.post("/api/runs/batch", json={"batch": "b2", "as_of": "2025-12-31"})
    assert r.status_code == 201, r.text
    (loan,) = r.json()["loans"]
    assert loan["workbook_url"] == f"/files/b2/bridge/{LOAN}.xlsx"
    assert c.get(loan["workbook_url"]).status_code == 200


def test_valuate_page_has_no_batch_and_batch_page_is_separate(setup):
    c, _, _ = setup
    html = c.get("/valuate").text
    for marker in ('id="p-run"', 'id="pr-run"', 'id="s-run"', 'id="loan" list=', "Read documents and value"):
        assert marker in html
    main = html.split("<main>", 1)[1]
    assert "batch" not in main.lower()
    js = c.get("/static/valuate.js").text
    assert "/prepare`" in js and "innerHTML" not in js and "batch:" not in js
    page = c.get("/batches")
    assert page.status_code == 200 and 'id="b-run"' in page.text and "run_batch.js" in page.text
    assert "innerHTML" not in c.get("/static/run_batch.js").text


def test_single_loan_needs_no_batch(setup):
    c, root, _ = setup
    d = c.get(f"/api/loans/{LOAN}").json()
    assert d["batch"] == f"loan_{LOAN}" and d["has_inputs"] is False and len(d["files"]) == 4
    assert c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2025-12-31"}).status_code == 404
    r = c.post(f"/api/loans/{LOAN}/prepare", json={"as_of": "2025-12-31"})
    assert r.status_code == 201, r.text
    assert r.json()["batch"] == f"loan_{LOAN}"
    assert (root / "batches" / f"loan_{LOAN}" / "loans.csv").is_file()
    assert c.get(f"/api/loans/{LOAN}").json()["has_inputs"] is True
    run = c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2025-12-31"})
    assert run.status_code == 201, run.text
    assert run.json()["value_reconciled"] and run.json()["output_folder"].startswith(f"batches/loan_{LOAN}/single/")
    loans = {x["loan_id"]: x["batch"] for x in c.get("/api/loans").json()["loans"]}
    assert loans[LOAN] == f"loan_{LOAN}" and loans["office_001"] != f"loan_office_001"


def test_a_failing_valuation_summary_never_fails_the_valuation(setup, monkeypatch):
    """2026-11-24: the summary of what the valuation used is display only; an error in it leaves ``basis`` empty."""
    import avm.web.assumptions_used as au

    def boom(*a, **k):
        raise KeyError("geo")

    monkeypatch.setattr(au, "valuation_basis", boom)
    c, _, _ = setup
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"as_of": "2025-12-31"}).status_code == 201
    run = c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2025-12-31"})
    assert run.status_code == 201, run.text
    assert run.json()["value_reconciled"] and run.json()["basis"] is None


def test_loan_already_in_a_batch_keeps_using_it(setup):
    c, root, _ = setup
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"batch": "b3", "as_of": "2025-12-31"}).status_code == 201
    assert c.get(f"/api/loans/{LOAN}").json() | {"files": None} == {"loan_id": LOAN, "batch": "b3", "has_inputs": True,
                                                                     "files": None}
    r = c.post(f"/api/loans/{LOAN}/prepare", json={"as_of": "2025-12-31"})
    assert r.status_code == 201 and r.json()["batch"] == "b3"
    assert not (root / "batches" / f"loan_{LOAN}").exists()


def test_loan_package_upload_then_value(setup):
    """Loan package (JSON) in place of documents (2026-11-21): same input files, then the ordinary valuation."""
    import json

    from tests.ingest.test_package import _package

    c, root, _ = setup
    pkg = _package(loan_id=LOAN)
    pkg["property"]["loan_id"] = LOAN
    r = c.post(f"/api/loans/{LOAN}/package", json=pkg)
    assert r.status_code == 201, r.text
    d = r.json()
    assert d["source"]["kind"] == "loan_package" and d["appraisal_approval"]["reviewed_by"] == "package-upload"
    batch = d["batch"]
    assert {w["path"] for w in d["written"]} >= {f"batches/{batch}/rent_roll/{LOAN}.csv",
                                                 f"batches/{batch}/operations/{LOAN}.csv"}
    assert c.get(d["report_url"]).json()["source"]["kind"] == "loan_package"
    run = c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2026-09-30"})
    assert run.status_code == 201, run.text
    assert run.json()["value_reconciled"]
    # wrong loan, not a package, bad package: refused, nothing new written
    other = c.post(f"/api/loans/{LOAN}/package", json={**pkg, "loan_id": "OTHER"})  # 2026-11-27: a warning, not a refusal
    assert other.status_code == 201 and other.json()["loan_id"] == LOAN
    assert any("OTHER" in str(w) for w in other.json()["warnings"])
    assert c.post(f"/api/loans/{LOAN}/package", content=b"not json", headers=JSON).status_code == 422
    bad = json.loads(json.dumps(pkg))
    bad["rent_roll"] = []
    r = c.post(f"/api/loans/{LOAN}/package", json=bad)
    assert r.status_code == 422 and "does not validate" in r.json()["detail"]
    r = c.post(f"/api/loans/{LOAN}/package", json=pkg, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403



def test_terms_saved_before_the_first_run_reach_the_single_run(setup):
    import io

    import openpyxl

    from tests.web.test_loan_terms_api import TERMS as LOAN_TERMS

    c, _, _ = setup
    assert c.get(f"/api/loans/{LOAN}/loan-terms").json()["override"] is None  # no batch yet: empty, not an error
    r = c.put(f"/api/loans/{LOAN}/loan-terms", json={"reviewed_by": "Reviewer One", "as_of": "2026-10-15",
                                                     "terms": LOAN_TERMS})
    assert r.status_code == 200, r.text
    assert c.post(f"/api/loans/{LOAN}/prepare", json={"as_of": "2026-10-15"}).status_code == 201
    run = c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2026-10-15"})
    assert run.status_code == 201, run.text
    wb = openpyxl.load_workbook(io.BytesIO(c.get(run.json()["workbook_url"]).content))
    assert "Loan" in wb.sheetnames and "LoanSchedule" in wb.sheetnames


def test_valuate_page_clears_terms_on_loan_change_and_sends_only_set_fields(client):
    """Review findings 2 and 3: loading a loan resets the terms form first; a save sends only the fields the user
    set (plus null for a cleared override field), never a forced rate_type."""
    js = client.get("/static/valuate.js").text
    load = js[js.index("async function loadTerms"):js.index("function grid(")]
    assert "buildFields();" in load
    read = js[js.index("function readTerms"):js.index("function markProvenance")]
    assert 'rate_type: "fixed"' not in read and "out[key] = null" in read
    assert "touched.add(key)" in js and "if (!wholeForm && !touched.has(key)) continue;" in read
    assert "readTerms(true)" in js and "readTerms(false)" in js
    for field in ("index", "spread", "index_floor", "all_in_floor", "rate_cap"):
        assert f'["{field}"' in js


def test_each_package_is_a_time_stamped_version_and_an_old_one_can_be_activated(setup):
    """2026-11-27 (user, Fable design): every package import is kept as a version of the loan's inputs; an identical
    package reuses its version; activating an old version imports it again (no document is read)."""
    import json

    from tests.ingest.test_package import _package

    c, root, _ = setup
    first = _package(loan_id=LOAN)
    first["property"]["loan_id"] = LOAN
    second = json.loads(json.dumps(first))
    second["rent_roll"][0]["tenant_name"] = "Second Tenant LLC"  # a different package, so a different sha

    v1 = c.post(f"/api/loans/{LOAN}/package", json=first).json()["version"]
    v2 = c.post(f"/api/loans/{LOAN}/package", json=second).json()["version"]
    assert (v1["seq"], v2["seq"]) == (1, 2) and v2["active"] and v2["created_at"]
    again = c.post(f"/api/loans/{LOAN}/package", json=second).json()["version"]  # identical package: same version
    assert again["seq"] == 2

    listed = c.get(f"/api/loans/{LOAN}/versions").json()["versions"]
    assert [(v["seq"], v["active"]) for v in listed] == [(2, True), (1, False)]

    batch = c.post(f"/api/loans/{LOAN}/versions/1/activate", json={})
    assert batch.status_code == 200, batch.text
    assert batch.json()["version"]["seq"] == 1 and batch.json()["version"]["active"]
    rr = root / "batches" / batch.json()["batch"] / "rent_roll" / f"{LOAN}.csv"
    assert "Second Tenant LLC" not in rr.read_text() and "Second Tenant LLC" not in rr.read_text()
    assert c.post(f"/api/loans/{LOAN}/versions/9/activate", json={}).status_code == 404


def test_single_run_records_its_label_version_and_settings(setup):
    import json

    from tests.ingest.test_package import _package

    c, root, _ = setup
    pkg = _package(loan_id=LOAN)
    pkg["property"]["loan_id"] = LOAN
    c.post(f"/api/loans/{LOAN}/package", json=pkg)
    run = c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2026-09-30", "label": "MLA average, test 2",
                                           "market_rent_from_appraisal": True, "leasing_terms_from_appraisal": False,
                                           "mla_mode": "average"})
    assert run.status_code == 201, run.text
    rows = c.get(f"/api/monitor/loans/{LOAN}/valuations").json()["runs"]
    mine = next(r for r in rows if r.get("label") == "MLA average, test 2")
    assert mine["input_version_seq"] == 1 and mine["settings"]["mla_mode"] == "average"
    assert mine["settings"]["market_rent_from_appraisal"] is True
    assert c.post("/api/runs/single", json={"loan_id": LOAN, "as_of": "2026-09-30", "label": "x" * 81}).status_code == 400
