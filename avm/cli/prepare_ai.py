"""AI reads for the prepare step (``avm prepare-loan``): the ``DocumentReader`` that ``avm.ingest.collateral`` is given.

The ingest layer never imports ``avm.ai`` at runtime (``tests/validation/test_no_provider_in_batch_path.py``), so the
provider calls live here: request building (the tie-out templates), the once-only extract store (one model read per
file sha256, V-AI-02: a stored proposal is reused, never re-read), and the appraisal draft (``draft_appraisal_extract``,
the same code ``avm extract-appraisal`` uses).  Everything returned is plain JSON data that the caller validates
again against ``avm.contracts`` models.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import base64
import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar

from avm.contracts.prepare import MlaProposalV2
from avm.ai.documents import TABLE_DOC_TYPES
from avm.ai.schemas import Attachment
from avm.ai.provider import (
    ExtractAlreadyExists,
    ExtractionProposal,
    ExtractionRequest,
    Page,
    TargetField,
    appraisal_target_schema,
    draft_appraisal_extract,
)

PROPERTY_FIELDS = (
    TargetField(name="property_name", kind="string", unit="text", description="property name as printed"),
    TargetField(name="address", kind="string", unit="text", description="full street address line as printed"),
    TargetField(name="property_type_text", kind="string", unit="text", description="property type as printed"),
    TargetField(name="unit_count", kind="integer", unit="units", description="number of units (multifamily, storage)"),
)
"""Asked in the same appraisal request (one model read per PDF, V-AI-02); stripped from the C.4 extract by the caller."""


APPRAISAL_PDF_CHUNK_PAGES = 100
"""Most appraisal pages per model read; a longer report goes in equal parts (``AiReader._appraisal_in_parts``)."""


class ReadRefused(RuntimeError):
    """The read cannot be done (no provider configured, or the file was stored as another document kind)."""


MLA_V4_KIND = "appraisal_mla_v4"
"""The document kind of a v4 MLA read (``extract_appraisal_mla.v4``); the legacy reads are ``appraisal_mla``."""
MLA_LEGACY_TEMPLATES = ("extract_appraisal_mla.v3", "extract_appraisal_mla.v2", "extract_appraisal_mla.v1")
"""Stored legacy MLA reads, newest first (a complete one is reused, adapted in memory)."""


def _mla_chunks(n: int, pdf: bytes | None) -> list[list[int]]:
    """Page indexes (0-based) of each MLA read: the whole report, or equal parts of at most
    ``APPRAISAL_PDF_CHUNK_PAGES`` pages (no PDF = one read of the page texts)."""
    if pdf is None or n <= APPRAISAL_PDF_CHUNK_PAGES:
        return [list(range(n))]
    k = -(-n // APPRAISAL_PDF_CHUNK_PAGES)
    size = -(-n // k)
    return [list(range(s, min(n, s + size))) for s in range(0, n, size)]


def _mla_key(sha: str, template: str, idx: list[int], n_chunks: int, rev: int = 0) -> str:
    """The store key of one MLA read of a file: the whole report, or one part (its pages in the key); revision
    ``rev`` > 0 is a forced re-read (``force_mla_reread``), so an earlier read is never overwritten."""
    text = f"{sha}:appraisal_mla:{template}"
    if n_chunks > 1:
        text += f":pdf-pages-{idx[0] + 1}-{idx[-1] + 1}"
    if rev:
        text += f":reread-{rev}"
    return hashlib.sha256(text.encode()).hexdigest()


def _located_key(sha: str, template: str, located: tuple[int, ...], rev: int) -> str:
    text = f"{sha}:appraisal_mla:{template}:located:{','.join(map(str, located))}"
    return hashlib.sha256((text + (f":reread-{rev}" if rev else "")).encode()).hexdigest()


def _with_text(pages: Sequence[Any], pdf: bytes | None) -> list[Any]:
    """The pages with their text: a PDF read carries stub pages (no text), so the locate step reads the text here
    (the locate request is text only; the file itself is not sent)."""
    if pdf is None or any((getattr(p, "text", "") or "").strip() for p in pages):
        return list(pages)
    import io

    import pypdfium2 as pdfium

    from avm.ingest.collateral import DocPage

    doc = pdfium.PdfDocument(io.BytesIO(pdf))
    return [DocPage(page_no=i + 1, text=doc[i].get_textpage().get_text_range()) for i in range(len(doc))]


def _latest_mla_rev(reader: Any, sha: str, template: str, chunks: list[list[int]], located: tuple[int, ...]) -> int:
    """The highest revision with a v4 read stored under this file (0 = the first read, or none)."""
    rev = 0
    while True:
        nxt = rev + 1
        taken = reader.stored(_mla_key(sha, template, chunks[0], len(chunks), nxt), MLA_V4_KIND) is not None
        if not taken and located:
            taken = reader.stored(_located_key(sha, template, located, nxt), MLA_V4_KIND) is not None
        if not taken:
            return rev
        rev = nxt


_MLA_FORCE: ContextVar[bool] = ContextVar("mla_force_reread", default=False)
_MLA_REASON: ContextVar[str | None] = ContextVar("mla_reread_reason", default=None)


@contextmanager
def force_mla_reread(reason: str):
    """Inside this context the appraisal's MLA is read again with v4 (per loan, explicit; ``reread-mla``), the new read
    stored as a new revision beside the earlier ones (2026-11-26)."""
    t1, t2 = _MLA_FORCE.set(True), _MLA_REASON.set(reason)
    try:
        yield
    finally:
        _MLA_FORCE.reset(t1)
        _MLA_REASON.reset(t2)


def reread_mla(root: Any, batch: str, loan_id: str, *, as_of: Any, reason: str, ai_config: Any = None,
               appraisal_date: Any = None) -> Any:
    """Re-read one loan's appraisal MLA with v4 (explicit, per loan; 2026-11-26): the prepare of the loan with the
    MLA read forced.  Its other reads are reused as stored; the earlier MLA reads stay on file, the new one is the
    loan's current read.  ``reason`` is required and kept with the read."""
    from avm.cli.offline import prepare_loan_inputs

    if not (reason or "").strip():
        raise ValueError("reread-mla needs a reason")
    with force_mla_reread(reason.strip()):
        return prepare_loan_inputs(root, batch, loan_id, as_of=as_of, ai_config=ai_config,
                                   appraisal_date=appraisal_date)


