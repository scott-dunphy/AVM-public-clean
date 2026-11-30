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
from urllib.parse import quote

from avm.contracts.enums import UNIT_KERNEL_TYPES, PropertyType
from avm.monitor.basis import basis_from_bridge
from avm.monitor.metrics import (
    ACTUAL_BASES,
    _months_between,
    _pool_occupied_tenants,
    _psf_summary,
    _rows,
    _year_earlier,
    apply_hotel_ffe,
    latest_per_date,
    lease_rollover,
    trailing_12,
)
from avm.store.db import Database
from avm.store.documents import DocumentStore, read_bytes, sha256_of


def _sf_kernel(property_type: Any) -> bool:
    """True for a leased (SF-kernel) type; False for a unit kernel, and for a type that cannot be read."""
    try:
        return PropertyType(property_type) not in UNIT_KERNEL_TYPES
    except ValueError:
        return False


def line_order(code: str, section: str | None, *, hotel: bool = False) -> int:
    """Statement order: revenue lines, EGI, expense lines, total expenses, (EBITDA & FF&E reserve for hotels), NOI, then the rest."""
    if hotel:
        fixed = {"egi": 1, "total_opex": 3, "ebitda": 4, "reserves": 5, "noi": 6, "ncf": 8}
        if code in fixed:
            return fixed[code]
        return {"revenue": 0, "opex": 2}.get(section or "", 7)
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


