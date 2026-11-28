"""Document JSON: one source document's read as a JSON file, made outside the app (the Claude skill
``avm-loan-package``), used in place of MetIQ's read of that document.

2026-11-22, user: "update the app to be able to read individual appraisal or document JSON files, either for
individual collateral valuations or in batches ... a single JSON for a rent roll or an operating statement".

A document JSON holds what MetIQ's read of the document holds, in the same shape: an operating statement's every
column and line (``StatementProposal``), a rent roll's rows (``RentRollProposal``), an appraisal's located figures
(``ExtractionProposal``).  It names its source document by sha256, and the document sits beside it: prepare runs as
usual (classification, trailing twelve months, tie-outs, capital items, document history for the loan dashboard)
with each read taken from the JSON instead of from MetIQ.

Nothing from a JSON is stored as a MetIQ read (the extract store is append-only and a document is read once), so
once MetIQ is on it can still read every document.  The JSON files are kept with the property
(``properties/{id}/document_reads/``) and the prepare report names the JSON each read came from.

Format id ``avm.document_read.v1``; JSON Schema ``document_read_schema()``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path
from typing import Any, Literal, Sequence

from pydantic import Field, field_validator, model_validator

from avm.contracts import PROPERTY_SUBTYPES, PropertyType, library_subtype
from avm.contracts.base import Contract
from avm.contracts.text import is_lower_hex

DOCUMENT_READ_FORMAT = "avm.document_read.v1"
MAX_DOCUMENT_READ_BYTES = 10_000_000
KINDS = ("appraisal", "final_transaction_memo", "rent_roll", "operating_statement")
READS_DIR = "document_reads"


class DocumentReadError(ValueError):
    """Not a valid document JSON (message is safe to show)."""


class SourceDocument(Contract):
    file_name: str = Field(min_length=1, max_length=255)
    sha256: str = Field(min_length=64, max_length=64, description="sha256 of the source document's bytes")

    @field_validator("sha256")
    @classmethod
    def _hex(cls, v: str) -> str:
        if not is_lower_hex(v, 64):
            raise ValueError("sha256 must be 64 lowercase hex characters")
        return v


class DocumentRead(Contract):
    """``avm.document_read.v1``: one document's read."""

    format: Literal["avm.document_read.v1"]
    kind: Literal["appraisal", "final_transaction_memo", "rent_roll", "operating_statement"]
    source: SourceDocument
    as_of_date: date | None = Field(default=None, description="rent roll: the date it is as of; appraisal: the date "
                                                              "of value; statement: leave out")
    property_type: PropertyType | None = None
    property_subtype: str | None = Field(default=None, max_length=80)
    prepared_by: str = Field(default="claude", max_length=80)
    notes: list[str] = Field(default_factory=list, max_length=50)
    read: dict[str, Any] = Field(description="the read: MetIQ's reply for the kind, in the shape its prompt asks for "
                                             "(x-read-schemas), checked by MetIQ's own reply checks")
    mla: dict[str, Any] | None = Field(default=None, description="appraisal only: the appraisal's market leasing "
                                       "assumptions, MetIQ's reply to its MLA read (x-read-schemas.appraisal_mla_v4: "
                                       "profiles, terms, assignments; or the legacy x-read-schemas.appraisal_mla)")
    mla_match: dict[str, Any] | None = Field(default=None, description="rent roll only, optional: the match of each "
                                             "suite to an MLA profile, MetIQ's reply to its match read "
                                             "(x-read-schemas.match_mla_profiles); without it the space-type join "
                                             "places the profiles, with a warning when it cannot")
    schedule: dict[str, Any] | None = Field(default=None, description="rent roll only: its printed rent and recovery "
                                            "schedules, MetIQ's reply to its schedule read "
                                            "(x-read-schemas.rent_schedule); suite ids as in the read's rows")

    @model_validator(mode="before")
    @classmethod
    def _read_shape(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("read"), dict) and data.get("kind") in KINDS:
            data = {**data, "read": normalize_read(data["kind"], data["read"])}
        if isinstance(data, dict) and data.get("property_subtype"):  # a library subtype of the type (2026-11-23)
            data = {**data, "property_subtype": library_subtype(data.get("property_type"), data["property_subtype"])}
        if isinstance(data, dict) and data.get("mla") is not None:
            if data.get("kind") not in ("appraisal", "final_transaction_memo"):
                raise ValueError("mla: only an appraisal's or a final transaction memo's document JSON carries "
                                 "market leasing assumptions")
            if not isinstance(data["mla"], dict):
                raise ValueError("mla must be an object")
            v4 = any(k in data["mla"] for k in ("profiles", "terms", "assignments"))
            data = {**data, "mla": normalize_read("appraisal_mla_v4" if v4 else "appraisal_mla", data["mla"])}
        if isinstance(data, dict) and data.get("mla_match") is not None:
            if data.get("kind") != "rent_roll":
                raise ValueError("mla_match: only a rent roll's document JSON carries the suite match")
            if not isinstance(data["mla_match"], dict):
                raise ValueError("mla_match must be an object")
            data = {**data, "mla_match": normalize_match(data["mla_match"], data.get("read") or {})}
        if isinstance(data, dict) and data.get("schedule") is not None:
            if data.get("kind") != "rent_roll":
                raise ValueError("schedule: only a rent roll's document JSON carries rent schedules")
            if not isinstance(data["schedule"], dict):
                raise ValueError("schedule must be an object")
            data = {**data, "schedule": normalize_read("rent_schedule", data["schedule"])}
        return data


