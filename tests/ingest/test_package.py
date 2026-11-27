"""Loan package upload (2026-11-21): document data as one JSON file, imported as the prepare step's files."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from avm.contracts import AppraisalExtract, OperationsRow, PropertyYaml, RentRollRow
from avm.ingest.collateral import PrepareError, PrepareRefused
from avm.ingest.package import PACKAGE_FORMAT, PackageError, import_package, loan_package_schema, parse_package

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "office_001"
SKILL = Path(__file__).resolve().parents[2] / "skills" / "avm-loan-package"


def _rows(name: str) -> list[dict]:
    return [{k: v for k, v in r.items() if v != ""} for r in csv.DictReader((GOLDEN / name).open())]


def _package(**upd) -> dict:
    ex = json.loads((GOLDEN / "appraisal_extract.json").read_text())

    def fig(k):
        v = ex[k]
        return {"value": v["value"], "page": 12, "quote": f"{k} as printed"}

    app = {k: fig(k) for k in ("effective_date", "appraiser", "value_as_is", "cap_rate", "noi", "vacancy_pct",
                               "occupancy", "nra_sf")}
    app["noi_basis"] = ex["noi_basis"]
    app["market_rent"] = [{"unit_type": "office", "value": 30.0, "unit": "usd_psf_year", "page": 40}]
    pkg = {"format": PACKAGE_FORMAT, "loan_id": "office_001", "as_of": "2026-09-30",
           "documents": [{"file_name": "appraisal.pdf", "kind": "appraisal"}],
           "property": json.loads(json.dumps(yaml.safe_load((GOLDEN / "property.yaml").read_text()), default=str)),
           "rent_roll": _rows("rent_roll.csv"), "operations": _rows("operations.csv"), "appraisal": app}
    pkg.update(upd)
    return pkg


def _approve(root, loan_id, approver, *, today=None):
    from avm.cli.offline import approve_extract

    return approve_extract(root, loan_id, approver, today=today)


def test_import_writes_the_prepare_files_and_approves_the_appraisal(tmp_path):
    raw = json.dumps(_package()).encode()
    res = import_package(tmp_path, "b1", raw, approve_extract=_approve, today=date(2026, 11, 21))
    assert res.warnings == []
    assert {w["path"] for w in res.written} >= {
        "batches/b1/rent_roll/office_001.csv", "batches/b1/operations/office_001.csv",
        "properties/office_001/property.yaml", "properties/office_001/origination/appraisal_extract.json",
        "batches/b1/manifest.yaml", "batches/b1/loans.csv", "batches/b1/prepare/office_001/loan_package.json"}
    PropertyYaml.model_validate(yaml.safe_load((tmp_path / "properties/office_001/property.yaml").read_text()))
    rr = list(csv.DictReader((tmp_path / "batches/b1/rent_roll/office_001.csv").open()))
    assert len(rr) == len(_rows("rent_roll.csv"))
    RentRollRow.model_validate({k: v for k, v in rr[0].items() if v != ""})
    ops = list(csv.DictReader((tmp_path / "batches/b1/operations/office_001.csv").open()))
    OperationsRow.model_validate({k: v for k, v in ops[0].items() if v != ""})
    ex = AppraisalExtract.model_validate_json((tmp_path / "properties/office_001/origination/appraisal_extract.json")
                                              .read_text())
    assert ex.status.value == "reviewed" and ex.reviewed_by == "package-upload"
    assert ex.cap_rate.prov.locator == "page 12" and ex.cap_rate.prov.raw_text == "cap_rate as printed"
    rep = json.loads((tmp_path / res.report_path).read_text())
    assert rep["source"]["kind"] == "loan_package" and rep["appraisal_approval"]["reviewed_by"] == "package-upload"
    # same package again: nothing changes; an edited package replaces the files it wrote
    again = import_package(tmp_path, "b1", raw, approve_extract=_approve, today=date(2026, 11, 21))
    assert {w["action"] for w in again.written if w["path"].endswith("office_001.csv")} == {"unchanged"}
    pkg2 = _package()
    pkg2["rent_roll"][0]["tenant_name"] = "Renamed Tenant LLC"
    import_package(tmp_path, "b1", json.dumps(pkg2), approve_extract=_approve)
    assert "Renamed Tenant LLC" in (tmp_path / "batches/b1/rent_roll/office_001.csv").read_text()


def test_hand_edited_file_is_never_overwritten(tmp_path):
    import_package(tmp_path, "b1", json.dumps(_package()), approve_extract=_approve)
    p = tmp_path / "batches/b1/rent_roll/office_001.csv"
    p.write_text(p.read_text() + "\n")
    pkg = _package()
    pkg["rent_roll"][0]["tenant_name"] = "Other LLC"
    with pytest.raises(PrepareRefused):
        import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve)


@pytest.mark.parametrize("bad, match", [
    ({"format": "something.else"}, "not a loan package"),
    ({"rent_roll": []}, "does not validate"),
    ({"operations": [{"period_start": "2026-01-01", "period_end": "2025-01-01", "period_type": "actual",
                      "line_code": "noi", "line_label": "NOI", "section": "subtotal", "amount": 1}]}, "does not validate"),
])
def test_invalid_packages_are_refused_with_a_reason(bad, match):
    with pytest.raises(PackageError, match=match):
        parse_package(json.dumps(_package(**bad)))


def test_bad_ids_and_non_json_are_refused(tmp_path):
    with pytest.raises(PackageError, match="not JSON"):
        parse_package(b"\xff not json")
    with pytest.raises(PrepareError):
        import_package(tmp_path, "../x", json.dumps(_package()))


def test_no_appraisal_is_allowed_with_a_warning(tmp_path):
    res = import_package(tmp_path, "b1", json.dumps(_package(appraisal=None)))
    assert any("no appraisal" in w for w in res.warnings)
    assert not (tmp_path / "properties/office_001/origination/appraisal_extract.json").exists()


def test_skill_ships_the_current_schema_and_a_valid_example():
    shipped = json.loads((SKILL / "references" / "loan_package.schema.json").read_text())
    assert shipped == loan_package_schema(), "regenerate skills/avm-loan-package/references/loan_package.schema.json"
    parse_package((SKILL / "references" / "example_industrial.json").read_bytes())
    assert (SKILL / "SKILL.md").read_text().startswith("---\nname: avm-loan-package\n")


def test_cli_import_package_and_schema(tmp_path):
    from typer.testing import CliRunner

    from avm.cli.main import app

    f = tmp_path / "pkg.json"
    f.write_text(json.dumps(_package()))
    root = tmp_path / "root"
    r = CliRunner().invoke(app, ["--data-root", str(root), "import-package", "b1", str(f)])
    assert r.exit_code == 0, r.output
    assert "created   batches/b1/rent_roll/office_001.csv" in r.output
    f.write_text(json.dumps(_package(format="x")))
    r = CliRunner().invoke(app, ["--data-root", str(root), "import-package", "b1", str(f)])
    assert r.exit_code == 2 and "not a loan package" in r.output
    r = CliRunner().invoke(app, ["package-schema"])
    assert r.exit_code == 0 and json.loads(r.output) == loan_package_schema()


def _ops(lines: list[tuple[str, str, float]]) -> list[dict]:
    return [{"period_start": "2025-10-01", "period_end": "2026-09-30", "period_type": "actual", "line_code": c,
             "line_label": c, "section": sec, "amount": a} for c, sec, a in lines]


def test_capital_lines_inside_printed_opex_come_out_on_import(tmp_path):
    """2026-11-22: the skill codes a leasing commission printed among the expenses as lc / capital and keeps the
    printed totals; the import takes it out of total opex and adds it back to NOI, as prepare does for documents."""
    ops = _ops([("base_rent", "revenue", 1_000_000.0), ("egi", "subtotal", 1_000_000.0),
                ("real_estate_taxes", "opex", 150_000.0), ("insurance", "opex", 50_000.0),
                ("lc", "capital", 30_000.0), ("total_opex", "subtotal", 230_000.0), ("noi", "subtotal", 770_000.0)])
    res = import_package(tmp_path, "b1", json.dumps(_package(operations=ops)), approve_extract=_approve)
    rows = {r["line_code"]: float(r["amount"]) for r in csv.DictReader((tmp_path / "batches/b1/operations/office_001.csv").open())}
    assert rows["total_opex"] == 200_000.0 and rows["noi"] == 800_000.0 and rows["lc"] == 30_000.0
    rep = json.loads((tmp_path / res.report_path).read_text())
    assert any("capital lines" in n for n in rep["notes"])
    # printed below NOI (total opex without it): left as printed
    ops2 = _ops([("base_rent", "revenue", 1_000_000.0), ("real_estate_taxes", "opex", 150_000.0),
                 ("total_opex", "subtotal", 150_000.0), ("noi", "subtotal", 850_000.0), ("lc", "capital", 30_000.0)])
    import_package(tmp_path, "b2", json.dumps(_package(operations=ops2)), approve_extract=_approve)
    rows = {r["line_code"]: float(r["amount"]) for r in csv.DictReader((tmp_path / "batches/b2/operations/office_001.csv").open())}
    assert rows["total_opex"] == 150_000.0 and rows["noi"] == 850_000.0


def _check(pkg_path: Path, docs: Path | None = None):
    import subprocess
    import sys

    args = [sys.executable, str(SKILL / "references" / "validate_package.py"), str(pkg_path)]
    if docs is not None:
        args += ["--docs", str(docs)]
    return subprocess.run(args, capture_output=True, text=True, timeout=60)


def test_skill_checker(tmp_path):
    """The skill's checker passes the shipped example, catches an invented hash and an unlisted file, and accepts a
    printed total opex that includes capital lines."""
    import hashlib

    ok = _check(SKILL / "references" / "example_industrial.json")
    assert ok.returncode == 0 and "OK" in ok.stdout, ok.stdout + ok.stderr
    docs = tmp_path / "Warehouse"
    docs.mkdir()
    (docs / "rr.xlsx").write_bytes(b"rent roll bytes")
    (docs / "t12.pdf").write_bytes(b"statement bytes")
    pkg = _package(operations=_ops([("base_rent", "revenue", 100.0), ("real_estate_taxes", "opex", 20.0),
                                    ("lc", "capital", 10.0), ("total_opex", "subtotal", 30.0), ("noi", "subtotal", 70.0)]),
                   documents=[{"file_name": "rr.xlsx", "kind": "rent_roll",
                               "sha256": hashlib.sha256(b"rent roll bytes").hexdigest()},
                              {"file_name": "t12.pdf", "kind": "operating_statement", "sha256": "ab" * 32}])
    p = tmp_path / "Warehouse_package.json"
    p.write_text(json.dumps(pkg))
    bad = _check(p, docs)
    assert bad.returncode == 1
    assert "t12.pdf: sha256 abababababab... matches no file" in bad.stdout and "t12.pdf is in the folder but not listed" in bad.stdout
    assert "printed total opex includes capital lines" in bad.stdout and "WARNING" not in bad.stdout.replace(
        "WARNING jsonschema", "")
    pkg["documents"][1]["sha256"] = hashlib.sha256(b"statement bytes").hexdigest()
    p.write_text(json.dumps(pkg))
    assert _check(p, docs).returncode == 0


def test_skill_zip_matches_the_skill_folder():
    """``skills/avm-loan-package.zip`` (what is uploaded to Claude) holds exactly the files of the skill folder."""
    import zipfile

    with zipfile.ZipFile(SKILL.parent / "avm-loan-package.zip") as z:
        packed = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
    here = {f"avm-loan-package/{p.relative_to(SKILL).as_posix()}": p.read_bytes()
            for p in SKILL.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    assert packed == here, "rebuild skills/avm-loan-package.zip from skills/avm-loan-package/"


def test_package_recovery_evidence_reaches_the_extract_and_the_market_leasing_file(tmp_path):
    """2026-11-23 (Frisco review): package mode carries the appraisal's recovery evidence like prepare does."""
    from avm.cli.batch import _appraisal_mla

    pkg = _package()
    pkg["appraisal"].update(expense_stop_psf={"value": 9.5, "page": 41, "quote": "stop $9.50"},
                            base_year={"value": 2024, "page": 41}, gross_up_occupancy={"value": 0.95, "page": 41},
                            market_leasing=[{"unit_type": "office", "recovery_structure": "net", "page": 40,
                                             "quote": "NNN"}])
    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    orig = tmp_path / "properties" / "office_001" / "origination"
    ex = json.loads((orig / "appraisal_extract.json").read_text())
    assert ex["expense_stop_psf"]["value"] == 9.5 and ex["base_year"]["value"] == 2024
    assert ex["gross_up_occupancy"]["value"] == 0.95 and ex["gross_up_occupancy"]["unit"] == "rate"
    entries = _appraisal_mla(orig / "appraisal_mla.json", None, ex["appraisal_sha256"])
    assert [(e["space_type"], e["name"], e["text"]) for e in entries] == [("office", "recovery_structure", "net")]
    assert _appraisal_mla(orig / "appraisal_mla.json", None, "0" * 64) == ()  # another appraisal's extract


