"""Batch run: per-loan ``engine_input/{loan}.json`` (C.9) and the serious-flag review gate."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from avm.cli.batch import ENGINE_INPUT_DIR, RERUN_NOTE_KEY, approve_review, load_engine_input, run_batch
from avm.cli.offline import approve_extract
from avm.contracts import EngineInput, ReviewGate
from avm.engine.run import value_loan
from avm.reporting import json_out
from avm.validation import run_engine
from tests.cli.conftest import GOLDENS, LABEL

RESULT_BLOCKS = ("schedule", "rollover", "dcf", "in_place", "indexing", "reconciliation", "bridge", "sensitivities")


def _out(root: Path) -> Path:
    return root / "batches" / LABEL / "output"


def _manifest(root: Path) -> dict:
    return json.loads((_out(root) / "run_manifest.json").read_text())


def _rerun_matches(inp: EngineInput, bridge: Path, tmp: Path) -> None:
    """The engine re-run on ``inp`` reproduces the batch's bridge JSON (values, inputs and flags)."""
    res = value_loan(inp)
    res = res.model_copy(update={"flags": tuple(res.flags) + tuple(run_engine(res))})
    json_out.write(res, tmp / bridge.name)
    again, batch = json_out.read_document(tmp / bridge.name), json_out.read_document(bridge)
    for k in RESULT_BLOCKS:
        assert again[k] == batch[k], (bridge.name, k)
    assert again["inputs"] == batch["inputs"] and again["flags"] == batch["flags"]


def _embed_series(root: Path) -> None:
    (root / "reference" / "config").mkdir(parents=True, exist_ok=True)
    (root / "reference" / "config" / "avm.yaml").write_text("index:\n  embed_series: true\n")


def test_engine_input_with_embedded_series_reruns_alone(root, clock, tmp_path):
    _embed_series(root)
    rep = run_batch(root, LABEL, clock=clock)
    out = _out(root)
    loans = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}
    assert sorted(p.name for p in (out / ENGINE_INPUT_DIR).glob("*.json")) == sorted(f"{g}.json" for g in GOLDENS)
    assert {f"batches/{LABEL}/output/{ENGINE_INPUT_DIR}/{g}.json" for g in GOLDENS} <= {rf.path for rf in rep.run_files}
    for g in GOLDENS:
        f = out / ENGINE_INPUT_DIR / f"{g}.json"
        assert loans[g]["engine_input_sha256"] == hashlib.sha256(f.read_bytes()).hexdigest()
        assert "engine_input_redacted" not in loans[g]
        inp = EngineInput.model_validate_json(f.read_text())  # the file alone
        assert inp.input_hash == loans[g]["input_hash"]
        _rerun_matches(inp, out / "bridge" / f"{g}.json", tmp_path)


def test_engine_input_redacts_ncreif_series_by_default(root, clock, tmp_path, tmp_path_factory):
    from tests.cli.conftest import make_root

    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    loans = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}
    full_root = make_root(tmp_path_factory.mktemp("embedded"))  # same data, series embedded: the series source
    _embed_series(full_root)
    run_batch(full_root, LABEL, clock=clock)
    for g in GOLDENS:
        f = out / ENGINE_INPUT_DIR / f"{g}.json"
        doc = json.loads(f.read_text())
        assert loans[g]["engine_input_sha256"] == hashlib.sha256(f.read_bytes()).hexdigest()
        # H.1: no raw quarterly series on disk, and the file and the manifest say so
        assert loans[g]["engine_input_redacted"] is True
        assert "cannot be re-run from this file alone" in doc[RERUN_NOTE_KEY]
        assert doc["ncreif"]["series_redacted"] is True and "income_return" not in doc["ncreif"]
        assert "input_hash" not in doc
        with pytest.raises(ValueError):
            EngineInput.model_validate_json(f.read_text())
        with pytest.raises(ValueError, match="redacted"):
            load_engine_input(f)
        # with the series from reference/ncreif restored, the engine re-runs exactly
        series = EngineInput.model_validate_json((_out(full_root) / ENGINE_INPUT_DIR / f"{g}.json").read_text()).ncreif
        inp = load_engine_input(f, series)
        assert inp.input_hash == loans[g]["input_hash"]
        _rerun_matches(inp, out / "bridge" / f"{g}.json", tmp_path)


def test_partial_run_keeps_engine_input_and_its_sha(root, clock):
    run_batch(root, LABEL, clock=clock)
    before = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}
    keep = (_out(root) / ENGINE_INPUT_DIR / "mall_001.json").read_bytes()
    run_batch(root, LABEL, loans=["office_001"], clock=clock)
    after = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}
    assert (_out(root) / ENGINE_INPUT_DIR / "mall_001.json").read_bytes() == keep
    assert after == before


