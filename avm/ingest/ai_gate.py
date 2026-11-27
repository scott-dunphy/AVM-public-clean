"""Pre-call gate for the offline AI commands (decision 5a; V-AI-02).

The stored reviewed extracts are the system of record: batch runs read them by
sha256 and never call a provider.  The offline ``avm extract-appraisal`` command
(WP9) calls this gate first and refuses the provider call on any fail flag.
(2026-11-21: column-mapping proposals are gone; every file goes to MetIQ.)
"""

from __future__ import annotations

import json
from pathlib import Path

from avm.contracts import Config, ValidationFlag
from avm.ingest.readers import file_sha256
from avm.validation import AiRequest, run_ai_gate


def extraction_gate(pdf_path: Path | str, extract_path: Path | str, *, loan_id: str | None = None,
                    cfg: Config | None = None) -> list[ValidationFlag]:
    """V-AI-02: refuse an extraction when a reviewed extract already exists for this PDF's sha256."""
    sha = file_sha256(Path(pdf_path))
    status = stored_sha = None
    p = Path(extract_path)
    if p.exists():
        data = json.loads(p.read_text())
        status, stored_sha = data.get("status"), data.get("appraisal_sha256") or data.get("osar_sha256")
    return run_ai_gate(AiRequest(kind="extraction", loan_id=loan_id, file_sha256=sha, existing_extract_status=status,
                                 existing_extract_sha256=stored_sha), cfg)


__all__ = ["extraction_gate"]
