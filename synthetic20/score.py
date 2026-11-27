"""Compare what the pipeline prepared and valued against the generator's truth, per loan.

Run: .venv/bin/python synthetic20/score.py  ->  synthetic20/findings.json and a printed table.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate as g  # noqa: E402

ROOT = HERE / "root"
DEDUCT = {"vacancy_loss", "credit_loss", "concessions"}


def months_between(start: date, end: date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def rel(a, b):
    if a is None or b in (None, 0):
        return None
    return a / b - 1


def score(lo: g.Loan) -> dict:
    L = lo.loan_id
    b = ROOT / "batches" / f"syn_{L}"
    run = HERE / "runs" / L
    out: dict = {"loan": L, "type": lo.ptype, "edge": lo.edge}
    prep = (run / "prepare.out").read_text() if (run / "prepare.out").exists() else ""
    out["prepare_exit"] = int(re.findall(r"prepare exit (\d+)", prep)[-1]) if "prepare exit" in prep else None
    if out["prepare_exit"]:
        out["prepare_error"] = [ln for ln in prep.splitlines() if ln.strip() and "prepare exit" not in ln][-3:]
    rep = b / "prepare" / L / "report.json"
    if rep.exists():
        r = json.loads(rep.read_text())
        out["warnings"] = Counter(w["code"] for w in r["warnings"])
        out["statement_period"] = r.get("statement_period")
        out["ttm"] = r.get("ttm")
        out["read"] = [(x.get("file"), x.get("kind"), x.get("used")) for x in r.get("read", [])]
    # rent roll
    rr = b / "rent_roll" / f"{L}.csv"
    if rr.exists():
        rows = list(csv.DictReader(rr.open()))
        if lo.suites:
            leased = [x for x in rows if x["tenant_name"].strip().upper() != "VACANT"]
            area = sum(float(x["area_sf"] or 0) for x in leased)
            def ann(x):
                v = float(x["rent_psf"] or 0)
                return {"psf_year": v * float(x["area_sf"] or 0), "psf_month": 12 * v * float(x["area_sf"] or 0),
                        "total_year": v, "total_month": 12 * v,
                        "kw_month": 12 * v * float(x.get("capacity_kw") or 0)}.get(x["rent_basis"], 0)
            rent = sum(ann(x) for x in leased)
            t = sum(s.area for s in lo.suites if s.tenant)
            tr = sum(s.area * s.rent_psf for s in lo.suites if s.tenant)
            out["rr"] = {"leased_sf": area, "true_leased_sf": t, "rent": round(rent), "true_rent": round(tr),
                         "rent_err": rel(rent, tr), "sf_err": rel(area, t), "rows": len(rows),
                         "nra": sum(float(x["area_sf"] or 0) for x in rows)}
        else:
            units = sum(float(x["unit_count"] or 0) for x in rows)
            occ = sum(float(x["occupied_units"] or 0) for x in rows)
            t_units = lo.unit_count
            t_occ = (sum(1 for u in lo.units if u.resident) if lo.units else sum(r["occupied"] for r in lo.mix))
            tx = getattr(lo, "truth_extra", {}).get("rent_roll")
            if tx:  # S23: non-revenue units set aside, parking spaces are not apartments
                t_units, t_occ = tx.get("rentable_units", tx["units"]), tx["occupied"]
            out["rr"] = {"units": units, "true_units": t_units, "occupied": occ, "true_occupied": t_occ,
                         "rows": len(rows), "unit_types": sorted({x["unit_type"] for x in rows})}
    # operations
    op = b / "operations" / f"{L}.csv"
    if op.exists():
        rows = list(csv.DictReader(op.open()))
        periods = sorted({(x["period_start"], x["period_end"]) for x in rows})
        ps, pe = periods[-1]
        sel = [x for x in rows if (x["period_start"], x["period_end"]) == (ps, pe)]
        rev = sum(float(x["amount"]) * (-1 if x["line_code"] in DEDUCT else 1) for x in sel
                  if x["section"] == "revenue")
        opex = sum(float(x["amount"]) for x in sel if x["section"] == "opex")
        s, e = date.fromisoformat(ps), date.fromisoformat(pe)
        t = g.totals(g.period_sum(lo, months_between(s, e)))
        out["ops"] = {"period": f"{ps}..{pe}", "periods": len(periods), "egi": round(rev), "true_egi": round(t["egi"]),
                      "opex": round(opex), "true_opex": round(t["opex"]), "noi": round(rev - opex),
                      "true_noi": round(t["noi"]), "noi_err": rel(rev - opex, t["noi"]),
                      "codes": sorted({x["line_code"] for x in sel}),
                      "occupancy_pct": sorted({x["occupancy_pct"] for x in sel})}
    # appraisal extract
    ex = ROOT / "properties" / L / "origination" / "appraisal_extract.json"
    if ex.exists() and lo.appraisal:
        d = json.loads(ex.read_text())
        v = lambda k: (d.get(k) or {}).get("value") if isinstance(d.get(k), dict) else d.get(k)  # noqa: E731
        a = lo.appraisal
        out["appraisal"] = {"value": v("value_as_is"), "true_value": a["value"], "cap": v("cap_rate"), "true_cap": a["cap"],
                            "eff": v("effective_date"), "true_eff": None if a.get("no_eff_date") else a["eff"].isoformat(),
                            "noi": v("noi"), "true_noi": a["noi"], "discount": v("discount_rate"),
                            "true_discount": a.get("discount")}
    # valuation
    vo = run / "value.out"
    if vo.exists():
        txt = vo.read_text()
        m = re.search(r"\{.*\}", txt, re.S)
        if m:
            try:
                j = json.loads(m.group(0))
                out["value"] = {k: j.get(k) for k in ("status", "value_reconciled", "value_low", "value_high", "n_fail",
                                                      "n_warn", "errors", "review_status")}
            except json.JSONDecodeError:
                out["value"] = {"raw": txt[-600:]}
        else:
            out["value"] = {"raw": txt[-600:]}
    bj = next((run / "value" / "bridge").glob("*.json"), None) if (run / "value" / "bridge").exists() else None
    if bj:
        e = json.loads(bj.read_text())
        out["flags"] = sorted({(f["rule_code"], f["severity"]) for f in e.get("flags", [])})
        out["approaches"] = {k: round(v["value"]) if isinstance(v, dict) and v.get("value") else v
                             for k, v in (e.get("approaches") or {}).items()} if isinstance(e.get("approaches"), dict) else None
    return out


def main() -> None:
    res = [score(lo) for lo in g.build()]
    (HERE / "findings.json").write_text(json.dumps(res, indent=1, default=str))
    for r in res:
        v = r.get("value", {})
        rr, ops, ap = r.get("rr", {}), r.get("ops", {}), r.get("appraisal", {})
        print(f"{r['loan']} {r['type']:12} prep={r.get('prepare_exit')} status={v.get('status')} "
              f"value={v.get('value_reconciled')} rr_rent_err={rr.get('rent_err')} sf_err={rr.get('sf_err')} "
              f"units={rr.get('units')}/{rr.get('true_units')} occ={rr.get('occupied')}/{rr.get('true_occupied')} "
              f"ops={ops.get('period')} noi_err={ops.get('noi_err')} "
              f"appr_value={ap.get('value')}/{ap.get('true_value')} eff={ap.get('eff')}/{ap.get('true_eff')}")


if __name__ == "__main__":
    main()