def statements(db: Database, loan_id: str, *, size_sf: float | None = None, units: int | None = None,
               property_type: str | None = None) -> dict[str, Any]:
    """Every statement file with all its columns and lines, the trailing-12 history by line, and ratios.

    For hotels (``property_type == "hotel"``), FF&E / replacement reserves (``line_code == "reserves"``) are backed
    out of NOI so T-12 NOI, margins, ratios, and ``line_history`` reflect true Hotel NOI (USALI EBITDA less FF&E
    reserve), while preserving ``ebitda`` and ``ffe_reserve`` for transparency.
    """
    with db.read() as con:
        periods = _rows(con, "SELECT * FROM statement_periods WHERE loan_id = ? ORDER BY period_end, col", (loan_id,))
        lines = _rows(con, "SELECT * FROM statement_lines WHERE loan_id = ? ORDER BY file_sha256, line_no, col",
                      (loan_id,))
        if property_type is None:
            row_pt = con.execute("SELECT property_type FROM rent_roll_snapshots WHERE loan_id = ? "
                                 "ORDER BY as_of_date DESC LIMIT 1", (loan_id,)).fetchone()
            property_type = row_pt[0] if row_pt else None
    is_hotel = (property_type or "").lower() == "hotel"
    if is_hotel:
        periods = apply_hotel_ffe(periods, lines)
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
        if is_hotel:
            # Show USALI waterfall explicitly: EBITDA (before FF&E) -> FF&E reserve -> Hotel NOI (after FF&E)
            if p.get("ebitda") is not None:
                by_code.setdefault("ebitda", {})[p["period_end"]] = p["ebitda"]
                sections["ebitda"] = "summary"
            if p.get("ffe_reserve") is not None:
                by_code.setdefault("reserves", {})[p["period_end"]] = p["ffe_reserve"]
                sections["reserves"] = "capital"
            if p.get("noi") is not None:
                by_code.setdefault("noi", {})[p["period_end"]] = p["noi"]
                sections.setdefault("noi", "summary")
    ends = [p["period_end"] for p in t12]
    history = []
    for code, vals in by_code.items():
        last = ends[-1] if ends else None
        prior = next((e for e in reversed(ends) if last and _months_between(e, last) == 12), None)
        history.append({"line_code": code, "section": sections.get(code), "values": vals,
                        "latest": vals.get(last) if last else None,
                        "yoy": _growth(vals.get(last), vals.get(prior)) if prior else None})
    history.sort(key=lambda r: (line_order(r["line_code"], r["section"], hotel=is_hotel), -(abs(r["latest"] or 0)), r["line_code"]))

    # the latest run of monthly actuals against the same months a year earlier, by line
    monthly_map: dict[int, dict[str, Any]] = {}
    for p in sorted(periods, key=lambda p: p.get("recorded_at") or ""):
        if p["basis"] in ACTUAL_BASES and p["months"] == 1 and p["period_end"]:
            monthly_map[_month_n(p["period_end"])] = p
    same = None
    if monthly_map:
        end, n = max(monthly_map), 0
        while n < 12 and end - n in monthly_map and end - n - 12 in monthly_map:
            n += 1
        if n >= 3:
            def total(last: int) -> dict[str, float]:
                out: dict[str, float] = {}
                for i in range(n):
                    p = monthly_map[last - i]
                    for code, amt in amounts.get((p["file_sha256"], p["col"]), {}).items():
                        out[code] = out.get(code, 0.0) + amt
                    if is_hotel:
                        if p.get("ebitda") is not None:
                            out["ebitda"] = out.get("ebitda", 0.0) + p["ebitda"]
                        if p.get("noi") is not None:
                            out["noi"] = out.get("noi", 0.0) + p["noi"]
                return out
            now, then = total(end), total(end - 12)
            same = {"months": n, "to": monthly_map[end]["period_end"], "year_earlier_to": monthly_map[end - 12]["period_end"]}
            for r in history:
                r["recent"], r["year_earlier"] = now.get(r["line_code"]), then.get(r["line_code"])
                r["recent_yoy"] = _growth(r["recent"], r["year_earlier"])

    # ratios per trailing 12
    ratios = []
    for p in t12:
        row_r: dict[str, Any] = {
            "period_end": p["period_end"], "source": p["source"], "noi": p["noi"], "egi": p["egi"],
            "opex": p["opex"],
            "noi_margin": _div(p["noi"], p["egi"]), "expense_ratio": _div(p["opex"], p["egi"]),
            "egi_psf": _div(p["egi"], size_sf), "opex_psf": _div(p["opex"], size_sf),
            "noi_psf": _div(p["noi"], size_sf),
            "egi_unit": _div(p["egi"], units), "opex_unit": _div(p["opex"], units),
            "noi_unit": _div(p["noi"], units),
        }
        if is_hotel:
            row_r["ebitda"] = p.get("ebitda")
            row_r["ffe_reserve"] = p.get("ffe_reserve")
            row_r["ffe_pct_egi"] = _div(p.get("ffe_reserve"), p.get("egi"))
        ratios.append(row_r)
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
    hotel_ffe_missing = is_hotel and bool(t12) and any(p.get("ffe_reserve") is None for p in t12)
    return {"files": files, "trailing_12_ends": ends, "line_history": history, "same_months": same, "ratios": ratios,
            "budget_vs_actual": budget_vs_actual, "size_sf": size_sf, "units": units,
            "is_hotel": is_hotel, "hotel_ffe_missing": hotel_ffe_missing}


# ---------------------------------------------------------------- rent rolls


def _month_n(d: str) -> int:
    return int(d[:4]) * 12 + int(d[5:7]) - 1


def _years(a: str, b: str) -> float:
    return (date.fromisoformat(b[:10]) - date.fromisoformat(a[:10])).days / 365.25


def _safe_years(a: str | None, b: str | None) -> float | None:
    if not a or not b:
        return None
    try:
        return _years(a, b)
    except ValueError:
        return None


