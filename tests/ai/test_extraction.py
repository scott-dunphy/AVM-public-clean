"""Extraction: MetIQ's read is kept as returned (no code-vs-AI quote check); draft extract shape."""

from __future__ import annotations

import copy
import json

from avm.ai.provider import draft_appraisal_extract
from avm.contracts import AppraisalExtract, ReviewStatus

from tests.ai.fakes import EXTRACT_FIELDS, GOOD_EXTRACTION, CapturingBackend, make_provider, wire_extraction


def _wire(d) -> dict:
    """``{"fields": {name: field}}`` (convenient to edit) -> wire response."""
    return wire_extraction({n: {**f, "value": str(f["value"])} for n, f in d["fields"].items()})


def test_provider_keeps_the_model_read_and_builds_draft(extraction_request):
    """2026-11-20 ("Just ai reads"): no code check of the quote drops a field the model returned."""
    bad = {"fields": copy.deepcopy(EXTRACT_FIELDS)}
    bad["fields"]["noi"]["value"] = 3300000
    provider = make_provider(CapturingBackend(json.dumps(_wire(bad))))
    prop = provider.extract_document(extraction_request)
    assert "noi" not in prop.not_found and prop.fields["noi"].value == 3300000
    assert "quote_check_dropped" not in provider.last_audit.validation_report

    draft = draft_appraisal_extract(prop, extraction_request, appraisal_sha256="a" * 64)
    assert draft["status"] == "draft" and draft["noi"]["value"] == 3300000
    assert draft["cap_rate"]["prov"]["locator"] == "page 12"
    assert draft["cap_rate"]["prov"]["ai_extracted"] is True and draft["cap_rate"]["prov"]["ai_run_id"] == prop.ai_run_id


def test_complete_draft_is_a_valid_c4_extract(extraction_request):
    prop = make_provider(CapturingBackend(json.dumps(GOOD_EXTRACTION))).extract_document(extraction_request)
    draft = draft_appraisal_extract(prop, extraction_request, appraisal_sha256="a" * 64, source_file="x/appraisal.pdf")
    extract = AppraisalExtract.model_validate(draft)
    assert extract.status is ReviewStatus.DRAFT
    assert extract.value_as_is.prov.raw_text == "as is market value of the subject is $48,500,000"
