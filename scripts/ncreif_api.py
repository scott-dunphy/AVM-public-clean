"""Shared NCREIF Query Tool client for the licensed builders (docs/VALUE_BENCHMARK_PLAN.md 2 and 6).

Licensed user only; the network is used only by scripts/ and never by tests or batch runs.

* Logs in with the credentials (never printed).  The token lasts 20 minutes: it is refreshed before it is 19 minutes
  old, and a 401 re-logs in once and retries that query once.
* A 500 is a query-shape rejection (the skill's Reliability Rules), so it is raised, not retried.
* Sleeps ``pause`` seconds after every query (about 8 s, per the skill).
* Transport, clock and sleep are injectable so the tests can run without a network.

Credentials: ``--credentials FILE`` (JSON with ``email`` and ``password``), or env ``NCREIF_EMAIL`` /
``NCREIF_PASSWORD``; with neither, the ``credentials.json`` of the synced ``ncreif-query-tool`` skill is used.
"""

from __future__ import annotations

import glob
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

BASE = "https://qt-api.ncreif.org"
DATA_TYPE_NPI = 3
PAUSE_SECONDS = 8.0
TOKEN_REFRESH_SECONDS = 19 * 60
_SKILL_GLOB = "/Users/*/.claude/skills/synced/*/ncreif-query-tool/credentials.json"


class NcreifError(RuntimeError):
    """Any failure talking to the Query Tool."""


class QueryRejected(NcreifError):
    """HTTP 500: the query shape is wrong. Fix the query; do not retry it."""


class NcreifAuthError(NcreifError):
    """Login failed or the token was refused twice."""


Transport = Callable[[str, dict, str | None], dict]


def _http_post(path: str, body: dict, token: str | None) -> dict:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=300) as r:  # noqa: S310 - fixed https host
        return json.loads(r.read())


def load_credentials(path: Path | None = None) -> tuple[str, str]:
    """Return (email, password).  The values are never printed by this module."""
    email, password = os.environ.get("NCREIF_EMAIL"), os.environ.get("NCREIF_PASSWORD")
    if email and password:
        return email, password
    candidates = [path] if path else [Path(p) for p in sorted(glob.glob(_SKILL_GLOB))]
    for p in candidates:
        if p is not None and p.is_file():
            c = json.loads(p.read_text(encoding="utf-8"))
            if c.get("email") and c.get("password"):
                return c["email"], c["password"]
    raise NcreifError("NCREIF credentials not found (--credentials, NCREIF_EMAIL/NCREIF_PASSWORD, or the skill file)")


class NcreifApi:
    def __init__(self, email: str, password: str, *, pause: float = PAUSE_SECONDS, transport: Transport = _http_post,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._email, self._password = email, password
        self._transport, self._clock, self._sleep, self._pause = transport, clock, sleep, pause
        self.token: str | None = None
        self._token_at = 0.0
        self.query_count = 0
        self.relogin_count = 0
        self._login()

    def __repr__(self) -> str:  # keep credentials and tokens out of logs and tracebacks
        return f"NcreifApi(queries={self.query_count})"

    def _login(self) -> None:
        try:
            body = self._transport("/Login/Login", {"Email": self._email, "Password": self._password}, None)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise NcreifAuthError(f"login failed ({type(e).__name__})") from None
        token = body.get("message") if isinstance(body, dict) else None
        if not token:
            raise NcreifAuthError("login returned no token")
        self.token = token
        self._token_at = self._clock()

    def _ensure_fresh(self) -> None:
        if self._clock() - self._token_at >= TOKEN_REFRESH_SECONDS:
            self.relogin_count += 1
            self._login()

    def _post_query(self, body: dict) -> dict:
        t0 = self._clock()
        try:
            return self._transport("/QT_V2/ExecuteQuery", body, self.token)
        except urllib.error.HTTPError as e:
            if e.code == 500:
                raise QueryRejected(f"HTTP 500 after {self._clock() - t0:.2f}s: query shape rejected") from None
            raise
        finally:
            self.query_count += 1
            self._sleep(self._pause)

    def query(self, select: str, where: str, group: str) -> list[dict]:
        """Run one query; returns rows as ``{field name: value}`` (values as the API sends them: strings)."""
        if not group.strip():
            raise QueryRejected("GROUP BY must not be empty (the API returns 500)")
        body = {"p_DataTypeId": DATA_TYPE_NPI, "p_SelectQuery": select, "p_WhereClause": where,
                "p_GroupbyClause": group, "p_QueryData": 0, "kpi": ""}
        self._ensure_fresh()
        try:
            out = self._post_query(body)
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            self.relogin_count += 1
            self._login()
            try:
                out = self._post_query(body)  # one retry after a fresh login
            except urllib.error.HTTPError as e2:
                if e2.code == 401:
                    raise NcreifAuthError("token refused twice after a fresh login") from None
                raise
        rows = out.get("rows") if isinstance(out, dict) else None
        if not isinstance(rows, list):  # an error body or a changed shape: not an empty result (2026-11-25 review)
            raise NcreifError("query response has no rows list (not an empty result)")
        return [{f["name"]: f["value"] for f in row["fields"]} for row in rows]