def _read_model(kind: str):
    if kind == "final_transaction_memo":  # the memo carries only its market leasing (`mla`), never a read of its own
        raise ValueError("a final transaction memo's JSON carries its market leasing in `mla`; it has no read")
    if kind == "operating_statement":
        from avm.contracts.prepare import StatementProposal
        return StatementProposal
    if kind == "rent_roll":
        from avm.contracts.prepare import RentRollProposal
        return RentRollProposal
    if kind == "appraisal_mla":
        from avm.contracts.prepare import MlaProposal
        return MlaProposal
    if kind == "appraisal_mla_v4":
        from avm.contracts.prepare import MlaProposalV2
        return MlaProposalV2
    if kind == "match_mla_profiles":
        from avm.ai.documents import MlaMatchProposal
        return MlaMatchProposal
    if kind == "rent_schedule":
        from avm.contracts.prepare import ScheduleProposal
        return ScheduleProposal
    from avm.ai.schemas import ExtractionProposal
    return ExtractionProposal


def _pages_in(obj: Any) -> set[int]:
    """Every page number a read cites (``page`` keys at any depth)."""
    out: set[int] = set()
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "page" and isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                    out.add(v)
                else:
                    stack.append(v)
        elif isinstance(o, list):
            stack.extend(o)
    return out


def _wire_request(kind: str, pages: set[int] | None = None, tie_out: bool = True):
    from avm.ai.schemas import ExtractionRequest, Page, appraisal_target_schema
    from avm.cli.prepare_ai import PROPERTY_FIELDS

    return ExtractionRequest(doc_type=kind, target_schema=appraisal_target_schema() + PROPERTY_FIELDS
                             if kind == "appraisal" else (), pages=tuple(Page(page_no=n, text="") for n in
                                                                        sorted(pages or ())), tie_out=tie_out)


def normalize_match(match: dict[str, Any], rent_roll_read: dict[str, Any]) -> dict[str, Any]:
    """The rent roll's suite match (``mla_match``) as stored: MetIQ's reply (``matches``, checked against the rent
    roll's suite ids; a row naming another suite is left out) or the stored shape (``rows``)."""
    from avm.ai.documents import MlaMatchProposal, validate_match

    if "matches" in match:
        suites = {str(r.get("suite_id")) for r in rent_roll_read.get("rows") or () if isinstance(r, dict)}
        profiles = {str(r.get("profile_id")) for r in match.get("matches") or () if isinstance(r, dict) and r.get("profile_id")}
        got = validate_match(match, suites, profiles)
        return {"note": got.note, "rows": [r.model_dump(mode="json") for r in got.rows]}
    return MlaMatchProposal.model_validate(match).model_dump(mode="json", exclude={"ai_run_id"})


def _stored_mla_v2(read: dict[str, Any]) -> bool:
    """The stored (contract) shape of a v4 MLA: profiles with ``floors`` as a list, not the wire's comma text."""
    profiles = read.get("profiles") or []
    return isinstance(profiles, list) and all(isinstance(p, dict) and not isinstance(p.get("floors"), str)
                                              for p in profiles)


