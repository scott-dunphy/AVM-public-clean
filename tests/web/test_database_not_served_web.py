"""S3 at the web layer: the database file is not served through a symlink in the batch output folder."""

from __future__ import annotations

import os

SQLITE_HEADER = b"SQLite format 3\x00"


def test_web_does_not_serve_database_through_symlink(app, data_root):
    from fastapi.testclient import TestClient

    bridge = data_root / "batches" / "2099Q1" / "output" / "bridge"
    os.symlink("../../../../app.sqlite", bridge / "FAKE-009.json")
    with TestClient(app, base_url="http://127.0.0.1") as c:
        r = c.get("/files/2099Q1/bridge/FAKE-009.json")
        assert r.status_code == 404
        assert SQLITE_HEADER not in r.content
