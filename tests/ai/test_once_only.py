"""Decision 5a: each PDF is read by a model once per sha256 (V-AI-02); batch runs and reruns make zero model
calls."""

from __future__ import annotations

import json
from datetime import date

import pytest

from avm.ai.backends.file_replay import FileReplayBackend
from avm.ai.provider import (
    ExtractAlreadyExists,
    FileExtractStore,
    ModelCallForbidden,
    load_reviewed_extract,
    no_model_calls,
)
from tests.ai.fakes import FIXED_TS, GOOD_EXTRACTION, CapturingBackend, make_provider


class RaisingBackend:
    """A provider backend that fails the test run if it is ever called."""

    name = "raising"
    model_version = "raising-1"
    network = False

    def __init__(self):
        self.calls = 0

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        self.calls += 1
        raise AssertionError("model call made")


def test_second_extract_call_on_same_sha_refused(tmp_path, extraction_request):
    store = FileExtractStore(tmp_path / "extracts", clock=lambda: FIXED_TS)
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    provider = make_provider(backend, extract_store=store)
    first = provider.extract_document(extraction_request)
    entry = store.get(extraction_request.file_sha256)
    assert entry.status == "draft" and entry.ai_run_id == first.ai_run_id and entry.loan_id == "FAKE-001"

    # a second read of the same file is refused before any byte reaches the backend (draft pending review)
    with pytest.raises(ExtractAlreadyExists, match="V-AI-02") as exc:
        provider.extract_document(extraction_request)
    assert exc.value.existing.file_sha256 == extraction_request.file_sha256
    # still refused once reviewed, and --force does not apply to an unchanged file
    store.mark_reviewed(extraction_request.file_sha256, reviewed_by="jdoe", reviewed_at=date(2026, 11, 20),
                        extract={"status": "reviewed"})
    forced = extraction_request.model_copy(update={"force_reason": "analyst wants a second opinion"})
    with pytest.raises(ExtractAlreadyExists):
        make_provider(backend, extract_store=store).extract_document(forced)
    assert len(backend.bodies) == 1
    # the stored entry is immutable
    with pytest.raises(ValueError):
        store.mark_reviewed(extraction_request.file_sha256, reviewed_by="x", reviewed_at=date(2026, 11, 21), extract={})


def test_changed_sha_needs_force_reason_and_archives_old_extract(tmp_path, extraction_request):
    store = FileExtractStore(tmp_path / "extracts", clock=lambda: FIXED_TS)
    backend = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    make_provider(backend, extract_store=store).extract_document(extraction_request)
    old_sha = extraction_request.file_sha256
    store.mark_reviewed(old_sha, reviewed_by="jdoe", reviewed_at=date(2026, 11, 20), extract={"status": "reviewed"})

    new_pdf = extraction_request.model_copy(update={"file_sha256": "b" * 64})
    with pytest.raises(ExtractAlreadyExists, match="--force --reason"):
        make_provider(backend, extract_store=store).extract_document(new_pdf)
    assert len(backend.bodies) == 1

    forced = new_pdf.model_copy(update={"force_reason": "servicer delivered a corrected appraisal"})
    make_provider(backend, extract_store=store).extract_document(forced)
    assert len(backend.bodies) == 2
    assert store.get(old_sha) is None  # moved, not deleted
    (archived,) = (tmp_path / "extracts" / "_archive").glob(f"{old_sha}__*.json")
    data = json.loads(archived.read_text())
    assert data["status"] == "reviewed" and data["_archived"]["reason"] == "servicer delivered a corrected appraisal"
    new = store.get("b" * 64)
    assert new.status == "draft" and new.supersedes == old_sha and new.force_reason.startswith("servicer")


def test_batch_run_with_raising_provider_completes(tmp_path, extraction_request, monkeypatch):
    # set-up (offline, once): extract and approve for three fake loans
    store = FileExtractStore(tmp_path / "extracts", clock=lambda: FIXED_TS)
    loans = {f"FAKE-00{i}": f"{i}" * 64 for i in (1, 2, 3)}
    for loan_id, sha in loans.items():
        req = extraction_request.model_copy(update={"file_sha256": sha, "loan_id": loan_id})
        make_provider(CapturingBackend(json.dumps(GOOD_EXTRACTION)), extract_store=store).extract_document(req)
        store.mark_reviewed(sha, reviewed_by="jdoe", reviewed_at=date(2026, 11, 20),
                            extract={"status": "reviewed", "loan_id": loan_id})

    # the batch (and a quarterly rerun) with a provider that raises on any call
    raising = RaisingBackend()
    provider = make_provider(raising, extract_store=store)
    for _quarter in ("2026Q3", "2026Q4"):
        results = {}
        with no_model_calls():
            for loan_id, sha in loans.items():
                extract = load_reviewed_extract(store, sha)
                assert extract is not None
                results[loan_id] = extract["loan_id"]
            # any attempted call inside the batch is refused before reaching the backend
            with pytest.raises(ModelCallForbidden):
                provider.extract_document(extraction_request.model_copy(update={"file_sha256": "c" * 64}))
            with pytest.raises(ModelCallForbidden):  # real backends carry the guard too
                FileReplayBackend(tmp_path / "replay").complete(b"{}")
        assert results == {k: k for k in loans}
    assert raising.calls == 0

    # worker processes: the environment variable has the same effect
    monkeypatch.setenv("AVM_NO_MODEL_CALLS", "1")
    with pytest.raises(ModelCallForbidden):
        provider.extract_document(extraction_request.model_copy(update={"file_sha256": "d" * 64}))
    assert raising.calls == 0
