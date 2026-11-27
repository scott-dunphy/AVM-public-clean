"""Document classification (2026-11-21): a small model reads each file's first two pages once; the answer is stored
by file sha256 and supplies the kind of each upload and the period dates a statement read left out."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

import openpyxl
import pytest

from avm.ai.classify import validate_classification
from avm.ai.errors import ProposalRejected
from avm.ai.provider import ClassificationProposal, ClassificationRequest, ClassifyPage
from avm.contracts import AiSettings
from avm.contracts.prepare import StatementPeriod, StatementProposal
from tests.ai.fakes import CapturingBackend, MemoryExtractStore, make_provider

REPLY = {"doc_type": "operating_statement", "reason": "income and expenses by quarter", "as_of_date": "2026-09-30",
         "as_of_quote": "Q3 2026", "periods": [{"label": "Q3 2026", "end_date": "2026-09-30", "months": 3},
                                               {"label": "Trailing 12", "end_date": "", "months": 12}]}


def _req(name="S28_ops.pdf", sha="a" * 64):
    return ClassificationRequest(file_name=name, pages=(ClassifyPage(page_no=1, text="REVENUE ..."),),
                                 file_sha256=sha)


def test_classify_returns_kind_and_dates_and_writes_no_extract():
    store = MemoryExtractStore()
    backend = CapturingBackend(json.dumps(REPLY))
    provider = make_provider(backend, extract_store=store)
    [prop] = provider.classify_documents([_req()])
    assert isinstance(prop, ClassificationProposal)
    assert prop.doc_type == "operating_statement" and prop.as_of_date == date(2026, 9, 30)
    assert [(p.label, p.end_date, p.months) for p in prop.periods] == [("Q3 2026", date(2026, 9, 30), 3),
                                                                      ("Trailing 12", None, 12)]
    assert store.get("a" * 64) is None  # never an extract: the real statement read is still to come
    body = json.loads(backend.bodies[0])
    assert body["prompt_template_id"] == "classify_document.v3" and "a" * 64 not in backend.bodies[0].decode()
    assert provider.last_audit.task == "classify_document" and provider.last_audit.file_sha256 == "a" * 64


def test_classify_retries_once_then_reports_the_error():
    replies = iter(["not json", json.dumps(REPLY)])
    provider = make_provider(CapturingBackend(lambda _b: next(replies)))
    [prop] = provider.classify_documents([_req()])
    assert prop.doc_type == "operating_statement" and provider.last_audit.attempts == 2
    bad = make_provider(CapturingBackend(json.dumps({**REPLY, "doc_type": "lease"})))
    [err] = bad.classify_documents([_req()])
    assert isinstance(err, ProposalRejected)


def test_validate_rejects_bad_dates_and_drops_periods_of_non_statements():
    with pytest.raises(ProposalRejected):
        validate_classification({**REPLY, "as_of_date": "09/30/2026"})
    rr = validate_classification({**REPLY, "doc_type": "rent_roll"})
    assert rr.periods == ()


def test_network_backend_needs_allow_document_text():
    backend = CapturingBackend(json.dumps(REPLY))
    backend.network = True
    provider = make_provider(backend, AiSettings(enabled=True, backend="capture", allow_document_text=False))
    with pytest.raises(Exception, match="allow_document_text"):
        provider.classify_documents([_req()])


def test_anthropic_backend_sends_all_requests_in_one_batch_with_the_template_model():
    from avm.ai.backends.anthropic import AnthropicBackend

    msgs = {f"r{i}": NS(stop_reason="end_turn", content=[NS(type="text", text=f'{{"n": {i}}}')], model="small")
            for i in range(3)}

    class Batches:
        def __init__(self):
            self.calls = []

        def create(self, requests):
            self.calls.append(requests)
            return NS(id="b1", processing_status="ended")

        def results(self, bid):  # any order: matched by custom_id
            return iter([NS(custom_id=k, result=NS(type="succeeded", message=m)) for k, m in reversed(msgs.items())])

    batches = Batches()
    b = AnthropicBackend("big", client=NS(messages=NS(batches=batches)), allow_document_text=True, use_batch=True,
                         batch_poll_seconds=0, model_by_template={"classify_document": "small"})
    body = json.dumps({"task": "classify_document", "prompt_template_id": "classify_document.v1", "system": "s",
                       "user": "u", "response_schema": {"type": "object"}}).encode()
    assert b.complete_many([body] * 3) == ['{"n": 0}', '{"n": 1}', '{"n": 2}']
    assert len(batches.calls) == 1 and {r["params"]["model"] for r in batches.calls[0]} == {"small"}
    other = json.dumps({"task": "extract_statement", "prompt_template_id": "extract_statement.v7", "system": "s",
                        "user": "u", "response_schema": {"type": "object"}}).encode()
    assert b.build_params(other)["model"] == "big"


def test_reader_stores_by_sha_and_never_classifies_twice(tmp_path):
    from avm.cli.prepare_ai import AiReader
    from avm.store.db import Database

    calls = []

    def factory():
        backend = CapturingBackend(lambda body: (calls.append(body), json.dumps(REPLY))[1])
        return make_provider(backend)

    files = [{"sha": "b" * 64, "name": "x.pdf", "sheet_names": [], "pages": (NS(page_no=1, text="t"),)}]
    got = AiReader(factory, None, classify_db=Database(tmp_path / "app.sqlite")).classify_documents(files)
    assert got["b" * 64]["doc_type"] == "operating_statement" and got["b" * 64]["periods"][0]["label"] == "Q3 2026"
    assert len(calls) == 1
    again = AiReader(factory, None, classify_db=Database(tmp_path / "app.sqlite")).classify_documents(files)
    assert again == got and len(calls) == 1  # reopened database: stored answer, no second read
    assert AiReader(factory, None).classify_documents(files) is None  # no app store: prepare refuses


def test_classify_inputs_sends_only_the_first_two_pages(tmp_path):
    from fpdf import FPDF

    from avm.ingest.collateral import CLASSIFY_PAGE_CHARS, classify_inputs

    pdf = FPDF()
    for i in range(1, 5):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(0, 10, f"PAGE MARKER {i}")
    pdf.output(str(tmp_path / "doc.pdf"))
    wb = openpyxl.Workbook()
    wb.active.title = "One"
    wb.active.append(["x" * 50] * 400)
    for name in ("Two", "Three"):
        wb.create_sheet(name).append([f"{name} cell"])
    wb.save(tmp_path / "book.xlsx")
    (tmp_path / "notes.txt").write_text("ignored")
    out = {f["name"]: f for f in classify_inputs(sorted(tmp_path.iterdir()))}
    assert set(out) == {"doc.pdf", "book.xlsx", "notes.txt"}  # every file goes to MetIQ
    assert out["notes.txt"]["pages"] == ()  # no readable text: classified from its name
    text = "\n".join(p.text for p in out["doc.pdf"]["pages"])
    assert "PAGE MARKER 1" in text and "PAGE MARKER 2" in text and "PAGE MARKER 3" not in text
    book = out["book.xlsx"]
    assert book["sheet_names"] == ["One", "Two", "Three"] and len(book["pages"]) == 2
    assert all(len(p.text) <= CLASSIFY_PAGE_CHARS for p in book["pages"]) and "Three cell" not in book["pages"][1].text


def test_fill_period_dates_fills_blanks_by_position_or_unique_label():
    from avm.ingest.collateral import fill_period_dates

    prop = StatementProposal(periods=(StatementPeriod(label="Trailing 12"), StatementPeriod(label="Q3 2026"),
                                      StatementPeriod(label="Q2 2026", end_date=date(2026, 6, 30), months=3)),
                             lines=())
    cls = [{"label": "q3  2026", "end_date": "2026-09-30", "months": 3, "basis": "actual"},
           {"label": "Q2 2026", "end_date": "2026-12-31", "months": 3, "basis": "actual"},
           {"label": "Trailing 12", "end_date": None, "months": 12, "basis": "actual"}]
    new, filled = fill_period_dates(prop, cls)  # different order: matched by label
    assert [(p.end_date, p.months, p.basis) for p in new.periods] == [
        (None, 12, "actual"), (date(2026, 9, 30), 3, "actual"), (date(2026, 6, 30), 3, "actual")]  # read kept
    # a repeated header is matched by position only
    rep = StatementProposal(periods=(StatementPeriod(label="Actual"), StatementPeriod(label="Budget"),
                                     StatementPeriod(label="Actual")), lines=())
    cls2 = [{"label": "Actual", "end_date": "2026-08-31", "months": 1, "basis": "actual"},
            {"label": "Budget", "end_date": "2026-08-31", "months": 1, "basis": "budget"},
            {"label": "Actual", "end_date": "2026-09-30", "months": 1, "basis": "actual"}]
    new2, _ = fill_period_dates(rep, cls2)
    assert [p.end_date for p in new2.periods] == [date(2026, 8, 31), date(2026, 8, 31), date(2026, 9, 30)]
    new3, filled3 = fill_period_dates(rep, cls2[:2])  # not aligned: "Actual" twice, never matched by label
    assert [p.end_date for p in new3.periods] == [None, date(2026, 8, 31), None] and len(filled3) == 1


def test_known_files_are_hashed_and_never_parsed(tmp_path, monkeypatch):
    """2026-11-21: hash first; a file whose classification is stored is not opened for its first two pages."""
    from avm.ingest import collateral
    from avm.ingest.readers import file_sha256

    old, new = tmp_path / "old.pdf", tmp_path / "new.pdf"
    old.write_bytes(b"%PDF-1.4 old")
    new.write_bytes(b"%PDF-1.4 new")
    parsed: list[str] = []
    monkeypatch.setattr(collateral, "pdf_pages", lambda p, n=60: parsed.append(p.name) or ())
    stored = {file_sha256(old): {"doc_type": "appraisal", "reason": "stored"}}

    class Reader:
        sent: list[str] = []

        def stored_classifications(self, shas):
            return {s: stored[s] for s in shas if s in stored}

        def classify_documents(self, files):
            self.sent.extend(f["name"] for f in files)
            return {f["sha"]: {"doc_type": "rent_roll", "reason": "new"} for f in files}

    r = Reader()
    got = collateral.model_kinds(r, [old, new])
    assert got["old.pdf"]["doc_type"] == "appraisal" and got["new.pdf"]["doc_type"] == "rent_roll"
    assert parsed == ["new.pdf"] and r.sent == ["new.pdf"]