def _frisco_like(tmp_path, *, split_taxes: bool):
    """Frisco review shape (2026-11-23): no structure on the rent roll or property.yaml (office default base year),
    payroll / janitorial / other opex not flagged, reimbursements ~ the whole broader pool, two statement years."""
    from tests.ingest.helpers import LABEL, assemble, golden_office_input

    pkg = _package()
    pkg["property"].pop("recovery_structure", None)
    pkg["rent_roll"] = [{k: v for k, v in r.items() if k != "recovery_type"} for r in pkg["rent_roll"]]
    opex = {"real_estate_taxes": 300000, "insurance": 50000, "utilities": 150000, "repairs_maintenance": 100000,
            "payroll": 80000, "janitorial": 60000, "other_opex": 30000, "general_admin": 40000}
    ops = []
    for (a, b), g in ((("2024-10-01", "2025-09-30"), 0.97), (("2025-10-01", "2026-09-30"), 1.0)):
        def row(code, section, amt, a=a, b=b):
            ops.append({"period_start": a, "period_end": b, "period_type": "actual", "line_code": code,
                        "line_label": code, "section": section, "amount": round(amt, 2), "occupancy_pct": 0.9})
        row("base_rent", "revenue", 1200000 * g)
        taxes = opex["real_estate_taxes"] * g
        rest = sum(v for k, v in opex.items() if k not in ("real_estate_taxes", "general_admin")) * g
        if split_taxes:
            row("tax_reimbursement", "revenue", taxes * 0.9)
            row("expense_reimbursement", "revenue", rest * 0.9 * 0.98)
        else:
            row("expense_reimbursement", "revenue", taxes * 0.9 + rest * 0.9 * 0.98)
        for k, v in opex.items():
            row(k, "opex", v * g)
        row("management_fee", "opex", 40000 * g)
    pkg["operations"] = ops
    root = tmp_path / "avm_data"
    import_package(root, LABEL, json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    for name, src in (("manifest.yaml", "manifest.yaml"), ("loans.csv", "loans.csv")):
        (root / "batches" / LABEL / name).write_text((GOLDEN.parent / "_shared" / src).read_text())
    g = golden_office_input()
    import tests.ingest.helpers as h
    real = h.catalog
    try:  # the shipped catalog's recoverable defaults (the golden catalog is a synthetic subset)
        from avm.contracts import FieldCatalog
        h.catalog = lambda: FieldCatalog.from_yaml_dict(yaml.safe_load(
            (SKILL.parents[1] / "avm_data" / "reference" / "assumptions" / "field_catalog.yaml").read_text()))
        inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif)
    finally:
        h.catalog = real
    return inp, flags


