"""Rent index routes refuse a vintage label that is not a quarter (2026-11-25 review, finding 6): a label names a file and a
download header, so a path or a quote is a 422 before anything is read or written.  Temp data root only."""

from __future__ import annotations

import base64

import pytest

from avm.ingest.rent_growth_template import template_bytes
from avm.reference import rent_index as ri

BAD = ["../../x", '2026Q4"', "2026q4", "../2026Q4", "2026Q5x"]


@pytest.mark.parametrize("bad", BAD)
def test_factor_route_refuses_a_bad_vintage_label_with_422(client, bad):
    r = client.get("/api/rent-index/factor", params={"property_type": "office", "cbsa": "12060", "d0": "2024-01-01",
                                                      "d1": "2025-01-01", "vintage": bad})
    assert r.status_code == 422 and "quarter label" in r.text


@pytest.mark.parametrize("bad", BAD)
def test_template_route_refuses_a_bad_vintage_label_and_sets_no_header_from_it(client, bad):
    r = client.get("/api/rent-index/template.xlsx", params={"vintage": bad})
    assert r.status_code == 422
    assert "content-disposition" not in {k.lower() for k in r.headers}


def test_upload_refuses_a_path_as_the_vintage_and_writes_nothing(client, tmp_path):
    rows = [ri.RentGrowthRow("office", "cbsa", "12060", None, 20241, 0.01, "upload")]
    data = template_bytes(rows, vintage="2026Q4")
    body = {"vintage": "../../x", "source": "CoStar", "file_name": "t.xlsx", "dry_run": False, "editor": "scott",
            "reason": "Q4 pull", "content_base64": base64.b64encode(data).decode()}
    r = client.post("/api/rent-index/upload", json=body)
    assert r.status_code == 422 and "quarter label" in r.text
    assert client.get("/api/rent-index").json()["vintages"] == []
