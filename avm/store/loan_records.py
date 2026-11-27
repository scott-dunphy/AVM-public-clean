"""The loan's terms and schedule per batch, in the store (migration 13), for the monitor's Loan tab.

``record_loan`` replaces one loan's rows for one batch.  ``read_loan`` returns every batch recorded for a loan.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from collections.abc import Sequence
from typing import Any

from avm.store.db import Database


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def store_loans(db: Database, batch: str, *, records: Sequence[dict[str, Any]], forgets: Sequence[str]) -> None:
    """Replace the stored terms and schedule of several loans of one batch in ONE transaction (all or nothing).

    ``records`` are the loans valued with terms (keys: loan_id, debt_status, loan_input_hash, terms, payment, balloon,
    maturity, reviewed_by, reviewed_at, schedule); ``forgets`` are loans valued without terms, whose old rows go.
    """
    now = _now()
    with db.write() as con:
        for lid in {r["loan_id"] for r in records} | set(forgets):
            con.execute("DELETE FROM loan_schedule WHERE loan_id = ? AND batch = ?", (lid, batch))
            con.execute("DELETE FROM loan_terms WHERE loan_id = ? AND batch = ?", (lid, batch))
        for r in records:
            con.execute(
                "INSERT INTO loan_terms (loan_id, batch, debt_status, loan_input_hash, terms_json, payment, balloon, maturity, "
                "reviewed_by, reviewed_at, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (r["loan_id"], batch, r["debt_status"], r["loan_input_hash"], json.dumps(r["terms"] or {}, sort_keys=True),
                 r["payment"], r["balloon"], r["maturity"], r["reviewed_by"], r["reviewed_at"], now))
            for row in r["schedule"]:
                con.execute(
                    "INSERT INTO loan_schedule (loan_id, batch, k, due_date, accrual_start, accrual_end, days, rate, "
                    "begin_balance, interest, principal, balloon, payment, end_balance, recorded_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (r["loan_id"], batch, row["k"], row["due"], row["accrual_start"], row["accrual_end"], row["days"],
                     row["rate"], row["begin"], row["interest"], row["principal"], row["balloon"], row["payment"],
                     row["end"], now))


def record_loan(db: Database, loan_id: str, batch: str, *, debt_status: str, loan_input_hash: str | None,
                terms: dict[str, Any] | None, payment: float | None, balloon: float | None, maturity: str | None,
                reviewed_by: str | None, reviewed_at: str | None, schedule: list[dict[str, Any]]) -> None:
    """One loan's terms and schedule in one batch (see store_loans)."""
    store_loans(db, batch, forgets=[], records=[dict(
        loan_id=loan_id, debt_status=debt_status, loan_input_hash=loan_input_hash, terms=terms, payment=payment,
        balloon=balloon, maturity=maturity, reviewed_by=reviewed_by, reviewed_at=reviewed_at, schedule=schedule)])


def forget_loan(db: Database, loan_id: str, batch: str) -> None:
    """Remove the stored terms and schedule of one loan in one batch (a run valued it without terms)."""
    store_loans(db, batch, records=[], forgets=[loan_id])


def read_loan(db: Database, loan_id: str) -> list[dict[str, Any]]:
    """Every batch recorded for the loan, newest first, each with its schedule rows."""
    with db.read() as con:
        heads = con.execute("SELECT * FROM loan_terms WHERE loan_id = ? ORDER BY recorded_at DESC, batch",
                            (loan_id,)).fetchall()
        out = []
        for h in heads:
            rows = con.execute("SELECT * FROM loan_schedule WHERE loan_id = ? AND batch = ? ORDER BY k",
                               (loan_id, h["batch"])).fetchall()
            d = dict(h)
            d["terms"] = json.loads(d.pop("terms_json") or "{}")
            d["schedule"] = [dict(r) for r in rows]
            out.append(d)
        return out


__all__ = ["read_loan", "record_loan"]
