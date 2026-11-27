"""Check AVM document JSONs (avm.document_read.v1) before saving them.

    python validate_document_read.py READ.json [READ.json ...] [--docs FOLDER]

1. Schema: validates against document_read.schema.json (next to this script), and `read` against the schema for its
   kind (`x-read-schemas`). Uses the jsonschema package when it is installed; otherwise checks the required keys only
   and says so.
2. Source (with --docs, the folder holding the documents): source.sha256 must be the sha256 of a file in the folder.
   Catches a mistyped or invented hash. Also reports documents in the folder that have no document JSON.
3. Per kind:
   - operating_statement: every line has one amount per period; per period, revenue lines vs egi, expense lines vs
     total_opex, egi - total_opex vs noi (a printed total that includes capital lines lc, ti, capex, reserves is
     accepted and reported);
   - rent_roll: units / SF / occupied / monthly rent totals, to compare with the roll's printed totals;
   - appraisal: field names not in `x-appraisal-fields`, and fields neither found nor listed in not_found; its `mla`
     (market leasing assumptions, optional) against `x-read-schemas.appraisal_mla`, with a count per space type;
   - rent roll `schedule` (printed rent and recovery schedules, optional) against `x-read-schemas.rent_schedule`:
     suite ids must be the read's rows; the rent step in force on the roll's date should equal the row's rent.

Exit code 1 when a schema, source or amount-count check fails (fix the JSON). A total that does not tie is a warning:
keep the lines as printed and say so in notes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOL = 0.001
DEDUCTIONS = {"vacancy_loss", "credit_loss", "concessions"}
SUBTOTALS = {"egi", "total_opex", "noi", "ncf", "occupancy", "dscr", "total_revenue", "gpr"}
CAPITAL = {"ti", "lc", "capex", "reserves"}


def ties(printed: float, computed: float) -> bool:
    return abs(printed - computed) <= TOL * max(abs(printed), 1.0) + 0.5


def num(v) -> float:
    """A figure as printed: "1,234", "(1,234)" and "-$1,234" all read; blank is 0."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    t = str(v or "").strip().replace(",", "").replace("$", "").replace(" ", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    try:
        return -float(t) if neg else float(t)
    except ValueError:
        return 0.0


def check_subtype(ptype, subtype, schema: dict, where: str, errors: list[str]) -> None:
    """The subtype is one of the assumptions library's subtypes of the property type (schema x-property-subtypes)."""
    if not subtype:
        return
    allowed = (schema.get("x-property-subtypes") or {}).get(ptype or "", [])
    if subtype not in allowed:
        errors.append(f"{where} {subtype!r} is not a subtype of {ptype}: use one of {allowed} or leave it out")


def folder_hashes(folder: Path) -> dict[str, str]:
    out = {}
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and not any(x.startswith(".") for x in rel.parts) and p.suffix.lower() != ".json":
            out[hashlib.sha256(p.read_bytes()).hexdigest()] = rel.as_posix()
    return out


def check_schema(doc: dict, schema: dict, errors: list[str], jsonschema) -> None:
    if jsonschema is None:
        for k in schema.get("required", []):
            if k not in doc:
                errors.append(f"schema: missing {k}")
        return
    top = {k: v for k, v in schema.items() if not k.startswith("x-")}
    for e in sorted(jsonschema.Draft202012Validator(top).iter_errors(doc), key=lambda e: list(e.path))[:25]:
        errors.append(f"schema: {'/'.join(map(str, e.path)) or '(top)'}: {e.message[:200]}")
    sub = schema.get("x-read-schemas", {}).get(doc.get("kind"))
    if sub and isinstance(doc.get("read"), dict):
        for e in sorted(jsonschema.Draft202012Validator(sub).iter_errors(doc["read"]), key=lambda e: list(e.path))[:25]:
            errors.append(f"schema: read/{'/'.join(map(str, e.path))}: {e.message[:200]}")
    mla = schema.get("x-read-schemas", {}).get("appraisal_mla")
    if mla and isinstance(doc.get("mla"), dict):
        for e in sorted(jsonschema.Draft202012Validator(mla).iter_errors(doc["mla"]), key=lambda e: list(e.path))[:25]:
            errors.append(f"schema: mla/{'/'.join(map(str, e.path))}: {e.message[:200]}")
    sch = schema.get("x-read-schemas", {}).get("rent_schedule")
    if sch and isinstance(doc.get("schedule"), dict):
        for e in sorted(jsonschema.Draft202012Validator(sch).iter_errors(doc["schedule"]),
                        key=lambda e: list(e.path))[:25]:
            errors.append(f"schema: schedule/{'/'.join(map(str, e.path))}: {e.message[:200]}")


