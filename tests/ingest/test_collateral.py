"""Prepare step (``avm.ingest.collateral``): classification, rent roll and statement parsing, tie-outs, warnings,
overwrite safety, automatic approval and the review workbook.  Fake AI backend only (no network)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import socket
from datetime import date
from pathlib import Path

import openpyxl
import pytest

from avm.contracts.prepare import RentRollEntry, StatementLine, StatementPeriod, StatementProposal, TieOutCheck
from avm.cli.offline import approve_extract
from avm.contracts import AppraisalExtract, LineCode, PropertyType, ReviewStatus
from avm.ingest import collateral as col

from tests.ingest.collateral_fakes import (
    FakeBackend,
    appraisal_answer,
    fake_factory,
    make_pdf,
    mf_rent_roll_parsed,
    office_backend,
    office_rent_roll_parsed,
    statement_answer,
    tie,
    write_office_docs,
)

AS_OF = date(2025, 12, 31)
LOAN = "TST-1"
BATCH = "prep_test"
_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_prepare",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a prepare test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    for var in ("ANTHROPIC_API_KEY", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def root(tmp_path) -> Path:
    return cli_conf.make_root(tmp_path, loans=("office_001",))


def run_prepare(root: Path, backend: FakeBackend, **kw):
    from avm.ai.provider import FileExtractStore
    from avm.cli.prepare_ai import AiReader

    return col.prepare_loan(root, kw.pop("batch", BATCH), kw.pop("loan", LOAN), as_of=kw.pop("as_of", AS_OF),
                            ai=AiReader(fake_factory(root, backend), FileExtractStore(root / "extracts"),
                                     classify_db=_classify_db(root)),
                            approve_extract=approve_extract, today=date(2026, 1, 15), **kw)


def codes(res) -> list[str]:
    return [w["code"] for w in res.report["warnings"]]


# ---------------------------------------------------------------- classification


def test_documents_are_classified_by_metiq_only(root):
    """No code classification (2026-11-21): every upload's kind comes from MetIQ reading its first two pages, stored
    by sha; prepare refuses without it."""
    from avm.store import classifications

    cdir = root / "collateral" / LOAN
    cdir.mkdir(parents=True, exist_ok=True)
    write_office_docs(cdir)
    backend = office_backend()
    res = run_prepare(root, backend)
    sent = [r for r in backend.requests if r["task"] == "classify_document"]
    assert sorted(json.loads(r["user"].split("\n\n", 1)[1])["file_name"] for r in sent) == sorted(
        p.name for p in cdir.iterdir())  # every file, notes.txt included (name only, no pages)
    assert {r["file"]: r["kind"] for r in res.report["read"]}["fake_rent_roll.xlsx"] == "rent_roll"
    stored = classifications.get_many(_classify_db(root), [r["sha256"] for r in res.report["read"]])
    assert len(stored) == 4
    run_prepare(root, backend)
    assert len([r for r in backend.requests if r["task"] == "classify_document"]) == 4  # stored: not read again
    with pytest.raises(col.PrepareRefused, match="MetIQ"):
        col.prepare_loan(root, BATCH, LOAN, as_of=AS_OF, ai=None, approve_extract=approve_extract,
                         today=date(2026, 1, 15))


# ---------------------------------------------------------------- rent roll
# MetIQ reads every rent roll (no code parse); these tests start from its read of the fixture rolls
# (collateral_fakes.office_rent_roll_parsed / mf_rent_roll_parsed) and exercise the code that uses it.


def test_office_rent_roll_vacant_row_and_recovery_mapping(tmp_path):
    parsed = office_rent_roll_parsed(tmp_path / "rr.xlsx")
    assert len(parsed.entries) == 2
    checks = col.rent_roll_checks(parsed, "rr.xlsx")
    assert {c.check: c.ties for c in checks} == {"total_sf": True, "inplace_rent_annual": True}
    warnings, notes, ph = [], [], []
    rows = col.rent_roll_rows(parsed, unit_mode=False, nra_sf=10000, property_type=PropertyType.OFFICE,
                              warnings=warnings, notes=notes, placeholders=ph, rr_file="rr.xlsx")
    assert [(r["suite_id"], r["tenant_name"], r["area_sf"], r.get("rent_psf"), r.get("recovery_type")) for r in rows] == [
        ("100", "Fakeco Alpha LLC", 5000, 25.0, "net"), ("200", "Fakeco Beta Inc", 3000, 25.0, "net"),
        ("VAC-1", "VACANT", 2000, None, None)]
    assert rows[2]["market_rent"] == 25.0 and rows[2]["rent_basis"] == "psf_year"
    assert ph[0].field == "VAC-1.market_rent"  # recovery structure is MetIQ's (v6): no code note on the wording
    assert warnings == []


def test_office_rent_roll_not_tying_warns(tmp_path):
    checks = col.rent_roll_checks(office_rent_roll_parsed(tmp_path / "rr.xlsx", total_area=9000, total_rent=210000),
                                  "rr.xlsx")
    bad = {c.check for c in checks if not c.ties}
    assert bad == {"total_sf", "inplace_rent_annual"}
    w: list = []
    col.warn_failed(checks, "RR-TIE", w)
    assert {x.code for x in w} == {"RR-TIE"} and all(x.difference for x in w)


def test_multifamily_rent_roll_aggregated_by_unit_type(tmp_path):
    parsed = mf_rent_roll_parsed(tmp_path / "mf.xlsx")
    checks = {c.check: c for c in col.rent_roll_checks(parsed, "mf.xlsx")}
    assert set(checks) >= {"total_sf", "market_rent_monthly", "inplace_rent_monthly", "occupied_count",
                           "gross_potential_rent_annual", "loss_to_lease_annual", "vacancy_at_market_annual"}
    assert all(c.ties for c in checks.values())
    rows = col.rent_roll_rows(parsed, unit_mode=True, nra_sf=4800, property_type=PropertyType.MULTIFAMILY,
                              warnings=[], notes=[], placeholders=[], rr_file="mf.xlsx")
    assert rows == [
        {"suite_id": "MF-1br", "tenant_name": "VARIOUS", "area_sf": 2800.0, "rent_psf": 733.0, "rent_basis": "unit_month",
         "unit_type": "1br", "unit_count": 4, "occupied_units": 3, "market_rent": 750.0},
        {"suite_id": "MF-2br", "tenant_name": "VARIOUS", "area_sf": 2000.0, "rent_psf": 1100.0, "rent_basis": "unit_month",
         "unit_type": "2br", "unit_count": 2, "occupied_units": 2, "market_rent": 1125.0}]


def test_multifamily_rent_roll_bad_summary_warns(tmp_path):
    checks = col.rent_roll_checks(mf_rent_roll_parsed(tmp_path / "mf.xlsx", gpr=64000), "mf.xlsx")
    assert [c.check for c in checks if not c.ties] == ["gross_potential_rent_annual"]


def _rr_proposal(gpr_claim_ties: bool) -> dict:
    rows = []
    for n, (suite, tenant, area, rent) in enumerate([("A1", "", 1000, "2,000"), ("A2", "", 1000, "")], start=3):
        rows.append({"row_no": n, "status": "occupied" if rent else "vacant", "suite_id": suite, "tenant_name": tenant,
                     "unit_type": "", "recovery_type": "", "area_sf": str(area), "rent_monthly": rent, "rent_annual": "",
                     "rent_psf_year": "", "market_rent_monthly": "", "market_rent_psf_year": "", "renewal_prob": "",
                     "lease_start": "", "lease_exp": "", "unit_count": "", "occupied_units": ""})
    return {"rows": rows,
            "stated": [{"figure": "total_sf", "value": "2,500", "page": 1, "quote": "Grand 2500"}],
            "tie_out": [tie("total_sf", 2500, 2500 if gpr_claim_ties else 2000, gpr_claim_ties)]}


def test_ai_rent_roll_model_claims_ties_but_code_warns(tmp_path):
    """Unrecognised headers -> AI path; a model claiming ties=true on bad totals still gets the code warning."""
    import openpyxl as ox

    cdir = tmp_path / "data" / "collateral" / LOAN
    cdir.mkdir(parents=True)
    wb = ox.Workbook()
    ws = wb.active
    ws.append(["Fake listing (invented)"])
    ws.append(["Spc", "Who", "Feet", "Monthly"])
    ws.append(["A1", None, 1000, 2000])
    ws.append(["A2", None, 1000, None])
    ws.append(["Grand", None, 2500, None])
    wb.save(cdir / "fake_rent_roll.xlsx")
    root = cli_conf.make_root(tmp_path / "r", loans=())
    shutil.move(str(tmp_path / "data" / "collateral"), root / "collateral")
    backend = FakeBackend({"extract_rent_roll": _rr_proposal(True)})
    res = run_prepare(root, backend)
    assert res.report["rent_roll_source"] == "ai"
    assert "RR-TIE" in codes(res) and "MODEL-TIE-DISAGREES" in codes(res)
    req = next(r for r in backend.requests if r["task"] != "classify_document")
    assert req["task"] == "extract_rent_roll" and "tie_out" in req["response_schema"]["properties"]
    assert "go back to the pages" in req["system"] and "never from your own sum" in req["system"]


# ---------------------------------------------------------------- statement


def _prop(lines, periods=("FY2025",)) -> StatementProposal:
    return StatementProposal(periods=tuple(StatementPeriod(label=p, months=12, end_date=date(int(p[2:]), 12, 31))
                                           for p in periods),  # dated by MetIQ
                             lines=tuple(StatementLine(label=lb, line_code=c, page=1, quote=lb, amounts=(a,),
                                                       recoverable=r) for lb, c, a, r in lines))


def test_statement_mapping_combines_codes_and_checks_subtotals():
    prop = _prop([("Gross potential rent", "memo", 1000.0, None), ("Base rent", "base_rent", 1000.0, None),
                  ("Loss to lease", "concessions", 50.0, None), ("Vacancy", "vacancy_loss", 50.0, None),
                  ("Parking, fees", "parking", 100.0, None), ("Effective gross income", "egi", 1000.0, None),
                  ("Repairs", "repairs_maintenance", 100.0, False), ("Turnover", "repairs_maintenance", 50.0, False),
                  ("Taxes", "real_estate_taxes", 150.0, True), ("Total opex", "total_opex", 300.0, None),
                  ("NOI", "noi", 700.0, None), ("Reserves", "reserves", 20.0, None)])
    w: list = []
    pc = col.choose_period(prop, date(2025, 12, 31), 12, None, "s.pdf", w)
    assert (pc.start, pc.end, pc.dated, w) == (date(2025, 1, 1), date(2025, 12, 31), True, [])
    notes, maps = [], []
    rows = col.statement_rows(prop, pc, occupancy=0.9, unit_kernel=False, stmt_file="s.pdf", notes=notes, mappings=maps)
    by = {r.line_code: r for r in rows}
    assert LineCode.RESERVES not in by and by[LineCode.REPAIRS_MAINTENANCE].amount == 150
    assert by[LineCode.REPAIRS_MAINTENANCE].line_label == "Repairs and Turnover"
    assert by[LineCode.PARKING].line_label == "Parking fees"  # no commas in labels (V-IN-07)
    assert all("," not in r.line_label for r in rows)
    checks = {c.check: c.ties for c in col.statement_checks(rows, "s.pdf", pc.label)}
    assert checks == {"egi": True, "total_opex": True, "noi": True}
    assert any("below NOI" in n for n in notes) and any("combined" in m["note"] for m in maps)


def test_statement_undated_periods_use_last_column_and_report_a_rent_mismatch():
    """Undated columns (Year 1, Year 2) run oldest to newest: the last is used even when an older column's base rent
    is closer to the rent roll (2026-11-20 synthetic S14: the rent tie picked the oldest year); the mismatch is said."""
    prop = StatementProposal(periods=(StatementPeriod(label="Year 1"), StatementPeriod(label="Year 2")),
                             lines=(StatementLine(label="Base rent", line_code="base_rent", page=1, quote="x",
                                                  amounts=(2880.0, 3000.0)),))
    w: list = []
    pc = col.choose_period(prop, date(2026, 12, 31), 12, 2880.0, "s.pdf", w)
    assert pc.label == "Year 2" and (pc.start, pc.end) == (date(2026, 1, 1), date(2026, 12, 31))
    assert w[0].code == "OPS-PERIOD-UNDATED" and "check the column order" in w[0].message
    w = []
    assert col.choose_period(prop, date(2026, 12, 31), 12, 3000.0, "s.pdf", w).label == "Year 2"
    assert "check the column order" not in w[0].message


def test_base_rent_promoted_from_memo_by_egi_tie_out():
    prop = _prop([("Gross potential rent", "memo", 1000.0, None), ("Vacancy", "vacancy_loss", 100.0, None),
                  ("EGI", "egi", 900.0, None)])
    w: list = []
    fixed = col.repair_base_rent(prop, 0, w, "s.pdf")
    assert fixed.lines[0].line_code == "base_rent" and w[0].code == "OPS-BASE-RENT-REPAIRED"


def test_compare_model_warns_when_model_disagrees_with_code():
    code = [col.TieCheck("s.pdf", "egi", 215.0, 210.0, col.STATEMENT_TOL)]
    w, out = [], []
    col.compare_model((TieOutCheck(check="egi", period="FY2025", stated=215.0, recomputed=215.0, ties=True),), code,
                      "s.pdf", w, out)
    assert [x.code for x in w] == ["MODEL-TIE-DISAGREES"] and out[0].by == "model"


# ---------------------------------------------------------------- end to end (fake provider)


def test_model_rent_roll_read_is_used_as_returned(root):
    """MetIQ's read is the rent roll (2026-11-20, "Just ai reads"): no code parse cross-checks or changes it; a dropped
    suite shows only through the arithmetic tie-out against the roll's own totals."""
    from tests.ingest.collateral_fakes import faithful_rent_roll

    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()

    def misread(req):
        ans = faithful_rent_roll(backend.root, json.dumps(req).encode())
        occ = next(i for i, r in enumerate(ans["rows"]) if r["status"] == "occupied")
        return {**ans, "rows": ans["rows"][:occ] + ans["rows"][occ + 1:]}

    backend.answers["extract_rent_roll"] = misread
    res = run_prepare(root, backend)
    assert res.report["rent_roll_source"] == "ai"
    assert not [w for w in res.report["warnings"] if w["code"] in ("RR-CROSS", "RR-ROW-DROPPED")]


