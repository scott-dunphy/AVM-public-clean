"""``openai`` backend (added 2026-11-20 for a model comparison; Anthropic stays the default).

Uses the OpenAI Python SDK's Responses API with a strict JSON-schema text format:

    client.responses.create(
        model=<ai.model>, instructions=<system text>, max_output_tokens=<max_tokens>,
        input=[{"role": "user", "content": [<input_file per PDF>, {"type": "input_text", "text": <user text>}]}],
        text={"format": {"type": "json_schema", "name": "extraction", "schema": <response schema>, "strict": True}},
    )

Same contract as the anthropic backend: the model id comes only from config, the request is built only from the
already-built request bytes, an attached PDF goes in as the file itself, a truncated or refused reply is an error,
and the API key is read by the SDK from the environment (``OPENAI_API_KEY``), never from code or config.
"""

from __future__ import annotations

import json
from typing import Any

from avm.ai.backends.anthropic import DEFAULT_MAX_TOKENS, MAX_RETRIES
from avm.ai.errors import BackendConfigError, BackendError, DocumentTextBlocked
from avm.ai.guard import ensure_model_calls_allowed
from avm.ai.prompts import EXTRACT_TASKS


class OpenAIBackend:
    name = "openai"
    network = True

    def __init__(self, model: str | None, *, client: Any = None, allow_document_text: bool = False,
                 max_tokens: int = DEFAULT_MAX_TOKENS, effort: str | None = None, timeout: float | None = None) -> None:
        if not isinstance(model, str) or not model.strip():
            raise BackendConfigError("openai backend needs ai.model in config (no default model id)")
        self.model = model
        self.model_version = model
        self.allow_document_text = allow_document_text
        self.max_tokens = int(max_tokens)
        self.effort = effort
        self.timeout = timeout
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import openai as sdk
            except ImportError as e:  # pragma: no cover - depends on environment
                raise BackendConfigError("the 'openai' package is not installed (pip install openai)") from e
            kwargs: dict[str, Any] = {"max_retries": MAX_RETRIES}
            if self.timeout is not None:
                kwargs["timeout"] = self.timeout
            self._client = sdk.OpenAI(**kwargs)  # credentials from the environment only
        return self._client

    def build_params(self, body: bytes, attachments: tuple[Any, ...] = ()) -> dict[str, Any]:
        req = json.loads(body)
        if req.get("task") in EXTRACT_TASKS and not self.allow_document_text:
            raise DocumentTextBlocked("openai backend refuses document text while ai.allow_document_text is false")
        content: list[dict[str, Any]] = [
            {"type": "input_file", "filename": f"{a.sha256[:16]}.pdf",
             "file_data": f"data:{a.media_type};base64,{a.data_b64}"} for a in attachments]
        content.append({"type": "input_text", "text": req["user"]})
        params: dict[str, Any] = {
            "model": self.model,
            "instructions": req["system"],
            "max_output_tokens": self.max_tokens,
            "input": [{"role": "user", "content": content}],
            "text": {"format": {"type": "json_schema", "name": "extraction", "schema": req["response_schema"],
                                "strict": True}},
            "store": False,
        }
        if self.effort:
            params["reasoning"] = {"effort": self.effort}
        return params

    def complete(self, body: bytes, attachments: tuple[Any, ...] = ()) -> str:
        ensure_model_calls_allowed(f"{self.name} backend call")
        params = self.build_params(body, attachments)
        try:
            # streamed: a whole-roll read runs for minutes, and an idle connection is dropped before the reply
            # arrives (2026-11-20: R10 on gpt-6.1-sol failed with APIConnectionError)
            with self.client.responses.stream(**params) as st:
                resp = st.get_final_response()
        except (BackendConfigError, DocumentTextBlocked):
            raise
        except Exception as e:  # SDK errors (rate limit, connection, 4xx/5xx) end the proposal run
            raise BackendError(f"openai request failed: {type(e).__name__}: {e}") from e
        status = getattr(resp, "status", None)
        if status == "incomplete":
            reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
            raise BackendError("response truncated at max_tokens" if reason == "max_output_tokens"
                               else f"response incomplete ({reason})")
        for item in getattr(resp, "output", []) or []:
            for c in getattr(item, "content", None) or []:
                if getattr(c, "type", None) == "refusal":
                    raise BackendError("model refused the request")
        text = getattr(resp, "output_text", None)
        if not text:
            raise BackendError("response has no text")
        self.model_version = str(getattr(resp, "model", None) or self.model)
        return text
