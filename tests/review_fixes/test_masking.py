"""Regression: nothing sent to MetIQ is masked (2026-11-20, user: "We do not need to mask anything").

Loan ids, property names, addresses and emails reach the backend bytes as printed on the extraction path; a token-looking string in a reply is taken as returned; the audit record no longer claims masking but an
old audit (with ``redaction_summary``) still loads, approves and rewrites.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import date

from avm.ai.audit import read_audit, record_approval, write_audit
from avm.ai.prompts import TEMPLATE_FOR_TASK, get_template
from avm.ai import provider as provider_module
from avm.ai.provider import ExtractionRequest, Page, appraisal_target_schema

from tests.ai.fakes import (  # noqa: F401  (extraction_request is a fixture)
    APPRAISAL_PAGES,
    EXTRACT_FIELDS,
    FAKE_ADDRESS,
    FAKE_LOAN,
    FAKE_PROPERTY,
    GOOD_EXTRACTION,
    CapturingBackend,
    ex_field,
    extraction_request,
    make_provider,
    wire_extraction,
)

EMAIL = "servicing@quillmark.example.com"


def test_redaction_module_and_old_names_are_gone():
    assert importlib.util.find_spec("avm.ai.redaction") is None
    assert not hasattr(provider_module, "RedactingProvider")  # the alias was dropped (2026-11-21)
    assert "redaction_terms" not in ExtractionRequest.model_fields


def test_extraction_request_sends_loan_property_address_and_email():
    text = f"Loan No. {FAKE_LOAN}: {FAKE_PROPERTY}, {FAKE_ADDRESS}. Contact {EMAIL}. Value $48,500,000."
    req = ExtractionRequest(doc_type="appraisal", target_schema=appraisal_target_schema(),
                            pages=(*APPRAISAL_PAGES, Page(page_no=2, text=text)), file_sha256="c" * 64,
                            loan_id=FAKE_LOAN)
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    make_provider(backend).extract_document(req)  # the ``avm extract-appraisal`` path
    body = json.loads(backend.bodies[0])
    assert body["prompt_template_id"] == TEMPLATE_FOR_TASK["appraisal"] == "extract_appraisal.v7"
    assert text in body["user"]  # the page text exactly as printed
    assert "_001" not in body["system"] + body["user"]


def test_token_looking_reply_is_taken_as_returned(extraction_request):
    """Nothing is restored any more: a reply that happens to say LOAN_001 keeps it."""
    fields = {**EXTRACT_FIELDS, "appraiser": ex_field("LOAN_001 and PROPERTY_001 Valuation", "text", 1,
                                                      "Prepared by LOAN_001 and PROPERTY_001 Valuation")}
    prop = make_provider(CapturingBackend(json.dumps(wire_extraction(fields)))).extract_document(extraction_request)
    assert prop.fields["appraiser"].value == "LOAN_001 and PROPERTY_001 Valuation"
    assert prop.fields["appraiser"].quote == "Prepared by LOAN_001 and PROPERTY_001 Valuation"


def test_audit_has_no_masking_claim_and_old_audits_still_load(extraction_request, tmp_path):
    prop = make_provider(CapturingBackend(json.dumps(GOOD_EXTRACTION)), audit_dir=tmp_path).extract_document(
        extraction_request)
    path = tmp_path / f"{prop.ai_run_id}.json"
    on_disk = json.loads(path.read_text())
    assert "redaction_summary" not in on_disk
    assert on_disk["prompt_template_id"] == "extract_appraisal.v7"

    # an audit written while masking was on (2026-11-19 shape) round-trips read -> approve -> write
    old = dict(on_disk, run_id="2026-11-19T00-00-00Z_abcd", prompt_template_id="extract_appraisal.v1",
               prompt_sha256=get_template("extract_appraisal.v1").sha256,
               redaction_summary={"PROPERTY": 1, "ADDRESS": 1, "LOAN": 1})
    old_path = tmp_path / f"{old['run_id']}.json"
    old_path.write_text(json.dumps(old))
    rec = read_audit(old_path)
    assert rec.redaction_summary == {"PROPERTY": 1, "ADDRESS": 1, "LOAN": 1}
    write_audit(record_approval(rec, approver="jdoe", approved_at=date(2026, 11, 21)), tmp_path)
    again = json.loads(old_path.read_text())
    assert again["redaction_summary"] == {"PROPERTY": 1, "ADDRESS": 1, "LOAN": 1} and again["approver"] == "jdoe"


def test_live_prompts_carry_no_token_rule():
    # the rent-roll prompts stay on v5, token sentence and all: their versions are in stored-read keys, and the
    # sentence is harmless with nothing masked (same exemption as tests/ai/test_audit.py TOKEN_SENTENCE_KEPT)
    from tests.ai.test_audit import TOKEN_SENTENCE_KEPT

    for tid in set(TEMPLATE_FOR_TASK.values()) - TOKEN_SENTENCE_KEPT:
        t = get_template(tid)
        assert "TENANT_001" not in t.system and "PROPERTY_001" not in t.system and "redact" not in t.system, tid
