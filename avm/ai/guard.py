"""Process-wide "no model calls" guard (decision 5a).

Batch runs, quarterly re-runs and valuation reruns read stored reviewed
extracts and approved mappings only.  The batch runner wraps its work in
``with no_model_calls_on_this_thread():`` (review 2026-11-25: the process-wide form blocked MetIQ calls on other
web-app threads while a batch ran) and sets ``AVM_NO_MODEL_CALLS=1`` for worker
processes); while active, ``MetIQProvider`` and every backend raise
``ModelCallForbidden`` before any request is built or any byte is sent.
The guard is a process-global counter (not a context variable) so it also
covers worker threads.

``no_model_calls_on_this_thread()`` forbids model calls on the calling thread
only: for work that runs on one thread next to other users' MetIQ work in the
same process (the web app's runs from document JSONs; 2026-11-22, code review).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from avm.ai.errors import ModelCallForbidden

ENV_VAR = "AVM_NO_MODEL_CALLS"
_lock = threading.Lock()
_depth = 0
_local = threading.local()


@contextmanager
def no_model_calls() -> Iterator[None]:
    """Forbid every model call in this process for the duration of the block (nestable)."""
    global _depth
    with _lock:
        _depth += 1
    try:
        yield
    finally:
        with _lock:
            _depth -= 1


@contextmanager
def no_model_calls_on_this_thread() -> Iterator[None]:
    """Forbid every model call made from the calling thread for the duration of the block (nestable).  Other threads
    are not affected."""
    _local.depth = getattr(_local, "depth", 0) + 1
    try:
        yield
    finally:
        _local.depth -= 1


def model_calls_forbidden() -> bool:
    return (_depth > 0 or getattr(_local, "depth", 0) > 0
            or os.environ.get(ENV_VAR, "").strip() not in ("", "0"))


def ensure_model_calls_allowed(what: str = "model call") -> None:
    if model_calls_forbidden():
        raise ModelCallForbidden(
            f"{what} attempted while model calls are forbidden (batch / rerun: use stored reviewed extracts "
            "and approved mappings only)"
        )


__all__ = ["ENV_VAR", "ensure_model_calls_allowed", "model_calls_forbidden", "no_model_calls",
           "no_model_calls_on_this_thread"]
