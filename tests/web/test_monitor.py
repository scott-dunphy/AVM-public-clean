"""Loan monitor pages and API; assumption library Excel download / upload (2026-11-22, user)."""

from __future__ import annotations

import base64
import io

from openpyxl import load_workbook

from avm.store.assumptions import CSV_COLUMNS
from avm.store.history import record_history


def _history(loan: str) -> dict:
    snap = lambda d, occ, rent, sha: {"file_sha256": sha, "file_name": f"rr_{d}.xlsx", "as_of_date": d,  # noqa: E731
                                      "occupancy": occ, "inplace_rent_annual": rent, "occupied_sf": 1000 * occ,
                                      "nra_sf": 1000, "row_count": 2}
    tenants = lambda rent: [{"row_no": 1, "suite_id": "100", "tenant_name": "Acme LLC", "status": "occupied",  # noqa: E731
                             "rent_annual": rent, "lease_exp": "2027-03-31"},
                            {"row_no": 2, "suite_id": "200", "tenant_name": "Beta Inc", "status": "occupied",
                             "rent_annual": 500, "lease_exp": "2032-01-31"}]
    per = lambda end, noi: {"file_sha256": "s" * 64, "file_name": "t12.xlsx", "col": int(end[:4]), "label": end[:4],  # noqa: E731
                            "period_start": f"{end[:4]}-01-01", "period_end": end, "months": 12, "basis": "actual",
                            "egi": noi * 2, "opex": noi, "noi": noi, "lines": []}
    return {"property_type": "office",
            "rent_rolls": [{"snapshot": snap("2025-09-30", 0.95, 1500, "a" * 64), "tenants": tenants(1000)},
                           {"snapshot": snap("2026-09-30", 0.70, 500, "b" * 64), "tenants": tenants(1000)[1:]}],
            "statement_periods": [per("2024-12-31", 1000.0), per("2025-12-31", 700.0)],
            "appraisal": {"file_sha256": "p" * 64, "file_name": "app.pdf", "date_of_value": "2023-06-30",
                          "noi": 1100.0, "occupancy": 0.96}}


def test_pages_and_assets(client):
    for path in ("/monitor", "/monitor/TST-1", "/static/monitor.js", "/static/monitor_loan.js",
                 "/static/monitor_common.js", "/static/assumptions_excel.js"):
        assert client.get(path).status_code == 200, path
    html = client.get("/monitor").text
    assert 'href="/monitor"' in html and "style=" not in html
    assert client.get("/monitor/bad id").status_code == 404


def test_monitor_lists_rates_and_filters(app, client):
    record_history(app.state.db, "RISKY-1", _history("RISKY-1"))
    data = client.get("/api/monitor/loans").json()
    risky = next(r for r in data["loans"] if r["loan_id"] == "RISKY-1")
    assert risky["rating"] >= 7 and risky["band"] == "high"
    assert {f["metric"] for f in risky["flags"]} >= {"noi_yoy", "occupancy_change", "departures"}
    assert data["loans"][0]["loan_id"] == "RISKY-1"  # highest risk first
    assert [r["loan_id"] for r in client.get("/api/monitor/loans?min_rating=7").json()["loans"]] == ["RISKY-1"]
    assert client.get("/api/monitor/loans?q=risky").json()["loans"][0]["loan_id"] == "RISKY-1"
    assert client.get("/api/monitor/loans?metric=departures").json()["loans"][0]["loan_id"] == "RISKY-1"
    one = client.get("/api/monitor/loans/RISKY-1").json()
    assert one["departures"]["tenants"][0]["tenant_name"] == "Acme LLC"
    assert [p["noi"] for p in one["trailing_12"]] == [1000.0, 700.0]
    s = client.get("/api/monitor/settings").json()
    assert any(m["metric"] == "noi_yoy" for m in s["metrics"])


def _upload(client, data: bytes, **kw):
    body = {"editor": "tester", "reason": "test", "file_name": "lib.xlsx",
            "content_base64": base64.b64encode(data).decode(), **kw}
    return client.post("/api/assumptions/upload", json=body)


def test_template_download_and_unchanged_upload(client):
    r = client.get("/api/assumptions/template.xlsx")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    d = _upload(client, r.content).json()
    assert d["new"] == [] and d["changed"] == [] and d["saved"] is False and d["stale"] is False
    assert _upload(client, r.content, dry_run=False).status_code == 400  # nothing to save