def normalize_read(kind: str, read: dict[str, Any]) -> dict[str, Any]:
    """The read as the app stores MetIQ's reads.  ``read`` is MetIQ's reply as its prompt asks for it (checked by the
    same checks MetIQ's reply goes through: amounts parsed as printed, line codes, required appraisal fields, ...);
    a read already in the stored shape (a MetIQ read copied from the app) is accepted as it is."""
    from avm.ai.errors import ProposalRejected
    from avm.ai.schemas import validate_extraction

    if kind == "appraisal_mla_v4" and _stored_mla_v2(read):  # a read copied from the app (its stored shape)
        from avm.contracts.prepare import MlaProposalV2

        return MlaProposalV2.model_validate(read).model_dump(mode="json", exclude={"ai_run_id"})
    try:
        req = _wire_request(kind, _pages_in(read) or {1}, tie_out="tie_out" in read and kind not in ("appraisal_mla", "rent_schedule"))
        return validate_extraction(read, req).model_dump(mode="json", exclude={"ai_run_id"})
    except ProposalRejected as e:
        wire_error = str(e)
    try:
        return _read_model(kind).model_validate(read).model_dump(mode="json", exclude={"ai_run_id"})
    except ValueError:
        raise ValueError(f"read is not a valid {kind} read: {wire_error[:600]}") from None


def document_read_schema() -> dict[str, Any]:
    """JSON Schema of a document JSON, with the schema of each kind's ``read`` (for the skill)."""
    from avm.ai.schemas import appraisal_target_schema
    from avm.cli.prepare_ai import PROPERTY_FIELDS

    s = DocumentRead.model_json_schema()
    s["$id"] = DOCUMENT_READ_FORMAT
    from avm.ai.schemas import extraction_response_schema

    s["x-read-schemas"] = {k: extraction_response_schema(_wire_request(k))
                           for k in tuple(k for k in KINDS if k != "final_transaction_memo")  # its MLA: appraisal_mla_v4
                           + ("appraisal_mla", "appraisal_mla_v4", "rent_schedule")}
    s["x-property-subtypes"] = {t.value: list(v) for t, v in PROPERTY_SUBTYPES.items()}  # library subtypes by type
    s["x-appraisal-fields"] = [{"name": f.name, "kind": f.kind, **({"enum": list(f.enum)} if f.enum else {})}
                               for f in appraisal_target_schema() + PROPERTY_FIELDS]
    return s


READ_RULE_TASKS = (("operating_statement", "Operating statement (office, industrial, retail and other leased types)"),
                   ("operating_statement_units", "Operating statement (multifamily and other unit types)"),
                   ("rent_roll", "Rent roll"), ("appraisal", "Appraisal"),
                   ("appraisal_mla_v4", "Appraisal market leasing assumptions (the appraisal JSON's `mla`)"),
                   ("rent_schedule", "Rent roll printed rent and recovery schedules (the rent roll JSON's `schedule`)"))


def read_rules_markdown() -> str:
    """MetIQ's own reading rules (its current prompts) for each kind, so a document JSON made outside the app is read
    the way MetIQ reads.  Shipped with the skill as ``references/document_read_rules.md``."""
    from avm.ai.prompts import TEMPLATE_FOR_TASK, TEMPLATES

    out = ["# How MetIQ reads each document (follow the same rules for a document JSON's `read`)", "",
           "Generated from the app's prompts; do not edit by hand. Where a rule says to reply with one JSON object "
           "against the supplied schema, that object is the document JSON's `read`, and the schema is "
           "`x-read-schemas` in `document_read.schema.json`. For the appraisal, the target fields are "
           "`x-appraisal-fields`. The appraisal's market leasing assumptions are the appraisal JSON's `mla`, schema "
           "`x-read-schemas.appraisal_mla`. The rent roll's printed rent and recovery schedules are the rent roll JSON's "
           "`schedule`, schema `x-read-schemas.rent_schedule` (suite ids as in the read's rows).", "",
           "A single market rent stated for the whole property (appraisal or final transaction memo) is one profile "
           "of scope `property` with one `market_rent` term; in a loan package row, `scope` `property` and "
           "`space_type` `property`. The app uses it for every space type that has no market rent of its own. A "
           "market rent printed as a range is written in `note`, never as a single figure and never as two figures: "
           "the app does not turn a range into one number.", "",
           "A final transaction memo may state its market rents at any scope: by space type, unit type, retail role, "
           "floor, size band, suite, tenant, or one figure for the whole property. Write one profile per rent at the "
           "scope the memo prints. A profile for a suite, tenant, floor, size band or retail role needs an "
           "`assignments` entry for each rent-roll suite it covers (the suite id as the rent roll gives it): the app "
           "ties a suite to such a profile only by its suite id, never by reading a label. Each suite takes the rent "
           "of its own profile first, then its space type's, then the whole-property figure.", ""]
    for task, title in READ_RULE_TASKS:
        t = TEMPLATES[TEMPLATE_FOR_TASK[task]]
        out += [f"## {title}", "", f"Prompt `{t.template_id}`.", "", "```text", t.system.rstrip(), "```", ""]
    return "\n".join(out)


