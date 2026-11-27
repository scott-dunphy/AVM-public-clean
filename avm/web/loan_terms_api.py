"""Loan terms routes (plan 5.2): template download, batch upload, the override layer and the schedule preview.

The routes read and write the same files the batch loan stage reads (``batches/{label}/loan_terms.xlsx`` and
``batches/{label}/loan_terms/{loan_id}.yaml``).  Nothing here calls MetIQ, and the preview runs the calculator only:
it does not value the loan.  ``register`` is called from ``avm.web.app.create_app``.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import ValidationError

from avm.cli.loan_stage import TEMPLATE_NAME, TERMS_DIR, load_template
from avm.contracts import Frequency, LoanTerms, LoanTermsFile, Provenance, SourceType
from avm.ingest import loan_template as lt
from avm.ingest.loan_terms import Layer, apply_defaults, merge

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PREVIEW_HOLD_YEARS = 10


def _terms_from(fields: Any, loan_id: str, reviewer: str | None, reviewed_on: date | None) -> LoanTerms:
    """``LoanTerms`` from plain form values: each scalar becomes ``Sourced`` with the template's unit for that field and
    an override provenance (``source_type=override``).  Pydantic does the type conversion (dates, enums, numbers)."""
    if not isinstance(fields, dict):
        raise HTTPException(422, "terms must be an object of field name to value")
    unknown = sorted(k for k in fields if k not in lt.LOAN_FIELDS)
    if unknown:
        raise HTTPException(422, f"unknown loan term fields: {', '.join(unknown)}")
    prov = Provenance(source_type=SourceType.OVERRIDE, reviewed_by=reviewer, reviewed_at=reviewed_on,
                      note="entered on the Value a Loan page" if reviewer else "preview: not saved")
    shaped: dict[str, Any] = {"loan_id": loan_id}
    for k, v in fields.items():
        if v is None or v == "":
            continue
        shaped[k] = {"value": v, "unit": lt.field_unit(k), "prov": prov.model_dump(mode="json")}
    try:
        return LoanTerms.model_validate(shaped)
    except ValidationError as e:
        raise HTTPException(422, [{"field": ".".join(str(x) for x in err["loc"]), "message": err["msg"]}
                                  for err in e.errors()]) from None


async def _json_object(request: Request) -> dict:
    """The request body as a JSON object; anything else is a 400, not a server error."""
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be a JSON object")
    return body


async def _upload_bytes(request: Request) -> bytes:
    """The file from a JSON body ``{"content_base64": ...}`` (writes are JSON only, the app's guard): the size is
    checked on the encoded text first, then the decoded bytes."""
    import base64

    body = await request.json()
    text = body.get("content_base64") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text:
        raise HTTPException(400, "content_base64 is required")
    if len(text) > (lt.MAX_XLSX_BYTES * 4) // 3 + 4:
        raise HTTPException(413, f"larger than the {lt.MAX_XLSX_BYTES} byte limit (MAX_XLSX_BYTES)")
    try:
        data = base64.b64decode(text, validate=True)
    except ValueError:
        raise HTTPException(400, "content_base64 is not base64") from None
    if not data:
        raise HTTPException(400, "no file")
    return data


def _batch_dir(root: Path, check_label, label: str) -> Path:
    check_label(label)
    d = root / "batches" / label
    if not d.is_dir():
        raise HTTPException(404, "unknown batch")
    return d


def _loan_terms_dir(root: Path, check_label, label: str, *, create: bool) -> Path:
    check_label(label)
    d = root / "batches" / label
    if create:
        d.mkdir(parents=True, exist_ok=True)
    elif not d.is_dir():
        raise HTTPException(404, "no batch for this loan")
    return d


def _prior_override(path: Path, loan_id: str) -> LoanTerms:
    """The override the page already holds; an unreadable file counts as empty, so the page can repair it
    (review finding 5 leaves such a file; a save must not fail with a 500)."""
    if not path.is_file():
        return LoanTerms(loan_id=loan_id)
    try:
        prior = LoanTermsFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    except (yaml.YAMLError, ValueError, OSError):
        return LoanTerms(loan_id=loan_id)
    return prior.overrides if prior.overrides is not None else LoanTerms(loan_id=loan_id)


def register(app: FastAPI, root: Path, check_label, check_loan, loan_batch) -> None:
    """Loan-scoped routes (the Value a Loan page) resolve the loan's own batch with ``loan_batch``, the same place the
    single-loan run reads its inputs from.  The batch-scoped upload is for the batch page."""
    @app.get("/api/loan-terms/template.xlsx")
    def loan_terms_template():
        return Response(lt.template_bytes(), media_type=XLSX,
                        headers={"Content-Disposition": 'attachment; filename="loan_terms_template.xlsx"'})

    @app.post("/api/batches/{label}/loan-terms/upload")
    async def loan_terms_upload(label: str, request: Request, dry_run: bool = Query(True)):
        """The batch's template: parsed by code (never by MetIQ).  ``dry_run`` (the default) only reports what the file
        holds.  A file-level error (no marker, missing sheet, too large) refuses the write."""
        bdir = _batch_dir(root, check_label, label)
        data = await _upload_bytes(request)
        r = lt.parse_template(data, source_file=TEMPLATE_NAME)
        body: dict[str, Any] = {
            "dry_run": dry_run,
            "loans": sorted(r.loans),
            "file_errors": list(r.file_errors),
            "errors": {k: list(v) for k, v in r.errors.items() if k},
            "written": False,
        }
        if r.file_errors:
            raise HTTPException(422, body)
        if not dry_run:
            (bdir / TEMPLATE_NAME).write_bytes(data)
            body["written"] = True
        return body

    @app.post("/api/loans/{loan_id}/loan-terms/upload")
    async def loan_terms_loan_upload(loan_id: str, request: Request, dry_run: bool = Query(True)):
        """A template for this loan (the Value a Loan page).  The loan's row is stored as its override layer
        (``batches/{its batch}/loan_terms/{loan_id}.yaml``), so the template file of the batch is not replaced.
        ``dry_run`` (the default) only reports what the file holds for this loan."""
        check_loan(loan_id)
        data = await _upload_bytes(request)
        r = lt.parse_template(data, source_file=TEMPLATE_NAME)
        body: dict[str, Any] = {"dry_run": dry_run, "loan_id": loan_id, "in_template": loan_id in r.loans,
                                "file_errors": list(r.file_errors), "errors": list(r.errors.get(loan_id, ())),
                                "written": False}
        if r.file_errors or loan_id not in r.loans or (not dry_run and body["errors"]):
            raise HTTPException(422, body)  # a row with errors is reported on a dry run, never stored
        if not dry_run:
            bdir = _loan_terms_dir(root, check_label, loan_batch(loan_id), create=True)
            out = bdir / TERMS_DIR
            out.mkdir(parents=True, exist_ok=True)
            doc = LoanTermsFile(loan_id=loan_id, as_of=date.today(), overrides=r.loans[loan_id])
            (out / f"{loan_id}.yaml").write_text(
                yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False), encoding="utf-8")
            body["written"] = True
        return body

    @app.get("/api/loans/{loan_id}/loan-terms")
    def loan_terms_get(loan_id: str):
        check_loan(loan_id)
        label = loan_batch(loan_id)
        if not (root / "batches" / label).is_dir():  # a loan with no batch yet: nothing stored, nothing to read
            return {"loan_id": loan_id, "template": None, "template_errors": [], "override": None}
        bdir = _loan_terms_dir(root, check_label, label, create=False)
        tmpl = load_template(bdir)
        p = bdir / TERMS_DIR / f"{loan_id}.yaml"
        override = yaml.safe_load(p.read_text(encoding="utf-8")) if p.is_file() else None
        return {
            "loan_id": loan_id,
            "template": tmpl.loans[loan_id].model_dump(mode="json") if tmpl and loan_id in tmpl.loans else None,
            "template_errors": list(tmpl.errors.get(loan_id, ())) + list(tmpl.file_errors) if tmpl else [],
            "override": override,
        }

    @app.put("/api/loans/{loan_id}/loan-terms")
    async def loan_terms_put(loan_id: str, request: Request):
        """The override layer (plan 2.2): values the reviewer typed on the page, with ``reviewed_by`` and
        ``reviewed_at``.  Written as ``batches/{label}/loan_terms/{loan_id}.yaml``; the next run uses it."""
        check_loan(loan_id)
        body = await _json_object(request)
        reviewer = str(body.get("reviewed_by") or "").strip()
        if not reviewer:
            raise HTTPException(422, "reviewed_by is required")
        at = datetime.now(UTC)
        raw = body.get("terms")
        page = _terms_from(raw, loan_id, reviewer, at.date())
        # merge (review finding 2): the fields sent are set, a field sent as null is cleared, and a field left out keeps
        # the override it had.  A blank string is "not sent", so the page never wipes a value it did not touch.
        sent = {k: v for k, v in (raw or {}).items() if v not in (None, "")}
        cleared = {k for k, v in (raw or {}).items() if v is None}
        try:
            as_of = date.fromisoformat(str(body.get("as_of") or date.today().isoformat()))
        except ValueError as e:
            raise HTTPException(422, "as_of must be an ISO date (YYYY-MM-DD)") from e
        bdir = _loan_terms_dir(root, check_label, loan_batch(loan_id), create=True)
        out = bdir / TERMS_DIR
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{loan_id}.yaml"
        unknown = sorted((set(sent) | cleared) - lt.LOAN_FIELDS)
        if unknown:
            raise HTTPException(422, [{"field": k, "message": "not a loan term"} for k in unknown])
        base_terms = _prior_override(path, loan_id)
        merged = base_terms.model_copy(update={**{k: getattr(page, k) for k in sent}, **{k: None for k in cleared}})
        doc = LoanTermsFile(loan_id=loan_id, as_of=as_of, overrides=merged)
        path.write_text(yaml.safe_dump(doc.model_dump(mode="json", exclude_none=True), sort_keys=False),
                        encoding="utf-8")
        return {"saved": True, "loan_id": loan_id, "reviewed_by": reviewer, "reviewed_at": at.isoformat()}

    @app.post("/api/loans/{loan_id}/loan-schedule/preview")
    async def loan_schedule_preview(loan_id: str, request: Request):
        """The schedule of the terms on the page, computed by the calculator only.  Nothing is saved and no valuation
        runs: the response is the payment, balloon, maturity, the annual debt table and every schedule row."""
        from avm.cli.batch import load_config, load_manifest
        from avm.cli.loan_stage import RateSource, grid_for, input_for
        from avm.engine.loan.run import debt_result

        check_loan(loan_id)
        body = await _json_object(request)
        try:
            as_of = date.fromisoformat(str(body.get("as_of") or date.today().isoformat()))
        except ValueError as e:
            raise HTTPException(422, "as_of must be an ISO date (YYYY-MM-DD)") from e
        # the same merge and defaults as the batch (blank cells take the defaults and V-LN-03 would name them)
        page = _terms_from(body.get("terms"), loan_id, None, None)
        merged, _conflicts = merge(loan_id, [Layer("override", page)])
        cfg = load_config(root)
        terms, _defaults = apply_defaults(merged, as_of, cfg.loan)
        label = loan_batch(loan_id)
        # the curve the batch would use: the loan's batch pin when the batch has a manifest, else the latest snapshot
        pinned = load_manifest(root, label).rate_curve_date if (root / "batches" / label / "manifest.yaml").exists() \
            else None
        rates = RateSource(root, pinned=pinned, max_age_days=cfg.loan.curve_max_age_days)
        inp, curve_facts = input_for(terms, as_of, cfg, rates)
        grid = grid_for(Frequency.ANNUAL, PREVIEW_HOLD_YEARS, 0, as_of)
        debt, missing = debt_result(inp, grid)
        s = debt.schedule
        out: dict[str, Any] = {"loan_id": loan_id, "status": debt.status.value, "missing": list(missing),
                               "flags": [{"rule_code": f.rule_code, "message": f.message} for f in debt.flags],
                               "curve_facts": list(curve_facts),
                               "curve_date": rates.used.get("sofr")}
        if s is None:
            return out
        out.update({
            "payment": s.payment_amount, "balloon": s.balloon, "maturity": s.maturity_date.isoformat(),
            "total_interest": s.total_interest,
            "rows": [{"k": p.k, "due": p.due_date.isoformat(), "days": p.days, "rate": p.rate,
                      "begin": p.begin_balance, "interest": p.interest, "principal": p.principal,
                      "balloon": p.balloon, "payment": p.payment, "end": p.end_balance} for p in s.periods],
            "annual": [{"t": d.t, "debt_service": d.debt_service, "interest": d.interest,
                        "principal": d.principal, "balloon": d.balloon, "end_balance": d.end_balance}
                       for d in (debt.aligned.periods if debt.aligned else ())],
        })
        return out


__all__ = ["register"]
