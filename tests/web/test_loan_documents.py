"""Loan document upload (POST/GET /api/loans/{loan_id}/documents). Temp data roots only."""

from __future__ import annotations

import base64
import hashlib
import os

import pytest

from avm.store.documents import DocumentExistsError, DocumentKeyError, WritableFolder
from avm.web.loan_documents import MAX_FILE_BYTES

PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
XLSX = b"PK\x03\x04" + b"\x00" * 40
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
CSV = b"unit,rent\n101,1500\n"
URL = "/api/loans/FAKE-001/documents"


def _f(name, data):
    return {"name": name, "content_base64": base64.b64encode(data).decode()}


def _post(client, files, url=URL, **kw):
    return client.post(url, json={"files": files}, **kw)


def test_valid_upload_saved_under_data_root(client, data_root):
    r = _post(client, [_f("Appraisal 2026.pdf", PDF), _f("rent_roll.xlsx", XLSX), _f("photo.png", PNG),
                       _f("t12.csv", CSV)])
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["loan_id"] == "FAKE-001"
    assert [s["name"] for s in body["saved"]] == ["Appraisal 2026.pdf", "rent_roll.xlsx", "photo.png", "t12.csv"]
    assert body["saved"][0] == {"name": "Appraisal 2026.pdf", "size": len(PDF), "sha256": hashlib.sha256(PDF).hexdigest()}
    folder = data_root.resolve() / "collateral" / "FAKE-001"
    assert (folder / "Appraisal 2026.pdf").read_bytes() == PDF
    assert folder.resolve().is_relative_to(data_root.resolve())
    assert "/" not in r.text.replace("application/", "")  # no paths go back to the browser


def test_get_listing(client):
    assert client.get(URL).json() == {"loan_id": "FAKE-001", "files": []}
    _post(client, [_f("b.pdf", PDF), _f("a.csv", CSV)])
    files = client.get(URL).json()["files"]
    assert files == [
        {"name": "a.csv", "size": len(CSV), "sha256": hashlib.sha256(CSV).hexdigest()},
        {"name": "b.pdf", "size": len(PDF), "sha256": hashlib.sha256(PDF).hexdigest()},
    ]
    assert client.get("/api/loans/FAKE-002/documents").json()["files"] == []  # per loan


@pytest.mark.parametrize("loan", ["bad.id", "a%20b", "x" * 65, "..", "%2E%2E"])
def test_bad_loan_id_404(client, data_root, loan):
    assert _post(client, [_f("a.pdf", PDF)], url=f"/api/loans/{loan}/documents").status_code in (404, 405)
    assert client.get(f"/api/loans/{loan}/documents").status_code in (404, 405)
    assert not (data_root / "collateral").exists()


def test_bad_loan_id_is_404(client):
    assert _post(client, [_f("a.pdf", PDF)], url="/api/loans/bad.id/documents").status_code == 404
    assert client.get("/api/loans/bad.id/documents").status_code == 404


@pytest.mark.parametrize("name", [
    ".hidden.pdf", "a/b.pdf", "a\\b.pdf", "../x.pdf", "../../etc/passwd.txt", "/abs.pdf", "..", "a\x00.pdf",
    "x" * 117 + ".pdf", "noext", "evil.exe", "evil.pdf.exe", "app.html", "trailing.pdf ", "tilde~.pdf", "",
    "naïve.pdf", "a;b.pdf",
])
def test_bad_or_traversal_filename_rejected(client, data_root, name):
    r = _post(client, [_f(name, PDF)])
    assert r.status_code == 400, (name, r.text)
    assert not (data_root / "collateral").exists()
    assert not any(p.name.endswith("passwd.txt") for p in data_root.parent.rglob("*"))


def test_name_limit_is_120(client):
    assert _post(client, [_f("x" * 116 + ".pdf", PDF)]).status_code == 201
    assert _post(client, [_f("y" * 117 + ".pdf", PDF)]).status_code == 400