@pytest.mark.parametrize("split_taxes", [False, True])
def test_frisco_shaped_package_recovers_net_and_does_not_collapse(tmp_path, split_taxes):
    from avm.engine.run import value_loan

    inp, _ = _frisco_like(tmp_path, split_taxes=split_taxes)
    rc = inp.recovery
    assert rc.structure.value == "net" and rc.structure_basis in ("statement", "history")
    assert bool(rc.pass_through) is split_taxes
    res = value_loan(inp, sensitivities=False)
    rec, occ = res.schedule.lines["recoveries"], res.schedule.lines["occupancy"]
    t12 = inp.base_period.recoveries / inp.base_period.occupancy
    assert abs(rec[0] / occ[0] / t12 - 1) < 0.10  # year 1 ties to the T12
    assert rec[-1] / occ[-1] >= rec[0] / occ[0]  # no burn-off at rollover


def test_reimport_without_market_leasing_retires_the_packages_earlier_file(tmp_path):
    from avm.cli.batch import _appraisal_mla

    pkg = _package()
    pkg["appraisal"]["market_leasing"] = [{"unit_type": "office", "recovery_structure": "net"}]
    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    orig = tmp_path / "properties" / "office_001" / "origination"
    sha = json.loads((orig / "appraisal_extract.json").read_text())["appraisal_sha256"]
    assert _appraisal_mla(orig / "appraisal_mla.json", None, sha)
    pkg["appraisal"].pop("market_leasing")
    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    assert _appraisal_mla(orig / "appraisal_mla.json", None, sha) == ()