def roll_stats(snapshot: dict[str, Any], tenants: list[dict[str, Any]]) -> dict[str, Any]:
    occ = [t for t in tenants if t.get("status") == "occupied"]
    paying = [t for t in occ if (t.get("rent_annual") or 0) > 0]
    rent = sum(t["rent_annual"] for t in paying)
    as_of = snapshot.get("as_of_date")
    dated = [t for t in paying if t.get("lease_exp") and as_of and _safe_years(as_of, t["lease_exp"]) is not None]
    walt = (sum(max(0.0, _years(as_of, t["lease_exp"])) * t["rent_annual"] for t in dated)
            / sum(t["rent_annual"] for t in dated)) if dated else None
    # Pool paying suites by tenant name so multi-suite credit concentration is accurate
    pooled = [p for p in _pool_occupied_tenants(tenants) if (p.get("rent_annual") or 0) > 0]
    shares = sorted((p["rent_annual"] / rent for p in pooled), reverse=True) if rent else []
    area = sum(t.get("area_sf") or 0 for t in occ)
    vacant_sf = sum(t.get("area_sf") or 0 for t in tenants if t.get("status") != "occupied")

    # Area-weighted in-place vs market rent across matched occupied suites (shared helper with metrics.py)
    _ip_psf, wtd_market_psf, mtm_spread, wtd_inplace_psf_matched = _psf_summary(occ)

    expired_count = len([t for t in paying if t.get("lease_exp") and as_of and t["lease_exp"][:10] < as_of[:10]])
    return {"tenants": len({(t.get("tenant_name") or "").strip().lower() for t in occ if t.get("tenant_name")}),
            "suites": len(tenants), "occupied_suites": len(occ), "vacant_suites": len(tenants) - len(occ),
            "occupied_sf": area or None, "vacant_sf": vacant_sf or 0.0,
            "walt_years": walt, "top_tenant_share": shares[0] if shares else None,
            "top5_share": sum(shares[:5]) if shares else None,
            "top10_share": sum(shares[:10]) if shares else None,
            "avg_rent_psf": _div(rent, area) if area else None, "rent_total": rent or None,
            "wtd_market_psf": wtd_market_psf, "wtd_inplace_psf_matched": wtd_inplace_psf_matched,
            "mtm_spread": mtm_spread,
            "mtm_or_undated": len([t for t in paying if not t.get("lease_exp")]),
            "expired_count": expired_count}


def _name(t: dict[str, Any]) -> str:
    return " ".join((t.get("tenant_name") or "").lower().split())