def check_statement(read: dict, errors: list[str], warnings: list[str]) -> None:
    periods = read.get("periods") or []
    lines = read.get("lines") or []
    print(f"  {len(periods)} period(s), {len(lines)} line(s), scale {read.get('scale', 1)}")
    for i, ln in enumerate(lines):
        if len(ln.get("amounts") or []) != len(periods):
            errors.append(f"lines[{i}] {ln.get('label')!r}: {len(ln.get('amounts') or [])} amounts for "
                          f"{len(periods)} periods (one per period, null where blank)")
    for j, per in enumerate(periods):
        def amt(ln):
            a = ln.get("amounts") or []
            return num(a[j]) if j < len(a) and a[j] not in (None, "") else None

        sub = {ln["line_code"]: amt(ln) for ln in lines if ln.get("line_code") in SUBTOTALS and amt(ln) is not None}
        rev = opex = cap = 0.0
        in_opex = False
        for ln in lines:
            code, v = ln.get("line_code"), amt(ln)
            if code == "egi":
                in_opex = True
            if v is None or code in SUBTOTALS or code in ("other", "unmapped", None):
                continue
            if code in CAPITAL:
                cap += v
            elif in_opex:
                opex += v
            else:
                rev += -abs(v) if code in DEDUCTIONS else v
        label = per.get("label")
        egi = sub.get("egi", rev)
        if "egi" in sub and not ties(sub["egi"], rev):
            warnings.append(f"{label}: revenue lines {rev:,.2f} vs printed egi {sub['egi']:,.2f}")
        tot = sub.get("total_opex", opex)
        if "total_opex" in sub and not ties(tot, opex):
            if cap and ties(tot, opex + abs(cap)):
                print(f"  {label}: printed total opex includes capital lines ({cap:,.2f}); the app takes them out")
                tot = opex
            else:
                warnings.append(f"{label}: expense lines {opex:,.2f} vs printed total_opex {tot:,.2f}")
        if "noi" in sub and not ties(sub["noi"], egi - sub.get("total_opex", tot)):
            warnings.append(f"{label}: egi - total_opex {egi - sub.get('total_opex', tot):,.2f} vs printed noi "
                            f"{sub['noi']:,.2f}")
        print(f"  {label}: revenue {rev:,.0f}  opex {opex:,.0f}  capital {cap:,.0f}")
        if per.get("basis") in ("actual", "unknown") and not per.get("months") and not per.get("end_date"):
            warnings.append(f"{label}: no months and no end_date: the app cannot place this column in time, so it "
                            "cannot build the latest trailing 12 months from it (give them when the label, tab name "
                            "or page states them)")
    codes = {ln.get("line_code") for ln in lines}
    if "management_fee" not in codes and any(ln.get("line_code") == "other_opex" and "manage" in str(ln.get("label", "")).lower()
                                             for ln in lines):
        warnings.append("a management fee line is coded other_opex: use management_fee (it is left out of the "
                        "recovery ratio and projected as a share of revenue)")
    print("  (a line coded for a section it is not printed in shows up in these sums; check the line codes)")


def check_rent_roll(read: dict, as_of: str | None = None) -> None:
    rows = read.get("rows") or []
    occ = [r for r in rows if r.get("status") == "occupied"]
    units = sum(num(r.get("unit_count")) or 1 for r in rows if r.get("status") != "non_revenue")
    occ_units = sum(num(r.get("occupied_units")) or (num(r.get("unit_count")) or 1) for r in occ)
    sf = sum(num(r.get("area_sf")) for r in rows)
    occ_sf = sum(num(r.get("area_sf")) for r in occ)
    rent = sum(num(r.get("rent_monthly")) or num(r.get("rent_annual")) / 12 for r in occ)
    print(f"  {len(rows)} row(s): {units:,.0f} units, {occ_units:,.0f} occupied; {sf:,.0f} SF, {occ_sf:,.0f} SF "
          f"occupied; monthly rent {rent:,.0f}")
    print("  compare these with the roll's printed totals (and put the printed totals in `stated`)")
    no_rent = [r.get("suite_id") for r in occ if not num(r.get("rent_monthly")) and not num(r.get("rent_annual"))
               and not num(r.get("rent_psf_year"))]
    if no_rent:
        print(f"  note: {len(no_rent)} occupied row(s) with no rent ({', '.join(map(str, no_rent[:8]))}): fine when the "
              "roll prints the tenant's rent on another of its suites (keep it there, do not split it); otherwise "
              "check the rent column")
    if as_of:
        later = [r.get("suite_id") for r in rows if str(r.get("lease_start") or "") > as_of]
        if later:
            print(f"  note: {len(later)} lease(s) start after the roll's date ({', '.join(map(str, later[:8]))}): keep "
                  "them as printed (tenant, rent, lease_start); put printed future rent steps in `schedule`")


