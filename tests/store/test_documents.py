"""DocumentStore interface, LocalFolder adapter and the document index."""

from __future__ import annotations

import hashlib
import os

import pytest

from avm.store import DocumentKeyError, DocumentStore, LocalFolder
from avm.store.doc_index import classify, documents, index_documents
from avm.store.documents import exists, normalize_key, read_text, sha256_of


def test_satisfies_protocol(docs):
    assert isinstance(docs, DocumentStore)


def test_open_and_list(docs, data_root):
    keys = [d.key for d in docs.list()]
    assert keys == sorted(keys)
    assert "reference/assumptions/assumptions.csv" in keys
    assert "batches/2099Q1/output/bridge/FAKE-001.xlsx" in keys
    with docs.open("batches/2099Q1/output/bridge/FAKE-001.xlsx") as f:
        assert f.read().startswith(b"PK")
    sub = docs.list("batches/2099Q1/output/bridge")
    assert [d.key.rsplit("/", 1)[1] for d in sub] == ["FAKE-001.json", "FAKE-001.xlsx", "FAKE-002.json"]
    assert docs.list("batches/2099Q1/output/bridge/") == sub
    assert sub[1].size == (data_root / sub[1].key).stat().st_size
    assert docs.list("no/such/prefix") == []


def test_open_is_read_only(docs):
    with docs.open("reference/assumptions/assumptions.csv") as f:
        with pytest.raises(Exception):
            f.write(b"x")


def test_missing(docs):
    with pytest.raises(FileNotFoundError):
        docs.open("batches/2099Q1/nope.csv")
    with pytest.raises(FileNotFoundError):
        docs.open("batches/2099Q1")  # a folder is not a document
    assert not exists(docs, "batches/2099Q1/nope.csv")
    assert exists(docs, "batches/2099Q1/loans.csv")


@pytest.mark.parametrize(
    "key", ["", "/etc/passwd", "../outside.txt", "a/../../outside.txt", "a/./b", "a\\b", "C:/x", "a//b"],
)
def test_bad_keys(docs, key):
    with pytest.raises(DocumentKeyError):
        docs.open(key)


def test_normalize_key():
    assert normalize_key("batches/x/y.csv") == "batches/x/y.csv"
    assert normalize_key("batches/x/") == "batches/x"


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_symlink_escape_is_blocked(tmp_path, data_root):
    secret = tmp_path / "secret.txt"
    secret.write_text("outside the store")
    (data_root / "escape.txt").symlink_to(secret)
    (data_root / "escape_dir").symlink_to(tmp_path, target_is_directory=True)
    store = LocalFolder(data_root)
    with pytest.raises(DocumentKeyError):
        store.open("escape.txt")
    with pytest.raises(DocumentKeyError):
        store.open("escape_dir/secret.txt")
    assert all(not d.key.startswith("escape") for d in store.list())


def test_database_files_are_never_documents(tmp_path, fake):
    from avm.store import Database

    root = fake.make_data_root(tmp_path / "root")
    Database(root / "app.sqlite")
    store = LocalFolder(root)
    assert not [d for d in store.list() if d.key.startswith("app.sqlite")]
    with pytest.raises(FileNotFoundError):
        store.open("app.sqlite")


def test_sha256_and_text(docs, data_root):
    key = "batches/2099Q1/output/valuations.csv"
    assert sha256_of(docs, key) == hashlib.sha256((data_root / key).read_bytes()).hexdigest()
    assert read_text(docs, key).startswith("loan_id,")


@pytest.mark.parametrize(
    ("key", "doc_type", "loan", "batch"),
    [
        ("properties/L-1/property.yaml", "property_yaml", "L-1", None),
        ("properties/L-1/origination/appraisal.pdf", "appraisal", "L-1", None),
        ("properties/L-1/origination/appraisal_extract.json", "appraisal_extract", "L-1", None),
        ("batches/2099Q1/rent_roll/L-1.xlsx", "rent_roll", "L-1", "2099Q1"),
        ("batches/2099Q1/osar/L-1.pdf", "osar", "L-1", "2099Q1"),
        ("batches/2099Q1/output/bridge/L-1.xlsx", "workbook", "L-1", "2099Q1"),
        ("batches/2099Q1/output/bridge/L-1.json", "valuation_json", "L-1", "2099Q1"),
        ("batches/2099Q1/output/valuations.csv", "valuations_csv", None, "2099Q1"),
        ("batches/2099Q1/manifest.yaml", "manifest", None, "2099Q1"),
        ("mappings/svc/rent_roll/fmt.v1.yaml", "mapping", None, None),
        ("reference/assumptions/assumptions.csv", "reference_assumptions", None, None),
        ("notes.txt", "other", None, None),
    ],
)
def test_classify(key, doc_type, loan, batch):
    c = classify(key)
    assert (c.doc_type, c.loan_id, c.batch_label) == (doc_type, loan, batch)


def test_index_documents(db, docs, data_root):
    first = index_documents(db, docs)
    n = len(docs.list())
    assert first == {"indexed": n, "unchanged": 0, "removed": 0}
    assert index_documents(db, docs) == {"indexed": 0, "unchanged": n, "removed": 0}
    wb = documents(db, loan_id="FAKE-001", doc_type="workbook")
    assert len(wb) == 1 and wb[0]["path"] == "batches/2099Q1/output/bridge/FAKE-001.xlsx"
    assert wb[0]["sha256"] == sha256_of(docs, wb[0]["path"])
    n_batch = len(docs.list("batches"))
    (data_root / "batches/2099Q1/output/bridge/FAKE-001.xlsx").write_bytes(b"PK changed")
    (data_root / "batches/2099Q1/output/bridge/FAKE-002.json").unlink()
    assert index_documents(db, docs, "batches") == {"indexed": 1, "unchanged": n_batch - 2, "removed": 1}
    assert documents(db, loan_id="FAKE-001", doc_type="workbook")[0]["sha256"] == hashlib.sha256(b"PK changed").hexdigest()
    # a prefix-limited refresh leaves other prefixes alone
    assert documents(db, doc_type="reference_assumptions")
