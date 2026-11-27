"""``anthropic`` backend with a mocked SDK client (never the live API)."""

from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from avm.ai.backends import build_backend
from avm.ai.backends.anthropic import AnthropicBackend
from avm.ai.provider import BackendConfigError, BackendError, DocumentTextBlocked, build_provider

from tests.ai.fakes import FAKE_ADDRESS, FAKE_PROPERTY, FIXED_TS, GOOD_EXTRACTION, MemoryExtractStore

CONFIG_MODEL = "model-id-from-config"  # placeholder: the real id lives in config/avm.yaml, never in code


class FakeMessages:
    def __init__(self, text: str, stop_reason: str = "end_turn", model: str = CONFIG_MODEL):
        self.text, self.stop_reason, self.model = text, stop_reason, model
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            model=self.model,
            stop_reason=self.stop_reason,
            stop_details=SimpleNamespace(category="cyber") if self.stop_reason == "refusal" else None,
            content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=self.text)],
        )

    def stream(self, **kwargs):  # the backend streams; the final message is what create would return
        msg = self.create(**kwargs)
        return contextlib.nullcontext(SimpleNamespace(get_final_message=lambda: msg))


class FakeClient:
    def __init__(self, text: str, **kw):
        self.messages = FakeMessages(text, **kw)
        self.beta = SimpleNamespace(messages=FakeMessages(text, **kw))


def _provider(cfg, client, **kw):
    """build_provider with fresh once-only stores."""
    return build_provider(cfg, client=client, extract_store=MemoryExtractStore(), **kw)


def _cfg(**extra):
    return {"enabled": True, "backend": "anthropic", "model": CONFIG_MODEL, **extra}


def test_model_required_from_config():
    with pytest.raises(BackendConfigError, match="ai.model"):
        build_backend({"enabled": True, "backend": "anthropic"}, client=FakeClient("{}"))
    with pytest.raises(BackendConfigError):
        AnthropicBackend("", client=FakeClient("{}"))


def test_request_shape_and_names_sent_as_printed(extraction_request):
    client = FakeClient(json.dumps(GOOD_EXTRACTION))
    provider = _provider(_cfg(allow_document_text=True), client, clock=lambda: FIXED_TS)
    prop = provider.extract_document(extraction_request)
    assert prop.fields["nra_sf"].value == 182400

    (call,) = client.messages.calls
    assert set(call) == {"model", "max_tokens", "system", "messages", "output_config"}
    assert call["model"] == CONFIG_MODEL  # forwarded verbatim from config
    assert call["max_tokens"] == 128000
    assert call["messages"][0]["role"] == "user" and len(call["messages"]) == 1
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["additionalProperties"] is False
    for banned in ("thinking", "temperature", "top_p", "top_k", "tool_choice", "tools"):
        assert banned not in call
    sent = call["messages"][0]["content"]
    assert FAKE_PROPERTY in sent and "PROPERTY_001" not in sent  # nothing is masked
    assert provider.last_audit.provider == "anthropic" and provider.last_audit.model_version == CONFIG_MODEL
    assert client.beta.messages.calls == []  # fallbacks off by default


def test_effort_and_opt_in_fallbacks(extraction_request):
    client = FakeClient(json.dumps(GOOD_EXTRACTION))
    provider = _provider(_cfg(effort="high", fallbacks="default", allow_document_text=True), client)
    provider.extract_document(extraction_request)
    (call,) = client.beta.messages.calls
    assert call["output_config"]["effort"] == "high"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]


def test_document_text_gate(extraction_request):
    client = FakeClient(json.dumps(GOOD_EXTRACTION))
    with pytest.raises(DocumentTextBlocked):
        _provider(_cfg(), client).extract_document(extraction_request)
    assert client.messages.calls == []
    prop = _provider(_cfg(allow_document_text=True), client).extract_document(extraction_request)
    assert prop.fields["cap_rate"].value == 0.0675
    sent = json.dumps(client.messages.calls[0], ensure_ascii=False)
    assert FAKE_PROPERTY in sent and FAKE_ADDRESS in sent  # the page text goes as printed (nothing is masked)


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_refusal_and_truncation_are_errors(extraction_request, stop):
    client = FakeClient(json.dumps(GOOD_EXTRACTION), stop_reason=stop)
    with pytest.raises(BackendError):
        _provider(_cfg(allow_document_text=True), client).extract_document(extraction_request)


