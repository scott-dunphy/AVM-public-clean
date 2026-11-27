"""SQLite connections for the app store (PLAN Addendum item 4).

Every connection is opened by ``Database.connect()``:

* the synced-folder rule is checked before the file is created or opened;
* ``foreign_keys = ON`` and ``busy_timeout`` are set on each connection
  (both are per-connection settings in SQLite);
* the database is put in WAL mode (persistent, set once);
* the connection is in autocommit mode, so transactions are explicit:
  ``with db.write() as con:`` runs ``BEGIN IMMEDIATE ... COMMIT`` (one
  writer at a time; keep the block short), ``with db.read() as con:``
  is a plain read.

Plain SQL only (no ORM), so a later move to Postgres stays possible.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from avm.store.config import check_not_synced, db_path

BUSY_TIMEOUT_MS = 5000


def utc_now() -> str:
    """ISO-8601 UTC timestamp with seconds (the store's timestamp format)."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class Database:
    """Handle on one SQLite file. Cheap to create; opens a connection per operation."""

    def __init__(self, path: str | os.PathLike[str] | None = None, *, migrate: bool = True) -> None:
        self.path = Path(db_path(path))
        check_not_synced(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as con:
            con.execute("PRAGMA journal_mode = WAL")
        if migrate:
            from avm.store.migrations import migrate as _migrate

            _migrate(self)

    def _open(self) -> sqlite3.Connection:
        check_not_synced(self.path)
        con = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_MS / 1000, autocommit=True, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        return con

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A configured connection (autocommit; caller controls transactions)."""
        con = self._open()
        try:
            yield con
        finally:
            con.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Connection for reads."""
        with self.connect() as con:
            yield con

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """``BEGIN IMMEDIATE`` ... ``COMMIT`` (rollback on error). Keep the block short."""
        with self.connect() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
            except BaseException:
                con.execute("ROLLBACK")
                raise
            con.execute("COMMIT")

    def pragma(self, name: str) -> object:
        """Value of a pragma on a fresh connection (for checks and tests)."""
        with self.connect() as con:
            return con.execute(f"PRAGMA {name}").fetchone()[0]


__all__ = ["BUSY_TIMEOUT_MS", "Database", "utc_now"]
