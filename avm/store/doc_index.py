"""Document index: path, sha256, doc_type, loan_id for every file under the data root.

The index is rebuildable from the files (``index_documents``). ``doc_type``
uses the C.1 folder layout; it is a wider vocabulary than the contract
``DocType`` enum (which covers mapped tabular files only).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from avm.contracts.checks import is_loan_id
from avm.store.db import Database, utc_now
from avm.store.documents import DocumentStore, sha256_of

_REFERENCE = {"assumptions": "reference_assumptions", "ncreif": "reference_ncreif", "geo": "reference_geo",
              "config": "reference_config"}
_BATCH_INPUTS = {"rent_roll": "rent_roll", "operations": "operations", "osar": "osar"}
_BATCH_FILES = {"manifest.yaml": "manifest", "loans.csv": "loans"}
_OUTPUT_FILES = {"valuations.csv": "valuations_csv", "validation.csv": "validation_csv",
                 "run_manifest.json": "run_manifest", "errors.log": "errors_log"}


def _loan_file(name: str, exts: tuple[str, ...] | None = None) -> str | None:
    """The loan id of ``{loan_id}.{ext}`` (one dot; ``ext`` in ``exts`` when given), else ``None``."""
    stem, dot, ext = name.partition(".")
    if not dot or not ext or "." in ext or not is_loan_id(stem):
        return None
    return stem if exts is None or ext in exts else None


@dataclass(frozen=True)
class Classified:
    doc_type: str
    loan_id: str | None
    batch_label: str | None


def classify(key: str) -> Classified:
    """``doc_type``, ``loan_id`` and batch label of a document key (C.1 layout), read from its path parts (no regular
    expressions, 2026-11-21)."""
    p = key.split("/")
    n = len(p)
    if p[0] == "properties" and n >= 3 and is_loan_id(p[1]):
        loan = p[1]
        if n == 3 and p[2] == "property.yaml":
            return Classified("property_yaml", loan, None)
        if n == 4 and p[2] == "origination":
            name = p[3]
            if name == "appraisal_extract.json":
                return Classified("appraisal_extract", loan, None)
            if name == "extract_review.md":
                return Classified("extract_review", loan, None)
            if len(name) > len(".pdf") and name.endswith(".pdf"):
                return Classified("appraisal", loan, None)
        return Classified("property_other", loan, None)
    if key.startswith("mappings/"):
        rest = key[len("mappings/"):]
        if rest.startswith("_audit/"):
            return Classified("ai_audit", None, None)
        if any(len(rest) > len(x) and rest.endswith(x) for x in (".yaml", ".yml")):
            return Classified("mapping", None, None)
        return Classified("other", None, None)
    if p[0] == "reference" and n >= 3 and p[1] in _REFERENCE:
        return Classified(_REFERENCE[p[1]], None, None)
    if p[0] == "batches" and n >= 3 and p[1]:
        batch, sub = p[1], p[2]
        if n == 3 and sub in _BATCH_FILES:
            return Classified(_BATCH_FILES[sub], None, batch)
        if n == 4 and sub in _BATCH_INPUTS and (loan := _loan_file(p[3])):
            return Classified(_BATCH_INPUTS[sub], loan, batch)
        if n == 4 and sub == "overrides" and (loan := _loan_file(p[3], ("yaml", "yml"))):
            return Classified("override", loan, batch)
        if n >= 5 and sub == "standardized" and is_loan_id(p[3]):
            return Classified("standardized", p[3], batch)
        if sub == "output":
            if n == 5 and p[3] == "bridge":
                if loan := _loan_file(p[4], ("xlsx",)):
                    return Classified("workbook", loan, batch)
                if loan := _loan_file(p[4], ("json",)):
                    return Classified("valuation_json", loan, batch)
            if n == 4 and p[3] in _OUTPUT_FILES:
                return Classified(_OUTPUT_FILES[p[3]], None, batch)
        return Classified("batch_other", None, batch)
    return Classified("other", None, None)


def index_documents(db: Database, store: DocumentStore, prefix: str = "") -> dict[str, int]:
    """Add or refresh index rows for every document under ``prefix``.

    A file whose size and sha256 are unchanged keeps its row. Rows for files
    that no longer exist under the prefix are removed (the index mirrors the
    files). Hashing happens before the short write transaction.
    """
    docs = store.list(prefix)
    with db.read() as con:
        known = {r["path"]: (r["sha256"], r["size"]) for r in con.execute(
            "SELECT path, sha256, size FROM documents WHERE path LIKE ? ESCAPE '\\'",
            (_like_prefix(prefix),))}
    pending: list[tuple[Any, ...]] = []
    unchanged = 0
    for d in docs:
        sha = sha256_of(store, d.key)
        if known.get(d.key) == (sha, d.size):
            unchanged += 1
            continue
        c = classify(d.key)
        pending.append((d.key, sha, d.size, c.doc_type, c.loan_id, c.batch_label, utc_now()))
    gone = sorted(set(known) - {d.key for d in docs})
    with db.write() as con:
        con.executemany(
            "INSERT INTO documents (path, sha256, size, doc_type, loan_id, batch_label, indexed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (path) DO UPDATE SET sha256 = excluded.sha256,"
            " size = excluded.size, doc_type = excluded.doc_type, loan_id = excluded.loan_id,"
            " batch_label = excluded.batch_label, indexed_at = excluded.indexed_at",
            pending,
        )
        con.executemany("DELETE FROM documents WHERE path = ?", [(p,) for p in gone])
    return {"indexed": len(pending), "unchanged": unchanged, "removed": len(gone)}


@dataclass(frozen=True)
class RunFile:
    """One output file a run produced: document key, kind, loan, sha256 and size of the bytes written."""

    path: str
    kind: str
    loan_id: str | None
    sha256: str
    size: int | None = None


def run_file(key: str, sha256: str, size: int | None = None) -> RunFile:
    """A ``RunFile`` for document ``key`` (kind and loan from the C.1 layout, as ``classify``)."""
    c = classify(key)
    return RunFile(path=key, kind=c.doc_type, loan_id=c.loan_id, sha256=sha256, size=size)


def run_files_from_store(store: DocumentStore, prefix: str) -> list[RunFile]:
    """``RunFile`` for every document under ``prefix`` (e.g. ``batches/{label}/output``), hashed now."""
    return [run_file(d.key, sha256_of(store, d.key), d.size) for d in store.list(prefix)]


def _like_prefix(prefix: str) -> str:
    p = prefix.strip("/")
    if not p:
        return "%"
    return p.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def documents(db: Database, *, loan_id: str | None = None, doc_type: str | None = None,
              batch_label: str | None = None) -> list[dict[str, Any]]:
    """Index rows, filtered."""
    where, params = [], []
    for col, val in (("loan_id", loan_id), ("doc_type", doc_type), ("batch_label", batch_label)):
        if val is not None:
            where.append(f"{col} = ?")
            params.append(val)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    with db.read() as con:
        return [dict(r) for r in con.execute(f"SELECT * FROM documents {clause} ORDER BY path", params)]


__all__ = ["Classified", "RunFile", "classify", "documents", "index_documents", "run_file", "run_files_from_store"]
