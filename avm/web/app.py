"""Admin web app (PLAN Addendum item 5): FastAPI JSON API plus plain HTML/JS pages.

* No build step, no CDN, no external fonts: pages and assets are files in
  ``avm/web/static`` served by this app. A Content-Security-Policy of
  ``'self'`` enforces that in the browser.
* No authentication in v1. The server binds to 127.0.0.1 by default
  (``python -m avm.web``). Every request's ``Host`` header must name one of the
  configured hosts (DNS rebinding: a page on another name must not reach the
  app through the browser). Write requests must be JSON (``application/json``)
  and, when the browser sends an ``Origin`` header, it must be this host, so
  another web site cannot post to the local app.
* The assumption library is the only editable data, and an edit writes a new
  version. Batch, run, valuation and flag data are read-only in the list pages.
  The Valuate page starts runs on purpose: ``POST /api/runs/single`` values one
  loan and ``POST /api/runs/batch`` values a batch at a chosen as-of date (the
  same engine path as ``avm value-loan --as-of`` and ``avm run-batch --as-of``).
  The other writes are adding (never replacing) uploaded loan documents, below, and preparing a loan's
  batch inputs from those documents (``POST /api/loans/{loan_id}/prepare``, the same step as
  ``avm prepare-loan``; it never overwrites a hand-edited file).
* The NCREIF series behind the index approach can be downloaded as Excel and replaced by a manual upload from the
  Assumption library page (``avm.web.ncreif_series_api``: ``GET /api/ncreif/series.xlsx``, ``POST /api/ncreif/upload``;
  a check first, then a save that replaces only the vintages in the file and keeps the uploaded file for audit).
* A single-loan run keeps its bridge workbook and JSON under
  ``batches/{batch}/single/{loan_id}/{as_of}_{UTC time}/bridge/`` (outside ``output/``, which belongs to the
  atomic batch run) and returns download links (``/files/{batch}/single/...``).
* Loan documents (appraisal, operating statement, rent roll, ...) for one loan
  can be uploaded from the Valuations page (``POST /api/loans/{loan_id}/documents``,
  JSON with base64 file content, so the JSON-only write guard is unchanged).
  They are saved, create-only, under ``{data_root}/collateral/{loan_id}/`` for
  later extraction; see ``avm.web.loan_documents`` for the allowed types and limits.
* Workbooks and JSON files are streamed through the ``DocumentStore``; the
  app never builds a filesystem path to a document.
"""

from __future__ import annotations

import json
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import yaml
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict

from avm.cli.batch import BatchError, outcome_summary, run_batch, value_one
from avm.contracts.checks import is_loan_id, is_run_folder, is_static_asset
from avm.contracts.files import MAX_BATCH_LABEL_CHARS, is_batch_label
from avm.ingest.readers import load_property_yaml, loans_csv_rows
from avm.store.assumptions import AssumptionRepo, LibraryEditError, StaleVersionError, load_catalog, CATALOG_KEY
from avm.store.config import data_root as default_data_root, db_path, raw_ai_config
from avm.store.db import Database
from avm.store.documents import (DocumentExistsError, DocumentKeyError, DocumentStore, LocalFolder,
                                 WritableFolder, exists, sha256_of)
from avm.web.folder_batch import FolderBatchError, FolderBatchRepo, batch_source
from avm.web.loan_documents import MAX_BODY_BYTES, UploadError, check_files, loan_prefix
from avm.store.registry import FILE_CHANGED_MESSAGE, FILE_MISSING_MESSAGE, VALUATION_SORT_COLUMNS, RegistryRepo

STATIC_DIR = Path(__file__).resolve().parent / "static"
FILE_MISSING_WARNING = FILE_MISSING_MESSAGE
FILE_WARNINGS: dict[str, str | None] = {"ok": None, "changed": FILE_CHANGED_MESSAGE, "missing": FILE_MISSING_WARNING}
"""Warning shown next to a run's file link by ``run_file_status`` state."""
UNPINNED_NOTE = (
    "Files for this run were not recorded when it ran (indexed from the output folder only). "
    "Links open the current files in the batch output folder, which a later run may have replaced."
)
"""Shown for runs with no ``run_files`` record (registered by ``avm.store sync``)."""
_LOAN_FILE_EXT = {"workbook": "xlsx", "valuation_json": "json"}
FOOTER_NOTE = "No authentication in v1: this app is for use on this computer only (bound to 127.0.0.1)."

PAGES = {
    "assumptions": "assumptions.html",
    "batches": "batches.html",
    "run": "run.html",
    "valuations": "valuations.html",
    "flags": "flags.html",
    "valuate": "valuate.html",
    "monitor": "monitor.html",
    "monitor_loan": "monitor_loan.html",
    "rent_index": "rent_index.html",
}
_ASSET_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


class VersionEdit(BaseModel):
    """Body of ``POST /api/assumptions/{cell_id}/versions``."""

    model_config = ConfigDict(extra="forbid")
    editor: str
    reason: str
    expected_version: int | None = None
    low: float | None = None
    base: float | None = None
    high: float | None = None
    unit: str | None = None
    source: str | None = None
    as_of: str | None = None
    source_quality: int | None = None
    notes: str | None = None
    clear: list[str] = []
    """Optional value columns to blank (``low``, ``high``, ``notes``)."""


class NewCell(BaseModel):
    """Body of ``POST /api/assumptions`` (a new library row at version 1)."""

    model_config = ConfigDict(extra="forbid")
    editor: str
    reason: str
    property_type: str | None = None
    subtype: str | None = None
    cbsa_code: str | None = None
    state: str | None = None
    unit_type: str | None = None
    quality: int | None = None
    field: str
    year_index: int | None = None
    low: float | None = None
    base: float
    high: float | None = None
    unit: str
    source: str
    as_of: str
    source_quality: int
    notes: str | None = None


def _market_rent_setting(root: Path, label: str, src: Any, run_toggle: bool | None) -> str:
    """The effective indexed appraisal market rent setting of one loan's run: the run's own, else the batch's, else the
    Config default (shown as ``config default (on|off)``)."""
    from avm.cli.batch import load_config, load_manifest
    from avm.web.assumptions_used import market_rent_label

    if run_toggle is None:
        batch = src.manifest if src is not None else load_manifest(root, label)
        run_toggle = batch.market_rent_from_appraisal
    v = run_toggle
    if v is None:
        return f"config default ({'on' if load_config(root).market_rent.from_appraisal else 'off'})"
    return market_rent_label(v)