def test_review_gate_in_manifest_bridge_and_workbook(root, clock):
    from openpyxl import load_workbook

    rep = run_batch(root, LABEL, clock=clock)
    loans = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}
    # golden loans with no serious flag are final without any sign-off
    for g in ("office_001", "multifamily_001", "storage_001", "seniors_001"):
        assert loans[g]["review_status"] == "FINAL" and "serious_flags" not in loans[g], g
    # datacenter and mall: approach dispersion above V-EN-08 -> valued, pending review
    for g in ("datacenter_002", "mall_001"):
        assert loans[g]["review_status"] == "NEEDS_REVIEW"
        assert [(s["criterion"], s["rule_code"]) for s in loans[g]["serious_flags"]] == [(3, "V-EN-08")]
    by_id = {o.loan_id: o for o in rep.outcomes}
    assert by_id["mall_001"].row.value_reconciled  # still valued
    assert {lo["status"] for lo in loans.values()} <= {"OK", "OK_WITH_WARNINGS"}  # LoanStatus unchanged
    doc = json_out.read_document(_out(root) / "bridge" / "mall_001.json")
    assert doc["meta"]["review_status"] == "NEEDS_REVIEW" and doc["meta"]["serious_flags"][0]["rule_code"] == "V-EN-08"
    ws = load_workbook(_out(root) / "bridge" / "mall_001.xlsx")["Summary"]
    cells = {r[0]: r[1] for r in ws.iter_rows(values_only=True) if r and r[0]}
    assert cells["Review status (serious-flag gate)"] == "NEEDS_REVIEW"
    assert cells["Serious flags (pending human sign-off)"] == "(3) V-EN-08"
    ws = load_workbook(_out(root) / "bridge" / "office_001.xlsx")["Summary"]
    cells = {r[0]: r[1] for r in ws.iter_rows(values_only=True) if r and r[0]}
    assert cells["Review status (serious-flag gate)"] == "FINAL"


def test_draft_extract_is_valued_pending_review_until_extract_approve(root, clock):
    ex_path = root / "properties" / "office_001" / "origination" / "appraisal_extract.json"
    d = json.loads(ex_path.read_text())
    d.update(status="draft", reviewed_by=None, reviewed_at=None)
    ex_path.write_text(json.dumps(d))
    rep = run_batch(root, LABEL, loans=None, clock=clock)
    o = next(o for o in rep.outcomes if o.loan_id == "office_001")
    assert o.review_status is ReviewGate.NEEDS_REVIEW and o.row.value_reconciled
    assert [(s.criterion, s.rule_code) for s in o.serious_flags] == [(1, "V-APP-01")]
    approve_extract(root, "office_001", "reviewer")  # the human sign-off, recorded as before
    rep = run_batch(root, LABEL, clock=clock)
    o = next(o for o in rep.outcomes if o.loan_id == "office_001")
    assert o.review_status is ReviewGate.FINAL and o.serious_flags == ()


def test_review_approve_signs_off_until_the_input_changes(root, clock):
    from openpyxl import load_workbook

    from avm.cli.batch import BatchError

    run_batch(root, LABEL, clock=clock)
    with pytest.raises(BatchError, match="not pending review"):
        approve_review(root, LABEL, "office_001", "reviewer")  # FINAL: nothing to sign
    so_path = approve_review(root, LABEL, "mall_001", "reviewer", today=date(2026, 11, 20))
    assert so_path == root / "properties" / "mall_001" / "review_signoff.json"
    before = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}["mall_001"]
    run_batch(root, LABEL, clock=clock)
    lo = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}["mall_001"]
    assert lo["review_status"] == "FINAL" and lo["review_signoff"]["approved_by"] == "reviewer"
    assert lo["review_signoff"]["input_hash"] == lo["input_hash"] == before["input_hash"]
    assert [s["rule_code"] for s in lo["serious_flags"]] == ["V-EN-08"]  # still listed, now signed off
    ws = load_workbook(_out(root) / "bridge" / "mall_001.xlsx")["Summary"]
    row = next(r for r in ws.iter_rows(values_only=True) if r and r[0] == "Review status (serious-flag gate)")
    assert row[1:3] == ("FINAL", "signed off by reviewer on 2026-11-20")
    # a changed input invalidates the sign-off automatically
    py = root / "properties" / "mall_001" / "property.yaml"
    py.write_text(py.read_text().replace("Golden Mall One", "Golden Mall Renamed"))
    run_batch(root, LABEL, clock=clock)
    lo = {lo["loan_id"]: lo for lo in _manifest(root)["loans"]}["mall_001"]
    assert lo["input_hash"] != before["input_hash"]
    assert lo["review_status"] == "NEEDS_REVIEW" and "review_signoff" not in lo


def test_review_approve_refers_draft_extracts_to_extract_approve(root, clock):
    from avm.cli.batch import BatchError

    ex_path = root / "properties" / "office_001" / "origination" / "appraisal_extract.json"
    d = json.loads(ex_path.read_text())
    d.update(status="draft", reviewed_by=None, reviewed_at=None)
    ex_path.write_text(json.dumps(d))
    run_batch(root, LABEL, clock=clock)
    with pytest.raises(BatchError, match="extract-approve"):
        approve_review(root, LABEL, "office_001", "reviewer")