def test_rent_roll_date_is_optional_and_reaches_loans_csv(tmp_path):
    """Plan P1 (2026-11-25): the package's rent roll date is written to loans.csv rent_roll_date; a package without it
    imports as before, and importing with or without the date in either order is not a hand edit."""
    from avm.contracts import LoanRow

    root = tmp_path / "root"
    plain = _package()
    dated = _package(rent_roll_date="2026-09-30")
    import_package(root, "b1", json.dumps(plain), today=date(2026, 10, 1))
    loans = root / "batches" / "b1" / "loans.csv"
    assert "rent_roll_date" not in loans.read_text().splitlines()[0]
    import_package(root, "b1", json.dumps(dated), today=date(2026, 10, 1))  # a dated re-import of an undated row
    with loans.open(newline="") as f:
        row = next(r for r in csv.DictReader(f) if r["loan_id"] == "office_001")
    assert row["rent_roll_date"] == "2026-09-30"
    assert LoanRow.model_validate({k: v for k, v in row.items() if v}).rent_roll_date == date(2026, 9, 30)
    import_package(root, "b1", json.dumps(plain), today=date(2026, 10, 1))  # and back to undated: the same loan, no refusal
    with loans.open(newline="") as f:
        assert next(r for r in csv.DictReader(f) if r["loan_id"] == "office_001")["rent_roll_date"] == ""


