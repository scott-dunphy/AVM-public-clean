"""NCREIF series routes: the vintages on file, the Excel export, and a manual upload (check, then save).

The series (``reference/ncreif/ncreif_series.csv``) feeds the index approach.  ``GET`` routes only read.  The upload
is JSON with the file as base64 (the app's write rule); ``dry_run`` defaults to true and writes nothing.  Saving needs
an editor and a reason, replaces only the vintages in the file, keeps the uploaded file under
``reference/ncreif/uploads/`` and clears the series cache.  The work is in ``avm.reference.ncreif_upload``.

Size: a full vintage is about 48,000 rows x 14 columns = 672,000 cells and a few MB, inside the workbook limits every
other upload uses (``MAX_XLSX_BYTES``, ``MAX_XLSX_CELLS``), so no limit is raised here.  The cell cap applies to a
workbook; a ``.csv`` is bounded by the byte cap alone (20 MB, about two full vintages).  Beyond that: one vintage per
file.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from avm.contracts.checks import is_quarter
from avm.ingest.readers import MAX_XLSX_BYTES, MAX_XLSX_CELLS
from avm.reference import ncreif_upload as nu
from avm.reference.ncreif_series_io import read_series
from avm.store.assumptions import LibraryEditError, _check_editor_reason

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_BODY_LIMIT = MAX_XLSX_BYTES * 4 // 3 + 4096
_UPLOAD_KEYS = {"file_name", "content_base64", "vintage", "editor", "reason", "dry_run", "expected_sha256"}


def _refused(e: nu.NcreifUploadError) -> HTTPException:
    return HTTPException(e.status, {"errors": e.errors, "error_count": len(e.errors)})


def register(app: FastAPI, root: Path) -> None:
    @app.get("/api/ncreif/series")
    def ncreif_series_list():
        """Vintages in the stored series: vintage, quarters, row count."""
        return nu.vintages_on_file(root)

    @app.get("/api/ncreif/series.xlsx")
    def ncreif_series_xlsx(vintage: str | None = Query(None)):
        """The stored series as Excel (sheet ``series``); with ``vintage``, that vintage only."""
        if vintage is not None and not is_quarter(vintage):
            raise HTTPException(422, "vintage must be a quarter label such as 2026Q3")
        path = nu.series_path(root)
        if not path.exists():
            raise HTTPException(404, "no NCREIF series on file")
        try:
            rows = read_series(path)
        except ValueError as e:
            raise HTTPException(409, f"the stored series cannot be read: {e}") from None
        if vintage is not None:
            rows = [r for r in rows if r.vintage == vintage]
            if not rows:
                raise HTTPException(404, "unknown vintage")
        name = f"ncreif_series_export_{vintage}.xlsx" if vintage else nu.EXPORT_NAME
        return Response(nu.export_xlsx(rows), media_type=XLSX,
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/ncreif/upload")
    async def ncreif_upload(request: Request):
        """Body ``{file_name, content_base64, vintage, editor, reason, dry_run, expected_sha256}``.

        ``file_name`` ends in ``.xlsx`` (sheet ``series``) or ``.csv``.  ``vintage`` is needed only for a NCREIF
        query-tool export.  ``dry_run`` (default true) returns the per-vintage counts and every row error and saves
        nothing.  A save with any row error is refused (422, every error listed)."""
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > _BODY_LIMIT:
            raise HTTPException(413, "request is too large")
        chunks, size = [], 0
        async for chunk in request.stream():  # also capped when no Content-Length is sent (chunked)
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
        if len(data) > MAX_XLSX_BYTES:
            raise HTTPException(413, f"the file is larger than {MAX_XLSX_BYTES} bytes (MAX_XLSX_BYTES); upload one "
                                     "vintage per file")
        dry = body.get("dry_run", True) is not False
        editor, reason = str(body.get("editor") or "").strip(), str(body.get("reason") or "").strip()
        if not dry:
            try:
                _check_editor_reason(editor, reason)  # the same rule as every other reference write
            except LibraryEditError as e:
                raise HTTPException(400, f"{e} to save (a reason of at least 3 characters)") from None
        name = str(body.get("file_name") or "")[:200]
        vintage = str(body.get("vintage") or "").strip() or None
        try:
            if dry:
                chk = await run_in_threadpool(nu.check_upload, root, data, name, vintage, max_cells=MAX_XLSX_CELLS)
                return chk.report
            return await run_in_threadpool(
                nu.save_upload, root, data, name, vintage, editor=editor, reason=reason, now=datetime.now(UTC),
                max_cells=MAX_XLSX_CELLS, expected_sha256=str(body.get("expected_sha256") or "") or None)
        except nu.NcreifUploadError as e:
            raise _refused(e) from None


__all__ = ["register"]
