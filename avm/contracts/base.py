"""Base model and canonical JSON for every contract.

Every contract model is a frozen pydantic v2 model that forbids unknown keys
and rejects NaN/inf.  ``hash(model)`` is the hash of its canonical JSON, so
models containing ``dict`` fields are still hashable.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


def canonical_json(obj: Any) -> str:
    """Canonical JSON text: sorted keys, compact separators, no NaN/inf.

    ``obj`` may be a pydantic model (dumped in JSON mode) or plain JSON data.
    This is the byte form hashed into ``EngineInput.input_hash``.
    """
    if isinstance(obj, BaseModel):
        obj = obj.model_dump(mode="json")
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_hex(text: str) -> str:
    """SHA-256 of UTF-8 text, lower-case hex."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Contract(BaseModel):
    """Base for all contract models: frozen, strict keys, finite floats."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        allow_inf_nan=False,
        validate_default=True,
        populate_by_name=True,
    )

    def __hash__(self) -> int:  # dict fields make the default field-hash fail
        return hash(canonical_json(self))


def additive_field(default: Any = None, **kw: Any) -> Any:
    """``Field`` for an additive (post-wave-1) contract field (docs/CONTRACT_CHANGES.md).

    The field is left out of the dump (and so of canonical JSON and every
    hash, e.g. ``EngineInput.input_hash``) while it equals its own default
    (``None``, ``False``, ``()`` or ``{}``), so documents written before the
    field existed keep byte-identical JSON and hashes.  Any other value,
    including an explicit ``False`` on a field whose default is ``None``, is
    written.  Mutable defaults are given as ``default_factory``.
    """
    from pydantic import Field

    if "default_factory" in kw:
        factory = kw["default_factory"]
        return Field(exclude_if=lambda v: v == factory(), **kw)
    return Field(default=default, exclude_if=lambda v: v is default or (v == default and type(v) is type(default)), **kw)


class Retired:
    """Mixin: keys a contract no longer has are dropped when an old document is read (never written).

    ``retired_keys`` names them.  Example: the valuation range (``low`` / ``high``), removed 2026-11-21 (user:
    "remove low and high"); result files and ``valuations.csv`` written before that still load.
    """

    retired_keys: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _drop_retired(cls, data: Any) -> Any:
        if isinstance(data, dict) and cls.retired_keys and not cls.retired_keys.isdisjoint(data):
            return {k: v for k, v in data.items() if k not in cls.retired_keys}
        return data


class FileRow(Contract):
    """Base for rows read from CSV/xlsx: empty strings become ``None``."""

    @model_validator(mode="before")
    @classmethod
    def _blank_to_none(cls, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: (None if isinstance(v, str) and v.strip() == "" else v) for k, v in data.items()}
        return data


__all__ = ["Contract", "FileRow", "Retired", "additive_field", "canonical_json", "sha256_hex"]
