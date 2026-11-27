"""Provider interface (E.2) and the provider every caller uses.

This is the only ``avm.ai`` module other packages import (A.2,
``test_ai_imported_by_ingest_only_via_provider``), so it re-exports the
request/proposal types, errors and the helpers that
turn a proposal into its inert on-disk form.  Importing it never loads a
backend or a vendor SDK.

Flow of ``MetIQProvider`` for one request (nothing is masked or redacted:
2026-11-20, user: "We do not need to mask anything"):

0. No-model-calls guard (batch/reruns), then the once-only rule V-AI-02 (an
   extract already exists for the PDF sha256, or the loan's reviewed extract
   would be superseded without ``force_reason``).
1. ``ai.allow_document_text`` gate: an extraction request (page text) to a
   network backend is refused before anything is serialized.
2. Build ``{"request": wire payload, "response_schema": schema}``; loan ids,
   property names, addresses, emails and tenant names go as printed.
3. Render the versioned template and serialize once to bytes; the backend
   receives only those bytes.
4. Parse the response as one JSON object, validate against
   the *original* request (``schemas.validate_proposal``).  Up to two fresh
   retries on rejection, no repair.  A backend error after an earlier attempt
   got a reply is audited (status rejected) before it propagates.
5. No code check against the document text: MetIQ's read is the answer.
6. Audit record (E.5), written to ``audit_dir`` when given.
7. Extractions: the draft is saved in the extract store under the PDF sha
   (never overwritten); a superseded loan extract is archived first.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from avm.contracts import AiSettings, sha256_hex
from avm.ai.audit import AuditRecord, make_run_id, write_audit
from avm.ai.errors import (
    AiCallRefused,
    AiError,
    ExtractAlreadyExists,
    ModelCallForbidden,
    BackendConfigError,
    BackendError,
    DocumentTextBlocked,
    ProposalRejected,
    ProviderDisabled,
    ReplayMissing,
)
from avm.ai.guard import ensure_model_calls_allowed, model_calls_forbidden, no_model_calls
from avm.ai.stores import (
    ExtractEntry,
    ExtractStore,
    FileExtractStore,
    load_reviewed_extract,
)
from avm.ai.prompts import TEMPLATE_FOR_TASK, build_request_body, get_template
from avm.ai.classify import (
    ClassificationProposal,
    ClassificationRequest,
    ClassifyPage,
    classification_response_schema,
    validate_classification,
)
from avm.ai.classify import wire_payload as classify_wire_payload
from avm.ai.documents import (
    APPRAISAL_TIE_CHECKS,
    RENT_ROLL_TIE_CHECKS,
    STATEMENT_CODES,
    STATEMENT_TIE_CHECKS,
    TABLE_DOC_TYPES,
    MlaLocateProposal,
    MlaMatchProposal,
    MlaProposal,
    MlaProposalV2,
    ScheduleProposal,
    RentRollEntry,
    RentRollProposal,
    StatedFigure,
    StatementLine,
    StatementPeriod,
    StatementProposal,
    TieOutCheck,
)
from avm.ai.schemas import (
    ExtractedField,
    ExtractionProposal,
    ExtractionRequest,
    Page,
    TargetField,
    appraisal_target_schema,
    draft_appraisal_extract,
    parse_json_object,
    response_schema,
    validate_proposal,
    wire_payload,
)


@runtime_checkable
class StandardizationProvider(Protocol):
    """E.2 provider interface."""

    name: str
    model_version: str

    def extract_document(self, req: ExtractionRequest) -> ExtractionProposal: ...


@runtime_checkable
class Backend(Protocol):
    """Transport behind a provider: request bytes in, raw response text out.

    ``network`` is true for backends that send data off the machine
    (``http``, ``anthropic``); those are subject to ``ai.allow_document_text``.
    """

    name: str
    model_version: str
    network: bool

    def complete(self, body: bytes) -> str: ...


class MetIQProvider:
    """``StandardizationProvider`` that calls a ``Backend``, validates and audits.

    Nothing is masked: the request goes to the backend as built (``ai.redact_numbers`` is accepted and
    ignored).
    """

    def __init__(
        self,
        backend: Backend,
        settings: AiSettings | None = None,
        *,
        extract_store: ExtractStore | None = None,
        audit_dir: Path | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.backend = backend
        self.extract_store = extract_store
        self.settings = settings or AiSettings()
        self.audit_dir = Path(audit_dir) if audit_dir is not None else None
        self.clock = clock or (lambda: datetime.now(UTC))
        self.last_audit: AuditRecord | None = None

    @property
    def name(self) -> str:
        return self.backend.name

    @property
    def model_version(self) -> str:
        return self.backend.model_version

    # ------------------------------------------------------------ E.2
    def extract_document(self, req: ExtractionRequest) -> ExtractionProposal:
        if req.doc_type in TABLE_DOC_TYPES:
            raise BackendConfigError(f"{req.doc_type} requests go through extract_table")
        task = "appraisal_tieout" if req.doc_type == "appraisal" and req.tie_out else req.doc_type
        prop = self._run(req, task, req.doc_type)
        assert isinstance(prop, (ExtractionProposal, MlaProposal, ScheduleProposal, MlaProposalV2, MlaLocateProposal,
                                 MlaMatchProposal))
        return prop

    def extract_table(self, req: ExtractionRequest) -> StatementProposal | RentRollProposal:
        """Prepare step: operating statement or rent roll transcription (same gates, store and audit)."""
        if req.doc_type not in TABLE_DOC_TYPES:
            raise BackendConfigError(f"extract_table handles {TABLE_DOC_TYPES}, not {req.doc_type!r}")
        task = "operating_statement_units" if req.doc_type == "operating_statement" and req.unit_property \
            else req.doc_type
        prop = self._run(req, task, req.doc_type)
        assert isinstance(prop, (StatementProposal, RentRollProposal))
        return prop

    def classify_documents(self, reqs: list[ClassificationRequest]) -> list[ClassificationProposal | AiError]:
        """Document kind and dates from each file's first two pages (``avm.ai.classify``), in request order; a file
        whose read failed gives the error instead.  All requests go out together (one Message Batch when the backend
        batches).  Not an extraction: nothing goes into the extract store (the caller stores the answer by sha)."""
        ensure_model_calls_allowed("AI classify request")
        if getattr(self.backend, "disabled", False):
            raise ProviderDisabled(f"AI backend {self.backend.name!r} is disabled (ai.backend: null / ai.enabled: false)")
        if self.backend.network and not self.settings.allow_document_text:
            raise DocumentTextBlocked(
                f"backend {self.backend.name!r} sends data off the machine and ai.allow_document_text is false")
        template = get_template(TEMPLATE_FOR_TASK["classify"])
        schema = classification_response_schema()
        bodies = [build_request_body(template, {"request": classify_wire_payload(r), "response_schema": schema},
                                     "document") for r in reqs]
        many = getattr(self.backend, "complete_many", None)
        if many is not None:
            first = many(bodies)
        else:
            first = []
            for b in bodies:
                try:
                    first.append(self.backend.complete(b))
                except BackendError as e:
                    first.append(e)
        out: list[ClassificationProposal | AiError] = []
        for req, body, raw0 in zip(reqs, bodies, first):
            out.append(self._finish_classify(template, req, body, raw0))
        return out

    def _finish_classify(self, template, req: ClassificationRequest, body: bytes, raw0: str | BackendError):
        request_sha = sha256_hex(body.decode("utf-8"))
        ts = self.clock()
        run_id = make_run_id(ts, request_sha)
        raw = raw0
        prop: ClassificationProposal | None = None
        errors: list[str] = []
        attempts = 0
        for attempts in (1, 2):  # one fresh retry on a rejected or failed reply
            if attempts == 2:
                try:
                    raw = self.backend.complete(body)
                except BackendError as e:
                    raw = e
            if isinstance(raw, BackendError):
                errors.append(f"attempt {attempts}: backend error: {raw}")
                continue
            try:
                prop = validate_classification(parse_json_object(raw)).model_copy(update={"ai_run_id": run_id})
                break
            except ProposalRejected as e:
                errors.append(f"attempt {attempts}: {e}")
        report: dict[str, Any] = {"schema_valid": prop is not None}
        if errors:
            report["attempt_errors"] = errors
        record = AuditRecord(
            run_id=run_id, timestamp=ts, task=template.task, provider=self.backend.name,
            model_version=self.backend.model_version, prompt_template_id=template.template_id,
            prompt_sha256=template.sha256, request_sha256=request_sha,
            request_body=body.decode("utf-8") if self.settings.store_requests else None,
            response_raw=raw if isinstance(raw, str) else "", attempts=attempts,
            status="proposed" if prop is not None else "rejected",
            proposal=prop.model_dump(mode="json") if prop is not None else None,
            validation_report=report, file_sha256=req.file_sha256,
        )
        self.last_audit = record
        if self.audit_dir is not None:
            write_audit(record, self.audit_dir)
        if prop is None:
            return ProposalRejected(f"run {run_id}: {errors[-1] if errors else 'no reply'}")
        return prop

    # ------------------------------------------------------------ internals
    def _check_extract_once(self, req: ExtractionRequest) -> ExtractEntry | None:
        """V-AI-02: one model read per PDF sha256.  Returns the loan's entry a forced run supersedes."""
        if self.extract_store is None:
            raise BackendConfigError("extractions need an extract store to enforce V-AI-02")
        sha = req.file_sha256
        if not sha:
            raise BackendConfigError("ExtractionRequest.file_sha256 is required to enforce V-AI-02")
        existing = self.extract_store.get(sha)
        if existing is not None or self.extract_store.seen(sha):
            # an archived entry (superseded by a forced re-extract) still counts: the content was read once
            status = existing.status if existing is not None else "archived"
            raise ExtractAlreadyExists(
                f"file {sha} already has a {status} extract; it is read once and never re-extracted "
                "(--force does not apply to an unchanged file)",
                existing=existing,
            )
        if req.doc_type in TABLE_DOC_TYPES:
            # statement / rent roll reads: a loan may have several files (a full year and a YTD statement), so a
            # new file never supersedes (archives) another file's read; each file is still read once (above)
            return None
        prior = self.extract_store.current_for_loan(req.loan_id, req.doc_type) if req.loan_id else None
        if prior is not None and prior.status == "reviewed" and not (req.force_reason and req.force_reason.strip()):
            raise ExtractAlreadyExists(
                f"loan {req.loan_id} has a reviewed {req.doc_type} extract for {prior.file_sha256}; the PDF changed, "
                "re-extraction needs --force --reason",
                existing=prior,
            )
        return prior

    def _run(self, req: ExtractionRequest, task_key: str, doc_type: str):
        ensure_model_calls_allowed(f"AI {task_key} request")
        if getattr(self.backend, "disabled", False):
            raise ProviderDisabled(f"AI backend {self.backend.name!r} is disabled (ai.backend: null / ai.enabled: false)")
        prior = self._check_extract_once(req)
        if self.backend.network and not self.settings.allow_document_text:
            raise DocumentTextBlocked(
                f"backend {self.backend.name!r} sends data off the machine and ai.allow_document_text is false; "
                "document text may only go to the file_replay backend"
            )
        template = get_template(TEMPLATE_FOR_TASK[task_key])
        payload = {"request": wire_payload(req), "response_schema": response_schema(req)}
        attachments = getattr(req, "attachments", ()) or ()
        body = build_request_body(template, payload, doc_type, attachments)
        request_sha = sha256_hex(body.decode("utf-8"))
        ts = self.clock()
        run_id = make_run_id(ts, request_sha)

        raw = ""
        error: str | None = None
        prop = None
        attempts = 0
        attempt_errors: list[str] = []
        backend_error: BackendError | None = None
        for attempts in (1, 2, 3):  # E.3: no repair, but up to two fresh retries (2026-11-20: a schema-valid but
            # truncated reply, e.g. one field of an appraisal, happens now and then and a fresh call reads it fully)
            try:
                raw = self.backend.complete(body, attachments=attachments) if attachments else self.backend.complete(body)
            except BackendError as e:
                if attempts == 1:
                    raise  # nothing was received yet: no audit record
                # an earlier attempt got a (rejected) reply: audit it before the error propagates
                backend_error = e
                error = f"backend error: {e}"
                attempt_errors.append(f"attempt {attempts}: {error}")
                break
            try:
                parsed = validate_proposal_raw(raw, req)
                prop = parsed
                error = None
                break
            except ProposalRejected as e:
                error = str(e)
                attempt_errors.append(f"attempt {attempts}: {error}")

        report: dict[str, Any] = {"schema_valid": prop is not None}
        if error:
            report["error"] = error
        if attempt_errors:
            report["attempt_errors"] = attempt_errors
        if prop is not None:
            # MetIQ's read is the answer (2026-11-20, user: "Do not compare code results to AI. Just ai reads"): no
            # code check against the document text drops or changes what the model returned
            prop = prop.model_copy(update={"ai_run_id": run_id})

        record = AuditRecord(
            run_id=run_id,
            timestamp=ts,
            task=template.task,
            provider=self.backend.name,
            model_version=self.backend.model_version,
            prompt_template_id=template.template_id,
            prompt_sha256=template.sha256,
            request_sha256=request_sha,
            request_body=body.decode("utf-8") if self.settings.store_requests else None,
            response_raw=raw,
            attempts=attempts,
            status="proposed" if prop is not None else "rejected",
            proposal=prop.model_dump(mode="json") if prop is not None else None,
            validation_report=report,
            file_sha256=req.file_sha256,
        )
        self.last_audit = record
        if self.audit_dir is not None:
            write_audit(record, self.audit_dir)
        if backend_error is not None:
            raise backend_error
        if prop is None:
            raise ProposalRejected(f"run {run_id}: {error}")
        if isinstance(req, ExtractionRequest):
            assert self.extract_store is not None and req.file_sha256
            if prior is not None:
                self.extract_store.archive(prior.file_sha256, req.force_reason or "superseded by a new PDF")
            self.extract_store.save_draft(ExtractEntry(
                file_sha256=req.file_sha256, doc_type=req.doc_type, loan_id=req.loan_id, status="draft",
                ai_run_id=run_id, created_at=ts, proposal=prop.model_dump(mode="json"),
                supersedes=prior.file_sha256 if prior is not None else None, force_reason=req.force_reason,
            ))
        return prop


