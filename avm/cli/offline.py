"""Offline commands: document classification, prepare and appraisal extraction. The only place a provider is built.
(2026-11-21: column-mapping proposals are gone; every file goes to MetIQ.)

* ``extract_appraisal`` runs the V-AI-02 gate (``ingest.ai_gate.extraction_gate``)
  and the ``--force --reason`` rule before any provider is built.

Batch runs never import a provider from here; ``avm.cli.batch`` has no
provider code path.
"""

from __future__ import annotations

import functools
import json
import shutil
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from avm.contracts import (
    AppraisalExtract,
    Config,
    ReviewStatus,
    Severity,
    ValidationFlag,
)
from avm.ingest.ai_gate import extraction_gate
from avm.ingest.appraisal import find_appraisal_pdf
from avm.ingest.readers import file_sha256
from avm.reporting.atomic import write_text
from avm.store.extracts import extract_store

EXTRACTS_DIR = "extracts"
"""Folder of the old file extract store under the data root; its JSON files are imported into the app store's
``extracts`` table (``avm.store.extracts``) and kept as a backup."""


class Refused(RuntimeError):
    """A gate or hard rule refused the command (exit code 1)."""

    def __init__(self, message: str, flags: tuple[ValidationFlag, ...] = ()):
        super().__init__(message)
        self.flags = flags


# ---------------------------------------------------------------- appraisal extraction


def _origination(root: Path, loan_id: str) -> Path:
    return root / "properties" / loan_id / "origination"


def appraisal_pdf(root: Path, loan_id: str) -> Path:
    o = _origination(root, loan_id)
    pdf = find_appraisal_pdf(o)
    if pdf is None:
        raise FileNotFoundError(f"no appraisal PDF under {o}")
    return pdf


def extract_appraisal(root: Path, loan_id: str, *, force: bool = False, reason: str | None = None,
                      ai_config: Any = None, cfg: Config | None = None) -> Path:
    """``avm extract-appraisal``: V-AI-02 and ``--force --reason`` gates, then one provider call.

    * A reviewed extract for the same PDF sha256 -> refused (V-AI-02), even with ``--force``.
    * A reviewed extract for a *different* PDF -> needs ``--force --reason``; the old
      extract is archived under ``origination/_archive/``.
    """
    if force and not (reason and reason.strip()):
        raise ValueError("--force needs --reason")
    pdf = appraisal_pdf(root, loan_id)
    ex_path = _origination(root, loan_id) / "appraisal_extract.json"
    gate = [f for f in extraction_gate(pdf, ex_path, loan_id=loan_id, cfg=cfg) if f.severity is Severity.FAIL]
    if gate:
        raise Refused("; ".join(f"{f.rule_code} {f.message}" for f in gate), tuple(gate))
    sha = file_sha256(pdf)
    if ex_path.exists():
        cur = json.loads(ex_path.read_text())
        if cur.get("status") == ReviewStatus.REVIEWED.value and not force:
            raise Refused(f"{ex_path} is reviewed for a different PDF (sha {str(cur.get('appraisal_sha256'))[:12]}); "
                          "re-extraction needs --force --reason")
    from avm.ai.provider import ExtractionRequest, Page, appraisal_target_schema, build_provider
    from avm.ai.provider import draft_appraisal_extract

    import pdfplumber

    with pdfplumber.open(pdf) as doc:
        pages = tuple(Page(page_no=i, text=p.extract_text() or "") for i, p in enumerate(doc.pages, start=1))
    # nothing is masked (2026-11-20): the page text goes as printed
    req = ExtractionRequest(doc_type="appraisal", target_schema=appraisal_target_schema(), pages=pages, file_sha256=sha,
                            loan_id=loan_id, force_reason=reason if force else None)
    provider = build_provider(ai_config, extract_store=extract_store(root),
                              audit_dir=root / "mappings" / "_audit")
    prop = provider.extract_document(req)
    draft = draft_appraisal_extract(prop, req, appraisal_sha256=sha,
                                    source_file=pdf.relative_to(root).as_posix())
    if ex_path.exists():
        arch = ex_path.parent / "_archive"
        arch.mkdir(exist_ok=True)
        shutil.copy2(ex_path, arch / f"appraisal_extract.{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json")
    write_text(ex_path, json.dumps(draft, indent=2, sort_keys=True) + "\n")
    review = ex_path.with_name("extract_review.md")
    write_text(review, f"# Appraisal extract review: {loan_id}\n\nPDF sha256: {sha}\nAI run: {prop.ai_run_id}\n"
                       f"Not found: {', '.join(prop.not_found) or 'none'}\n\nReviewer sign-off: (pending)\n")
    return ex_path


