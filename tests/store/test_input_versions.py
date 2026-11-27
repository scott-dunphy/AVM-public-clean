"""Loan input versions (2026-11-27): versions are time-stamped and reused by sha; a document prepare clears the active one."""

from avm.store import input_versions
from avm.store.db import Database
from avm.store.migrations import migrate


def _db(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    migrate(db)
    return db


def test_versions_are_numbered_stamped_and_an_identical_package_reuses_its_version(tmp_path):
    db = _db(tmp_path)
    a = input_versions.record_version(db, "L1", "aa" * 32, "b1", "2026-09-30")
    b = input_versions.record_version(db, "L1", "bb" * 32, "b1", "2026-09-30")
    again = input_versions.record_version(db, "L1", "aa" * 32, "b1", "2026-09-30")
    assert (a["seq"], b["seq"], again["seq"]) == (1, 2, 1)
    assert a["created_at"] and [v["active"] for v in input_versions.versions(db, "L1")] == [False, True]


def test_a_document_prepare_clears_the_active_version(tmp_path):
    db = _db(tmp_path)
    input_versions.record_version(db, "L1", "aa" * 32, "b1", None)
    assert input_versions.active_version(db, "L1")["seq"] == 1
    input_versions.clear_active(db, "L1")
    assert input_versions.active_version(db, "L1") is None
    assert [v["active"] for v in input_versions.versions(db, "L1")] == [False]