def is_document_read(obj: Any) -> bool:
    return isinstance(obj, dict) and obj.get("format") == DOCUMENT_READ_FORMAT


def parse_document_read(data: bytes | str) -> DocumentRead:
    raw = data.encode() if isinstance(data, str) else data
    if len(raw) > MAX_DOCUMENT_READ_BYTES:
        raise DocumentReadError(f"document JSON is larger than {MAX_DOCUMENT_READ_BYTES:,} bytes")
    try:
        obj = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise DocumentReadError(f"not JSON: {e}") from None
    if not is_document_read(obj):
        raise DocumentReadError(f'not a document JSON: "format" must be "{DOCUMENT_READ_FORMAT}"')
    try:
        return DocumentRead.model_validate(obj)
    except ValueError as e:
        lines = [ln for ln in str(e).splitlines() if ln.strip()][:14]
        raise DocumentReadError("document JSON does not validate:\n" + "\n".join(lines)) from None


# ---------------------------------------------------------------- kept with the property


def reads_dir(root: Path, loan_id: str) -> Path:
    return Path(root) / "properties" / loan_id / READS_DIR


def save_read(root: Path, loan_id: str, raw: bytes) -> tuple[DocumentRead, str]:
    """Keep a document JSON with the property, one per source document (a newer JSON for the same document replaces
    the earlier one, whatever its kind).  Returns the read and the kept file's path relative to ``root``."""
    from avm.ingest.collateral import atomic_write

    dr = parse_document_read(raw)
    d = reads_dir(root, loan_id)
    for old in d.glob(f"{dr.source.sha256[:16]}_*.json") if d.is_dir() else ():
        if old.name != f"{dr.source.sha256[:16]}_{dr.kind}.json":
            old.unlink()
    rel = f"properties/{loan_id}/{READS_DIR}/{dr.source.sha256[:16]}_{dr.kind}.json"
    atomic_write(Path(root) / rel, raw if raw.endswith(b"\n") else raw + b"\n")
    return dr, rel


def load_reads(root: Path, loan_id: str) -> dict[str, tuple[DocumentRead, str]]:
    """``{source sha256: (read, kept path)}`` for the JSONs kept with the property (an invalid file is skipped)."""
    out: dict[str, tuple[DocumentRead, str]] = {}
    d = reads_dir(root, loan_id)
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        try:
            dr = parse_document_read(p.read_bytes())
        except DocumentReadError:
            continue
        out[dr.source.sha256] = (dr, p.relative_to(Path(root)).as_posix())
    return out


# ---------------------------------------------------------------- the reader prepare uses


