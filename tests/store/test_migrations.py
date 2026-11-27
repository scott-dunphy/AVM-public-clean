"""Schema migrations: up from empty, idempotent, stepwise; connection settings."""

from __future__ import annotations

import sqlite3

import pytest

from avm.store import Database
from avm.store.db import BUSY_TIMEOUT_MS
from avm.store.migrations import MIGRATIONS, Migration, applied_versions, current_version, migrate

TABLES = {
    "schema_migrations", "library_revisions", "assumption_cells", "assumption_versions", "batches", "runs",
    "valuations", "flags", "documents", "admin_edits",
}  # fmt: skip


def _schema(db: Database) -> list[tuple]:
    with db.read() as con:
        return sorted(tuple(r) for r in con.execute("SELECT type, name, sql FROM sqlite_master"))


def test_up_from_empty(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    assert applied_versions(db) == [m.version for m in MIGRATIONS]
    assert current_version(db) == MIGRATIONS[-1].version
    with db.read() as con:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert TABLES <= names
    assert db.pragma("user_version") == MIGRATIONS[-1].version


def test_migrate_is_idempotent(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    before = _schema(db)
    assert migrate(db) == []
    assert Database(tmp_path / "app.sqlite").path == db.path  # reopening migrates again: no-op
    assert _schema(db) == before
    with db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(MIGRATIONS)


def test_stepwise_upgrade_keeps_data(tmp_path):
    db = Database(tmp_path / "app.sqlite", migrate=False)
    assert migrate(db, target=1) == [1]
    with db.write() as con:
        con.execute("INSERT INTO batches (label, registered_at) VALUES ('2099Q1', 'now')")
    assert migrate(db) == [m.version for m in MIGRATIONS[1:]]
    with db.read() as con:
        assert con.execute("SELECT label FROM batches").fetchone()[0] == "2099Q1"
        idx = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert "ix_valuations_run" in idx


def test_failed_migration_rolls_back(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    bad = (*MIGRATIONS, Migration(len(MIGRATIONS) + 1, "broken", ("CREATE TABLE ok_t (x INT)", "NOT SQL")))
    with pytest.raises(sqlite3.OperationalError):
        migrate(db, migrations=bad)
    assert current_version(db) == MIGRATIONS[-1].version
    with db.read() as con:
        assert con.execute("SELECT name FROM sqlite_master WHERE name = 'ok_t'").fetchone() is None


def test_migration_versions_must_be_ordered(tmp_path):
    db = Database(tmp_path / "app.sqlite", migrate=False)
    with pytest.raises(ValueError):
        migrate(db, migrations=(Migration(2, "x", ()),))


def test_connection_settings(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    assert str(db.pragma("journal_mode")).lower() == "wal"
    assert db.pragma("foreign_keys") == 1
    assert db.pragma("busy_timeout") == BUSY_TIMEOUT_MS


def test_foreign_keys_enforced(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    with pytest.raises(sqlite3.IntegrityError):
        with db.write() as con:
            con.execute("INSERT INTO runs (batch_id, run_key, indexed_at) VALUES (999, 'k', 'now')")


def test_write_rolls_back_on_error(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    with pytest.raises(RuntimeError):
        with db.write() as con:
            con.execute("INSERT INTO batches (label, registered_at) VALUES ('x', 'now')")
            raise RuntimeError("boom")
    with db.read() as con:
        assert con.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0


def test_default_location_is_under_data_root(tmp_path, monkeypatch):
    from avm.store.config import db_path

    monkeypatch.setenv("AVM_DATA_ROOT", str(tmp_path / "root"))
    assert db_path() == tmp_path / "root" / "app.sqlite"
    monkeypatch.setenv("AVM_DB_PATH", str(tmp_path / "elsewhere.sqlite"))
    assert db_path() == tmp_path / "elsewhere.sqlite"
