"""``anthropic`` backend (first vendor backend, decided 2026-11-19; plan E.2, H.2 #10).

Uses the Anthropic Python SDK's Messages API with structured outputs:

    client.messages.create(
        model=<ai.model>, max_tokens=128000,
        system=<rendered system text>,
        messages=[{"role": "user", "content": <rendered user text>}],
        output_config={"format": {"type": "json_schema", "schema": <response schema>}},
    )

The model id comes only from config (``ai.model``); there is no default.  No
``thinking`` override, sampling parameters, prefill or forced ``tool_choice``
is sent (current models reject them).  ``stop_reason`` ``refusal`` and
``max_tokens`` are errors; the reply is the first ``text`` block.  The call is
built only from the request bytes (sent as is: nothing is masked).  The SDK is imported
lazily, and only when no client is injected (tests inject a fake client and
never reach the network).  The API key is read by the SDK from the
environment (``ANTHROPIC_API_KEY`` or an ``ant auth`` profile), never from
code or config.

Server-side refusal ``fallbacks`` are off by default: a fallback would send
the request to a model the config did not name.  Pass ``fallbacks`` to opt in.
"""

from __future__ import annotations

import json
from typing import Any

from avm.ai.errors import BackendConfigError, BackendError, DocumentTextBlocked
from avm.ai.guard import ensure_model_calls_allowed
from avm.ai.prompts import EXTRACT_TASKS

DEFAULT_MAX_TOKENS = 128000
FALLBACK_BETA = "server-side-fallback-2026-07-01"


MAX_RETRIES = 5
"""SDK retries (with exponential backoff) on connection errors, 408/409/429 and 5xx before a read fails."""


