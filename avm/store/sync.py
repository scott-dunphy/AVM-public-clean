"""Rebuild the registry tables from batch output files (read through a ``DocumentStore``).

``sync_batch(label)`` reads ``batches/{label}/manifest.yaml`` (optional),
``output/run_manifest.json`` (optional), ``output/valuations.csv`` and
``output/validation.csv`` and registers one run. The run key is the batch
label plus the sha256 of the run manifest (or of the two CSVs when there is
no manifest), so syncing again is a no-op and a re-run of the batch becomes a
new run.

Library revision of a run, in order:
1. ``run_manifest.json`` ``reference_vintages.assumptions_revision``;
2. ``reference_vintages.assumptions_sha256`` matching an imported or
   exported revision's ``source_sha256``;
3. otherwise the latest revision at sync time, marked ``inferred``.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from typing import Any

import yaml
from pydantic import ValidationError

from avm.contracts import VALIDATION_CSV_COLUMNS, ValidationFlag, ValuationRow
from avm.store.db import Database
from avm.store.documents import DocumentStore, exists, read_bytes
from avm.reporting.portfolio_csv import unguard_text
from avm.store.registry import RegistryRepo, RunFiles, run_key


@dataclass
class SyncResult:
    batch_label: str
    run_id: int | None = None
    created: bool = False
    n_valuations: int = 0
    n_flags: int = 0
    skipped: list[str] = field(default_factory=list)


def _csv_dicts(data: bytes) -> list[dict[str, Any]]:
    text = data.decode("utf-8-sig")
    out = []
    for raw in csv.DictReader(io.StringIO(text)):
        if all((v is None or str(v).strip() == "") for v in raw.values()):
            continue
        out.append({(k or "").strip(): (None if v is None or str(v).strip() == "" else str(v).strip())
                    for k, v in raw.items() if k})
    return out


def _unguarded(row: dict[str, Any]) -> dict[str, Any]:
    """Text cells with the CSV-injection apostrophe removed (``portfolio_csv.guard_text`` added it on write)."""
    return {k: (unguard_text(v) if isinstance(v, str) else v) for k, v in row.items()}


def batch_labels(store: DocumentStore) -> list[str]:
    """Labels of batches that have an ``output/valuations.csv``."""
    labels = set()
    for d in store.list("batches"):
        parts = d.key.split("/")
        if len(parts) == 4 and parts[2] == "output" and parts[3] == "valuations.csv":
            labels.add(parts[1])
    return sorted(labels)


def _library_revision(db: Database, vintages: dict[str, Any]) -> tuple[int | None, str | None]:
    rev = vintages.get("assumptions_revision")
    if rev not in (None, ""):
        try:
            return int(rev), "manifest"
        except (TypeError, ValueError):
            pass
    with db.read() as con:
        sha = vintages.get("assumptions_sha256")
        if sha:
            r = con.execute("SELECT MAX(revision) FROM library_revisions WHERE source_sha256 = ?", (sha,)).fetchone()
            if r[0] is not None:
                return int(r[0]), "manifest"
        latest = con.execute("SELECT MAX(revision) FROM library_revisions").fetchone()[0]
    return (None, None) if latest is None else (int(latest), "inferred")


def sync_batch(db: Database, store: DocumentStore, label: str) -> SyncResult:
    """Register the run found in ``batches/{label}/output``. Idempotent."""
    res = SyncResult(label)
    base = f"batches/{label}"
    vkey, fkey, mkey = f"{base}/output/valuations.csv", f"{base}/output/validation.csv", f"{base}/output/run_manifest.json"
    if not exists(store, vkey):
        res.skipped.append(f"{vkey} not found")
        return res
    vbytes = read_bytes(store, vkey)
    fbytes = read_bytes(store, fkey) if exists(store, fkey) else b""
    mbytes = read_bytes(store, mkey) if exists(store, mkey) else b""

    batch_as_of = None
    bm = f"{base}/manifest.yaml"
    if exists(store, bm):
        try:
            man = yaml.safe_load(read_bytes(store, bm)) or {}
            batch_as_of = str(man.get("as_of")) if man.get("as_of") else None
            RegistryRepo(db).upsert_batch(label, as_of=batch_as_of, manifest_path=bm,
                                          manifest_sha256=hashlib.sha256(read_bytes(store, bm)).hexdigest())
        except yaml.YAMLError as e:
            res.skipped.append(f"{bm}: {e}")

    meta: dict[str, Any] = {}
    if mbytes:
        try:
            meta = json.loads(mbytes.decode("utf-8"))
        except ValueError as e:
            res.skipped.append(f"{mkey}: {e}")
    vsha, fsha = hashlib.sha256(vbytes).hexdigest(), hashlib.sha256(fbytes).hexdigest() if fbytes else None
    msha = hashlib.sha256(mbytes).hexdigest() if mbytes else None
    key = run_key(label, msha or hashlib.sha256((vsha + (fsha or '')).encode()).hexdigest())

    vals: list[ValuationRow] = []
    bad_vals = 0
    for i, row in enumerate(_csv_dicts(vbytes), start=2):
        row = _unguarded(row)
        try:
            # blank cells are left out so the model's defaults apply (``n_fail`` etc. default to 0)
            vals.append(ValuationRow.model_validate({k: v for k, v in row.items() if v is not None}))
        except ValidationError as e:
            bad_vals += 1
            res.skipped.append(f"{vkey} row {i}: {e.errors()[0]['msg']}")
    flags: list[ValidationFlag] = []
    bad_flags = 0
    for i, row in enumerate(_csv_dicts(fbytes) if fbytes else [], start=2):
        row = _unguarded(row)
        try:
            flags.append(ValidationFlag.model_validate({k: row.get(k) for k in VALIDATION_CSV_COLUMNS}))
        except ValidationError as e:
            bad_flags += 1
            res.skipped.append(f"{fkey} row {i}: {e.errors()[0]['msg']}")
    if bad_vals or bad_flags:
        # a run registered without some of its rows would be permanently short of them: the same sync is then a no-op
        # (the run key is the manifest's sha), so nothing is registered until the files read cleanly (2026-11-25 review)
        res.skipped.append(f"not registered: {bad_vals} valuations row(s) and {bad_flags} validation row(s) failed "
                           "validation; fix the files and sync again")
        return res

    rev, rev_src = _library_revision(db, meta.get("reference_vintages") or {})
    counts = meta.get("counts") if isinstance(meta.get("counts"), dict) else None
    run_id, created = RegistryRepo(db).register_run(
        label, key, valuations=vals, flags=flags,
        started_at=meta.get("started_at"), finished_at=meta.get("finished_at"),
        code_version=meta.get("code_version"), config_hash=meta.get("config_hash"),
        counts=counts, library_revision=rev, library_revision_source=rev_src, batch_as_of=batch_as_of,
        files=RunFiles(mkey if mbytes else None, msha, vkey, vsha, fkey if fbytes else None, fsha),
    )
    res.run_id, res.created, res.n_valuations, res.n_flags = run_id, created, len(vals), len(flags)
    return res


def sync_all(db: Database, store: DocumentStore) -> list[SyncResult]:
    """``sync_batch`` for every batch with outputs."""
    return [sync_batch(db, store, label) for label in batch_labels(store)]


__all__ = ["SyncResult", "batch_labels", "sync_all", "sync_batch"]