def test_package_rent_roll_date_must_be_a_date():
    with pytest.raises(PackageError):
        parse_package(json.dumps(_package(rent_roll_date="not a date")).encode())


# ---------------------------------------------------------------- history tables (2026-11-26: the loan page's tabs)

def _count(root, loan: str, table: str) -> int:
    from avm.cli.offline import classify_db

    with classify_db(root).read() as con:
        return con.execute(f"SELECT COUNT(*) FROM {table} WHERE loan_id = ?", (loan,)).fetchone()[0]


def _with_doc_sha(pkg: dict) -> dict:
    """An appraisal document with a stated sha256: its history key is then the appraisal's own, stable across re-imports."""
    return {**pkg, "documents": [{"file_name": "appraisal.pdf", "kind": "appraisal", "sha256": "a" * 64}]}


def test_history_of_the_golden_office_package(tmp_path):
    from avm.cli.offline import import_loan_package

    raw = json.dumps(_package())
    res = import_loan_package(tmp_path, "b1", raw, approve_extract=_approve, today=date(2026, 11, 21))
    h = res.history
    assert h["property_type"] == "office" and h["rent_schedule"]["rows"] == [] and h.get("appraisal_mla") is None
    (roll,) = h["rent_rolls"]
    s = roll["snapshot"]
    assert s["as_of_date"] == "2026-09-30" and s["file_name"] == "loan package"
    assert s["row_count"] == len(_rows("rent_roll.csv")) and len(roll["tenants"]) == s["row_count"]
    assert {t["status"] for t in roll["tenants"]} <= {"occupied", "vacant"}
    assert all(t["tenant_name"] and t["rent_annual"] >= 0 for t in roll["tenants"] if t["status"] == "occupied")
    assert all(t["tenant_name"] is None for t in roll["tenants"] if t["status"] == "vacant")
    periods = h["statement_periods"]
    assert periods and all(1 <= p["months"] <= 12 and p["lines"] for p in periods)
    assert {p["basis"] for p in periods} <= {"actual", "budget", "normalized", "appraisal"}
    ex = json.loads((GOLDEN / "appraisal_extract.json").read_text())
    assert h["appraisal"]["value_as_is"] == pytest.approx(ex["value_as_is"]["value"])
    assert h["appraisal"]["file_sha256"] == hashlib.sha256(raw.encode()).hexdigest()  # no document sha: the package's
    assert h["appraisal"]["file_name"] == "loan package: appraisal.pdf"
    assert _count(tmp_path, "office_001", "rent_roll_snapshots") == 1
    assert _count(tmp_path, "office_001", "rent_roll_tenants") == s["row_count"]
    assert _count(tmp_path, "office_001", "statement_periods") == len(periods)
    rep = json.loads((tmp_path / res.report_path).read_text())
    assert rep["history_recorded"]["rent_roll_snapshots"] == 1


