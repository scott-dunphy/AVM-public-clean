"""Document history in the app store (migration 8): what each stored MetIQ read says, by loan and source file.

Tables: ``rent_roll_snapshots`` (one row per rent roll: as-of date, area, units, occupancy, in-place rent),
``rent_roll_tenants`` (one row per suite, leased property types only: not apartments, self storage or seniors),
``statement_periods`` (one row per dated statement column: EGI, opex, NOI), ``statement_lines`` (the lines of each
column), ``appraisal_facts`` (the appraisal's headline figures) and ``appraisal_mla`` (its market leasing assumptions,
one row per assumption and space type; migration 10).

``record_history`` is called after prepare with ``PrepareResult.history``.  The figures come from the stored reads
(each document is read once, ``avm.store.extracts``); recording a file again replaces that file's rows, and files no
longer uploaded keep theirs, so the history grows as statements and rent rolls are added.
"""

from __future__ import annotations

from typing import Any

from avm.store.db import Database, utc_now

SNAPSHOT_COLS = ("file_name", "as_of_date", "nra_sf", "total_sf", "occupied_sf", "unit_count", "occupied_units",
                 "occupancy", "inplace_rent_annual", "row_count")
TENANT_COLS = ("row_no", "suite_id", "tenant_name", "status", "space_type", "area_sf", "lease_start", "lease_exp",
               "rent_annual", "rent_psf_year", "recovery_structure", "recovery_type", "market_rent_psf_year")
PERIOD_COLS = ("file_name", "col", "label", "period_start", "period_end", "months", "basis", "egi", "opex", "noi")
APPRAISAL_COLS = ("file_name", "date_of_value", "appraiser", "value_as_is", "value_as_stabilized", "cap_rate",
                  "discount_rate", "exit_cap_rate", "noi", "egi", "total_opex", "occupancy", "nra_sf")

MLA_COLS = ("space_type_label", "space_type", "name", "value", "text", "unit", "page", "quote")


SCHEDULE_COLS = ("suite_id", "kind", "code", "start", "amount", "basis", "status", "page", "quote", "note")


def _insert(con: Any, table: str, cols: tuple[str, ...], values: tuple[Any, ...]) -> None:
    con.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", values)



def _record_mla_v2(con: Any, loan_id: str, m: dict[str, Any], now: str) -> dict[str, int]:
    """A v2 MLA read (migration 15): its profiles, terms (lease-year bounds, 0 = whole term) and assignments."""
    sha = m["file_sha256"]
    for table in ("appraisal_mla_profiles", "appraisal_mla_terms", "appraisal_mla_assignments"):
        con.execute(f"DELETE FROM {table} WHERE loan_id = ? AND file_sha256 = ?", (loan_id, sha))
    for p in m.get("profiles") or ():
        _insert(con, "appraisal_mla_profiles",
                ("loan_id", "file_sha256", "file_name", "profile_id", "label", "scope", "space_type", "basis", "floors",
                 "size_min_sf", "size_max_sf", "area_sf", "page", "quote", "recorded_at"),
                (loan_id, sha, m.get("file_name"), p["profile_id"], p.get("label") or "", p.get("scope") or "",
                 p.get("space_type") or "", p.get("basis") or "", ", ".join(p.get("floors") or ()),
                 p.get("size_min_sf"), p.get("size_max_sf"), p.get("area_sf"), p.get("page"), p.get("quote") or "", now))
    for t in m.get("terms") or ():
        _insert(con, "appraisal_mla_terms",
                ("loan_id", "file_sha256", "profile_id", "name", "from_year", "to_year", "value", "text", "unit", "page",
                 "quote", "recorded_at"),
                (loan_id, sha, t["profile_id"], t["name"], t.get("from_year") or 0, t.get("to_year") or 0, t.get("value"),
                 t.get("text") or "", t.get("unit") or "", t.get("page"), t.get("quote") or "", now))
    for i, a in enumerate(m.get("assignments") or (), start=1):
        _insert(con, "appraisal_mla_assignments",
                ("loan_id", "file_sha256", "row_no", "profile_id", "suite", "tenant", "area_sf", "floor", "vacant",
                 "at_expiry", "page", "quote", "recorded_at"),
                (loan_id, sha, i, a["profile_id"], a.get("suite") or "", a.get("tenant") or "", a.get("area_sf"),
                 a.get("floor") or "", int(bool(a.get("vacant"))), a.get("at_expiry") or "", a.get("page"),
                 a.get("quote") or "", now))
    return {"appraisal_mla_profiles": len(m.get("profiles") or ()), "appraisal_mla_terms": len(m.get("terms") or ()),
            "appraisal_mla_assignments": len(m.get("assignments") or ())}


