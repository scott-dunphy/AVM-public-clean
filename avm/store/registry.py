"""Batch and run registry, valuation summaries, flags and the admin edit log.

Rows here index batch outputs (``output/valuations.csv``, ``validation.csv``,
``run_manifest.json``); each keeps the source path and sha256 it came from,
so the tables can be rebuilt from the files (``avm.store.sync``). Valuation
rows and flags are written once per run and never edited by the web app.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from avm.contracts import ValidationFlag, ValuationRow
from avm.store.db import Database, utc_now
from avm.store.doc_index import RunFile
from avm.store.documents import DocumentStore, sha256_of

FILE_CHANGED_MESSAGE = "file changed since run"
"""Shown instead of a link when the file at a run's recorded path no longer has the recorded sha256."""
FILE_MISSING_MESSAGE = "file no longer present"
"""Shown instead of a link when nothing is at a run's recorded path any more."""

VALUATION_SORT_COLUMNS: tuple[str, ...] = (
    "loan_id", "property_name", "property_type", "cbsa_code", "as_of", "status", "value_reconciled",
    "value_cap", "value_dcf", "value_indexed", "change_pct", "ltv", "n_fail", "n_warn",
)  # fmt: skip
"""Columns the valuation list may be sorted by (also the summary columns of the ``valuations`` table).

The table keeps its ``value_low`` / ``value_high`` columns (no migration); they are no longer written (2026-11-21,
the valuation range was removed)."""

_VAL_COLS = (
    "loan_id", "property_name", "property_type", "cbsa_code", "as_of", "status", "value_reconciled",
    "value_cap", "value_dcf", "value_indexed", "change_pct", "ltv", "n_fail", "n_warn", "workbook_path",
)  # fmt: skip


def run_key(label: str, manifest_sha256: str) -> str:
    """Idempotency key of a run: ``{label}:{sha256 of run_manifest.json}``.  ``avm run-batch`` registers with it and
    ``avm.store.sync`` derives it from the files, so the two must agree (a drift would register the run twice)."""
    return f"{label}:{manifest_sha256}"


@dataclass(frozen=True)
class RunFiles:
    """Source files of a run, as document keys with their sha256."""

    manifest_path: str | None = None
    manifest_sha256: str | None = None
    valuations_path: str | None = None
    valuations_sha256: str | None = None
    validation_path: str | None = None
    validation_sha256: str | None = None


