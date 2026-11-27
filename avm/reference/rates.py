"""Forward-curve store (docs/LOAN_SCHEDULE_PLAN.md 4.5): dated SOFR discount-factor snapshots.

Layout: ``{data_root}/reference/rates/{curve}/{curve_date}.csv`` (the raw file, unchanged) and
``{curve_date}.meta.json`` (source, url, fetched_at, sha256, rows, first and last date, and the Chatham check when one
was run).  A snapshot is immutable: a second write of the same date with different bytes is refused.

Commands never run in a batch.  This module does the file I/O only; forward-rate arithmetic is in the engine, and the
Chatham cross-check (CLI layer) reads the snapshot through it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from avm.contracts.loan import RateCurve, RatePoint
from avm.reference._io import reference_dir

HEADER = ("Date", "DiscountFactor")
CURVE_SOFR = "sofr"
ERIS_URL = "https://files.erisfutures.com/ftp/"
ERIS_PREFIX = "Eris_"
ERIS_SUFFIX = "_EOD_DiscountFactors_SOFR.csv"
MAX_CURVE_GAP_DAYS = 7  # the first row must be within this many days of the curve date
DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y")
MAX_BYTES = 20 * 1024 * 1024

Fetcher = Callable[[str], bytes]


_log = logging.getLogger(__name__)


class RateFileError(ValueError):
    """A snapshot file failed validation or cannot be stored."""


@dataclass(frozen=True)
class RateSnapshot:
    curve: str
    curve_date: date
    source: str
    url: str | None
    fetched_at: str
    sha256: str
    rows: int
    first: date
    last: date
    chatham_check: dict[str, Any] | None = None

    def to_meta(self) -> dict[str, Any]:
        return {"curve": self.curve, "curve_date": self.curve_date.isoformat(), "source": self.source,
                "url": self.url, "fetched_at": self.fetched_at, "sha256": self.sha256, "rows": self.rows,
                "first": self.first.isoformat(), "last": self.last.isoformat(), "chatham_check": self.chatham_check}


def curve_dir(root: str | os.PathLike[str] | None, curve: str) -> Path:
    return reference_dir(root) / "rates" / curve


def _parse_date(text: str) -> date:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    raise RateFileError(f"unreadable date {text!r}")


def parse_curve_csv(data: bytes, curve_date: date) -> tuple[tuple[date, float], ...]:
    """Rows ``(date, discount factor)`` of a snapshot, validated: exact header, ascending dates, factors in (0, 1]
    and non-increasing, first row near the curve date."""
    if len(data) > MAX_BYTES:
        raise RateFileError("file too large")
    lines = data.decode("utf-8-sig").splitlines()
    if not lines:
        raise RateFileError("empty file")
    head = tuple(c.strip() for c in lines[0].split(","))[: len(HEADER)]
    if head != HEADER:
        raise RateFileError(f"header must start {','.join(HEADER)}; got {','.join(lines[0].split(',')[:2])}")
    rows: list[tuple[date, float]] = []
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            continue
        cells = [c.strip() for c in line.split(",")]
        try:
            d = _parse_date(cells[0])
            df = float(cells[1])
        except (ValueError, IndexError) as e:
            raise RateFileError(f"line {n}: {e}") from None
        if not 0.0 < df <= 1.0:
            raise RateFileError(f"line {n}: discount factor {df} outside (0, 1]")
        if rows and d <= rows[-1][0]:
            raise RateFileError(f"line {n}: dates must be ascending")
        if rows and df > rows[-1][1] + 1e-9:
            raise RateFileError(f"line {n}: discount factor rises")
        rows.append((d, df))
    if len(rows) < 2:
        raise RateFileError("fewer than two rows")
    if abs((rows[0][0] - curve_date).days) > MAX_CURVE_GAP_DAYS:
        raise RateFileError(f"first row {rows[0][0]} is not near the curve date {curve_date}")
    return tuple(rows)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store(root: str | os.PathLike[str] | None, curve: str, data: bytes, *, curve_date: date, source: str,
          url: str | None, fetched_at: datetime) -> RateSnapshot:
    """Validate and write one snapshot.  Writing the same bytes again is a no-op; different bytes are refused."""
    rows = parse_curve_csv(data, curve_date)
    sha = _sha(data)
    d = curve_dir(root, curve)
    raw, meta_path = d / f"{curve_date.isoformat()}.csv", d / f"{curve_date.isoformat()}.meta.json"
    if raw.exists() or meta_path.exists():
        existing = load_meta(root, curve, curve_date)
        if existing is not None and existing.sha256 == sha:
            return existing
        raise RateFileError(f"a snapshot for {curve_date} exists with a different sha; snapshots are immutable")
    snap = RateSnapshot(curve=curve, curve_date=curve_date, source=source, url=url,
                        fetched_at=fetched_at.isoformat(timespec="seconds"), sha256=sha, rows=len(rows),
                        first=rows[0][0], last=rows[-1][0])
    d.mkdir(parents=True, exist_ok=True)
    _write_atomic(raw, data)
    _write_atomic(meta_path, (json.dumps(snap.to_meta(), indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return snap


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def load_meta(root: str | os.PathLike[str] | None, curve: str, curve_date: date) -> RateSnapshot | None:
    """The sidecar of one snapshot, or ``None`` when it is missing or unreadable (review finding 7: a bad sidecar is
    logged and skipped, never an exception that stops a batch)."""
    p = curve_dir(root, curve) / f"{curve_date.isoformat()}.meta.json"
    if not p.is_file():
        return None
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
        return RateSnapshot(curve=m["curve"], curve_date=date.fromisoformat(m["curve_date"]), source=m["source"],
                            url=m.get("url"), fetched_at=m["fetched_at"], sha256=m["sha256"], rows=m["rows"],
                            first=date.fromisoformat(m["first"]), last=date.fromisoformat(m["last"]),
                            chatham_check=m.get("chatham_check"))
    except (OSError, ValueError, KeyError, TypeError) as e:
        _log.warning("rate snapshot sidecar %s is unreadable and is skipped: %s", p, type(e).__name__)
        return None


def list_snapshots(root: str | os.PathLike[str] | None, curve: str) -> list[RateSnapshot]:
    d = curve_dir(root, curve)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.meta.json")):
        try:
            day = date.fromisoformat(p.name[: -len(".meta.json")])
        except ValueError:
            _log.warning("rate snapshot sidecar %s has no curve date in its name and is skipped", p)
            continue
        snap = load_meta(root, curve, day)
        if snap is not None:
            out.append(snap)
    return out


def pick(root: str | os.PathLike[str] | None, curve: str, as_of: date,
         pinned: date | None = None) -> RateSnapshot | None:
    """The snapshot to use: the pinned curve date when given (``Manifest.rate_curve_date``), else the latest with
    ``curve_date <= as_of``.  ``None`` when none is on file."""
    if pinned is not None:
        return load_meta(root, curve, pinned)
    cands = [s for s in list_snapshots(root, curve) if s.curve_date <= as_of]
    return cands[-1] if cands else None


def points_of(root: str | os.PathLike[str] | None, snap: RateSnapshot) -> tuple[tuple[date, float], ...]:
    data = (curve_dir(root, snap.curve) / f"{snap.curve_date.isoformat()}.csv").read_bytes()
    if _sha(data) != snap.sha256:
        raise RateFileError(f"snapshot {snap.curve_date} changed on disk (sha mismatch)")
    return parse_curve_csv(data, snap.curve_date)


def rate_curve(root: str | os.PathLike[str] | None, snap: RateSnapshot, start: date, end: date) -> RateCurve:
    """The snapshot trimmed for one loan (plan 4.5): the rows from the curve date through ``end`` (the loan's
    maturity plus a year of window), so the loan input stays small.  ``start`` is the earliest date a window needs."""
    rows = points_of(root, snap)
    lo = max(snap.curve_date, start - timedelta(days=45))
    kept = [RatePoint(date=d, df=df) for d, df in rows if lo <= d <= end + timedelta(days=400)]
    if len(kept) < 2:
        kept = [RatePoint(date=d, df=df) for d, df in rows][:2]
    return RateCurve(curve=snap.curve, curve_date=snap.curve_date, source=snap.source,
                     fetched_at=None, file_sha256=snap.sha256, points=tuple(kept))


def set_chatham_check(root: str | os.PathLike[str] | None, snap: RateSnapshot, check: dict[str, Any]) -> RateSnapshot:
    """Record the Chatham cross-check in the sidecar (the Chatham curve itself is not stored)."""
    updated = RateSnapshot(**{**snap.__dict__, "chatham_check": check})
    p = curve_dir(root, snap.curve) / f"{snap.curve_date.isoformat()}.meta.json"
    _write_atomic(p, (json.dumps(updated.to_meta(), indent=2, sort_keys=True) + "\n").encode("utf-8"))
    return updated


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):  # noqa: D401 - html.parser hook
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.hrefs.append(v)


def eris_name_date(name: str) -> date | None:
    """The curve date in an Eris file name, or ``None`` for any other name (exact layout, no pattern matching)."""
    n = len(ERIS_PREFIX) + 8 + len(ERIS_SUFFIX)
    if len(name) != n or not name.startswith(ERIS_PREFIX) or not name.endswith(ERIS_SUFFIX):
        return None
    digits = name[len(ERIS_PREFIX): len(ERIS_PREFIX) + 8]
    if not digits.isdigit():
        return None
    try:
        return datetime.strptime(digits, "%Y%m%d").date()
    except ValueError:
        return None


def latest_eris_name(listing_html: str) -> str | None:
    """The newest dated Eris SOFR file named in an HTTPS directory listing."""
    p = _Links()
    p.feed(listing_html)
    best: tuple[date, str] | None = None
    for href in p.hrefs:
        name = href.rsplit("/", 1)[-1]
        d = eris_name_date(name)
        if d is not None and (best is None or d > best[0]):
            best = (d, name)
    return best[1] if best else None


def fetch_latest(root: str | os.PathLike[str] | None, *, fetch: Fetcher, fetched_at: datetime) -> RateSnapshot:
    """Store the newest Eris SOFR discount-factor file named in the directory listing (plan 4.5).

    ``fetch(url) -> bytes`` is supplied by the caller.  No network code lives in ``avm`` (the AI-backend rule,
    ``tests/ai/test_audit.py``); the download is ``scripts/fetch_eris.py``, run by the user.
    """
    listing = fetch(ERIS_URL).decode("utf-8", errors="replace")
    name = latest_eris_name(listing)
    if name is None:
        raise RateFileError("no Eris SOFR discount-factor file in the listing")
    curve_date = eris_name_date(name)
    url = ERIS_URL + name
    return store(root, CURVE_SOFR, fetch(url), curve_date=curve_date, source="eris", url=url, fetched_at=fetched_at)


def chatham_points(rows: Iterable[tuple[date, float]]) -> tuple[tuple[date, float], ...]:
    """Validated ``(date, rate)`` points of a Chatham 1-Month Term SOFR file (rate as a decimal)."""
    out = []
    for d, r in rows:
        if not 0.0 <= r <= 1.0:
            raise RateFileError(f"Chatham rate {r} outside [0, 1]: give decimals")
        out.append((d, r))
    return tuple(sorted(out))


__all__ = [
    "CURVE_SOFR", "ERIS_URL", "RateFileError", "RateSnapshot", "chatham_points", "curve_dir", "eris_name_date",
    "fetch_latest", "latest_eris_name", "list_snapshots", "load_meta", "parse_curve_csv", "pick", "points_of",
    "rate_curve", "set_chatham_check", "store",
]