@pytest.mark.parametrize("name,data", [
    ("a.pdf", b"PK\x03\x04 not a pdf"), ("a.xlsx", PDF), ("a.docx", b"plain text"), ("a.png", PDF),
    ("a.jpg", PNG),
])
def test_wrong_magic_bytes_rejected(client, data_root, name, data):
    r = _post(client, [_f(name, data)])
    assert r.status_code == 400 and "does not match" in r.json()["detail"]
    assert not (data_root / "collateral").exists()


def test_oversized_rejected(client, data_root):
    big = b"%PDF-" + b"0" * MAX_FILE_BYTES
    r = _post(client, [_f("big.pdf", big)])
    assert r.status_code == 413
    assert not (data_root / "collateral").exists()


def test_too_many_files_and_bad_bodies(client):
    assert _post(client, [_f(f"f{i}.pdf", PDF) for i in range(11)]).status_code == 400
    assert _post(client, []).status_code == 400
    assert _post(client, [_f("a.pdf", b"")]).status_code == 400
    assert _post(client, [{"name": "a.pdf", "content_base64": "@@not base64@@"}]).status_code == 400
    assert _post(client, [{"name": "a.pdf"}]).status_code == 400
    assert _post(client, [_f("a.pdf", PDF), _f("A.PDF", PDF)]).status_code == 400  # same name twice
    assert client.post(URL, json={"files": [], "extra": 1}).status_code == 422
    assert client.post(URL, content=b"{not json", headers={"Content-Type": "application/json"}).status_code == 422


def test_overwrite_refused(client, data_root):
    assert _post(client, [_f("appraisal.pdf", PDF)]).status_code == 201
    r = _post(client, [_f("new.csv", CSV), _f("appraisal.pdf", PDF + b"changed")])
    assert r.status_code == 409 and "appraisal.pdf" in r.json()["detail"]
    folder = data_root / "collateral" / "FAKE-001"
    assert (folder / "appraisal.pdf").read_bytes() == PDF
    assert not (folder / "new.csv").exists()  # all-or-nothing
    assert _post(client, [_f("APPRAISAL.pdf", PDF)]).status_code == 409  # case-insensitive


def test_cross_origin_and_non_json_writes_refused(client, data_root):
    body = {"files": [_f("a.pdf", PDF)]}
    assert client.post(URL, json=body, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post(URL, json=body, headers={"Origin": "null"}).status_code == 403
    assert client.post(URL, data={"files": "x"}).status_code == 415
    assert client.post(URL, files={"f": ("a.pdf", PDF, "application/pdf")}).status_code == 415
    assert client.post(URL, content=b'{"files": []}', headers={"Content-Type": "text/plain"}).status_code == 415
    assert not (data_root / "collateral").exists()
    assert client.post(URL, json=body, headers={"Origin": "http://127.0.0.1"}).status_code == 201


def test_upload_folder_is_under_data_root(app, data_root):
    assert app.state.uploads.root == data_root.resolve()


# ---------------------------------------------------------------- WritableFolder


def test_writable_folder_refuses_overwrite_and_escape(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    store = WritableFolder(root)
    info = store.write_new("collateral/L1/a.pdf", PDF)
    assert info.key == "collateral/L1/a.pdf" and info.size == len(PDF)
    with pytest.raises(DocumentExistsError):
        store.write_new("collateral/L1/a.pdf", b"other")
    assert (root / "collateral/L1/a.pdf").read_bytes() == PDF
    for key in ("../x.pdf", "/abs.pdf", "collateral/../../x.pdf", "collateral/L1/.hidden", "app.sqlite"):
        with pytest.raises(DocumentKeyError):
            store.write_new(key, PDF)
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, root / "collateral" / "L2")
    with pytest.raises(DocumentKeyError):
        store.write_new("collateral/L2/a.pdf", PDF)
    os.symlink(outside / "target.pdf", root / "collateral" / "L1" / "link.pdf")
    with pytest.raises(DocumentExistsError):
        store.write_new("collateral/L1/link.pdf", PDF)  # dangling symlink is not followed
    assert list(outside.iterdir()) == []
