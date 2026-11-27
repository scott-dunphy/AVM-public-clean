"""One loan's full history for the loan dashboard (2026-11-22, user): every operating statement column and line,
every rent roll with its tenants and what changed between rolls, every valuation run, and the analytics around them.

Read only, no AI: statements and rent rolls come from the document history in the app store
(``avm.store.history``), valuations from the registered batch runs (``valuations`` table) and the single-loan runs'
bridge JSON (``batches/{batch}/single/{loan}/{run}/bridge/{loan}.json``).  Collateral only: no loan terms.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from avm.contracts.enums import UNIT_KERNEL_TYPES, PropertyType
from avm.monitor.basis import basis_from_bridge
from avm.monitor.metrics import ACTUAL_BASES, _months_between, _rows, latest_per_date, trailing_12
from avm.store.db import Database
from avm.store.documents import DocumentStore, read_bytes, sha256_of


def _sf_kernel(property_type: Any) -> bool:
    """True for a leased (SF-kernel) type; False for a unit kernel, and for a type that cannot be read."""
    try:
        return PropertyType(property_type) not in UNIT_KERNEL_TYPES
    except ValueError:
        return False


def line_order(code: str, section: str | None) -> int:
    """Statement order: revenue lines, EGI, expense lines, total expenses, NOI, then the rest."""
    return {"egi": 1, "total_opex": 3, "noi": 4, "ncf": 6}.get(code) or {"revenue": 0, "opex": 2}.get(section or "", 5)


def _div(a: float | None, b: float | None) -> float | None:
    return a / b if a is not None and b not in (None, 0) else None


def rent_unit_month(annual_rent: float | None, occupied_units: float | None) -> float | None:
    """In-place rent per occupied unit per month.  None when the roll printed no rent or no units: a missing
    rent is not $0 a unit."""
    per_unit_year = _div(annual_rent, occupied_units)
    return None if per_unit_year is None else per_unit_year / 12


def _growth(new: float | None, old: float | None) -> float | None:
    return (new - old) / abs(old) if new is not None and old not in (None, 0) else None


# ---------------------------------------------------------------- operating statements


def statements(db: Database, loan_id: str, *, size_sf: float | None = None, units: int | None = None) -> dict[str, Any]:
    """Every statement file with all its columns and lines, the trailing-12 history by line, and ratios."""
    with db.read() as con:
        periods = _rows(con, "SELECT * FROM statement_periods WHERE loan_id = ? ORDER BY period_end, col", (loan_id,))
        lines = _rows(con, "SELECT * FROM statement_lines WHERE loan_id = ? ORDER BY file_sha256, line_no, col",
                      (loan_id,))
    by_file: dict[str, dict[str, Any]] = {}
    for p in periods:
        f = by_file.setdefault(p["file_sha256"], {"file_sha256": p["file_sha256"], "file_name": p["file_name"],
                                                   "recorded_at": p["recorded_at"], "periods": [], "lines": {}})
        f["periods"].append({k: p[k] for k in ("col", "label", "period_start", "period_end", "months", "basis", "egi",
                                               "opex", "noi", "noi_stated")})
    for ln in lines:
        f = by_file.get(ln["file_sha256"])
        if f is None:
            continue
        key = (ln["line_no"], ln["line_code"], ln["line_label"])
        row = f["lines"].setdefault(key, {"line_no": ln["line_no"], "line_code": ln["line_code"],
                                          "line_label": ln["line_label"], "section": ln["section"], "amounts": {}})
        row["amounts"][str(ln["col"])] = ln["amount"]
    files = []
    for f in sorted(by_file.values(), key=lambda f: max((p["period_end"] or "") for p in f["periods"]), reverse=True):
        f["periods"].sort(key=lambda p: (p["period_end"] or "", p["col"]))
        f["lines"] = sorted(f["lines"].values(), key=lambda r: r["line_no"])
        files.append(f)

    # trailing-12 history by line code (summed over the columns each trailing 12 is built from)
    t12 = trailing_12(periods)
    amounts: dict[tuple[str, Any], dict[str, float]] = {}
    for ln in lines:
        amounts.setdefault((ln["file_sha256"], ln["col"]), {})
        k = ln["line_code"]
        amounts[(ln["file_sha256"], ln["col"])][k] = amounts[(ln["file_sha256"], ln["col"])].get(k, 0.0) + (ln["amount"] or 0.0)
    sections = {ln["line_code"]: ln["section"] for ln in lines}
    by_code: dict[str, dict[str, float]] = {}
    for p in t12:
        for member in p.get("members") or []:
            for code, amt in amounts.get(tuple(member), {}).items():
                by_code.setdefault(code, {})
                by_code[code][p["period_end"]] = by_code[code].get(p["period_end"], 0.0) + amt
    ends = [p["period_end"] for p in t12]
    history = []
    for code, vals in by_code.items():
        last = ends[-1] if ends else None
        prior = next((e for e in reversed(ends) if last and _months_between(e, last) == 12), None)
        history.append({"line_code": code, "section": sections.get(code), "values": vals,
                        "latest": vals.get(last) if last else None,
                        "yoy": _growth(vals.get(last), vals.get(prior)) if prior else None})
    history.sort(key=lambda r: (line_order(r["line_code"], r["section"]), -(abs(r["latest"] or 0)), r["line_code"]))

    # the latest run of monthly actuals against the same months a year earlier, by line
    monthly: dict[int, dict[str, Any]] = {}
    for p in sorted(periods, key=lambda p: p.get("recorded_at") or ""):
        if p["basis"] in ACTUAL_BASES and p["months"] == 1 and p["period_end"]:
            monthly[_month_n(p["period_end"])] = p
    same = None
    if monthly:
        end, n = max(monthly), 0
        while n < 12 and end - n in monthly and end - n - 12 in monthly:
            n += 1
        if n >= 3:
            def total(last: int) -> dict[str, float]:
                out: dict[str, float] = {}
                for i in range(n):
                    p = monthly[last - i]
                    for code, amt in amounts.get((p["file_sha256"], p["col"]), {}).items():
                        out[code] = out.get(code, 0.0) + amt
                return out
            now, then = total(end), total(end - 12)
            same = {"months": n, "to": monthly[end]["period_end"], "year_earlier_to": monthly[end - 12]["period_end"]}
            for r in history:
                r["recent"], r["year_earlier"] = now.get(r["line_code"]), then.get(r["line_code"])
                r["recent_yoy"] = _growth(r["recent"], r["year_earlier"])

    # ratios per trailing 12
    ratios = []
    for p in t12:
        ratios.append({"period_end": p["period_end"], "source": p["source"], "noi": p["noi"], "egi": p["egi"],
                       "opex": p["opex"],
                       "noi_margin": _div(p["noi"], p["egi"]), "expense_ratio": _div(p["opex"], p["egi"]),
                       "egi_psf": _div(p["egi"], size_sf), "opex_psf": _div(p["opex"], size_sf),
                       "noi_psf": _div(p["noi"], size_sf),
                       "egi_unit": _div(p["egi"], units), "opex_unit": _div(p["opex"], units),
                       "noi_unit": _div(p["noi"], units)})
    for i, r in enumerate(ratios):
        prior = next((q for q in ratios[:i] if _months_between(q["period_end"], r["period_end"]) == 12), None)
        r["noi_yoy"] = _growth(r["noi"], prior["noi"]) if prior else None
        r["egi_yoy"] = _growth(r["egi"], prior["egi"]) if prior else None
        r["opex_yoy"] = _growth(r["opex"], prior["opex"]) if prior else None

    # budget vs actual: a budget column and an actual column for the same period and length
    actual = {(p["period_end"], p["months"]): p for p in periods if p["basis"] in ACTUAL_BASES and p["period_end"]}
    budget_vs_actual = []
    for p in periods:
        if p["basis"] == "budget" and p["period_end"] and (p["period_end"], p["months"]) in actual:
            a = actual[(p["period_end"], p["months"])]
            budget_vs_actual.append({"period_end": p["period_end"], "months": p["months"], "label": p["label"],
                                     "budget_noi": p["noi"], "actual_noi": a["noi"],
                                     "variance": _growth(a["noi"], p["noi"]),
                                     "budget_egi": p["egi"], "actual_egi": a["egi"],
                                     "budget_opex": p["opex"], "actual_opex": a["opex"]})
    return {"files": files, "trailing_12_ends": ends, "line_history": history, "same_months": same, "ratios": ratios,
            "budget_vs_actual": budget_vs_actual, "size_sf": size_sf, "units": units}


# ---------------------------------------------------------------- rent rolls


def _month_n(d: str) -> int:
    return int(d[:4]) * 12 + int(d[5:7]) - 1


def _years(a: str, b: str) -> float:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days / 365.25


def roll_stats(snapshot: dict[str, Any], tenants: list[dict[str, Any]]) -> dict[str, Any]:
    occ = [t for t in tenants if t.get("status") == "occupied"]
    paying = [t for t in occ if (t.get("rent_annual") or 0) > 0]
    rent = sum(t["rent_annual"] for t in paying)
    as_of = snapshot.get("as_of_date")
    dated = [t for t in paying if t.get("lease_exp") and as_of]
    walt = (sum(max(0.0, _years(as_of, t["lease_exp"])) * t["rent_annual"] for t in dated)
            / sum(t["rent_annual"] for t in dated)) if dated else None
    shares = sorted((t["rent_annual"] / rent for t in paying), reverse=True) if rent else []
    area = sum(t.get("area_sf") or 0 for t in occ)
    return {"tenants": len({(t.get("tenant_name") or "").strip().lower() for t in occ if t.get("tenant_name")}),
            "suites": len(tenants), "occupied_suites": len(occ), "vacant_suites": len(tenants) - len(occ),
            "walt_years": walt, "top_tenant_share": shares[0] if shares else None,
            "top5_share": sum(shares[:5]) if shares else None,
            "avg_rent_psf": _div(rent, area) if area else None, "rent_total": rent or None,
            "mtm_or_undated": len([t for t in paying if not t.get("lease_exp")])}


def _name(t: dict[str, Any]) -> str:
    return " ".join((t.get("tenant_name") or "").lower().split())


def roll_changes(prior: dict[str, Any], latest: dict[str, Any]) -> dict[str, Any]:
    """Tenant changes between two rent rolls (by tenant name as MetIQ read it)."""
    before = {_name(t): t for t in prior["tenants"] if t.get("status") == "occupied" and _name(t)}
    after = {_name(t): t for t in latest["tenants"] if t.get("status") == "occupied" and _name(t)}
    pick = lambda t: {k: t.get(k) for k in ("tenant_name", "suite_id", "area_sf", "rent_annual", "lease_exp")}  # noqa: E731
    rent_changed, extended = [], []
    for k in before.keys() & after.keys():
        b, a = before[k], after[k]
        if b.get("rent_annual") and a.get("rent_annual") and abs(a["rent_annual"] - b["rent_annual"]) > 0.5:
            rent_changed.append({"tenant_name": a.get("tenant_name"), "from": b["rent_annual"], "to": a["rent_annual"],
                                 "change": _growth(a["rent_annual"], b["rent_annual"])})
        if b.get("lease_exp") and a.get("lease_exp") and a["lease_exp"] > b["lease_exp"]:
            extended.append({"tenant_name": a.get("tenant_name"), "from": b["lease_exp"], "to": a["lease_exp"]})
    return {"from": prior["snapshot"]["as_of_date"], "to": latest["snapshot"]["as_of_date"],
            "new": [pick(after[k]) for k in sorted(after.keys() - before.keys())],
            "departed": [pick(before[k]) for k in sorted(before.keys() - after.keys())],
            "rent_changed": sorted(rent_changed, key=lambda r: r["change"] or 0),
            "extended": extended}


def rent_rolls(db: Database, loan_id: str) -> dict[str, Any]:
    with db.read() as con:
        snaps = _rows(con, "SELECT * FROM rent_roll_snapshots WHERE loan_id = ? ORDER BY as_of_date", (loan_id,))
        tenants = _rows(con, "SELECT * FROM rent_roll_tenants WHERE loan_id = ? ORDER BY row_no", (loan_id,))
    snaps = latest_per_date(snaps)
    by_sha: dict[str, list[dict[str, Any]]] = {}
    for t in tenants:
        by_sha.setdefault(t["file_sha256"], []).append({k: v for k, v in t.items() if k not in ("loan_id",)})
    rolls = []
    for s in snaps:
        ts = by_sha.get(s["file_sha256"], [])
        snap = {k: v for k, v in s.items() if k != "loan_id"}
        snap["rent_psf_year"] = _div(s.get("inplace_rent_annual"), s.get("occupied_sf"))
        snap["rent_unit_month"] = rent_unit_month(s.get("inplace_rent_annual"), s.get("occupied_units"))
        rolls.append({"snapshot": snap, "stats": roll_stats(s, ts) if ts else None, "tenants": ts})
    changes = [roll_changes(rolls[i - 1], rolls[i]) for i in range(1, len(rolls))
               if rolls[i]["tenants"] and rolls[i - 1]["tenants"]]
    return {"rolls": list(reversed(rolls)), "changes": list(reversed(changes))}


# ---------------------------------------------------------------- valuations


def _stamp(text: str) -> str | None:
    """``20261121T191326Z`` (a run folder's UTC time) as ISO ``2026-11-21T19:13:26+00:00``."""
    from datetime import UTC, datetime

    try:
        return datetime.strptime(text[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC).isoformat()
    except ValueError:
        return None


def _single_runs(store: DocumentStore, loan_id: str, geo: Any = None) -> list[dict[str, Any]]:
    out = []
    for d in store.list("batches/"):
        parts = d.key.split("/")
        # batches/{batch}/single/{loan}/{run}/bridge/{loan}.json
        if len(parts) != 7 or parts[2] != "single" or parts[3] != loan_id or parts[5] != "bridge" \
                or parts[6] != f"{loan_id}.json":
            continue
        try:
            j = json.loads(read_bytes(store, d.key))
        except (OSError, ValueError):
            continue
        rec, ip, dcf = j.get("reconciliation") or {}, j.get("in_place") or {}, j.get("dcf") or {}
        appr = {a["approach"]: a.get("value") for a in rec.get("approaches") or []}
        out.append({"source": "single-loan run", "run": parts[4], "batch": parts[1],
                    "run_at": _stamp(parts[4].split("_", 1)[1]) if "_" in parts[4] else None,
                    "as_of": (j.get("meta") or {}).get("as_of"),
                    "value_reconciled": rec.get("value_rounded") or rec.get("value"),
                    "value_dcf": appr.get("dcf"), "value_cap": appr.get("cap"), "value_indexed": appr.get("index"),
                    "noi_in_place": ip.get("noi_in_place"), "noi_t12": ip.get("noi_t12"),
                    "cap_rate": ip.get("cap_rate"), "discount_rate": dcf.get("discount_rate"),
                    "exit_cap_rate": dcf.get("exit_cap"), "occupancy": ip.get("occupancy"),
                    "quantity": ip.get("quantity"),
                    "property_type": ((j.get("inputs") or {}).get("property") or {}).get("property_type"),
                    "n_flags": len(j.get("flags") or []),
                    "workbook_url": f"/files/{parts[1]}/single/{loan_id}/{parts[4]}/{loan_id}.xlsx",
                    "cbsa_code": ((j.get("inputs") or {}).get("property") or {}).get("cbsa_code"),
                    "basis": (b := _safe_basis(j, geo)), "basis_note": None if b else UNREADABLE_NOTE,
                    **_run_record(store, "/".join(parts[:5]))})
    return out


UNREADABLE_NOTE = "This run's bridge JSON could not be read, so its assumptions are not shown."


def _run_record(store: DocumentStore, run_key: str) -> dict[str, Any]:
    """A single run's own record (``run.json``, 2026-11-27): its label, the input version it valued and the settings
    asked for.  Empty fields for a run written before the record existed."""
    try:
        rec = json.loads(read_bytes(store, f"{run_key}/run.json"))
    except (OSError, ValueError):
        rec = {}
    iv = rec.get("input_version") or {}
    return {"label": rec.get("label"), "input_version_seq": iv.get("seq"), "settings": rec.get("settings")}


def _safe_basis(j: dict[str, Any], geo: Any) -> dict[str, Any] | None:
    """The valuation's basis; display only, so a bridge file this code cannot read shows no basis, never fails the page."""
    try:
        return basis_from_bridge(j, geo)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _batch_basis(db: Database, store: DocumentStore, run_id: int, loan_id: str, geo: Any) -> tuple[dict | None, str | None]:
    """A batch run's basis from its bridge JSON, only while that file is still the one the run wrote.  The file is
    ``batches/{label}/output/bridge/{loan}.json``, which a later run replaces: a replaced file is not this run's."""
    with db.read() as con:
        rf = con.execute("SELECT path, sha256 FROM run_files WHERE run_id = ? AND loan_id = ? AND kind = 'valuation_json'",
                         (run_id, loan_id)).fetchone()
    if rf is None:
        return None, "No bridge JSON was recorded for this run, so its assumptions are not shown."
    path, sha = rf[0], rf[1]
    try:
        cur = sha256_of(store, path)
    except OSError:
        cur = None
    if cur is None:
        return None, "This run's bridge JSON is no longer on file, so its assumptions are not shown."
    if cur != sha:
        return None, ("A later run replaced this loan's bridge JSON, so this run's assumptions are not kept. "
                      "The run's value and figures above are unchanged.")
    try:
        j = json.loads(read_bytes(store, path))
    except (OSError, ValueError):
        return None, "This run's bridge JSON could not be read, so its assumptions are not shown."
    b = _safe_basis(j, geo)
    return b, None if b else UNREADABLE_NOTE


def loan(db: Database, loan_id: str) -> dict[str, Any]:
    """The loan's terms and forecast schedule for each batch that recorded one (newest first)."""
    from avm.store.loan_records import read_loan

    return {"loan_id": loan_id, "batches": read_loan(db, loan_id)}


def valuations(db: Database, store: DocumentStore, loan_id: str, geo: Any = None) -> dict[str, Any]:
    """Every valuation of the collateral.  No loan terms (balance, LTV, debt yield): collateral only for now
    (2026-11-22, user: "we just need to value collateral for now and ignore loan terms").  Each run carries its
    ``basis`` (what it used, ``avm.monitor.basis``) or the ``basis_note`` saying why it is not kept."""
    with db.read() as con:
        rows = _rows(con, "SELECT v.*, r.started_at, b.label AS batch FROM valuations v JOIN runs r ON r.id = v.run_id "
                          "JOIN batches b ON b.id = r.batch_id WHERE v.loan_id = ?", (loan_id,))
    out = []
    for v in rows:
        j = json.loads(v["row_json"] or "{}")
        basis, note = _batch_basis(db, store, v["run_id"], loan_id, geo)
        out.append({"source": "batch run", "run": v["run_id"], "batch": v["batch"], "run_at": v["started_at"],
                    "cbsa_code": j.get("cbsa_code"), "basis": basis, "basis_note": note,
                    "as_of": v["as_of"], "status": v["status"],
                    "value_reconciled": v["value_reconciled"], "value_low": v["value_low"], "value_high": v["value_high"],
                    "value_dcf": v["value_dcf"], "value_cap": v["value_cap"], "value_indexed": v["value_indexed"],
                    "noi_in_place": j.get("noi_in_place"), "noi_t12": j.get("noi_t12"),
                    "cap_rate": j.get("cap_rate_in_place"), "discount_rate": j.get("discount_rate"),
                    "exit_cap_rate": j.get("exit_cap_rate"), "occupancy": j.get("occupancy"),
                    "n_flags": (v["n_fail"] or 0) + (v["n_warn"] or 0),
                    "value_psf": j.get("value_psf"),
                    "run_url": f"/batches/{v['batch']}?run={v['run_id']}"})
    out += _single_runs(store, loan_id, geo)
    for r in out:
        val, noi = r.get("value_reconciled"), r.get("noi_t12") or r.get("noi_in_place")
        r["implied_cap"] = _div(noi, val)
        # a single run's "quantity" is SF for a leased type and units for a unit kernel: $/SF comes from it only for a
        # leased type (SF-kernel types), so $/unit never lands in the $/SF column.  Otherwise blank.
        if r.get("value_psf") is None and r.get("quantity") and _sf_kernel(r.get("property_type")):
            r["value_psf"] = _div(val, r["quantity"])
    out.sort(key=lambda r: (r.get("as_of") or "", r.get("run_at") or ""))
    for i, r in enumerate(out):
        prev = out[i - 1] if i else None
        r["change_vs_previous"] = _growth(r.get("value_reconciled"), prev.get("value_reconciled")) if prev else None
    return {"runs": list(reversed(out))}


__all__ = ["rent_rolls", "roll_changes", "roll_stats", "statements", "valuations"]
