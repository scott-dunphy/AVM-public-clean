"""Once-only stores consulted before any model call (decision 5a, V-AI-02).

* ``ExtractStore`` (protocol) and ``FileExtractStore``: AI extracts keyed by
  the PDF's sha256.  An entry is written once (``draft``), may move to
  ``reviewed`` once, and is never overwritten; superseding a loan's extract
  (new PDF sha, ``--force --reason``) archives the old entry under
  ``_archive/``.
* ``load_reviewed_extract``: the read path used by batch runs and reruns.  It
  never touches a provider.  (2026-11-21: the approved-mapping index is gone;
  every file goes to MetIQ.)
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import Field, field_validator

from avm.contracts.text import is_lower_hex
from avm.contracts import Contract

class _ShaCheck:
    """``SHA_RX.match(s)``-compatible check without a regular expression (64 lower-case hex characters)."""

    @staticmethod
    def match(text: str) -> bool:
        return isinstance(text, str) and is_lower_hex(text, 64)


SHA_RX = _ShaCheck()


# ---------------------------------------------------------------- extracts


class ExtractEntry(Contract):
    """One stored AI extract (``{root}/{sha256}.json``)."""

    file_sha256: str
    doc_type: str
    loan_id: str | None = None
    status: Literal["draft", "reviewed"] = "draft"
    ai_run_id: str | None = None
    created_at: datetime
    proposal: dict[str, Any] | None = None
    extract: dict[str, Any] | None = None
    reviewed_by: str | None = None
    reviewed_at: date | None = None
    supersedes: str | None = None

    @field_validator("file_sha256")
    @classmethod
    def _sha(cls, v: str) -> str:
        if not is_lower_hex(v, 64):
            raise ValueError("file_sha256 must be 64 lower-case hex characters")
        return v
    force_reason: str | None = None


@runtime_checkable
class ExtractStore(Protocol):
    def get(self, file_sha256: str) -> ExtractEntry | None: ...

    def seen(self, file_sha256: str) -> bool:
        """True when this PDF sha has ever had an entry, live or archived (the V-AI-02 content gate)."""
        ...

    def current_for_loan(self, loan_id: str, doc_type: str) -> ExtractEntry | None: ...

    def save_draft(self, entry: ExtractEntry) -> None: ...

    def archive(self, file_sha256: str, reason: str) -> None: ...


class FileExtractStore:
    """``ExtractStore`` on disk: ``{root}/{sha256}.json`` plus ``{root}/_archive/``.  Never overwrites."""

    def __init__(self, root: Path | str, *, clock=None) -> None:
        self.root = Path(root)
        self.clock = clock or (lambda: datetime.now(UTC))

    def _path(self, sha: str) -> Path:
        if not SHA_RX.match(sha):
            raise ValueError(f"not a sha256: {sha!r}")
        return self.root / f"{sha}.json"

    def get(self, file_sha256: str) -> ExtractEntry | None:
        p = self._path(file_sha256)
        return ExtractEntry.model_validate_json(p.read_text()) if p.exists() else None

    def seen(self, file_sha256: str) -> bool:
        """Live or archived: an archived entry keeps its content hash, so the once-only gate still holds."""
        if self._path(file_sha256).exists():
            return True
        arch = self.root / "_archive"
        return arch.is_dir() and any(True for _ in arch.glob(f"{file_sha256}__*.json"))

    def entries(self) -> Iterable[ExtractEntry]:
        if self.root.exists():
            for p in sorted(self.root.glob("*.json")):
                yield ExtractEntry.model_validate_json(p.read_text())

    def current_for_loan(self, loan_id: str, doc_type: str) -> ExtractEntry | None:
        hits = [e for e in self.entries() if e.loan_id == loan_id and e.doc_type == doc_type]
        reviewed = [e for e in hits if e.status == "reviewed"]
        pool = reviewed or hits
        return max(pool, key=lambda e: e.created_at) if pool else None

    def _write_new(self, path: Path, entry: ExtractEntry) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as f:  # exclusive create: never overwrite
            f.write(json.dumps(entry.model_dump(mode="json"), indent=1, sort_keys=True, ensure_ascii=False) + "\n")

    def save_draft(self, entry: ExtractEntry) -> None:
        if entry.status != "draft":
            raise ValueError("only drafts are saved by the AI layer")
        try:
            self._write_new(self._path(entry.file_sha256), entry)
        except FileExistsError:
            raise FileExistsError(f"extract for {entry.file_sha256} already stored; never overwritten") from None

    def mark_reviewed(self, file_sha256: str, *, reviewed_by: str, reviewed_at: date, extract: dict[str, Any]) -> ExtractEntry:
        """draft -> reviewed, once.  ``extract`` is the reviewed C.4/C.8b document."""
        cur = self.get(file_sha256)
        if cur is None:
            raise FileNotFoundError(file_sha256)
        if cur.status == "reviewed":
            raise ValueError(f"extract {file_sha256} already reviewed; immutable")
        if not reviewed_by.strip():
            raise ValueError("reviewed_by is required")
        new = cur.model_copy(update={"status": "reviewed", "reviewed_by": reviewed_by, "reviewed_at": reviewed_at,
                                     "extract": extract})
        p = self._path(file_sha256)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(new.model_dump(mode="json"), indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        tmp.replace(p)
        return new

    def archive(self, file_sha256: str, reason: str) -> None:
        """Move the entry to ``_archive/{sha}__{UTC}.json`` with the reason recorded (never deleted)."""
        p = self._path(file_sha256)
        if not p.exists():
            return
        data = json.loads(p.read_text())
        ts = self.clock().astimezone(UTC)
        data["_archived"] = {"at": ts.isoformat(), "reason": reason}
        arch = self.root / "_archive"
        arch.mkdir(parents=True, exist_ok=True)
        n = 0
        while True:
            target = arch / f"{file_sha256}__{ts:%Y%m%dT%H%M%SZ}{'' if n == 0 else f'_{n}'}.json"
            try:
                with target.open("x") as f:
                    f.write(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
                break
            except FileExistsError:
                n += 1
        p.unlink()


def load_reviewed_extract(store: ExtractStore, file_sha256: str) -> dict[str, Any] | None:
    """Batch/rerun read path: the reviewed extract for this PDF sha, or ``None``.  Never calls a model."""
    e = store.get(file_sha256)
    return e.extract if e is not None and e.status == "reviewed" else None


__all__ = [
    "ExtractEntry",
    "ExtractStore",
    "FileExtractStore",
    "load_reviewed_extract",
]
