"""Fake, synthetic AI-test data, fake backends and fixtures (re-exported by conftest). No network, no API key."""

from __future__ import annotations

import socket
from datetime import UTC, datetime

import pytest

from avm.ai.provider import (
    ExtractEntry,
    ExtractionRequest,
    Page,
    MetIQProvider,
    appraisal_target_schema,
)
from avm.contracts import AiSettings

# Synthetic names: none of these refer to a real tenant, property or loan.
FAKE_TENANTS = ("Bluefin Analytics LLC", "Harbor Lane Dental PC", "Ostrava Pretzel Works")
FAKE_PROPERTY = "Quillmark Tower"
FAKE_ADDRESS = "4471 Juniper Ridge Pkwy"
FAKE_LOAN = "LN-90210-FAKE"
# nothing sent to MetIQ is masked (2026-11-20, user: "We do not need to mask anything"): these reach the backend
# as printed wherever the request holds them
FAKE_RAW_NAMES = (FAKE_PROPERTY, FAKE_ADDRESS, FAKE_LOAN)

FIXED_TS = datetime(2026, 11, 19, 15, 30, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Any socket creation fails; no API key is visible to the SDK."""

    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in an AI test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "AVM_AI_ENDPOINT", "AVM_AI_MODEL", "AVM_AI_API_KEY"):
        monkeypatch.delenv(var, raising=False)


APPRAISAL_PAGES = (
    Page(page_no=1, text=(
        f"APPRAISAL REPORT\n{FAKE_PROPERTY}\n{FAKE_ADDRESS}\nPrepared by Meridian Valuation Group\n"
        "Effective date of value: September 30, 2025"
    )),
    Page(page_no=12, text=(
        "RECONCILIATION\nThe as is market value of the subject is $48,500,000 as of the effective date.\n"
        "We applied an overall capitalization rate of 6.75% to stabilized NOI of $3,273,750."
    )),
    Page(page_no=13, text=(
        f"Occupancy: the subject is 91.0% occupied; {FAKE_TENANTS[0]} is the largest tenant.\n"
        "A general vacancy allowance of 5.0% is applied. Net rentable area 182,400 square feet."
    )),
)


@pytest.fixture
def extraction_request() -> ExtractionRequest:
    return ExtractionRequest(
        doc_type="appraisal",
        target_schema=appraisal_target_schema(),
        pages=APPRAISAL_PAGES,
        file_sha256="a" * 64,
        loan_id="FAKE-001",
    )


def ex_field(value, unit, page, quote, confidence=0.9) -> dict:
    return {"value": str(value), "unit": unit, "page": page, "quote": quote, "confidence": confidence}


EXTRACT_FIELDS = {
    "effective_date": ex_field("2025-09-30", "date", 1, "Effective date of value: September 30, 2025"),
    "appraiser": ex_field("Meridian Valuation Group", "text", 1, "Prepared by Meridian Valuation Group"),
    "value_as_is": ex_field(48500000, "usd", 12, "as is market value of the subject is $48,500,000"),
    "cap_rate": ex_field(0.0675, "rate", 12, "overall capitalization rate of 6.75%"),
    "noi": ex_field(3273750, "usd", 12, "stabilized NOI of $3,273,750"),
    "noi_basis": ex_field("stabilized", "enum", 12, "stabilized NOI of $3,273,750"),
    "vacancy_pct": ex_field(0.05, "rate", 13, "general vacancy allowance of 5.0%"),
    "occupancy": ex_field(0.91, "rate", 13, "the subject is 91.0% occupied"),
    "nra_sf": ex_field(182400, "sf", 13, "Net rentable area 182,400 square feet"),
}


def wire_extraction(fields: dict | None = None, not_found=("discount_rate", "exit_cap_rate")) -> dict:
    """Extraction response in the wire form."""
    fields = EXTRACT_FIELDS if fields is None else fields
    return {"fields": [{"name": n, **f} for n, f in fields.items()], "not_found": list(not_found)}


GOOD_EXTRACTION = wire_extraction()


@pytest.fixture
def settings_replay() -> AiSettings:
    return AiSettings(enabled=True, backend="file_replay")


class MemoryExtractStore:
    """In-memory ``ExtractStore`` (same once-only semantics as ``FileExtractStore``)."""

    def __init__(self):
        self.entries: dict[str, ExtractEntry] = {}
        self.archived: list[tuple[ExtractEntry, str]] = []

    def get(self, file_sha256):
        return self.entries.get(file_sha256)

    def seen(self, file_sha256):
        return file_sha256 in self.entries or any(e.file_sha256 == file_sha256 for e, _ in self.archived)

    def current_for_loan(self, loan_id, doc_type):
        hits = [e for e in self.entries.values() if e.loan_id == loan_id and e.doc_type == doc_type]
        return max(hits, key=lambda e: e.created_at) if hits else None

    def save_draft(self, entry):
        if entry.file_sha256 in self.entries:
            raise FileExistsError(entry.file_sha256)
        self.entries[entry.file_sha256] = entry

    def archive(self, file_sha256, reason):
        self.archived.append((self.entries.pop(file_sha256), reason))


def make_provider(backend, settings: AiSettings | None = None, audit_dir=None, *, extract_store=None) -> MetIQProvider:
    """Provider with fresh, empty once-only stores unless given."""
    return MetIQProvider(backend, settings or AiSettings(enabled=True, backend=backend.name),
                         extract_store=extract_store if extract_store is not None else MemoryExtractStore(),
                         audit_dir=audit_dir, clock=lambda: FIXED_TS)


class CapturingBackend:
    """Fake backend that records the exact bytes it receives and replies from a callable."""

    name = "capture"
    model_version = "capture-1"
    network = False

    def __init__(self, reply):
        self.reply = reply
        self.bodies: list[bytes] = []

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        self.bodies.append(body)
        return self.reply(body) if callable(self.reply) else self.reply
