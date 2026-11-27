"""Rent growth index web routes (docs/MARKET_RENT_PLAN.md 3.4): template download, upload (dry run, save, immutable
vintages) and the factor check.  Temp data root only; no network, no MetIQ."""

from __future__ import annotations

import base64

from avm.ingest.rent_growth_template import template_bytes
from avm.reference import rent_index as ri

def _rows(growth: float = 0.01) -> list[ri.RentGrowthRow]:
    # 2024Q1..2024Q4 for one office CBSA
    return [ri.RentGrowthRow("office", "cbsa", "12060", None, 20241 + i, growth, "upload") for i in range(4)]


def _body(data: bytes, **kw) -> dict:
    return {"vintage": "2026Q4", "source": "CoStar", "file_name": "t.xlsx",
            "content_base64": base64.b64encode(data).decode(), **kw}


def test_web_template_upload_factor(client):
    rows = _rows()
    dl = client.get("/api/rent-index/template.xlsx")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    data = template_bytes(rows, vintage="2026Q4")
    dry = client.post("/api/rent-index/upload", json=_body(data))
    assert dry.status_code == 200 and dry.json()["saved"] is False and dry.json()["rows"] == 4
    no_editor = client.post("/api/rent-index/upload", json=_body(data, dry_run=False))
    assert no_editor.status_code == 400 and "editor is required" in no_editor.text
    saved = client.post("/api/rent-index/upload", json=_body(data, dry_run=False, editor="scott", reason="Q4 pull"))
    assert saved.status_code == 200 and saved.json()["saved"] is True
    listed = client.get("/api/rent-index").json()
    assert listed["latest"] == "2026Q4" and listed["vintages"][0]["rows"] == 4
    f = client.get("/api/rent-index/factor", params={"property_type": "office", "cbsa": "12060", "d0": "2024-01-01",
                                                      "d1": "2025-01-01"}).json()
    assert f["factor"] == round(1.01 ** 4, 6) and f["vintage"] == "2026Q4" and f["source"] == "upload"
    assert f["hash_payload"]["factor"] == f["factor"]
    # the series actually used, by level and code (review 2026-11-25: the page showed the CBSA asked for)
    assert f["series_level"] == "cbsa" and f["series_code"] == "12060"


def test_web_refuses_a_different_upload_under_the_same_vintage(client):
    first = template_bytes(_rows(0.01), vintage="2026Q4")
    client.post("/api/rent-index/upload", json=_body(first, dry_run=False, editor="scott", reason="Q4 pull"))
    other = template_bytes(_rows(0.02), vintage="2026Q4")
    r = client.post("/api/rent-index/upload", json=_body(other, dry_run=False, editor="scott", reason="again"))
    assert r.status_code == 409 and "immutable" in r.text
    dry = client.post("/api/rent-index/upload", json=_body(other))
    assert dry.status_code == 200 and dry.json()["conflict"] is True


def test_web_refuses_bad_cells_with_422_and_the_list(client):
    from openpyxl import load_workbook
    import io

    wb = load_workbook(io.BytesIO(template_bytes(_rows())))
    wb["Rent growth"]["A2"].value = "retail_outlet"
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/api/rent-index/upload", json=_body(buf.getvalue()))
    assert r.status_code == 422
    assert r.json()["detail"]["errors"][0].startswith("Rent growth!row 2: property_type 'retail_outlet'")


def test_web_factor_for_an_unknown_pinned_vintage_is_422(client):
    r = client.get("/api/rent-index/factor", params={"property_type": "office", "cbsa": "12060", "d0": "2024-01-01",
                                                      "d1": "2025-01-01", "vintage": "2019Q1"})
    assert r.status_code == 422 and "not on file" in r.text


def test_the_page_and_its_script_are_served(client):
    page = client.get("/rent-index")
    assert page.status_code == 200 and "Rent growth index" in page.text and "/static/rent_index.js" in page.text
    assert client.get("/static/rent_index.js").status_code == 200


def test_a_body_that_is_not_json_or_not_an_object_is_400(client):
    r = client.post("/api/rent-index/upload", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and "body must be JSON" in r.text
    r = client.post("/api/rent-index/upload", json=["a"])
    assert r.status_code == 400 and "body must be a JSON object" in r.text


def test_unknown_fields_bad_base64_and_empty_content_are_422(client):
    data = template_bytes(_rows(), vintage="2026Q4")
    r = client.post("/api/rent-index/upload", json=_body(data, surprise=1))
    assert r.status_code == 422 and "unknown field(s): surprise" in r.text
    r = client.post("/api/rent-index/upload", json={"vintage": "2026Q4", "source": "x", "content_base64": "!!!"})
    assert r.status_code == 422 and "not base64" in r.text
    r = client.post("/api/rent-index/upload", json={"vintage": "2026Q4", "source": "x", "content_base64": ""})
    assert r.status_code == 422 and "no file content" in r.text


def test_a_body_over_the_size_limit_is_413(client, monkeypatch):
    import avm.web.rent_index_api as api

    monkeypatch.setattr(api, "_BODY_LIMIT", 200)
    r = client.post("/api/rent-index/upload", json=_body(template_bytes(_rows(), vintage="2026Q4")))
    assert r.status_code == 413


def test_the_template_download_prefilled_from_an_unknown_vintage_is_404(client):
    assert client.get("/api/rent-index/template.xlsx", params={"vintage": "2019Q1"}).status_code == 404
