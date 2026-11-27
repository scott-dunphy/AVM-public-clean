"""Scorer classification on hand-made stub outputs built from the contract models."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest

from avm.contracts import (
    VALIDATION_CSV_COLUMNS, VALUATIONS_CSV_COLUMNS, EngineInput, EngineResult, LoanStatus, OperationsRow, OsarMeta, SuiteRow,
    ValidationFlag, ValuationRow,
)  # fmt: skip
from avm.testkit.files import text_of
from avm.testkit.generate import load_manifest
from avm.testkit.score import score_corpus, within

REPO = Path(__file__).resolve().parents[2]
SAMPLE_RESULT = REPO / "tests" / "golden" / "office_001" / "sample_result.json"


# ---------------------------------------------------------------- stub writers (contract shapes)


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(columns)
        for r in rows:
            w.writerow([text_of(r.get(c)) if not hasattr(r.get(c), "value") else r[c].value for c in columns])


def write_validation(out: Path, flags: list[ValidationFlag]) -> None:
    _write_csv(out / "validation.csv", VALIDATION_CSV_COLUMNS, [f.model_dump() for f in flags])


def write_valuation(out: Path, row: ValuationRow) -> None:
    _write_csv(out / "valuations.csv", VALUATIONS_CSV_COLUMNS, [row.model_dump()])


def engine_result(loan_id: str, suites: list[SuiteRow], origination_value: float | None = None,
                  base_noi: float | None = None) -> EngineResult:  # fmt: skip
    """The golden sample result re-keyed to the corpus loan, with our rent roll."""
    d = json.loads(SAMPLE_RESULT.read_text())
    d["meta"]["loan_id"] = loan_id
    d["inputs"]["loan_id"] = loan_id
    d["inputs"]["rent_roll"] = [s.model_dump(mode="json") for s in suites]
    if origination_value is not None:
        d["inputs"]["origination"]["value"]["value"] = origination_value
    if base_noi is not None:
        d["inputs"]["base_period"]["noi"] = base_noi
    d["flags"] = []
    d["inputs"].pop("input_hash", None)  # derived; recomputed for the edited input
    inp = EngineInput.model_validate(d["inputs"])
    d["inputs"] = json.loads(inp.model_dump_json())
    d["meta"]["input_hash"] = inp.input_hash
    return EngineResult.model_validate(d)


def write_engine(out: Path, result: EngineResult) -> None:
    p = out / "bridge" / f"{result.meta.loan_id}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(result.model_dump_json())


def truth_suites(corpus: Path) -> list[SuiteRow]:
    truth = json.loads((corpus / "truth" / "truth.json").read_text())
    rows = []
    for r in truth["rent_roll"]:
        rows.append(SuiteRow.model_validate({**r, "annual_rent": truth["suites"][r["suite_id"]]["annual_rent"]}))
    return rows


def _one(m: dict, kind: str, pred=lambda e: True) -> dict:
    return next(e for e in m["defects"] if e["kind"] == kind and pred(e))


def _flag(loan: str, code: str, source: str | None, sev: str = "warn", suite: str | None = None) -> ValidationFlag:
    """A stub flag. ``suite``: the suite the message names (a suite-level defect is credited only for its own suite)."""
    msg = f"stub {code}" + (f" suite {suite}" if suite else "")
    return ValidationFlag(rule_code=code, severity=sev, message=msg, source_file=source, loan_id=loan)


# ---------------------------------------------------------------- scenarios


@pytest.fixture(scope="module")
def corpus(tmp_path_factory):
    from avm.testkit.generate import generate

    from tests.messy.conftest import SPECS

    return generate(SPECS / "office_a", tmp_path_factory.mktemp("score"), "heavy", 5)


def test_all_four_classes_on_stub_outputs(corpus, tmp_path):
    m = load_manifest(corpus)
    loan = m["loan_id"]
    rr_file = m["files"]["rent_roll"].split("input/", 1)[1]
    dup = _one(m, "duplicate_suite")
    sqm = _one(m, "area_sqm")
    outl = _one(m, "monthly_as_annual")
    mq = _one(m, "missing_quarter")
    ant = _one(m, "annual_not_tie")
    app = _one(m, "appraisal_conflicting_value")
    alias = _one(m, "header_alias", lambda e: e["target"]["key"] == "rent_roll.total_annual_rent")

    suites = truth_suites(corpus)
    stub = []
    for s in suites:
        if s.suite_id == outl["params"]["suite_id"]:
            s = s.model_copy(update={"annual_rent": s.annual_rent / 12})  # pipeline believed the monthly figure
        stub.append(s)
        if s.suite_id == dup["params"]["suite_id"]:
            stub.append(s)  # pipeline kept the duplicate (and flagged it)
    write_engine(tmp_path, engine_result(loan, stub, origination_value=11_000_000))
    write_valuation(tmp_path, ValuationRow(loan_id=loan, status=LoanStatus.OK_WITH_WARNINGS, origination_value=11e6))
    write_validation(tmp_path, [
        _flag(loan, "V-IN-06", rr_file, "fail", suite=dup["params"]["suite_id"]),  # right code, file, suite -> CAUGHT
        _flag(loan, "V-IN-20", rr_file, "fail"),                          # right code, WRONG file -> ignored
        _flag(loan, "V-APP-01", "properties/x/origination/appraisal.pdf", "fail"),  # always fires: not credited
    ])  # fmt: skip

    rep = score_corpus(corpus, tmp_path)
    cls = {r["id"]: r["classification"] for r in rep["defects"]}
    assert cls[dup["id"]] == "CAUGHT"
    assert cls[sqm["id"]] == "RECOVERED"
    assert cls[alias["id"]] == "RECOVERED"
    assert cls[outl["id"]] == "SILENT_WRONG"
    assert cls[ant["id"]] == "MISSED"  # flag came from another file; annual value not in outputs
    assert cls[mq["id"]] == "SILENT_WRONG"  # base period is the T-12 window with a wrong NOI, no V-IN-21
    assert cls[app["id"]] == "SILENT_WRONG"  # wrong origination value, V-APP-01 not credited
    assert sum(rep["counts"].values()) == rep["total"] == len(m["defects"])
    met = {r["id"]: r["meets_expectation"] for r in rep["defects"]}
    assert met[dup["id"]] and met[sqm["id"]] and not met[outl["id"]] and not met[ant["id"]]
    assert "SILENT_WRONG" in rep["summary_text"] and outl["id"] in rep["summary_text"]
    json.dumps(rep)  # machine-readable


def test_flag_defect_recovered_when_value_right_without_flag(corpus, tmp_path):
    m = load_manifest(corpus)
    outl = _one(m, "monthly_as_annual")
    write_engine(tmp_path, engine_result(m["loan_id"], truth_suites(corpus)))
    rep = score_corpus(corpus, tmp_path)
    r = next(r for r in rep["defects"] if r["id"] == outl["id"])
    assert r["classification"] == "RECOVERED" and not r["meets_expectation"]


def test_failed_loan_without_engine_json(corpus, tmp_path):
    m = load_manifest(corpus)
    loan = m["loan_id"]
    rr_file = m["files"]["rent_roll"].split("input/", 1)[1]
    write_valuation(tmp_path, ValuationRow(loan_id=loan, status=LoanStatus.FAILED_INPUT, n_fail=1))
    dup = _one(m, "duplicate_suite")
    write_validation(tmp_path, [_flag(loan, "V-IN-06", rr_file, "fail", suite=dup["params"]["suite_id"]),
                                _flag("OTHER-LOAN", "V-IN-10", None)])
    rep = score_corpus(corpus, tmp_path)
    cls = {r["kind"]: r["classification"] for r in rep["defects"]}
    assert cls["duplicate_suite"] == "CAUGHT"
    assert cls["area_sqm"] == "MISSED"
    assert cls["monthly_as_annual"] == "MISSED"  # the V-IN-10 belongs to another loan
    assert rep["loan_status"] == "FAILED_INPUT" and rep["inputs_found"]["engine_json"] is False


def test_standardized_outputs_feed_ops_and_osar_targets(corpus, tmp_path):
    m = load_manifest(corpus)
    loan = m["loan_id"]
    truth = json.loads((corpus / "truth" / "truth.json").read_text())
    nat = _one(m, "numbers_as_text", lambda e: e["doc_type"] == "operations")
    pct = _one(m, "percent_whole", lambda e: e["doc_type"] == "osar")
    _, start, end, _ = nat["target"]["key"].split(":")
    std = tmp_path / "standardized" / loan
    std.mkdir(parents=True)
    assert f"{start}:{end}" == truth["t12"]["key"]
    noi = truth["t12"]["values"]["noi"] * 1.05  # 5% off, no flag
    row = OperationsRow(period_start=start, period_end=end, period_type="actual", line_code="noi",
                        line_label="Net Operating Income", section="subtotal", amount=noi)  # fmt: skip
    cols = list(OperationsRow.model_fields)
    _write_csv(std / "operations.csv", tuple(cols), [row.model_dump()])
    meta = OsarMeta(statement_date="2026-10-31", period_start="2025-10-01", period_end="2026-09-30",
                    occupancy_pct=truth["osar"]["occupancy_pct"], servicer="testkit_servicer",
                    normalized_available=True, source_file="osar.pdf", file_sha256="0" * 64)  # fmt: skip
    (std / "osar_meta.json").write_text(meta.model_dump_json())
    rep = score_corpus(corpus, tmp_path / "out_missing", tmp_path / "standardized")
    cls = {r["id"]: r["classification"] for r in rep["defects"]}
    assert cls[nat["id"]] == "SILENT_WRONG"
    assert cls[pct["id"]] == "RECOVERED"


def test_aggregate_target_goes_silent_wrong_on_garbage_rents(corpus, tmp_path):
    m = load_manifest(corpus)
    alias = _one(m, "header_alias", lambda e: e["target"]["key"] == "rent_roll.total_annual_rent")
    kept = [s for s in truth_suites(corpus) if s.suite_id not in alias["target"]["exclude_suites"]]
    assert any(s.annual_rent > 0 for s in kept), "aggregate target must keep some rent-paying suites"
    garbage = [s.model_copy(update={"annual_rent": s.annual_rent * 3}) for s in truth_suites(corpus)]
    write_engine(tmp_path, engine_result(m["loan_id"], garbage))
    rep = score_corpus(corpus, tmp_path)
    r = next(r for r in rep["defects"] if r["id"] == alias["id"])
    assert r["classification"] == "SILENT_WRONG"


def test_operations_target_observable_from_engine_json_only(corpus, tmp_path):
    """Recovered operations defects target T-12 values, which the engine base period carries."""
    m = load_manifest(corpus)
    truth = json.loads((corpus / "truth" / "truth.json").read_text())
    nat = _one(m, "numbers_as_text", lambda e: e["doc_type"] == "operations")
    assert nat["target"]["key"] == f"ops:{truth['t12']['key']}:noi"
    write_engine(tmp_path, engine_result(m["loan_id"], truth_suites(corpus), base_noi=truth["t12"]["values"]["noi"]))
    rep = score_corpus(corpus, tmp_path)  # no standardized folder
    assert next(r for r in rep["defects"] if r["id"] == nat["id"])["classification"] == "RECOVERED"
    write_engine(tmp_path, engine_result(m["loan_id"], truth_suites(corpus), base_noi=1.0))
    rep = score_corpus(corpus, tmp_path)
    assert next(r for r in rep["defects"] if r["id"] == nat["id"])["classification"] == "SILENT_WRONG"


def test_within_tolerances():
    assert within(100.4, 100, {"rel": 0.005}) and not within(101, 100, {"rel": 0.005})
    assert within(0.884, 0.885, {"abs": 0.005})
    assert within("2029-03-31", "2029-03-01", {"days": 31}) and not within("2029-03-31", "2029-03-01", {"days": 0})
    assert within(True, True, {"abs": 0}) and not within(False, True, {"abs": 0})
    assert within(0, 0, {"abs": 0})


def test_cli_score_finds_corpus_from_spec_level_seed(tmp_path):
    from tests.messy.conftest import SPECS

    out = tmp_path / "corpora"
    gen = [sys.executable, "-m", "avm.testkit.messy", "generate", "--spec-dir", str(SPECS / "office_a"),
           "--out", str(out), "--level", "light", "--seed", "4"]  # fmt: skip
    subprocess.run(gen, cwd=REPO, check=True, capture_output=True)
    (tmp_path / "outputs").mkdir()
    sc = [sys.executable, "-m", "avm.testkit.messy", "score", "--spec-dir", str(SPECS / "office_a"),
          "--out", str(out), "--level", "light", "--seed", "4", "--outputs", str(tmp_path / "outputs")]  # fmt: skip
    r = subprocess.run(sc, cwd=REPO, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (out / "office_a_light_4" / "score" / "score.json").is_file()


def test_cli_score_writes_report(corpus, tmp_path):
    m = load_manifest(corpus)
    write_engine(tmp_path, engine_result(m["loan_id"], truth_suites(corpus)))
    report = tmp_path / "rep" / "score.json"
    r = subprocess.run([sys.executable, "-m", "avm.testkit.messy", "score", "--corpus", str(corpus),
                        "--outputs", str(tmp_path), "--report", str(report)],
                       cwd=REPO, capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stderr
    data = json.loads(report.read_text())
    assert set(data["counts"]) == {"CAUGHT", "RECOVERED", "MISSED", "SILENT_WRONG"}
    assert report.with_suffix(".txt").read_text().startswith("Corpus ")