def test_upload_saves_a_new_revision_and_keeps_history(client, data_root):
    r = client.get("/api/assumptions/template.xlsx")
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb["Assumptions"]
    base_col = CSV_COLUMNS.index("base") + 1
    old = ws.cell(2, base_col).value
    ws.cell(2, base_col).value = old + 0.005
    buf = io.BytesIO()
    wb.save(buf)
    before = client.get("/api/assumptions/facets").json()["revisions"][0]["revision"]
    preview = _upload(client, buf.getvalue()).json()
    assert len(preview["changed"]) == 1 and preview["changed"][0]["changes"]["base"]["from"] == old
    saved = _upload(client, buf.getvalue(), dry_run=False).json()
    assert saved["saved"] and saved["revision"] == before + 1 and saved["updated"] == 1
    assert (data_root / saved["kept_as"]).is_file()
    revs = client.get("/api/assumptions/facets").json()["revisions"]
    assert revs[0]["source_path"] == saved["kept_as"] and "Excel upload" in revs[0]["note"]
    # the earlier revision still downloads with the old value
    old_wb = load_workbook(io.BytesIO(client.get(f"/api/assumptions/template.xlsx?revision={before}").content))
    assert old_wb["Assumptions"].cell(2, base_col).value == old
    # an upload of the old template is marked stale
    assert _upload(client, r.content).json()["stale"] is True


def test_upload_needs_editor_and_reason_to_save(client):
    r = client.get("/api/assumptions/template.xlsx")
    assert _upload(client, r.content, editor="", dry_run=False).status_code == 400
    assert _upload(client, b"nope").status_code == 400


def test_loan_dashboard_tabs(app, client):
    h = _history("TAB-1")
    h["statement_periods"][0]["lines"] = [{"line_code": "base_rent", "line_label": "Rent", "section": "revenue",
                                           "amount": 2000.0}]
    h["statement_periods"][1]["lines"] = [{"line_code": "base_rent", "line_label": "Rent", "section": "revenue",
                                           "amount": 1400.0}]
    record_history(app.state.db, "TAB-1", h)
    assert "monitor_tabs.js" in client.get("/monitor/TAB-1").text
    s = client.get("/api/monitor/loans/TAB-1/statements").json()
    assert len(s["files"]) == 1 and s["files"][0]["lines"][0]["amounts"] == {"2024": 2000.0, "2025": 1400.0}
    rent = next(r for r in s["line_history"] if r["line_code"] == "base_rent")
    assert rent["values"] == {"2024-12-31": 2000.0, "2025-12-31": 1400.0} and abs(rent["yoy"] + 0.3) < 1e-9
    assert s["ratios"][-1]["noi_margin"] == 0.5 and s["size_sf"] == 1000
    rr = client.get("/api/monitor/loans/TAB-1/rent-rolls").json()
    assert [r["snapshot"]["as_of_date"] for r in rr["rolls"]] == ["2026-09-30", "2025-09-30"]
    assert [t["tenant_name"] for t in rr["changes"][0]["departed"]] == ["Acme LLC"]
    assert rr["rolls"][0]["stats"]["top_tenant_share"] == 1.0
    v = client.get("/api/monitor/loans/TAB-1/valuations").json()
    assert v["runs"] == []


def test_upload_conflict_is_refused_and_reason_needs_three_characters(client):
    r = client.get("/api/assumptions/template.xlsx")
    rows = client.get("/api/assumptions").json()["rows"]
    wb = load_workbook(io.BytesIO(r.content))
    ws = wb["Assumptions"]
    col = {c: CSV_COLUMNS.index(c) + 1 for c in CSV_COLUMNS}
    roomy = [i for i in range(2, ws.max_row + 1) if ws.cell(i, col["high"]).value is not None
             and ws.cell(i, col["high"]).value - ws.cell(i, col["base"]).value > 0.001]
    i1, i2 = roomy[0], roomy[1]
    key = {c: ws.cell(i1, col[c]).value for c in ("field", "property_type", "cbsa_code", "unit_type", "year_index")}
    cell = next(x for x in rows if all((x.get(c) or None) == (key[c] or None) for c in key))
    step = (ws.cell(i1, col["high"]).value - ws.cell(i1, col["base"]).value) / 4
    client.post(f"/api/assumptions/{cell['cell_id']}/versions",
                json={"editor": "other", "reason": "changed meanwhile", "base": cell["base"] + step})
    ws.cell(i1, col["base"]).value = cell["base"] + 2 * step
    buf = io.BytesIO()
    wb.save(buf)
    preview = _upload(client, buf.getvalue()).json()
    assert len(preview["conflicts"]) == 1 and preview["changed"] == [], preview
    assert _upload(client, buf.getvalue(), dry_run=False).status_code == 409
    ws.cell(i1, col["base"]).value = cell["base"]  # back as downloaded; edit another row instead
    ws.cell(i2, col["base"]).value = ws.cell(i2, col["base"]).value + 0.0005
    buf = io.BytesIO()
    wb.save(buf)
    assert _upload(client, buf.getvalue(), reason="x", dry_run=False).status_code == 400
    saved = _upload(client, buf.getvalue(), dry_run=False).json()
    assert saved["updated"] == 1, saved  # the other person's change is kept
    now = next(x for x in client.get("/api/assumptions").json()["rows"] if x["cell_id"] == cell["cell_id"])
    assert now["base"] == cell["base"] + step
