"""App store (PLAN Addendum 2026-11-19): SQLite app state and document access.

* ``Database`` (``db``): connections with WAL, foreign keys, busy timeout and
  short ``BEGIN IMMEDIATE`` write transactions; refuses synced folders.
* ``migrations``: versioned schema.
* ``AssumptionRepo``: assumption library rows and immutable versions.
* ``RegistryRepo``: batches, runs, valuation summaries, flags, admin edit log.
* ``doc_index``: document index (path, sha256, doc_type, loan_id).
* ``DocumentStore`` / ``LocalFolder``: the only way to read documents.
* ``sync``: rebuild registry rows from batch output files.
"""

from __future__ import annotations

from avm.store.assumptions import AssumptionRepo, LibraryEditError, StaleVersionError, load_catalog
from avm.store.config import SyncedFolderError, check_not_synced, data_root, db_path
from avm.store.db import Database
from avm.store.documents import DocumentInfo, DocumentKeyError, DocumentStore, LocalFolder
from avm.store.registry import RegistryRepo

__all__ = [
    "AssumptionRepo",
    "Database",
    "DocumentInfo",
    "DocumentKeyError",
    "DocumentStore",
    "LibraryEditError",
    "LocalFolder",
    "RegistryRepo",
    "StaleVersionError",
    "SyncedFolderError",
    "check_not_synced",
    "data_root",
    "db_path",
    "load_catalog",
]
