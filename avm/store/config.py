"""Where the app store lives, and the synced-folder safety rule (PLAN Addendum 2026-11-19, item 3).

* Data root: ``$AVM_DATA_ROOT``, else ``avm_data`` under the project folder.
* Database: ``$AVM_DB_PATH``, else ``{data_root}/app.sqlite``.
* A database path under a sync client's folder (OneDrive, SharePoint, Dropbox,
  iCloud, Google Drive, macOS ``CloudStorage``) is refused unless
  ``AVM_ALLOW_SYNCED_DB=1``. Sync clients cannot lock an open SQLite file and
  can corrupt it; production keeps the database on the server's local disk.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from avm.reference._io import DATA_ROOT_ENV, PROJECT_ROOT, data_root  # the one data-root rule (explicit, env, project)

DB_PATH_ENV = "AVM_DB_PATH"
ALLOW_SYNCED_ENV = "AVM_ALLOW_SYNCED_DB"
DB_FILENAME = "app.sqlite"


SYNC_MARKERS: tuple[str, ...] = (
    "onedrive",
    "sharepoint",
    "dropbox",
    "icloud",  # also matches "iCloud Drive", "iCloudDrive"
    "mobile documents",  # ~/Library/Mobile Documents (iCloud Drive on macOS)
    "com~apple~clouddocs",
    "cloudstorage",  # ~/Library/CloudStorage/{OneDrive-*,Dropbox,GoogleDrive-*}
    "google drive",
    "googledrive",
)
"""Lower-case substrings of a path component that mark a synced folder."""

SHAREPOINT_DEFAULT_LIBRARIES: tuple[str, ...] = ("documents", "shared documents")
"""Default SharePoint library names. OneDrive syncs a library to ``<Tenant>\\<Site> - <Library>``, which names no marker."""



def _site_library(part: str) -> str | None:
    """The ``<Library>`` of a ``<Site> - <Library>`` folder name, without a ``" (n)"`` duplicate suffix; else ``None``.

    The last ``" - "`` splits site and library (both non-empty), as OneDrive names a synced SharePoint library."""
    site, sep, library = part.rpartition(" - ")
    if not sep or not site or not library:
        return None
    if library.endswith(")"):
        base, paren, num = library[:-1].rpartition(" (")
        if paren and base and num.isascii() and num.isdigit():
            library = base
    return library


class SyncedFolderError(RuntimeError):
    """The database path is inside a synced folder and the override is not set."""


def raw_ai_config(root: str | os.PathLike[str]) -> Any:
    """Raw ``ai:`` block of ``reference/config/avm.yaml`` under ``root`` (None when the file is absent).

    Passed as is to the commands that call the AI (``avm prepare-loan``, ``extract-appraisal``, the web prepare).
    """
    import yaml

    from avm.reference.config import default_path

    p = default_path(root)
    return (yaml.safe_load(p.read_text()) or {}).get("ai") if p.exists() else None


def db_path(path: str | os.PathLike[str] | None = None, root: str | os.PathLike[str] | None = None) -> Path:
    """Explicit ``path``, else ``$AVM_DB_PATH``, else ``{data_root}/app.sqlite``."""
    if path is not None:
        return Path(path)
    env = os.environ.get(DB_PATH_ENV)
    return Path(env) if env else data_root(root) / DB_FILENAME


def sync_marker(path: str | os.PathLike[str]) -> str | None:
    """The first synced-folder marker found in ``path`` (as given or resolved), else ``None``."""
    p = Path(path)
    candidates = [p.absolute()]
    try:
        candidates.append(p.resolve())
    except OSError:  # pragma: no cover - unresolvable path; the given form is still checked
        pass
    for cand in candidates:
        for part in cand.parts:
            low = part.lower()
            for marker in SYNC_MARKERS:
                if marker in low:
                    return part
    for cand in candidates:
        hit = _sharepoint_library(str(cand))
        if hit is not None:
            return hit
    return None


def _sharepoint_library(text: str) -> str | None:
    """The ``<Site> - <Library>`` component of a SharePoint library synced by OneDrive, else ``None``.

    Matched when the library is a default SharePoint library name (``Site - Documents``), or when
    the component sits at the OneDrive sync depth under a user profile: ``<profile>\\<Tenant>\\<Site> - <Library>``.
    Separators are both ``\\`` and ``/`` so a Windows path is recognised on any platform.
    """
    parts = [x for x in text.replace("\\", "/").split("/") if x]
    for i, part in enumerate(parts):
        found = _site_library(part)
        if found is None:
            continue
        library = found.strip().casefold()
        if library in SHAREPOINT_DEFAULT_LIBRARIES:
            return part
        if i >= 3 and parts[i - 3].casefold() in ("users", "home"):
            return part
    return None


def allow_synced() -> bool:
    """True when ``AVM_ALLOW_SYNCED_DB=1``."""
    return os.environ.get(ALLOW_SYNCED_ENV, "").strip() == "1"


def check_not_synced(path: str | os.PathLike[str]) -> None:
    """Raise ``SyncedFolderError`` for a database under a synced folder (unless overridden)."""
    marker = sync_marker(path)
    if marker is not None and not allow_synced():
        raise SyncedFolderError(
            f"Refusing to open the database at {path}: the path contains the synced-folder "
            f"marker {marker!r}. Sync clients cannot lock SQLite and can corrupt it. Put the "
            f"database on local disk (set {DB_PATH_ENV}) or set {ALLOW_SYNCED_ENV}=1 to override."
        )


__all__ = [
    "ALLOW_SYNCED_ENV",
    "DATA_ROOT_ENV",
    "DB_FILENAME",
    "DB_PATH_ENV",
    "PROJECT_ROOT",
    "SHAREPOINT_DEFAULT_LIBRARIES",
    "SYNC_MARKERS",
    "SyncedFolderError",
    "allow_synced",
    "check_not_synced",
    "data_root",
    "db_path",
    "sync_marker",
]
