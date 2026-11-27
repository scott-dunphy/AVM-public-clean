"""``doc_classifications``: a document's kind and dates, read once per file sha256 (migration 5).

Written by the prepare step (``avm.cli.prepare_ai``) after a small model read the file's first two pages; read back
so the same file is never classified twice by the same prompt.  A row from an older prompt version is replaced when
the file is classified again (``put``).
"""

from __future__ import annotations

import json
from typing import Any

from avm.store.db import Database, utc_now

_COLS = ("sha256", "doc_type", "reason", "as_of_date", "as_of_quote", "property_type", "property_subtype", "periods",
         "file_name", "model", "template_id", "ai_run_id", "created_at")


def get_many(db: Database, shas: list[str]) -> dict[str, dict[str, Any]]:
    """Stored classifications for these shas (missing ones are left out)."""
    if not shas:
        return {}
    out: dict[str, dict[str, Any]] = {}
    with db.read() as con:
        for i in range(0, len(shas), 500):
            part = shas[i:i + 500]
            rows = con.execute(f"SELECT {', '.join(_COLS)} FROM doc_classifications WHERE sha256 IN "
                               f"({', '.join('?' * len(part))})", part).fetchall()
            for r in rows:
                d = dict(r)
                d["periods"] = json.loads(d["periods"] or "[]")
                out[d["sha256"]] = d
    return out


def put(db: Database, row: dict[str, Any]) -> None:
    """Store one classification; replaces a row for the sha made by another prompt version (same prompt: the first
    answer stays)."""
    data = {k: row.get(k) for k in _COLS}
    data["periods"] = json.dumps(row.get("periods") or [], sort_keys=True, default=str)
    data["created_at"] = data["created_at"] or utc_now()
    for k in ("reason", "as_of_quote", "property_type", "property_subtype"):
        data[k] = data[k] or ""
    with db.write() as con:
        con.execute(f"INSERT INTO doc_classifications ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))}) "
                    f"ON CONFLICT(sha256) DO UPDATE SET "
                    f"{', '.join(f'{c} = excluded.{c}' for c in _COLS if c != 'sha256')} "
                    f"WHERE doc_classifications.template_id != excluded.template_id", [data[k] for k in _COLS])


__all__ = ["get_many", "put"]
