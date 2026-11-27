"""Proposal audit records (E.5): ``mappings/_audit/{run_id}.json``.

The record holds hashes and the request exactly as sent (when
``ai.store_requests``; nothing is masked or redacted), the raw response as the
backend returned it, the validated proposal and the validation report.
Audits written before masking was removed (2026-11-20) carry a
``redaction_summary``; it is kept when such a file is read back and rewritten,
and new records never have it.  Approval fields
are filled later by ``record_approval``; the record file is rewritten, the
approved mapping itself is a separate immutable file owned by ``avm.ingest``.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_serializer

from avm.contracts import Contract

AUDIT_SUBDIR = Path("mappings") / "_audit"


class AuditRecord(Contract):
    """E.5 audit record."""

    run_id: str
    timestamp: datetime
    task: str
    provider: str
    model_version: str
    prompt_template_id: str
    prompt_sha256: str
    request_sha256: str
    # legacy only: token counts of a masked request in audits written before 2026-11-20; None (and not written) for
    # every new record, since nothing sent to MetIQ is masked
    redaction_summary: dict[str, int] | None = None
    request_body: str | None = None
    response_raw: str | None = None
    attempts: int = 1
    status: Literal["proposed", "rejected"] = "proposed"
    proposal: dict[str, Any] | None = None
    validation_report: dict[str, Any] = Field(default_factory=dict)
    file_sha256: str | None = None
    approver: str | None = None
    approved_at: date | None = None
    resulting_mapping_id: str | None = None
    resulting_mapping_version: int | None = None

    @model_serializer(mode="wrap")
    def _drop_absent_legacy(self, handler):
        data = handler(self)
        if isinstance(data, dict) and data.get("redaction_summary") is None:
            data.pop("redaction_summary", None)
        return data


def make_run_id(ts: datetime, request_sha256: str) -> str:
    """``2026-10-02T14-11-09Z_7f3a``: UTC second plus the first 4 hex of the request hash."""
    ts = ts.astimezone(UTC)
    return f"{ts:%Y-%m-%dT%H-%M-%SZ}_{request_sha256[:4]}"


def audit_path(audit_dir: Path, run_id: str) -> Path:
    return Path(audit_dir) / f"{run_id}.json"


def write_audit(record: AuditRecord, audit_dir: Path) -> Path:
    """Write ``{audit_dir}/{run_id}.json`` (``audit_dir`` is normally ``<data_root>/mappings/_audit``)."""
    path = audit_path(audit_dir, record.run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    tmp.replace(path)
    return path


def read_audit(path: Path) -> AuditRecord:
    return AuditRecord.model_validate_json(Path(path).read_text())


def record_approval(
    record: AuditRecord,
    *,
    approver: str,
    approved_at: date,
    resulting_mapping_id: str | None = None,
    resulting_mapping_version: int | None = None,
) -> AuditRecord:
    """Copy of ``record`` with the approval fields set.  Refuses rejected or already-approved runs."""
    if not approver.strip():
        raise ValueError("approver is required")
    if record.status != "proposed":
        raise ValueError(f"run {record.run_id} was rejected; nothing to approve")
    if record.approver is not None:
        raise ValueError(f"run {record.run_id} already approved by {record.approver}")
    return record.model_copy(update={
        "approver": approver,
        "approved_at": approved_at,
        "resulting_mapping_id": resulting_mapping_id,
        "resulting_mapping_version": resulting_mapping_version,
    })


__all__ = ["AUDIT_SUBDIR", "AuditRecord", "audit_path", "make_run_id", "read_audit", "record_approval", "write_audit"]