def test_schedule_key_equals_the_snapshot_key(tmp_path):
    from avm.cli.offline import import_loan_package

    pkg = _package()
    sid = pkg["rent_roll"][0]["suite_id"]
    pkg["rent_schedule"] = {"steps": [{"suite_id": sid, "kind": "rent", "start": "2025-01-01", "amount": 9.5,
                                       "basis": "psf_year", "status": "explicit", "page": 3, "quote": "Base rent"}],
                            "lease_through": [{"suite_id": sid, "through": "2033-12-31"},
                                              {"suite_id": "NOT-ON-ROLL", "through": "2030-01-01"}]}
    res = import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve)
    rs = res.history["rent_schedule"]
    assert rs["file_sha256"] == res.history["rent_rolls"][0]["snapshot"]["file_sha256"]
    assert [r["kind"] for r in rs["rows"]] == ["rent", "lease_through"]  # the suite not on the roll is dropped
    assert _count(tmp_path, "office_001", "rent_schedule") == 2


def test_a_unit_type_roll_has_unit_counts_and_no_tenants_or_schedule(tmp_path):
    from avm.cli.offline import import_loan_package

    pkg = _package(appraisal=None)
    pkg["property"] = {**pkg["property"], "property_type": "multifamily", "unit_count": 12}
    pkg["property"].pop("subtype", None)
    pkg["rent_roll"] = [
        {"suite_id": "A", "tenant_name": "Ann", "area_sf": 750, "rent_psf": 1400, "rent_basis": "unit_month",
         "unit_type": "1BR", "unit_count": 8, "occupied_units": 7, "market_rent": 1500},
        {"suite_id": "B", "tenant_name": "VACANT", "area_sf": 900, "rent_basis": "unit_month", "unit_type": "2BR",
         "unit_count": 4, "occupied_units": 0},
    ]
    pkg["rent_schedule"] = {"steps": [{"suite_id": "A", "kind": "rent", "start": "2025-01-01", "amount": 1400,
                                       "basis": "unit_month", "status": "explicit"}]}
    res = import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve)
    h = res.history
    assert h["property_type"] == "multifamily" and h["rent_schedule"] is None
    s = h["rent_rolls"][0]["snapshot"]
    assert (s["unit_count"], s["occupied_units"]) == (12, 7) and s["occupancy"] == pytest.approx(7 / 12, abs=1e-6)
    assert h["rent_rolls"][0]["tenants"] == []
    assert _count(tmp_path, "office_001", "rent_roll_tenants") == 0 and _count(tmp_path, "office_001", "rent_schedule") == 0


def test_a_minimal_package_gives_no_appraisal_and_no_schedule(tmp_path):
    from avm.cli.offline import import_loan_package

    prop = {**json.loads(json.dumps(yaml.safe_load((GOLDEN / "property.yaml").read_text()), default=str)),
            "loan_id": "min_1"}
    pkg = {"format": PACKAGE_FORMAT, "loan_id": "min_1", "as_of": "2026-09-30", "property": prop,
           "rent_roll": _rows("rent_roll.csv")[:1], "operations": _rows("operations.csv")[:1]}
    res = import_loan_package(tmp_path, "b1", json.dumps(pkg), today=date(2026, 10, 1))
    assert res.history["appraisal"] is None and res.history["rent_schedule"]["rows"] == []
    assert len(res.history["rent_rolls"]) == 1


def test_reimport_replaces_the_history_rather_than_duplicating_it(tmp_path):
    from avm.cli.offline import import_loan_package

    pkg = _with_doc_sha(_package())
    import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    before = {t: _count(tmp_path, "office_001", t) for t in ("rent_roll_snapshots", "rent_roll_tenants",
                                                              "statement_periods", "statement_lines", "appraisal_facts")}
    pkg["rent_roll"][0] = {**pkg["rent_roll"][0], "rent_psf": float(pkg["rent_roll"][0]["rent_psf"]) + 1}
    again = import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    after = {t: _count(tmp_path, "office_001", t) for t in before}
    assert after == before, (before, after)
    assert again.history["rent_rolls"][0]["snapshot"]["file_sha256"] == _first_snapshot_sha(tmp_path)


def _first_snapshot_sha(root) -> str:
    from avm.cli.offline import classify_db

    with classify_db(root).read() as con:
        return con.execute("SELECT file_sha256 FROM rent_roll_snapshots WHERE loan_id = 'office_001'").fetchone()[0]