def _join_runs(parts: list[tuple[list[int], dict, str | None]]) -> str | None:
    return ",".join(r for _, _, r in parts if r) or None


def _remap_mla(prop: MlaProposalV2, page: Callable[[int], int], prefix: str) -> MlaProposalV2:
    """``prop`` with its pages moved (``page``) and its profile ids prefixed (every reference with them)."""
    def pid(x: str) -> str:
        return f"{prefix}{x}" if prefix else x

    profiles = tuple(p.model_copy(update={"profile_id": pid(p.profile_id),
                                          "page": page(p.page) if p.page is not None else None})
                     for p in prop.profiles)
    terms = tuple(t.model_copy(update={"profile_id": pid(t.profile_id), "page": page(t.page)}) for t in prop.terms)
    asg = tuple(a.model_copy(update={"profile_id": pid(a.profile_id), "page": page(a.page)}) for a in prop.assignments)
    return prop.model_copy(update={"profiles": profiles, "terms": terms, "assignments": asg})


def _join_mla(parts: list[MlaProposalV2]) -> MlaProposalV2:
    """Parts as one proposal: profiles and terms and assignments in order (ids already distinct per part).  A profile
    that a later part repeats (the same label, space type and scope; the parts overlap at a page or a table) is one
    profile: the first part's is kept, the repeat's terms are dropped and its assignments name the kept profile."""
    notes = [p.note for p in parts if p.note]
    kept: dict[tuple[str, str, str], str] = {}  # (label, space type, scope) -> the profile id kept
    remap: dict[str, str] = {}  # a dropped profile id -> the kept one
    profiles: list[Any] = []
    for prof in (x for p in parts for x in p.profiles):
        key = (prof.label, prof.space_type, prof.scope)
        if key in kept:
            remap[prof.profile_id] = kept[key]
            continue
        kept[key] = prof.profile_id
        profiles.append(prof)
    terms = tuple(t for p in parts for t in p.terms if t.profile_id not in remap)
    assignments = tuple(a.model_copy(update={"profile_id": remap.get(a.profile_id, a.profile_id)})
                        for p in parts for a in p.assignments)
    return MlaProposalV2(found=any(p.found for p in parts), note="; ".join(notes)[:500],
                         profiles=tuple(profiles), terms=terms, assignments=assignments)


