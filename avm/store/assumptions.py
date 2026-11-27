"""Assumption library rows and their versions (C.8 rows, persisted with history).

Model:

* A **cell** is one library row's identity: the C.8 key columns
  ``property_type, subtype, cbsa_code, state, unit_type, quality, field,
  year_index``.
* A **version** holds the values: ``low, base, high, unit, source, as_of,
  source_quality, notes`` plus ``editor``, ``created_at`` and ``reason``.
  Versions are append-only (database triggers refuse UPDATE and DELETE).
* A **revision** is one change set (a CSV import or one admin edit). The
  library "as of revision N" is, for each cell, its latest version with
  ``revision <= N``. A run records the revision it used, so an old run keeps
  showing the values it was valued with after later edits.

Batch runs (``avm run-batch``, WP9) read the library from here, never from
``assumptions.csv``: ``pinned(revision)`` fixes one revision (default the
latest) and returns ``(n, AssumptionRow)`` pairs for
``AssumptionLibrary(rows, catalog)`` plus the sha256 of the C.8 export, and
the runner writes both into ``run_manifest.json``. ``assumptions.csv`` is
the seed for an empty store and the standalone reference path
(``avm.reference.library.default_library``).
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import yaml
from pydantic import ValidationError

from avm.contracts import AssumptionRow, Direction, FieldCatalog
from avm.contracts.base import sha256_hex
from avm.store.db import Database, utc_now
from avm.store.documents import DocumentStore, read_text, sha256_of

KEY_COLUMNS: tuple[str, ...] = (
    "property_type", "subtype", "cbsa_code", "state", "unit_type", "quality", "field", "year_index",
)  # fmt: skip
VALUE_COLUMNS: tuple[str, ...] = ("low", "base", "high", "unit", "source", "as_of", "source_quality", "notes")
CSV_COLUMNS: tuple[str, ...] = KEY_COLUMNS + VALUE_COLUMNS
"""Column order of ``reference/assumptions/assumptions.csv`` (C.8)."""

ASSUMPTIONS_KEY = "reference/assumptions/assumptions.csv"
CATALOG_KEY = "reference/assumptions/field_catalog.yaml"

HOUSE = "__house__"
"""Grid filter value for rows with a blank ``property_type`` (house defaults)."""
NO_CBSA = "__none__"
"""Grid filter value for rows with a blank ``cbsa_code``."""


class LibraryEditError(ValueError):
    """An edit was refused (invalid values, unknown field, out of bounds)."""


class StaleVersionError(LibraryEditError):
    """The edit was based on a version that is no longer the latest."""


@dataclass(frozen=True)
class ImportResult:
    revision: int | None
    created: int
    updated: int
    unchanged: int


def _s(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "value"):
        return str(v.value)
    return str(v)


def cell_key(row: Mapping[str, Any] | AssumptionRow) -> str:
    """Stable text key of a cell from its C.8 key columns."""
    get = row.get if isinstance(row, Mapping) else (lambda k: getattr(row, k))
    return "|".join(_s(get(k)) for k in KEY_COLUMNS)


def _values(row: AssumptionRow) -> tuple[Any, ...]:
    return (
        row.low, row.base, row.high, row.unit.value, row.source, row.as_of.isoformat(), row.source_quality, row.notes,
    )  # fmt: skip


def _row_values(r: sqlite3.Row) -> tuple[Any, ...]:
    return tuple(r[c] for c in VALUE_COLUMNS)


def load_catalog(store: DocumentStore, key: str = CATALOG_KEY) -> FieldCatalog:
    """``field_catalog.yaml`` read through the document store."""
    return FieldCatalog.from_yaml_dict(yaml.safe_load(read_text(store, key)) or {})


def _check_editor_reason(editor: str, reason: str) -> None:
    if not editor or not editor.strip():
        raise LibraryEditError("editor is required")
    if not reason or len(reason.strip()) < 3:
        raise LibraryEditError("reason is required")


def _row_from_record(r: Mapping[str, Any]) -> AssumptionRow:
    data = {k: r[k] for k in CSV_COLUMNS}
    return AssumptionRow.model_validate(data)


class AssumptionRepo:
    """Repository for the versioned assumption library."""

    def __init__(self, db: Database, catalog: FieldCatalog | None = None) -> None:
        self.db = db
        self.catalog = catalog

    # ------------------------------------------------------------ validation
    def validate(self, data: Mapping[str, Any]) -> AssumptionRow:
        """Build an ``AssumptionRow`` and apply the library's own load checks."""
        try:
            row = AssumptionRow.model_validate(dict(data))
        except ValidationError as e:
            msgs = "; ".join(f"{'.'.join(str(p) for p in err['loc']) or 'row'}: {err['msg']}" for err in e.errors())
            raise LibraryEditError(msgs) from None
        if row.low is not None and row.low > row.base or row.high is not None and row.high < row.base:
            raise LibraryEditError("need low <= base <= high")
        if not row.source.strip():
            raise LibraryEditError("source is required")
        if self.catalog is not None:
            entry = self.catalog.fields.get(row.field)
            if entry is None:
                raise LibraryEditError(f"field {row.field!r} is not in field_catalog.yaml")
            if entry.bounds is not None:
                lo, hi = entry.bounds
                for name in ("low", "base", "high"):
                    v = getattr(row, name)
                    if v is not None and not (lo <= v <= hi):
                        raise LibraryEditError(f"{name} {v} is outside the catalog bounds [{lo}, {hi}] for {row.field}")
            if row.year_index is not None and not entry.schedule:
                raise LibraryEditError(f"field {row.field!r} is not a schedule; year_index must be blank")
        return row

    def direction(self, field: str) -> str:
        """Quality-positioning direction of a field from the catalog (``none`` if unknown)."""
        if self.catalog is None or field not in self.catalog.fields:
            return Direction.NONE.value
        return self.catalog.fields[field].direction.value

    # ------------------------------------------------------------ writes
    @staticmethod
    def _new_revision(con: sqlite3.Connection, editor: str, kind: str, note: str | None,
                      source_path: str | None = None, source_sha256: str | None = None) -> int:
        cur = con.execute(
            "INSERT INTO library_revisions (created_at, editor, kind, note, source_path, source_sha256)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (utc_now(), editor, kind, note, source_path, source_sha256),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _insert_cell(con: sqlite3.Connection, row: AssumptionRow, revision: int) -> int:
        cur = con.execute(
            "INSERT INTO assumption_cells (cell_key, property_type, subtype, cbsa_code, state, unit_type, quality,"
            " field, year_index, created_revision) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cell_key(row), _s(row.property_type) or None, row.subtype, row.cbsa_code, row.state, row.unit_type,
             row.quality, row.field, row.year_index, revision),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _insert_version(con: sqlite3.Connection, cell_id: int, version: int, revision: int, row: AssumptionRow,
                        editor: str, reason: str | None) -> int:
        cur = con.execute(
            "INSERT INTO assumption_versions (cell_id, version, revision, low, base, high, unit, source, as_of,"
            " source_quality, notes, editor, created_at, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cell_id, version, revision, *_values(row), editor, utc_now(), reason),
        )
        return int(cur.lastrowid)

    @staticmethod
    def _log(con: sqlite3.Connection, editor: str, entity: str, entity_id: Any, action: str,
             detail: Mapping[str, Any] | None, reason: str | None) -> None:
        con.execute(
            "INSERT INTO admin_edits (ts, editor, entity, entity_id, action, detail_json, reason)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (utc_now(), editor, entity, None if entity_id is None else str(entity_id), action,
             json.dumps(detail, sort_keys=True, default=str) if detail is not None else None, reason),
        )

    def import_rows(self, rows: Iterable[AssumptionRow], *, editor: str, note: str | None = None,
                    source_path: str | None = None, source_sha256: str | None = None) -> ImportResult:
        """Add a version for every new or changed row; unchanged rows are skipped.

        Creates one revision when anything changed, none otherwise (so a
        repeated import is a no-op). Cells missing from ``rows`` keep their
        latest version.
        """
        rows = list(rows)
        seen: dict[str, AssumptionRow] = {}
        for r in rows:
            k = cell_key(r)
            if k in seen:
                raise LibraryEditError(f"duplicate library row for key {k}")
            seen[k] = self.validate(r.model_dump()) if self.catalog is not None else r
        created = updated = unchanged = 0
        revision: int | None = None
        with self.db.write() as con:
            current = {
                rec["cell_key"]: rec
                for rec in con.execute(
                    "SELECT c.id AS cell_id, c.cell_key, v.* FROM assumption_cells c"
                    " JOIN assumption_versions v ON v.cell_id = c.id"
                    " WHERE v.version = (SELECT MAX(version) FROM assumption_versions WHERE cell_id = c.id)"
                )
            }
            for k, r in seen.items():
                cur = current.get(k)
                if cur is not None and _row_values(cur) == _values(r):
                    unchanged += 1
                    continue
                if revision is None:
                    revision = self._new_revision(con, editor, "import", note, source_path, source_sha256)
                if cur is None:
                    cell_id = self._insert_cell(con, r, revision)
                    self._insert_version(con, cell_id, 1, revision, r, editor, note)
                    created += 1
                else:
                    self._insert_version(con, cur["cell_id"], cur["version"] + 1, revision, r, editor, note)
                    updated += 1
            if revision is not None:
                self._log(con, editor, "library", revision, "import",
                          {"source_path": source_path, "source_sha256": source_sha256,
                           "created": created, "updated": updated, "unchanged": unchanged}, note)
        return ImportResult(revision, created, updated, unchanged)

    def import_csv(self, store: DocumentStore, key: str = ASSUMPTIONS_KEY, *, editor: str,
                   note: str | None = None) -> ImportResult:
        """Import a C.8 CSV read through the document store (records its key and sha256)."""
        text = read_text(store, key)
        rows: list[AssumptionRow] = []
        reader = csv.DictReader(io.StringIO(text))
        for raw in reader:
            if all((v is None or str(v).strip() == "") for v in raw.values()):
                continue
            clean = {(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in raw.items() if k}
            try:
                rows.append(AssumptionRow.model_validate(clean))
            except ValidationError as e:
                raise LibraryEditError(f"{key} row {reader.line_num}: {e}") from None
        return self.import_rows(rows, editor=editor, note=note or f"import {key}", source_path=key,
                                source_sha256=sha256_of(store, key))

    def edit(self, cell_id: int, values: Mapping[str, Any], *, editor: str, reason: str,
             expected_version: int | None = None) -> dict[str, Any]:
        """Write a new version of a cell. The previous versions are never changed.

        ``values`` holds any of ``low, base, high, unit, source, as_of,
        source_quality, notes``; omitted keys keep the latest version's value.
        ``expected_version`` (optional) refuses the edit if someone else wrote
        a newer version first.
        """
        _check_editor_reason(editor, reason)
        unknown = set(values) - set(VALUE_COLUMNS)
        if unknown:
            raise LibraryEditError(f"not editable: {sorted(unknown)}")
        with self.db.write() as con:
            cur = con.execute(
                "SELECT c.*, v.version, v.low, v.base, v.high, v.unit, v.source, v.as_of, v.source_quality, v.notes"
                " FROM assumption_cells c JOIN assumption_versions v ON v.cell_id = c.id"
                " WHERE c.id = ? ORDER BY v.version DESC LIMIT 1",
                (cell_id,),
            ).fetchone()
            if cur is None:
                raise KeyError(cell_id)
            if expected_version is not None and cur["version"] != expected_version:
                raise StaleVersionError(
                    f"cell {cell_id} is at version {cur['version']}, not {expected_version}; reload and retry"
                )
            data = {k: cur[k] for k in CSV_COLUMNS}
            data.update({k: (None if isinstance(v, str) and v.strip() == "" and k in ("low", "high", "notes") else v)
                         for k, v in values.items()})
            row = self.validate(data)
            if _values(row) == _row_values(cur):
                raise LibraryEditError("no change: the values equal the latest version")
            revision = self._new_revision(con, editor.strip(), "edit", reason.strip())
            version = cur["version"] + 1
            vid = self._insert_version(con, cell_id, version, revision, row, editor.strip(), reason.strip())
            self._log(con, editor.strip(), "assumption_cell", cell_id, "new_version",
                      {"version": version, "revision": revision,
                       "before": dict(zip(VALUE_COLUMNS, _row_values(cur))),
                       "after": dict(zip(VALUE_COLUMNS, _values(row)))}, reason.strip())
        return {"cell_id": cell_id, "version_id": vid, "version": version, "revision": revision}

    def add_cell(self, data: Mapping[str, Any], *, editor: str, reason: str) -> dict[str, Any]:
        """Create a new library row (e.g. a CBSA-specific row) at version 1."""
        _check_editor_reason(editor, reason)
        row = self.validate(data)
        with self.db.write() as con:
            if con.execute("SELECT 1 FROM assumption_cells WHERE cell_key = ?", (cell_key(row),)).fetchone():
                raise LibraryEditError("a row with these key columns already exists; edit it instead")
            revision = self._new_revision(con, editor.strip(), "edit", reason.strip())
            cell_id = self._insert_cell(con, row, revision)
            vid = self._insert_version(con, cell_id, 1, revision, row, editor.strip(), reason.strip())
            self._log(con, editor.strip(), "assumption_cell", cell_id, "create",
                      {"key": cell_key(row), "after": dict(zip(VALUE_COLUMNS, _values(row)))}, reason.strip())
        return {"cell_id": cell_id, "version_id": vid, "version": 1, "revision": revision}

    # ------------------------------------------------------------ reads
    def latest_revision(self) -> int | None:
        with self.db.read() as con:
            r = con.execute("SELECT MAX(revision) FROM library_revisions").fetchone()[0]
        return None if r is None else int(r)

    def revisions(self) -> list[dict[str, Any]]:
        with self.db.read() as con:
            return [dict(r) for r in con.execute("SELECT * FROM library_revisions ORDER BY revision DESC")]

    def _at(self, con: sqlite3.Connection, revision: int | None, where: str = "", params: tuple = ()) -> list[sqlite3.Row]:
        rev = revision if revision is not None else (con.execute("SELECT MAX(revision) FROM library_revisions").fetchone()[0] or 0)
        sql = (
            "SELECT c.id AS cell_id, c.property_type, c.subtype, c.cbsa_code, c.state, c.unit_type, c.quality,"
            " c.field, c.year_index, v.id AS version_id, v.version, v.revision, v.low, v.base, v.high, v.unit,"
            " v.source, v.as_of, v.source_quality, v.notes, v.editor, v.created_at, v.reason,"
            " (SELECT MAX(version) FROM assumption_versions WHERE cell_id = c.id) AS latest_version"
            " FROM assumption_cells c JOIN assumption_versions v ON v.cell_id = c.id"
            " WHERE v.version = (SELECT MAX(version) FROM assumption_versions"
            "                    WHERE cell_id = c.id AND revision <= ?)"
            f" {where}"
            " ORDER BY c.id"  # insertion order = order of the imported CSV
        )
        return list(con.execute(sql, (rev, *params)))

    def grid(self, property_type: str | None = None, cbsa_code: str | None = None,
             field: str | None = None, revision: int | None = None) -> list[dict[str, Any]]:
        """Library rows as of ``revision`` (default latest), filtered.

        ``property_type`` / ``cbsa_code``: a value, ``HOUSE`` / ``NO_CBSA``
        for blank, or ``None`` for any.
        """
        where, params = [], []
        if property_type == HOUSE:
            where.append("c.property_type IS NULL")
        elif property_type:
            where.append("c.property_type = ?")
            params.append(property_type)
        if cbsa_code == NO_CBSA:
            where.append("c.cbsa_code IS NULL")
        elif cbsa_code:
            where.append("c.cbsa_code = ?")
            params.append(cbsa_code)
        if field:
            where.append("c.field = ?")
            params.append(field)
        clause = ("AND " + " AND ".join(where)) if where else ""
        with self.db.read() as con:
            rows = self._at(con, revision, clause, tuple(params))
        out = []
        for r in rows:
            d = dict(r)
            d["direction"] = self.direction(d["field"])
            out.append(d)
        return out

    def cell(self, cell_id: int) -> dict[str, Any] | None:
        with self.db.read() as con:
            r = con.execute("SELECT * FROM assumption_cells WHERE id = ?", (cell_id,)).fetchone()
        return None if r is None else dict(r)

    def history(self, cell_id: int) -> list[dict[str, Any]]:
        """Every version of a cell, newest first."""
        with self.db.read() as con:
            return [dict(r) for r in con.execute(
                "SELECT * FROM assumption_versions WHERE cell_id = ? ORDER BY version DESC", (cell_id,))]

    def facets(self) -> dict[str, list[str]]:
        """Distinct property types, CBSA codes and fields (for the grid filters)."""
        with self.db.read() as con:
            pt = [r[0] for r in con.execute(
                "SELECT DISTINCT property_type FROM assumption_cells WHERE property_type IS NOT NULL ORDER BY 1")]
            cb = [r[0] for r in con.execute(
                "SELECT DISTINCT cbsa_code FROM assumption_cells WHERE cbsa_code IS NOT NULL ORDER BY 1")]
            fl = [r[0] for r in con.execute("SELECT DISTINCT field FROM assumption_cells ORDER BY 1")]
        return {"property_types": pt, "cbsa_codes": cb, "fields": fl}

    def rows_at(self, revision: int | None = None) -> list[tuple[int, AssumptionRow]]:
        """``(n, AssumptionRow)`` for every cell as of ``revision``; ``n`` = CSV row number of the export."""
        with self.db.read() as con:
            rows = self._at(con, revision)
        return [(i, _row_from_record(r)) for i, r in enumerate(rows, start=2)]

    def export_csv_text(self, revision: int | None = None) -> str:
        """The library as of ``revision`` in the C.8 CSV layout."""
        return _csv_text(self.rows_at(revision))

    # ------------------------------------------------------------ batch read path (WP9)
    def pinned(self, revision: int | None = None) -> "PinnedLibrary":
        """The library at one concrete revision, for a batch run.

        ``revision=None`` pins the latest revision *now*, so the run uses one
        fixed number from start to end even if an admin edits meanwhile.
        Raises ``LookupError`` when the library is empty or ``revision`` is unknown.
        """
        with self.db.read() as con:
            latest = con.execute("SELECT MAX(revision) FROM library_revisions").fetchone()[0]
            if latest is None:
                raise LookupError("the assumption library in the store is empty (seed it first)")
            rev = int(latest) if revision is None else int(revision)
            if con.execute("SELECT 1 FROM library_revisions WHERE revision = ?", (rev,)).fetchone() is None:
                raise LookupError(f"library revision {rev} does not exist (latest is {latest})")
            rows = [(i, _row_from_record(r)) for i, r in enumerate(self._at(con, rev), start=2)]
        text = _csv_text(rows)
        return PinnedLibrary(revision=rev, rows=tuple(rows),
                             csv_sha256=sha256_hex(text))


@dataclass(frozen=True)
class PinnedLibrary:
    """Library rows as of one revision (``rows`` feed ``AssumptionLibrary(rows, catalog)``).

    ``csv_sha256`` is the sha256 of ``export_csv_text(revision)``; the batch
    runner writes it and ``revision`` into ``run_manifest.json``
    (``reference_vintages.assumptions_revision`` / ``assumptions_sha256``).
    """

    revision: int
    rows: tuple[tuple[int, AssumptionRow], ...]
    csv_sha256: str


def _csv_text(rows: Iterable[tuple[int, AssumptionRow]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for _, row in rows:
        d = row.model_dump(mode="json")
        w.writerow(["" if d[c] is None else (repr(d[c]) if isinstance(d[c], float) else d[c]) for c in CSV_COLUMNS])
    return buf.getvalue()


__all__ = [
    "ASSUMPTIONS_KEY",
    "AssumptionRepo",
    "CATALOG_KEY",
    "CSV_COLUMNS",
    "HOUSE",
    "ImportResult",
    "KEY_COLUMNS",
    "LibraryEditError",
    "NO_CBSA",
    "PinnedLibrary",
    "StaleVersionError",
    "VALUE_COLUMNS",
    "cell_key",
    "load_catalog",
]