def _pooled_by_name(tenants: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate occupied suites by normalized tenant name so multi-suite tenants never overwrite each other."""
    out: dict[str, dict[str, Any]] = {}
    for p in _pool_occupied_tenants(tenants):
        k = _name(p)
        if not k:
            continue
        out[k] = p
    return out


def _rollover_shift(prior: dict[str, Any], latest: dict[str, Any]) -> list[dict[str, Any]]:
    """Year-by-year comparison of rollover shares (rent, leased SF, and NRA) between two rent rolls."""
    pr = prior.get("rollover") or lease_rollover(prior["tenants"], prior["snapshot"]["as_of_date"])
    lr = latest.get("rollover") or lease_rollover(latest["tenants"], latest["snapshot"]["as_of_date"])
    p_by = {y["year"]: y for y in pr.get("by_year") or []}
    l_by = {y["year"]: y for y in lr.get("by_year") or []}
    years = sorted(set(p_by) | set(l_by))
    out = []
    for yr in years:
        p, l = p_by.get(yr) or {}, l_by.get(yr) or {}
        ps, ls = p.get("share") or 0.0, l.get("share") or 0.0
        psf, lsf = p.get("sf_share") or 0.0, l.get("sf_share") or 0.0
        pnra, lnra = p.get("sf_nra_share") or 0.0, l.get("sf_nra_share") or 0.0
        out.append({
            "year": yr,
            "prior_rent": p.get("rent") or 0.0, "latest_rent": l.get("rent") or 0.0,
            "prior_share": ps, "latest_share": ls, "delta_share": ls - ps,
            "prior_sf": p.get("sf") or 0.0, "latest_sf": l.get("sf") or 0.0,
            "prior_sf_share": psf, "latest_sf_share": lsf, "delta_sf_share": lsf - psf,
            "prior_sf_nra_share": pnra, "latest_sf_nra_share": lnra, "delta_sf_nra_share": lnra - pnra,
        })
    return out


def _suite_rows_by_tenant(tenants: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    by: dict[str, list[dict[str, Any]]] = {}
    for t in tenants:
        if t.get("status") != "occupied":
            continue
        k = _name(t)
        if not k:
            continue
        by.setdefault(k, []).append(t)
    return by


def roll_changes(prior: dict[str, Any], latest: dict[str, Any]) -> dict[str, Any]:
    """Tenant changes between two rent rolls, pooled by normalized tenant name so multi-suite moves are captured."""
    before = _pooled_by_name(prior["tenants"])
    after = _pooled_by_name(latest["tenants"])
    before_rows = _suite_rows_by_tenant(prior["tenants"])
    after_rows = _suite_rows_by_tenant(latest["tenants"])
    from_date = prior["snapshot"]["as_of_date"]
    to_date = latest["snapshot"]["as_of_date"]

    def pick(t: dict[str, Any]) -> dict[str, Any]:
        return {k: t.get(k) for k in ("tenant_name", "suite_id", "area_sf", "rent_annual", "rent_psf_year", "lease_exp")}

    new_keys = sorted(after.keys() - before.keys())
    dep_keys = sorted(before.keys() - after.keys())
    new_list = [pick(after[k]) for k in new_keys]
    dep_list = [pick(before[k]) for k in dep_keys]

    # Detect likely name formatting differences: a departed and new tenant occupying the exact same suite
    dep_by_suite: dict[str, list[dict[str, Any]]] = {}
    for k in dep_keys:
        for s in before[k].get("suites") or ():
            dep_by_suite.setdefault(s.lower(), []).append(before[k])
    possible_renames = []
    seen_pairs: set[tuple[str, str]] = set()
    for k in new_keys:
        nt = after[k]
        for s in nt.get("suites") or ():
            for dt in dep_by_suite.get(s.lower(), ()):
                pair_key = (_name(dt), _name(nt))
                if pair_key in seen_pairs:
                    continue
                seen_pairs.add(pair_key)
                possible_renames.append({
                    "suite_id": s,
                    "from_tenant": dt.get("tenant_name"),
                    "to_tenant": nt.get("tenant_name"),
                    "from_rent": dt.get("rent_annual"),
                    "to_rent": nt.get("rent_annual"),
                })

    rent_changed, extended, shortened, area_changed = [], [], [], []
    existing_rent_delta = 0.0
    expansion_sf = 0.0
    contraction_sf = 0.0
    for k in sorted(before.keys() & after.keys()):
        b, a = before[k], after[k]
        b_rent, a_rent = b.get("rent_annual") or 0.0, a.get("rent_annual") or 0.0
        existing_rent_delta += a_rent - b_rent
        if b_rent > 0 and a_rent > 0 and abs(a_rent - b_rent) > 0.5:
            rent_changed.append({
                "tenant_name": a.get("tenant_name"), "suite_id": a.get("suite_id"), "area_sf": a.get("area_sf"),
                "from": b_rent, "to": a_rent, "delta": a_rent - b_rent,
                "change": _growth(a_rent, b_rent),
                "from_psf": b.get("rent_psf_year"), "to_psf": a.get("rent_psf_year"),
            })
        # Check per-suite expiry changes first (catches renewing an earlier-expiring suite on multi-suite tenants)
        b_by_s = {str(r["suite_id"]).strip().lower(): r for r in before_rows.get(k, ()) if r.get("suite_id") not in (None, "")}
        a_by_s = {str(r["suite_id"]).strip().lower(): r for r in after_rows.get(k, ()) if r.get("suite_id") not in (None, "")}
        shared_suites = sorted(b_by_s.keys() & a_by_s.keys())
        suite_ext = False
        suite_short = False
        for sid in shared_suites:
            br, ar = b_by_s[sid], a_by_s[sid]
            be, ae = br.get("lease_exp"), ar.get("lease_exp")
            if be and ae and ae > be:
                suite_ext = True
                br_rent, ar_rent = br.get("rent_annual") or 0.0, ar.get("rent_annual") or 0.0
                br_psf = br.get("rent_psf_year") or _div(br_rent, br.get("area_sf"))
                ar_psf = ar.get("rent_psf_year") or _div(ar_rent, ar.get("area_sf"))
                spread = _growth(ar_psf, br_psf) if (br_psf and ar_psf) else _growth(ar_rent, br_rent)
                extended.append({
                    "tenant_name": a.get("tenant_name"), "suite_id": ar.get("suite_id"), "area_sf": ar.get("area_sf"),
                    "from": be, "to": ae, "rent_from": br_rent, "rent_to": ar_rent,
                    "psf_from": br_psf, "psf_to": ar_psf, "rent_spread": spread,
                })
            elif be and ae and ae < be:
                suite_short = True
                shortened.append({
                    "tenant_name": a.get("tenant_name"), "suite_id": ar.get("suite_id"), "area_sf": ar.get("area_sf"),
                    "from": be, "to": ae,
                })
        if not shared_suites:
            b_exp = b.get("lease_exp_max") or b.get("lease_exp")
            a_exp = a.get("lease_exp_max") or a.get("lease_exp")
            if b_exp and a_exp and a_exp > b_exp:
                psf_from, psf_to = b.get("rent_psf_year"), a.get("rent_psf_year")
                spread = _growth(psf_to, psf_from) if (psf_from and psf_to) else _growth(a_rent, b_rent)
                extended.append({
                    "tenant_name": a.get("tenant_name"), "suite_id": a.get("suite_id"), "area_sf": a.get("area_sf"),
                    "from": b_exp, "to": a_exp, "rent_from": b_rent, "rent_to": a_rent,
                    "psf_from": psf_from, "psf_to": psf_to, "rent_spread": spread,
                })
            elif b_exp and a_exp and a_exp < b_exp:
                shortened.append({
                    "tenant_name": a.get("tenant_name"), "suite_id": a.get("suite_id"), "area_sf": a.get("area_sf"),
                    "from": b_exp, "to": a_exp,
                })
        elif not suite_ext and not suite_short:
            # Also capture extension when a tenant relocates/expands into new suite IDs with a later max expiry
            b_exp = b.get("lease_exp_max") or b.get("lease_exp")
            a_exp = a.get("lease_exp_max") or a.get("lease_exp")
            if b_exp and a_exp and a_exp > b_exp:
                psf_from, psf_to = b.get("rent_psf_year"), a.get("rent_psf_year")
                spread = _growth(psf_to, psf_from) if (psf_from and psf_to) else _growth(a_rent, b_rent)
                extended.append({
                    "tenant_name": a.get("tenant_name"), "suite_id": a.get("suite_id"), "area_sf": a.get("area_sf"),
                    "from": b_exp, "to": a_exp, "rent_from": b_rent, "rent_to": a_rent,
                    "psf_from": psf_from, "psf_to": psf_to, "rent_spread": spread,
                })
        b_sf, a_sf = b.get("area_sf"), a.get("area_sf")
        if b_sf is not None and a_sf is not None and abs(a_sf - b_sf) > 0.5:
            dsf = a_sf - b_sf
            if dsf > 0:
                expansion_sf += dsf
            else:
                contraction_sf += abs(dsf)
            area_changed.append({
                "tenant_name": a.get("tenant_name"),
                "kind": "expansion" if dsf > 0 else "contraction",
                "suite_from": b.get("suite_id"), "suite_to": a.get("suite_id"),
                "from_sf": b_sf, "to_sf": a_sf, "delta_sf": dsf,
                "rent_delta": a_rent - b_rent,
            })

    new_sf = sum((after[k].get("area_sf") or 0.0) for k in new_keys)
    dep_sf = sum((before[k].get("area_sf") or 0.0) for k in dep_keys)
    new_rent = sum((after[k].get("rent_annual") or 0.0) for k in new_keys)
    dep_rent = sum((before[k].get("rent_annual") or 0.0) for k in dep_keys)

    # Suite-level scheduled expirations between from_date and to_date -> accurate retention rate
    exp_rent = exp_sf = ren_rent = ren_sf = 0.0
    for k, rows_k in before_rows.items():
        after_suites = {s.lower() for s in (after[k].get("suites") or ())} if k in after else set()
        b_total_sf = before[k].get("area_sf") or 0.0
        a_total_sf = after[k].get("area_sf") or 0.0 if k in after else 0.0
        for row in rows_k:
            r_exp = row.get("lease_exp")
            if not (r_exp and from_date and to_date and from_date[:10] < r_exp[:10] <= to_date[:10]):
                continue
            br = row.get("rent_annual") or 0.0
            bs = row.get("area_sf") or 0.0
            exp_rent += br
            exp_sf += bs
            if k not in after:
                continue
            sid = str(row["suite_id"]).strip().lower() if row.get("suite_id") not in (None, "") else ""
            # Suite retained if same suite ID still leased by tenant, or (no suite ID / relocated) without net contraction
            if (sid and sid in after_suites) or (not sid) or (b_total_sf > 0 and a_total_sf >= b_total_sf - 0.5):
                ren_rent += br
                ren_sf += bs

    summary = {
        "new_sf": new_sf, "departed_sf": dep_sf,
        "expansion_sf": expansion_sf, "contraction_sf": contraction_sf,
        "net_absorption_sf": new_sf + expansion_sf - dep_sf - contraction_sf,
        "new_rent": new_rent, "departed_rent": dep_rent,
        "existing_rent_delta": existing_rent_delta,
        "net_rent_delta": new_rent - dep_rent + existing_rent_delta,
        "expiring_in_window_rent": exp_rent, "renewed_in_window_rent": ren_rent,
        "retention_rate_rent": _div(ren_rent, exp_rent) if exp_rent > 0 else None,
        "expiring_in_window_sf": exp_sf, "renewed_in_window_sf": ren_sf,
        "retention_rate_sf": _div(ren_sf, exp_sf) if exp_sf > 0 else None,
    }
    area_changed.sort(key=lambda r: -abs(r["delta_sf"]))
    return {"from": from_date, "to": to_date,
            "new": new_list,
            "departed": dep_list,
            "rent_changed": sorted(rent_changed, key=lambda r: r["change"] or 0),
            "extended": extended,
            "shortened": shortened,
            "area_changed": area_changed,
            "possible_renames": possible_renames,
            "summary": summary,
            "rollover_shift": _rollover_shift(prior, latest)}


def rent_rolls(db: Database, loan_id: str, *, from_date: str | None = None, to_date: str | None = None) -> dict[str, Any]:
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
        rolls.append({"snapshot": snap,
                      "stats": roll_stats(s, ts) if ts else None,
                      "rollover": lease_rollover(ts, s["as_of_date"]) if ts else None,
                      "tenants": ts})
    changes = [roll_changes(rolls[i - 1], rolls[i]) for i in range(1, len(rolls))
               if rolls[i]["tenants"] and rolls[i - 1]["tenants"]]

    # Selected period-pair comparison (defaults to Latest vs ~12m earlier / previous roll with tenants)
    comparison = None
    with_tenants = [r for r in rolls if r["tenants"]]
    if len(with_tenants) >= 2:
        by_date = {r["snapshot"]["as_of_date"]: r for r in with_tenants}
        if from_date in by_date and to_date in by_date and from_date != to_date:
            a_roll, b_roll = by_date[from_date], by_date[to_date]
            if a_roll["snapshot"]["as_of_date"] > b_roll["snapshot"]["as_of_date"]:
                a_roll, b_roll = b_roll, a_roll
            comparison = roll_changes(a_roll, b_roll)
        else:
            pts = [{"as_of_date": r["snapshot"]["as_of_date"], "roll": r} for r in with_tenants]
            latest_pt, prior_pt = _year_earlier(pts, "as_of_date")
            if latest_pt and prior_pt:
                comparison = roll_changes(prior_pt["roll"], latest_pt["roll"])

    return {"rolls": list(reversed(rolls)), "changes": list(reversed(changes)), "comparison": comparison}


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


def loan_summary(db: Database, loan_id: str) -> dict[str, Any] | None:
    """Latest recorded loan terms summary for header/rollover maturity overlays."""
    from avm.store.loan_records import read_loan

    batches = read_loan(db, loan_id)
    if not batches:
        return None
    b = batches[0]
    t = b.get("terms") or {}

    def _tv(k: str) -> Any:
        v = t.get(k)
        return v.get("value") if isinstance(v, dict) else v

    sched = b.get("schedule") or []
    begin_bal = sched[0].get("begin_balance") if sched else None
    upb = _tv("current_balance")
    if upb is None:
        upb = _tv("original_balance")
    if upb is None:
        upb = begin_bal
    # Annualized debt service: sum of first 12 scheduled payments (excluding final balloon);
    # for schedules shorter than 12 periods, annualize by actual accrual days (or level payment * 12).
    ann_ds = None
    if sched:
        first12 = sched[:12]
        reg = sum((r.get("interest") or 0.0) + (r.get("principal") or 0.0) for r in first12)
        if reg > 0:
            if len(first12) == 12:
                ann_ds = reg
            else:
                total_days = sum(r.get("days") or 0 for r in first12)
                if total_days > 0:
                    ann_ds = reg * (365.25 / total_days)
                elif b.get("payment"):
                    ann_ds = float(b["payment"]) * 12.0
                else:
                    ann_ds = reg * (12.0 / len(first12))
    elif b.get("payment"):
        ann_ds = float(b["payment"]) * 12.0

    return {
        "batch": b.get("batch"),
        "debt_status": b.get("debt_status"),
        "maturity": b.get("maturity"),
        "note_rate": _tv("note_rate"),
        "payment": b.get("payment"),
        "balloon": b.get("balloon"),
        "balance": upb,
        "annual_debt_service": ann_ds,
        "reviewed_by": b.get("reviewed_by"),
    }


def _verified_pinned_wb(store: DocumentStore, all_keys: set[str], run_id: int, loan_id: str,
                        path: str, recorded_sha: str) -> str | None:
    """Return a run-pinned workbook URL only when the file is still present with its recorded SHA-256."""
    if path not in all_keys:
        return None
    try:
        if sha256_of(store, path) != recorded_sha:
            return None
    except OSError:
        return None
    return f"/api/runs/{run_id}/files/{quote(loan_id, safe='')}.xlsx"


def latest_valuations_map(db: Database, store: DocumentStore, *, loan_id: str | None = None) -> dict[str, dict[str, Any]]:
    """Latest valuation summary per loan across batch runs and single-loan runs.

    When ``loan_id`` is given, reads only that loan's database rows and single-run JSONs.
    """
    latest: dict[str, tuple[tuple[str, str, int], dict[str, Any]]] = {}

    def _consider(lid: str, rec: dict[str, Any], rank: tuple[str, str, int]) -> None:
        cur = latest.get(lid)
        if cur is None or rank > cur[0]:
            latest[lid] = (rank, rec)

    batch_docs = store.list("batches/")
    all_keys = {d.key for d in batch_docs}
    with db.read() as con:
        if loan_id is not None:
            rows = _rows(con, "SELECT v.loan_id, v.run_id, v.as_of, v.status, v.value_reconciled, v.row_json, "
                              "r.started_at, b.label AS batch "
                              "FROM valuations v JOIN runs r ON r.id = v.run_id JOIN batches b ON b.id = r.batch_id "
                              "WHERE v.loan_id = ?", (loan_id,))
            rf_rows = con.execute("SELECT run_id, loan_id, path, sha256 FROM run_files "
                                  "WHERE kind = 'workbook' AND loan_id = ?", (loan_id,)).fetchall()
            pinned_runs = {r[0] for r in con.execute("SELECT DISTINCT run_id FROM run_files")}
        else:
            rows = _rows(con, "SELECT v.loan_id, v.run_id, v.as_of, v.status, v.value_reconciled, v.row_json, "
                              "r.started_at, b.label AS batch "
                              "FROM valuations v JOIN runs r ON r.id = v.run_id JOIN batches b ON b.id = r.batch_id")
            rf_rows = con.execute("SELECT run_id, loan_id, path, sha256 FROM run_files WHERE kind = 'workbook'").fetchall()
            pinned_runs = {r[0] for r in con.execute("SELECT DISTINCT run_id FROM run_files")}
        wb_rec: dict[tuple[int, str], tuple[str, str]] = {(r[0], r[1]): (r[2], r[3]) for r in rf_rows}
    for v in rows:
        j = json.loads(v["row_json"] or "{}")
        val = v.get("value_reconciled")
        noi = j.get("noi_t12") or j.get("noi_in_place")
        lid, rid, batch = v["loan_id"], v["run_id"], v["batch"]
        rec_wb = wb_rec.get((rid, lid))
        if rec_wb is not None:
            wb_url = _verified_pinned_wb(store, all_keys, rid, lid, rec_wb[0], rec_wb[1])
        elif rid in pinned_runs:
            wb_url = None  # pinned run recorded no workbook for this loan
        else:
            cand = f"batches/{batch}/output/bridge/{lid}.xlsx"
            wb_url = f"/files/{quote(batch, safe='')}/bridge/{quote(lid, safe='')}.xlsx" if cand in all_keys else None
        _consider(lid, {
            "source": "batch run", "as_of": v.get("as_of"), "run_at": v.get("started_at"),
            "status": v.get("status"), "value_reconciled": val,
            "implied_cap": _div(noi, val), "workbook_url": wb_url,
            "run_url": f"/batches/{quote(batch, safe='')}?run={rid}",
        }, (v.get("as_of") or "", v.get("started_at") or "", int(rid)))

    # For single runs, only read the newest run folder per loan_id to stay fast
    newest_single: dict[str, tuple[str, list[str], str]] = {}
    for d in batch_docs:
        parts = d.key.split("/")
        if len(parts) != 7 or parts[2] != "single" or parts[5] != "bridge" or parts[6] != f"{parts[3]}.json":
            continue
        lid = parts[3]
        if loan_id is not None and lid != loan_id:
            continue
        stamp = _stamp(parts[4].split("_", 1)[1]) if "_" in parts[4] else ""
        prev = newest_single.get(lid)
        if prev is None or (stamp or parts[4]) > prev[0]:
            newest_single[lid] = (stamp or parts[4], parts, d.key)
    for lid, (_sk, parts, key) in newest_single.items():
        try:
            j = json.loads(read_bytes(store, key))
        except (OSError, ValueError):
            continue
        rec, ip = j.get("reconciliation") or {}, j.get("in_place") or {}
        val = rec.get("value_rounded") or rec.get("value")
        noi = ip.get("noi_t12") or ip.get("noi_in_place")
        inp_j = j.get("inputs") or {}
        if (inp_j.get("settings") or {}).get("cap_noi_net_of_reserves") and noi is not None:
            rr_val = ((inp_j.get("assumptions") or {}).get("reserve_rate") or {}).get("value")
            if rr_val is not None and ip.get("quantity"):
                noi = noi - rr_val * ip["quantity"]
        wb_key = f"{'/'.join(parts[:5])}/{lid}.xlsx"
        wb_url = (f"/files/{quote(parts[1], safe='')}/single/{quote(lid, safe='')}/{quote(parts[4], safe='')}/"
                  f"{quote(lid, safe='')}.xlsx") if wb_key in all_keys else None
        run_at = _stamp(parts[4].split("_", 1)[1]) if "_" in parts[4] else None
        as_of = (j.get("meta") or {}).get("as_of")
        _consider(lid, {
            "source": "single-loan run",
            "as_of": as_of,
            "run_at": run_at,
            "status": (j.get("meta") or {}).get("status"),
            "value_reconciled": val,
            "implied_cap": _div(noi, val),
            "workbook_url": wb_url,
            "run_url": None,
        }, (as_of or "", run_at or "", 0))
    return {lid: rec for lid, (_rank, rec) in latest.items()}


def latest_valuation(db: Database, store: DocumentStore, loan_id: str) -> dict[str, Any] | None:
    """Latest valuation summary for one loan."""
    return latest_valuations_map(db, store, loan_id=loan_id).get(loan_id)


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
        res_ded = (((r.get("basis") or {}).get("approaches") or {}).get("cap") or {}).get("reserves_deducted")
        if noi is not None and res_ded:
            noi = noi - res_ded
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


__all__ = ["latest_valuation", "latest_valuations_map", "loan", "loan_summary", "rent_rolls", "roll_changes", "roll_stats", "statements", "valuations"]