def record_history(db: Database, loan_id: str, history: dict[str, Any]) -> dict[str, int]:
    """Write one prepare's history; returns rows written per table."""
    now = utc_now()
    n = {"rent_roll_snapshots": 0, "rent_roll_tenants": 0, "statement_periods": 0, "statement_lines": 0,
         "appraisal_facts": 0, "appraisal_mla": 0, "rent_schedule": 0}  # + the v2 MLA and match tables when written
    ptype = history.get("property_type")
    # the same file uploaded twice (two names, one sha256) is one document: its last entry is kept
    rolls = list({r["snapshot"]["file_sha256"]: r for r in history.get("rent_rolls") or []}.values())
    periods = list({(p["file_sha256"], p["col"]): p for p in history.get("statement_periods") or []}.values())
    with db.write() as con:
        for roll in rolls:
            s = roll["snapshot"]
            sha = s["file_sha256"]
            con.execute("DELETE FROM rent_roll_snapshots WHERE loan_id = ? AND file_sha256 = ?", (loan_id, sha))
            con.execute("DELETE FROM rent_roll_tenants WHERE loan_id = ? AND file_sha256 = ?", (loan_id, sha))
            _insert(con, "rent_roll_snapshots", ("loan_id", "file_sha256", "property_type", *SNAPSHOT_COLS, "recorded_at"),
                    (loan_id, sha, ptype, *(s.get(c) for c in SNAPSHOT_COLS), now))
            n["rent_roll_snapshots"] += 1
            tenants = list(roll.get("tenants") or [])
            if len({t.get("row_no") for t in tenants}) < len(tenants):  # the read's row numbers repeat: by position
                tenants = [dict(t, row_no=i) for i, t in enumerate(tenants, start=1)]
            for t in tenants:
                _insert(con, "rent_roll_tenants", ("loan_id", "file_sha256", "as_of_date", *TENANT_COLS),
                        (loan_id, sha, s.get("as_of_date"), *(t.get(c) for c in TENANT_COLS)))
                n["rent_roll_tenants"] += 1
        for sha in {p["file_sha256"] for p in periods}:
            con.execute("DELETE FROM statement_periods WHERE loan_id = ? AND file_sha256 = ?", (loan_id, sha))
            con.execute("DELETE FROM statement_lines WHERE loan_id = ? AND file_sha256 = ?", (loan_id, sha))
        for p in periods:
            _insert(con, "statement_periods", ("loan_id", "file_sha256", *PERIOD_COLS, "noi_stated", "recorded_at"),
                    (loan_id, p["file_sha256"], *(p.get(c) for c in PERIOD_COLS), int(bool(p.get("noi_stated"))), now))
            n["statement_periods"] += 1
            for i, ln in enumerate(p.get("lines") or [], start=1):
                _insert(con, "statement_lines", ("loan_id", "file_sha256", "col", "period_end", "months", "label", "line_no",
                                                 "line_code", "line_label", "section", "amount"),
                        (loan_id, p["file_sha256"], p["col"], p["period_end"], p["months"], p["label"], i, ln["line_code"],
                         ln["line_label"], ln["section"], ln["amount"]))
                n["statement_lines"] += 1
        a = history.get("appraisal")
        if a:
            con.execute("DELETE FROM appraisal_facts WHERE loan_id = ? AND file_sha256 = ?", (loan_id, a["file_sha256"]))
            _insert(con, "appraisal_facts", ("loan_id", "file_sha256", *APPRAISAL_COLS, "recorded_at"),
                    (loan_id, a["file_sha256"], *(a.get(c) for c in APPRAISAL_COLS), now))
            n["appraisal_facts"] += 1
        m = history.get("appraisal_mla")
        if m and ("profiles" in m or "terms" in m or "assignments" in m):
            n.update(_record_mla_v2(con, loan_id, m, now))
        elif m:  # a legacy (v1) read as before migration 15; a v2 read is never written here
            con.execute("DELETE FROM appraisal_mla WHERE loan_id = ? AND file_sha256 = ?", (loan_id, m["file_sha256"]))
            for e in m.get("entries") or ():
                _insert(con, "appraisal_mla", ("loan_id", "file_sha256", "file_name", *MLA_COLS, "recorded_at"),
                        (loan_id, m["file_sha256"], m.get("file_name"),
                         *(e.get(c) if c in ("value", "page") else (e.get(c) or "") for c in MLA_COLS), now))
                n["appraisal_mla"] += 1
        mt = history.get("mla_match")
        if mt:  # the rent-roll suites matched to the profiles (MetIQ's match read, or the loan package's)
            con.execute("DELETE FROM mla_matches WHERE loan_id = ? AND file_sha256 = ?", (loan_id, mt["file_sha256"]))
            for r in mt.get("rows") or ():
                _insert(con, "mla_matches", ("loan_id", "file_sha256", "suite_id", "profile_id", "status", "note",
                                             "source", "recorded_at"),
                        (loan_id, mt["file_sha256"], r["suite_id"], r.get("profile_id") or "", r["status"],
                         r.get("note") or "", mt.get("source") or "", now))
                n["mla_matches"] = n.get("mla_matches", 0) + 1
        rs = history.get("rent_schedule")
        if rs:  # the roll's printed steps and later lease ends (kind "lease_through", start = the date it runs to)
            con.execute("DELETE FROM rent_schedule WHERE loan_id = ? AND file_sha256 = ?", (loan_id, rs["file_sha256"]))
            for i, e in enumerate(rs.get("rows") or (), start=1):
                _insert(con, "rent_schedule", ("loan_id", "file_sha256", "file_name", "row_no", *SCHEDULE_COLS,
                                               "recorded_at"),
                        (loan_id, rs["file_sha256"], rs.get("file_name"), i,
                         *(e.get(c) if c in ("amount", "page") else (e.get(c) or "") for c in SCHEDULE_COLS), now))
                n["rent_schedule"] += 1
    return n


__all__ = ["record_history"]