class AiReader:
    """``avm.ingest.collateral.DocumentReader`` backed by a provider factory and the file extract store."""

    def __init__(self, provider_factory: Callable[[], Any] | None, store: Any, *, classify_db: Any = None) -> None:
        self.factory = provider_factory
        self.store = store
        # app store holding doc_classifications; None = MetIQ classification unavailable (prepare refuses)
        self.classify_db = classify_db

    # ---- document kinds (2026-11-21: a small model reads the first two pages; stored by sha, read once)
    def stored_classifications(self, shas: Sequence[str]) -> dict[str, dict[str, Any]] | None:
        """``{sha: classification}`` already stored under the current classify template, looked up by hash alone
        (nothing is opened or parsed).  ``None`` when no app store is configured."""
        if self.classify_db is None:
            return None
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.store import classifications

        current = TEMPLATE_FOR_TASK["classify"]
        return {k: v for k, v in classifications.get_many(self.classify_db, list(dict.fromkeys(shas))).items()
                if v["template_id"] == current}

    def classify_documents(self, files: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]] | None:
        """``{sha: classification}`` for ``files`` (each ``{sha, name, sheet_names, pages}``; ``pages`` already cut
        to the first two).  Stored answers are reused; the rest are read together and stored.  ``None`` when no app
        store is configured; a file whose read failed is left out (nothing stored, so a rerun retries)."""
        if self.classify_db is None:
            return None
        from avm.ai.provider import AiError, ClassificationRequest, ClassifyPage
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.store import classifications

        current = TEMPLATE_FOR_TASK["classify"]
        shas = list(dict.fromkeys(f["sha"] for f in files))
        got = {k: v for k, v in classifications.get_many(self.classify_db, shas).items() if v["template_id"] == current}
        todo = [f for f in {f["sha"]: f for f in files}.values() if f["sha"] not in got]
        if todo:
            if self.factory is None:
                raise ReadRefused("document classification is configured but no provider is")
            provider = self.factory()
            reqs = [ClassificationRequest(file_name=f["name"], sheet_names=tuple(f.get("sheet_names") or ()),
                                          pages=tuple(ClassifyPage(page_no=p.page_no, text=p.text) for p in f["pages"]),
                                          file_sha256=f["sha"]) for f in todo]
            for f, res in zip(todo, provider.classify_documents(reqs)):
                if isinstance(res, AiError):
                    continue
                row = {"sha256": f["sha"], "doc_type": res.doc_type, "reason": res.reason,
                       "as_of_date": res.as_of_date.isoformat() if res.as_of_date else None,
                       "as_of_quote": res.as_of_quote, "property_type": res.property_type,
                       "property_subtype": res.property_subtype,
                       "periods": [p.model_dump(mode="json") for p in res.periods], "file_name": f["name"],
                       "model": provider.model_version, "template_id": current,
                       "ai_run_id": res.ai_run_id}
                classifications.put(self.classify_db, row)
            got = {k: v for k, v in classifications.get_many(self.classify_db, shas).items()
                   if v["template_id"] == current}
        return got

    # ---- store lookups
    def stored(self, sha: str, kind: str) -> tuple[dict, str | None] | None:
        entry = self.store.get(sha) if self.store is not None else None
        if entry is None or entry.proposal is None:
            return None
        if entry.doc_type != kind:
            raise ReadRefused(f"file {sha[:12]} was already read as a {entry.doc_type}, not a {kind}")
        return entry.proposal, entry.ai_run_id

    def stored_tie_out(self, sha: str) -> list[dict]:
        entry = self.store.get(sha) if self.store is not None else None
        return list((entry.proposal or {}).get("tie_out", [])) if entry is not None else []

    def prior_reviewed(self, loan_id: str, kind: str) -> str | None:
        prior = self.store.current_for_loan(loan_id, kind) if self.store is not None else None
        return prior.file_sha256 if prior is not None and prior.status == "reviewed" else None

    # ---- reads
    def _call(self, kind: str, req: ExtractionRequest) -> tuple[dict, str | None, bool]:
        hit = self.stored(req.file_sha256, kind)
        if hit is not None:
            return hit[0], hit[1], True
        if self.factory is None:
            raise ReadRefused(f"{kind}: an AI read is needed but no provider is configured")
        provider = self.factory()
        try:
            prop = provider.extract_table(req) if kind in TABLE_DOC_TYPES else provider.extract_document(req)
        except ExtractAlreadyExists as e:
            if e.existing is None or e.existing.proposal is None:
                raise
            return e.existing.proposal, e.existing.ai_run_id, True
        return prop.model_dump(mode="json"), prop.ai_run_id, False

    @staticmethod
    def _pages(pages: Sequence[Any]) -> tuple[Page, ...]:
        return tuple(Page(page_no=p.page_no, text=p.text) for p in pages)

    @staticmethod
    def _attach(pdf: bytes | None) -> tuple[Attachment, ...]:
        """The PDF itself for the model (2026-11-20: MetIQ reads the actual file)."""
        if pdf is None:
            return ()
        return (Attachment(media_type="application/pdf", sha256=hashlib.sha256(pdf).hexdigest(),
                           data_b64=base64.standard_b64encode(pdf).decode("ascii")),)

    def appraisal(self, *, loan_id: str, pages: Sequence[Any], sha: str, rel_pdf: str,
                  force_reason: str | None, pdf: bytes | None = None) -> dict[str, Any]:
        req = ExtractionRequest(doc_type="appraisal", target_schema=appraisal_target_schema() + PROPERTY_FIELDS,
                                pages=self._pages(pages), file_sha256=sha, loan_id=loan_id,
                                force_reason=force_reason, tie_out=True, attachments=self._attach(pdf))
        # an archived read (seen, not live) goes through the one-request path, whose read-once gate refuses it (V-AI-02)
        if pdf is not None and len(pages) > APPRAISAL_PDF_CHUNK_PAGES and self.stored(sha, "appraisal") is None \
                and not (self.store is not None and self.store.seen(sha)):
            data, run_id, reused = self._appraisal_in_parts(req, pdf, len(pages))
        else:
            data, run_id, reused = self._call("appraisal", req)
        data = dict(data)
        parts_rejected = data.pop("parts_rejected", [])
        prop = ExtractionProposal.model_validate(data)
        draft = draft_appraisal_extract(prop, req, appraisal_sha256=sha, source_file=rel_pdf)
        extra = {f.name: draft.pop(f.name)["value"] for f in PROPERTY_FIELDS if f.name in draft}
        return {"draft": draft, "extra": extra, "tie_out": [t.model_dump(mode="json") for t in prop.tie_out],
                "ai_run_id": run_id, "reused": reused, "not_found": list(prop.not_found),
                "parts_rejected": parts_rejected}

    def _appraisal_in_parts(self, req: ExtractionRequest, pdf: bytes, n: int) -> tuple[dict, str | None, bool]:
        """An appraisal over ``APPRAISAL_PDF_CHUNK_PAGES`` pages, read in equal parts of at most that many pages
        (2026-11-21, user: "check the page count of appraisals and chunk it as needed"; a 191-page scanned report sent
        whole came back empty three times).  Each part is the same appraisal read of a PDF holding only its pages,
        stored under its own key, so a repeat run makes no new call.  Merged per field: the value MetIQ gave with the
        highest confidence across parts (page numbers made whole-document); a field no part found stays not found.
        The merged read is stored under the file's own sha256 as the loan's appraisal extract, as a one-request read
        would be.  A part whose reply is rejected is skipped for this run and listed in ``parts_rejected`` (prepare
        warns APP-PART-UNREAD); the merged read is then not stored, so the next prepare asks again for only the
        rejected parts (the others are stored under their own keys).  All rejected = the read fails."""
        from datetime import UTC, datetime

        from avm.ai.errors import ProposalRejected
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.ai.stores import ExtractEntry
        from avm.ingest.collateral import pdf_slice, pdf_stub_pages

        sha, loan_id = req.file_sha256 or "", req.loan_id
        prior = self.store.current_for_loan(loan_id, "appraisal") if self.store is not None and loan_id else None
        if prior is not None and prior.file_sha256 != sha and prior.status == "reviewed" and prior.proposal \
                and not (req.force_reason or "").strip():
            return prior.proposal, prior.ai_run_id, True  # as the one-request read: a reviewed extract is not replaced
        k = -(-n // APPRAISAL_PDF_CHUNK_PAGES)
        size = -(-n // k)
        template = TEMPLATE_FOR_TASK["appraisal_tieout"]
        parts: list[tuple[int, int, dict, str | None, bool]] = []
        rejected: list[str] = []
        for start in range(0, n, size):
            idx = list(range(start, min(n, start + size)))
            key = hashlib.sha256(f"{sha}:appraisal:{template}:pdf-pages-{idx[0] + 1}-{idx[-1] + 1}".encode()).hexdigest()
            part = req.model_copy(update={"pages": self._pages(pdf_stub_pages(len(idx))), "file_sha256": key,
                                          "loan_id": None, "force_reason": None,
                                          "attachments": self._attach(pdf_slice(pdf, idx))})
            try:
                data, run_id, reused = self._call("appraisal", part)
            except ProposalRejected as e:
                rejected.append(f"pages {idx[0] + 1}-{idx[-1] + 1}: {e}")
                continue
            parts.append((start, idx[-1], data, run_id, reused))
        if not parts:
            raise ProposalRejected(f"appraisal read in parts: every part was rejected ({'; '.join(rejected)})")
        best: dict[str, dict] = {}
        not_found: set[str] = set()
        tie_out: list[dict] = []
        for start, last, data, _, _ in parts:
            for name, f in (data.get("fields") or {}).items():
                if isinstance(f.get("page"), int) and f["page"] > 0:
                    f = dict(f, page=f["page"] + start)
                if name not in best or float(f.get("confidence") or 0) > float(best[name].get("confidence") or 0):
                    best[name] = f
            not_found |= set(data.get("not_found") or ())
            for c in data.get("tie_out") or ():
                # a part's check covers only its own pages, never the whole report (2026-11-22, code review)
                c = dict(c, note=f"pages {start + 1}-{last + 1} only (appraisal read in parts)"
                                 + (f"; {c['note']}" if c.get("note") else ""))
                tie_out.append(dict(c, page=c["page"] + start) if isinstance(c.get("page"), int) and c["page"] > 0
                               else c)
        run_ids = ",".join(r for _, _, _, r, _ in parts if r)
        merged = {"fields": best, "not_found": [x for x in req.field_names if x in not_found and x not in best],
                  "tie_out": tie_out, "ai_run_id": run_ids or None}
        if rejected:
            # not stored: the read-once gate would keep the missing pages unread for good (2026-11-22, code review).
            # The parts that were read are stored under their own keys, so the next prepare asks only for the rest.
            merged["parts_rejected"] = rejected
        elif self.store is not None and not self.store.seen(sha):
            if prior is not None and prior.file_sha256 != sha:
                self.store.archive(prior.file_sha256, req.force_reason or "superseded by a new PDF")
            self.store.save_draft(ExtractEntry(
                file_sha256=sha, doc_type="appraisal", loan_id=loan_id, status="draft", ai_run_id=run_ids or None,
                created_at=datetime.now(UTC), proposal=merged,
                supersedes=prior.file_sha256 if prior is not None and prior.file_sha256 != sha else None,
                force_reason=req.force_reason))
        return merged, run_ids or None, all(r for _, _, _, _, r in parts)

    # ---- market leasing assumptions (MLA v2, 2026-11-26)
    def _stored_mla_chunks(self, sha: str, kind: str, template: str, chunks: list[list[int]], rev: int
                           ) -> list[tuple[list[int], dict, str | None]] | None:
        """Each chunk's stored read under ``kind`` and ``template`` at revision ``rev``; None unless all are stored."""
        out: list[tuple[list[int], dict, str | None]] = []
        for idx in chunks:
            hit = self.stored(_mla_key(sha, template, idx, len(chunks), rev), kind)
            if hit is None:
                return None
            out.append((idx, hit[0], hit[1]))
        return out

    @staticmethod
    def _mla_join(parts: list[tuple[list[int], dict, str | None]], legacy: bool) -> tuple[MlaProposalV2, list[str]]:
        """Stored or fresh part reads as one v2 proposal: a legacy read adapted in memory; a v4 read taken as stored
        (its stub pages are moved to the whole document and, in a multi-part read, its profile ids prefixed)."""
        from avm.ingest.mla import adapt_v1

        multi = len(parts) > 1
        out: list[MlaProposalV2] = []
        rejected: list[str] = []
        for j, (idx, data, _) in enumerate(parts):
            prefix = f"c{j + 1}-" if multi else ""
            if legacy:
                prop = _remap_mla(adapt_v1(data), lambda p, i=idx: p + i[0], prefix)
            else:
                try:
                    prop = MlaProposalV2.model_validate(data)
                except ValueError as e:
                    rejected.append(f"pages {idx[0] + 1}-{idx[-1] + 1}: stored read not usable ({e})")
                    continue
                prop = _remap_mla(prop, lambda p, i=idx: i[p - 1] + 1 if 1 <= p <= len(i) else p, prefix)
            out.append(prop)
        return _join_mla(out), rejected

    def _mla_located(self, *, pages: Sequence[Any], sha: str, stored_only: bool) -> tuple[int, ...]:
        """The page numbers the v4 read is cut to: ``locate_appraisal_mla`` over the page texts (text only, stored under
        the file's sha).  ``stored_only``: the stored answer or nothing, never a model call.  Empty when nothing is
        located or the locate read fails (the caller reads the report in parts)."""
        from avm.ai.errors import ProposalRejected
        from avm.ai.prompts import TEMPLATE_FOR_TASK

        if not any((getattr(p, "text", "") or "").strip() for p in pages):
            return ()
        template = TEMPLATE_FOR_TASK["appraisal_locate"]
        key = hashlib.sha256(f"{sha}:appraisal_locate:{template}".encode()).hexdigest()
        if stored_only:
            hit = self.stored(key, "appraisal_locate")
            if hit is None:
                return ()
            data = hit[0]
        else:
            req = ExtractionRequest(doc_type="appraisal_locate", target_schema=(), pages=self._pages(pages),
                                    file_sha256=key)
            try:
                data, _, _ = self._call("appraisal_locate", req)
            except (ProposalRejected, ReadRefused):
                return ()
        known = {p.page_no for p in pages}
        return tuple(sorted({int(p["page"]) for p in data.get("pages") or () if p.get("page") in known}))

    def appraisal_mla(self, *, pages: Sequence[Any], sha: str, pdf: bytes | None = None,
                      document: str = "appraisal") -> dict[str, Any]:
        """The appraisal's market leasing assumptions as a v2 proposal (MLA v2, 2026-11-26).

        Lookup, with no forced re-read: (1) the v4 read stored under this file (the whole report, or each part of a
        long one, or the located slice), the latest revision; (2) a complete stored v3, v2 or v1 read, adapted in
        memory and never rewritten; (3) otherwise a v4 read: for a long report the pages the text-only locate step
        names as one PDF slice, else the report in equal parts.  A part whose reply is rejected is listed in
        ``parts_rejected``.  Inside ``force_mla_reread()`` steps (1) and (2) are skipped and the read is stored as a
        new revision (never overwriting the earlier reads)."""
        from avm.ai.errors import ProposalRejected
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.ingest.collateral import pdf_slice, pdf_stub_pages

        # the final transaction memo (2026-11-27): its own template; no appraisal locate step and no legacy reads
        ftm = document == "final_transaction_memo"
        v4 = TEMPLATE_FOR_TASK["ftm_mla_v4" if ftm else "appraisal_mla_v4"]
        n = len(pages)
        chunks = _mla_chunks(n, pdf)
        forced = _MLA_FORCE.get()
        located_known = (self._mla_located(pages=_with_text(pages, pdf), sha=sha, stored_only=True)
                         if pdf is not None and not ftm else ())
        latest = _latest_mla_rev(self, sha, v4, chunks, located_known)
        if not forced:
            # (1) the v4 read at the latest revision: its parts, or its located slice
            hit = self._stored_mla_chunks(sha, MLA_V4_KIND, v4, chunks, latest)
            if hit is not None:
                prop, rejected = self._mla_join(hit, legacy=False)
                return self._mla_read_result(prop, _join_runs(hit), True, rejected)
            if located_known and len(located_known) < n:
                position = {x.page_no: i for i, x in enumerate(pages)}
                idx = [position[x] for x in located_known]
                hit2 = self.stored(_located_key(sha, v4, located_known, latest), MLA_V4_KIND)
                if hit2 is not None:
                    prop, rejected = self._mla_join([(idx, hit2[0], hit2[1])], legacy=False)
                    return self._mla_read_result(prop, hit2[1], True, rejected)
            # (2) a complete legacy read (v3, then v2, then v1); an FTM has none
            for legacy_template in (() if ftm else MLA_LEGACY_TEMPLATES):
                hit = self._stored_mla_chunks(sha, "appraisal_mla", legacy_template, chunks, 0)
                if hit is not None:
                    prop, rejected = self._mla_join(hit, legacy=True)
                    return self._mla_read_result(prop, _join_runs(hit), True, rejected)
        rev = latest + 1 if forced else latest  # a partly stored read is completed under its own keys
        attachments = self._attach(pdf)
        base = ExtractionRequest(doc_type=MLA_V4_KIND, target_schema=(), pages=self._pages(pages),
                                 file_sha256=_mla_key(sha, v4, list(range(n)), 1, 0), attachments=attachments,
                                 force_reason=_MLA_REASON.get())
        # a report that fits in one read: the whole document, as before
        if len(chunks) == 1:
            data, run_id, reused = self._call(MLA_V4_KIND, base.model_copy(update={"file_sha256": _mla_key(
                sha, v4, list(range(n)), 1, rev)}))
            prop, rejected = self._mla_join([(list(range(n)), data, run_id)], legacy=False)
            return self._mla_read_result(prop, run_id, reused, rejected)
        # (3a) a long report: the pages the locate step names, as one PDF slice
        located = (self._mla_located(pages=_with_text(pages, pdf), sha=sha, stored_only=False)
                   if pdf is not None and not ftm else ())
        if located and len(located) < n:
            position = {x.page_no: i for i, x in enumerate(pages)}
            idx = [position[p] for p in located]  # 0-based PDF pages
            req = base.model_copy(update={"pages": self._pages(pdf_stub_pages(len(idx))),
                                          "file_sha256": _located_key(sha, v4, located, rev),
                                          "attachments": self._attach(pdf_slice(pdf, idx))})
            try:
                data, run_id, reused = self._call(MLA_V4_KIND, req)
            except ProposalRejected:
                pass  # the located read was refused: the report is read in parts below
            else:
                prop, rejected = self._mla_join([(idx, data, run_id)], legacy=False)
                return self._mla_read_result(prop, run_id, reused, rejected)
        # (3b) the report in equal parts
        parts: list[tuple[list[int], dict, str | None]] = []
        rejected: list[str] = []
        reused_all = True
        for idx in chunks:
            part = base.model_copy(update={"pages": self._pages(pdf_stub_pages(len(idx))),
                                           "file_sha256": _mla_key(sha, v4, idx, len(chunks), rev),
                                           "attachments": self._attach(pdf_slice(pdf, idx))})
            try:
                data, run_id, reused = self._call(MLA_V4_KIND, part)
            except ProposalRejected as e:
                rejected.append(f"pages {idx[0] + 1}-{idx[-1] + 1}: {e}")
                continue
            parts.append((idx, data, run_id))
            reused_all = reused_all and reused
        if not parts:
            raise ProposalRejected(f"appraisal MLA read in parts: every part was rejected ({'; '.join(rejected)})")
        prop, more = self._mla_join(parts, legacy=False)
        return self._mla_read_result(prop, _join_runs(parts), reused_all, rejected + more)

    @staticmethod
    def _mla_read_result(prop: MlaProposalV2, run_id: str | None, reused: bool,
                         parts_rejected: list[str]) -> dict[str, Any]:
        return {"proposal": prop.model_dump(mode="json"), "ai_run_id": run_id, "reused": bool(reused),
                "parts_rejected": parts_rejected}

    def match_mla(self, *, profiles: Sequence[dict[str, Any]], assignments: Sequence[dict[str, Any]],
                  suites: Sequence[dict[str, Any]], sha: str) -> dict[str, Any] | None:
        """``match_mla_profiles``: the profile each rent-roll suite belongs to (text only; 2026-11-26).  Stored under a
        key of the profiles, assignments and suites, so the same inputs are read once.  ``None`` when the read is
        refused (the caller falls back to the space-type join and warns)."""
        from avm.ai.errors import ProposalRejected
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.ai.schemas import MatchAssignment, MatchProfile, MatchSuite

        def _only(model: Any, x: dict[str, Any]) -> Any:  # the stored rows carry more (basis, page, quote, ...)
            return model.model_validate({k: v for k, v in x.items() if k in model.model_fields and v is not None})

        pr = tuple(_only(MatchProfile, x) for x in profiles)
        asg = tuple(_only(MatchAssignment, x) for x in assignments)
        su = tuple(_only(MatchSuite, x) for x in suites)
        blob = json.dumps([[x.model_dump(mode="json") for x in g] for g in (pr, asg, su)], sort_keys=True)
        digest = hashlib.sha256(blob.encode()).hexdigest()
        key = hashlib.sha256(f"{sha}:match_mla_profiles:{TEMPLATE_FOR_TASK['match_mla_profiles']}:{digest}".encode()
                             ).hexdigest()
        req = ExtractionRequest(doc_type="match_mla_profiles", target_schema=(), pages=(), file_sha256=key,
                                mla_profiles=pr, mla_assignments=asg, match_suites=su)
        try:
            data, run_id, reused = self._call("match_mla_profiles", req)
        except ProposalRejected:
            return None
        return {"proposal": data, "ai_run_id": run_id, "reused": bool(reused)}

    def rent_schedule(self, *, pages: Sequence[Any], sha: str, suites: Sequence[dict[str, Any]],
                      pdf: bytes | None = None) -> dict[str, Any]:
        """The rent roll's printed rent and recovery schedules (``extract_rent_schedule``), a read of its own
        (2026-11-23).  ``suites``: the rent-roll suites as prepare built them (MetIQ names them in its reply).  Stored
        under a key of the roll's sha256, the template and the suites, so the rent-roll read is untouched and the
        schedule is read once per roll.  A PDF over ``RR_PDF_CHUNK_PAGES`` pages is read in parts (each stored under
        its own key); charges are joined with whole-document pages, a charge found in two parts kept once."""
        from avm.ai.errors import ProposalRejected
        from avm.ai.prompts import TEMPLATE_FOR_TASK
        from avm.ai.schemas import ScheduleSuite
        from avm.ingest.collateral import RR_PDF_CHUNK_PAGES, pdf_slice, pdf_stub_pages

        template = TEMPLATE_FOR_TASK["rent_schedule"]
        su = tuple(ScheduleSuite.model_validate(x) for x in suites)
        su_sha = hashlib.sha256(json.dumps([x.model_dump(mode="json") for x in su], sort_keys=True).encode()).hexdigest()
        key0 = hashlib.sha256(f"{sha}:rent_schedule:{template}:{su_sha}".encode()).hexdigest()
        base = ExtractionRequest(doc_type="rent_schedule", target_schema=(), pages=self._pages(pages),
                                 file_sha256=key0, attachments=self._attach(pdf), suites=su)
        n = len(pages)
        if pdf is None or n <= RR_PDF_CHUNK_PAGES:
            data, run_id, reused = self._call("rent_schedule", base)
            return {"proposal": data, "ai_run_id": run_id, "reused": reused, "parts_rejected": []}
        charges: list[dict] = []
        ends: list[dict] = []
        seen: set[str] = set()
        notes: list[str] = []
        found, run_ids, reused_all, rejected = False, [], True, []
        for start in range(0, n, RR_PDF_CHUNK_PAGES):
            idx = list(range(start, min(n, start + RR_PDF_CHUNK_PAGES)))
            key = hashlib.sha256(f"{key0}:pdf-pages-{idx[0] + 1}-{idx[-1] + 1}".encode()).hexdigest()
            part = base.model_copy(update={"pages": self._pages(pdf_stub_pages(len(idx))), "file_sha256": key,
                                           "attachments": self._attach(pdf_slice(pdf, idx))})
            try:
                data, run_id, reused = self._call("rent_schedule", part)
            except ProposalRejected as e:
                rejected.append(f"pages {idx[0] + 1}-{idx[-1] + 1}: {e}")
                continue
            found = found or bool(data.get("found"))
            if data.get("note") and data.get("found"):
                notes.append(f"pages {idx[0] + 1}-{idx[-1] + 1}: {data['note']}")
            for lst, out in ((data.get("charges") or (), charges), (data.get("lease_through") or (), ends)):
                for e in lst:
                    e = dict(e, page=e["page"] + start) if isinstance(e.get("page"), int) else dict(e)
                    k = json.dumps({x: v for x, v in e.items() if x not in ("page", "quote", "note")}, sort_keys=True,
                                   default=str)
                    if k not in seen:
                        seen.add(k)
                        out.append(e)
            if run_id:
                run_ids.append(run_id)
            reused_all = reused_all and reused
        if rejected and len(rejected) == -(-n // RR_PDF_CHUNK_PAGES):
            raise ProposalRejected(f"rent schedule read in parts: every part was rejected ({'; '.join(rejected)})")
        merged = {"found": found, "note": "; ".join(notes) if found else "no rent schedule in any part",
                  "charges": charges, "lease_through": ends, "ai_run_id": ",".join(run_ids) or None}
        return {"proposal": merged, "ai_run_id": merged["ai_run_id"], "reused": reused_all, "parts_rejected": rejected}

    def table(self, kind: str, *, loan_id: str, pages: Sequence[Any], sha: str,
              pdf: bytes | None = None, unit_property: bool = False) -> dict[str, Any]:
        req = ExtractionRequest(doc_type=kind, target_schema=(), pages=self._pages(pages), file_sha256=sha,
                                loan_id=loan_id, tie_out=True, attachments=self._attach(pdf),
                                unit_property=unit_property)
        data, run_id, reused = self._call(kind, req)
        return {"proposal": data, "ai_run_id": run_id, "reused": reused}


__all__ = ["APPRAISAL_PDF_CHUNK_PAGES", "AiReader", "PROPERTY_FIELDS", "ReadRefused"]
