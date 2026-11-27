"""S3: the app database is never listed or opened as a document, however the path is spelled.

A symlink, a hard link, or a differently cased name (APP.SQLITE on a case-insensitive disk)
must not reach the SQLite file or its -wal/-shm/-journal siblings.
"""

from __future__ import annotations

import os

import pytest

from avm.store import LocalFolder

SQLITE_HEADER = b"SQLite format 3\x00"


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "avm_data"
    (r / "batches" / "B1" / "output" / "bridge").mkdir(parents=True)
    (r / "reference").mkdir()
    (r / "reference" / "notes.csv").write_text("a,b\n1,2\n")
    (r / "app.sqlite").write_bytes(SQLITE_HEADER + b"\x00" * 200)
    return r


def _bridge(root):
    return root / "batches" / "B1" / "output" / "bridge"


def test_symlink_to_database_not_opened_or_listed(root):
    os.symlink("../../../../app.sqlite", _bridge(root) / "L9.json")
    docs = LocalFolder(root)
    with pytest.raises(FileNotFoundError):
        docs.open("batches/B1/output/bridge/L9.json")
    assert all("L9" not in d.key for d in docs.list())
    assert all(d.key != "app.sqlite" for d in docs.list())


def test_symlink_to_database_under_other_name_refused(root):
    os.symlink(root / "app.sqlite", _bridge(root) / "copy.json")
    docs = LocalFolder(root)
    with pytest.raises(FileNotFoundError):
        docs.open("batches/B1/output/bridge/copy.json")
    assert [d.key for d in docs.list("batches/B1")] == []


def test_hard_link_to_database_refused(root):
    try:
        os.link(root / "app.sqlite", _bridge(root) / "L8.json")
    except OSError:
        pytest.skip("filesystem does not support hard links")
    docs = LocalFolder(root)
    with pytest.raises(FileNotFoundError):
        docs.open("batches/B1/output/bridge/L8.json")
    assert [d.key for d in docs.list("batches/B1")] == []


@pytest.mark.parametrize("name", ["APP.SQLITE", "App.Sqlite", "app.SQLITE-wal", "APP.sqlite-shm", "app.sqlite-journal"])
def test_case_variants_of_database_names_refused(root, name):
    (root / name).write_bytes(SQLITE_HEADER + b"\x00" * 50)
    docs = LocalFolder(root)
    with pytest.raises(FileNotFoundError):
        docs.open(name)
    assert all(d.key.casefold() != name.casefold() for d in docs.list())


def test_sqlite_header_in_database_family_file_refused_by_content(root):
    # a database-family file with a different name (a copy taken by a sync tool) is still refused
    (root / "reference" / "snapshot.sqlite-wal").write_bytes(SQLITE_HEADER + b"\x00" * 50)
    (root / "reference" / "snapshot.sqlite").write_bytes(SQLITE_HEADER + b"\x00" * 50)
    docs = LocalFolder(root)
    for key in ("reference/snapshot.sqlite-wal", "reference/snapshot.sqlite"):
        with pytest.raises(FileNotFoundError):
            docs.open(key)
    assert [d.key for d in docs.list("reference")] == ["reference/notes.csv"]


def test_ordinary_documents_still_served(root):
    docs = LocalFolder(root)
    with docs.open("reference/notes.csv") as f:
        assert f.read() == b"a,b\n1,2\n"
    assert [d.key for d in docs.list()] == ["reference/notes.csv"]
