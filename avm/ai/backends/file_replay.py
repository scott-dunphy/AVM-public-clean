"""``file_replay`` backend: returns recorded responses (tests, air-gapped review).

Recordings live in ``replay_dir/{request_sha256}.json`` as
``{"request_sha256", "model_version", "response_raw", "request_body"?}``.
The key is the SHA-256 of the exact request bytes (nothing is masked), so a
recording replays only for an identical request.  ``RecordingBackend`` wraps
another backend and writes recordings.  No network access.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from avm.ai.errors import BackendConfigError, ReplayMissing
from avm.ai.guard import ensure_model_calls_allowed


def request_key(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class FileReplayBackend:
    name = "file_replay"
    network = False

    def __init__(self, replay_dir: Path | str | None, *, store_request: bool = True) -> None:
        if replay_dir is None:
            raise BackendConfigError("file_replay backend needs a replay directory (ai.replay_dir)")
        self.replay_dir = Path(replay_dir)
        self.store_request = store_request
        self.model_version = "replay"
        self.requests: list[bytes] = []  # every body received, in order

    def path_for(self, body: bytes) -> Path:
        return self.replay_dir / f"{request_key(body)}.json"

    def record(self, body: bytes, response_raw: str, *, model_version: str = "replay") -> Path:
        """Store ``response_raw`` as the answer to ``body``."""
        self.replay_dir.mkdir(parents=True, exist_ok=True)
        rec = {"request_sha256": request_key(body), "model_version": model_version, "response_raw": response_raw}
        if self.store_request:
            rec["request_body"] = body.decode("utf-8")
        path = self.path_for(body)
        path.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        return path

    def complete(self, body: bytes, attachments: tuple = ()) -> str:  # the body names attachments by sha
        ensure_model_calls_allowed(f"{self.name} backend call")
        self.requests.append(body)
        path = self.path_for(body)
        if not path.exists():
            raise ReplayMissing(f"no recorded response for request {request_key(body)} in {self.replay_dir}")
        rec = json.loads(path.read_text())
        self.model_version = rec.get("model_version", "replay")
        return rec["response_raw"]


class RecordingBackend:
    """Wraps a backend and records each response for later replay."""

    def __init__(self, inner, replay: FileReplayBackend) -> None:
        self.inner = inner
        self.replay = replay
        self.name = inner.name
        self.network = inner.network

    @property
    def model_version(self) -> str:
        return self.inner.model_version

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        ensure_model_calls_allowed(f"{self.name} backend call")
        raw = self.inner.complete(body, attachments=attachments) if attachments else self.inner.complete(body)
        self.replay.record(body, raw, model_version=self.inner.model_version)
        return raw