def approve_extract(root: Path, loan_id: str, approver: str, *, today: date | None = None,
                    mark_store: bool = True) -> Path:
    """``avm extract-approve``: draft -> reviewed. Refused when the result is not a valid C.4 extract.

    ``mark_store=False``: the extract came from a document JSON, not from MetIQ, so MetIQ's stored read of the same
    appraisal (if any) is left as it is (2026-11-22, code review)."""
    if not approver or not approver.strip():
        raise ValueError("--approver is required")
    ex_path = _origination(root, loan_id) / "appraisal_extract.json"
    if not ex_path.exists():
        raise FileNotFoundError(ex_path)
    data = json.loads(ex_path.read_text())
    if data.get("status") == ReviewStatus.REVIEWED.value:
        raise Refused(f"{ex_path} is already reviewed")
    data.update(status=ReviewStatus.REVIEWED.value, reviewed_by=approver.strip(),
                reviewed_at=(today or date.today()).isoformat())
    try:
        ex = AppraisalExtract.model_validate(data)
    except ValueError as e:
        raise Refused(f"extract is not complete enough to approve: {str(e).splitlines()[0]}") from None
    write_text(ex_path, json.dumps(data, indent=2, sort_keys=True) + "\n")
    store = extract_store(root)
    if mark_store and store.get(ex.appraisal_sha256) is not None \
            and store.get(ex.appraisal_sha256).status == "draft":
        store.mark_reviewed(ex.appraisal_sha256, reviewed_by=approver.strip(), reviewed_at=today or date.today(),
                            extract=data)
    return ex_path


# ---------------------------------------------------------------- prepare inputs from uploaded documents


def prepare_loan_inputs(root: Path, batch: str, loan_id: str, *, as_of: date, ai_config: Any = None,
                        provider_factory: Any = None, today: date | None = None, appraisal_date: date | None = None,
                        batch_files: bool = True, only: Any = None, reader: Any = None):
    """``avm prepare-loan`` / ``POST /api/loans/{loan_id}/prepare``: wires the provider, the extract store and the
    automatic approval (``approve_extract(..., "automatic")``, i.e. ``avm extract-approve LOAN --approver automatic``)
    into ``avm.ingest.collateral.prepare_loan``.  The provider is built only if a model read is needed.  ``reader``
    replaces MetIQ's reader (``avm.cli.document_json.GivenReads``: reads from document JSONs, no model)."""
    from avm.ai.provider import build_provider
    from avm.cli.prepare_ai import AiReader
    from avm.ingest.collateral import prepare_loan

    store = extract_store(root)
    if provider_factory is None:
        def provider_factory():
            return build_provider(ai_config, extract_store=store, audit_dir=root / "mappings" / "_audit")
    db = classify_db(root)
    from_json = reader is not None  # a reader given here (document JSONs) is not MetIQ
    reader = reader if reader is not None else AiReader(provider_factory, store, classify_db=db)
    approve = approve_extract if not from_json else functools.partial(approve_extract, mark_store=False)
    result = prepare_loan(root, batch, loan_id, as_of=as_of, ai=reader,
                          approve_extract=approve, today=today, appraisal_date=appraisal_date,
                          batch_files=batch_files, only=only)
    from avm.store import input_versions

    input_versions.clear_active(db, loan_id)  # the inputs now come from documents, not a kept package version (2026-11-27)
    from dataclasses import asdict

    from avm.ingest.collateral import PrepWarning, atomic_write
    from avm.store.history import record_history

    # rent rolls, tenants, statement periods and appraisal figures into the app store (from the stored reads, no AI).
    # Prepare's files are already written: a failure here is a warning, never an error (2026-11-22, code review).
    try:
        result.report["history_recorded"] = record_history(db, loan_id, result.history)
    except Exception as e:  # noqa: BLE001
        result.report.setdefault("warnings", []).append(asdict(PrepWarning(
            "HISTORY-NOT-RECORDED", f"document history not saved to the app store ({type(e).__name__}: {e}); the "
            "prepared inputs are unaffected and the next prepare records it again")))
    atomic_write(root / result.report_path, (json.dumps(result.report, indent=2, default=str) + "\n").encode())
    return result


def _write_report_key(root: Path, report_rel: str, key: str, value: Any) -> dict[str, Any]:
    from avm.ingest.collateral import atomic_write

    path = root / report_rel
    report = json.loads(path.read_text())
    report[key] = value
    atomic_write(path, (json.dumps(report, indent=2, default=str) + "\n").encode())
    return report


