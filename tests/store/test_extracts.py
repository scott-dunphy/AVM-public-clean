"""MetIQ extracts in the app store (migration 7): same once-only contract as the file store, enforced in SQL too."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime

import pytest

from avm.ai.stores import ExtractEntry, FileExtractStore
from avm.store.extracts import SqliteExtractStore, extract_store, import_extract_files

TS = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
A, B, C = "a" * 64, "b" * 64, "c" * 64


def entry(key: str, *, loan: str | None = "L1", doc_type: str = "appraisal", at: datetime = TS) -> ExtractEntry:
    return ExtractEntry(file_sha256=key, doc_type=doc_type, loan_id=loan, created_at=at,
                        proposal={"fields": {"noi": {"value": 1.0, "page": 3, "quote": "NOI $1"}}})


@pytest.fixture
def store(db):
    return SqliteExtractStore(db, clock=lambda: TS)


def test_save_get_seen_roundtrip(store):
    assert store.get(A) is None and not store.seen(A)
    e = entry(A)
    store.save_draft(e)
    assert store.get(A) == e
    assert store.seen(A)
    assert store.entries() == [e]


def test_never_overwritten(store):
    store.save_draft(entry(A))
    with pytest.raises(FileExistsError, match="never overwritten"):
        store.save_draft(entry(A, loan="L2"))
    assert store.get(A).loan_id == "L1"


def test_reviewed_once(store):
    store.save_draft(entry(A))
    new = store.mark_reviewed(A, reviewed_by="jdoe", reviewed_at=date(2026, 11, 22), extract={"status": "reviewed"})
    assert new.status == "reviewed" and store.get(A) == new
    with pytest.raises(ValueError, match="immutable"):
        store.mark_reviewed(A, reviewed_by="jdoe", reviewed_at=date(2026, 11, 22), extract={})


def test_archive_keeps_key_seen_and_allows_a_new_live_row(store):
    store.save_draft(entry(A))
    store.archive(A, "superseded by a new PDF")
    assert store.get(A) is None
    assert store.seen(A)  # V-AI-02: archived content still counts as read
    store.save_draft(entry(A, at=datetime(2026, 11, 23, tzinfo=UTC)))  # merged appraisal re-saves under the sha
    assert store.get(A).created_at.day == 23


def test_current_for_loan_prefers_reviewed_then_latest(store):
    store.save_draft(entry(A, at=datetime(2026, 1, 1, tzinfo=UTC)))
    store.save_draft(entry(B, at=datetime(2026, 2, 1, tzinfo=UTC)))
    assert store.current_for_loan("L1", "appraisal").file_sha256 == B
    store.mark_reviewed(A, reviewed_by="x", reviewed_at=date(2026, 1, 2), extract={})
    assert store.current_for_loan("L1", "appraisal").file_sha256 == A
    assert store.current_for_loan("L1", "rent_roll") is None
    assert store.current_for_loan("L2", "appraisal") is None


def test_database_refuses_delete_replace_and_edits(store, db):
    store.save_draft(entry(A))
    store.mark_reviewed(A, reviewed_by="x", reviewed_at=date(2026, 1, 2), extract={})
    with db.connect() as con:
        with pytest.raises(sqlite3.DatabaseError, match="never deleted"):
            con.execute("DELETE FROM extracts")
        with pytest.raises(sqlite3.DatabaseError, match="only draft"):
            con.execute("UPDATE extracts SET entry = '{}' WHERE key = ?", (A,))
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            con.execute("INSERT OR REPLACE INTO extracts (key, doc_type, status, created_at, entry, stored_at) "
                        "VALUES (?, 'appraisal', 'draft', 'x', '{}', 'x')", (A,))
    store.archive(A, "gone")
    with db.connect() as con:
        with pytest.raises(sqlite3.DatabaseError, match="only draft"):
            con.execute("UPDATE extracts SET archive_reason = 'changed' WHERE key = ?", (A,))


def test_import_of_file_store_is_complete_and_idempotent(tmp_path, db):
    folder = tmp_path / "extracts"
    files = FileExtractStore(folder, clock=lambda: TS)
    files.save_draft(entry(A))
    files.save_draft(entry(B, loan=None, doc_type="operating_statement"))
    files.mark_reviewed(B, reviewed_by="automatic", reviewed_at=date(2026, 11, 22), extract={"ok": 1})
    files.save_draft(entry(C))
    files.archive(C, "superseded")
    assert import_extract_files(db, folder) == 3
    assert import_extract_files(db, folder) == 0
    store = SqliteExtractStore(db)
    for key in (A, B):
        assert store.get(key) == files.get(key)
    assert store.get(C) is None and store.seen(C)


def test_import_never_revives_a_key_archived_in_the_database(tmp_path, db):
    folder = tmp_path / "extracts"
    FileExtractStore(folder).save_draft(entry(A))
    import_extract_files(db, folder)
    store = SqliteExtractStore(db, clock=lambda: TS)
    store.archive(A, "superseded")
    assert import_extract_files(db, folder) == 0
    assert store.get(A) is None


def test_extract_store_imports_the_data_roots_files(tmp_path):
    root = tmp_path / "data"
    FileExtractStore(root / "extracts").save_draft(entry(A))
    store = extract_store(root)
    assert store.get(A) is not None
    assert (root / "app.sqlite").exists()
    assert json.loads((root / "extracts" / f"{A}.json").read_text())["file_sha256"] == A  # backup left in place
