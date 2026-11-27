"""Folder batches: value every property in a local folder, with the batch settings entered in the app.

2026-11-22, user: "we should be able to point it at a local folder with data. i dont want a manifest we hsould do
those input in the app itself before running a batch. suppress loans.csv for me now. we just need to value
collateral for now and ignore loan terms."

The folder holds one subfolder per property with that property's documents (appraisal, rent rolls, operating
statements).  A run:

1. scans the folder (free): each document's sha256, whether it is new to the app and whether MetIQ has read it;
2. copies new documents into ``collateral/{property id}/`` (append-only; the user's folder is never written);
3. prepares each property (MetIQ reads only documents it has not read before; earlier reads are reused by sha256),
   writing no ``manifest.yaml`` and no ``loans.csv``;
4. values every prepared property with the settings kept in the app (``folder_batches``), recorded in the run's
   ``run_manifest.json`` with the source folder.

No loan terms: the properties carry no balance or maturity; only the collateral is valued.

The property id is made from the subfolder name once (letters, digits, dashes) and kept, so the same folder name in
a later batch is the same property and its document history continues.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable

from avm.contracts.checks import FILENAME_CHARS, FILENAME_FIRST, ID_CHARS, MAX_FILENAME_CHARS
from avm.contracts.files import LoanRow, Manifest
from avm.ingest.loan_template import is_marked_file
from avm.store.db import Database, utc_now
from avm.web.loan_documents import COLLATERAL_PREFIX, MAGIC, MAX_FILE_BYTES, MAX_LOAN_ID_CHARS

SERVICER = "folder batch"
MAX_FILES_PER_PROPERTY = 200
MAX_PROPERTIES = 500
SETTING_FIELDS = ("folder", "as_of", "frequency", "hold_years", "discount_timing", "ncreif_vintage")
RECOVERY_MODES = ("modeled", "t12_ratio")
MLA_MODES = ("by_suite", "average")
"""``mla_mode`` (optional, default the Config's): each suite's matched profile, or one average per space type."""
"""``recovery_mode`` (optional, default modeled): the modeled recovery structure and calibration, or recoveries at
the trailing-12 recoveries / expenses ratio (2026-11-23)."""


class FolderBatchError(ValueError):
    """A request about a folder batch is refused; ``status`` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------- names

def property_id(folder_name: str) -> str:
    """A property id from a folder name: letters and digits kept, anything else becomes one dash."""
    out: list[str] = []
    for ch in folder_name.strip():
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    pid = "".join(out).strip("-")[:MAX_LOAN_ID_CHARS].strip("-")
    return pid or "property"


def saved_name(rel: str) -> str:
    """The name a document is saved under in ``collateral/``: ``a/b c(1).pdf`` -> ``a - b c_1_.pdf``."""
    stem, dot, ext = rel.replace("/", " - ").rpartition(".")
    if not dot:
        stem, ext = rel, ""
    clean = "".join(ch if ch in FILENAME_CHARS else "_" for ch in stem).strip(" .")
    if not clean or clean[0] not in FILENAME_FIRST:
        clean = "f" + clean
    ext = ext.lower()
    return clean[: MAX_FILENAME_CHARS - len(ext) - 1] + "." + ext


def _ext(name: str) -> str:
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _hidden(p: Path) -> bool:
    return p.name.startswith((".", "~$")) or p.name in ("Thumbs.db", "desktop.ini")


# ---------------------------------------------------------------- settings

@dataclass(frozen=True)
class Settings:
    folder: str
    as_of: date
    frequency: str
    hold_years: int
    discount_timing: str
    ncreif_vintage: str
    recoveries_t12_ratio: bool | None = False  # recoveries at the trailing-12 ratio, not modeled (2026-11-23); None:
    # the save request left the mode out (an existing batch keeps its own)
    market_rent_from_appraisal: bool | None = None
    """Indexed appraisal market rent (plan 3.7, P3). ``None``: the Config default. Stored nullable; never a ``_vintages``
    key."""
    market_rent_given: bool = True
    """False when the save request left the setting out: a saved batch then keeps its value (as the recovery mode)."""
    leasing_terms_from_appraisal: bool | None = None
    """Appraisal leasing terms per matched MLA profile (``mla.leasing_terms_from_appraisal``, 2026-11-26). ``None``: the
    Config default. Stored nullable."""
    leasing_given: bool = True
    """False when the save request left the setting out: a saved batch keeps its value."""
    mla_mode: str | None = None
    """``by_suite`` | ``average`` (``mla.mla_mode``); ``None``: the Config default. Stored nullable."""
    mla_given: bool = True
    """False when the save request left the setting out: a saved batch keeps its value."""

    def manifest(self, label: str) -> Manifest:
        return Manifest(as_of_label=label, as_of=self.as_of, frequency=self.frequency, hold_years=self.hold_years,
                        discount_timing=self.discount_timing, ncreif_vintage=self.ncreif_vintage,
                        recoveries_t12_ratio=bool(self.recoveries_t12_ratio),
                        market_rent_from_appraisal=self.market_rent_from_appraisal,
                        leasing_terms_from_appraisal=self.leasing_terms_from_appraisal,
                        mla_mode=self.mla_mode)


def check_settings(label: str, body: dict[str, Any]) -> Settings:
    """The settings of a save request, checked (folder must be an existing absolute directory)."""
    missing = [k for k in SETTING_FIELDS if body.get(k) in (None, "")]
    if missing:
        raise FolderBatchError(f"missing: {', '.join(missing)}")
    folder = Path(str(body["folder"])).expanduser()
    if not folder.is_absolute():
        raise FolderBatchError("folder must be a full path, e.g. /Users/name/Portfolio Q4")
    if not folder.is_dir():
        raise FolderBatchError(f"folder not found: {folder}")
    try:
        as_of = date.fromisoformat(str(body["as_of"]))
        hold = int(body["hold_years"])
    except (TypeError, ValueError):
        raise FolderBatchError("as_of must be YYYY-MM-DD and hold_years a whole number") from None
    mode = body.get("recovery_mode") or None  # left out: a saved batch keeps its mode (new ones: modeled)
    if mode is not None and mode not in RECOVERY_MODES:
        raise FolderBatchError(f"recovery_mode must be one of {list(RECOVERY_MODES)}")
    mr = body.get("market_rent_from_appraisal")  # null: the Config default; left out: the saved batch keeps its setting
    if mr is not None and not isinstance(mr, bool):
        raise FolderBatchError("market_rent_from_appraisal must be true, false or null (the Config default)")
    lt = body.get("leasing_terms_from_appraisal")  # null: the Config default; left out: the saved batch keeps its setting
    if lt is not None and not isinstance(lt, bool):
        raise FolderBatchError("leasing_terms_from_appraisal must be true, false or null (the Config default)")
    mm = body.get("mla_mode")
    if mm is not None and mm not in MLA_MODES:
        raise FolderBatchError(f"mla_mode must be one of {list(MLA_MODES)} or null (the Config default)")
    s = Settings(str(folder.resolve()), as_of, str(body["frequency"]), hold, str(body["discount_timing"]),
                 str(body["ncreif_vintage"]).strip(), None if mode is None else mode == "t12_ratio",
                 market_rent_from_appraisal=mr, market_rent_given="market_rent_from_appraisal" in body,
                 leasing_terms_from_appraisal=lt, leasing_given="leasing_terms_from_appraisal" in body,
                 mla_mode=mm, mla_given="mla_mode" in body)
    try:
        s.manifest(label)
    except ValueError as e:
        raise FolderBatchError(f"settings not valid: {str(e).splitlines()[0]} ({_first_error(e)})") from None
    return s


def _first_error(e: ValueError) -> str:
    errs = getattr(e, "errors", None)
    if callable(errs):
        try:
            x = errs()[0]
            return f"{'.'.join(str(p) for p in x.get('loc', ()))}: {x.get('msg')}"
        except Exception:  # noqa: BLE001
            pass
    return str(e).splitlines()[-1][:200]


class FolderBatchRepo:
    """``folder_batches`` and ``folder_batch_properties`` (migration M9)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def save(self, label: str, s: Settings) -> dict[str, Any]:
        now = utc_now()
        with self.db.write() as con:
            con.execute(
                """INSERT INTO folder_batches (label, folder, as_of, frequency, hold_years, discount_timing,
                       ncreif_vintage, recoveries_t12_ratio, market_rent_from_appraisal,
                       leasing_terms_from_appraisal, mla_mode, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (label) DO UPDATE SET folder = excluded.folder, as_of = excluded.as_of,
                       frequency = excluded.frequency, hold_years = excluded.hold_years,
                       discount_timing = excluded.discount_timing, ncreif_vintage = excluded.ncreif_vintage,
                       recoveries_t12_ratio = CASE WHEN ? THEN folder_batches.recoveries_t12_ratio
                                                   ELSE excluded.recoveries_t12_ratio END,
                       market_rent_from_appraisal = CASE WHEN ? THEN folder_batches.market_rent_from_appraisal
                                                         ELSE excluded.market_rent_from_appraisal END,
                       leasing_terms_from_appraisal = CASE WHEN ? THEN folder_batches.leasing_terms_from_appraisal
                                                           ELSE excluded.leasing_terms_from_appraisal END,
                       mla_mode = CASE WHEN ? THEN folder_batches.mla_mode ELSE excluded.mla_mode END,
                       updated_at = excluded.updated_at""",
                (label, s.folder, s.as_of.isoformat(), s.frequency, s.hold_years, s.discount_timing,
                 s.ncreif_vintage, int(bool(s.recoveries_t12_ratio)),
                 None if s.market_rent_from_appraisal is None else int(s.market_rent_from_appraisal),
                 None if s.leasing_terms_from_appraisal is None else int(s.leasing_terms_from_appraisal),
                 s.mla_mode, now, now, int(s.recoveries_t12_ratio is None), int(not s.market_rent_given),
                 int(not s.leasing_given), int(not s.mla_given)))
        return self.get(label)  # type: ignore[return-value]

    def get(self, label: str) -> dict[str, Any] | None:
        with self.db.read() as con:
            r = con.execute("SELECT * FROM folder_batches WHERE label = ?", (label,)).fetchone()
        return dict(r) if r else None

    def all(self) -> list[dict[str, Any]]:
        with self.db.read() as con:
            return [dict(r) for r in con.execute("SELECT * FROM folder_batches ORDER BY updated_at DESC")]

    def settings(self, label: str) -> Settings:
        r = self.get(label)
        if r is None:
            raise FolderBatchError("unknown folder batch", 404)
        mr = r.get("market_rent_from_appraisal")
        lt = r.get("leasing_terms_from_appraisal")
        return Settings(r["folder"], date.fromisoformat(r["as_of"]), r["frequency"], r["hold_years"],
                        r["discount_timing"], r["ncreif_vintage"], bool(r.get("recoveries_t12_ratio")),
                        market_rent_from_appraisal=None if mr is None else bool(mr),
                        leasing_terms_from_appraisal=None if lt is None else bool(lt),
                        mla_mode=r.get("mla_mode"))

    def properties(self, label: str) -> list[dict[str, Any]]:
        with self.db.read() as con:
            return [dict(r) for r in con.execute(
                "SELECT loan_id, folder_name, include FROM folder_batch_properties WHERE label = ? ORDER BY folder_name",
                (label,))]

    def all_properties(self) -> list[dict[str, Any]]:
        with self.db.read() as con:
            return [dict(r) for r in con.execute(
                "SELECT label, loan_id, folder_name FROM folder_batch_properties ORDER BY label, folder_name")]

    def assign(self, label: str, folder_names: list[str], *, root: Path) -> dict[str, str]:
        """``{folder name: property id}``.  A folder seen before keeps its id.  A new one reuses an id only for the same
        subfolder of the same folder in another batch (the same property, so its history continues); any other id
        already in use (another batch's property, an uploaded loan's documents or property file) is never shared,
        so two buildings with the same folder name never mix documents (2026-11-22, code review)."""
        with self.db.write() as con:
            r = con.execute("SELECT folder FROM folder_batches WHERE label = ?", (label,)).fetchone()
            folder = r["folder"] if r else None
            rows = {x["folder_name"]: x["loan_id"] for x in con.execute(
                "SELECT loan_id, folder_name FROM folder_batch_properties WHERE label = ?", (label,))}
            same_property = {x["folder_name"]: x["loan_id"] for x in con.execute(
                "SELECT p.loan_id, p.folder_name FROM folder_batch_properties p JOIN folder_batches b ON b.label = p.label "
                "WHERE p.label != ? AND b.folder = ?", (label, folder))}
            elsewhere = {x["loan_id"].casefold() for x in con.execute(
                "SELECT loan_id FROM folder_batch_properties WHERE label != ?", (label,))}
            on_disk = {d.name.casefold() for sub in ("collateral", "properties") if (root / sub).is_dir()
                       for d in (root / sub).iterdir() if d.is_dir()}
            mine = {v.casefold() for v in rows.values()}
            for name in folder_names:
                if name in rows:
                    continue
                pid = same_property.get(name)
                if pid is None or pid.casefold() in mine:
                    taken = mine | elsewhere | on_disk
                    base = property_id(name)
                    pid, n = base, 2
                    while pid.casefold() in taken:
                        suffix = f"-{n}"
                        pid, n = base[: MAX_LOAN_ID_CHARS - len(suffix)] + suffix, n + 1
                con.execute("INSERT INTO folder_batch_properties (label, loan_id, folder_name) VALUES (?, ?, ?)",
                            (label, pid, name))
                rows[name] = pid
                mine.add(pid.casefold())
        return {n: rows[n] for n in folder_names}


# ---------------------------------------------------------------- scan

def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _listed(d: Path) -> list[Path]:
    """The files of one property subfolder (hidden ones left out), stopping as soon as there are too many, before any
    is read, so a folder chosen by mistake (a home folder) fails fast (2026-11-22, code review)."""
    out = []
    for x in d.rglob("*"):
        if any(_hidden(Path(part)) for part in x.relative_to(d).parts) or not x.is_file():
            continue
        out.append(x)
        if len(out) > MAX_FILES_PER_PROPERTY:
            raise FolderBatchError(f"{d.name}: more than {MAX_FILES_PER_PROPERTY} files; is this the right folder?")
    return sorted(out, key=lambda x: x.as_posix().casefold())


def scan(db: Database, root: Path, label: str) -> dict[str, Any]:
    """What a run would do, without doing it: per property the documents, which are new to the app, and which MetIQ
    has not read before (those are the paid reads, listed by sha256 for the approval)."""
    repo = FolderBatchRepo(db)
    s = repo.settings(label)
    folder = Path(s.folder)
    if not folder.is_dir():
        raise FolderBatchError(f"folder not found: {folder}", 409)
    subdirs = sorted((p for p in folder.iterdir() if p.is_dir() and not _hidden(p)), key=lambda p: p.name.casefold())
    if len(subdirs) > MAX_PROPERTIES:
        raise FolderBatchError(f"more than {MAX_PROPERTIES} subfolders in {folder}; is this the right folder?")
    # every subfolder checked for size before anything is read (too many files means the wrong folder: the whole scan
    # stops); one that cannot be listed (no permission) is that property's problem only, the others go on
    # (2026-11-23, user: skip loans with errors)
    listed: dict[str, list[Path]] = {}
    problems: dict[str, str] = {}
    for d in subdirs:
        try:
            listed[d.name] = _listed(d)
        except OSError as e:
            listed[d.name], problems[d.name] = [], _why(e)
    loose = sorted(p.name for p in folder.iterdir() if p.is_file() and not _hidden(p))
    ids = repo.assign(label, [p.name for p in subdirs], root=root)
    props: list[dict[str, Any]] = []
    all_shas: list[str] = []
    for d in subdirs:
        pid = ids[d.name]
        try:
            files = _scan_files(root, d, pid, listed[d.name])
        except OSError as e:
            files, problems[d.name] = [], _why(e)
        all_shas.extend(f["sha256"] for f in files if "sha256" in f)
        pr = {"loan_id": pid, "folder_name": d.name, "files": files}
        if d.name in problems:
            pr["problem"] = problems[d.name]
        props.append(pr)
    seen = read_before(db, root, sorted(set(all_shas)))
    for pr in props:
        for f in pr["files"]:
            if "sha256" in f:
                f["read_before"] = f["sha256"] in seen
    return _scan_totals({"label": label, "folder": s.folder, "settings": _settings_dict(s), "properties": props,
                         "loose_files": loose})


def _why(e: BaseException) -> str:
    return str(e)[:300] if isinstance(e, FolderBatchError) else f"{type(e).__name__}: {str(e)[:300]}"


def _scan_totals(out: dict[str, Any]) -> dict[str, Any]:
    """Per-property and overall counts of a scan (again after ``restrict`` leaves properties out)."""
    to_read: set[str] = set()
    for pr in out["properties"]:
        docs = [f for f in pr["files"] if "sha256" in f]
        to_read.update(f["sha256"] for f in docs if not f["read_before"])
        pr["documents"] = len(docs)
        pr["new"] = sum(1 for f in pr["files"] if f["status"] in ("new", "changed"))
        pr["to_read"] = sum(1 for f in docs if not f["read_before"])
    out["to_read"], out["to_read_sha256"] = len(to_read), sorted(to_read)
    return out


def _scan_files(root: Path, d: Path, pid: str, listed: list[Path]) -> list[dict[str, Any]]:
    """One property subfolder's files: how each would be saved, with its sha256 (``read_before`` is added later)."""
    cdir = root / COLLATERAL_PREFIX / pid
    # saved names compared ignoring case (the disk does), each with its content's sha256
    have = {p.name.casefold(): (p.name, _sha(p)) for p in cdir.iterdir() if p.is_file()} if cdir.is_dir() else {}
    by_sha = {sha: name for name, sha in have.values()}
    used = set(have)  # names taken in collateral/{id}/ or by an earlier file of this scan
    files: list[dict[str, Any]] = []
    for p in listed:
        rel = p.relative_to(d).as_posix()
        f: dict[str, Any] = {"file": rel, "size": p.stat().st_size}
        ext = _ext(p.name)
        if ext not in MAGIC:
            files.append({**f, "status": "skipped", "reason": f"type {ext or '(none)'} not read"})
            continue
        if f["size"] == 0 or f["size"] > MAX_FILE_BYTES:
            files.append({**f, "status": "skipped", "reason": "empty" if not f["size"] else
                          f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MB"})
            continue
        magic = MAGIC[ext]
        if magic is not None:
            with p.open("rb") as fh:
                if not fh.read(len(magic)) == magic:
                    files.append({**f, "status": "skipped", "reason": "content does not match its type"})
                    continue
        if is_marked_file(p):  # our loan terms template: set aside, never copied or sent to MetIQ (plan 4.1)
            files.append({**f, "status": "skipped", "reason": "loan terms template: set aside, not sent to MetIQ"})
            continue
        sha = _sha(p)
        if sha in by_sha:
            files.append({**f, "status": "saved", "saved_as": by_sha[sha], "sha256": sha})
            continue
        name = saved_name(rel)
        status = "changed" if name.casefold() in have else "new"
        if name.casefold() in used:  # same name, other content: kept beside the earlier one
            stem, _, e = name.rpartition(".")
            name = f"{stem[: MAX_FILENAME_CHARS - 20]} ({sha[:8]}).{e}"
        used.add(name.casefold())
        by_sha[sha] = name
        files.append({**f, "status": status, "saved_as": name, "sha256": sha})
    return files


def read_before(db: Database, root: Path, shas: list[str]) -> set[str]:
    """Documents a prepare would not pay MetIQ to read: classified under the current classification prompt, and
    either a kind prepare does not read or with its main read stored under the current prompt
    (``avm.ingest.collateral.read_keys``, the keys prepare itself looks up)."""
    from avm.ai.prompts import TEMPLATE_FOR_TASK
    from avm.ingest.collateral import read_keys
    from avm.store import classifications
    from avm.store.extracts import extract_store

    if not shas:
        return set()
    current = TEMPLATE_FOR_TASK["classify"]
    cls = {k: v for k, v in classifications.get_many(db, shas).items() if v["template_id"] == current}
    store = extract_store(root)
    out = set()
    for sha, c in cls.items():
        keys = read_keys(sha, c.get("doc_type"))
        if not keys or any((e := store.get(k)) is not None and e.proposal is not None for k in keys):
            out.add(sha)
    return out


def _settings_dict(s: Settings) -> dict[str, Any]:
    return {"folder": s.folder, "as_of": s.as_of.isoformat(), "frequency": s.frequency, "hold_years": s.hold_years,
            "discount_timing": s.discount_timing, "ncreif_vintage": s.ncreif_vintage,
            "recovery_mode": "t12_ratio" if s.recoveries_t12_ratio else "modeled",
            "market_rent_from_appraisal": None if s.market_rent_from_appraisal is None
            else bool(s.market_rent_from_appraisal),
            "leasing_terms_from_appraisal": None if s.leasing_terms_from_appraisal is None
            else bool(s.leasing_terms_from_appraisal),
            "mla_mode": s.mla_mode}


# ---------------------------------------------------------------- run

def loan_rows(root: Path, loan_ids: list[str], failed: dict[str, str] | None = None) -> list[LoanRow]:
    """One row per prepared property, from its ``property.yaml`` (name and type as MetIQ read them); no loan terms.
    With ``failed`` given, a property whose file cannot be read is put there with why and left out (the batch goes
    on); without it, it is an error naming the property."""
    from avm.ingest.readers import load_property_yaml

    out = []
    for lid in loan_ids:
        try:
            py = load_property_yaml(root / "properties" / lid / "property.yaml")
        except Exception as e:  # noqa: BLE001 - a hand edit or a half-written file: name the property
            why = (f"properties/{lid}/property.yaml cannot be read ({type(e).__name__}: "
                   f"{str(e).splitlines()[0][:200] if str(e) else ''})")
            if failed is None:
                raise FolderBatchError(why, 422) from None
            failed[lid] = why
            continue
        out.append(LoanRow(loan_id=lid, property_name=py.property_name or lid, property_type=py.property_type,
                           servicer=SERVICER))
    return out


def source(root: Path, label: str, s: Settings, loan_ids: list[str], failed: dict[str, str] | None = None):
    from avm.cli.batch import BatchSource

    return BatchSource(s.manifest(label), tuple(loan_rows(root, loan_ids, failed)), (("source_folder", s.folder),))


def batch_source(db: Database, root: Path, label: str):
    """The ``BatchSource`` of a folder batch (its properties prepared so far), or ``None`` for a file batch.  A
    property whose ``property.yaml`` cannot be read is an error naming it: dropping it here would let a full run
    delete its earlier valuation without a word (the folder batch run marks it failed instead, with Retry)."""
    repo = FolderBatchRepo(db)
    if repo.get(label) is None:
        return None
    s = repo.settings(label)
    ready = [p["loan_id"] for p in repo.properties(label)
             if p["include"] and (root / "batches" / label / "prepare" / p["loan_id"] / "report.json").is_file()
             and (root / "properties" / p["loan_id"] / "property.yaml").is_file()]
    return source(root, label, s, ready)


@dataclass
class Job:
    label: str
    state: str = "running"
    step: str = "starting"
    started_at: str = ""
    finished_at: str | None = None
    properties: list[dict[str, Any]] | None = None
    run_id: int | None = None
    counts: dict[str, int] | None = None
    loans: list[dict[str, Any]] | None = None
    error: str | None = None
    mode: str = "documents"  # documents (MetIQ) | json (document JSONs / loan packages)
    retry: bool = False  # this run continued an earlier one: only the properties it had not valued
    settings: dict[str, Any] | None = None
    thread: threading.Thread | None = None

    def view(self) -> dict[str, Any]:
        props = self.properties or []
        return {"label": self.label, "state": self.state, "step": self.step, "started_at": self.started_at,
                "finished_at": self.finished_at, "properties": props, "run_id": self.run_id,
                "counts": self.counts, "loans": self.loans or [], "error": self.error, "mode": self.mode,
                "retry": self.retry, "settings": self.settings,
                "not_valued": sum(1 for p in props if p.get("status") != "valued") if self.state != "running" else None}


# ---------------------------------------------------------------- the last run, kept on disk
# 2026-11-23, user: "a batch run should continue and skip loans with errors and then continue later to try to fix the
# errors."  The finished run (each property's status and why) is kept in batches/{label}/last_run.json, so the page can
# show it after the app restarts and "Retry" can run only the properties it did not value.

LAST_RUN = "last_run.json"


def _last_run_path(root: Path, label: str) -> Path:
    return root / "batches" / label / LAST_RUN


def save_last_run(root: Path, job: Job) -> None:
    import json
    import os

    path = _last_run_path(root, job.label)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(job.view(), indent=2, default=str) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:  # the run itself is recorded in the store; losing this note only loses "Retry"
        pass


def load_last_run(root: Path, label: str) -> dict[str, Any] | None:
    import json

    try:
        d = json.loads(_last_run_path(root, label).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    if d.get("state") == "running":  # the app stopped during that run
        d.update(state="failed", step="stopped", error=d.get("error") or "the app stopped while this run was going")
    return d


def retry_plan(db: Database, root: Path, label: str) -> list[dict[str, Any]]:
    """The properties the last run valued and still in the batch (kept: valued again, nothing re-read): included, with
    their prepared inputs on disk.  Refused when there is no run to continue or its settings are not the batch's
    settings now (kept properties were prepared for those)."""
    repo = FolderBatchRepo(db)
    s = repo.settings(label)
    included = {p["loan_id"] for p in repo.properties(label) if p["include"]}
    last = load_last_run(root, label)
    if last is None:
        raise FolderBatchError("no earlier run of this batch to continue; run the whole batch", 409)
    if last.get("settings"):
        # compared on the keys the earlier run recorded: a setting added since (market rent, 2026-11-25) does not refuse
        # a retry of a run made before it existed
        now = _settings_dict(s)
        # runs recorded before 2026-11-26 hold the appraisal toggles as labels ("on", "off", "config default")
        legacy = {"on": True, "off": False, "config default": None}

        def _was(v: Any) -> Any:
            return legacy.get(v, v) if isinstance(v, str) else v

        if any(now[k] != _was(v) for k, v in last["settings"].items() if k in now):
            raise FolderBatchError("the batch settings changed since the last run; run the whole batch", 409)
    return [{"loan_id": p["loan_id"], "folder_name": p.get("folder_name", p["loan_id"])}
            for p in last.get("properties") or [] if p.get("status") in ("valued", "kept")
            and p["loan_id"] in included
            and (root / "batches" / label / "prepare" / p["loan_id"] / "report.json").is_file()]


def restrict(scanned: dict[str, Any], kept: list[dict[str, Any]]) -> dict[str, Any]:
    """The scan without the kept properties (what a retry prepares), its counts made again.  A kept property whose
    subfolder is no longer in the folder is not kept (the batch no longer holds it)."""
    kept = [k for k in kept if k["loan_id"] in {p["loan_id"] for p in scanned["properties"]}]
    out = {**scanned, "properties": [p for p in scanned["properties"]
                                     if p["loan_id"] not in {k["loan_id"] for k in kept}], "kept": kept}
    if scanned.get("mode") == "json":
        out["ready"] = sum(1 for p in out["properties"] if p["mode"])
        return out
    return _scan_totals(out)


RETRY_PAUSE_SECONDS = 20.0  # before the end-of-run second try of MetIQ reads that failed on a transient error


def transient(e: BaseException) -> bool:
    """A failure worth one more try in the same run: MetIQ did not answer usably (transport error, timeout), as opposed
    to a document or input problem that would fail the same way again."""
    from avm.ai.errors import BackendError, ReplayMissing

    seen = 0
    x: BaseException | None = e
    while x is not None and seen < 10:
        if isinstance(x, BackendError) and not isinstance(x, ReplayMissing):
            return True
        if isinstance(x, (TimeoutError, ConnectionError)):
            return True
        x, seen = x.__cause__, seen + 1  # explicit causes only: an error raised while handling one is its own
    return False


def _copy(root: Path, src: Path, f: dict[str, Any], key: str, write_new: Callable[[str, bytes], Any]) -> None:
    """One document into ``collateral/``: the content must still be what the scan saw; a file already saved under that
    name is fine only when it is the same content (an earlier, interrupted run), never another document."""
    from avm.store.documents import DocumentExistsError

    data = src.read_bytes()
    if hashlib.sha256(data).hexdigest() != f["sha256"]:
        raise FolderBatchError(f"{f['file']} changed since the scan; scan again", 409)
    try:
        write_new(key, data)
    except DocumentExistsError:
        if _sha(root / key) != f["sha256"]:
            raise FolderBatchError(f"{f['file']}: another document is already saved as {f['saved_as']}; scan again",
                                   409) from None


def _start(job: Job, root: Path, scanned: dict[str, Any], s: Settings) -> list[str]:
    """The run's property list (kept ones first marked kept) and the ids of the kept ones."""
    job.settings = _settings_dict(s)
    kept = scanned.get("kept") or []
    job.retry = "kept" in scanned
    job.properties = [{"loan_id": k["loan_id"], "folder_name": k["folder_name"], "status": "kept", "prepared": True,
                       "message": "valued in the earlier run; valued again with this run", "warnings": 0,
                       "documents": None} for k in kept]
    job.properties += [{"loan_id": p["loan_id"], "folder_name": p["folder_name"], "status": "waiting", "message": "",
                        "warnings": 0, "documents": p["documents"], "prepared": False} for p in scanned["properties"]]
    save_last_run(root, job)  # a run cut short (app stopped) is then the last run, shown as stopped, not an older one
    _backfill_package_history(job, root, kept)
    return [k["loan_id"] for k in kept]


def _backfill_package_history(job: Job, root: Path, kept: list[dict[str, Any]]) -> None:
    """A kept loan imported from its loan package by an earlier run whose history is not recorded yet (the package
    import recorded none before 2026-11-26) gets it now, from the stored package.  Each loan on its own: a failure is
    that loan's message, never the run's failure."""
    from avm.cli.offline import record_package_history

    sts = {st["loan_id"]: st for st in job.properties or []}
    for k in kept:
        lid = k["loan_id"]
        try:
            rep = json.loads((root / "batches" / job.label / "prepare" / lid / "report.json").read_text())
            if (rep.get("source") or {}).get("kind") != "loan_package" or "history_recorded" in rep:
                continue
            record_package_history(root, job.label, lid)
        except Exception as e:  # noqa: BLE001
            if lid in sts:
                sts[lid]["message"] = f"history not recorded from the loan package: {type(e).__name__}: {str(e)[:200]}"


def _finish(job: Job, root: Path) -> None:
    job.finished_at = datetime.now(UTC).isoformat(timespec="seconds")
    save_last_run(root, job)


def run(job: Job, *, db: Database, root: Path, scanned: dict[str, Any], write_new: Callable[[str, bytes], Any],
        prepare: Callable[[str, date], Any], value: Callable[..., Any], loan_result: Callable[[Any], dict[str, Any]]
        ) -> None:
    """Copy new documents, prepare each property, value the prepared ones.  Updates ``job`` as it goes.

    A property that fails is marked failed with why and skipped; the others go on.  A MetIQ read that failed on a
    transient error (``transient``) is tried once more after every other property (only documents the person
    approved: the same ``prepare``).  With ``scanned["kept"]`` (a retry), those properties are not prepared again but
    valued with the others."""
    import time

    label = job.label
    ready: list[str] = []
    try:  # the settings read is inside: a failure here must still end the job (never left "running")
        s = FolderBatchRepo(db).settings(label)
        folder = Path(s.folder)
        ready += _start(job, root, scanned, s)
        mine = job.properties[len(ready):]  # type: ignore[index]

        def prepare_one(p: dict[str, Any], st: dict[str, Any]) -> BaseException | None:
            try:  # a problem with one property's files or read fails that property only
                job.step = f"{p['folder_name']}: copying documents"
                st["status"] = "copying"
                for f in p["files"]:
                    if f["status"] in ("new", "changed"):
                        _copy(root, folder / p["folder_name"] / f["file"], f,
                              f"{COLLATERAL_PREFIX}/{p['loan_id']}/{f['saved_as']}", write_new)
                job.step = f"{p['folder_name']}: MetIQ reading the documents"
                st["status"] = "reading"
                res = prepare(p["loan_id"], s.as_of)
            except Exception as e:  # noqa: BLE001
                st.update(status="failed", message=f"{type(e).__name__}: {str(e)[:300]}")
                return e
            st.update(status="prepared", prepared=True, message="",
                      warnings=len(res.report.get("warnings") or []))
            ready.append(p["loan_id"])
            return None

        again: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for p, st in zip(scanned["properties"], mine):
            if p.get("problem"):
                st.update(status="failed", message=p["problem"])
                continue
            if not p["documents"]:
                st.update(status="skipped", message="no documents in this folder")
                continue
            err = prepare_one(p, st)
            if err is not None and transient(err):
                again.append((p, st))
                st["message"] += " (will try again at the end of the run)"
        if again:
            job.step = f"waiting to try {len(again)} failed MetIQ read(s) again"
            time.sleep(RETRY_PAUSE_SECONDS)
            for p, st in again:
                if prepare_one(p, st) is not None:
                    st["message"] = f"failed twice: {st['message']}"
        _value_ready(job, root, s, ready, value, loan_result)
    except Exception as e:  # noqa: BLE001
        job.state, job.step, job.error = "failed", "stopped", f"{type(e).__name__}: {str(e)[:500]}"
    finally:
        _finish(job, root)


def _value_ready(job: Job, root: Path, s: Settings, ready: list[str], value: Callable[..., Any],
                 loan_result: Callable[[Any], dict[str, Any]]) -> None:
    """Value the prepared properties and mark each one valued or failed (the last step of every run).  A property
    whose prepared file cannot be read is marked failed and left out; the others are valued."""
    label = job.label
    sts = {st["loan_id"]: st for st in job.properties or []}
    unreadable: dict[str, str] = {}
    src = source(root, label, s, ready, failed=unreadable)
    for lid, why in unreadable.items():
        sts[lid].update(status="failed", message=why)
    ready = [lid for lid in ready if lid not in unreadable]
    if not ready:
        raise FolderBatchError("no property could be prepared; see each property's message")
    job.step = f"valuing {len(ready)} propert{'y' if len(ready) == 1 else 'ies'}"
    rep = value(label, s.as_of, src)
    job.run_id = rep.run_id
    job.counts = {k.value: v for k, v in rep.counts.items()}
    loans = []
    for o in rep.outcomes:  # the run is recorded: a summary that cannot be made is that loan's note, not a failure
        try:
            loans.append(loan_result(o))
        except Exception as e:  # noqa: BLE001
            loans.append({"loan_id": o.loan_id, "status": str(getattr(o.status, "value", o.status)),
                          "errors": [f"summary not available: {type(e).__name__}: {str(e)[:200]}"]})
    job.loans = loans
    by_id = {o.loan_id: o for o in rep.outcomes}
    for st in job.properties or []:
        o = by_id.get(st["loan_id"])
        if o is not None:
            st["status"] = "failed" if o.failed else "valued"
            if o.failed:
                fails = [f"{f.rule_code}: {f.message}" for f in o.flags if str(f.severity) == "fail"]
                st["message"] = ("; ".join([str(getattr(e, "message", e)) for e in o.errors] + fails)[:400]
                                 or "valuation failed; see the checks")
            elif st.get("status") == "valued" and st["message"].startswith("valued in the earlier run"):
                st["message"] = "kept from the earlier run (not read again)"
    job.state, job.step = "done", "finished"


# ---------------------------------------------------------------- JSON files instead of MetIQ
# 2026-11-22, user: "add a button on the batch screen that will allow us to search for the JSON inputs that we create
# from the skill in each of the subfolders, and disable the processing of the documents with AI ... in the corporate
# environment, we won't be able to use MetIQ until it is turned on. The JSONs will be created with Claude."  And: "read
# individual appraisal or document JSON files ... a single JSON for a rent roll or an operating statement".
#
# Per property subfolder, either
# * document JSONs (avm.document_read.v1, one per source document, the document beside it): the documents are prepared
#   as usual with each read taken from its JSON (avm.cli.document_json), so the trailing twelve months, tie-outs and
#   the loan dashboard history are the same as with MetIQ; or
# * one loan package (avm.loan_package.v1): imported in place of the documents.
# Document JSONs win when a subfolder has both.  No model is called either way.


def _package_of(raw: bytes) -> tuple[dict[str, Any] | None, str]:
    """``(summary, "")`` for a valid loan package, ``(None, reason)`` otherwise."""
    from avm.ingest.package import PackageError, parse_package

    try:
        pkg = parse_package(raw)
    except PackageError as e:
        return None, str(e)[:600]
    return {"sha256": hashlib.sha256(raw).hexdigest(), "loan_id": pkg.loan_id, "as_of": pkg.as_of.isoformat(),
            "prepared_by": pkg.prepared_by, "property_name": pkg.property.property_name,
            "property_type": pkg.property.property_type.value, "rent_roll_rows": len(pkg.rent_roll),
            "operations_rows": len(pkg.operations), "appraisal": pkg.appraisal is not None,
            "documents": [d.model_dump(mode="json") for d in pkg.documents]}, ""


def _json_files(d: Path, listed: list[Path]) -> tuple[list[dict], list[dict], list[dict]]:
    """``(document reads, packages, other JSON files)`` in one property subfolder."""
    from avm.cli.document_json import (MAX_DOCUMENT_READ_BYTES, DocumentReadError, is_document_read,
                                          parse_document_read)
    import json as _json

    reads, packages, other = [], [], []
    for p in listed:
        if _ext(p.name) != ".json":
            continue
        rel = p.relative_to(d).as_posix()
        if p.stat().st_size > MAX_DOCUMENT_READ_BYTES:
            other.append({"file": rel, "status": "skipped", "reason": "too large"})
            continue
        raw = p.read_bytes()
        try:
            obj = _json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            other.append({"file": rel, "status": "skipped", "reason": "not JSON"})
            continue
        if is_document_read(obj):
            try:
                dr = parse_document_read(raw)
            except DocumentReadError as e:
                other.append({"file": rel, "status": "invalid", "reason": str(e)[:600]})
                continue
            reads.append({"file": rel, "sha256": hashlib.sha256(raw).hexdigest(), "kind": dr.kind,
                          "source_file": dr.source.file_name, "source_sha256": dr.source.sha256,
                          "as_of_date": dr.as_of_date.isoformat() if dr.as_of_date else None})
        elif isinstance(obj, dict) and isinstance(obj.get("format"), str) and obj["format"].startswith("avm.loan_package"):
            summ, why = _package_of(raw)
            if summ is None:
                other.append({"file": rel, "status": "invalid", "reason": why})
            else:
                packages.append({**summ, "file": rel})
        else:
            other.append({"file": rel, "status": "skipped", "reason": "not a document JSON or loan package"})
    return reads, packages, other


def scan_json(db: Database, root: Path, label: str) -> dict[str, Any]:
    """Each property subfolder's JSON files (document JSONs, or a loan package), checked and matched to the
    subfolder's documents by sha256.  No document is read and no model is called."""
    docscan = scan(db, root, label)  # documents, their sha256 and how they would be saved (free)
    s = FolderBatchRepo(db).settings(label)
    folder = Path(s.folder)
    props = []
    for dp in docscan["properties"]:
        d = folder / dp["folder_name"]
        pr: dict[str, Any] = {"loan_id": dp["loan_id"], "folder_name": dp["folder_name"], "mode": None,
                              "package": None, "reads": [], "files": [], "problems": [], "notes": [],
                              "other_json": [], "documents": 0}
        props.append(pr)
        if dp.get("problem"):  # this subfolder only; the others go on
            pr["problems"].append(dp["problem"])
            continue
        try:
            reads, packages, other = _json_files(d, _listed(d))
        except OSError as e:
            pr["problems"].append(_why(e))
            continue
        pr["other_json"] = other
        docs = [f for f in dp["files"] if "sha256" in f]
        by_sha = {f["sha256"]: f for f in docs}
        if reads:
            twice = sorted({r["source_sha256"] for r in reads if sum(x["source_sha256"] == r["source_sha256"]
                                                                    for x in reads) > 1})
            for sha in twice:
                pr["problems"].append(f"more than one document JSON for {by_sha.get(sha, {}).get('file', sha[:12])}: "
                                      + ", ".join(r["file"] for r in reads if r["source_sha256"] == sha) + "; keep one")
            unusable: dict[str, dict] | None = None  # documents the scan could not use, hashed only when needed
            for r in reads:
                doc = by_sha.get(r["source_sha256"])
                r["document"] = doc["file"] if doc else None
                if doc is not None:
                    continue
                if unusable is None:
                    unusable = {_sha(d / f["file"]): f for f in dp["files"]
                                if "sha256" not in f and f.get("size") and _ext(f["file"]) != ".json"}
                skipped = unusable.get(r["source_sha256"])
                if skipped is not None:
                    pr["problems"].append(f"{r['file']}: its document {skipped['file']} is in the folder but cannot be "
                                          f"used: {skipped['reason']}")
                else:
                    pr["problems"].append(f"{r['file']}: its document {r['source_file']} (sha256 "
                                          f"{r['source_sha256'][:12]}) is not in the folder; put the document beside "
                                          "its JSON")
            pr["reads"] = reads
            used = {r["source_sha256"] for r in reads}
            pr["files"] = [f for f in docs if f["sha256"] in used]
            left = [f["file"] for f in docs if f["sha256"] not in used]
            if left:
                pr["notes"].append(f"{len(left)} document(s) have no JSON and are left out (MetIQ is off): "
                                   + ", ".join(left[:5]) + ("..." if len(left) > 5 else ""))
            for pk in packages:
                pr["notes"].append(f"loan package {pk['file']} not used: the document JSONs are")
            if not pr["problems"]:
                pr["mode"], pr["documents"] = "document_json", len(pr["files"])
        elif packages:
            packages.sort(key=lambda x: (x["as_of"], x["file"]), reverse=True)
            if len(packages) > 1 and packages[0]["as_of"] == packages[1]["as_of"]:
                pr["problems"].append(f"{len(packages)} loan packages dated {packages[0]['as_of']}: keep one ("
                                      + ", ".join(x["file"] for x in packages if x["as_of"] == packages[0]["as_of"]) + ")")
            else:
                pkg = packages[0]
                pr["mode"], pr["package"], pr["documents"] = "package", pkg, len(docs)
                for older in packages[1:]:
                    other.append({"file": older["file"], "status": "skipped",
                                  "reason": f"older package (as of {older['as_of']}); {pkg['file']} is used"})
                listed_shas = {x.get("sha256") for x in pkg["documents"] if x.get("sha256")}
                not_in = sorted(f["file"] for f in docs if f["sha256"] not in listed_shas)
                if not_in:
                    pr["notes"].append(f"{len(not_in)} document(s) in the folder are not in the package (added or "
                                       f"changed after it was made?): {', '.join(not_in[:5])}"
                                       f"{'...' if len(not_in) > 5 else ''}. Make the package again to include them")
                missing = [x["file_name"] for x in pkg["documents"] if x.get("sha256") and x["sha256"] not in by_sha]
                if missing:
                    pr["notes"].append(f"{len(missing)} document(s) the package was made from are not in the folder: "
                                       + ", ".join(missing[:5]))
                if pkg["loan_id"] != dp["loan_id"]:
                    pr["notes"].append(f"package loan id {pkg['loan_id']!r} is imported as this folder's property id "
                                       f"{dp['loan_id']!r}")
                if pkg["as_of"] != s.as_of.isoformat():
                    pr["notes"].append(f"package as of {pkg['as_of']}; the batch values at {s.as_of.isoformat()}")
        else:
            pr["problems"].append("no document JSON or loan package in this folder")
    return {"label": label, "folder": s.folder, "settings": _settings_dict(s), "mode": "json", "properties": props,
            "loose_files": docscan["loose_files"], "to_read": 0, "to_read_sha256": [],
            "ready": sum(1 for p in props if p["mode"])}


def as_property(raw: bytes, pid: str) -> bytes:
    """The package with its loan id set to the folder's property id (the folder, not the file, names the property)."""
    import json

    obj = json.loads(raw)
    obj["loan_id"] = pid
    if isinstance(obj.get("property"), dict):
        obj["property"]["loan_id"] = pid
    return json.dumps(obj, indent=2).encode()


def run_json(job: Job, *, db: Database, root: Path, scanned: dict[str, Any], write_new: Callable[[str, bytes], Any],
             prepare_given: Callable[[str, date, list[str]], Any],
             import_one: Callable[[str, bytes, dict[str, Any]], Any], value: Callable[..., Any],
             loan_result: Callable[[Any], dict[str, Any]]) -> None:
    """Per property: copy its documents and keep its document JSONs, then prepare with the reads taken from the JSONs
    (``prepare_given(loan_id, as_of, saved names)``); or import its loan package.  Then value.  No model is called
    (the caller runs this under ``no_model_calls``)."""
    from avm.cli.document_json import save_read

    job.mode = "json"
    ready: list[str] = []
    try:  # the settings read is inside (as in run): a failure ends the job, never leaves it "running"
        s = FolderBatchRepo(db).settings(job.label)
        folder = Path(s.folder)
        ready += _start(job, root, scanned, s)
        for p, st in zip(scanned["properties"], job.properties[len(ready):]):  # type: ignore[index]
            if p["mode"] is None:
                st.update(status="skipped", message="; ".join(p["problems"]))
                continue
            try:
                d = folder / p["folder_name"]
                if p["mode"] == "package":
                    pkg = p["package"]
                    job.step = f"{p['folder_name']}: importing {pkg['file']}"
                    st["status"] = "importing"
                    raw = (d / pkg["file"]).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != pkg["sha256"]:
                        raise FolderBatchError(f"{pkg['file']} changed since the scan; scan again", 409)
                    res = import_one(p["loan_id"], as_property(raw, p["loan_id"]),
                                     {"path": f"{p['folder_name']}/{pkg['file']}", "sha256": pkg["sha256"],
                                      "loan_id_in_file": pkg["loan_id"]})
                    warns = list(res.warnings)
                else:
                    job.step = f"{p['folder_name']}: copying documents and their JSONs"
                    st["status"] = "copying"
                    for f in p["files"]:
                        if f["status"] in ("new", "changed"):
                            _copy(root, d / f["file"], f, f"{COLLATERAL_PREFIX}/{p['loan_id']}/{f['saved_as']}",
                                  write_new)
                    for r in p["reads"]:
                        raw = (d / r["file"]).read_bytes()
                        if hashlib.sha256(raw).hexdigest() != r["sha256"]:
                            raise FolderBatchError(f"{r['file']} changed since the scan; scan again", 409)
                        save_read(root, p["loan_id"], raw)
                    job.step = f"{p['folder_name']}: preparing from the document JSONs"
                    st["status"] = "preparing"
                    res = prepare_given(p["loan_id"], s.as_of, [f["saved_as"] for f in p["files"]])
                    warns = [w.get("message", "") for w in res.report.get("warnings") or []]
            except Exception as e:  # noqa: BLE001
                st.update(status="failed", message=f"{type(e).__name__}: {str(e)[:300]}")
                continue
            st.update(status="prepared", prepared=True, warnings=len(warns), message="; ".join(warns)[:300])
            ready.append(p["loan_id"])
        _value_ready(job, root, s, ready, value, loan_result)
    except Exception as e:  # noqa: BLE001
        job.state, job.step, job.error = "failed", "stopped", f"{type(e).__name__}: {str(e)[:500]}"
    finally:
        _finish(job, root)
