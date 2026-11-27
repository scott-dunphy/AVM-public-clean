"""S7 (V-AI-02, end to end through the provider): a PDF archived by a forced re-extract is still read once.

Archiving moves the old entry out of the live store. The once-only gate must not forget the
content hash when that happens: the same bytes, under any path or loan, are refused.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from avm.ai.provider import ExtractAlreadyExists, FileExtractStore
from tests.ai.fakes import FIXED_TS, GOOD_EXTRACTION, CapturingBackend, make_provider



def _make(kind, tmp_path):
    if kind == "file":
        return FileExtractStore(tmp_path / "extracts", clock=lambda: FIXED_TS)
    from avm.store.db import Database
    from avm.store.extracts import SqliteExtractStore

    return SqliteExtractStore(Database(tmp_path / "db" / "app.sqlite"), clock=lambda: FIXED_TS)


@pytest.fixture(params=["file", "sqlite"])
def store(request, tmp_path):
    """Both once-only stores keep the same contract (the app uses the SQLite one since 2026-11-22)."""
    return _make(request.param, tmp_path)


def _forced_replacement(store, backend, old_req):
    """Extract A, review it, then extract B with --force --reason so A is archived."""
    make_provider(backend, extract_store=store).extract_document(old_req)
    store.mark_reviewed(old_req.file_sha256, reviewed_by="jdoe", reviewed_at=date(2026, 11, 20),
                        extract={"status": "reviewed"})
    new_req = old_req.model_copy(update={"file_sha256": "b" * 64, "force_reason": "corrected appraisal"})
    make_provider(backend, extract_store=store).extract_document(new_req)
    assert store.get(old_req.file_sha256) is None  # A is archived: not in the live store any more
    return new_req


def test_archived_pdf_is_refused_without_force(store, extraction_request):
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    _forced_replacement(store, backend, extraction_request)
    assert len(backend.bodies) == 2

    with pytest.raises(ExtractAlreadyExists, match="V-AI-02"):
        make_provider(backend, extract_store=store).extract_document(extraction_request)
    assert len(backend.bodies) == 2
    assert store.get(extraction_request.file_sha256) is None  # nothing re-created


def test_archived_pdf_is_refused_even_when_replacement_is_still_a_draft(store, extraction_request):
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    _forced_replacement(store, backend, extraction_request)
    # the replacement B is a draft (not reviewed): no loan-level block applies, the content gate must
    assert store.get("b" * 64).status == "draft"
    with pytest.raises(ExtractAlreadyExists):
        make_provider(backend, extract_store=store).extract_document(extraction_request)
    assert len(backend.bodies) == 2


def test_forced_request_cannot_reopen_archived_pdf(store, extraction_request):
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    new_req = _forced_replacement(store, backend, extraction_request)
    forced_again = extraction_request.model_copy(update={"force_reason": "try again"})
    with pytest.raises(ExtractAlreadyExists, match="--force does not apply"):
        make_provider(backend, extract_store=store).extract_document(forced_again)
    assert len(backend.bodies) == 2
    assert store.get(new_req.file_sha256) is not None


def test_same_bytes_under_another_loan_or_path_still_refused(store, extraction_request):
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    _forced_replacement(store, backend, extraction_request)
    other_loan = extraction_request.model_copy(update={"loan_id": "FAKE-002"})
    with pytest.raises(ExtractAlreadyExists):
        make_provider(backend, extract_store=store).extract_document(other_loan)
    assert len(backend.bodies) == 2


@pytest.mark.parametrize("kind", ["file", "sqlite"])
def test_archive_survives_a_new_store_instance(kind, tmp_path, extraction_request):
    """The gate reads the stored archive, so a new process (a rerun) sees the same history."""
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    first = _make(kind, tmp_path)
    _forced_replacement(first, backend, extraction_request)
    second = _make(kind, tmp_path)
    with pytest.raises(ExtractAlreadyExists):
        make_provider(backend, extract_store=second).extract_document(extraction_request)
    assert len(backend.bodies) == 2
