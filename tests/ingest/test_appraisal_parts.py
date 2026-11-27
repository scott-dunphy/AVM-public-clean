"""A long appraisal PDF is read in parts and merged per field (2026-11-21, user: "check the page count of appraisals
and chunk it as needed").  No network: a stub provider answers each part."""

from __future__ import annotations

import hashlib

from avm.ai.errors import ProposalRejected
from avm.ai.provider import ExtractionProposal, FileExtractStore
from avm.cli.prepare_ai import APPRAISAL_PDF_CHUNK_PAGES, AiReader
from avm.ingest.collateral import pdf_page_count, pdf_stub_pages
from tests.ingest.collateral_fakes import make_pdf


def _f(value, unit, page, conf):
    return {"value": value, "unit": unit, "page": page, "quote": f"{value}", "confidence": conf}


class StubProvider:
    """Answers in order; with a store it keeps each accepted read under its key, as the real provider does."""

    def __init__(self, answers, store=None):
        self.answers, self.calls, self.store = answers, [], store

    def extract_document(self, req):
        n = pdf_page_count(__import__("base64").b64decode(req.attachments[0].data_b64))
        self.calls.append((n, req.loan_id))
        ans = self.answers[len(self.calls) - 1]
        if ans is None:
            raise ProposalRejected("effective_date: empty quote")
        prop = ExtractionProposal.model_validate({**ans, "ai_run_id": f"run{len(self.calls)}"})
        if self.store is not None:
            from datetime import UTC, datetime

            from avm.ai.stores import ExtractEntry

            self.store.save_draft(ExtractEntry(file_sha256=req.file_sha256, doc_type="appraisal", loan_id=req.loan_id,
                                               created_at=datetime.now(UTC), ai_run_id=prop.ai_run_id,
                                               proposal=prop.model_dump(mode="json")))
        return prop


def test_long_appraisal_is_read_in_equal_parts_and_merged(tmp_path):
    n = 250
    pdf = make_pdf([[f"page {i}"] for i in range(1, n + 1)])
    sha = hashlib.sha256(pdf).hexdigest()
    stub = StubProvider([
        {"fields": {"effective_date": _f("2010-12-10", "date", 2, 0.9), "value_as_is": _f(25000000, "usd", 5, 0.6)},
         "not_found": ["cap_rate"]},
        {"fields": {"value_as_is": _f(25000000, "usd", 3, 0.95), "cap_rate": _f(0.08, "rate", 10, 0.9)},
         "not_found": ["effective_date"]},
        {"fields": {}, "not_found": []},
    ])
    store = FileExtractStore(tmp_path / "extracts")
    stub.store = store
    reader = AiReader(lambda: stub, store)
    got = reader.appraisal(loan_id="L1", pages=pdf_stub_pages(n), sha=sha, rel_pdf="a.pdf", force_reason=None, pdf=pdf)

    assert n > APPRAISAL_PDF_CHUNK_PAGES
    assert [c[0] for c in stub.calls] == [84, 84, 82] and all(c[1] is None for c in stub.calls)
    d = got["draft"]
    assert d["value_as_is"]["value"] == 25000000 and d["value_as_is"]["prov"]["locator"] == "page 87"  # 84 + 3
    assert d["effective_date"]["prov"]["locator"] == "page 2" and d["cap_rate"]["value"] == 0.08
    assert "effective_date" not in got["not_found"] and "cap_rate" not in got["not_found"]
    assert got["ai_run_id"] == "run1,run2,run3"
    entry = store.current_for_loan("L1", "appraisal")
    assert entry is not None and entry.file_sha256 == sha  # the merged read is the loan's extract

    again = reader.appraisal(loan_id="L1", pages=pdf_stub_pages(n), sha=sha, rel_pdf="a.pdf", force_reason=None,
                             pdf=pdf)
    assert len(stub.calls) == 3 and again["reused"]  # stored: no new call


def test_short_appraisal_is_one_read(tmp_path):
    pdf = make_pdf([["page"]] * 20)
    stub = StubProvider([{"fields": {"value_as_is": _f(1, "usd", 1, 0.9)}, "not_found": []}])
    AiReader(lambda: stub, FileExtractStore(tmp_path / "x")).appraisal(
        loan_id="L1", pages=pdf_stub_pages(20), sha=hashlib.sha256(pdf).hexdigest(), rel_pdf="a.pdf",
        force_reason=None, pdf=pdf)
    assert stub.calls == [(20, "L1")]


def test_archived_long_appraisal_is_not_read_again_in_parts(tmp_path):
    """A long PDF whose read was archived (superseded) is refused by the read-once gate (V-AI-02), not read in parts."""
    import pytest

    from avm.ai.stores import ExtractEntry
    from datetime import UTC, datetime

    n = 150
    pdf = make_pdf([["p"]] * n)
    sha = hashlib.sha256(pdf).hexdigest()
    store = FileExtractStore(tmp_path / "x")
    store.save_draft(ExtractEntry(file_sha256=sha, doc_type="appraisal", loan_id="L1", created_at=datetime.now(UTC),
                                  proposal={"fields": {}, "not_found": []}))
    store.archive(sha, "test")
    assert store.get(sha) is None and store.seen(sha)

    class Gate:
        calls = 0

        def extract_document(self, req):
            Gate.calls += 1
            from avm.ai.provider import ExtractAlreadyExists
            raise ExtractAlreadyExists("read once", existing=None)

    with pytest.raises(Exception):
        AiReader(lambda: Gate(), store).appraisal(loan_id="L1", pages=pdf_stub_pages(n), sha=sha, rel_pdf="a.pdf",
                                                  force_reason=None, pdf=pdf)
    assert Gate.calls == 1  # the one-request path only (the real provider refuses it there), never parts


def test_a_rejected_part_is_not_stored_and_is_asked_again(tmp_path):
    """A part whose reply is rejected: warned (parts_rejected), the merged read is not stored (read-once would keep the
    pages unread for good), and the next read asks only for that part (2026-11-22, code review)."""
    n = 250
    pdf = make_pdf([[f"page {i}"] for i in range(1, n + 1)])
    sha = hashlib.sha256(pdf).hexdigest()
    store = FileExtractStore(tmp_path / "extracts")
    stub = StubProvider([
        {"fields": {"effective_date": _f("2010-12-10", "date", 2, 0.9)}, "not_found": []},
        {"fields": {}, "not_found": [], "tie_out": []},
        None,
        {"fields": {"cap_rate": _f(0.07, "rate", 4, 0.9)}, "not_found": []},
    ], store)
    reader = AiReader(lambda: stub, store)
    kw = dict(loan_id="L1", pages=pdf_stub_pages(n), sha=sha, rel_pdf="a.pdf", force_reason=None, pdf=pdf)
    got = reader.appraisal(**kw)
    assert got["parts_rejected"] and "pages 169-250" in got["parts_rejected"][0]
    assert store.get(sha) is None and not store.seen(sha)
    again = reader.appraisal(**kw)
    assert len(stub.calls) == 4 and stub.calls[-1][0] == 82  # only the rejected part
    assert again["parts_rejected"] == [] and again["draft"]["cap_rate"]["prov"]["locator"] == "page 172"
    assert store.get(sha) is not None
