"""Nothing sent to MetIQ is masked (2026-11-20, user: "We do not need to mask anything"), and the document-text gate.

Replaces the E.2 redaction tests: loan ids, property names, addresses, emails and tenant names reach the backend
bytes as printed on every path; context-only fields still never leave.
"""

from __future__ import annotations

import json

import pytest

from avm.ai.backends import build_backend
from avm.ai.backends.file_replay import FileReplayBackend
from avm.ai.backends.http import HttpBackend
from avm.ai.provider import DocumentTextBlocked, ExtractionProposal
from avm.contracts import AiSettings

from tests.ai.fakes import (
    FAKE_ADDRESS,
    FAKE_PROPERTY,
    FAKE_TENANTS,
    GOOD_EXTRACTION,
    CapturingBackend,
    make_provider,
)


def test_names_reach_the_backend_as_printed(extraction_request, tmp_path):
    """Asserts on the exact bytes passed to the backend for an extraction request."""
    capture = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    prop = make_provider(capture, audit_dir=tmp_path / "audit").extract_document(extraction_request)
    # the same request through file_replay (allowed with allow_document_text false: not a network backend)
    replay = FileReplayBackend(tmp_path / "replay")
    replay.record(capture.bodies[0], capture.reply)
    ex = make_provider(replay, AiSettings(enabled=True, backend="file_replay")).extract_document(extraction_request)

    sent = [b.decode("utf-8") for b in (*capture.bodies, *replay.requests)]
    assert len(sent) == 2 and sent[0] == sent[1]
    for text in sent:
        json.loads(text)  # one canonical JSON document
        assert "_001" not in text  # no tokens anywhere
        assert FAKE_PROPERTY in text and FAKE_ADDRESS in text and FAKE_TENANTS[0] in text
        # context-only fields never leave
        assert "redaction_terms" not in text and "file_sha256" not in text

    # the audit stores the body exactly as sent
    audit = json.loads((tmp_path / "audit" / f"{prop.ai_run_id}.json").read_text())
    assert audit["request_body"] == sent[0] and "redaction_summary" not in audit

    assert isinstance(ex, ExtractionProposal)
    assert ex.fields["value_as_is"].value == 48500000


def test_document_text_blocked_by_default_for_http(extraction_request, monkeypatch):
    calls = []

    def fake_urlopen(*a, **k):  # pragma: no cover - must never be reached
        calls.append(a)
        raise AssertionError("urlopen called")

    class _FakeOpener:  # the http backend opens through its no-redirect opener (avm.ai.backends.http._opener)
        def open(self, *a, **k):
            return fake_urlopen(*a, **k)

    monkeypatch.setattr("avm.ai.backends.http._opener", lambda: _FakeOpener())
    env = {"AVM_AI_ENDPOINT": "https://ai.example.invalid/v1/standardize", "AVM_AI_MODEL": "on-prem-model"}
    settings = AiSettings(enabled=True, backend="http")
    assert settings.allow_document_text is False  # contract default
    backend = build_backend(settings, env=env)
    assert isinstance(backend, HttpBackend)
    provider = make_provider(backend, settings)
    with pytest.raises(DocumentTextBlocked):
        provider.extract_document(extraction_request)
    # the backend refuses on its own too, if handed extraction bytes directly
    capture = CapturingBackend(json.dumps(GOOD_EXTRACTION))
    make_provider(capture).extract_document(extraction_request)
    with pytest.raises(DocumentTextBlocked):
        backend.complete(capture.bodies[0])
    assert calls == []


def test_http_backend_requires_https():
    from avm.ai.provider import BackendConfigError

    with pytest.raises(BackendConfigError):
        HttpBackend("http://plain.example.invalid", "m")
    with pytest.raises(BackendConfigError):
        HttpBackend.from_env({})