class GivenReads:
    """``avm.ingest.collateral.DocumentReader`` that answers from document JSONs, never from a model.

    ``reads``: ``{source sha256: (DocumentRead, label)}``; the label (the JSON's path) is recorded as the read's
    source.  Classification comes from the JSON's kind and dates.  A document without a JSON cannot be read: prepare
    is given only the documents that have one (``only=``)."""

    def __init__(self, reads: dict[str, tuple[DocumentRead, str]]) -> None:
        from avm.cli.prepare_ai import AiReader

        self.reads = dict(reads)

        def refuse():
            from avm.cli.prepare_ai import ReadRefused

            raise ReadRefused("a document without a document JSON needs MetIQ, which is off for this run")

        self._base = AiReader(refuse, None, classify_db=None)
        self._base.stored = self._stored  # the appraisal conversion reads its proposal through ``stored``

    # classification (never stored: MetIQ classifies the document itself once it is on)
    def _cls(self, sha: str) -> dict[str, Any] | None:
        got = self.reads.get(sha)
        if got is None:
            return None
        dr, label = got
        return {"sha256": sha, "doc_type": dr.kind, "reason": f"document JSON {label}",
                "as_of_date": dr.as_of_date.isoformat() if dr.as_of_date else None, "as_of_quote": None,
                "property_type": dr.property_type.value if dr.property_type else None,
                "property_subtype": dr.property_subtype, "periods": [], "file_name": dr.source.file_name,
                "model": "document-json", "template_id": "document-json", "ai_run_id": f"document-json:{label}"}

    def stored_classifications(self, shas: Sequence[str]) -> dict[str, dict[str, Any]]:
        return {s: c for s in shas if (c := self._cls(s)) is not None}

    def classify_documents(self, files: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return self.stored_classifications([f["sha"] for f in files])

    # reads
    def given_read(self, sha: str, kind: str) -> dict[str, Any] | None:
        got = self.reads.get(sha)
        if got is None:
            return None
        dr, label = got
        if dr.kind != kind:
            from avm.cli.prepare_ai import ReadRefused

            raise ReadRefused(f"{dr.source.file_name}: its document JSON {label} is a {dr.kind} read, not a {kind}")
        # not a MetIQ read, new or stored: ``given`` names the JSON it came from
        return {"proposal": dict(dr.read), "ai_run_id": f"document-json:{label}", "reused": False, "given": label}

    def _stored(self, sha: str, kind: str) -> tuple[dict, str | None] | None:
        got = self.given_read(sha, kind)
        return (got["proposal"], got["ai_run_id"]) if got is not None else None

    def appraisal(self, **kw: Any) -> dict[str, Any]:
        if self.reads.get(kw["sha"]) is None:
            from avm.cli.prepare_ai import ReadRefused

            raise ReadRefused("the appraisal has no document JSON and MetIQ is off for this run")
        out = self._base.appraisal(**kw)
        out["given"] = self.reads[kw["sha"]][1]
        return out

    def appraisal_mla(self, *, sha: str, document: str = "appraisal", **kw: Any) -> dict[str, Any] | None:
        """The appraisal JSON's ``mla`` (its market leasing assumptions), or the final transaction memo's when it is
        asked for that (2026-11-27); ``None`` when it carries none (no read is made: MetIQ is off for this run)."""
        got = self.reads.get(sha)
        if got is None or got[0].kind != document or got[0].mla is None:
            return None
        mla = dict(got[0].mla)
        if "entries" in mla:  # a legacy (v1-v3) read: taken as the v2 proposal it is adapted to
            from avm.ingest.mla import adapt_v1

            mla = adapt_v1(mla).model_dump(mode="json")
        return {"proposal": mla, "ai_run_id": f"document-json:{got[1]}", "reused": False, "given": got[1],
                "parts_rejected": []}

    def match_mla(self, *, sha: str, **kw: Any) -> dict[str, Any] | None:
        """The rent roll JSON's ``mla_match`` (the suites matched to the appraisal's profiles); ``None`` when it has
        none (the caller places the profiles by the space-type join, or reads the match with MetIQ)."""
        got = self.reads.get(sha)
        if got is None or got[0].kind != "rent_roll" or got[0].mla_match is None:
            return None
        return {"proposal": dict(got[0].mla_match), "ai_run_id": f"document-json:{got[1]}", "reused": False,
                "given": got[1]}

    def rent_schedule(self, *, sha: str, **kw: Any) -> dict[str, Any] | None:
        """The rent roll JSON's ``schedule`` (its printed rent and recovery schedules); ``None`` when it carries none
        (no read is made: MetIQ is off for this run)."""
        got = self.reads.get(sha)
        if got is None or got[0].kind != "rent_roll" or got[0].schedule is None:
            return None
        return {"proposal": dict(got[0].schedule), "ai_run_id": f"document-json:{got[1]}", "reused": False,
                "given": got[1], "parts_rejected": []}

    def table(self, kind: str, *, sha: str, **kw: Any) -> dict[str, Any]:
        from avm.cli.prepare_ai import ReadRefused

        raise ReadRefused(f"{kind}: this document has no document JSON and MetIQ is off for this run")

    def stored_tie_out(self, sha: str) -> list[dict]:
        got = self.reads.get(sha)
        return list(got[0].read.get("tie_out") or []) if got is not None else []

    def prior_reviewed(self, loan_id: str, kind: str) -> str | None:
        return None


def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


__all__ = ["DOCUMENT_READ_FORMAT", "DocumentRead", "DocumentReadError", "GivenReads", "document_read_schema",
           "is_document_read", "load_reads", "parse_document_read", "read_rules_markdown", "save_read"]
