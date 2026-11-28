"""Request/proposal models, wire JSON Schemas and proposal validation (E.2, E.3).

* ``ExtractionRequest``: what a caller asks for.  The ``CONTEXT_FIELDS``
  (``file_sha256``, ``loan_id``, ...) are context only and never sent to a
  backend (``wire_payload``).  Nothing sent to MetIQ is masked (2026-11-20).
* ``extraction_response_schema``: the JSON Schema sent with each request (the
  *wire* form), built per request so pages are enumerated; every object has
  ``additionalProperties: false``, every key is required, and there are no
  unions (``anyOf``) or numeric/length constraints.
* ``validate_extraction``: the authority; it turns the wire form into the E.2
  proposal models.  Anything the wire schema cannot express is checked here.
  No repair.
* ``draft_appraisal_extract``: the inert on-disk form (C.4-shaped ``status: draft``).

(2026-11-21: the column-mapping request, its proposal and ``to_mapping_spec`` are gone; every file goes to MetIQ.)
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
import types
import typing
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from avm.contracts import additive_field
from avm.contracts import (
    AppraisalExtract,
    Contract,
    ExtractedBy,
    Provenance,
    ReviewStatus,
    SourceType,
)
from avm.ai.errors import ProposalRejected
from avm.ai.documents import (
    APPRAISAL_TIE_CHECKS,
    TABLE_DOC_TYPES,
    MlaProposal,
    MlaProposalV2,
    MlaLocateProposal,
    MlaMatchProposal,
    ScheduleProposal,
    RentRollProposal,
    StatementProposal,
    TieOutCheck,
    mla_response_schema,
    schedule_response_schema,
    validate_schedule,
    rent_roll_response_schema,
    statement_response_schema,
    tie_out_schema,
    validate_mla,
    validate_mla_v4,
    validate_locate,
    validate_match,
    mla_v4_response_schema,
    locate_response_schema,
    match_response_schema,
    validate_rent_roll,
    validate_statement,
    validate_tie_out,
)
from avm.ai.documents import _arr as _array, _obj, _pages_enum, _s as _string_enum  # one set of wire-schema builders

MAX_QUOTE_CHARS = 200

Scalar = str | int | float | bool | None
ExtractionDocType = Literal["appraisal", "osar_pdf", "operating_statement", "rent_roll", "rent_roll_summary",
                            "rent_roll_mix", "appraisal_mla", "rent_schedule", "appraisal_mla_v4", "appraisal_locate",
                            "match_mla_profiles"]
FieldKind = Literal["number", "rate", "integer", "date", "string", "enum"]


# ---------------------------------------------------------------- requests


class TargetField(Contract):
    """One field the extraction should locate (C.4 / C.8b)."""

    name: str
    kind: FieldKind
    unit: str
    required: bool = False
    enum: tuple[str, ...] = ()
    description: str | None = None


class Page(Contract):
    """One page of document text (and optional extracted tables)."""

    page_no: int = Field(ge=1)
    text: str
    tables: tuple[tuple[tuple[str | None, ...], ...], ...] = ()


class Attachment(Contract):
    """The document file itself, sent to the model as a document (2026-11-20: MetIQ reads the actual PDF)."""

    media_type: str
    sha256: str
    data_b64: str


class ScheduleSuite(Contract):
    """A rent-roll suite as the rent-schedule read is told about it (sent: MetIQ matches the printed schedule to
    these ids; 2026-11-23)."""

    suite_id: str
    tenant_name: str | None = None
    area_sf: float | None = None
    monthly_rent: float | None = None
    lease_start: str | None = None
    lease_exp: str | None = None


class MatchProfile(Contract):
    """An MLA profile as the match read is told about it (sent; MetIQ picks one per suite; 2026-11-26)."""

    profile_id: str
    label: str
    scope: str
    space_type: str = ""
    floors: tuple[str, ...] = ()  # as the MLA profile carries them (MlaProfile.floors)
    size_min_sf: float | None = None
    size_max_sf: float | None = None
    area_sf: float | None = None


class MatchAssignment(Contract):
    """A tenant or suite the appraisal ties to a profile, as the appraisal states it (sent; 2026-11-26)."""

    profile_id: str
    suite: str = ""
    tenant: str = ""
    area_sf: float | None = None
    floor: str = ""
    vacant: bool = False


class MatchSuite(Contract):
    """A rent-roll suite as the match read is told about it (sent; 2026-11-26)."""

    suite_id: str
    tenant_name: str | None = None
    area_sf: float | None = None
    space_type: str = ""
    floor: str = ""
    vacant: bool = False


class ExtractionRequest(Contract):
    """E.2 ``ExtractionRequest``."""

    doc_type: ExtractionDocType
    target_schema: tuple[TargetField, ...]
    pages: tuple[Page, ...]
    # context only, never sent
    file_sha256: str | None = None
    loan_id: str | None = None  # V-AI-02: loan whose earlier extract a new PDF would supersede
    force_reason: str | None = None  # ``--force --reason``: required to supersede a loan's reviewed extract
    tie_out: bool = False  # ask for the ``tie_out`` block (prepare step; selects the tie-out template); never sent
    # the PDF itself; goes to the backend as a document block, never into the payload text or the audit body
    attachments: tuple[Attachment, ...] = ()
    # an apartment, self-storage or seniors property's operating statement (selects the units template); never sent
    unit_property: bool = False
    # rent_schedule: the rent roll's suites as read (sent; the reply names them); empty for every other read
    suites: tuple[ScheduleSuite, ...] = additive_field(default=())
    # match_mla_profiles: the appraisal's profiles and assignments, and the rent-roll suites to match (sent)
    mla_profiles: tuple[MatchProfile, ...] = additive_field(default=())
    mla_assignments: tuple[MatchAssignment, ...] = additive_field(default=())
    match_suites: tuple[MatchSuite, ...] = additive_field(default=())

    @property
    def field_names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.target_schema)

    def page(self, page_no: int) -> Page | None:
        return next((p for p in self.pages if p.page_no == page_no), None)


CONTEXT_FIELDS = {"file_sha256", "loan_id", "force_reason", "tie_out", "attachments", "unit_property"}


def wire_payload(req: ExtractionRequest) -> dict[str, Any]:
    """The request data a backend may see (context fields removed), JSON mode."""
    return req.model_dump(mode="json", exclude=CONTEXT_FIELDS)


# ---------------------------------------------------------------- proposals


class ExtractedField(Contract):
    """One located value: ``{value, unit, page, quote, confidence}``."""

    value: str | int | float | bool
    unit: str
    page: int
    quote: str
    confidence: float


class ExtractionProposal(Contract):
    """E.2 ``ExtractionProposal`` (validated, restored).  ``ai_run_id`` is set by the provider."""

    fields: dict[str, ExtractedField] = Field(default_factory=dict)
    not_found: tuple[str, ...] = ()
    ai_run_id: str | None = None
    tie_out: tuple[TieOutCheck, ...] = ()
    """Model-reported tie-outs (only when the request asked for them); recorded, never trusted."""


EXTRACTION_WIRE_KEYS = ("fields", "not_found")


# ---------------------------------------------------------------- canonical schema helpers


def _unwrap_optional(ann: Any) -> Any:
    """``X | None`` -> ``X`` (other annotations unchanged)."""
    origin = typing.get_origin(ann)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return ann


_RATE_FIELDS = {
    "cap_rate", "discount_rate", "exit_cap_rate", "vacancy_pct", "occupancy", "market_rent_growth",
    "renewal_probability",
}  # fmt: skip
BOOL_ENUM = ("true", "false")
"""Choices of a yes/no appraisal field (``appraisal_target_schema``); the draft stores the bool."""

_APPRAISAL_SKIP = {"status", "reviewed_by", "reviewed_at", "appraisal_sha256", "market_rent", "published_dcf"}


def appraisal_target_schema() -> tuple[TargetField, ...]:
    """Scalar C.4 fields an appraisal extraction should locate.

    ``market_rent`` (list by unit type) and ``published_dcf`` (tables) are left
    to the reviewer in v1.
    """
    out = []
    for name, info in AppraisalExtract.model_fields.items():
        if name in _APPRAISAL_SKIP:
            continue
        # nra_sf is optional in the contract only for a hotel package's appraisal (2026-11-27); MetIQ is still asked for it
        required = info.is_required() or name == "nra_sf"
        if name == "noi_basis":
            out.append(TargetField(name=name, kind="enum", unit="enum", required=True,
                                   enum=tuple(m.value for m in AppraisalExtract.model_fields[name].annotation)))
            continue
        ann = _unwrap_optional(info.annotation)
        if ann is bool:  # a plain yes/no (mgmt_fee_recoverable): was sent as a USD number and came back as 0.03
            out.append(TargetField(name=name, kind="enum", unit="enum", required=required, enum=BOOL_ENUM))
            continue
        inner = getattr(ann, "__pydantic_generic_metadata__", {}).get("args") or typing.get_args(ann)
        inner_t = inner[0] if inner else float
        if inner_t is date:
            kind, unit = "date", "date"
        elif inner_t is str:
            kind, unit = "string", "text"
        elif name in _RATE_FIELDS:
            kind, unit = "rate", "rate"
        elif name == "nra_sf":
            kind, unit = "number", "sf"
        elif name == "downtime_months":
            kind, unit = "number", "months"
        elif name in {"ti_new", "lc_new"}:
            kind, unit = "number", "usd_psf"
        else:
            kind, unit = "number", "usd"
        out.append(TargetField(name=name, kind=kind, unit=unit, required=required))
    return tuple(out)


# ---------------------------------------------------------------- wire schemas
#
# Structured-output limits (Anthropic structured-outputs doc, "Schema complexity limits"): at most 24
# optional parameters and 16 union-typed (anyOf / type-array) parameters per request.  The wire schemas
# therefore use no unions and no optional keys at all: dynamic-key maps are arrays of entries with an
# enumerated ``field``/``name``, and "absent" is a sentinel ("" for strings, "none"/"default" in enums,
# 0 for scale/period_header_row).  ``validate_*`` converts the wire form to the E.2 proposal models.



def extraction_response_schema(req: ExtractionRequest) -> dict[str, Any]:
    """JSON Schema of the single JSON object an extraction response must be (no unions, no optional keys)."""
    pages = [p.page_no for p in req.pages]
    if req.doc_type == "operating_statement":
        return statement_response_schema(pages)
    if req.doc_type == "appraisal_mla":
        return mla_response_schema(pages)
    if req.doc_type == "appraisal_mla_v4":
        return mla_v4_response_schema(pages)
    if req.doc_type == "appraisal_locate":
        return locate_response_schema(pages)
    if req.doc_type == "match_mla_profiles":
        return match_response_schema([x.suite_id for x in req.match_suites], [x.profile_id for x in req.mla_profiles])
    if req.doc_type == "rent_schedule":
        return schedule_response_schema(pages, [x.suite_id for x in req.suites])
    if req.doc_type in TABLE_DOC_TYPES:  # the rent-roll reads (operating_statement is handled above)
        return rent_roll_response_schema(pages, tallies=req.doc_type == "rent_roll_mix",
                                         leased=req.doc_type == "rent_roll")
    props = {
        "fields": _array(_obj({
            "name": _string_enum(list(req.field_names)),
            "value": {"type": "string"},
            "unit": {"type": "string"},
            "page": _pages_enum(pages),
            "quote": {"type": "string"},
            "confidence": {"type": "number"},
        })),
        "not_found": _array(_string_enum(list(req.field_names))),
    }
    if req.tie_out:
        props["tie_out"] = tie_out_schema(APPRAISAL_TIE_CHECKS)
    return _obj(props)


def response_schema(req: ExtractionRequest) -> dict[str, Any]:
    return extraction_response_schema(req)


# ---------------------------------------------------------------- parsing and validation


class _WireField(Contract):
    name: str
    value: str
    unit: str
    page: int
    quote: str
    confidence: float


class _WireExtraction(Contract):
    fields: tuple[_WireField, ...]
    not_found: tuple[str, ...]


def _no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ProposalRejected(f"duplicate key {k!r}")
        out[k] = v
    return out


def _bad_constant(name: str) -> Any:
    raise ProposalRejected(f"non-finite number {name}")


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a response that must be exactly one JSON object (no prose, no fences)."""
    if not isinstance(raw, str):
        raise ProposalRejected("response is not text")
    text = raw.strip()
    if not (text.startswith("{") and text.endswith("}")):
        raise ProposalRejected("response is not a single JSON object (prose or markdown fences?)")
    try:
        data = json.loads(text, object_pairs_hook=_no_dupes, parse_constant=_bad_constant)
    except json.JSONDecodeError as e:
        raise ProposalRejected(f"invalid JSON: {e}") from e
    if not isinstance(data, dict):
        raise ProposalRejected("response is not a JSON object")
    return data


