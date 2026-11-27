"""MetIQ extracts in the app store (migration 7): the once-only ``ExtractStore`` in SQLite.

``SqliteExtractStore`` keeps the ``avm.ai.stores.ExtractStore`` contract of ``FileExtractStore``:

* ``get`` / ``current_for_loan`` see live rows only; ``seen`` sees live and archived rows, so a key that was
  ever read is never read again (V-AI-02);
* ``save_draft`` never overwrites (``FileExistsError`` when the key has a live row);
* ``mark_reviewed`` moves draft -> reviewed once; ``archive`` keeps the row, marked archived with the reason.

The database triggers enforce the same rules (no delete, no replace, reviewed and archived rows immutable).

``import_extract_files`` copies the JSON files the file store wrote (``{data_root}/extracts/*.json`` and
``_archive/``) into the table, keys verbatim; it is idempotent and runs whenever ``extract_store(root)`` opens the
store, so the database never starts empty and nothing already read is sent to MetIQ again. The JSON files are left
in place as a backup and are no longer written.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from avm.ai.stores import SHA_RX, ExtractEntry
from avm.store.db import Database, utc_now

EXTRACTS_DIR = "extracts"


def _dump(entry: ExtractEntry) -> str:
    return json.dumps(entry.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)


def _load(row: Any) -> ExtractEntry:
    return ExtractEntry.model_validate_json(row["entry"])


def _check_key(key: str) -> str:
    if not SHA_RX.match(key):
        raise ValueError(f"not a sha256: {key!r}")
    return key


class SqliteExtractStore:
    """``ExtractStore`` on the ``extracts`` table.  Never overwrites, never deletes."""

    def __init__(self, db: Database, *, clock=None) -> None:
        self.db = db
        self.clock = clock or (lambda: datetime.now(UTC))

    def get(self, file_sha256: str) -> ExtractEntry | None:
        with self.db.read() as con:
            row = con.execute("SELECT entry FROM extracts WHERE key = ? AND archived_at IS NULL",
                              (_check_key(file_sha256),)).fetchone()
        return _load(row) if row else None

    def seen(self, file_sha256: str) -> bool:
        """Live or archived: an archived row keeps its key, so the once-only gate still holds."""
        with self.db.read() as con:
            return con.execute("SELECT 1 FROM extracts WHERE key = ? LIMIT 1", (_check_key(file_sha256),)).fetchone() \
                is not None

    def entries(self) -> list[ExtractEntry]:
        """Live entries, by key."""
        with self.db.read() as con:
            rows = con.execute("SELECT entry FROM extracts WHERE archived_at IS NULL ORDER BY key").fetchall()
        return [_load(r) for r in rows]

    def current_for_loan(self, loan_id: str, doc_type: str) -> ExtractEntry | None:
        with self.db.read() as con:
            rows = con.execute("SELECT entry FROM extracts WHERE loan_id = ? AND doc_type = ? AND archived_at IS NULL",
                               (loan_id, doc_type)).fetchall()
        hits = [_load(r) for r in rows]
        reviewed = [e for e in hits if e.status == "reviewed"]
        pool = reviewed or hits
        return max(pool, key=lambda e: e.created_at) if pool else None

    def save_draft(self, entry: ExtractEntry) -> None:
        if entry.status != "draft":
            raise ValueError("only drafts are saved by the AI layer")
        key = _check_key(entry.file_sha256)
        with self.db.write() as con:
            if con.execute("SELECT 1 FROM extracts WHERE key = ? AND archived_at IS NULL", (key,)).fetchone():
                raise FileExistsError(f"extract for {key} already stored; never overwritten")
            _insert(con, entry)

    def mark_reviewed(self, file_sha256: str, *, reviewed_by: str, reviewed_at: date,
                      extract: dict[str, Any]) -> ExtractEntry:
        """draft -> reviewed, once.  ``extract`` is the reviewed C.4/C.8b document."""
        key = _check_key(file_sha256)
        if not reviewed_by.strip():
            raise ValueError("reviewed_by is required")
        with self.db.write() as con:
            row = con.execute("SELECT id, entry FROM extracts WHERE key = ? AND archived_at IS NULL", (key,)).fetchone()
            if row is None:
                raise FileNotFoundError(file_sha256)
            cur = _load(row)
            if cur.status == "reviewed":
                raise ValueError(f"extract {file_sha256} already reviewed; immutable")
            new = cur.model_copy(update={"status": "reviewed", "reviewed_by": reviewed_by, "reviewed_at": reviewed_at,
                                         "extract": extract})
            con.execute("UPDATE extracts SET status = 'reviewed', reviewed_by = ?, reviewed_at = ?, entry = ? "
                        "WHERE id = ?", (reviewed_by, reviewed_at.isoformat(), _dump(new), row["id"]))
        return new

    def archive(self, file_sha256: str, reason: str) -> None:
        """Mark the live row archived with the time and reason (never deleted)."""
        key = _check_key(file_sha256)
        ts = self.clock().astimezone(UTC).replace(microsecond=0).isoformat()
        with self.db.write() as con:
            con.execute("UPDATE extracts SET archived_at = ?, archive_reason = ? WHERE key = ? AND archived_at IS NULL",
                        (ts, reason, key))


def _insert(con: Any, entry: ExtractEntry, *, archived_at: str | None = None, reason: str | None = None) -> None:
    con.execute(
        "INSERT INTO extracts (key, doc_type, loan_id, status, ai_run_id, created_at, reviewed_by, reviewed_at, entry, "
        "archived_at, archive_reason, stored_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (entry.file_sha256, entry.doc_type, entry.loan_id, entry.status, entry.ai_run_id,
         entry.created_at.isoformat(), entry.reviewed_by,
         entry.reviewed_at.isoformat() if entry.reviewed_at else None, _dump(entry), archived_at, reason, utc_now()))


def import_extract_files(db: Database, folder: Path | str) -> int:
    """Copy file-store extracts (``{folder}/*.json``, ``{folder}/_archive/*.json``) into ``extracts``.

    Idempotent.  A live file is imported only when its key has no row at all (so a key archived in the database is
    never revived from an old file); an archived file only when no archived row has the same key and time.
    Returns the number of rows added.
    """
    folder = Path(folder)
    if not folder.is_dir():
        return 0
    added = 0
    with db.write() as con:
        for p in sorted(folder.glob("*.json")):
            if not SHA_RX.match(p.stem):
                continue
            if con.execute("SELECT 1 FROM extracts WHERE key = ? LIMIT 1", (p.stem,)).fetchone():
                continue
            _insert(con, ExtractEntry.model_validate_json(p.read_text()))
            added += 1
        arch = folder / "_archive"
        for p in sorted(arch.glob("*.json")) if arch.is_dir() else ():
            data = json.loads(p.read_text())
            meta = data.pop("_archived", None) or {}
            entry = ExtractEntry.model_validate(data)
            at = str(meta.get("at") or "")
            if con.execute("SELECT 1 FROM extracts WHERE key = ? AND archived_at = ?",
                           (entry.file_sha256, at)).fetchone():
                continue
            _insert(con, entry, archived_at=at or utc_now(), reason=str(meta.get("reason") or "archived file"))
            added += 1
    return added


def extract_store(root: Path | str, db_path: Any = None) -> SqliteExtractStore:
    """The data root's extract store (``{data_root}/app.sqlite`` or ``AVM_DB_PATH``), with any file-store extracts
    under ``{root}/extracts/`` imported first."""
    from avm.store.config import db_path as default_db_path

    db = Database(default_db_path(db_path, root))
    import_extract_files(db, Path(root) / EXTRACTS_DIR)
    return SqliteExtractStore(db)


__all__ = ["EXTRACTS_DIR", "SqliteExtractStore", "extract_store", "import_extract_files"]
