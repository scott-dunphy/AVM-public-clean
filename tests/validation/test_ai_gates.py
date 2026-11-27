"""Decision 5a: stored reviewed extracts are the system of record (V-AI-02)."""

from __future__ import annotations

import hashlib
import json

from avm.ingest.ai_gate import extraction_gate
from avm.validation import AiRequest, run_ai_gate
from tests.ingest.helpers import GOLDEN


def _extract(tmp_path, pdf_bytes: bytes, status: str = "reviewed"):
    pdf = tmp_path / "appraisal.pdf"
    pdf.write_bytes(pdf_bytes)
    data = json.loads((GOLDEN / "office_001" / "appraisal_extract.json").read_text())
    data["appraisal_sha256"] = hashlib.sha256(b"original appraisal").hexdigest()
    data["status"] = status
    if status != "reviewed":
        data["reviewed_by"] = data["reviewed_at"] = None
    ex = tmp_path / "appraisal_extract.json"
    ex.write_text(json.dumps(data))
    return pdf, ex


def test_v_ai_02_refuses_reextraction_of_reviewed_sha(tmp_path):
    pdf, ex = _extract(tmp_path, b"original appraisal")
    flags = extraction_gate(pdf, ex, loan_id="office_001")
    assert [(f.rule_code, f.severity.value) for f in flags] == [("V-AI-02", "fail")]


def test_v_ai_02_allows_new_sha_or_unreviewed_or_absent(tmp_path):
    pdf, ex = _extract(tmp_path, b"a different appraisal file")  # PDF changed: new sha
    assert extraction_gate(pdf, ex) == []
    pdf2, ex2 = _extract(tmp_path, b"original appraisal", status="draft")
    assert extraction_gate(pdf2, ex2) == []
    assert extraction_gate(pdf2, tmp_path / "missing.json") == []
    assert run_ai_gate(AiRequest(kind="extraction", file_sha256="abc", existing_extract_status="reviewed",
                                 existing_extract_sha256="ABC"))[0].rule_code == "V-AI-02"
