"""S9: INSERT OR REPLACE must not rewrite or delete rows of the immutable tables.

REPLACE deletes the conflicting row without firing DELETE triggers (unless recursive_triggers
is on), so migration 4 adds BEFORE INSERT guards. A database already at migration 3, with rows,
gets the guards by migrating forward; nothing about migration 1-3 is edited.
"""

from __future__ import annotations

import sqlite3

import pytest

from avm.store import Database
from avm.store.migrations import MIGRATIONS, applied_versions, current_version, migrate

IMMUTABLE_TABLES = ("library_revisions", "assumption_cells", "assumption_versions", "admin_edits", "run_files")


def _seed(db: Database) -> None:
    with db.write() as con:
        con.execute("INSERT INTO library_revisions (revision, created_at, editor, kind) "
                    "VALUES (1, '2026-11-01T00:00:00', 'seed', 'import')")
        con.execute("INSERT INTO assumption_cells (id, cell_key, field, created_revision) "
                    "VALUES (1, 'k1', 'discount_rate', 1)")
        con.execute("INSERT INTO assumption_versions (id, cell_id, version, revision, base, unit, source, as_of, "
                    "source_quality, editor, created_at) "
                    "VALUES (1, 1, 1, 1, 0.07, 'rate', 'src', '2026-11-01', 3, 'seed', '2026-11-01T00:00:00')")
        con.execute("INSERT INTO admin_edits (id, ts, editor, entity, action) "
                    "VALUES (1, '2026-11-01T00:00:00', 'seed', 'assumption_cell', 'create')")
        con.execute("INSERT INTO batches (id, label, registered_at) VALUES (1, 'B1', '2026-11-01T00:00:00')")
        con.execute("INSERT INTO runs (id, batch_id, run_key, indexed_at) VALUES (1, 1, 'r1', '2026-11-01T00:00:00')")
        con.execute("INSERT INTO run_files (id, run_id, path, kind, loan_id, sha256, size) "
                    "VALUES (1, 1, 'batches/B1/output/bridge/L1.json', 'valuation_json', 'L1', 'ab', 3)")


def _snapshot(db: Database) -> dict[str, list[tuple]]:
    with db.read() as con:
        return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY rowid")] for t in IMMUTABLE_TABLES}


@pytest.fixture
def db_at_v3(tmp_path):
    """A database with rows, migrated to version 3 only (the state of an existing avm_data file)."""
    db = Database(tmp_path / "app.sqlite", migrate=False)
    migrate(db, target=3)
    assert current_version(db) == 3
    _seed(db)
    return db


def test_migration_four_applies_to_existing_rows(db_at_v3):
    before = _snapshot(db_at_v3)
    assert migrate(db_at_v3, target=4) == [4]
    assert applied_versions(db_at_v3) == [1, 2, 3, 4]
    assert _snapshot(db_at_v3) == before


def test_insert_or_replace_refused_on_protected_tables(db_at_v3):
    db = db_at_v3
    migrate(db)
    before = _snapshot(db)
    attempts = [
        "INSERT OR REPLACE INTO assumption_versions (id, cell_id, version, revision, base, unit, source, as_of, "
        "source_quality, editor, created_at) VALUES (1, 1, 9, 1, 0.5, 'rate', 'forged', '2026-11-19', 1, 'mallory', "
        "'2026-11-19T00:00:00')",
        # same (cell_id, version) under a new id: the unique key replaces the original row
        "INSERT OR REPLACE INTO assumption_versions (id, cell_id, version, revision, base, unit, source, as_of, "
        "source_quality, editor, created_at) VALUES (7, 1, 1, 1, 0.5, 'rate', 'forged', '2026-11-19', 1, 'mallory', "
        "'2026-11-19T00:00:00')",
        "INSERT OR REPLACE INTO admin_edits (id, ts, editor, entity, action) "
        "VALUES (1, '2026-11-19T00:00:00', 'mallory', 'x', 'erase')",
        "INSERT OR REPLACE INTO assumption_cells (id, cell_key, field, created_revision) "
        "VALUES (5, 'k1', 'cap_rate', 1)",
        "INSERT OR REPLACE INTO library_revisions (revision, created_at, editor, kind) "
        "VALUES (1, '2026-11-19T00:00:00', 'mallory', 'import')",
        "INSERT OR REPLACE INTO run_files (id, run_id, path, kind, loan_id, sha256, size) "
        "VALUES (1, 1, 'batches/B1/output/bridge/L1.json', 'valuation_json', 'L1', 'ff', 3)",
    ]
    for sql in attempts:
        with db.write() as con, pytest.raises(sqlite3.Error, match="immutable"):
            con.execute(sql)
        assert _snapshot(db) == before, sql


def test_plain_insert_still_adds_new_versions(db_at_v3):
    db = db_at_v3
    migrate(db)
    with db.write() as con:
        for rev in (2, 3):
            con.execute("INSERT INTO library_revisions (revision, created_at, editor, kind) "
                        "VALUES (?, '2026-11-02T00:00:00', 'ed', 'edit')", (rev,))
        con.execute("INSERT INTO assumption_versions (cell_id, version, revision, base, unit, source, as_of, "
                    "source_quality, editor, created_at) "
                    "VALUES (1, 2, 2, 0.075, 'rate', 'src', '2026-11-02', 3, 'ed', '2026-11-02T00:00:00')")
        con.execute("INSERT INTO assumption_versions (cell_id, version, revision, base, unit, source, as_of, "
                    "source_quality, editor, created_at) "
                    "VALUES (1, 3, 3, 0.08, 'rate', 'src', '2026-11-03', 3, 'ed', '2026-11-03T00:00:00')")
    with db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM assumption_versions").fetchone()[0] == 3


def test_fresh_database_has_guards(tmp_path):
    db = Database(tmp_path / "fresh" / "app.sqlite")
    assert current_version(db) == MIGRATIONS[-1].version == 17
    with db.write() as con:
        con.execute("INSERT INTO library_revisions (revision, created_at, editor, kind) "
                    "VALUES (1, '2026-11-01T00:00:00', 'seed', 'import')")
    with db.write() as con, pytest.raises(sqlite3.Error, match="immutable"):
        con.execute("INSERT OR REPLACE INTO library_revisions (revision, created_at, editor, kind) "
                    "VALUES (1, '2026-11-19T00:00:00', 'mallory', 'import')")
