"""``null`` backend: the default.  Every call raises ``ProviderDisabled``."""

from __future__ import annotations

from avm.ai.errors import ProviderDisabled


class NullBackend:
    name = "null"
    model_version = "none"
    network = False
    disabled = True

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        raise ProviderDisabled("AI backend is 'null' (default; batch runs never call a provider)")