def test_sdk_errors_wrapped(extraction_request):
    class Boom:
        def stream(self, **kw):
            raise RuntimeError("rate limited")

    client = SimpleNamespace(messages=Boom())
    with pytest.raises(BackendError, match="rate limited"):
        _provider(_cfg(allow_document_text=True), client).extract_document(extraction_request)


def test_attached_pdf_goes_as_a_document_block_and_never_into_the_audit(extraction_request, tmp_path):
    """2026-11-20: MetIQ reads the PDF itself. The file goes in as a base64 document block before the text; the request
    body (hashed, audited) names it by sha only."""
    import base64

    from avm.ai.schemas import Attachment

    data = b"%PDF-1.4 fake bytes"
    att = Attachment(media_type="application/pdf", sha256="ab" * 32, data_b64=base64.standard_b64encode(data).decode())
    req = extraction_request.model_copy(update={"attachments": (att,)})
    client = FakeClient(json.dumps(GOOD_EXTRACTION))
    provider = _provider(_cfg(allow_document_text=True), client, audit_dir=tmp_path)
    provider.extract_document(req)
    content = client.messages.calls[0]["messages"][0]["content"]
    assert content[0] == {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                                          "data": att.data_b64}}
    assert content[1]["type"] == "text" and att.data_b64 not in content[1]["text"]
    assert "output_config" in client.messages.calls[0]
    body = provider.last_audit.request_body
    assert att.data_b64 not in body and json.loads(body)["attachments"] == [{"media_type": "application/pdf",
                                                                             "sha256": "ab" * 32}]
    assert att.data_b64 not in "".join(p.read_text() for p in tmp_path.rglob("*.json"))


def test_effort_by_template_family():
    import json as _json

    from avm.ai.backends.anthropic import AnthropicBackend

    b = AnthropicBackend("m", allow_document_text=True, effort_by_template={"extract_unit_mix": "xhigh"})
    body = lambda tid: _json.dumps({"task": "extract_floor_plan", "prompt_template_id": tid, "system": "s", "user": "u",  # noqa: E731
                                    "response_schema": {"type": "object"}}).encode()
    assert b.build_params(body("extract_unit_mix.v5"))["output_config"]["effort"] == "xhigh"
    assert "effort" not in b.build_params(body("extract_floor_plan.v5"))["output_config"]


def test_batch_mode_sends_one_request_batch_and_reads_its_result():
    import json as _json
    from types import SimpleNamespace as NS

    from avm.ai.backends.anthropic import AnthropicBackend

    msg = NS(stop_reason="end_turn", content=[NS(type="text", text='{"ok": 1}')], model="m")

    class Batches:
        def __init__(self):
            self.calls = []

        def create(self, requests):
            self.calls.append(requests)
            return NS(id="b1", processing_status="in_progress")

        def retrieve(self, bid):
            return NS(id=bid, processing_status="ended")

        def results(self, bid):
            return iter([NS(custom_id="read", result=NS(type="succeeded", message=msg))])

    batches = Batches()
    client = NS(messages=NS(batches=batches))
    b = AnthropicBackend("m", client=client, allow_document_text=True, use_batch=True, batch_poll_seconds=0)
    body = _json.dumps({"task": "extract_floor_plan", "prompt_template_id": "extract_unit_mix.v5", "system": "s",
                        "user": "u", "response_schema": {"type": "object"}}).encode()
    assert b.complete(body) == '{"ok": 1}'
    assert len(batches.calls) == 1 and batches.calls[0][0]["params"]["model"] == "m"


def test_batch_that_never_ends_is_cancelled_at_the_deadline():
    import json as _json
    from types import SimpleNamespace as NS

    import pytest

    from avm.ai.backends.anthropic import AnthropicBackend
    from avm.ai.errors import BackendError

    cancelled = []

    class Batches:
        def create(self, requests):
            return NS(id="b1", processing_status="in_progress")

        def retrieve(self, bid):
            return NS(id=bid, processing_status="in_progress")

        def cancel(self, bid):
            cancelled.append(bid)

    client = NS(messages=NS(batches=Batches()))
    b = AnthropicBackend("m", client=client, allow_document_text=True, use_batch=True, batch_poll_seconds=0,
                         batch_max_wait_seconds=0)
    body = _json.dumps({"task": "mapping", "prompt_template_id": "x.v1", "system": "s", "user": "u",
                        "response_schema": {"type": "object"}}).encode()
    with pytest.raises(BackendError, match="not done"):
        b.complete(body)
    assert cancelled == ["b1"]