def check_schedule(doc: dict, errors: list[str], warnings: list[str]) -> None:
    """The rent roll's printed rent and recovery schedules (`schedule`, optional)."""
    sch = doc.get("schedule")
    if sch is None:
        return
    if doc.get("kind") != "rent_roll":
        errors.append("schedule: only a rent roll's document JSON carries rent schedules")
        return
    if not isinstance(sch, dict):
        errors.append("schedule must be an object: {\"found\": ..., \"note\": ..., \"charges\": [...], "
                      "\"lease_through\": [...]}")
        return
    rows = {str(r.get("suite_id")): r for r in (doc.get("read") or {}).get("rows") or [] if isinstance(r, dict)}
    charges = [c for c in sch.get("charges") or [] if isinstance(c, dict)]
    ends = [e for e in sch.get("lease_through") or [] if isinstance(e, dict)]
    if (charges or ends) and not sch.get("found"):
        errors.append("schedule: found is false but charges are given")
    for i, c in enumerate(charges + ends):
        bad = [x for x in c.get("suite_ids") or [] if str(x) not in rows]
        if bad:
            errors.append(f"schedule entry {i}: suite ids {bad} are not suite_id values of the read's rows")
    as_of = doc.get("as_of_date") or ""
    for sid, r in rows.items():
        rent = [c for c in charges if c.get("kind") == "rent" and c.get("suite_ids") == [sid]
                and c.get("basis") == "total_month" and str(c.get("start") or "") <= as_of]
        cur = num(r.get("rent_monthly")) or num(r.get("rent_annual")) / 12
        if rent and cur and as_of:
            step = num(max(rent, key=lambda c: c.get("start") or "").get("amount"))
            if abs(step - cur) > 0.01 * cur:
                warnings.append(f"schedule: suite {sid} step in force on {as_of} is {step:,.2f}/mo but the row's rent is "
                                f"{cur:,.2f}/mo (the valuation then uses the row's rent, not the schedule)")
    amb = sum(1 for c in charges + ends if c.get("status") == "ambiguous")
    print(f"  schedule: {len(charges)} charge(s), {len(ends)} later lease end(s)"
          + (f"; {amb} ambiguous (those suites keep the default rent and escalation)" if amb else ""))


def check_mla(doc: dict, errors: list[str], warnings: list[str]) -> None:
    """The appraisal's market leasing assumptions (`mla`, optional).  v4 shape (`profiles`, `terms`, `assignments`):
    profile ids unique, every term and assignment names a profile, each (profile, term, lease years) once, found and
    content agree.  Legacy shape (`assumptions`): each (space type, assumption) once.  Recorded as stated; nothing is
    computed."""
    mla = doc.get("mla")
    if mla is None:
        if doc.get("kind") == "appraisal":
            warnings.append("no `mla`: the appraisal's market leasing assumptions are not recorded (fine when the "
                            "report states none; then give {\"found\": false, \"profiles\": [], ...})")
        return
    if doc.get("kind") != "appraisal":
        errors.append("mla: only an appraisal's document JSON carries market leasing assumptions")
        return
    if not isinstance(mla, dict):
        errors.append("mla must be an object: {\"found\": ..., \"note\": ..., \"profiles\": [...], \"terms\": [...], "
                      "\"assignments\": [...]}")
        return
    if "profiles" not in mla and "terms" not in mla and "assignments" not in mla:
        check_mla_legacy(mla, errors)
        return
    profiles = [p for p in mla.get("profiles") or [] if isinstance(p, dict)]
    terms = [t for t in mla.get("terms") or [] if isinstance(t, dict)]
    assigns = [a for a in mla.get("assignments") or [] if isinstance(a, dict)]
    if (profiles or terms or assigns) and not mla.get("found"):
        errors.append("mla: found is false but profiles, terms or assignments are given")
    ids: dict[str, int] = {}
    for i, p in enumerate(profiles):
        pid = p.get("profile_id")
        if pid in ids:
            errors.append(f"mla.profiles[{i}]: profile_id {pid!r} given twice")
        ids[pid] = i
    seen: set[tuple] = set()
    for i, t in enumerate(terms):
        if t.get("profile_id") not in ids:
            errors.append(f"mla.terms[{i}]: {t.get('name')} names no profile {t.get('profile_id')!r}")
            continue
        k = (t.get("profile_id"), t.get("name"), t.get("from_year") or 0)
        if k in seen:
            errors.append(f"mla.terms[{i}]: {t.get('name')} for {t.get('profile_id')} given twice for the same lease years")
        seen.add(k)
    for i, a in enumerate(assigns):
        if a.get("profile_id") not in ids:
            errors.append(f"mla.assignments[{i}]: names no profile {a.get('profile_id')!r}")
    counts: dict[str, int] = {}
    for p in profiles:
        counts[str(p.get("label") or p.get("profile_id"))] = sum(1 for t in terms if t.get("profile_id") == p.get("profile_id"))
    print("  mla: " + (", ".join(f"{k} {v} term(s)" for k, v in counts.items()) if counts else "none stated")
          + f"; {len(assigns)} assignment(s)")