class RegistryRepo:
    """Batches, runs, valuations and flags."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------ writes
    def upsert_batch(self, label: str, *, as_of: str | None = None, manifest_path: str | None = None,
                     manifest_sha256: str | None = None) -> int:
        """Register a batch (or refresh its manifest reference). Returns its id."""
        with self.db.write() as con:
            return self._upsert_batch(con, label, as_of, manifest_path, manifest_sha256)

    @staticmethod
    def _upsert_batch(con: sqlite3.Connection, label: str, as_of: str | None, manifest_path: str | None,
                      manifest_sha256: str | None) -> int:
        r = con.execute("SELECT id FROM batches WHERE label = ?", (label,)).fetchone()
        if r is None:
            cur = con.execute(
                "INSERT INTO batches (label, as_of, manifest_path, manifest_sha256, registered_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (label, as_of, manifest_path, manifest_sha256, utc_now()),
            )
            return int(cur.lastrowid)
        con.execute(
            "UPDATE batches SET as_of = COALESCE(?, as_of), manifest_path = COALESCE(?, manifest_path),"
            " manifest_sha256 = COALESCE(?, manifest_sha256) WHERE id = ?",
            (as_of, manifest_path, manifest_sha256, r[0]),
        )
        return int(r[0])

    def register_run(
        self,
        batch_label: str,
        run_key: str,
        *,
        valuations: Iterable[ValuationRow] = (),
        flags: Iterable[ValidationFlag] = (),
        started_at: str | None = None,
        finished_at: str | None = None,
        code_version: str | None = None,
        config_hash: str | None = None,
        counts: Mapping[str, int] | None = None,
        library_revision: int | None = None,
        library_revision_source: str | None = None,
        files: RunFiles = RunFiles(),
        batch_as_of: str | None = None,
        run_files: Iterable[RunFile] = (),
    ) -> tuple[int, bool]:
        """Record a run with its valuation rows and flags. Idempotent by ``run_key``.

        ``run_files``: every output file the run wrote (document key + sha256 of
        the bytes written), so links on this run open what it produced and can
        say when the file at that key was replaced later (``run_file_status``).

        Returns ``(run_id, created)``. A run that is already registered is
        left unchanged (its rows are the record of what was produced).
        """
        valuations = list(valuations)
        flags = list(flags)
        run_files = list(run_files)
        if counts is None:
            c: dict[str, int] = {}
            for v in valuations:
                c[v.status.value] = c.get(v.status.value, 0) + 1
            counts = c
        if library_revision is not None and library_revision_source is None:
            library_revision_source = "registered"
        with self.db.write() as con:
            r = con.execute("SELECT id FROM runs WHERE run_key = ?", (run_key,)).fetchone()
            if r is not None:
                return int(r[0]), False
            batch_id = self._upsert_batch(con, batch_label, batch_as_of, None, None)
            cur = con.execute(
                "INSERT INTO runs (batch_id, run_key, started_at, finished_at, code_version, config_hash,"
                " library_revision, library_revision_source, counts_json, manifest_path, manifest_sha256,"
                " valuations_path, valuations_sha256, validation_path, validation_sha256, indexed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (batch_id, run_key, started_at, finished_at, code_version, config_hash, library_revision,
                 library_revision_source, json.dumps(dict(counts), sort_keys=True), files.manifest_path,
                 files.manifest_sha256, files.valuations_path, files.valuations_sha256, files.validation_path,
                 files.validation_sha256, utc_now()),
            )
            run_id = int(cur.lastrowid)
            for v in valuations:
                d = v.model_dump(mode="json")
                con.execute(
                    f"INSERT INTO valuations (run_id, {', '.join(_VAL_COLS)}, row_json)"
                    f" VALUES (?, {', '.join('?' for _ in _VAL_COLS)}, ?)",
                    (run_id, *[d.get(k) for k in _VAL_COLS], json.dumps(d, sort_keys=True)),
                )
            for i, f in enumerate(flags, start=1):
                con.execute(
                    "INSERT INTO flags (run_id, seq, loan_id, rule_code, severity, message, field, observed,"
                    " threshold, source_file, locator) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (run_id, i, f.loan_id, f.rule_code, f.severity.value, f.message, f.field, f.observed,
                     f.threshold, f.source_file, f.locator),
                )
            con.executemany(
                "INSERT INTO run_files (run_id, path, kind, loan_id, sha256, size) VALUES (?, ?, ?, ?, ?, ?)",
                [(run_id, rf.path, rf.kind, rf.loan_id, rf.sha256, rf.size) for rf in run_files],
            )
        return run_id, True

    # ------------------------------------------------------------ run-scoped output files
    def run_files(self, run_id: int, *, loan_id: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        """Output files recorded for a run: ``path`` (document key), ``kind``, ``loan_id``, ``sha256``, ``size``.

        ``kind`` uses the document-index vocabulary (``workbook``, ``valuation_json``,
        ``valuations_csv``, ``validation_csv``, ``run_manifest``, ``errors_log``).
        Empty for runs registered from files only (``avm.store.sync``), which have no record.
        """
        where, params = ["run_id = ?"], [run_id]
        if loan_id is not None:
            where.append("loan_id = ?")
            params.append(loan_id)
        if kind is not None:
            where.append("kind = ?")
            params.append(kind)
        with self.db.read() as con:
            rows = con.execute(
                f"SELECT path, kind, loan_id, sha256, size FROM run_files WHERE {' AND '.join(where)} ORDER BY path",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def run_file_status(self, run_id: int, store: DocumentStore, *, loan_id: str | None = None,
                        kind: str | None = None) -> list[dict[str, Any]]:
        """``run_files`` plus the file's state now, for links on a run page.

        Adds ``current_sha256`` (``None`` when the file is gone), ``state``
        (``"ok"``, ``"changed"`` or ``"missing"``) and ``message``
        (``None``, ``FILE_CHANGED_MESSAGE`` or ``FILE_MISSING_MESSAGE``).
        A link should open ``path`` only when ``state == "ok"``; otherwise it
        shows ``message`` instead of silently serving a newer run's file.
        """
        out = []
        for rf in self.run_files(run_id, loan_id=loan_id, kind=kind):
            try:
                cur = sha256_of(store, rf["path"])
            except FileNotFoundError:
                cur = None
            state = "missing" if cur is None else ("ok" if cur == rf["sha256"] else "changed")
            rf.update(current_sha256=cur, state=state,
                      message={"ok": None, "changed": FILE_CHANGED_MESSAGE, "missing": FILE_MISSING_MESSAGE}[state])
            out.append(rf)
        return out

    def loan_files(self, run_id: int, loan_id: str, store: DocumentStore) -> dict[str, dict[str, Any] | None]:
        """``{"workbook": status | None, "json": status | None}`` for one loan of a run (``run_file_status`` rows)."""
        rows = {r["kind"]: r for r in self.run_file_status(run_id, store, loan_id=loan_id)}
        return {"workbook": rows.get("workbook"), "json": rows.get("valuation_json")}

    # ------------------------------------------------------------ reads
    def batches(self) -> list[dict[str, Any]]:
        """Batches, newest label first, with run count and the latest run's id and counts."""
        with self.db.read() as con:
            rows = con.execute(
                "SELECT b.*, (SELECT COUNT(*) FROM runs WHERE batch_id = b.id) AS n_runs,"
                " (SELECT MAX(id) FROM runs WHERE batch_id = b.id) AS latest_run_id"
                " FROM batches b ORDER BY b.label DESC"
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["latest_counts"] = {}
                if d["latest_run_id"] is not None:
                    c = con.execute("SELECT counts_json FROM runs WHERE id = ?", (d["latest_run_id"],)).fetchone()
                    d["latest_counts"] = json.loads(c[0] or "{}")
                out.append(d)
        return out

    def batch(self, label: str) -> dict[str, Any] | None:
        with self.db.read() as con:
            r = con.execute("SELECT * FROM batches WHERE label = ?", (label,)).fetchone()
        return None if r is None else dict(r)

    def runs(self, batch_label: str) -> list[dict[str, Any]]:
        with self.db.read() as con:
            rows = con.execute(
                "SELECT r.* FROM runs r JOIN batches b ON b.id = r.batch_id WHERE b.label = ? ORDER BY r.id DESC",
                (batch_label,),
            ).fetchall()
        return [self._run_dict(r) for r in rows]

    @staticmethod
    def _run_dict(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["counts"] = json.loads(d.pop("counts_json") or "{}")
        return d

    def run(self, run_id: int) -> dict[str, Any] | None:
        """Run with its batch label, status counts and flag counts by severity."""
        with self.db.read() as con:
            r = con.execute(
                "SELECT r.*, b.label AS batch_label FROM runs r JOIN batches b ON b.id = r.batch_id WHERE r.id = ?",
                (run_id,),
            ).fetchone()
            if r is None:
                return None
            d = self._run_dict(r)
            d["flag_counts"] = {
                s: n for s, n in con.execute(
                    "SELECT severity, COUNT(*) FROM flags WHERE run_id = ? GROUP BY severity", (run_id,))
            }
            d["n_loans"] = con.execute("SELECT COUNT(*) FROM valuations WHERE run_id = ?", (run_id,)).fetchone()[0]
        return d

    def latest_run_id(self, batch_label: str) -> int | None:
        with self.db.read() as con:
            r = con.execute(
                "SELECT MAX(r.id) FROM runs r JOIN batches b ON b.id = r.batch_id WHERE b.label = ?", (batch_label,)
            ).fetchone()
        return None if r[0] is None else int(r[0])

    def valuations(self, run_id: int, *, property_type: str | None = None, cbsa_code: str | None = None,
                   sort: str = "loan_id", descending: bool = False) -> list[dict[str, Any]]:
        """Summary rows of a run, filtered and sorted (blank values sort last)."""
        if sort not in VALUATION_SORT_COLUMNS:
            raise ValueError(f"cannot sort by {sort!r}")
        where, params = ["run_id = ?"], [run_id]
        if property_type:
            where.append("property_type = ?")
            params.append(property_type)
        if cbsa_code:
            where.append("cbsa_code = ?")
            params.append(cbsa_code)
        order = f"{sort} IS NULL, {sort} {'DESC' if descending else 'ASC'}, loan_id"
        with self.db.read() as con:
            rows = con.execute(
                f"SELECT id, run_id, {', '.join(_VAL_COLS)}, json_extract(row_json, '$.market_rent_source') AS market_rent_source"
                f" FROM valuations WHERE {' AND '.join(where)}"
                f" ORDER BY {order}",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def valuation_rows(self, run_id: int) -> dict[str, dict[str, Any]]:
        """Full ``valuations.csv`` rows of a run, by loan (one query)."""
        with self.db.read() as con:
            return {r[0]: json.loads(r[1]) for r in con.execute(
                "SELECT loan_id, row_json FROM valuations WHERE run_id = ?", (run_id,)) if r[1]}

    def valuation_row(self, run_id: int, loan_id: str) -> dict[str, Any] | None:
        """Full ``valuations.csv`` row of one loan."""
        with self.db.read() as con:
            r = con.execute("SELECT row_json FROM valuations WHERE run_id = ? AND loan_id = ?",
                            (run_id, loan_id)).fetchone()
        return None if r is None else json.loads(r[0])

    def valuation_facets(self, run_id: int) -> dict[str, list[str]]:
        with self.db.read() as con:
            pt = [r[0] for r in con.execute(
                "SELECT DISTINCT property_type FROM valuations WHERE run_id = ? AND property_type IS NOT NULL"
                " ORDER BY 1", (run_id,))]
            cb = [r[0] for r in con.execute(
                "SELECT DISTINCT cbsa_code FROM valuations WHERE run_id = ? AND cbsa_code IS NOT NULL ORDER BY 1",
                (run_id,))]
        return {"property_types": pt, "cbsa_codes": cb}

    def flags(self, run_id: int, *, loan_id: str | None = None, severity: str | None = None) -> list[dict[str, Any]]:
        where, params = ["run_id = ?"], [run_id]
        if loan_id:
            where.append("loan_id = ?")
            params.append(loan_id)
        if severity:
            where.append("severity = ?")
            params.append(severity)
        with self.db.read() as con:
            rows = con.execute(
                f"SELECT * FROM flags WHERE {' AND '.join(where)}"
                " ORDER BY CASE severity WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, loan_id, rule_code, seq",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def flags_by_loan(self, run_id: int) -> list[dict[str, Any]]:
        """Per loan: status and fail/warn/info flag counts."""
        with self.db.read() as con:
            rows = con.execute(
                "SELECT v.loan_id, v.status, v.property_type,"
                " SUM(f.severity = 'fail') AS n_fail, SUM(f.severity = 'warn') AS n_warn,"
                " SUM(f.severity = 'info') AS n_info"
                " FROM valuations v LEFT JOIN flags f ON f.run_id = v.run_id AND f.loan_id = v.loan_id"
                " WHERE v.run_id = ? GROUP BY v.loan_id, v.status, v.property_type ORDER BY v.loan_id",
                (run_id,),
            ).fetchall()
        return [{k: (r[k] or 0) if k.startswith("n_") else r[k] for k in r.keys()} for r in rows]

    def flag_summary(self, run_id: int) -> list[dict[str, Any]]:
        """Per rule code and severity: number of flags and of loans."""
        with self.db.read() as con:
            rows = con.execute(
                "SELECT rule_code, severity, COUNT(*) AS n_flags, COUNT(DISTINCT loan_id) AS n_loans"
                " FROM flags WHERE run_id = ? GROUP BY rule_code, severity"
                " ORDER BY CASE severity WHEN 'fail' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, n_flags DESC, rule_code",
                (run_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def edits(self, entity: str | None = None, entity_id: Any = None, limit: int = 200) -> list[dict[str, Any]]:
        """Admin edit log, newest first."""
        where, params = [], []
        if entity:
            where.append("entity = ?")
            params.append(entity)
        if entity_id is not None:
            where.append("entity_id = ?")
            params.append(str(entity_id))
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self.db.read() as con:
            rows = con.execute(f"SELECT * FROM admin_edits {clause} ORDER BY id DESC LIMIT ?",
                               (*params, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d.pop("detail_json") or "null")
            out.append(d)
        return out


__all__ = [
    "FILE_CHANGED_MESSAGE",
    "FILE_MISSING_MESSAGE",
    "RegistryRepo",
    "RunFile",
    "RunFiles",
    "VALUATION_SORT_COLUMNS",
    "run_key",
]