def import_loan_package(root: Path, batch: str, raw: bytes | str, **kw: Any):
    """``avm.ingest.package.import_package`` and the loan's history into the app store (the tabs of the loan page read
    it: a package import recorded none before 2026-11-26).  The files are the import; a history failure is a
    HISTORY-NOT-RECORDED warning, never a failed import (as ``prepare_loan_inputs``).  The package module is looked up
    at call time, so a test can replace ``import_package``."""
    import avm.ingest.package as package_mod
    from avm.store.history import record_history

    res = package_mod.import_package(root, batch, raw, **kw)
    path = root / res.report_path
    report = json.loads(path.read_text())
    try:
        report["history_recorded"] = record_history(classify_db(root), res.loan_id, res.history)
    except Exception as e:  # noqa: BLE001
        msg = (f"document history not saved to the app store ({type(e).__name__}: {str(e)[:200]}); the imported inputs "
               "are unaffected: record it with `avm record-package-history`")
        res.warnings.append(f"HISTORY-NOT-RECORDED: {msg}")
        report["warnings"] = [*(report.get("warnings") or []), {"code": "HISTORY-NOT-RECORDED", "message": msg,
                                                                "file": res.report_path}]
    from avm.ingest.collateral import atomic_write

    atomic_write(path, (json.dumps(report, indent=2, default=str) + "\n").encode())
    return res


def record_package_history(root: Path, batch: str, loan_id: str) -> dict[str, int]:
    """Record an earlier package import's history (the batch's ``prepare/{loan}/loan_package.json``, as stored): for
    loans imported before the history was recorded, and for kept loans of a folder batch retry.  Re-running replaces
    the same rows.  Raises when the stored package cannot be read or recorded."""
    from avm.store.history import record_history
    from avm.ingest.package import package_history_of

    raw = (root / "batches" / batch / "prepare" / loan_id / "loan_package.json").read_bytes()
    counts = record_history(classify_db(root), loan_id, package_history_of(raw))
    _write_report_key(root, f"batches/{batch}/prepare/{loan_id}/report.json", "history_recorded", counts)
    return counts


def classify_db(root: Path, db_path: Any = None):
    """The app store that keeps ``doc_classifications`` (``{data_root}/app.sqlite`` or ``AVM_DB_PATH``).  MetIQ
    classifies every document (never code); ``ai.model_by_template.classify_document`` names a smaller model for it,
    else the main model is used; with AI off the provider refuses, and so does prepare."""
    from avm.store.config import db_path as default_db_path
    from avm.store.db import Database

    return Database(default_db_path(db_path, root))


def classify_documents(root: Path, loan_ids: list[str] | None = None, *, ai_config: Any = None,
                       provider_factory: Any = None) -> dict[str, list[dict[str, Any]]]:
    """``avm classify-documents``: classify every uploaded file (``collateral/{loan}/``) not classified yet, all
    loans' files in one request set.  Returns ``{loan_id: [{file, sha256, doc_type, as_of_date, reused}]}``."""
    from avm.ai.provider import build_provider
    from avm.cli.prepare_ai import AiReader
    from avm.ingest.collateral import classify_inputs
    from avm.store import classifications

    db = classify_db(root)
    store = extract_store(root)
    if provider_factory is None:
        def provider_factory():
            return build_provider(ai_config, extract_store=store, audit_dir=root / "mappings" / "_audit")
    cdir = root / "collateral"
    loans = loan_ids or sorted(p.name for p in cdir.iterdir() if p.is_dir() and not p.name.startswith("."))
    per_loan: dict[str, list[dict[str, Any]]] = {}
    items: list[dict[str, Any]] = []
    for loan in loans:
        files = sorted(p for p in (cdir / loan).iterdir() if p.is_file() and not p.name.startswith("."))
        per_loan[loan] = classify_inputs(files)
        items += per_loan[loan]
    from avm.ai.prompts import TEMPLATE_FOR_TASK

    before = {k for k, v in classifications.get_many(db, [f["sha"] for f in items]).items()
              if v["template_id"] == TEMPLATE_FOR_TASK["classify"]}
    got = AiReader(provider_factory, store, classify_db=db).classify_documents(items) or {}
    out: dict[str, list[dict[str, Any]]] = {}
    for loan, fs in per_loan.items():
        out[loan] = [{"file": f["name"], "sha256": f["sha"], "doc_type": (got.get(f["sha"]) or {}).get("doc_type"),
                      "as_of_date": (got.get(f["sha"]) or {}).get("as_of_date"),
                      "property_type": (got.get(f["sha"]) or {}).get("property_type"), "reused": f["sha"] in before}
                     for f in fs]
    return out


__all__ = [
    "classify_documents",
    "import_loan_package",
    "prepare_loan_inputs",
    "record_package_history",
    "Refused",
    "appraisal_pdf",
    "approve_extract",
    "extract_appraisal",
]
