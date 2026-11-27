"""Per-loan JSON writer: ``output/bridge/{loan_id}.json`` = the ``EngineResult`` (C.10).

The document is the result's own JSON (it embeds the ``EngineInput`` under
``inputs``), indented, in model field order, with a trailing newline.  Same
result -> identical bytes; only ``meta.run_at`` (stamped by the CLI) varies
between runs.

NCREIF licence (H.1): unless ``inputs.settings.index.embed_series`` is true the
document is *redacted*: the raw quarterly series are removed and only products
remain.  Concretely

* ``inputs.ncreif`` (and each of its ``fallbacks``) loses ``income_return``,
  ``capital_return``, ``price_change``, ``mvi`` and ``cap_rate``; it keeps
  ``vintage``, ``cut``, ``quarters``, ``prop_count``, ``last_published``, ``prov``
  and gains ``"series_redacted": true``;
* ``indexing`` loses ``a_q`` and ``income_q``; it keeps the
  products (``A``, ``I``, values, weights)
  and gains ``"series_redacted": true``;
* ``inputs.input_hash`` is dropped (it would not match the redacted content);
  ``meta.input_hash`` still records the hash of the full input that was run.

A redacted document is therefore not re-validatable as an ``EngineResult``:
``read`` raises ``RedactedDocumentError`` for it; ``read_document`` returns the
plain dict and ``is_redacted`` tells the two apart.  A document is redacted only
when there is something to remove (``ncreif`` or ``indexing`` present).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from avm.contracts import EngineResult
from avm.reporting.atomic import write_text

TOP_LEVEL_KEYS: tuple[str, ...] = (
    "meta", "inputs", "schedule", "rollover", "dcf", "in_place", "indexing", "reconciliation", "bridge",
    "sensitivities", "flags",
)  # fmt: skip
"""Top-level keys of the bridge JSON, in order (C.10)."""

SERIES_FIELDS: tuple[str, ...] = ("income_return", "capital_return", "price_change", "mvi", "cap_rate")
"""Raw NCREIF series fields of ``IndexSeries`` removed when the series is not embedded (H.1)."""

INDEXING_SERIES_FIELDS: tuple[str, ...] = ("a_q", "income_q")
"""Raw per-quarter fields of the ``indexing`` block removed when the series is not embedded (H.1)."""

REDACTED_MARK = "series_redacted"


class RedactedDocumentError(ValueError):
    """The bridge JSON had its NCREIF series removed (H.1) and cannot be loaded as an ``EngineResult``."""


def redact_series(series: dict[str, Any]) -> None:
    """Remove the raw quarterly fields from a dumped ``IndexSeries`` (and its fallbacks), in place (H.1)."""
    for k in SERIES_FIELDS:
        series.pop(k, None)
    series[REDACTED_MARK] = True
    for fb in series.get("fallbacks") or ():
        redact_series(fb)


def needs_redaction(result: EngineResult) -> bool:
    """True when the result carries NCREIF series values that ``embed_series = false`` forbids publishing."""
    if result.inputs.settings.index.embed_series:
        return False
    return result.inputs.ncreif is not None or result.indexing is not None


def to_document(result: EngineResult, *, redact: bool | None = None) -> dict[str, Any]:
    """The bridge JSON as a dict. ``redact=None`` follows ``needs_redaction``; ``False`` forces the full document."""
    doc: dict[str, Any] = result.model_dump(mode="json")
    if redact is None:
        redact = needs_redaction(result)
    if redact:
        doc["inputs"].pop("input_hash", None)
        if doc["inputs"].get("ncreif") is not None:
            redact_series(doc["inputs"]["ncreif"])
        if doc.get("indexing") is not None:
            for k in INDEXING_SERIES_FIELDS:
                doc["indexing"].pop(k, None)
            doc["indexing"][REDACTED_MARK] = True
    return doc


def dumps(result: EngineResult, *, redact: bool | None = None) -> str:
    """Canonical text of the bridge JSON (redacted per ``to_document``)."""
    if not (needs_redaction(result) if redact is None else redact):
        return result.model_dump_json(indent=2) + "\n"
    return json.dumps(to_document(result, redact=True), indent=2, ensure_ascii=False) + "\n"


def write(result: EngineResult, path: str | os.PathLike[str], run_at: datetime | None = None, *,
          redact: bool | None = None) -> Path:
    """Write ``result`` to ``path`` atomically. ``run_at`` (optional) stamps ``meta.run_at``."""
    if run_at is not None:
        result = result.model_copy(update={"meta": result.meta.model_copy(update={"run_at": run_at})})
    return write_text(path, dumps(result, redact=redact))


def is_redacted(doc: dict[str, Any]) -> bool:
    """True for a document written with the NCREIF series removed."""
    ix = doc.get("indexing") or {}
    nc = (doc.get("inputs") or {}).get("ncreif") or {}
    return bool(ix.get(REDACTED_MARK) or nc.get(REDACTED_MARK))


def read_document(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load a bridge JSON as a plain dict (works for redacted and full documents)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read(path: str | os.PathLike[str]) -> EngineResult:
    """Load a full bridge JSON back into an ``EngineResult`` (validates, including the input hash).

    Raises ``RedactedDocumentError`` for a redacted document (use ``read_document``).
    """
    text = Path(path).read_text(encoding="utf-8")
    if is_redacted(json.loads(text)):
        raise RedactedDocumentError(f"{path}: NCREIF series redacted (index.embed_series = false); "
                                    "not loadable as EngineResult, use read_document")
    return EngineResult.model_validate_json(text)


__all__ = [
    "INDEXING_SERIES_FIELDS",
    "REDACTED_MARK",
    "SERIES_FIELDS",
    "TOP_LEVEL_KEYS",
    "RedactedDocumentError",
    "dumps",
    "is_redacted",
    "needs_redaction",
    "read",
    "read_document",
    "redact_series",
    "to_document",
    "write",
]
