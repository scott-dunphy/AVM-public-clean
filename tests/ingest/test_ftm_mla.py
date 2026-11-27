"""Final transaction memo (FTM) as the back-up for the appraisal's market leasing (user, 2026-11-27)."""

from __future__ import annotations

import json
from datetime import date

from avm.cli.batch import _appraisal_mla
from avm.ingest.collateral import _mla_usable, appraisal_mla_doc
from avm.ingest.mla import ftm_read_current
from avm.ingest.package import appraisal_mla, import_package, parse_package
from avm.cli.document_json import KINDS
from avm.ai.classify import DOC_KINDS
from tests.ingest.test_package import _approve, _package

FTM_ROWS = [{"unit_type": "office", "recovery_structure": "net", "page": 22, "quote": "NNN"}]


def _pkg(*, appraisal_rows: bool, ftm: bool, drop_appraisal: bool = False):
    p = _package()
    if appraisal_rows:
        p["appraisal"]["market_leasing"] = [{"unit_type": "office", "recovery_structure": "base_year", "page": 40,
                                              "quote": "modified gross"}]
    else:
        p["appraisal"]["market_leasing"] = []
        p["appraisal"]["mla_assignments"] = []
    if ftm:
        p["final_transaction_memo"] = {"file_name": "ftm.pdf", "market_leasing": FTM_ROWS}
    if drop_appraisal:
        p.pop("appraisal")
    return parse_package(json.dumps(p).encode())


def test_the_memo_is_a_document_kind_of_its_own():
    assert "final_transaction_memo" in DOC_KINDS and "final_transaction_memo" in KINDS
    assert "appraisal" in DOC_KINDS  # the appraisal stays a kind


def test_the_appraisals_leasing_wins_when_it_has_rows():
    pkg = _pkg(appraisal_rows=True, ftm=True)
    doc = appraisal_mla(pkg, "a" * 64)
    assert doc is not None and doc["source_kind"] == "appraisal"


def test_the_memo_backs_up_an_appraisal_with_no_leasing_rows():
    pkg = _pkg(appraisal_rows=False, ftm=True)
    doc = appraisal_mla(pkg, "a" * 64)
    assert doc is not None and doc["source_kind"] == "final_transaction_memo" and doc["found"]
    assert doc["profiles"] and _mla_usable({"proposal": doc})


def test_no_leasing_in_either_document_gives_no_mla():
    assert appraisal_mla(_pkg(appraisal_rows=False, ftm=False), "a" * 64) is None


def test_package_without_an_appraisal_writes_the_memos_leasing(tmp_path):
    p = _package()
    p.pop("appraisal")
    p["final_transaction_memo"] = {"file_name": "ftm.pdf", "market_leasing": FTM_ROWS}
    import_package(tmp_path, "b1", json.dumps(p), approve_extract=_approve, today=date(2026, 11, 27))
    path = tmp_path / "properties" / "office_001" / "origination" / "appraisal_mla.json"
    doc = json.loads(path.read_text())
    assert doc["source_kind"] == "final_transaction_memo" and doc["found"]
    entries = _appraisal_mla(path, None, None)  # no appraisal extract on file: the package's memo read is the one
    assert entries and entries[0]["text"] == "net"


def test_a_memo_read_from_a_pdf_is_checked_against_the_memo_pdf(tmp_path):
    ftm = tmp_path / "final_transaction_memo.pdf"
    ftm.write_bytes(b"%PDF-1.7 memo")
    import hashlib

    sha = hashlib.sha256(ftm.read_bytes()).hexdigest()
    got = {"proposal": {"found": True, "profiles": [{"profile_id": "p1"}], "terms": [], "assignments": []},
           "ai_run_id": "r1"}
    doc = appraisal_mla_doc(got, sha, "properties/x/origination/ftm/final_transaction_memo.pdf",
                            source_kind="final_transaction_memo")
    path = tmp_path / "appraisal_mla.json"
    path.write_text(json.dumps(doc))
    assert ftm_read_current(doc, ftm, None)
    ftm.write_bytes(b"%PDF-1.7 changed")
    assert not ftm_read_current(doc, ftm, None)
    assert not ftm_read_current(doc, None, None)


def test_prepare_uses_the_memo_when_there_is_no_appraisal(tmp_path, monkeypatch):
    """End to end through prepare: no appraisal, a memo with market leasing; the memo's MLA is recorded as such."""
    monkeypatch.delenv("AVM_NO_MODEL_CALLS", raising=False)
    from tests.ingest import collateral_fakes as cf
    from tests.ingest import test_appraisal_mla as tam

    root = tam.cli_conf.make_root(tmp_path, loans=("office_001",))
    cdir = root / "collateral" / tam.LOAN
    cdir.mkdir(parents=True)
    (cdir / "fake_operating_statement.pdf").write_bytes(cf.make_pdf([cf.STATEMENT_LINES]))
    cf.write_office_rent_roll(cdir / "fake_rent_roll.xlsx")
    (cdir / "fake_ftm_memo.pdf").write_bytes(cf.make_pdf([["Final transaction memo", "Market rent $30.00 psf"]]))
    backend = cf.FakeBackend({"extract_statement": cf.statement_answer(),
                              "extract_appraisal_mla": tam.MLA_V4_ANSWER})
    res = tam._prepare(root, backend)
    codes = [w["code"] for w in res.report["warnings"]]
    assert "MLA-FROM-FTM" in codes
    origin = root / "properties" / tam.LOAN / "origination"
    doc = json.loads((origin / "appraisal_mla.json").read_text())
    assert doc["source_kind"] == "final_transaction_memo" and doc["found"] and doc["profiles"]
    assert (origin / "ftm" / "final_transaction_memo.pdf").exists()
    assert not (origin / "appraisal.pdf").exists()
