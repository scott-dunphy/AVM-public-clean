"""``http`` backend: generic JSON-over-HTTPS adapter (``AVM_AI_ENDPOINT`` / ``AVM_AI_MODEL``).

POSTs the request bytes unchanged (``Content-Type: application/json``,
``X-AVM-Model: <model>``, optional ``Authorization: Bearer $AVM_AI_API_KEY``)
and expects a JSON object ``{"output_text": "<model reply>", "model"?: "..."}``.
Refuses document-extraction requests unless ``allow_document_text`` is set
(``ai.allow_document_text``, default false).  HTTPS only.

Redirects are never followed: a 3xx reply is a failed request. The bearer token
is therefore sent only to the configured endpoint, never to another host or
downgraded to plain http.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Mapping
from urllib.parse import urlparse

from avm.ai.errors import BackendConfigError, BackendError, DocumentTextBlocked
from avm.ai.guard import ensure_model_calls_allowed
from avm.ai.prompts import EXTRACT_TASKS


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Declines every redirect; the 3xx response then surfaces as an ``HTTPError``."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


def body_task(body: bytes) -> str:
    try:
        return str(json.loads(body).get("task", ""))
    except (ValueError, AttributeError):
        return ""


class HttpBackend:
    name = "http"
    network = True

    def __init__(
        self,
        endpoint: str,
        model: str,
        *,
        allow_document_text: bool = False,
        api_key: str | None = None,
        timeout: float = 120.0,
    ) -> None:
        if not endpoint or urlparse(endpoint).scheme != "https":
            raise BackendConfigError("http backend needs an https:// endpoint (AVM_AI_ENDPOINT)")
        if not model:
            raise BackendConfigError("http backend needs a model id (AVM_AI_MODEL)")
        self.endpoint = endpoint
        self.model = model
        self.model_version = model
        self.allow_document_text = allow_document_text
        self._api_key = api_key
        self.timeout = timeout

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, allow_document_text: bool = False,
                 timeout: float = 120.0) -> HttpBackend:
        env = os.environ if env is None else env
        return cls(
            env.get("AVM_AI_ENDPOINT", ""),
            env.get("AVM_AI_MODEL", ""),
            allow_document_text=allow_document_text,
            api_key=env.get("AVM_AI_API_KEY"),
            timeout=timeout,
        )

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        ensure_model_calls_allowed(f"{self.name} backend call")
        if attachments:  # the MetIQ endpoint receives the file itself beside the request (base64)
            req = json.loads(body)
            req["attachments"] = [{"media_type": a.media_type, "sha256": a.sha256, "data_base64": a.data_b64}
                                  for a in attachments]
            body = json.dumps(req, sort_keys=True).encode("utf-8")
        if body_task(body) in EXTRACT_TASKS and not self.allow_document_text:
            raise DocumentTextBlocked("http backend refuses document text while ai.allow_document_text is false")
        headers = {"Content-Type": "application/json", "X-AVM-Model": self.model}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(self.endpoint, data=body, headers=headers, method="POST")
        try:
            with _opener().open(request, timeout=self.timeout) as resp:  # noqa: S310 (https enforced, no redirects)
                payload = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise BackendError(f"http backend request failed: {e}") from e
        if not isinstance(payload, dict) or not isinstance(payload.get("output_text"), str):
            raise BackendError("http backend response lacks 'output_text'")
        self.model_version = str(payload.get("model") or self.model)
        return payload["output_text"]