def _check_keys(data: dict[str, Any], allowed: tuple[str, ...]) -> None:
    """The wire schema requires exactly these top-level keys: extra or missing keys reject."""
    extra = sorted(set(data) - set(allowed))
    if extra:
        raise ProposalRejected(f"unexpected keys: {extra}")
    missing = [k for k in allowed if k not in data]
    if missing:
        raise ProposalRejected(f"missing keys: {missing}")


def _pyd(model: type[BaseModel], data: Any) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as e:
        raise ProposalRejected(f"schema violation: {e.errors(include_url=False, include_input=False)}") from e


def _enum_value(value: str, allowed: Iterable[str], what: str) -> str:
    """Case-insensitive enum match (structured outputs do not guarantee enum casing)."""
    by_key = {a.casefold(): a for a in allowed}
    try:
        return by_key[value.casefold()]
    except KeyError:
        raise ProposalRejected(f"unknown {what} {value!r}") from None


def _field_name(value: str, fields: Iterable[str], what: str) -> str:
    by_key = {f.casefold(): f for f in fields}
    try:
        return by_key[value.casefold()]
    except KeyError:
        raise ProposalRejected(f"{what} {value!r} not in schema") from None


def _header(value: str, headers: tuple[str, ...], what: str) -> str:
    if value in headers:
        return value
    hits = [h for h in headers if h.casefold() == value.casefold()]
    if len(hits) == 1:
        return hits[0]
    raise ProposalRejected(f"{what} {value!r} is not among the supplied headers")


