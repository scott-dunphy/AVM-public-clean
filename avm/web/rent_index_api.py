"""Rent growth index routes (docs/MARKET_RENT_PLAN.md 3.4): download the template, upload it, and check a factor.

Not tied to a loan: the same routes serve the batch page and the admin page.  Writes are JSON (the app's write rule)
with the upload as base64.  A dry run (the default) parses and reports and writes nothing.  Saving a vintage needs an
editor and a reason, as every other reference write does.  Parsing is ``avm/ingest/rent_growth_template`` (code, not
MetIQ).
"""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response

from avm.contracts.checks import is_quarter
from avm.ingest.readers import MAX_XLSX_BYTES
from avm.ingest.rent_growth_template import import_upload, template_bytes
from avm.reference import rent_index as ri
from avm.reference.geo import default_geo
from avm.store.assumptions import _check_editor_reason, LibraryEditError

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TEMPLATE_NAME = "rent_growth_template.xlsx"
_BODY_LIMIT = MAX_XLSX_BYTES * 4 // 3 + 4096
_UPLOAD_KEYS = {"vintage", "source", "file_name", "content_base64", "editor", "reason", "dry_run"}


def _label_or_422(vintage: str | None) -> None:
    """A pinned vintage is a quarter label or nothing (2026-11-25 review: a label names a file, so ``../`` and quotes
    are refused here, before any path or header is built from it)."""
    if vintage is not None and not is_quarter(vintage):
        raise HTTPException(422, "vintage must be a quarter label such as 2026Q4")


def _vintage_or_none(root: Path, vintage: str | None) -> ri.RentIndexVintage | None:
    _label_or_422(vintage)
    try:
        return ri.load_vintage(root, vintage)
    except ri.RentIndexError as e:
        raise HTTPException(422, {"errors": list(e.errors)}) from None


def register(app: FastAPI, root: Path) -> None:
    @app.get("/api/rent-index")
    def rent_index_list():
        return {"vintages": [m.to_json() for m in ri.list_vintages(root)], "latest": ri.latest_vintage(root)}

    @app.get("/api/rent-index/template.xlsx")
    def rent_index_template(vintage: str | None = Query(None)):
        """The upload template; with ``vintage``, prefilled with that vintage's rows to edit and re-upload."""
        _label_or_422(vintage)
        rows = ()
        if vintage is not None:
            if ri.load_meta(root, vintage) is None:
                raise HTTPException(404, "unknown vintage")
            rows = _vintage_or_none(root, vintage).rows
        name = f"rent_growth_template{'_' + vintage if vintage else ''}.xlsx"
        return Response(template_bytes(rows, vintage=vintage), media_type=XLSX,
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/rent-index/upload")
    async def rent_index_upload(request: Request):
        """Body: ``{vintage, source, file_name, content_base64, editor, reason, dry_run}``.  ``dry_run`` defaults to
        true.  A file or cell error refuses the upload (422, every message listed); nothing is written."""
        import json

        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > _BODY_LIMIT:
            raise HTTPException(413, "request is too large")
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > _BODY_LIMIT:
                raise HTTPException(413, "request is too large")
            chunks.append(chunk)
        try:
            body = json.loads(b"".join(chunks))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        unknown = set(body) - _UPLOAD_KEYS
        if unknown:
            raise HTTPException(422, f"unknown field(s): {', '.join(sorted(unknown))}")
        try:
            data = base64.b64decode(str(body.get("content_base64") or ""), validate=True)
        except ValueError:
            raise HTTPException(422, "content_base64 is not base64") from None
        if not data:
            raise HTTPException(422, "no file content")
        dry = body.get("dry_run", True) is not False
        editor, reason = str(body.get("editor") or "").strip(), str(body.get("reason") or "").strip()
        if not dry:
            try:
                _check_editor_reason(editor, reason)
            except LibraryEditError as e:
                raise HTTPException(400, f"{e} to save (a reason of at least 3 characters)") from None
        try:
            out = import_upload(root, data, vintage=str(body.get("vintage") or ""),
                                source=str(body.get("source") or ""),
                                file_name=str(body.get("file_name") or "")[:200] or None, geo=default_geo(root),
                                imported_at=datetime.now(UTC), dry_run=dry, editor=editor or None,
                                reason=reason or None)
        except ri.RentIndexError as e:
            raise HTTPException(409 if isinstance(e, ri.RentIndexConflict) else 422,
                                {"errors": list(e.errors)}) from None
        return out

    @app.get("/api/rent-index/factor")
    def rent_index_factor(property_type: str, d0: str, d1: str, cbsa: str | None = None,
                          extension_rate: float | None = None, vintage: str | None = None):
        """The growth factor a batch would use (no write).  ``d0`` = date of value, ``d1`` = analysis start."""
        _label_or_422(vintage)
        try:
            start, end = date.fromisoformat(d0), date.fromisoformat(d1)
        except ValueError:
            raise HTTPException(422, "d0 and d1 must be YYYY-MM-DD") from None
        v = _vintage_or_none(root, vintage)
        try:
            g = ri.growth_factor(v, property_type, cbsa, start, end, extension_rate=extension_rate)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        return {"property_type": g.property_type, "cbsa_code": g.cbsa_code, "d0": g.d0.isoformat(),
                "d1": g.d1.isoformat(), "vintage": g.vintage, "factor": g.factor, "factor_exact": g.factor_exact,
                "source": g.source, "cut": g.cut, "first_quarter": g.first_quarter, "last_quarter": g.last_quarter,
                "series_last_quarter": g.series_last_quarter,
                "series_level": g.level, "series_code": g.geo_code,  # the series actually used (review 2026-11-25)
                "extension_months": g.extension_months,
                "extended_quarters": g.extended_quarters, "skipped_cuts": list(g.skipped_cuts),
                "warnings": list(g.warnings), "hash_payload": g.hash_payload()}  # fmt: skip


__all__ = ["register"]