def test_a_metiq_row_for_the_same_loan_survives_a_package_import(tmp_path):
    from avm.cli.offline import classify_db, import_loan_package
    from avm.store.history import record_history

    metiq = {"rent_rolls": [{"snapshot": {"file_sha256": "m" * 64, "file_name": "metiq.xlsx", "as_of_date": "2026-06-30",
                                          "occupancy": 0.9, "row_count": 1},
                             "tenants": [{"row_no": 1, "suite_id": "M1", "tenant_name": "Metiq Co", "status": "occupied"}]}]}
    record_history(classify_db(tmp_path), "office_001", metiq)
    import_loan_package(tmp_path, "b1", json.dumps(_package()), approve_extract=_approve, today=date(2026, 11, 21))
    with classify_db(tmp_path).read() as con:
        assert con.execute("SELECT COUNT(*) FROM rent_roll_snapshots WHERE loan_id = 'office_001' AND file_sha256 = ?",
                           ("m" * 64,)).fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM rent_roll_tenants WHERE loan_id = 'office_001' AND file_sha256 = ?",
                           ("m" * 64,)).fetchone()[0] == 1
    assert _count(tmp_path, "office_001", "rent_roll_snapshots") == 2


def test_a_history_failure_is_a_warning_and_the_import_succeeds(tmp_path, monkeypatch):
    import avm.store.history as history_mod
    from avm.cli.offline import import_loan_package

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(history_mod, "record_history", boom)
    res = import_loan_package(tmp_path, "b1", json.dumps(_package()), approve_extract=_approve, today=date(2026, 11, 21))
    assert any(w.startswith("HISTORY-NOT-RECORDED") for w in res.warnings)
    rep = json.loads((tmp_path / res.report_path).read_text())
    assert any(w["code"] == "HISTORY-NOT-RECORDED" for w in rep["warnings"]) and "history_recorded" not in rep
    assert (tmp_path / "properties" / "office_001" / "property.yaml").is_file()  # the import itself is intact


def test_an_earlier_import_is_recorded_again_from_the_stored_package(tmp_path, monkeypatch):
    """The backfill: an import made before the history was recorded (no rows, no report key) is recorded by the CLI
    command's function from ``prepare/{loan}/loan_package.json``, and running it again replaces the same rows."""
    from avm.cli.offline import import_loan_package, record_package_history
    from avm.cli.offline import classify_db

    import_loan_package(tmp_path, "b1", json.dumps(_package()), approve_extract=_approve, today=date(2026, 11, 21))
    with classify_db(tmp_path).write() as con:  # as if imported before the history was recorded
        for t in ("rent_roll_snapshots", "rent_roll_tenants", "statement_periods", "statement_lines", "appraisal_facts"):
            con.execute(f"DELETE FROM {t} WHERE loan_id = 'office_001'")
    rep_path = tmp_path / "batches" / "b1" / "prepare" / "office_001" / "report.json"
    rep = json.loads(rep_path.read_text())
    rep.pop("history_recorded", None)
    rep_path.write_text(json.dumps(rep))
    counts = record_package_history(tmp_path, "b1", "office_001")
    assert counts["rent_roll_snapshots"] == 1 and counts["statement_periods"] > 0
    once = {t: _count(tmp_path, "office_001", t) for t in ("rent_roll_snapshots", "statement_periods")}
    record_package_history(tmp_path, "b1", "office_001")
    assert {t: _count(tmp_path, "office_001", t) for t in once} == once
    assert json.loads(rep_path.read_text())["history_recorded"]["rent_roll_snapshots"] == 1
    with pytest.raises(FileNotFoundError):
        record_package_history(tmp_path, "b1", "no_such_loan")


def test_a_reimport_without_a_schedule_clears_the_old_steps(tmp_path):
    from avm.cli.offline import import_loan_package

    pkg = _with_doc_sha(_package())
    sid = pkg["rent_roll"][0]["suite_id"]
    pkg["rent_schedule"] = {"steps": [{"suite_id": sid, "kind": "rent", "start": "2025-01-01", "amount": 9.5,
                                       "basis": "psf_year", "status": "explicit"}]}
    import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    assert _count(tmp_path, "office_001", "rent_schedule") == 1
    del pkg["rent_schedule"]  # same as_of: the same roll key, so the old steps must go
    res = import_loan_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    assert res.history["rent_schedule"]["rows"] == []
    assert _count(tmp_path, "office_001", "rent_schedule") == 0