@lru_cache(maxsize=None)
def _static_text(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


HostEntry = tuple[str, int | None]
"""A configured Host: lower-case host name (IPv6 without brackets) and port (``None`` = any port)."""


def parse_host(value: str) -> HostEntry | None:
    """``"Host"`` header value or configured entry (``name``, ``name:port``, ``[v6]:port``) -> entry, else ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parts = urlsplit("//" + value.strip())
        name, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not name:
        return None
    return name.lower(), port


def default_allowed_hosts(bind_host: str, port: int) -> list[str]:
    """Loopback names on ``port`` plus the bind address (not a wildcard). Extra names are added by the caller."""
    hosts = [f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"]
    if bind_host not in ("0.0.0.0", "::", ""):
        hosts.append(f"[{bind_host}]:{port}" if ":" in bind_host else f"{bind_host}:{port}")
    return hosts


def _host_allowed(value: str | None, allowed: frozenset[HostEntry]) -> bool:
    entry = parse_host(value or "")
    if entry is None:
        return False
    name, port = entry
    return any(name == a_name and (a_port is None or a_port == port) for a_name, a_port in allowed)


def _file_sha(path: Path) -> str:
    from avm.cli.document_json import file_sha

    return file_sha(path)


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be a JSON object")
    return body


def _parse_as_of(text: object) -> date:
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        raise HTTPException(400, "as_of must be a date, YYYY-MM-DD") from None


def _loan_result(o, rev, as_of: date) -> dict:
    r = o.row
    out = {"as_of": as_of.isoformat(), "assumptions_revision": rev}
    out.update(outcome_summary(o))
    out.update({"value_dcf": r.value_dcf, "value_cap": r.value_cap, "value_indexed": r.value_indexed})
    out["flags"] = [f.model_dump(mode="json", exclude_none=True) for f in o.flags]
    return out


"""Folder name of one single-loan run: ``{as_of}_{UTC timestamp}`` (``_n`` when two runs share a second);
checked by ``avm.contracts.checks.is_run_folder``."""
PREPARE_FILES = {"report.json": "application/json", "prepared_inputs.xlsx":
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def _check_label(label: str) -> str:
    if not is_batch_label(label):
        raise HTTPException(404, "unknown batch")
    return label


def _check_loan(loan_id: str) -> str:
    if not is_loan_id(loan_id):
        raise HTTPException(404, "unknown loan")
    return loan_id


def create_app(
    *,
    data_root: str | os.PathLike[str] | None = None,
    db: Database | None = None,
    documents: DocumentStore | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> FastAPI:
    """Build the app. Opens (and migrates) the database here, not at import time.

    ``allowed_hosts`` lists the ``Host`` values the app answers (``name`` or ``name:port``).
    The default is the loopback names on any port (``localhost``, ``127.0.0.1``, ``[::1]``).
    """
    root = default_data_root(data_root)

    def _basis(res, market_rent: str | None = None):
        """Property type, subtype, CBSA and every assumption the run used (``avm.web.assumptions_used``)."""
        from avm.reference.geo import default_geo
        from avm.web.assumptions_used import valuation_basis

        try:
            geo = default_geo(root)
        except Exception:  # noqa: BLE001  no or bad geo tables: the CBSA name is left blank
            geo = None
        try:
            return valuation_basis(res, geo, market_rent)
        except Exception:  # noqa: BLE001  display only: a finished valuation never fails over its summary
            return None
    if allowed_hosts is None:
        hosts = {parse_host(h) for h in ("localhost", "127.0.0.1", "[::1]")}
    else:
        hosts = {parse_host(h) for h in allowed_hosts}
    if None in hosts or not hosts:
        raise ValueError(f"invalid allowed host in {allowed_hosts!r}")
    allowed = frozenset(hosts)  # type: ignore[arg-type]
    db = db if db is not None else Database(db_path(None, root))
    documents = documents if documents is not None else LocalFolder(root)

    app = FastAPI(title="AVM admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db = db
    app.state.documents = documents
    uploads = WritableFolder(root)
    """Create-only store for loan document uploads (``collateral/{loan_id}/``); nothing else writes files."""
    app.state.uploads = uploads

    def catalog():
        try:
            return load_catalog(documents, CATALOG_KEY)
        except FileNotFoundError:
            return None

    def lib() -> AssumptionRepo:
        return AssumptionRepo(db, catalog())

    reg = RegistryRepo(db)

    # ------------------------------------------------------------ middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not _host_allowed(request.headers.get("host"), allowed):
            return JSONResponse({"detail": "host not allowed"}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return JSONResponse({"detail": "write requests must be application/json"}, status_code=415)
            origin = request.headers.get("origin")
            if origin and origin != "null":
                if urlsplit(origin).netloc != request.headers.get("host", ""):
                    return JSONResponse({"detail": "cross-origin write refused"}, status_code=403)
            elif origin == "null":
                return JSONResponse({"detail": "cross-origin write refused"}, status_code=403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    # ------------------------------------------------------------ pages and assets
    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/monitor", status_code=307)

    def page(name: str) -> HTMLResponse:
        return HTMLResponse(_static_text(PAGES[name]).replace("{{FOOTER}}", FOOTER_NOTE))

    @app.get("/assumptions", response_class=HTMLResponse)
    def assumptions_page():
        return page("assumptions")

    @app.get("/rent-index", response_class=HTMLResponse)
    def rent_index_page():
        return page("rent_index")

    @app.get("/batches", response_class=HTMLResponse)
    def batches_page():
        return page("batches")

    @app.get("/batches/{label}", response_class=HTMLResponse)
    def run_page(label: str):
        _check_label(label)
        return page("run")

    @app.get("/valuations", response_class=HTMLResponse)
    def valuations_page():
        return page("valuations")

    @app.get("/valuate", response_class=HTMLResponse)
    def valuate_page():
        return page("valuate")

    @app.get("/run-batch", include_in_schema=False)
    def run_batch_page():
        return RedirectResponse("/batches", status_code=307)

    @app.get("/flags", response_class=HTMLResponse)
    def flags_page():
        return page("flags")

    @app.get("/static/{name}")
    def asset(name: str):
        ext = Path(name).suffix
        if ext not in _ASSET_TYPES or not is_static_asset(name) or not (STATIC_DIR / name).is_file():
            raise HTTPException(404)
        return Response(_static_text(name), media_type=_ASSET_TYPES[ext])

    # ------------------------------------------------------------ assumption library
    @app.get("/api/assumptions")
    def api_assumptions(property_type: str | None = None, cbsa_code: str | None = None, field: str | None = None,
                        revision: int | None = None):
        repo = lib()
        latest = repo.latest_revision()
        rows = repo.grid(property_type or None, cbsa_code or None, field or None, revision)
        return {"revision": revision if revision is not None else latest, "latest_revision": latest,
                "editable": revision is None or revision == latest, "rows": rows}

    @app.get("/api/assumptions/facets")
    def api_assumption_facets():
        repo = lib()
        cat = repo.catalog
        f = repo.facets()
        f["revisions"] = repo.revisions()
        f["catalog_fields"] = sorted(cat.fields) if cat else f["fields"]
        f["units"] = sorted({e.unit.value for e in cat.fields.values()}) if cat else []
        return f

    @app.get("/api/assumptions/{cell_id}/history")
    def api_history(cell_id: int):
        repo = lib()
        cell = repo.cell(cell_id)
        if cell is None:
            raise HTTPException(404, "unknown library row")
        cell["direction"] = repo.direction(cell["field"])
        return {"cell": cell, "versions": repo.history(cell_id),
                "edits": reg.edits("assumption_cell", cell_id)}

    @app.post("/api/assumptions/{cell_id}/versions", status_code=201)
    def api_edit(cell_id: int, body: VersionEdit):
        if "base" in body.model_fields_set and body.base is None:  # a non-number is sent as null: never dropped
            raise HTTPException(422, "base must be a number")
        values: dict[str, Any] = {
            k: v for k, v in body.model_dump(exclude={"editor", "reason", "expected_version", "clear"}).items()
            if v is not None
        }
        for k in body.clear:
            if k not in ("low", "high", "notes"):
                raise HTTPException(400, f"cannot clear {k}")
            values[k] = None
        try:
            return lib().edit(cell_id, values, editor=body.editor, reason=body.reason,
                              expected_version=body.expected_version)
        except KeyError:
            raise HTTPException(404, "unknown library row") from None
        except StaleVersionError as e:
            raise HTTPException(409, str(e)) from None
        except LibraryEditError as e:
            raise HTTPException(400, str(e)) from None

    @app.post("/api/assumptions", status_code=201)
    def api_new_cell(body: NewCell):
        data = body.model_dump(exclude={"editor", "reason"})
        try:
            return lib().add_cell(data, editor=body.editor, reason=body.reason)
        except LibraryEditError as e:
            raise HTTPException(400, str(e)) from None

    @app.get("/api/edits")
    def api_edits(entity: str | None = None, limit: int = Query(200, ge=1, le=1000)):
        return reg.edits(entity, None, limit)

    # ------------------------------------------------------------ assumption library in Excel
    @app.get("/api/assumptions/template.xlsx")
    def api_assumptions_template(revision: int | None = None):
        """The library as of ``revision`` (default latest) as an Excel template to edit and upload."""
        from avm.store.assumptions_xlsx import template_bytes

        repo = lib()
        if revision is not None and revision not in {r["revision"] for r in repo.revisions()}:
            raise HTTPException(404, "unknown library revision")
        rev = revision if revision is not None else repo.latest_revision()
        name = f"assumption_library_rev{rev if rev is not None else 0}.xlsx"
        return Response(template_bytes(repo, revision), media_type=PREPARE_FILES["prepared_inputs.xlsx"],
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/assumptions/upload")
    async def api_assumptions_upload(request: Request):
        """Upload an edited template. Body ``{editor, reason, file_name, content_base64, dry_run}``. ``dry_run``
        (default true) returns the changes without saving; otherwise one new library revision is written (new
        versions only; earlier values stay in the history) and the workbook is kept for audit."""
        import base64
        import hashlib
        from datetime import UTC, datetime

        from avm.ingest.readers import MAX_XLSX_BYTES
        from avm.store.assumptions import _check_editor_reason
        from avm.store.assumptions_xlsx import diff_rows, edited_rows, parse_upload, read_revision

        # one workbook (base64 in JSON), not the multi-file document limit
        body_limit = MAX_XLSX_BYTES * 4 // 3 + 4096
        declared = request.headers.get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > body_limit:
            raise HTTPException(413, "request is too large")
        chunks, size = [], 0
        async for chunk in request.stream():  # also capped when no Content-Length is sent (chunked)
            size += len(chunk)
            if size > body_limit:
                raise HTTPException(413, "request is too large")
            chunks.append(chunk)
        try:
            body = json.loads(b"".join(chunks))
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(400, "body must be JSON") from None
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        unknown = set(body) - {"editor", "reason", "file_name", "content_base64", "dry_run"}
        if unknown:
            raise HTTPException(422, f"unknown field(s): {', '.join(sorted(unknown))}")
        try:
            data = base64.b64decode(str(body.get("content_base64") or ""), validate=True)
        except ValueError:
            raise HTTPException(422, "content_base64 is not base64") from None
        if not data:
            raise HTTPException(422, "no file content")
        if len(data) > MAX_XLSX_BYTES:
            raise HTTPException(413, f"workbook is larger than {MAX_XLSX_BYTES} bytes (MAX_XLSX_BYTES)")
        dry = body.get("dry_run", True) is not False
        editor, reason = str(body.get("editor") or "").strip(), str(body.get("reason") or "").strip()
        if not dry:
            try:
                _check_editor_reason(editor, reason)  # the same rule as every other library write
            except LibraryEditError as e:
                raise HTTPException(400, f"{e} to save (a reason of at least 3 characters)") from None
        repo = lib()
        try:
            rows = parse_upload(data)
            for r in rows:
                if repo.catalog is not None:
                    repo.validate(r.model_dump())
        except LibraryEditError as e:
            raise HTTPException(400, str(e)) from None
        latest = repo.latest_revision()
        based_on = read_revision(data)
        # only rows edited in the sheet are written: a template from an older revision never puts back newer values
        edited, conflicts, kept = edited_rows(repo, rows, based_on)
        out: dict[str, Any] = diff_rows(repo, edited)
        out["unchanged"] += kept
        out["not_in_upload"] = max(0, out["not_in_upload"] - kept)
        out.update(rows=len(rows), based_on_revision=based_on, latest_revision=latest, conflicts=conflicts,
                   stale=based_on is not None and latest is not None and based_on != latest)
        if dry:
            out["saved"] = False
            return out
        if conflicts:
            raise HTTPException(409, f"{len(conflicts)} row(s) you edited were also changed in the library since "
                                     f"revision {based_on}; download the latest template and make your change again")
        if not out["new"] and not out["changed"]:
            raise HTTPException(400, "nothing to save: every row equals the library")
        sha = hashlib.sha256(data).hexdigest()
        key = f"reference/assumptions/uploads/{datetime.now(UTC):%Y%m%dT%H%M%SZ}_{sha[:12]}.xlsx"
        name = str(body.get("file_name") or "")[:200]
        try:
            res = repo.import_rows(edited, editor=editor, note=f"Excel upload {name}: {reason}".strip(),
                                   source_path=key, source_sha256=sha)
        except LibraryEditError as e:
            raise HTTPException(400, str(e)) from None
        try:  # kept for audit once the revision exists (the revision records this path and sha256)
            uploads.write_new(key, data)
        except DocumentExistsError:
            pass  # the same workbook a second ago: already kept
        out.update(saved=True, revision=res.revision, created=res.created, updated=res.updated,
                   unchanged=res.unchanged + kept, kept_as=key)
        return out

    # ------------------------------------------------------------ loan monitoring (document history over time)
    @app.get("/monitor", response_class=HTMLResponse)
    def monitor_page():
        return page("monitor")

    @app.get("/monitor/{loan_id}", response_class=HTMLResponse)
    def monitor_loan_page(loan_id: str):
        _check_loan(loan_id)
        return page("monitor_loan")

    @app.get("/api/monitor/settings")
    def api_monitor_settings():
        from avm.monitor.metrics import LABELS, THRESHOLDS, WEIGHTS

        return {"metrics": [{"metric": m, "label": LABELS[m], "medium": THRESHOLDS[m][0], "high": THRESHOLDS[m][1],
                             "points_medium": WEIGHTS[m][0], "points_high": WEIGHTS[m][1]} for m in THRESHOLDS]}

    assessments: dict[str, Any] = {"stamp": None, "by_loan": {}}
    val_summary_cache: dict[str, Any] = {"stamp": None, "by_loan": {}}

    def cached_val_map() -> dict[str, dict[str, Any]]:
        """Cache latest valuation summaries across keystrokes; invalidate on run DB or batch file changes."""
        from avm.monitor.detail import latest_valuations_map

        with db.read() as con:
            db_sig = (
                con.execute("SELECT MAX(id), COUNT(*) FROM runs").fetchone(),
                con.execute("SELECT COUNT(*) FROM run_files WHERE kind = 'workbook'").fetchone(),
            )
        docs = documents.list("batches/")
        fs_sig = tuple((d.key, d.size, d.modified) for d in docs
                       if d.key.endswith(".xlsx") or "/single/" in d.key)
        stamp = (db_sig, fs_sig)
        if val_summary_cache["stamp"] != stamp:
            val_summary_cache.update(stamp=stamp, by_loan=latest_valuations_map(db, documents))
        return val_summary_cache["by_loan"]

    def history_stamp() -> tuple:
        """Changes whenever document history is recorded (and each day, for the data-age check)."""
        with db.read() as con:
            row = tuple(con.execute(f"SELECT MAX(recorded_at), COUNT(*) FROM {t}").fetchone()
                        for t in ("statement_periods", "rent_roll_snapshots", "appraisal_facts"))
        return (date.today().isoformat(), row)

    def cached_assessment(loan_id: str, stamp: tuple, *, property_type: str | None = None) -> dict[str, Any]:
        """One loan's assessment, reused until the document history changes (the list is fetched per keystroke)."""
        from avm.monitor.metrics import loan_assessment

        if assessments["stamp"] != stamp:
            assessments.update(stamp=stamp, by_loan={})
        key = (loan_id, property_type or "")
        if key not in assessments["by_loan"]:
            assessments["by_loan"][key] = loan_assessment(db, loan_id, property_type=property_type)
        return assessments["by_loan"][key]

    @app.get("/api/monitor/loans")
    def api_monitor_loans(q: str = "", min_rating: int = Query(0, ge=0, le=10), band: str = "",
                          property_type: str = "", metric: str = ""):
        """Every loan with document history (and every loan in a batch), its rating and flags, highest risk first."""
        from avm.monitor.metrics import history_loan_ids

        names = {d["loan_id"]: d for d in api_loans()["loans"]}
        val_map = cached_val_map()
        ql = q.strip().lower()
        rows = []
        stamp = history_stamp()
        for lid in sorted(set(history_loan_ids(db)) | set(names)):
            info = names.get(lid, {})
            if ql and ql not in lid.lower() and ql not in (info.get("property_name") or "").lower():
                continue  # the search narrows the list before any loan is assessed
            a = cached_assessment(lid, stamp, property_type=info.get("property_type"))
            ptype = info.get("property_type") or a.get("property_type") or ""
            lv = val_map.get(lid) or {}
            rows.append({"loan_id": lid, "property_name": info.get("property_name") or "", "property_type": ptype,
                         "rating": a["rating"], "band": a["band"], "latest": a["latest"],
                         "latest_value": lv.get("value_reconciled"),
                         "latest_value_as_of": lv.get("as_of"),
                         "implied_cap": lv.get("implied_cap"),
                         "workbook_url": lv.get("workbook_url"),
                         "flags": [{k: f[k] for k in ("metric", "label", "severity", "value_text")} for f in a["flags"]],
                         "noi_yoy": next((c["value"] for c in a["checks"] if c["metric"] == "noi_yoy"), None),
                         "occupancy_change": next((c["value"] for c in a["checks"]
                                                   if c["metric"] == "occupancy_change"), None),
                         "rollover_12m": (a["rollover"] or {}).get("share_12m"),
                         "rollover_sf_12m": (a["rollover"] or {}).get("sf_share_12m"),
                         "walt_years": (a["rollover"] or {}).get("walt_years"),
                         "mtm_spread": (a["rollover"] or {}).get("mtm_spread"),
                         "has_history": bool(a["trailing_12"] or a["rent_rolls"] or a["appraisal"])})
        types = sorted({r["property_type"] for r in rows if r["property_type"]})
        if min_rating:
            rows = [r for r in rows if r["rating"] is not None and r["rating"] >= min_rating]
        if band:
            rows = [r for r in rows if r["band"] == band]
        if property_type:
            rows = [r for r in rows if r["property_type"] == property_type]
        if metric:
            rows = [r for r in rows if any(f["metric"] == metric for f in r["flags"])]
        rows.sort(key=lambda r: (r["rating"] is None, -(r["rating"] or 0), r["loan_id"]))
        return {"loans": rows, "property_types": types}

    @app.get("/api/monitor/loans/{loan_id}")
    def api_monitor_loan(loan_id: str):
        from avm.monitor.detail import latest_valuation, loan_summary
        from avm.monitor.metrics import loan_assessment

        _check_loan(loan_id)
        info = next((d for d in api_loans()["loans"] if d["loan_id"] == loan_id), {})
        a = loan_assessment(db, loan_id, property_type=info.get("property_type"))
        a["property_name"] = info.get("property_name") or ""
        a["property_type"] = info.get("property_type") or a.get("property_type") or ""
        a["latest_valuation"] = latest_valuation(db, documents, loan_id)
        a["loan_summary"] = loan_summary(db, loan_id)
        return a

    @app.get("/api/monitor/loans/{loan_id}/statements")
    def api_monitor_statements(loan_id: str):
        """Every operating statement column and line, trailing-12 history by line, ratios, budget vs actual."""
        from avm.monitor.detail import statements

        _check_loan(loan_id)
        info = next((d for d in api_loans()["loans"] if d["loan_id"] == loan_id), {})
        with db.read() as con:
            s = con.execute("SELECT nra_sf, unit_count, property_type FROM rent_roll_snapshots WHERE loan_id = ? "
                            "ORDER BY as_of_date DESC LIMIT 1", (loan_id,)).fetchone()
        ptype = info.get("property_type") or (s[2] if s else None)
        return statements(db, loan_id, size_sf=s[0] if s else None, units=s[1] if s else None, property_type=ptype)

    @app.get("/api/monitor/loans/{loan_id}/rent-rolls")
    def api_monitor_rent_rolls(loan_id: str, from_date: str = "", to_date: str = ""):
        """Every rent roll with its tenants and statistics, and the tenant changes between rolls."""
        from avm.monitor.detail import rent_rolls

        _check_loan(loan_id)
        return rent_rolls(db, loan_id, from_date=from_date or None, to_date=to_date or None)

    @app.get("/api/monitor/loans/{loan_id}/loan")
    def api_monitor_loan(loan_id: str):
        """The loan's terms and forecast schedule per batch (store migration 13)."""
        from avm.monitor.detail import loan as loan_detail

        _check_loan(loan_id)
        return loan_detail(db, loan_id)

    @app.get("/api/monitor/loans/{loan_id}/valuations")
    def api_monitor_valuations(loan_id: str):
        """Every valuation of the collateral (batch runs and single-loan runs) with the implied cap rate."""
        from avm.monitor.detail import valuations
        from avm.reference.geo import default_geo

        _check_loan(loan_id)
        try:
            geo = default_geo(root)  # the CBSA name; without the CBSA table the code alone is shown
        except Exception:  # noqa: BLE001  display only
            geo = None
        return valuations(db, documents, loan_id, geo)

    # ------------------------------------------------------------ loan documents (create-only uploads)
    def loan_docs(prefix: str) -> list[dict[str, Any]]:
        return [{"name": d.key.rsplit("/", 1)[-1], "size": d.size, "sha256": sha256_of(uploads, d.key)}
                for d in uploads.list(prefix) if d.key.count("/") == prefix.count("/") + 1]

    def upload_error(e: UploadError) -> HTTPException:
        return HTTPException(e.status, str(e))

    @app.get("/api/loans/{loan_id}/documents")
    def api_loan_documents(loan_id: str):
        try:
            prefix = loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        return {"loan_id": loan_id, "files": loan_docs(prefix)}

    @app.post("/api/loans/{loan_id}/documents", status_code=201)
    async def api_upload_loan_documents(loan_id: str, request: Request):
        """Save up to 10 files for one loan. Body: ``{"files": [{"name", "content_base64"}]}``.

        Files are never overwritten: if any name is already saved for the loan the whole
        request is refused with 409 and nothing is written.
        """
        try:
            prefix = loan_prefix(loan_id)
            declared = request.headers.get("content-length")
            if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                raise UploadError("request is too large", 413)
            chunks, size = [], 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BODY_BYTES:
                    raise UploadError("request is too large", 413)
                chunks.append(chunk)
            try:
                body = json.loads(b"".join(chunks))
            except (ValueError, UnicodeDecodeError):
                raise UploadError("body must be JSON", 422) from None
            if not isinstance(body, dict) or set(body) != {"files"}:
                raise UploadError('body must be {"files": [...]}', 422)
            files = check_files(body["files"])
        except UploadError as e:
            raise upload_error(e) from None
        existing = {d.key.rsplit("/", 1)[-1].casefold(): d.key.rsplit("/", 1)[-1] for d in uploads.list(prefix)}
        clash = [existing[f.name.casefold()] for f in files if f.name.casefold() in existing]
        if clash:
            raise HTTPException(409, f"already uploaded for this loan (files are never overwritten; "
                                     f"rename and upload again): {', '.join(clash)}")
        saved = []
        for f in files:
            try:
                info = uploads.write_new(f"{prefix}/{f.name}", f.data)
            except DocumentExistsError:
                raise HTTPException(409, f"already uploaded for this loan (files are never overwritten): {f.name}"
                                    + (f"; saved before this: {', '.join(s['name'] for s in saved)}" if saved else "")
                                    ) from None
            except DocumentKeyError:
                raise HTTPException(400, f"file name not allowed: {f.name!r}") from None
            saved.append({"name": f.name, "size": info.size, "sha256": f.sha256})
        return {"loan_id": loan_id, "saved": saved}

    # ------------------------------------------------------------ batches and runs (read-only)
    def bridge_files(label: str) -> set[str]:
        return {d.key.rsplit("/", 1)[-1] for d in documents.list(f"batches/{label}/output/bridge")}

    def links(label: str, loan_id: str, files: set[str]) -> dict[str, Any]:
        """Fallback for runs with no file record: whatever is in the batch output folder now."""
        return {
            "workbook_url": f"/files/{label}/bridge/{loan_id}.xlsx" if f"{loan_id}.xlsx" in files else None,
            "json_url": f"/files/{label}/bridge/{loan_id}.json" if f"{loan_id}.json" in files else None,
            "files_pinned": False,
        }

    def file_status(run_id: int) -> list[dict[str, Any]]:
        """``run_file_status`` with web display fields (short sha, run-scoped URL)."""
        out = []
        for f in reg.run_file_status(run_id, documents):
            f["sha256_short"] = f["sha256"][:12]
            f["current_sha256_short"] = f["current_sha256"][:12] if f["current_sha256"] else None
            ext = _LOAN_FILE_EXT.get(f["kind"])
            f["url"] = (f"/api/runs/{run_id}/files/{f['loan_id']}.{ext}"
                        if ext and f["loan_id"] and f["state"] == "ok" else None)
            out.append(f)
        return out

    def pinned_links(run_id: int, files: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Per loan: workbook/json URL (only when the recorded file is unchanged), path, state and warning."""
        by_loan: dict[str, dict[str, Any]] = {}
        for f in files:
            name = {"workbook": "workbook", "valuation_json": "json"}.get(f["kind"])
            if name is None or not f["loan_id"]:
                continue
            by_loan.setdefault(f["loan_id"], {})[name] = f
        out = {}
        for loan_id, kinds in by_loan.items():
            d: dict[str, Any] = {"files_pinned": True}
            for name in ("workbook", "json"):
                f = kinds.get(name)
                d[f"{name}_url"] = f["url"] if f else None
                d[f"{name}_path"] = f["path"] if f else None
                d[f"{name}_sha256"] = f["sha256"] if f else None
                d[f"{name}_state"] = f["state"] if f else None
                d[f"{name}_warning"] = f["message"] if f else None
            out[loan_id] = d
        return out

    _NO_PINNED_FILES = {"workbook_url": None, "json_url": None, "files_pinned": True}

    def loan_links(run: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Add file links to loan rows; returns the run's file section for the response."""
        files = file_status(run["id"]) if reg.run_files(run["id"]) else []
        if files:
            pinned = pinned_links(run["id"], files)
            for row in rows:
                row.update(pinned.get(row["loan_id"], _NO_PINNED_FILES))
        else:
            current = bridge_files(run["batch_label"])
            for row in rows:
                row.update(links(run["batch_label"], row["loan_id"], current))
        return {"files_pinned": bool(files), "files_note": None if files else UNPINNED_NOTE, "files": files}

    def get_run(run_id: int) -> dict[str, Any]:
        run = reg.run(run_id)
        if run is None:
            raise HTTPException(404, "unknown run")
        return run

    @app.get("/api/batches/{label}/loans")
    def api_batch_loans(label: str):
        """Loans in a batch's loans.csv (for the single-loan page). Read-only."""
        _check_label(label)
        src = folder_source(label)
        if src is not None:  # a folder batch: its prepared properties
            return {"batch": label, "loans": [{"loan_id": r.loan_id, "property_name": r.property_name,
                                               "property_type": r.property_type.value} for r in src.loans]}
        path = root / "batches" / label / "loans.csv"
        if not path.is_file():
            raise HTTPException(404, "unknown batch")
        rows = [{"loan_id": r["loan_id"], "property_name": r["property_name"], "property_type": r["property_type"]}
                for r in loans_csv_rows(path) if r.get("loan_id")]
        return {"batch": label, "loans": rows}

    # ------------------------------------------------------------ folder batches (settings in the app, no manifest)
    folder_jobs: dict[str, Any] = {}
    app.state.folder_jobs = folder_jobs

    def folder_error(e: FolderBatchError) -> HTTPException:
        return HTTPException(e.status, str(e))

    def folder_source(label: str):
        """A folder batch's settings and prepared properties (``None`` for a file batch); a property file that cannot
        be read is a 422 naming it, never a 500 (and never dropped: a full run would delete its earlier valuation)."""
        try:
            return batch_source(db, root, label)
        except FolderBatchError as e:
            raise folder_error(e) from None

    def retry_flag(body: dict, allowed: set[str]) -> bool:
        """``retry_failed`` of a scan or run body: continue the last run, only the properties it did not value."""
        unknown = set(body) - allowed - {"retry_failed"}
        if unknown or not isinstance(body.get("retry_failed", False), bool):
            raise HTTPException(422, f"unknown field(s): {', '.join(sorted(unknown))}" if unknown
                                else "retry_failed must be true or false")
        return bool(body.get("retry_failed"))

    def scanned_for(scan_fn, label: str, retry: bool) -> dict[str, Any]:
        """A scan (``scan`` or ``scan_json``); for a retry, without the properties the last run valued."""
        from avm.web.folder_batch import restrict, retry_plan

        scanned = scan_fn(db, root, label)
        if not retry:
            return scanned
        out = restrict(scanned, retry_plan(db, root, label))
        if not out["properties"]:
            raise FolderBatchError("the last run valued every property; nothing to retry", 409)
        return out

    @app.get("/api/folder-batches")
    def api_folder_batches():
        """Every folder batch with its settings and properties, plus the defaults for a new one."""
        from avm.ingest.collateral import NCREIF_VINTAGE

        repo = FolderBatchRepo(db)
        out = []
        for b in repo.all():
            job = folder_jobs.get(b["label"])
            # the two appraisal toggles are stored as INTEGER 1/0/NULL; sent as true/false/null (the JS's isSet)
            flags = {k: None if b.get(k) is None else bool(b[k])
                     for k in ("market_rent_from_appraisal", "leasing_terms_from_appraisal")}
            out.append({**b, **flags, "properties": repo.properties(b["label"]),
                        "job_state": job.state if job else None})
        return {"batches": out, "defaults": {"frequency": "annual", "hold_years": 10, "discount_timing": "end",
                                             "ncreif_vintage": NCREIF_VINTAGE, "recovery_mode": "modeled"},
                "choices": {"frequency": ["annual", "quarterly"], "discount_timing": ["end", "mid"],
                            "recovery_mode": ["modeled", "t12_ratio"]}}

    @app.post("/api/folder-batches/{label}")
    async def api_folder_batch_save(label: str, request: Request):
        """Create or change a folder batch. Body: ``{folder, as_of, frequency, hold_years, discount_timing,
        ncreif_vintage, recovery_mode?}`` (``recovery_mode``: ``modeled`` (default) or ``t12_ratio``). The settings are kept in the app (no manifest.yaml); each run records the ones it used."""
        from avm.web.folder_batch import SETTING_FIELDS, check_settings

        _check_label(label)
        if (root / "batches" / label / "manifest.yaml").is_file() or (root / "batches" / label / "loans.csv").is_file():
            raise HTTPException(409, f"batch {label} already exists as a file batch; choose another name")
        body = await _json_body(request)
        # optional: recovery_mode (default modeled); market_rent_from_appraisal, leasing_terms_from_appraisal,
        # mla_mode (by_suite | average) (null: the Config default)
        unknown = set(body) - set(SETTING_FIELDS) - {"recovery_mode", "market_rent_from_appraisal",
                                                    "leasing_terms_from_appraisal", "mla_mode"}
        if unknown:
            raise HTTPException(422, f"unknown field(s): {', '.join(sorted(unknown))}")
        job = folder_jobs.get(label)
        if job is not None and job.state == "running":
            raise HTTPException(409, "this batch is running; wait for it to finish")
        try:
            saved = FolderBatchRepo(db).save(label, check_settings(label, body))
        except FolderBatchError as e:
            raise folder_error(e) from None
        return saved

    @app.post("/api/folder-batches/{label}/scan")
    async def api_folder_batch_scan(label: str, request: Request):
        """What a run would do (free, no AI): each property's documents, which are new, and how many MetIQ has not
        read before (the paid reads a run would make).  Body ``{retry_failed: true}``: only the properties the last
        run did not value (what a retry would prepare)."""
        from starlette.concurrency import run_in_threadpool

        from avm.web.folder_batch import scan

        _check_label(label)
        retry = retry_flag(await _json_body(request) if await request.body() else {}, set())
        try:
            return await run_in_threadpool(scanned_for, scan, label, retry)
        except FolderBatchError as e:
            raise folder_error(e) from None

    @app.post("/api/folder-batches/{label}/run", status_code=202)
    async def api_folder_batch_run(label: str, request: Request):
        """Start a run: copy new documents, prepare each property (MetIQ reads), value. Body ``{approve_reads}``:
        the sha256 of each document MetIQ may read that it has not read before (``to_read_sha256`` from the scan the
        person saw); a run that would read any other document is refused (409), so nothing paid happens without the
        person's approval. Follow it with ``GET .../job``."""
        import threading
        from datetime import UTC, datetime

        from starlette.concurrency import run_in_threadpool

        from avm.cli.offline import prepare_loan_inputs
        from avm.web.folder_batch import Job, run, scan

        _check_label(label)
        body = await _json_body(request)
        approved = body.get("approve_sha256", [])
        if set(body) - {"approve_sha256", "retry_failed"} or not isinstance(approved, list) or not all(
                isinstance(x, str) for x in approved):
            raise HTTPException(422, "body must be {approve_sha256: [sha256, ...], retry_failed: false}")
        retry = retry_flag(body, {"approve_sha256"})
        job = folder_jobs.get(label)
        if job is not None and job.state == "running":
            raise HTTPException(409, "this batch is already running")
        # claimed before the first await, so a second request (double click, another tab) sees it running
        job = Job(label, started_at=datetime.now(UTC).isoformat(timespec="seconds"), step="scanning the folder")
        folder_jobs[label] = job
        try:
            scanned = await run_in_threadpool(scanned_for, scan, label, retry)
        except FolderBatchError as e:
            del folder_jobs[label]
            raise folder_error(e) from None
        except BaseException:  # never leave the batch claimed as running
            del folder_jobs[label]
            raise
        unapproved = set(scanned["to_read_sha256"]) - set(approved)
        if unapproved:
            del folder_jobs[label]
            raise HTTPException(409, f"MetIQ would read {len(unapproved)} document(s) not approved (the folder may "
                                     "have changed since the scan). Scan again and approve the reads")
        factory = getattr(app.state, "prepare_provider_factory", None)
        needs_read = {p["loan_id"] for p in scanned["properties"] if p["to_read"]}
        in_folder = {p["loan_id"]: [f["saved_as"] for f in p["files"] if "saved_as" in f] for p in scanned["properties"]}

        def refuse():  # a property with nothing to read: any model call is refused, so it can never pay unapproved
            raise FolderBatchError("MetIQ would need to read a document the scan counted as read before; scan again "
                                   "and approve the reads", 409)

        def prepare(loan_id: str, as_of: date):
            return prepare_loan_inputs(root, label, loan_id, as_of=as_of, ai_config=raw_ai_config(root),
                                       provider_factory=factory if loan_id in needs_read else refuse,
                                       batch_files=False, only=in_folder[loan_id])

        rev_holder: dict[str, Any] = {}

        def value(lbl: str, as_of: date, src: Any):
            rep = run_batch(root, lbl, db=db, as_of=as_of, source=src)
            rev_holder["rev"] = rep.library_revision
            return rep

        def loan_result(o: Any) -> dict[str, Any]:
            out = _loan_result(o, rev_holder.get("rev"), FolderBatchRepo(db).settings(label).as_of)
            files = bridge_files(label)
            out.update(links(label, o.loan_id, files))
            return out

        job.thread = threading.Thread(target=run, name=f"folder-batch-{label}", daemon=True, kwargs=dict(
            job=job, db=db, root=root, scanned=scanned, write_new=uploads.write_new, prepare=prepare, value=value,
            loan_result=loan_result))
        job.thread.start()
        return job.view()

    @app.post("/api/folder-batches/{label}/scan-json")
    async def api_folder_batch_scan_json(label: str, request: Request):
        """Each property subfolder's JSON files made with the Claude skill ``avm-loan-package``: document JSONs (one
        per document, used in place of MetIQ's read of it) or a loan package, checked and matched to the subfolder's
        documents by sha256.  No document is read; no AI.  Body ``{retry_failed: true}`` as for ``scan``."""
        from starlette.concurrency import run_in_threadpool

        from avm.web.folder_batch import scan_json

        _check_label(label)
        retry = retry_flag(await _json_body(request) if await request.body() else {}, set())
        try:
            return await run_in_threadpool(scanned_for, scan_json, label, retry)
        except FolderBatchError as e:
            raise folder_error(e) from None

    @app.post("/api/folder-batches/{label}/run-json", status_code=202)
    async def api_folder_batch_run_json(label: str, request: Request):
        """Run a folder batch from its JSON files instead of MetIQ: per property, the documents are prepared with each
        read taken from its document JSON, or the loan package is imported; then the batch is valued.  MetIQ is off
        for the whole run: any model call is refused.  Body ``{}``, or ``{retry_failed: true}`` to continue the last
        run with only the properties it did not value.  Follow it with ``GET .../job``."""
        import threading
        from datetime import UTC, datetime

        from starlette.concurrency import run_in_threadpool

        from avm.ai.guard import no_model_calls_on_this_thread
        from avm.cli.offline import approve_extract, import_loan_package, prepare_loan_inputs
        from avm.cli.document_json import GivenReads, load_reads
        from avm.web.folder_batch import Job, run_json, scan_json

        _check_label(label)
        retry = retry_flag(await _json_body(request), set())
        job = folder_jobs.get(label)
        if job is not None and job.state == "running":
            raise HTTPException(409, "this batch is already running")
        job = Job(label, started_at=datetime.now(UTC).isoformat(timespec="seconds"), step="scanning for JSON files",
                  mode="json")
        folder_jobs[label] = job
        try:
            scanned = await run_in_threadpool(scanned_for, scan_json, label, retry)
        except FolderBatchError as e:
            del folder_jobs[label]
            raise folder_error(e) from None
        except BaseException:  # never leave the batch claimed as running
            del folder_jobs[label]
            raise
        if not scanned["ready"]:
            del folder_jobs[label]
            raise HTTPException(409, "no subfolder has usable JSON files; see the scan")

        def prepare_given(loan_id: str, as_of: date, names: list[str]):
            return prepare_loan_inputs(root, label, loan_id, as_of=as_of, batch_files=False, only=names,
                                       reader=GivenReads(load_reads(root, loan_id)))

        def import_one(loan_id: str, raw: bytes, found: dict[str, Any]):
            return import_loan_package(root, label, raw, approve_extract=approve_extract, batch_files=False,
                                       source_file=found)

        rev_holder: dict[str, Any] = {}

        def value(lbl: str, as_of: date, src: Any):
            rep = run_batch(root, lbl, db=db, as_of=as_of, source=src)
            rev_holder["rev"] = rep.library_revision
            return rep

        def loan_result(o: Any) -> dict[str, Any]:
            out = _loan_result(o, rev_holder.get("rev"), FolderBatchRepo(db).settings(label).as_of)
            out.update(links(label, o.loan_id, bridge_files(label)))
            return out

        def work() -> None:
            # MetIQ off for this run's thread only: other users' MetIQ work in this process goes on
            with no_model_calls_on_this_thread():
                run_json(job, db=db, root=root, scanned=scanned, write_new=uploads.write_new,
                         prepare_given=prepare_given, import_one=import_one, value=value, loan_result=loan_result)

        job.thread = threading.Thread(target=work, name=f"folder-batch-json-{label}", daemon=True)
        job.thread.start()
        return job.view()

    @app.get("/api/folder-batches/{label}/job")
    def api_folder_batch_job(label: str):
        """Progress of the latest run: the one going in this app session, else the last finished run kept on disk
        (404 when the batch never ran)."""
        from avm.web.folder_batch import load_last_run

        _check_label(label)
        job = folder_jobs.get(label)
        if job is not None:
            return job.view()
        last = load_last_run(root, label)
        if last is None:
            raise HTTPException(404, "this batch has not run yet")
        return last

    def batches_with_loan(loan_id: str) -> list[str]:
        """Batches whose loans.csv lists the loan, most recently changed first."""
        import csv

        hits = []
        for path in (root / "batches").glob("*/loans.csv"):
            try:
                if any(r.get("loan_id") == loan_id for r in loans_csv_rows(path)):
                    hits.append((path.stat().st_mtime, path.parent.name))
            except (OSError, UnicodeDecodeError, csv.Error):
                continue
        for fp in FolderBatchRepo(db).all_properties():  # folder batches: prepared properties (no loans.csv)
            rep = root / "batches" / fp["label"] / "prepare" / loan_id / "report.json"
            if fp["loan_id"] == loan_id and rep.is_file():
                hits.append((rep.stat().st_mtime, fp["label"]))
        return [label for _, label in sorted(hits, reverse=True)]

    def loan_batch(loan_id: str) -> str:
        """Where a single loan's inputs live: the loan's own batch ``loan_{id}`` when it exists, else the batch
        that already lists it (most recently changed), else a new ``loan_{id}``.  The user never picks one."""
        own = f"loan_{loan_id}"
        found = batches_with_loan(loan_id)
        if own in found or not found:
            return own
        return found[0]

    @app.get("/api/loans")
    def api_loans():
        """Every loan in any batch (for the loan picker): id, property name, the batch its inputs live in."""
        import csv

        seen: dict[str, dict[str, Any]] = {}
        for path in sorted((root / "batches").glob("*/loans.csv")):
            try:
                for r in loans_csv_rows(path):
                    lid = r.get("loan_id") or ""
                    if is_loan_id(lid) and lid not in seen:
                        seen[lid] = {"loan_id": lid, "property_name": r.get("property_name") or "",
                                     "property_type": r.get("property_type") or ""}
            except (OSError, UnicodeDecodeError, csv.Error):
                continue
        for fp in FolderBatchRepo(db).all_properties():
            lid = fp["loan_id"]
            if lid in seen:
                continue
            name, ptype = fp["folder_name"], ""
            try:
                py = load_property_yaml(root / "properties" / lid / "property.yaml")
                name, ptype = py.property_name or name, py.property_type.value
            except Exception:  # noqa: BLE001 - not prepared yet: the folder name
                pass
            seen[lid] = {"loan_id": lid, "property_name": name, "property_type": ptype}
        for lid, d in seen.items():
            d["batch"] = loan_batch(lid)
        return {"loans": sorted(seen.values(), key=lambda d: d["loan_id"])}

    @app.get("/api/loans/{loan_id}")
    def api_loan(loan_id: str):
        """One loan: the batch its inputs live in (or will), whether it has inputs yet, and its documents."""
        try:
            prefix = loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        label = loan_batch(loan_id)
        return {"loan_id": loan_id, "batch": label, "has_inputs": label in batches_with_loan(loan_id),
                "files": loan_docs(prefix)}

    def single_run_dir(label: str, loan_id: str, as_of: date) -> tuple[str, Path]:
        """New run folder ``batches/{label}/single/{loan_id}/{as_of}_{UTC}`` from validated parts only."""
        from datetime import UTC, datetime

        base = f"{as_of.isoformat()}_{datetime.now(UTC):%Y%m%dT%H%M%SZ}"
        parent = root / "batches" / label / "single" / loan_id
        for n in range(0, 1000):
            name = base if n == 0 else f"{base}_{n}"
            if not (parent / name).exists():
                return name, parent / name
        raise HTTPException(409, "too many runs this second")

    @app.post("/api/runs/single", status_code=201)
    async def api_run_single(request: Request):
        """Value one loan at a chosen as-of date. Body: ``{"loan_id", "as_of": "YYYY-MM-DD", "batch"?}``
        (no batch: the loan's own, see ``loan_batch``).

        Runs the same engine path as ``avm value-loan --as-of --out``: the bridge workbook and JSON are kept in
        ``batches/{batch}/single/{loan_id}/{as_of}_{UTC}/bridge/`` (never in output/) and linked in the response.
        """
        from starlette.concurrency import run_in_threadpool

        body = await _json_body(request)
        loan_id = str(body.get("loan_id", ""))
        if not is_loan_id(loan_id):
            raise HTTPException(400, "loan_id is not valid")
        label = _check_label(str(body["batch"])) if body.get("batch") else loan_batch(loan_id)
        as_of = _parse_as_of(body.get("as_of"))
        mr_toggle = body.get("market_rent_from_appraisal")  # the Value a Loan page's On/Off; absent = the batch's
        if mr_toggle is not None and not isinstance(mr_toggle, bool):
            raise HTTPException(400, "market_rent_from_appraisal must be true or false")
        label_text = body.get("label")  # optional name of this run (2026-11-27): kept as written, never parsed
        if label_text is not None and (not isinstance(label_text, str) or len(label_text) > 80):
            raise HTTPException(400, "label must be text of 80 characters or fewer")
        lt_toggle = body.get("leasing_terms_from_appraisal")  # null / absent = the batch's (or the Config default)
        if lt_toggle is not None and not isinstance(lt_toggle, bool):
            raise HTTPException(400, "leasing_terms_from_appraisal must be true or false")
        mla_mode = body.get("mla_mode")  # null / absent = the batch's (or the Config default)
        if mla_mode is not None and mla_mode not in ("by_suite", "average"):
            raise HTTPException(400, "mla_mode must be by_suite or average")
        cap_src = body.get("cap_noi_source")  # null / absent = the batch's (or the Config default)
        if cap_src is not None and cap_src not in ("osar", "operating_statement"):
            raise HTTPException(400, "cap_noi_source must be osar or operating_statement")
        src = folder_source(label)
        if src is None and not (root / "batches" / label / "loans.csv").is_file() or \
                src is not None and loan_id not in {r.loan_id for r in src.loans}:
            raise HTTPException(404, "this loan has no inputs yet: upload its documents and prepare them first")
        run_name, out_dir = single_run_dir(label, loan_id, as_of)
        try:
            o, rev = await run_in_threadpool(value_one, root, label, loan_id, db=db, as_of=as_of, out_dir=out_dir,
                                             source=src, market_rent_from_appraisal=mr_toggle,
                                             leasing_terms_from_appraisal=lt_toggle, mla_mode=mla_mode,
                                             cap_noi_source=cap_src)
        except BatchError as e:
            raise HTTPException(422, str(e)) from None
        out = _loan_result(o, rev, as_of)
        out["basis"] = _basis(o.result, _market_rent_setting(root, label, src, mr_toggle))
        # the run's own record (2026-11-27): the label, the input version it valued and the settings asked for
        from avm.store import input_versions

        act = input_versions.active_version(db, loan_id)
        meta = getattr(o.result, "meta", None)
        run_meta = {
            "label": (label_text or "").strip() or None,
            "as_of": as_of.isoformat(),
            "input_version": None if act is None else {"seq": act["seq"], "package_sha256": act["package_sha256"],
                                                       "created_at": act["created_at"]},
            "settings": {"market_rent_from_appraisal": mr_toggle, "leasing_terms_from_appraisal": lt_toggle,
                         "mla_mode": mla_mode, "cap_noi_source": cap_src},
            "input_hash": getattr(meta, "input_hash", None),
        }
        from avm.ingest.collateral import atomic_write

        atomic_write(out_dir / "run.json", (json.dumps(run_meta, indent=2) + "\n").encode())
        files = {}
        for ext, key in (("xlsx", "workbook_url"), ("json", "json_url")):
            doc = f"batches/{label}/single/{loan_id}/{run_name}/bridge/{loan_id}.{ext}"
            files[key] = f"/files/{label}/single/{loan_id}/{run_name}/{loan_id}.{ext}" if exists(documents, doc) else None
        out.update(files)
        out["output_folder"] = f"batches/{label}/single/{loan_id}/{run_name}"
        return out

    @app.post("/api/loans/{loan_id}/prepare", status_code=201)
    async def api_prepare_loan(loan_id: str, request: Request):
        """Prepare one loan's inputs from its uploaded documents. Body: ``{"as_of"}`` (optional ``"appraisal_date"``,
        used only when the appraisal states no valuation date; optional ``"batch"``, else the loan's own batch,
        see ``loan_batch``; optional ``"reads": "json"`` to take every read from the loan's document JSONs instead
        of MetIQ, with MetIQ off: only the documents that have a JSON are used).

        Same step as ``avm prepare-loan``: writes the rent roll, operations, loans.csv row (and the manifest of a
        new batch), property.yaml when absent and the appraisal extract, approved automatically
        (``reviewed_by: automatic``). Figures that do not tie come back as warnings; a hand-edited file is never
        overwritten (409).
        """
        from starlette.concurrency import run_in_threadpool

        from avm.ai.provider import AiError, ProposalRejected
        from avm.cli.offline import prepare_loan_inputs
        from avm.ingest.collateral import PrepareError, PrepareRefused

        try:
            loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        body = await _json_body(request)
        if set(body) - {"batch", "as_of", "appraisal_date", "reads"}:
            raise HTTPException(400, "body must be {as_of, appraisal_date?, batch?, reads?}")
        if body.get("reads", "metiq") not in ("metiq", "json"):
            raise HTTPException(400, 'reads must be "metiq" or "json"')
        label = str(body["batch"]) if body.get("batch") else loan_batch(loan_id)
        if not is_batch_label(label):
            raise HTTPException(400, f"batch name: letters, digits, dash and underscore only, starting with a letter or "
                                     f"digit (at most {MAX_BATCH_LABEL_CHARS})")
        if FolderBatchRepo(db).get(label) is not None:  # its documents, as-of date and read approval live there
            raise HTTPException(409, f"{loan_id} is in folder batch {label}: run that batch on the Batches page (it reads "
                                     "the documents in the folder now, at the batch's date, with your approval)")
        as_of = _parse_as_of(body.get("as_of"))
        appraisal_date = _parse_as_of(body["appraisal_date"]) if body.get("appraisal_date") else None
        kw: dict[str, Any] = {}
        if body.get("reads") == "json":
            from avm.cli.document_json import GivenReads, load_reads

            def given_docs():  # hashing the documents: off the event loop
                reads = load_reads(root, loan_id)
                cdir = root / "collateral" / loan_id
                return reads, (sorted(p.name for p in cdir.iterdir() if p.is_file() and _file_sha(p) in reads)
                               if cdir.is_dir() else [])

            reads, names = await run_in_threadpool(given_docs)
            if not names:
                raise HTTPException(409, "no uploaded document has a document JSON; upload the documents and their JSONs")
            kw = {"reader": GivenReads(reads), "only": names}

        def work():
            if not kw:
                return prepare_loan_inputs(root, label, loan_id, as_of=as_of, ai_config=raw_ai_config(root),
                                           appraisal_date=appraisal_date,
                                           provider_factory=getattr(app.state, "prepare_provider_factory", None))
            from avm.ai.guard import no_model_calls_on_this_thread

            with no_model_calls_on_this_thread():  # MetIQ off for this prepare only: every read from a document JSON
                return prepare_loan_inputs(root, label, loan_id, as_of=as_of, appraisal_date=appraisal_date, **kw)

        try:
            res = await run_in_threadpool(work)
        except PrepareRefused as e:
            raise HTTPException(409, str(e)) from None
        except PrepareError as e:
            raise HTTPException(400, str(e)) from None
        except ProposalRejected as e:
            raise HTTPException(422, f"model output rejected (schema): {e}") from None
        except AiError as e:
            if "authentication" in str(e).lower() or "api_key" in str(e).lower():
                raise HTTPException(502, "The document-reading step needs the Anthropic API key, and this app was started "
                                         "without it. Restart it with the key loaded: set -a && . ./.env && set +a && "
                                         ".venv/bin/python -m avm.web"
                                    ) from None
            raise HTTPException(502, f"AI step failed: {type(e).__name__}: {e}") from None
        rep = res.report
        base = f"/files/{label}/prepare/{loan_id}"
        return {"loan_id": loan_id, "batch": label, "as_of": as_of.isoformat(), "written": rep["written"],
                "warnings": rep["warnings"], "placeholders": rep["placeholders"], "notes": rep["notes"],
                "mappings": rep["mappings"], "read": rep["read"], "statement_period": rep["statement_period"],
                "appraisal_approval": rep["appraisal_approval"], "checks": rep["checks"],
                "report_url": f"{base}/report.json", "workbook_url": f"{base}/prepared_inputs.xlsx"}

    @app.get("/api/loans/{loan_id}/document-json")
    def api_document_jsons(loan_id: str):
        """The document JSONs kept for a loan, each matched to its uploaded document by sha256."""
        from avm.cli.document_json import load_reads

        try:
            loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        cdir = root / "collateral" / loan_id
        docs = {_file_sha(p): p.name for p in cdir.iterdir() if p.is_file()} if cdir.is_dir() else {}
        return {"loan_id": loan_id, "reads": [
            {"kind": dr.kind, "source_file": dr.source.file_name, "source_sha256": dr.source.sha256,
             "as_of_date": dr.as_of_date.isoformat() if dr.as_of_date else None, "kept_as": rel,
             "document": docs.get(sha)} for sha, (dr, rel) in sorted(load_reads(root, loan_id).items(),
                                                                     key=lambda kv: kv[1][0].source.file_name)]}

    @app.post("/api/loans/{loan_id}/document-json", status_code=201)
    async def api_upload_document_json(loan_id: str, request: Request):
        """Keep a document JSON (``avm.document_read.v1``, made with the Claude skill ``avm-loan-package``): one
        document's read, used in place of MetIQ's read of it when the loan is prepared with ``"reads": "json"``.
        Body: the JSON itself.  Its document must already be uploaded (matched by sha256), so the read always has its
        source beside it.  A newer JSON for the same document replaces the earlier one."""
        from avm.cli.document_json import MAX_DOCUMENT_READ_BYTES, DocumentReadError, parse_document_read, save_read

        try:
            loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_DOCUMENT_READ_BYTES:
                raise HTTPException(413, f"document JSON is larger than {MAX_DOCUMENT_READ_BYTES:,} bytes")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            dr = parse_document_read(raw)
        except DocumentReadError as e:
            raise HTTPException(422, str(e)) from None
        from starlette.concurrency import run_in_threadpool

        def keep():  # hashing the documents: off the event loop
            cdir = root / "collateral" / loan_id
            doc = next((p.name for p in sorted(cdir.iterdir()) if p.is_file() and _file_sha(p) == dr.source.sha256),
                       None) if cdir.is_dir() else None
            return (doc, save_read(root, loan_id, raw)[1]) if doc is not None else (None, None)

        doc, rel = await run_in_threadpool(keep)
        if doc is None:
            raise HTTPException(409, f"{dr.source.file_name} (sha256 {dr.source.sha256[:12]}...) is not uploaded for "
                                     f"{loan_id}: upload the document first, then its JSON")
        return {"loan_id": loan_id, "kind": dr.kind, "source_file": dr.source.file_name, "document": doc,
                "kept_as": rel}

    async def _import_version(loan_id: str, raw: bytes) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """Import a loan package as the loan's inputs and keep it as a version of them (2026-11-27): the bytes are kept
        under ``properties/{loan}/versions/{sha256}.json`` and the version is time-stamped and made active.  Returns
        ``(batch label, the import's report, the version)``."""
        from starlette.concurrency import run_in_threadpool

        from avm.cli.offline import approve_extract, import_loan_package
        from avm.ingest.collateral import PrepareError, PrepareRefused, atomic_write
        from avm.ingest.package import PackageError
        from avm.store import input_versions

        label = loan_batch(loan_id)  # the loan the upload is for; a package naming another loan id is imported as this one
        if FolderBatchRepo(db).get(label) is not None:  # same refusal as /prepare: a folder batch reads its own folder
            raise HTTPException(409, f"{loan_id} is in folder batch {label}: import its package on the Batches page "
                                     "(the folder batch keeps its documents, as-of date and read approval)")
        try:
            res = await run_in_threadpool(import_loan_package, root, label, raw, approve_extract=approve_extract,
                                          loan_id=loan_id)
        except PackageError as e:
            raise HTTPException(422, str(e)) from None
        except PrepareRefused as e:
            raise HTTPException(409, str(e)) from None
        except PrepareError as e:
            raise HTTPException(400, str(e)) from None
        import hashlib

        sha = hashlib.sha256(raw).hexdigest()
        keep = root / input_versions.key_for(loan_id, sha)
        keep.parent.mkdir(parents=True, exist_ok=True)
        if not keep.is_file():
            atomic_write(keep, raw)
        rep = json.loads((root / res.report_path).read_text())
        ver = input_versions.record_version(db, loan_id, sha, label, rep.get("as_of"))
        return label, rep, ver

    @app.post("/api/loans/{loan_id}/package", status_code=201)
    async def api_import_package(loan_id: str, request: Request):
        """Import a loan package (``avm.loan_package.v1`` JSON, made by the Claude chat skill ``avm-loan-package``)
        in place of the documents.  Body: the package itself.  Writes the same input files as the prepare step
        into the loan's batch; no document is read.  The package is kept as a time-stamped version of the loan's
        inputs and becomes the active one.  A hand-edited file is never overwritten (409)."""
        from avm.ingest.package import MAX_PACKAGE_BYTES

        try:
            loan_prefix(loan_id)
        except UploadError as e:
            raise upload_error(e) from None
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_PACKAGE_BYTES:
                raise HTTPException(413, f"package is larger than {MAX_PACKAGE_BYTES:,} bytes")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            if not isinstance(json.loads(raw), dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeDecodeError):
            raise HTTPException(422, "body must be a loan package (JSON object)") from None
        label, rep, ver = await _import_version(loan_id, raw)
        return {"loan_id": loan_id, "batch": label, "as_of": rep["as_of"], "written": rep["written"],
                "warnings": rep["warnings"], "placeholders": [], "notes": rep["notes"], "mappings": [],
                "read": rep["read"], "statement_period": None, "appraisal_approval": rep["appraisal_approval"],
                "checks": [], "report_url": f"/files/{label}/prepare/{loan_id}/report.json", "workbook_url": None,
                "source": rep["source"], "version": ver}

    @app.get("/api/loans/{loan_id}/versions")
    def api_loan_versions(loan_id: str):
        """Every kept version of a loan's inputs, newest first (2026-11-27)."""
        from avm.store import input_versions

        _check_loan(loan_id)
        return {"loan_id": loan_id, "versions": input_versions.versions(db, loan_id)}

    @app.post("/api/loans/{loan_id}/versions/{seq}/activate")
    async def api_activate_version(loan_id: str, seq: int):
        """Make a kept version the loan's inputs again: its package is imported as the loan was (no document is read),
        and it becomes the active version (2026-11-27)."""
        from avm.store import input_versions

        _check_loan(loan_id)
        ver = input_versions.version(db, loan_id, seq)
        if ver is None:
            raise HTTPException(404, f"{loan_id} has no version {seq}")
        kept = root / input_versions.key_for(loan_id, ver["package_sha256"])
        if not kept.is_file():
            raise HTTPException(409, f"version {seq} of {loan_id} is no longer on file: its package was removed")
        from starlette.concurrency import run_in_threadpool

        raw = await run_in_threadpool(kept.read_bytes)
        label, rep, active = await _import_version(loan_id, raw)
        return {"loan_id": loan_id, "batch": label, "version": active, "as_of": rep["as_of"],
                "warnings": rep["warnings"]}

    @app.post("/api/runs/batch", status_code=201)
    async def api_run_batch(request: Request):
        """Value a whole batch at a chosen as-of date. Body: ``{"batch", "as_of": "YYYY-MM-DD"}``.

        Same as ``avm run-batch --as-of``: replaces the batch output/ and registers the run.
        """
        from starlette.concurrency import run_in_threadpool

        body = await _json_body(request)
        label = _check_label(str(body.get("batch", "")))
        as_of = _parse_as_of(body.get("as_of"))
        job = folder_jobs.get(label)
        if job is not None and job.state == "running":  # its valuation step would fail on the batch lock
            raise HTTPException(409, f"{label} is a folder batch and is running; wait for it to finish")
        try:
            rep = await run_in_threadpool(run_batch, root, label, db=db, as_of=as_of,
                                          source=folder_source(label))
        except BatchError as e:
            raise HTTPException(422, str(e)) from None
        loans = [_loan_result(o, None, as_of) for o in rep.outcomes]
        current = bridge_files(label)
        for ln in loans:
            ln.update(links(label, ln["loan_id"], current))
        return {"batch": label, "as_of": as_of.isoformat(), "run_id": rep.run_id,
                "counts": {k.value: v for k, v in rep.counts.items()}, "loans": loans}

    @app.get("/api/batches")
    def api_batches():
        return reg.batches()

    @app.get("/api/batches/{label}")
    def api_batch(label: str):
        _check_label(label)
        b = reg.batch(label)
        if b is None:
            raise HTTPException(404, "unknown batch")
        return {"batch": b, "runs": reg.runs(label)}

    @app.get("/api/runs/{run_id}")
    def api_run(run_id: int):
        run = get_run(run_id)
        loans = reg.flags_by_loan(run_id)
        return {"run": run, "loans": loans, **loan_links(run, loans)}

    @app.get("/api/runs/{run_id}/valuations")
    def api_valuations(run_id: int, property_type: str | None = None, cbsa_code: str | None = None,
                       sort: str = "loan_id", desc: bool = False):
        run = get_run(run_id)
        if sort not in VALUATION_SORT_COLUMNS:
            raise HTTPException(400, f"cannot sort by {sort}")
        rows = reg.valuations(run_id, property_type=property_type or None, cbsa_code=cbsa_code or None,
                              sort=sort, descending=desc)
        section = loan_links(run, rows)
        return {"run": run, "facets": reg.valuation_facets(run_id), "sort": sort, "desc": desc, "rows": rows,
                "files_pinned": section["files_pinned"], "files_note": section["files_note"]}

    @app.get("/api/runs/{run_id}/valuations.xlsx")
    def api_valuations_xlsx(run_id: int, property_type: str | None = None, cbsa_code: str | None = None,
                            sort: str = "loan_id", desc: bool = False):
        """The Valuations tab as an Excel workbook: the same rows, filters and order, plus the properties a folder
        batch's run left out (with why) and the run's fail and warn checks."""
        from avm.reporting.valuations_xlsx import workbook_bytes
        from avm.web.folder_batch import load_last_run

        run = get_run(run_id)
        if sort not in VALUATION_SORT_COLUMNS:
            raise HTTPException(400, f"cannot sort by {sort}")
        rows = reg.valuations(run_id, property_type=property_type or None, cbsa_code=cbsa_code or None,
                              sort=sort, descending=desc)
        # the full valuations.csv row under the tab's summary columns (recovery tie-out: the Recoveries sheet)
        full = reg.valuation_rows(run_id)
        rows = [{**full.get(r["loan_id"], {}), **r} for r in rows]
        label = run.get("batch_label") or ""
        not_valued: list[dict[str, Any]] = []
        last = load_last_run(root, label) if label else None
        if last and last.get("run_id") == run_id and not (property_type or cbsa_code):
            listed = {r["loan_id"] for r in rows}
            not_valued = [p for p in last.get("properties") or []
                          if p.get("loan_id") not in listed and p.get("status") != "valued"]
        data = workbook_bytes(run, rows, reg.flags(run_id), not_valued,
                              {"property_type": property_type or "", "cbsa_code": cbsa_code or ""})
        name = " - ".join(x for x in (label, f"Run {run_id}", "Valuations") if x)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": attachment(download_name(name, None, None) + ".xlsx")})

    @app.get("/api/runs/{run_id}/valuations/{loan_id}")
    def api_valuation(run_id: int, loan_id: str):
        get_run(run_id)
        row = reg.valuation_row(run_id, _check_loan(loan_id))
        if row is None:
            raise HTTPException(404, "unknown loan")
        return row

    @app.get("/api/runs/{run_id}/flags")
    def api_flags(run_id: int, loan_id: str | None = None, severity: str | None = None):
        run = get_run(run_id)
        if severity not in (None, "", "fail", "warn", "info"):
            raise HTTPException(400, "severity must be fail, warn or info")
        return {"run": run, "summary": reg.flag_summary(run_id),
                "flags": reg.flags(run_id, loan_id=loan_id or None, severity=severity or None)}

    # ------------------------------------------------------------ read-only output files
    @app.get("/files/{label}/bridge/{filename}")
    def bridge_file(label: str, filename: str):
        _check_label(label)
        loan_id, ext = bridge_name(filename)
        key = f"batches/{label}/output/bridge/{loan_id}.{ext}"
        if not exists(documents, key):
            raise HTTPException(404, "file not found")
        return serve(key, loan_id, ext)

    @app.get("/files/{label}/single/{loan_id}/{run}/{filename}")
    def single_run_file(label: str, loan_id: str, run: str, filename: str):
        """A single-loan run's bridge workbook or JSON (``POST /api/runs/single``)."""
        _check_label(label)
        _check_loan(loan_id)
        if not is_run_folder(run):
            raise HTTPException(404)
        if filename not in (f"{loan_id}.xlsx", f"{loan_id}.json"):
            raise HTTPException(404)
        ext = filename.rsplit(".", 1)[1]
        key = f"batches/{label}/single/{loan_id}/{run}/bridge/{loan_id}.{ext}"
        if not exists(documents, key):
            raise HTTPException(404, "file not found")
        return serve(key, loan_id, ext)

    @app.get("/files/{label}/prepare/{loan_id}/{filename}")
    def prepare_file(label: str, loan_id: str, filename: str):
        """A prepare step's report or review workbook (``POST /api/loans/{loan_id}/prepare``)."""
        _check_label(label)
        _check_loan(loan_id)
        if filename not in PREPARE_FILES:
            raise HTTPException(404)
        key = f"batches/{label}/prepare/{loan_id}/{filename}"
        if not exists(documents, key):
            raise HTTPException(404, "file not found")
        if filename.endswith(".xlsx"):
            rep = read_json(f"batches/{label}/prepare/{loan_id}/report.json")
            disp = attachment(download_name(loan_id, property_name(loan_id), rep.get("as_of"), "Prepared Inputs") + ".xlsx")
        else:
            disp = f'inline; filename="{loan_id}_{filename}"'
        return stream_file(key, PREPARE_FILES[filename], disp)

    @app.get("/api/runs/{run_id}/files/{filename}")
    def run_file(run_id: int, filename: str):
        """A loan's workbook or JSON exactly as this run wrote it.

        Opens the document key recorded for the run, and only while it still has
        the recorded sha256: a changed file is refused with 409 and a missing one
        with 404 (with the warning text), never served in place of the run's file.
        """
        get_run(run_id)
        loan_id, ext = bridge_name(filename)
        f = reg.loan_files(run_id, loan_id, documents)["workbook" if ext == "xlsx" else "json"]
        if f is None:
            raise HTTPException(404, "no such file recorded for this run")
        if f["state"] == "changed":
            raise HTTPException(409, FILE_WARNINGS["changed"])
        if f["state"] != "ok":
            raise HTTPException(404, FILE_WARNINGS["missing"])
        return serve(f["path"], loan_id, ext)

    def bridge_name(filename: str) -> tuple[str, str]:
        """``{loan_id}.xlsx`` / ``{loan_id}.json`` -> ``(loan_id, ext)``; 404 for anything else."""
        stem, dot, ext = filename.rpartition(".")
        if not dot or not stem or ext not in ("xlsx", "json"):
            raise HTTPException(404)
        return _check_loan(stem), ext

    def stream_file(key: str, media_type: str, disposition: str) -> StreamingResponse:
        fh = documents.open(key)

        def stream():
            with fh:
                while block := fh.read(1 << 16):
                    yield block

        return StreamingResponse(stream(), media_type=media_type, headers={"Content-Disposition": disposition})

    def read_json(key: str) -> dict:
        try:
            with documents.open(key) as fh:
                d = json.loads(fh.read())
            return d if isinstance(d, dict) else {}
        except Exception:  # noqa: BLE001 - a name is a convenience; never fail the download over it
            return {}

    def property_name(loan_id: str) -> str | None:
        key = f"properties/{loan_id}/property.yaml"
        try:
            if exists(documents, key):
                with documents.open(key) as fh:
                    return (yaml.safe_load(fh.read()) or {}).get("property_name")
        except Exception:  # noqa: BLE001 - a name is a convenience; never fail the download over it
            pass
        return None

    def batch_as_of(label: str, loan_id: str) -> str | None:
        """The loan's as-of date in the batch's (small) loans.csv."""
        import csv
        import io

        key = f"batches/{label}/loans.csv"
        try:
            if exists(documents, key):
                with documents.open(key) as fh:
                    text = fh.read()
                for row in csv.DictReader(io.StringIO(text.decode("utf-8-sig") if isinstance(text, bytes) else text)):
                    if row.get("loan_id") == loan_id:
                        return row.get("as_of") or None
        except Exception:  # noqa: BLE001
            pass
        return None

    def workbook_disposition(key: str, loan_id: str) -> str:
        """``Loan No - Property Name - As of Date.xlsx`` (2026-11-21, user) from small files only: the property name
        from property.yaml, the as-of date from the run folder name (``2026-09-30_...``) or the batch's loans.csv;
        never the run's full result JSON."""
        parts = key.split("/")
        as_of = next((p.split("_", 1)[0] for p in parts if is_run_folder(p)), None)
        if as_of is None and len(parts) > 1 and parts[0] == "batches":
            as_of = batch_as_of(parts[1], loan_id)
        return attachment(download_name(loan_id, property_name(loan_id), as_of) + ".xlsx")

    def serve(key: str, loan_id: str, ext: str) -> StreamingResponse:
        if ext == "xlsx":
            return stream_file(key, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                               workbook_disposition(key, loan_id))
        return stream_file(key, "application/json", f'inline; filename="{loan_id}.json"')

    from avm.web import loan_terms_api, ncreif_series_api, rent_index_api

    loan_terms_api.register(app, root, _check_label, _check_loan, loan_batch)
    rent_index_api.register(app, root)
    ncreif_series_api.register(app, root)
    return app


_NAME_DROP = frozenset('\\/:*?"<>|') | frozenset(chr(i) for i in range(32)) | {chr(127)}


def download_name(loan_id: str, property_name: object, as_of: object, *extra: str) -> str:
    """``Loan No - Property Name - As of Date`` (no extension): characters a file name or header cannot carry are
    dropped; a missing part is left out."""
    def clean(s: object) -> str:
        return " ".join("".join(" " if ch in _NAME_DROP else ch for ch in str(s or "")).split())[:120]

    parts = [clean(loan_id), clean(property_name), clean(as_of), *(clean(x) for x in extra)]
    return " - ".join(p for p in parts if p)


def attachment(name: str) -> str:
    """Content-Disposition for a download: an ASCII ``filename`` plus the UTF-8 ``filename*`` (RFC 6266)."""
    from urllib.parse import quote

    ascii_name = "".join(ch if 32 <= ord(ch) < 127 else "_" for ch in name)
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name, safe="")}'


__all__ = ["FILE_MISSING_WARNING", "FILE_WARNINGS", "FOOTER_NOTE", "UNPINNED_NOTE", "create_app"]
