"""Loan input versions (2026-11-27, user: "version them automatically and time stamp").

Every imported loan package is kept as a version of the loan's inputs: the package's sha256 names it, ``seq`` numbers
it per loan, ``created_at`` time-stamps it.  The active pointer names the version the loan's inputs now are.  An
identical package reuses its version (same sha, no new row).  Versions are append-only (database triggers).

The package bytes are kept beside the loan's property files at ``properties/{loan}/versions/{sha256}.json``.
"""

from __future__ import annotations

from typing import Any

from avm.store.db import Database, utc_now

VERSIONS_DIR = "versions"


def key_for(loan_id: str, sha256: str) -> str:
    """The document key of a kept package (under the data root)."""
    return f"properties/{loan_id}/{VERSIONS_DIR}/{sha256}.json"


def record_version(db: Database, loan_id: str, sha256: str, batch: str, as_of: str | None) -> dict[str, Any]:
    """Keep a package as a version of the loan (or reuse its version) and make it the active one.  Returns the version."""
    now = utc_now()
    with db.write() as con:
        row = con.execute("SELECT seq, created_at FROM loan_input_versions WHERE loan_id = ? AND package_sha256 = ?",
                          (loan_id, sha256)).fetchone()
        if row is None:
            seq = (con.execute("SELECT COALESCE(MAX(seq), 0) FROM loan_input_versions WHERE loan_id = ?",
                               (loan_id,)).fetchone()[0]) + 1
            con.execute("INSERT INTO loan_input_versions (loan_id, seq, package_sha256, batch, as_of, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (loan_id, seq, sha256, batch, as_of, now))
            created = now
        else:
            seq, created = row
        con.execute("INSERT INTO loan_active_version (loan_id, package_sha256, activated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(loan_id) DO UPDATE SET package_sha256 = excluded.package_sha256, "
                    "activated_at = excluded.activated_at", (loan_id, sha256, now))
    return {"loan_id": loan_id, "seq": seq, "package_sha256": sha256, "created_at": created, "batch": batch,
            "as_of": as_of, "active": True}


def versions(db: Database, loan_id: str) -> list[dict[str, Any]]:
    """Every version of a loan, newest first, each with whether it is the active one."""
    with db.read() as con:
        active = con.execute("SELECT package_sha256 FROM loan_active_version WHERE loan_id = ?", (loan_id,)).fetchone()
        rows = con.execute("SELECT seq, package_sha256, batch, as_of, created_at FROM loan_input_versions "
                           "WHERE loan_id = ? ORDER BY seq DESC", (loan_id,)).fetchall()
    act = active[0] if active else None
    return [{"loan_id": loan_id, "seq": r[0], "package_sha256": r[1], "batch": r[2], "as_of": r[3], "created_at": r[4],
             "active": r[1] == act} for r in rows]


def clear_active(db: Database, loan_id: str) -> None:
    """The loan's inputs were written from documents (a prepare), not from a kept version: no version is active now."""
    with db.write() as con:
        con.execute("DELETE FROM loan_active_version WHERE loan_id = ?", (loan_id,))


def version(db: Database, loan_id: str, seq: int) -> dict[str, Any] | None:
    return next((v for v in versions(db, loan_id) if v["seq"] == seq), None)


def active_version(db: Database, loan_id: str) -> dict[str, Any] | None:
    return next((v for v in versions(db, loan_id) if v["active"]), None)


__all__ = ["active_version", "clear_active", "key_for", "record_version", "version", "versions"]
