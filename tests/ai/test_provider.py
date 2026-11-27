"""E.2 provider interface: null backend, file_replay round trip, backend factory."""

from __future__ import annotations

import json

import pytest

from avm.ai.backends import build_backend, split_ai_config
from avm.ai.backends.file_replay import FileReplayBackend, RecordingBackend
from avm.ai.backends.null import NullBackend
from avm.ai.provider import (
    ExtractionProposal,
    ProposalRejected,
    ProviderDisabled,
    MetIQProvider,
    ReplayMissing,
    StandardizationProvider,
    build_provider,
)
from avm.contracts import AiSettings

from tests.ai.fakes import FIXED_TS, GOOD_EXTRACTION, CapturingBackend, MemoryExtractStore, make_provider


def test_null_backend_raises_disabled(extraction_request):
    for cfg in (None, AiSettings(), {"enabled": True, "backend": "null"}, {"enabled": False, "backend": "anthropic"}):
        provider = build_provider(cfg, extract_store=MemoryExtractStore())
        assert isinstance(provider.backend, NullBackend)
        assert isinstance(provider, StandardizationProvider)
        with pytest.raises(ProviderDisabled):
            provider.extract_document(extraction_request)
    with pytest.raises(ProviderDisabled):
        NullBackend().complete(b"{}")


def test_file_replay_roundtrip(tmp_path, extraction_request):
    replay_dir = tmp_path / "replay"
    # 1. record: a fake "live" backend answers once; the recording wrapper stores the answer
    live = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    recorder = RecordingBackend(live, FileReplayBackend(replay_dir))
    first = make_provider(recorder).extract_document(extraction_request)
    assert len(list(replay_dir.glob("*.json"))) == 1

    # 2. replay: same request through the file_replay backend built from config, no live backend
    provider = build_provider({"enabled": True, "backend": "file_replay", "replay_dir": str(replay_dir)},
                              extract_store=MemoryExtractStore(), clock=lambda: FIXED_TS)
    assert isinstance(provider.backend, FileReplayBackend)
    second = provider.extract_document(extraction_request)
    assert provider.backend.requests == live.bodies  # identical request bytes
    assert second == first
    assert isinstance(second, ExtractionProposal)
    assert second.fields["nra_sf"].page == 13
    assert second.ai_run_id and second.ai_run_id.startswith("2026-11-19T15-30-00Z_")

    # a different request has no recording
    other = extraction_request.model_copy(update={"file_sha256": "b" * 64, "pages": extraction_request.pages[:2]})
    with pytest.raises(ReplayMissing):
        provider.extract_document(other)


def test_rejected_response_retried_twice_then_audited(tmp_path, extraction_request):
    backend = CapturingBackend("Here is the extract: {}")
    provider = make_provider(backend, audit_dir=tmp_path / "extracts" / "_audit")
    with pytest.raises(ProposalRejected):
        provider.extract_document(extraction_request)
    assert len(backend.bodies) == 3  # two fresh retries, no repair
    rec = provider.last_audit
    assert rec.status == "rejected" and rec.attempts == 3 and rec.proposal is None
    assert (tmp_path / "extracts" / "_audit" / f"{rec.run_id}.json").exists()


def test_retry_succeeds_on_second_answer(extraction_request):
    answers = iter(["```json\n{}\n```", json.dumps(GOOD_EXTRACTION)])
    backend = CapturingBackend(lambda body: next(answers))
    prop = make_provider(backend).extract_document(extraction_request)
    assert prop.fields["cap_rate"].value == 0.0675


def test_split_ai_config_carries_model_outside_contract():
    settings, extras = split_ai_config({"enabled": True, "backend": "anthropic", "model": "model-from-config",
                                        "allow_document_text": False})
    assert settings.backend == "anthropic" and extras == {"model": "model-from-config"}
    with pytest.raises(ValueError):
        split_ai_config({"enabled": True, "bogus": 1})
    with pytest.raises(ValueError):
        build_backend({"enabled": True, "backend": "openai-compat"})


def test_provider_is_protocol_instance():
    assert isinstance(MetIQProvider(NullBackend()), StandardizationProvider)


def test_extraction_skipping_required_fields_is_retried(tmp_path, extraction_request):
    """Seen live: a reply with only effective_date (everything else neither found nor not_found).  It is rejected,
    so the one retry reads again instead of storing a near-empty extract that can never be re-read."""
    from avm.ai.provider import FileExtractStore
    from tests.ai.fakes import EXTRACT_FIELDS, GOOD_EXTRACTION, wire_extraction

    thin = wire_extraction({"effective_date": EXTRACT_FIELDS["effective_date"]}, not_found=())
    answers = iter([json.dumps(thin), json.dumps(GOOD_EXTRACTION)])
    backend = CapturingBackend(lambda body: next(answers))
    store = FileExtractStore(tmp_path / "extracts", clock=lambda: FIXED_TS)
    prop = make_provider(backend, extract_store=store).extract_document(extraction_request)
    assert len(backend.bodies) == 2 and "value_as_is" in prop.fields
