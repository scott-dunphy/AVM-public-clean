"""Document access through one interface (PLAN Addendum item 2).

``DocumentStore`` has two methods:

* ``open(key)`` returns a binary, read-only file object;
* ``list(prefix)`` returns ``DocumentInfo`` for every document under a prefix.

Keys are POSIX paths relative to the store root (``batches/2026Q3/output/
valuations.csv``). They never start with ``/`` and never contain ``..``.
Code outside this module must not build filesystem paths to documents; it
asks a ``DocumentStore`` by key.

``LocalFolder`` is the only adapter built now. A SharePoint adapter
(Microsoft Graph or a mounted library) implements the same two methods later.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable


class DocumentKeyError(ValueError):
    """A key is malformed or points outside the store."""


@dataclass(frozen=True)
class DocumentInfo:
    """One document listed by a store."""

    key: str
    size: int
    modified: float


@runtime_checkable
class DocumentStore(Protocol):
    """Read-only access to documents by key."""

    def open(self, key: str) -> BinaryIO:
        """Binary, read-only stream of the document. Raises ``FileNotFoundError`` if absent."""
        ...

    def list(self, prefix: str = "") -> list[DocumentInfo]:
        """Documents whose key starts with the folder ``prefix`` (``""`` = all), sorted by key."""
        ...


def normalize_key(key: str) -> str:
    """Validated POSIX key: relative, no ``..``, no empty or ``.`` parts, no backslashes."""
    if not isinstance(key, str) or key.strip() == "":
        raise DocumentKeyError("empty document key")
    if "\\" in key or "\x00" in key:
        raise DocumentKeyError(f"invalid character in document key: {key!r}")
    if key.startswith("/") or (len(key) > 1 and key[1] == ":"):
        raise DocumentKeyError(f"document key must be relative: {key!r}")
    raw = key[:-1].split("/") if key.endswith("/") else key.split("/")
    if any(p in ("", ".", "..") for p in raw):
        raise DocumentKeyError(f"document key may not contain '.', '..' or empty parts: {key!r}")
    return "/".join(raw)


def sha256_of(store: DocumentStore, key: str, chunk: int = 1 << 20) -> str:
    """SHA-256 (hex) of a document, streamed."""
    h = hashlib.sha256()
    with store.open(key) as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def read_bytes(store: DocumentStore, key: str) -> bytes:
    """Whole document as bytes."""
    with store.open(key) as f:
        return f.read()


def read_text(store: DocumentStore, key: str, encoding: str = "utf-8-sig") -> str:
    """Whole document as text (a UTF-8 BOM is dropped)."""
    return read_bytes(store, key).decode(encoding)


def exists(store: DocumentStore, key: str) -> bool:
    """True when ``key`` is a document in the store."""
    key = normalize_key(key)
    parent = key.rsplit("/", 1)[0] if "/" in key else ""
    return any(d.key == key for d in store.list(parent))


SQLITE_HEADER = b"SQLite format 3\x00"
_SQLITE_SUFFIXES = (".sqlite", ".sqlite3", ".db", "-wal", "-shm", "-journal")


class LocalFolder:
    """``DocumentStore`` over a local folder. Read-only; symlinks may not leave the root.

    The app database is never listed or opened, whatever path leads to it: by requested
    name (case-insensitively, since macOS disks are usually case-insensitive), by resolved
    name, or by identity (a symlink or hard link to ``{root}/app.sqlite``).
    """

    def __init__(self, root: str | os.PathLike[str], exclude: tuple[str, ...] = ("app.sqlite",)) -> None:
        self.root = Path(root).resolve()
        self.exclude = tuple(x.casefold() for x in exclude)
        """Key-name prefixes (case-insensitive) never listed or opened: the app database and its WAL files."""

    def _excluded(self, key: str) -> bool:
        name = key.rsplit("/", 1)[-1].casefold()
        return any(name.startswith(x) for x in self.exclude) or name.startswith(".")

    def _is_database(self, real: Path) -> bool:
        """True when a resolved file is the app database (or a database-family file)."""
        name = real.name.casefold()
        if any(name.startswith(x) for x in self.exclude):
            return True
        db = self.root / "app.sqlite"
        try:
            if db.exists() and os.path.samefile(real, db):
                return True
        except OSError:  # pragma: no cover - unreadable link target
            return True
        if name.endswith(_SQLITE_SUFFIXES):
            try:
                with real.open("rb") as f:
                    return f.read(len(SQLITE_HEADER)) == SQLITE_HEADER
            except OSError:  # pragma: no cover
                return True
        return False

    def _path(self, key: str) -> Path:
        key = normalize_key(key)
        p = (self.root / key).resolve()
        if not p.is_relative_to(self.root):
            raise DocumentKeyError(f"document key resolves outside the store: {key!r}")
        return p

    def open(self, key: str) -> BinaryIO:
        key = normalize_key(key)
        if self._excluded(key):
            raise FileNotFoundError(key)
        p = self._path(key)
        if not p.is_file() or self._is_database(p):
            raise FileNotFoundError(key)
        return p.open("rb")

    def list(self, prefix: str = "") -> list[DocumentInfo]:
        base = self.root if prefix in ("", "/") else self._path(prefix.rstrip("/"))
        if not base.is_dir():
            return []
        out: list[DocumentInfo] = []
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    real = p.resolve()
                except OSError:  # pragma: no cover
                    continue
                if not real.is_relative_to(self.root) or not real.is_file():
                    continue  # symlink leaving the root, or dangling
                key = p.relative_to(self.root).as_posix()
                if self._excluded(key) or self._is_database(real):
                    continue
                st = real.stat()
                out.append(DocumentInfo(key=key, size=st.st_size, modified=st.st_mtime))
        out.sort(key=lambda d: d.key)
        return out

    def __repr__(self) -> str:
        return f"LocalFolder({str(self.root)!r})"


class DocumentExistsError(FileExistsError):
    """``write_new`` refused: a document already has that key (never overwritten)."""


@runtime_checkable
class DocumentWriter(Protocol):
    """Create-only writes by key. Kept apart from ``DocumentStore`` so readers stay read-only."""

    def write_new(self, key: str, data: bytes) -> DocumentInfo:
        """Write a new document. Raises ``DocumentExistsError`` if the key exists."""
        ...


class WritableFolder(LocalFolder):
    """``LocalFolder`` plus ``write_new``: creates files, never overwrites, never leaves the root.

    Used only by the loan document upload endpoint. The file is opened with
    ``O_CREAT | O_EXCL | O_NOFOLLOW`` so an existing file (on a case-insensitive
    disk, any case variant) or a planted symlink is refused, not replaced.
    """

    def write_new(self, key: str, data: bytes) -> DocumentInfo:
        key = normalize_key(key)
        if self._excluded(key) or key.rsplit("/", 1)[-1].casefold().endswith(_SQLITE_SUFFIXES):
            raise DocumentKeyError(f"document name not allowed: {key!r}")
        target = self.root / key
        parent = target.parent
        if not parent.resolve().is_relative_to(self.root):  # before mkdir: never create folders outside
            raise DocumentKeyError(f"document key resolves outside the store: {key!r}")
        parent.mkdir(parents=True, exist_ok=True)
        real_parent = parent.resolve()
        if not real_parent.is_relative_to(self.root):
            raise DocumentKeyError(f"document key resolves outside the store: {key!r}")
        path = real_parent / target.name
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags, 0o644)
        except FileExistsError:
            raise DocumentExistsError(key) from None
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        st = path.stat()
        return DocumentInfo(key=key, size=st.st_size, modified=st.st_mtime)

    def __repr__(self) -> str:
        return f"WritableFolder({str(self.root)!r})"


__all__ = [
    "DocumentExistsError",
    "DocumentInfo",
    "DocumentKeyError",
    "DocumentStore",
    "DocumentWriter",
    "LocalFolder",
    "WritableFolder",
    "exists",
    "normalize_key",
    "read_bytes",
    "read_text",
    "sha256_of",
]
