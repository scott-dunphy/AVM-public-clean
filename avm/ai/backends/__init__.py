"""Backends: the only place a vendor SDK is imported or a socket opened.

``build_backend`` chooses one from the ``ai:`` config block.  ``AiSettings``
(contracts) carries ``model`` since I1 but has no ``replay_dir``/``effort``/
``max_tokens`` keys and forbids extras, so the factory also accepts the raw
``ai:`` mapping and splits it.
Backend modules are imported lazily.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from avm.contracts import AiSettings
from avm.contracts.config import AI_BACKEND_KEYS

EXTRA_KEYS = ("model", *AI_BACKEND_KEYS)


def split_ai_config(ai: AiSettings | Mapping[str, Any] | None) -> tuple[AiSettings, dict[str, Any]]:
    """``(AiSettings, extras)`` from an ``AiSettings`` or the raw ``ai:`` mapping."""
    if ai is None:
        return AiSettings(), {}
    if isinstance(ai, AiSettings):
        return ai, {}
    known = set(AiSettings.model_fields)
    unknown = sorted(set(ai) - known - set(EXTRA_KEYS))
    if unknown:
        raise ValueError(f"unknown ai config key(s): {unknown}")
    settings = AiSettings(**{k: v for k, v in ai.items() if k in known})
    return settings, {k: ai[k] for k in EXTRA_KEYS if k in ai}


def build_backend(ai: AiSettings | Mapping[str, Any] | None = None, *, client: Any = None, env=None):
    """Backend for the config.  ``enabled: false`` or ``backend: null`` gives the null backend."""
    settings, extras = split_ai_config(ai)
    kind = settings.backend
    if not settings.enabled or kind == "null":
        from avm.ai.backends.null import NullBackend

        return NullBackend()
    if kind == "file_replay":
        from avm.ai.backends.file_replay import FileReplayBackend

        return FileReplayBackend(extras.get("replay_dir"))
    if kind == "http":
        unsupported = [k for k in ("use_batch", "effort", "effort_by_template", "model_by_template", "fallbacks")
                       if extras.get(k)]
        if unsupported:
            from avm.ai.errors import BackendConfigError

            raise BackendConfigError(f"ai.backend http does not support {unsupported}")
        from avm.ai.backends.http import HttpBackend

        timeout = extras.get("timeout")
        return HttpBackend.from_env(env, allow_document_text=settings.allow_document_text,
                                    timeout=120.0 if timeout is None else float(timeout))
    if kind == "anthropic":
        from avm.ai.backends.anthropic import DEFAULT_MAX_TOKENS, AnthropicBackend

        return AnthropicBackend(
            extras.get("model") or settings.model,
            client=client,
            allow_document_text=settings.allow_document_text,
            max_tokens=extras.get("max_tokens", DEFAULT_MAX_TOKENS),
            effort=extras.get("effort"),
            effort_by_template=extras.get("effort_by_template"),
            model_by_template=extras.get("model_by_template"),
            use_batch=bool(extras.get("use_batch", False)),
            batch_poll_seconds=float(extras.get("batch_poll_seconds", 15.0)),
            batch_max_wait_seconds=float(extras.get("batch_max_wait_seconds", 3 * 3600.0)),
            fallbacks=extras.get("fallbacks"),
            timeout=extras.get("timeout"),
        )
    if kind == "openai":
        unsupported = [k for k in ("use_batch", "effort_by_template", "model_by_template", "fallbacks") if extras.get(k)]
        if unsupported:
            from avm.ai.errors import BackendConfigError

            raise BackendConfigError(f"ai.backend openai does not support {unsupported}")
        from avm.ai.backends.anthropic import DEFAULT_MAX_TOKENS
        from avm.ai.backends.openai import OpenAIBackend

        return OpenAIBackend(
            extras.get("model") or settings.model,
            client=client,
            allow_document_text=settings.allow_document_text,
            max_tokens=extras.get("max_tokens", DEFAULT_MAX_TOKENS),
            effort=extras.get("effort"),
            timeout=extras.get("timeout"),
        )
    raise ValueError(f"unknown ai.backend {kind!r} (null, file_replay, http, anthropic, openai)")


__all__ = ["EXTRA_KEYS", "build_backend", "split_ai_config"]