def _typed_value(raw: str, t: TargetField) -> str | int | float:
    if t.kind in ("number", "rate", "integer"):
        txt = raw.strip().replace(",", "").replace("$", "")
        try:
            v = float(txt)
        except ValueError:
            raise ProposalRejected(f"{t.name}: value {raw!r} is not a number") from None
        if not math.isfinite(v):
            raise ProposalRejected(f"{t.name}: non-finite value")
        return int(v) if t.kind == "integer" or (v.is_integer() and t.kind == "number") else v
    if t.kind == "enum":
        return _enum_value(raw, t.enum, f"{t.name} value")
    if t.kind == "date":
        try:
            return date.fromisoformat(raw.strip()).isoformat()
        except ValueError:
            raise ProposalRejected(f"{t.name}: value {raw!r} is not an ISO date") from None
    return raw


def validate_extraction(data: dict[str, Any] | str, req: ExtractionRequest
                        ) -> (ExtractionProposal | StatementProposal | RentRollProposal | MlaProposal | ScheduleProposal
                              | MlaProposalV2 | MlaLocateProposal | MlaMatchProposal):
    """Validate a (restored) wire extraction response against the request.  Raises ``ProposalRejected``."""
    if isinstance(data, str):
        data = parse_json_object(data)
    if req.doc_type == "appraisal_mla":
        return validate_mla(data, {p.page_no for p in req.pages})
    if req.doc_type == "appraisal_mla_v4":
        return validate_mla_v4(data, {p.page_no for p in req.pages})
    if req.doc_type == "appraisal_locate":
        return validate_locate(data, {p.page_no for p in req.pages})
    if req.doc_type == "match_mla_profiles":
        return validate_match(data, {x.suite_id for x in req.match_suites}, {x.profile_id for x in req.mla_profiles})
    if req.doc_type == "rent_schedule":
        return validate_schedule(data, {p.page_no for p in req.pages}, {x.suite_id for x in req.suites} or None)
    if req.doc_type in TABLE_DOC_TYPES:
        pages_set = {p.page_no for p in req.pages}
        return validate_statement(data, pages_set) if req.doc_type == "operating_statement" else validate_rent_roll(data, pages_set)
    tie: tuple[TieOutCheck, ...] = ()
    if req.tie_out:
        _check_keys(data, EXTRACTION_WIRE_KEYS + ("tie_out",))
        data = dict(data)
        tie = validate_tie_out(data.pop("tie_out"), APPRAISAL_TIE_CHECKS)
    _check_keys(data, EXTRACTION_WIRE_KEYS)
    w: _WireExtraction = _pyd(_WireExtraction, data)
    targets = {t.name: t for t in req.target_schema}
    pages = {p.page_no for p in req.pages}
    fields: dict[str, ExtractedField] = {}
    for f in w.fields:
        name = _field_name(f.name, targets, "field")
        if name in fields:
            raise ProposalRejected(f"field {name!r} given twice")
        if f.page not in pages:
            raise ProposalRejected(f"{name}: page {f.page} is not among the supplied pages")
        if len(f.quote) > MAX_QUOTE_CHARS:
            raise ProposalRejected(f"{name}: quote longer than {MAX_QUOTE_CHARS} chars")
        if not f.quote.strip():
            raise ProposalRejected(f"{name}: empty quote")
        if not 0.0 <= f.confidence <= 1.0:
            raise ProposalRejected(f"{name}: confidence outside [0, 1]")
        fields[name] = ExtractedField(value=_typed_value(f.value, targets[name]), unit=f.unit, page=f.page,
                                      quote=f.quote, confidence=f.confidence)
    not_found = tuple(dict.fromkeys(_field_name(n, targets, "not_found field") for n in w.not_found))
    both = sorted(set(not_found) & set(fields))
    if both:
        raise ProposalRejected(f"field(s) both found and not_found: {both}")
    # every required field must be answered: found, or listed in not_found.  A reply that silently skips them
    # (seen: a reply with only effective_date) is rejected, so a provider retry gets a fresh read.
    skipped = sorted(t.name for t in req.target_schema if getattr(t, "required", False)
                     and t.name not in fields and t.name not in not_found)
    if skipped:
        raise ProposalRejected(f"required field(s) neither found nor listed in not_found: {skipped}")
    return ExtractionProposal(fields=fields, not_found=not_found, tie_out=tie)