def test_prepare_office_end_to_end_ties_without_warnings(root):
    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()
    res = run_prepare(root, backend)
    assert codes(res) == [], res.report["warnings"]
    b = root / "batches" / BATCH
    assert (b / "rent_roll" / f"{LOAN}.csv").read_text().splitlines()[-1].startswith("VAC-1,VACANT,2000,")
    ops = (b / "operations" / f"{LOAN}.csv").read_text()
    assert "2025-01-01,2025-12-31,actual,base_rent,Base rent,revenue,200000" in ops
    assert "egi,Effective gross income,subtotal,210000" in ops
    ex = AppraisalExtract.model_validate(json.loads((root / "properties" / LOAN / "origination" /
                                                     "appraisal_extract.json").read_text()))
    assert ex.status is ReviewStatus.REVIEWED and ex.reviewed_by == "automatic"
    assert "vacancy_pct" in {p["field"] for p in res.report["placeholders"]}
    assert res.report["appraisal_approval"]["reviewed_by"] == "automatic"
    py = (root / "properties" / LOAN / "property.yaml").read_text()
    assert 'property_name: "Quillfield Office Park"' in py and "INVENTED placeholder" in py
    assert "batches" in res.report_path and (root / res.report_path).exists()
    assert {r["task"] for r in backend.requests} == {"classify_document", "extract_appraisal", "extract_appraisal_mla",
                                                         "extract_statement", "extract_rent_roll",
                                                         "extract_rent_schedule"}
    assert res.report["rent_roll_source"] == "ai" and "RR-CROSS" not in codes(res)  # MetIQ reads every rent roll
    # the appraisal's leasing assumptions and the rent roll's printed schedules are taken as stated: no tie-out
    reads = [r for r in backend.requests if r["task"] not in ("classify_document", "extract_appraisal_mla",
                                                               "extract_rent_schedule")]
    assert all("tie_out" in r["response_schema"]["properties"] for r in reads)
    assert all("Tie-out" in r["system"] or "tie_out" in r["system"] for r in reads)
    # the loan runs from the prepared inputs (gates satisfied by the recorded automatic approval)
    from avm.cli.batch import value_one

    o, _ = value_one(root, BATCH, LOAN, as_of=AS_OF)
    assert o.row.value_reconciled and not any(f.rule_code in ("V-APP-01", "V-AI-01") for f in o.flags)