def test_package_v2_profiles_and_assignments_import_to_a_v2_file_and_a_match_file(tmp_path):
    """2026-11-26 (MLA v2 in the loan package): profiles with scope, floors and lease-year terms, and assignments with
    suite ids and at_expiry, import with no model call to the v2 MLA file and the match file (named_suite rows)."""
    pkg = _package()
    pkg["appraisal"]["market_leasing"] = [
        {"profile_id": "P1", "label": "Office 1st floor", "scope": "floor", "space_type": "office", "floors": "1",
         "page": 154, "quote": "Office 1st floor", "terms": [
             {"name": "market_rent", "value": 28.5, "unit": "usd_psf_year", "page": 154, "quote": "28.50"},
             {"name": "lc_new", "value": 0.06, "unit": "rate", "from_year": 1, "to_year": 5},
             {"name": "lc_new", "value": 0.03, "unit": "rate", "from_year": 6, "to_year": 10}]},
        {"profile_id": "P2", "label": "Anchor", "scope": "retail_role", "space_type": "retail", "basis": "dcf_input",
         "terms": [{"name": "market_rent", "value": 11, "unit": "usd_psf_year"}]},
        {"unit_type": "warehouse", "recovery_structure": "net", "page": 40, "quote": "NNN"}]
    pkg["appraisal"]["mla_assignments"] = [
        {"profile_id": "P1", "suite_ids": ["101", "102"], "at_expiry": "renew", "page": 156, "quote": "101 renew"},
        {"profile_id": "P2", "tenant": "Anchor Co", "at_expiry": "market"}]
    import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21))
    orig = tmp_path / "properties" / "office_001" / "origination"
    doc = json.loads((orig / "appraisal_mla.json").read_text())
    assert doc["format"] == "avm.appraisal_mla.v2" and doc["found"] is True
    ids = {p["profile_id"]: p for p in doc["profiles"]}
    assert set(ids) == {"P1", "P2", "v1:1"} and ids["P1"]["scope"] == "floor" and ids["P1"]["floors"] == ["1"]
    lc = sorted((t["from_year"], t["to_year"], t["value"]) for t in doc["terms"]
                if t["profile_id"] == "P1" and t["name"] == "lc_new")
    assert lc == [(1, 5, 0.06), (6, 10, 0.03)]
    assert [(a["suite"], a["at_expiry"]) for a in doc["assignments"]] == [("101", "renew"), ("102", "renew"), ("", "market")]
    match = json.loads((tmp_path / "batches" / "b1" / "standardized" / "office_001" / "mla_match.json").read_text())
    assert match["schema"] == "avm.mla_match.v1"
    import hashlib

    roll = (tmp_path / "batches" / "b1" / "rent_roll" / "office_001.csv").read_bytes()
    assert match["rent_roll_sha256"] == hashlib.sha256(roll).hexdigest()
    assert match["appraisal_sha256"] == json.loads((orig / "appraisal_extract.json").read_text())["appraisal_sha256"]
    assert [(r["suite_id"], r["profile_id"], r["status"]) for r in match["rows"]] == [
        ("101", "P1", "named_suite"), ("102", "P1", "named_suite")]
    # the v2 file is read by the loader the batch uses
    from avm.ingest.mla import load_mla

    loaded = load_mla(orig / "appraisal_mla.json", None, json.loads((orig / "appraisal_extract.json").read_text())["appraisal_sha256"])
    assert loaded is not None and len(loaded.assignments) == 3


def test_package_profile_assignment_must_name_a_profile():
    from avm.ingest.package import MarketLeasingAssignment, PackageAppraisal

    with pytest.raises(ValueError, match="not a market_leasing profile"):
        PackageAppraisal.model_validate({**_package()["appraisal"],
                                         "mla_assignments": [MarketLeasingAssignment(profile_id="P9").model_dump()]})


def test_a_package_for_another_loan_id_is_imported_as_the_loan_asked_for(tmp_path):
    """2026-11-27 (user): a loan-id or property-id mismatch is a warning, not a refusal; the files use the loan asked for."""
    pkg = _package(loan_id="other_002")
    res = import_package(tmp_path, "b1", json.dumps(pkg), approve_extract=_approve, today=date(2026, 11, 21),
                         loan_id="office_001")
    assert res.loan_id == "office_001"
    assert (tmp_path / "batches/b1/rent_roll/office_001.csv").is_file()
    assert any("other_002" in w and "office_001" in w for w in res.warnings)