def check_mla_legacy(mla: dict, errors: list[str]) -> None:
    """The legacy shape (`assumptions`: one entry per space type and assumption)."""
    rows = [a for a in mla.get("assumptions") or [] if isinstance(a, dict)]
    if rows and not mla.get("found"):
        errors.append("mla: found is false but assumptions are given")
    seen: dict[tuple, int] = {}
    for i, a in enumerate(rows):
        k = (str(a.get("space_type_label") or "").strip(), a.get("name"))  # the app compares labels trimmed
        if k in seen:
            errors.append(f"mla.assumptions[{i}]: {k[1]} for {k[0] or 'the property'!r} given twice")
        seen[k] = i
    print("  mla (legacy shape): " + (f"{len(seen)} assumption(s)" if seen else "none stated"))


def check_appraisal(read: dict, schema: dict, warnings: list[str]) -> None:
    known = {f["name"] for f in schema.get("x-appraisal-fields", [])}
    found = [f.get("name") for f in read.get("fields") or []]
    for n in found:
        if n not in known:
            warnings.append(f"appraisal field {n!r} is not one the app reads (see x-appraisal-fields)")
    missing = known - set(found) - set(read.get("not_found") or [])
    if missing:
        warnings.append(f"{len(missing)} appraisal field(s) neither found nor in not_found: "
                        + ", ".join(sorted(missing)[:12]))
    print(f"  {len(found)} field(s) found, {len(read.get('not_found') or [])} not found")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("reads", nargs="+")
    ap.add_argument("--docs", help="folder with the documents the JSONs were made from")
    a = ap.parse_args()
    schema = json.loads((HERE / "document_read.schema.json").read_text())
    try:
        import jsonschema
    except ImportError:
        jsonschema = None
        print("WARNING jsonschema is not installed: only the required keys were checked (pip install jsonschema)")
    found = folder_hashes(Path(a.docs)) if a.docs else None
    covered: set[str] = set()
    bad = 0
    for path in a.reads:
        errors: list[str] = []
        warnings: list[str] = []
        print(path)
        try:
            doc = json.loads(Path(path).read_text())
        except (OSError, ValueError) as e:
            print(f"ERROR cannot read: {e}")
            bad += 1
            continue
        if doc.get("format") != "avm.document_read.v1":
            errors.append('format must be "avm.document_read.v1"')
        check_schema(doc, schema, errors, jsonschema)
        check_subtype(doc.get("property_type"), doc.get("property_subtype"), schema, "property_subtype", errors)
        sha = (doc.get("source") or {}).get("sha256")
        if found is not None and sha:
            if sha not in found:
                errors.append(f"source.sha256 {sha[:12]}... matches no file in {a.docs}")
            else:
                covered.add(sha)
                if (doc.get("source") or {}).get("file_name") not in (found[sha], Path(found[sha]).name):
                    warnings.append(f"source.file_name: its sha256 is the file {found[sha]}")
        read = doc.get("read") if isinstance(doc.get("read"), dict) else {}
        kind = doc.get("kind")
        if kind == "operating_statement":
            check_statement(read, errors, warnings)
        elif kind == "rent_roll":
            check_rent_roll(read, doc.get("as_of_date") or None)
        elif kind == "appraisal":
            check_appraisal(read, schema, warnings)
        check_mla(doc, errors, warnings)
        check_schedule(doc, errors, warnings)
        for w in warnings:
            print(f"WARNING {w}")
        for e in errors:
            print(f"ERROR {e}")
        print("OK" if not errors else f"{len(errors)} error(s): fix this JSON before saving it")
        bad += bool(errors)
    if found is not None:
        for sha, rel in found.items():
            if sha not in covered:
                print(f"NOTE {rel} has no document JSON: the app leaves it out (fine for a photo or a lease, "
                      "not for an appraisal, rent roll or statement)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