def test_non_tying_statement_warns_and_model_claim_does_not_hide_it(root):
    write_office_docs(root / "collateral" / LOAN, bad_statement=True)
    res = run_prepare(root, office_backend(bad=True, model_claims_ties=True))
    c = codes(res)
    assert "OPS-TIE" in c and "MODEL-TIE-DISAGREES" in c
    w = next(x for x in res.report["warnings"] if x["code"] == "OPS-TIE")
    assert w["expected"] == 215000 and w["extracted"] == 210000 and w["difference"] == 5000
    assert (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").exists()  # warn, never block


def test_reprepare_reuses_store_and_refuses_hand_edit(root):
    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()
    run_prepare(root, backend)
    n = len(backend.requests)
    res2 = run_prepare(root, backend)
    assert len(backend.requests) == n  # one model read per file (V-AI-02): stored proposals reused
    assert {w["action"] for w in res2.report["written"] if not w["path"].endswith(".xlsx")} == {"unchanged"}
    rr = root / "batches" / BATCH / "rent_roll" / f"{LOAN}.csv"
    rr.write_text(rr.read_text().replace("Fakeco Alpha LLC", "Edited By Hand"))
    ops_before = (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").read_bytes()
    with pytest.raises(col.PrepareRefused, match="edited by hand"):
        run_prepare(root, backend)
    assert "Edited By Hand" in rr.read_text()
    assert (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").read_bytes() == ops_before


def test_hand_built_loans_row_is_not_overwritten(root):
    write_office_docs(root / "collateral" / LOAN)
    b = root / "batches" / BATCH
    b.mkdir(parents=True)
    (b / "loans.csv").write_text("loan_id,property_name,property_type,servicer,as_of,current_balance,maturity_date,include\n"
                                 f"{LOAN},Hand Name,office,Hand Servicer,2025-12-31,1000000,2030-12-31,true\n")
    with pytest.raises(col.PrepareRefused, match="loans.csv"):
        run_prepare(root, office_backend())


def test_bad_ids_and_missing_documents(root):
    with pytest.raises(col.PrepareError):
        run_prepare(root, office_backend(), batch="../x")
    with pytest.raises(col.PrepareError):
        run_prepare(root, office_backend(), loan="a/b")
    with pytest.raises(col.PrepareError, match="no uploaded documents"):
        run_prepare(root, office_backend())


def test_schema_invalid_model_output_is_a_hard_failure(root):
    from avm.ai.provider import ProposalRejected

    write_office_docs(root / "collateral" / LOAN)
    bad = statement_answer()
    bad["lines"][0]["line_code"] = "turnover"  # not an engine code
    with pytest.raises(ProposalRejected):
        run_prepare(root, FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": bad}))
    assert not (root / "batches" / BATCH).exists()


# ---------------------------------------------------------------- review workbook


def test_prepared_inputs_workbook_sheets(root):
    write_office_docs(root / "collateral" / LOAN)
    res = run_prepare(root, office_backend(bad=True))
    wb = openpyxl.load_workbook(root / res.workbook_path)
    assert wb.sheetnames == ["README", "Summary", "Rent roll", "Rent roll source", "Operations", "TTM build", "Appraisal extract",
                             "Tie-out", "Warnings"]
    ws = wb["Tie-out"]
    assert any(isinstance(c.value, str) and c.value.startswith("=") for row in ws.iter_rows(min_row=2) for c in row)


def test_prepared_inputs_workbook_formulas_equal_code(root, tmp_path):
    """Excel must match Python: every recomputed figure, difference and ties flag recalculates to the code's value."""
    from avm.reporting.recalc import recalculate, soffice_path

    if soffice_path() is None:
        pytest.skip("LibreOffice (soffice) not installed")
    for name, bad in (("ok", False), ("bad", True)):
        r = cli_conf.make_root(tmp_path / name, loans=())
        write_office_docs(r / "collateral" / LOAN, bad_statement=bad)
        res = run_prepare(r, office_backend(bad=bad))
        out = recalculate(r / res.workbook_path, tmp_path / f"{name}_recalc.xlsx")
        ws = openpyxl.load_workbook(out, data_only=True)["Tie-out"]
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        checks = res.report["checks"]
        assert len(rows) == len(checks)
        for row, c in zip(rows, checks):
            doc, check, _, stated, rec, diff, _, ties, by, _ = row
            assert (doc, check, by) == (c["document"], c["check"], c["by"])
            if c["recomputed"] is not None:
                assert rec == pytest.approx(c["recomputed"], rel=1e-9, abs=1e-6), (check, rec, c["recomputed"])
            if c["difference"] is not None:
                assert diff == pytest.approx(c["difference"], rel=1e-9, abs=1e-6)
            if c["ties"] is not None:
                assert bool(ties) == bool(c["ties"]), (check, ties, c["ties"])


def test_mf_rent_roll_figures_in_workbook_equal_code(tmp_path):
    """Rent roll source figures (unit-level rows, live SUM / COUNTIF) recalc to the code's figures."""
    from avm.reporting.recalc import recalculate, soffice_path
    from avm.ingest.collateral_workbook import workbook_bytes

    if soffice_path() is None:
        pytest.skip("LibreOffice (soffice) not installed")
    parsed = mf_rent_roll_parsed(tmp_path / "mf.xlsx", gpr=64000)
    checks = col.rent_roll_checks(parsed, "mf.xlsx")
    report = {"loan_id": "X", "batch": "b", "as_of": "2025-12-31", "read": [], "placeholders": [], "notes": [],
              "mappings": [], "warnings": []}
    wbp = tmp_path / "w.xlsx"
    wbp.write_bytes(workbook_bytes(report, [], [], None, parsed.entries, checks))
    ws = openpyxl.load_workbook(recalculate(wbp, tmp_path / "w2.xlsx"), data_only=True)["Tie-out"]
    for row, c in zip(ws.iter_rows(min_row=2, values_only=True), checks):
        assert row[4] == pytest.approx(c.recomputed) and bool(row[7]) == bool(c.ties), c.check


def test_workbook_text_from_documents_is_never_a_formula(tmp_path):
    from avm.ingest.collateral_workbook import workbook_bytes

    report = {"loan_id": "X", "batch": "b", "as_of": "2025-12-31",
              "read": [{"file": "=HYPERLINK(1)", "kind": "other", "used": False, "reason": "+x", "sha256": "0"}],
              "placeholders": [], "notes": ["=cmd|' /C calc'!A0"], "mappings": [], "warnings": []}
    e = RentRollEntry(row_no=3, status="occupied", suite_id="=1+1", tenant_name="@SUM(A1)", area_sf=10, rent_monthly=1)
    p = tmp_path / "w.xlsx"
    p.write_bytes(workbook_bytes(report, [], [], None, [e], []))
    wb = openpyxl.load_workbook(p)
    vals = [c.value for ws in wb for row in ws.iter_rows() for c in row if isinstance(c.value, str)]
    assert "'=HYPERLINK(1)" in vals and "'=1+1" in vals and "'@SUM(A1)" in vals
    assert not any(v in ("=HYPERLINK(1)", "=1+1") for v in vals)


# ---------------------------------------------------------------- CLI


def test_cli_prepare_loan_prints_warnings_and_refuses_hand_edit(root, monkeypatch):
    from typer.testing import CliRunner

    import avm.ai.provider as prov
    from avm.cli.main import app

    write_office_docs(root / "collateral" / LOAN, bad_statement=True)
    backend = office_backend(bad=True)
    monkeypatch.setattr(prov, "build_provider", lambda *a, **k: fake_factory(root, backend)())
    run = CliRunner().invoke(app, ["--data-root", str(root), "prepare-loan", BATCH, LOAN, "--as-of", "2025-12-31"])
    assert run.exit_code == 0, run.output
    assert "WARNING OPS-TIE" in run.output and "created   batches/prep_test/loans.csv" in run.output
    assert "approved automatically" in run.output
    p = root / "batches" / BATCH / "rent_roll" / f"{LOAN}.csv"
    p.write_text(p.read_text() + "\n")
    again = CliRunner().invoke(app, ["--data-root", str(root), "prepare-loan", BATCH, LOAN, "--as-of", "2025-12-31"])
    assert again.exit_code == 1 and "edited by hand" in again.output
    bad = CliRunner().invoke(app, ["--data-root", str(root), "prepare-loan", BATCH, LOAN, "--as-of", "2025-13-01"])
    assert bad.exit_code == 2


# ---------------------------------------------------------------- shared batch files, failures after writing


def test_second_loan_and_existing_hand_built_batch_share_loans_csv(root):
    """loans.csv is shared: only this loan's row is guarded (a second prepared loan, or a new loan in a hand-built
    batch, is added without touching other rows)."""
    write_office_docs(root / "collateral" / LOAN)
    write_office_docs(root / "collateral" / "TST-2")
    run_prepare(root, office_backend())
    run_prepare(root, office_backend(), loan="TST-2")
    text = (root / "batches" / BATCH / "loans.csv").read_text()
    assert f"\n{LOAN}," in text and "\nTST-2," in text
    run_prepare(root, office_backend())  # re-prepare loan 1 after loan 2 changed the shared file: no refusal

    hand = root / "batches" / "hand"
    hand.mkdir()
    (hand / "loans.csv").write_text("loan_id,property_name,property_type,servicer,as_of,current_balance,maturity_date,include\n"
                                    "office_001,Hand Name,office,Hand Servicer,2025-12-31,1000000,2030-12-31,true\n")
    run_prepare(root, office_backend(), batch="hand")
    rows = (hand / "loans.csv").read_text().splitlines()
    assert rows[1] == "office_001,Hand Name,office,Hand Servicer,2025-12-31,1000000,2030-12-31,true"
    assert rows[2].startswith(f"{LOAN},")


def test_reviewer_saving_the_workbook_does_not_block_reprepare(root):
    write_office_docs(root / "collateral" / LOAN)
    res = run_prepare(root, office_backend())
    (root / res.workbook_path).write_bytes(b"saved by a reviewer")
    res2 = run_prepare(root, office_backend())
    assert (root / res2.workbook_path).read_bytes()[:2] == b"PK"


def test_approval_failure_is_a_warning_and_does_not_strand_the_batch(root):
    write_office_docs(root / "collateral" / LOAN)

    def failing(*a, **k):
        raise RuntimeError("approval store unavailable")

    from avm.ai.provider import FileExtractStore
    from avm.cli.prepare_ai import AiReader

    def go(approve):
        return col.prepare_loan(root, BATCH, LOAN, as_of=AS_OF, today=date(2026, 1, 15), approve_extract=approve,
                                ai=AiReader(fake_factory(root, office_backend()), FileExtractStore(root / "extracts"),
                                     classify_db=_classify_db(root)))

    res = go(failing)
    assert "APP-NOT-APPROVED" in codes(res) and res.report["appraisal_approval"] is None
    assert (root / res.report_path).exists()
    res2 = go(approve_extract)  # files are recorded: a later prepare replaces them and approves
    assert res2.report["appraisal_approval"]["reviewed_by"] == "automatic"


def test_invalid_extract_stays_draft_with_warning(root, monkeypatch):
    """A completed draft that fails C.4 validation is not approved (checked before anything is written)."""
    write_office_docs(root / "collateral" / LOAN)

    class Strict(AppraisalExtract):
        @classmethod
        def model_validate(cls, obj, *a, **k):
            if isinstance(obj, dict) and obj.get("reviewed_by") == "automatic" and obj.get("status") == "reviewed":
                raise ValueError("cap_rate out of range")
            return AppraisalExtract.model_validate(obj, *a, **k)

    monkeypatch.setattr(col, "AppraisalExtract", Strict)
    res = run_prepare(root, office_backend())
    assert "APP-INVALID" in codes(res) and res.report["appraisal_approval"] is None
    ex = json.loads((root / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())
    assert ex["status"] == "draft"


def test_ai_rent_roll_text_is_sanitised(tmp_path):
    import openpyxl as ox

    root = cli_conf.make_root(tmp_path, loans=())
    cdir = root / "collateral" / LOAN
    cdir.mkdir(parents=True)
    wb = ox.Workbook()
    ws = wb.active
    ws.append(["Spc", "Who", "Feet", "Monthly"])
    ws.append(["=A1", "@evil", 1000, 2000])
    ws["A2"].data_type = "s"  # literal text, not a formula
    wb.save(cdir / "fake_rent_roll.xlsx")
    ans = _rr_proposal(True)
    ans["rows"] = ans["rows"][:1]
    ans["rows"][0].update(row_no=2, suite_id="=A1", tenant_name="@evil")
    ans["stated"], ans["tie_out"] = [], []
    res = run_prepare(root, FakeBackend({"extract_rent_roll": ans}))
    csv_text = (root / "batches" / BATCH / "rent_roll" / f"{LOAN}.csv").read_text()
    assert "=A1" not in csv_text and "@evil" not in csv_text and "A1,evil" in csv_text
    assert res.report["rent_roll_source"] == "ai"


# ---------------------------------------------------------------- appraisal taken as stated; cross-doc tolerance


def test_cross_tolerance_adds_rent_growth_for_the_gap_to_as_of():
    from datetime import date

    from avm.ingest.collateral import CROSS_TOL, MAX_GAP_YEARS, RENT_GROWTH_ALLOWANCE, cross_tolerance

    tol, note = cross_tolerance(date(2025, 1, 1), date(2025, 12, 31), date(2026, 9, 30))
    assert 0.055 < tol < 0.06 and "a year" in note  # 2% + 3% x ~1.25 years
    assert cross_tolerance(date(2026, 1, 1), date(2026, 12, 31), date(2026, 1, 1))[0] == CROSS_TOL  # no negative gap
    far = cross_tolerance(date(2010, 1, 1), date(2010, 12, 31), date(2026, 9, 30))[0]
    assert far == CROSS_TOL + RENT_GROWTH_ALLOWANCE * MAX_GAP_YEARS


def test_small_components_are_measured_against_gpr():
    from avm.ingest.collateral import TieCheck

    own = TieCheck("rent roll vs statement", "loss_to_lease", 40_000, 51_300, 0.02)
    gpr = TieCheck("rent roll vs statement", "loss_to_lease", 40_000, 51_300, 0.02, scale=2_580_000)
    assert own.ties is False and gpr.ties is True


def test_appraisal_arithmetic_is_never_checked():
    import avm.ingest.collateral as c

    assert not hasattr(c, "appraisal_checks") and not hasattr(c, "APPRAISAL_TOL")


# ---------------------------------------------------------------- several statements: trailing 12 months


YTD_LINES = [
    "Synthetic Operating Statement YTD (invented)",
    "Line Recoverable YTD Jun 2026",
    "Base rent 105,000",
    "Expense recoveries 10,000",
    "Less: vacancy and credit loss (5,000)",
    "Effective gross income 110,000",
    "Real estate taxes Y 20,000",
    "Insurance Y 5,000",
    "Management fee N 10,000",
    "Total operating expenses 35,000",
    "NET OPERATING INCOME 75,000",
]


def ytd_answer() -> dict:
    from tests.ingest.collateral_fakes import _line

    L = YTD_LINES
    out = [_line("Base rent", "base_rent", ["105,000"], L[2]),
           _line("Expense recoveries", "expense_reimbursement", ["10,000"], L[3]),
           _line("Less: vacancy and credit loss", "vacancy_loss", ["(5,000)"], L[4]),
           _line("Effective gross income", "egi", ["110,000"], L[5]),
           _line("Real estate taxes", "real_estate_taxes", ["20,000"], L[6], "true"),
           _line("Insurance", "insurance", ["5,000"], L[7], "true"),
           _line("Management fee", "management_fee", ["10,000"], L[8], "false"),
           _line("Total operating expenses", "total_opex", ["35,000"], L[9]),
           _line("NET OPERATING INCOME", "noi", ["75,000"], L[10])]
    return {"scale": "1", "scale_quote": "", "periods": [{"label": "YTD Jun 2026", "end_date": "2026-06-30", "months": 6}], "lines": out,
            "tie_out": [tie("noi", 75000, 75000, True, "YTD Jun 2026")]}


def test_full_year_and_ytd_statements_blend_into_trailing_12(root):
    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    (cdir / "fake_operating_statement_ytd.pdf").write_bytes(make_pdf([YTD_LINES]))
    fy = statement_answer()
    backend = FakeBackend({"extract_appraisal": appraisal_answer(),
                           "extract_statement": lambda req: ytd_answer() if "YTD Jun 2026" in json.dumps(req) else fy})
    res = run_prepare(root, backend, as_of=date(2026, 6, 30))
    ttm = res.report["ttm"]
    assert ttm["method"] == "blended" and (ttm["start"], ttm["end"]) == ("2025-07-01", "2026-06-30")
    assert "OPS-TTM-BLENDED" in codes(res) and "DOC-DUPLICATE" not in codes(res)
    ops = (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").read_text()
    assert "2025-07-01,2026-06-30,actual,noi,NET OPERATING INCOME,subtotal,145000" in ops  # 75,000 + 6/12 x 140,000
    wb = openpyxl.load_workbook(root / res.workbook_path)
    assert "TTM build" in wb.sheetnames
    # both reads stay live: preparing again reuses them (a second statement never archives the first one's read)
    again = run_prepare(root, backend, as_of=date(2026, 6, 30))
    assert [r["reused"] for r in again.report["ai_runs"]["operating_statement"]] == [True, True]


def test_leased_unit_types_match_the_engine_modules():
    from avm.engine.types import registry
    from avm.ingest.collateral import LEASED_UNIT_TYPES

    for key, allowed in LEASED_UNIT_TYPES.items():
        assert set(allowed) == set(registry.get(key).unit_types), key


def test_leased_unit_type_is_metiqs_space_type():
    """No alias table or size rule (2026-11-21): MetIQ's space type, else the module default with a note."""
    from avm.ingest.collateral import leased_unit_type

    assert leased_unit_type("anchor", "retail") == ("anchor", None)
    assert leased_unit_type("junior_anchor", "retail") == ("junior_anchor", None)
    assert leased_unit_type("", "mall")[0] == "inline" and "no space type" in leased_unit_type("", "mall")[1]
    assert leased_unit_type("office", "industrial") == ("office", None)
    assert leased_unit_type("colo", "office")[0] == "office"  # not an office unit type: default, noted


def test_unit_mix_rent_roll_figures_in_workbook_equal_code(tmp_path):
    """Unit-mix rows (one per type, with non-revenue and non-apartment units outside them) recalc to the code."""
    from avm.ingest.collateral_workbook import workbook_bytes
    from avm.reporting.recalc import recalculate, soffice_path

    if soffice_path() is None:
        pytest.skip("LibreOffice (soffice) not installed")
    mix = [RentRollEntry(row_no=1, status="occupied", suite_id="1x1", unit_count=40, occupied_units=36, rent_monthly=1284,
                         market_rent_monthly=1350, other_charges_monthly=25, area_sf=700),
           RentRollEntry(row_no=2, status="occupied", suite_id="2x2", unit_count=37, occupied_units=34, rent_monthly=1611,
                         market_rent_monthly=1700, vacant_market_rent_monthly=5100, area_sf=1000)]
    parsed = col.ParsedRentRoll(mix, {"unit_count": 89, "occupied_count": 72, "total_sf": 65000,
                                      "inplace_rent_monthly": 100998, "total_charges_monthly": 101898,
                                      "market_rent_monthly": 116900, "vacancy_at_market": 11850,
                                      "loss_to_lease": 5000, "other_units_count": 10, "non_revenue_count": 2},
                                "ai", None, non_revenue=2)
    checks = col.rent_roll_checks(parsed, "rr.pdf")
    report = {"loan_id": "X", "batch": "b", "as_of": "2025-12-31", "read": [], "placeholders": [], "notes": [],
              "mappings": [], "warnings": [], "rent_roll_non_revenue_units": 2, "rent_roll_other_units": 10}
    wbp = tmp_path / "w.xlsx"
    wbp.write_bytes(workbook_bytes(report, [], [], None, parsed.entries, checks))
    ws = openpyxl.load_workbook(recalculate(wbp, tmp_path / "w2.xlsx"), data_only=True)["Tie-out"]
    for row, c in zip(ws.iter_rows(min_row=2, values_only=True), checks):
        if c.recomputed is None:
            continue
        assert row[4] == pytest.approx(c.recomputed), c.check
        assert bool(row[7]) == bool(c.ties), c.check


def _classify_db(root):
    from avm.store.db import Database

    return Database(root / "app.sqlite")


def test_metiq_property_type_corrects_prepare_written_property_yaml_only(root):
    """2026-11-21 (user: "move any and all classification to AI"): the property type is MetIQ's; a property.yaml that
    prepare wrote and nobody edited takes a corrected type, a hand-written one is kept (warning)."""
    from tests.ingest.collateral_fakes import fake_classification

    write_office_docs(root / "collateral" / LOAN)
    run_prepare(root, office_backend())
    py = root / "properties" / LOAN / "property.yaml"
    assert "property_type: office" in py.read_text()
    (root / "app.sqlite").unlink()  # classifications read again, now saying medical office / other
    for suffix in ("-wal", "-shm"):
        (root / f"app.sqlite{suffix}").unlink(missing_ok=True)

    def other(req):
        return {**fake_classification(req), "property_type": "other"}
    res = run_prepare(root, FakeBackend({**office_backend().answers, "classify_document": other}))
    assert "property_type: other" in py.read_text() and "Quillfield Office Park" in py.read_text()
    assert any("property type office -> other" in n for n in res.report["notes"])
    py.write_text(py.read_text().replace("property_type: other", "property_type: office"))  # a person's edit
    (root / "app.sqlite").unlink()
    for suffix in ("-wal", "-shm"):
        (root / f"app.sqlite{suffix}").unlink(missing_ok=True)
    res = run_prepare(root, FakeBackend({**office_backend().answers, "classify_document": other}))
    assert "property_type: office" in py.read_text() and "PROP-TYPE-DIFFERS" in codes(res)  # hand edit kept


def test_a_marked_loan_terms_template_in_the_folder_is_never_classified(root):
    """2026-11-25 review: a marked loan terms template sits beside the appraisal and rent roll.  It is set aside before
    classification, so prepare does not KeyError on it and it is never sent to MetIQ (plan 4.1)."""
    from avm.ingest import loan_template as lt

    cdir = root / "collateral" / LOAN
    cdir.mkdir(parents=True, exist_ok=True)
    write_office_docs(cdir)
    (cdir / "loan_terms.xlsx").write_bytes(lt.template_bytes())
    backend = office_backend()
    res = run_prepare(root, backend)  # must not raise
    sent = [json.loads(r["user"].split("\n\n", 1)[1])["file_name"] for r in backend.requests
            if r["task"] == "classify_document"]
    assert "loan_terms.xlsx" not in sent
    assert "loan_terms.xlsx" not in json.dumps(backend.requests)
    assert "loan_terms.xlsx" not in {r["file"] for r in res.report["read"]}
    assert {r["file"]: r["kind"] for r in res.report["read"]}["fake_rent_roll.xlsx"] == "rent_roll"


# ---------------------------------------------------------------- hotel (2026-11-27)


def test_a_hotel_read_from_documents_is_warned_and_not_valued_without_the_hotel_section(root):
    """MetIQ classifies the property a hotel: prepare writes property.yaml as a hotel and says the hotel inputs come
    from a loan package; the batch then flags the loan V-IN-60 and does not value it (no tenant-lease valuation)."""
    import csv

    import yaml

    from avm.cli.batch import run_batch
    from tests.ingest.collateral_fakes import fake_classification
    from tests.ingest.hotel_fixtures import hotel_library_rows

    cdir = root / "collateral" / LOAN
    cdir.mkdir(parents=True, exist_ok=True)
    write_office_docs(cdir)
    backend = office_backend()
    backend.answers["classify_document"] = lambda req: {**fake_classification(req), "property_type": "hotel"}
    res = run_prepare(root, backend)
    assert "HOTEL-NEEDS-PACKAGE" in codes(res)
    py = yaml.safe_load((root / "properties" / LOAN / "property.yaml").read_text())
    assert py["property_type"] == "hotel"
    with (root / "reference" / "assumptions" / "assumptions.csv").open("a") as f:
        f.write(hotel_library_rows())
    run_batch(root, BATCH)
    out = root / "batches" / BATCH / "output"
    (row,) = [r for r in csv.DictReader((out / "valuations.csv").open()) if r["loan_id"] == LOAN]
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"]
    flags = [r for r in csv.DictReader((out / "validation.csv").open()) if r["loan_id"] == LOAN]
    assert any(f["rule_code"] == "V-IN-60" and "no hotel section" in f["message"] for f in flags)
