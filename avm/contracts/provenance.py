"""Provenance record and ``Sourced[T]`` wrapper (C.11)."""

from __future__ import annotations

from datetime import date
from typing import Generic, TypeVar

from pydantic import Field

from avm.contracts.base import Contract
from avm.contracts.enums import ExtractedBy, SourceType

T = TypeVar("T")


class Provenance(Contract):
    """Where a value came from (C.11).

    ``locator`` examples: ``"Sheet1!D14"``, ``"page 47"``, ``"row 12"``,
    ``"assumptions.csv row 318"``.  For appraisal/PDF extracts the page is in
    ``locator`` (``"page 47"``) and the verbatim quote in ``raw_text``.

    Row numbers in CSV locators are spreadsheet rows: the header is row 1 and
    the first data row is row 2 (so a locator opens at the right line in
    Excel).  ``source_file`` is relative to the data root (``avm_data``).
    """

    source_type: SourceType
    source_file: str | None = None
    file_sha256: str | None = None
    locator: str | None = None
    raw_text: str | None = None
    extracted_by: ExtractedBy = ExtractedBy.DETERMINISTIC
    ai_extracted: bool = False
    mapping_id: str | None = None
    mapping_version: int | None = None
    ai_run_id: str | None = None
    reviewed_by: str | None = None
    reviewed_at: date | None = None
    as_of: date | None = None
    source_quality: int | None = Field(default=None, ge=1, le=5)
    resolution_level: str | None = None
    derived_from: tuple[str, ...] | None = None
    note: str | None = None


class Sourced(Contract, Generic[T]):
    """A value with its unit and provenance: ``{value, unit, prov}`` (C.11).

    ``unit`` is free text from the vocabulary in B.1/C.8 (``rate``,
    ``usd``, ``usd_psf_year``, ``months``, ``share``, ``sf``, ``date``...).
    """

    value: T
    unit: str
    prov: Provenance


class ProvenanceRecord(Provenance):
    """One line of ``standardized/{loan_id}/provenance.jsonl`` (C.11)."""

    table: str
    row_key: str
    column: str


def default_prov(note: str | None = None) -> Provenance:
    """Provenance for a value that is a coded default (``source_type=default``)."""
    return Provenance(source_type=SourceType.DEFAULT, note=note)


def derived_prov(*paths: str, note: str | None = None) -> Provenance:
    """Provenance for a value derived from other fields (``source_type=derived``)."""
    return Provenance(source_type=SourceType.DERIVED, derived_from=tuple(paths), note=note)


__all__ = ["Provenance", "ProvenanceRecord", "Sourced", "default_prov", "derived_prov"]