def validate_proposal(data: dict[str, Any] | str, req: ExtractionRequest):
    """E.3 ``schemas.validate_proposal`` (extractions only since 2026-11-21: no column-mapping proposals)."""
    return validate_extraction(data, req)


# ---------------------------------------------------------------- inert outputs


def draft_appraisal_extract(
    prop: ExtractionProposal,
    req: ExtractionRequest,
    *,
    appraisal_sha256: str,
    source_file: str | None = None,
) -> dict[str, Any]:
    """C.4-shaped ``appraisal_extract.json`` dict with ``status: draft``.

    Every located value becomes ``{value, unit, prov}`` with the page in
    ``prov.locator`` and the verbatim quote in ``prov.raw_text``,
    ``ai_extracted = true`` and the run id.  Missing fields are simply absent,
    so a draft with ``not_found`` entries is not yet a valid
    ``AppraisalExtract``; the reviewer completes it.
    """
    targets = {t.name: t for t in req.target_schema}
    out: dict[str, Any] = {"status": ReviewStatus.DRAFT.value, "appraisal_sha256": appraisal_sha256}
    for name, f in prop.fields.items():
        t = targets.get(name)
        if t is not None and t.kind == "enum" and t.enum == BOOL_ENUM:
            # a stored read made before yes/no fields were sent as true/false can hold a number here: leave the field
            # out (not found) rather than make the whole extract invalid
            if isinstance(f.value, bool) or str(f.value).strip().casefold() in BOOL_ENUM:
                out[name] = f.value if isinstance(f.value, bool) else str(f.value).strip().casefold() == "true"
            continue
        if t is not None and t.kind == "enum":
            out[name] = f.value
            continue
        prov = Provenance(
            source_type=SourceType.APPRAISAL,
            source_file=source_file,
            file_sha256=appraisal_sha256,
            locator=f"page {f.page}",
            raw_text=f.quote,
            extracted_by=ExtractedBy.AI,
            ai_extracted=True,
            ai_run_id=prop.ai_run_id,
        )
        out[name] = {"value": f.value, "unit": f.unit, "prov": prov.model_dump(mode="json", exclude_none=True)}
    return out


__all__ = [
    "ExtractedField",
    "ExtractionDocType",
    "ExtractionProposal",
    "ExtractionRequest",
    "MAX_QUOTE_CHARS",
    "Page",
    "TargetField",
    "appraisal_target_schema",
    "draft_appraisal_extract",
    "extraction_response_schema",
    "parse_json_object",
    "response_schema",
    "validate_extraction",
    "validate_proposal",
    "wire_payload",
]