class AnthropicBackend:
    name = "anthropic"
    network = True

    def __init__(
        self,
        model: str | None,
        *,
        client: Any = None,
        allow_document_text: bool = False,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        effort: str | None = None,
        fallbacks: str | list[dict[str, str]] | None = None,
        timeout: float | None = None,
        effort_by_template: dict[str, str] | None = None,
        model_by_template: dict[str, str] | None = None,
        use_batch: bool = False,
        batch_poll_seconds: float = 15.0,
        batch_max_wait_seconds: float = 3 * 3600.0,
    ) -> None:
        if not isinstance(model, str) or not model.strip():
            raise BackendConfigError("anthropic backend needs ai.model in config (no default model id)")
        self.model = model
        self.model_version = model
        self.allow_document_text = allow_document_text
        self.max_tokens = int(max_tokens)
        self.effort = effort
        # per prompt family, e.g. {"extract_unit_mix": "xhigh"}: a harder read can think longer than the rest
        self.effort_by_template = dict(effort_by_template or {})
        # per prompt family, e.g. {"classify_document": <a small model id>} (2026-11-21: a small model sorts documents)
        self.model_by_template = dict(model_by_template or {})
        # Message Batches API (2026-11-20, user: test runs at half price): each read is a one-request batch, waited
        # for here, so the pipeline is unchanged; replies take minutes rather than seconds
        self.use_batch = use_batch
        self.batch_poll_seconds = batch_poll_seconds
        self.batch_max_wait_seconds = batch_max_wait_seconds
        if use_batch and fallbacks:
            raise BackendConfigError("ai.use_batch and ai.fallbacks cannot be combined (a batch request has no fallbacks)")
        self.fallbacks = fallbacks
        self.timeout = timeout
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            try:
                import anthropic as sdk
            except ImportError as e:  # pragma: no cover - depends on environment
                raise BackendConfigError("the 'anthropic' package is not installed (pip install anthropic)") from e
            kwargs: dict[str, Any] = {}
            if self.timeout is not None:
                kwargs["timeout"] = self.timeout
            # connection drops and 429/5xx are retried with backoff by the SDK; 6 tries rides out a short network
            # blip during a batch (2026-11-20: one dropped connection failed a whole loan)
            kwargs.setdefault("max_retries", MAX_RETRIES)
            self._client = sdk.Anthropic(**kwargs)  # credentials from the environment only
        return self._client

    def build_params(self, body: bytes, attachments: tuple[Any, ...] = ()) -> dict[str, Any]:
        """Messages API parameters for the request bytes (no network). An attached PDF goes in as a base64 document
        block before the text (limits: 32 MB request, 600 pages)."""
        req = json.loads(body)
        if req.get("task") in EXTRACT_TASKS and not self.allow_document_text:
            raise DocumentTextBlocked("anthropic backend refuses document text while ai.allow_document_text is false")
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": req["response_schema"]}}
        family = str(req.get("prompt_template_id") or "").split(".v")[0]
        effort = self.effort_by_template.get(family) or self.effort
        if effort:
            output_config["effort"] = effort
        return {
            "model": self.model_by_template.get(family) or self.model,
            "max_tokens": self.max_tokens,
            "system": req["system"],
            "messages": [{"role": "user", "content": [
                *({"type": "document", "source": {"type": "base64", "media_type": a.media_type, "data": a.data_b64}}
                  for a in attachments),
                {"type": "text", "text": req["user"]}] if attachments else req["user"]}],
            "output_config": output_config,
        }

    def complete(self, body: bytes, attachments: tuple[Any, ...] = ()) -> str:
        ensure_model_calls_allowed(f"{self.name} backend call")
        params = self.build_params(body, attachments)
        if self.use_batch:
            return self._finish(self._complete_batch(params))
        try:
            # streamed: a long transcription (a big rent roll) runs past a minute, and an idle non-streaming
            # connection is dropped by the server before the response arrives (2026-11-20, 72-unit rent roll)
            if self.fallbacks:
                with self.client.beta.messages.stream(**params, betas=[FALLBACK_BETA], fallbacks=self.fallbacks) as st:
                    resp = st.get_final_message()
            else:
                with self.client.messages.stream(**params) as st:
                    resp = st.get_final_message()
        except (BackendConfigError, DocumentTextBlocked):
            raise
        except Exception as e:  # SDK errors (rate limit, connection, 4xx/5xx) end the proposal run
            raise BackendError(f"anthropic request failed: {type(e).__name__}: {e}") from e
        return self._finish(resp)

    def complete_many(self, bodies: list[bytes]) -> list[str | BackendError]:
        """Several requests at once (document classification): one Message Batch when ``use_batch``, else one call
        each.  Returns each reply's text, or the ``BackendError`` that request ended with, in request order."""
        ensure_model_calls_allowed(f"{self.name} backend call")
        if not self.use_batch or len(bodies) < 2:
            out: list[str | BackendError] = []
            for b in bodies:
                try:
                    out.append(self.complete(b))
                except BackendError as e:
                    out.append(e)
            return out
        params = [self.build_params(b) for b in bodies]
        results = self._run_batch([(f"r{i}", p) for i, p in enumerate(params)])
        out = []
        for i in range(len(bodies)):
            r = results.get(f"r{i}")
            if r is None:
                out.append(BackendError("batch returned no result for this request"))
                continue
            try:
                out.append(self._finish(self._succeeded(r)))
            except BackendError as e:
                out.append(e)
        return out

    @staticmethod
    def _succeeded(result: Any) -> Any:
        if result.type != "succeeded":
            detail = getattr(getattr(result, "error", None), "error", None) or getattr(result, "error", None)
            raise BackendError(f"anthropic batch request {result.type}: {detail}")
        return result.message

    def _complete_batch(self, params: dict[str, Any]) -> Any:
        return self._succeeded(self._run_batch([("read", params)])["read"])

    def _run_batch(self, requests: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
        """Submit one Message Batch, wait for it, and return ``{custom_id: result}``."""
        import time

        batch = None
        ended = False
        try:
            # created without SDK retries: a retried create after a dropped connection can leave two billed batches
            create = self.client.with_options(max_retries=0) if hasattr(self.client, "with_options") else self.client
            batch = create.messages.batches.create(requests=[{"custom_id": c, "params": p} for c, p in requests])
            deadline = time.monotonic() + self.batch_max_wait_seconds
            while batch.processing_status != "ended":
                if time.monotonic() > deadline:
                    raise BackendError(f"batch {batch.id} not done after {self.batch_max_wait_seconds:,.0f} s")
                time.sleep(self.batch_poll_seconds)
                batch = self.client.messages.batches.retrieve(batch.id)
            ended = True
            results = {r.custom_id: r.result for r in self.client.messages.batches.results(batch.id)}
        except (BackendConfigError, DocumentTextBlocked, BackendError):
            raise
        except Exception as e:  # SDK errors end the proposal run
            raise BackendError(f"anthropic batch request failed: {type(e).__name__}: {e}") from e
        finally:
            if batch is not None and not ended:  # timed out or interrupted (Ctrl-C): stop the billed work
                try:
                    self.client.messages.batches.cancel(batch.id)
                except Exception:  # noqa: BLE001,S110  best effort
                    pass
        return results

    def _finish(self, resp: Any) -> str:
        stop = getattr(resp, "stop_reason", None)
        if stop == "refusal":
            details = getattr(resp, "stop_details", None)
            raise BackendError(f"model refused the request (category={getattr(details, 'category', None)})")
        if stop == "max_tokens":
            raise BackendError("response truncated at max_tokens")
        text = next((b.text for b in getattr(resp, "content", []) or [] if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise BackendError("response has no text block")
        self.model_version = str(getattr(resp, "model", None) or self.model)
        return text