def validate_proposal_raw(raw: str, req: ExtractionRequest):
    """Parse one JSON object and validate it against the request (taken as returned: nothing to restore)."""
    return validate_proposal(parse_json_object(raw), req)


def build_provider(
    ai: AiSettings | Mapping[str, Any] | None = None,
    *,
    client: Any = None,
    extract_store: ExtractStore | None = None,
    audit_dir: Path | None = None,
    clock: Callable[[], datetime] | None = None,
) -> MetIQProvider:
    """Provider for the ``ai:`` config block (raw mapping or ``AiSettings``).

    The raw mapping may carry keys ``AiSettings`` lacks (``model``,
    ``replay_dir``, ``effort``, ``max_tokens``); see
    ``avm.ai.backends.build_backend``.
    """
    from avm.ai.backends import build_backend, split_ai_config

    settings, _ = split_ai_config(ai)
    return MetIQProvider(build_backend(ai, client=client), settings, extract_store=extract_store,
                         audit_dir=audit_dir, clock=clock)


__all__ = [
    "APPRAISAL_TIE_CHECKS",
    "RENT_ROLL_TIE_CHECKS",
    "STATEMENT_CODES",
    "STATEMENT_TIE_CHECKS",
    "TABLE_DOC_TYPES",
    "RentRollEntry",
    "RentRollProposal",
    "StatedFigure",
    "StatementLine",
    "StatementPeriod",
    "StatementProposal",
    "TieOutCheck",
    "AiCallRefused",
    "AiError",
    "ExtractAlreadyExists",
    "ExtractEntry",
    "ExtractStore",
    "FileExtractStore",
    "ModelCallForbidden",
    "ensure_model_calls_allowed",
    "load_reviewed_extract",
    "model_calls_forbidden",
    "no_model_calls",
    "Backend",
    "BackendConfigError",
    "BackendError",
    "ClassificationProposal",
    "ClassificationRequest",
    "ClassifyPage",
    "DocumentTextBlocked",
    "ExtractedField",
    "ExtractionProposal",
    "ExtractionRequest",
    "Page",
    "ProposalRejected",
    "ProviderDisabled",
    "MetIQProvider",
    "ReplayMissing",
    "StandardizationProvider",
    "TargetField",
    "appraisal_target_schema",
    "build_provider",
    "draft_appraisal_extract",
    "validate_proposal",
]
