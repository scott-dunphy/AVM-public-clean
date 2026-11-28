"""Check an AVM loan package (avm.loan_package.v1) before saving it.

    python validate_package.py PACKAGE.json [--docs FOLDER]

1. Schema: validates against loan_package.schema.json (next to this script). Uses the jsonschema package when it is
   installed; otherwise checks the required keys only and says so.
2. Ids and dates: property.loan_id equals loan_id; every date YYYY-MM-DD.
3. Hashes (with --docs, the folder holding the documents): every documents[].sha256 must be the sha256 of a file in
   the folder, and every file in the folder (hidden files and .json files aside) must be listed. Catches a mistyped or invented hash.
4. Statement arithmetic, per period: revenue less deductions vs egi, expense lines vs total_opex, egi - total_opex vs
   noi. A printed total that includes capital lines (lc, ti, capex, reserves) is accepted and reported.
5. Rent roll totals: total SF, occupied SF / units and annual rent, to compare with the roll's printed totals.
6. rent_schedule (optional): every suite_id is a rent_roll suite (error); the rent step in force on as_of equals the
   row's rent (warning: the valuation then uses the row's rent); ambiguous steps counted (those suites keep the
   default rent and escalation).

7. Hotel (property_type hotel): the hotel section is there and there are no rent_roll rows; keys are not the square
   feet; each hotel period has a statement period with the same dates; keys x days x occupancy x ADR, the section's
   room revenue and the statement's base_rent agree within 2%.

Exit code 1 when a schema, id, date, hash or hotel check fails (fix the package). A total that does not tie is a warning:
keep the lines as printed and say so in notes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOL = 0.001  # 0.1% of the printed figure (plus 50 cents)
DEDUCTIONS = {"vacancy_loss", "credit_loss", "concessions"}
SUBTOTALS = {"egi", "total_opex", "noi", "ncf", "occupancy", "dscr"}
CAPITAL = {"ti", "lc", "capex", "reserves"}


def ties(printed: float, computed: float) -> bool:
    return abs(printed - computed) <= TOL * max(abs(printed), 1.0) + 0.5


def num(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def is_date(v) -> bool:
    try:
        date.fromisoformat(str(v))
        return len(str(v)) == 10
    except ValueError:
        return False


def check_subtype(ptype, subtype, schema: dict, where: str, errors: list[str]) -> None:
    """The subtype is one of the assumptions library's subtypes of the property type (schema x-property-subtypes)."""
    if not subtype:
        return
    allowed = (schema.get("x-property-subtypes") or {}).get(ptype or "", [])
    if subtype not in allowed:
        errors.append(f"{where} {subtype!r} is not a subtype of {ptype}: use one of {allowed} or leave it out")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("package")
    ap.add_argument("--docs", help="folder with the documents the package was made from")
    a = ap.parse_args()
    errors: list[str] = []
    warnings: list[str] = []
    pkg = json.loads(Path(a.package).read_text())

    # 1. schema
    schema = json.loads((HERE / "loan_package.schema.json").read_text())
    try:
        import jsonschema
    except ImportError:
        jsonschema = None
        warnings.append("jsonschema is not installed: only the required keys were checked (pip install jsonschema)")
    if jsonschema is not None:
        for e in sorted(jsonschema.Draft202012Validator(schema).iter_errors(pkg), key=lambda e: list(e.path))[:25]:
            errors.append(f"schema: {'/'.join(map(str, e.path)) or '(top)'}: {e.message[:200]}")
    else:
        for k in schema.get("required", []):
            if k not in pkg:
                errors.append(f"schema: missing {k}")
    if pkg.get("format") != "avm.loan_package.v1":
        errors.append('format must be "avm.loan_package.v1"')

    prop = pkg.get("property") or {}
    check_subtype(prop.get("property_type"), prop.get("subtype"), schema, "property.subtype", errors)

    # 1b. appraisal market leasing (MLA v2): profile ids unique, assignments name a profile, terms name a profile,
    # lease-year steps in order (2026-11-26)
    appr = pkg.get("appraisal") or {}
    ids: set[str] = set()
    for i, m in enumerate(appr.get("market_leasing") or []):
        pid = m.get("profile_id")
        if pid:
            if pid in ids:
                errors.append(f"appraisal.market_leasing[{i}]: profile_id {pid!r} given twice")
            ids.add(pid)
        elif not m.get("unit_type") or not m.get("recovery_structure"):
            errors.append(f"appraisal.market_leasing[{i}]: needs unit_type and recovery_structure, or a profile_id")
        for j, t in enumerate(m.get("terms") or []):
            fy, ty = t.get("from_year"), t.get("to_year")
            if fy is not None and ty is not None and fy > ty:
                errors.append(f"appraisal.market_leasing[{i}].terms[{j}]: from_year {fy} above to_year {ty}")
    for i, x in enumerate(appr.get("mla_assignments") or []):
        if x.get("profile_id") not in ids:
            errors.append(f"appraisal.mla_assignments[{i}]: profile_id {x.get('profile_id')!r} is not a market_leasing profile")
        if not x.get("suite_ids") and not x.get("tenant"):
            warnings.append(f"appraisal.mla_assignments[{i}]: no suite_ids or tenant: kept in the record only")

    # 2. ids and dates
    if (pkg.get("property") or {}).get("loan_id") != pkg.get("loan_id"):
        errors.append("property.loan_id must equal loan_id")
    if not is_date(pkg.get("as_of")):
        errors.append(f"as_of is not YYYY-MM-DD: {pkg.get('as_of')!r}")
    for i, r in enumerate(pkg.get("operations") or []):
        for k in ("period_start", "period_end"):
            if not is_date(r.get(k)):
                errors.append(f"operations[{i}].{k} is not YYYY-MM-DD: {r.get(k)!r}")
    for i, r in enumerate(pkg.get("rent_roll") or []):
        for k in ("lease_start", "lease_exp"):
            if r.get(k) is not None and not is_date(r[k]):
                errors.append(f"rent_roll[{i}].{k} is not YYYY-MM-DD: {r[k]!r}")

    # 3. hashes
    docs = pkg.get("documents") or []
    if a.docs:
        folder = Path(a.docs)
        found = {}
        for p in sorted(folder.rglob("*")):
            rel = p.relative_to(folder)
            if p.is_file() and not any(x.startswith(".") for x in rel.parts) and p.suffix.lower() != ".json":
                found[hashlib.sha256(p.read_bytes()).hexdigest()] = p.relative_to(folder).as_posix()
        listed = set()
        for d in docs:
            sha = d.get("sha256")
            if not sha:
                warnings.append(f"documents: {d.get('file_name')} has no sha256 (notes must say why)")
                continue
            listed.add(sha)
            if sha not in found:
                errors.append(f"documents: {d.get('file_name')}: sha256 {sha[:12]}... matches no file in {folder}")
            elif d.get("file_name") not in (found[sha], Path(found[sha]).name):
                warnings.append(f"documents: {d.get('file_name')}: its sha256 is the file {found[sha]}")
        for sha, rel in found.items():
            if sha not in listed:
                errors.append(f"documents: {rel} is in the folder but not listed (list every file, kind other "
                              "included)")
    elif any(not d.get("sha256") for d in docs):
        warnings.append("some documents have no sha256 and --docs was not given: hashes not checked")

    # 4. statement arithmetic
    periods: dict[tuple, list[dict]] = {}
    for r in pkg.get("operations") or []:
        periods.setdefault((r.get("period_start"), r.get("period_end"), r.get("period_type")), []).append(r)
    print(f"Statement periods: {len(periods)}")
    for (start, end, kind), rs in periods.items():
        sub = {r["line_code"]: num(r["amount"]) for r in rs if r.get("line_code") in SUBTOTALS}
        rev = sum((-num(r["amount"]) if r["line_code"] in DEDUCTIONS else num(r["amount"])) for r in rs
                  if r.get("section") == "revenue" and r["line_code"] not in SUBTOTALS)
        opex = sum(num(r["amount"]) for r in rs if r.get("section") == "opex" and r["line_code"] not in SUBTOTALS)
        cap = sum(num(r["amount"]) for r in rs if r.get("line_code") in CAPITAL)
        label = f"{start}..{end} {kind}"
        egi = sub.get("egi", rev)
        if "egi" in sub and not ties(sub["egi"], rev):
            warnings.append(f"{label}: revenue lines less deductions {rev:,.2f} vs printed egi {sub['egi']:,.2f}")
        tot = sub.get("total_opex", opex)
        if "total_opex" in sub and not ties(tot, opex):
            if cap and ties(tot, opex + cap):
                print(f"  {label}: printed total opex includes capital lines ({cap:,.2f}); the app takes them out")
                tot = opex
                if "noi" in sub:
                    sub["noi"] += abs(cap)
            else:
                warnings.append(f"{label}: expense lines {opex:,.2f} vs printed total_opex {tot:,.2f}")
        if "noi" in sub and not ties(sub["noi"], egi - tot):
            warnings.append(f"{label}: egi - total_opex {egi - tot:,.2f} vs printed noi {sub['noi']:,.2f}")
        print(f"  {label}: revenue {rev:,.0f}  opex {opex:,.0f}  NOI {egi - tot:,.0f}")

    # 4b. hotel (2026-11-27): rooms, never leases
    hotel, is_hotel = pkg.get("hotel"), prop.get("property_type") == "hotel"
    if is_hotel and not isinstance(hotel, dict):
        errors.append("hotel: a hotel package needs the hotel section (keys, occupancy or rooms sold, ADR, room "
                      "revenue by period)")
    if is_hotel and pkg.get("rent_roll"):
        errors.append("rent_roll: a hotel package has no rent roll rows (no tenant or placeholder rows)")
    if not is_hotel and hotel is not None:
        errors.append("hotel: only a hotel package (property_type hotel) has a hotel section")
    if not is_hotel and not pkg.get("rent_roll"):
        errors.append("rent_roll: at least one row is required")
    if not is_hotel and prop.get("nra_sf") in (None, 0):
        errors.append("property.nra_sf is required (only a hotel may leave it out)")
    if is_hotel and isinstance(hotel, dict):
        def fv(d, k):
            x = (d or {}).get(k)
            return num(x.get("value")) if isinstance(x, dict) and x.get("value") is not None else None

        keys = fv(hotel, "keys")
        if keys is None:
            errors.append("hotel.keys (room count) is missing")
        elif prop.get("nra_sf") is not None and abs(num(prop["nra_sf"]) - keys) < 0.5:
            errors.append(f"property.nra_sf {prop['nra_sf']} equals hotel.keys: a room count is not a square footage "
                          "(leave nra_sf out when no document prints the square feet)")
        hp = [x for x in hotel.get("periods") or [] if isinstance(x, dict)]
        if not hp:
            errors.append("hotel.periods is empty: one per statement period")
        print(f"Hotel: {keys:,.0f} keys, {len(hp)} period(s)" if keys is not None else "Hotel: keys missing")
        for x in hp:
            s_, e_ = x.get("period_start"), x.get("period_end")
            lab = f"hotel {s_}..{e_}"
            if not (is_date(s_) and is_date(e_)):
                errors.append(f"{lab}: period_start / period_end must be YYYY-MM-DD")
                continue
            days = (date.fromisoformat(s_) - date.fromisoformat(e_)).days * -1 + 1
            rs = next((v for (ps, pe, _k), v in periods.items() if ps == s_ and pe == e_), None)
            if rs is None:
                errors.append(f"{lab}: no operations period with the same dates")
            occ, sold, adr, rev = fv(x, "occupancy"), fv(x, "rooms_sold"), fv(x, "adr"), fv(x, "room_revenue")
            avail = fv(x, "rooms_available") or (keys * days if keys else None)
            if occ is None and sold is not None and avail:
                occ = sold / avail
            if adr is None and rev is not None and sold:
                adr = rev / sold
            if occ is None:
                errors.append(f"{lab}: give occupancy or rooms_sold (never an estimate)")
            elif not 0 < occ <= 1:
                errors.append(f"{lab}: occupancy {occ} must be a decimal between 0 and 1 (78.1% -> 0.781)")
            if adr is None:
                errors.append(f"{lab}: give adr, or room_revenue with rooms_sold")
            if rev is None:
                errors.append(f"{lab}: room_revenue is missing")
            stmt = None if rs is None else [num(r["amount"]) for r in rs
                                            if r.get("line_code") == "base_rent" and r.get("section") == "revenue"]
            if rs is not None and not stmt:
                errors.append(f"{lab}: the statement period has no base_rent row (rooms revenue is base_rent)")

            def apart(a_, b_):
                return abs(a_ - b_) > 0.02 * max(abs(a_), abs(b_), 1.0)

            if keys and occ and adr and rev is not None and apart(keys * days * occ * adr, rev):
                errors.append(f"{lab}: keys x days x occupancy x ADR = {keys * days * occ * adr:,.0f} but room_revenue "
                              f"is {rev:,.0f} (more than 2% apart)")
            if stmt and rev is not None and apart(sum(stmt), rev):
                errors.append(f"{lab}: room_revenue {rev:,.0f} but the statement's base_rent is {sum(stmt):,.0f} "
                              "(more than 2% apart)")
            if rs is not None and x.get("ffe_reserve") is None:
                warnings.append(f"{lab}: no ffe_reserve: the app uses its library reserve rate and flags the loan for "
                                "review; give the reserve when the statement prints one")
            if occ and adr and keys:
                print(f"  {lab}: occupancy {occ:.1%}, ADR {adr:,.2f}, room revenue {rev or 0:,.0f}")

    # 5. rent roll totals
    rows = pkg.get("rent_roll") or []
    units = [r for r in rows if r.get("unit_count")]
    if units:
        n = sum(num(r["unit_count"]) for r in units)
        occ = sum(num(r.get("occupied_units")) for r in units)
        print(f"Rent roll: {len(units)} unit types, {n:,.0f} units, {occ:,.0f} occupied, "
              f"{sum(num(r.get('area_sf')) for r in units):,.0f} SF")
    if rows and not units:
        total_sf = sum(num(r.get("area_sf")) for r in rows)
        occ_sf = sum(num(r.get("area_sf")) for r in rows if str(r.get("tenant_name", "")).upper() != "VACANT")
        annual = 0.0
        for r in rows:
            v, b, sf = r.get("rent_psf"), r.get("rent_basis"), num(r.get("area_sf"))
            if v is None:
                continue
            v = num(v)
            annual += {"psf_year": v * sf, "psf_month": v * sf * 12, "total_year": v, "total_month": v * 12}.get(b, 0)
        print(f"Rent roll: {len(rows)} suites, {total_sf:,.0f} SF, {occ_sf:,.0f} SF leased "
              f"({occ_sf / total_sf:.1%}), annual rent {annual:,.0f}" if total_sf else "Rent roll: no area")
        print("  compare these with the roll's printed totals")

    # 6. what the valuation needs (2026-11-23): ZIP for the CBSA, dated actual periods for the direct cap's trailing
    # 12, occupancy and a management fee line for the trailing-12 recovery ratio
    z = str(prop.get("zip") or "")
    if not (len(z) == 5 and z.isdigit()) and not (len(z) == 10 and z[:5].isdigit() and z[5] == "-" and z[6:].isdigit()):
        warnings.append(f"property.zip {z!r} is not a 5-digit ZIP (as text, leading zeros kept): the app finds the "
                        "CBSA (market) from it")
    as_of = str(pkg.get("as_of") or "")
    actual = [(s, e) for (s, e, k) in periods if k in (None, "actual")]
    if actual and is_date(as_of):
        latest = max(e for _, e in actual)
        y, m = int(as_of[:4]), int(as_of[5:7])
        if latest < f"{y - 1}-{m:02d}-{as_of[8:10]}":
            warnings.append(f"latest actual period ends {latest}, more than a year before as_of {as_of}: the direct "
                            "cap falls back to in-place NOI; include the newest statement columns (year-to-date, "
                            "monthly) if the documents have them")
    ops = pkg.get("operations") or []
    if ops and not any(r.get("occupancy_pct") is not None for r in ops):
        print("  note: no operations row has occupancy_pct: give each period's occupancy when the statement or rent "
              "roll states it (the trailing-12 recovery ratio is per occupied share)")
    if any(r.get("line_code") == "other_opex" and "manage" in str(r.get("line_label", "")).lower() for r in ops):
        warnings.append("a management fee line is coded other_opex: use management_fee (left out of the recovery "
                        "ratio, projected as a share of revenue)")
    if rows and not units:
        no_rent = [r.get("suite_id") for r in rows if str(r.get("tenant_name", "")).upper() != "VACANT"
                   and r.get("rent_psf") in (None, 0)]
        if no_rent:
            print(f"  note: {len(no_rent)} leased suite(s) with no rent ({', '.join(map(str, no_rent[:8]))}): fine when "
                  "the tenant's rent is printed on another of its suites (keep it there); otherwise check")
        later = [r.get("suite_id") for r in rows if is_date(as_of) and str(r.get("lease_start") or "") > as_of]
        if later:
            print(f"  note: {len(later)} lease(s) start after as_of ({', '.join(map(str, later[:8]))}): keep them as "
                  "printed with lease_start; put printed future rent steps in rent_schedule")

    # 7. printed rent schedules (2026-11-23)
    sched = pkg.get("rent_schedule") or {}
    if sched:
        by_id = {str(r.get("suite_id")): r for r in rows}
        steps = [x for x in sched.get("steps") or [] if isinstance(x, dict)]
        ends = [x for x in sched.get("lease_through") or [] if isinstance(x, dict)]
        for i, x in enumerate(steps + ends):
            if str(x.get("suite_id")) not in by_id:
                errors.append(f"rent_schedule entry {i}: suite_id {x.get('suite_id')!r} is not a rent_roll suite")
            for k in ("start", "through"):
                if k in x and not is_date(x[k]):
                    errors.append(f"rent_schedule entry {i}: {k} is not YYYY-MM-DD: {x[k]!r}")
        per_year = {"psf_year": (True, 1), "psf_month": (True, 12), "total_year": (False, 1), "total_month": (False, 12)}
        for sid, r in by_id.items():
            mine = sorted((x for x in steps if str(x.get("suite_id")) == sid and x.get("kind", "rent") == "rent"
                           and is_date(x.get("start")) and str(x["start"]) <= as_of), key=lambda x: x["start"])
            if not mine or r.get("rent_psf") in (None, 0) or r.get("rent_basis") not in per_year:
                continue
            sf = num(r.get("area_sf"))
            psf, k = per_year[r["rent_basis"]]
            cur = num(r["rent_psf"]) * k * (sf if psf else 1)
            psf2, k2 = per_year.get(mine[-1].get("basis"), (False, 0))
            step = num(mine[-1].get("amount")) * k2 * (sf if psf2 else 1)
            if cur and abs(step - cur) > 0.01 * cur:
                warnings.append(f"rent_schedule: suite {sid} step in force on {as_of} is {step:,.0f}/yr but the row's rent "
                                f"is {cur:,.0f}/yr: the valuation uses the row's rent and escalation, not the schedule")
        amb = sum(1 for x in steps + ends if x.get("status") == "ambiguous")
        print(f"Rent schedule: {len(steps)} step(s) for {len({x.get('suite_id') for x in steps})} suite(s), "
              f"{len(ends)} later lease end(s)" + (f"; {amb} ambiguous (default rent kept)" if amb else ""))

    for w in warnings:
        print(f"WARNING {w}")
    for e in errors:
        print(f"ERROR {e}")
    print("OK" if not errors else f"{len(errors)} error(s): fix the package before saving it")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
