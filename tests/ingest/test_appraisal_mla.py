"""The appraisal's market leasing assumptions (MLA): a MetIQ read of its own, recorded in a structured form and never
used by the valuation (2026-11-22, user: "we should pull marekt rent and other MLAs into a structured format in the
system as well. we will consider later if and how we want to use that informaton in the engine").  No network."""

from __future__ import annotations

import json
from datetime import date

import pytest

from avm.ai.documents import mla_response_schema, validate_mla
from avm.ai.errors import ProposalRejected
from avm.ai.provider import FileExtractStore
from avm.ai.schemas import ExtractionRequest, Page, extraction_response_schema
from avm.cli.offline import approve_extract
from avm.cli.prepare_ai import AiReader
from avm.ingest import collateral as col
from avm.store.db import Database
from avm.store.history import record_history
from avm.store.migrations import migrate
from tests.ingest.collateral_fakes import FakeBackend, appraisal_answer, fake_factory, statement_answer, write_office_docs
from tests.ingest.test_collateral import AS_OF, BATCH, LOAN, _classify_db, cli_conf


def _a(label, stype, name, value, unit, page=1):
    return {"space_type_label": label, "space_type": stype, "name": name, "value": value, "unit": unit, "page": page,
            "quote": f"{label} {name} {value}"}


MLA_ANSWER = {"found": True, "note": "", "assumptions": [
    _a("Office", "office", "market_rent", "$28.50", "usd_psf_year"),
    _a("Office", "office", "renewal_probability", "0.70", "rate"),
    _a("Office", "office", "downtime_months", "9", "months"),
    _a("Office", "office", "ti_new", "45.00", "usd_psf"),
    _a("Office", "office", "lc_new", "0.06", "rate"),
    _a("Office", "office", "recovery_type", "Base year", "text"),
    _a("Retail", "retail", "market_rent", "32", "usd_psf_year"),
    _a("", "property", "general_vacancy_pct", "0.05", "rate"),
    _a("", "property", "market_rent_growth", "-0.01", "rate"),
]}


def _t(pid, name, value, unit, page=1):
    return {"profile_id": pid, "name": name, "value": value, "unit": unit, "from_year": 0, "to_year": 0,
            "page": page, "quote": f"{pid} {name} {value}"}


def _p(pid, label, scope, stype, basis="dcf_input"):
    return {"profile_id": pid, "label": label, "scope": scope, "space_type": stype, "basis": basis, "floors": "",
            "size_min_sf": "", "size_max_sf": "", "area_sf": "", "page": 1, "quote": label or "property"}


MLA_V4_ANSWER = {"found": True, "note": "", "profiles": [
    _p("P1", "Office", "space_type", "office"), _p("P2", "Retail", "space_type", "retail"),
    _p("P3", "", "property", "", basis="conclusion")], "terms": [
    _t("P1", "market_rent", "28.50", "usd_psf_year"), _t("P1", "renewal_probability", "0.70", "rate"),
    _t("P1", "downtime_months", "9", "months"), _t("P1", "ti_new", "45.00", "usd_psf"),
    _t("P1", "lc_new", "0.06", "rate"), _t("P1", "recovery_type", "Base year", "text"),
    _t("P2", "market_rent", "32", "usd_psf_year"), _t("P3", "general_vacancy_pct", "0.05", "rate"),
    _t("P3", "market_rent_growth", "-0.01", "rate")], "assignments": []}


def test_wire_reply_validates_with_signs_text_and_space_types():
    prop = validate_mla(MLA_ANSWER, {1})
    by = {(e.space_type_label, e.name): e for e in prop.entries}
    assert prop.found and len(prop.entries) == 9
    assert by[("Office", "market_rent")].value == 28.5 and by[("Office", "market_rent")].unit == "usd_psf_year"
    assert by[("Office", "recovery_type")].value is None and by[("Office", "recovery_type")].text == "Base year"
    assert by[("", "market_rent_growth")].value == -0.01 and by[("", "general_vacancy_pct")].space_type == "property"


@pytest.mark.parametrize("extra, match", [
    ([_a("Office", "office", "market_rent", "29", "usd_psf_year")], "given twice"),
    ([_a("Office", "office", "market_rent", "28", "usd_psf_year", page=7)], "page"),
    ([_a("Office", "office", "cap_rate", "0.07", "rate")], "name"),
    ([_a("Office", "office", "market_rent", "", "usd_psf_year")], "empty value"),
])
def test_a_bad_entry_is_left_out_and_named_the_rest_kept(extra, match):
    prop = validate_mla({**MLA_ANSWER, "assumptions": MLA_ANSWER["assumptions"] + extra}, {1})
    assert match in prop.note
    assert len(prop.entries) == 9 and prop.found


def test_found_false_with_entries_is_read_as_found():
    prop = validate_mla({**MLA_ANSWER, "found": False}, {1})
    assert prop.found and len(prop.entries) == 9 and "found was false" in prop.note


def test_a_bad_entry_never_rejects_the_part():
    prop = validate_mla({**MLA_ANSWER, "assumptions": MLA_ANSWER["assumptions"] + [
        _a("Office", "office", "cap_rate", "0.07", "rate")]}, {1})
    assert len(prop.entries) == 9 and "cap_rate" in prop.note


def test_a_long_note_is_clipped_not_rejected():
    prop = validate_mla({**MLA_ANSWER, "note": "n" * 2000}, {1})
    assert len(prop.note) == 500 and len(prop.entries) == 9


def test_request_schema_has_no_optional_keys():
    req = ExtractionRequest(doc_type="appraisal_mla", target_schema=(), pages=(Page(page_no=1, text="x"),))
    schema = extraction_response_schema(req)
    assert schema == mla_response_schema([1])
    item = schema["properties"]["assumptions"]["items"]
    assert set(item["required"]) == set(item["properties"]) and not item["additionalProperties"]


def _prepare(root, backend):
    return col.prepare_loan(root, BATCH, LOAN, as_of=AS_OF,
                            ai=AiReader(fake_factory(root, backend), FileExtractStore(root / "extracts"),
                                        classify_db=_classify_db(root)),
                            approve_extract=approve_extract, today=date(2026, 1, 15))


def test_prepare_records_the_mla_and_the_valuation_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("AVM_NO_MODEL_CALLS", raising=False)
    from avm.cli.batch import value_one

    values = {}
    for answer in (None, MLA_V4_ANSWER):
        root = cli_conf.make_root(tmp_path / ("with" if answer else "without"), loans=("office_001",))
        write_office_docs(root / "collateral" / LOAN)
        answers = {"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer()}
        if answer:
            answers["extract_appraisal_mla"] = answer
        backend = FakeBackend(answers)
        res = _prepare(root, backend)
        assert "APP-MLA-UNREAD" not in [w["code"] for w in res.report["warnings"]]
        doc = json.loads((root / "properties" / LOAN / "origination" / "appraisal_mla.json").read_text())
        assert doc["format"] == "avm.appraisal_mla.v2" and doc["found"] is bool(answer)
        assert len(doc["terms"]) == (9 if answer else 0) and len(doc["profiles"]) == (3 if answer else 0)
        # its own store key: the appraisal extract under the PDF's sha is untouched
        assert json.loads((root / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())["status"] == "reviewed"
        o, _ = value_one(root, BATCH, LOAN, as_of=AS_OF)
        values[bool(answer)] = (o.row.value_reconciled, o.row.value_dcf, o.row.value_cap)
        if answer:
            # history: one row per assumption and space type, served with the loan
            db = Database(tmp_path / "app.db")
            migrate(db)
            n = record_history(db, LOAN, res.history)
            assert n["appraisal_mla_terms"] == 9
            from avm.monitor.metrics import loan_assessment

            out = loan_assessment(db, LOAN)
            assert {(r["profile_id"], r["name"]) for r in out["appraisal_mla_terms"]} >= {
                ("P1", "market_rent"), ("P3", "general_vacancy_pct")}
            assert len(out["appraisal_mla_profiles"]) == 3 and out["appraisal_mla"] == []
            # read once: a second prepare reuses the stored read (also with the reviewed appraisal extract reused)
            k = len(backend.requests)
            _prepare(root, backend)
            assert len(backend.requests) == k
    assert values[True] == values[False]  # recorded only: the valuation does not read it


def test_failed_mla_read_warns_and_prepare_goes_on(tmp_path):
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer(),
                           "extract_appraisal_mla": {"found": True, "note": "", "profiles": "garbled", "terms": [], "assignments": []}})
    res = _prepare(root, backend)
    assert "APP-MLA-UNREAD" in [w["code"] for w in res.report["warnings"]]
    assert (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").exists()
    assert not (root / "properties" / LOAN / "origination" / "appraisal_mla.json").exists()


def test_odd_figures_are_kept_as_text_and_dashes_left_out():
    prop = validate_mla({"found": True, "note": "", "assumptions": [
        _a("Office", "office", "renewal_probability", "65%", "rate"),
        _a("Office", "office", "free_rent_new_months", "-", "months"),
        _a("Office", "office", "downtime_months", "9", "months"),
    ]}, {1})
    by = {e.name: e for e in prop.entries}
    assert set(by) == {"renewal_probability", "downtime_months"}
    assert by["renewal_probability"].unit == "text" and by["renewal_probability"].text == "65%"


def test_stored_shape_with_a_repeat_is_refused():
    from avm.contracts.prepare import MlaProposal

    e = {"space_type_label": "Office", "space_type": "office", "name": "market_rent", "value": 28.5, "unit": "usd_psf_year",
         "page": 1, "quote": "x"}
    with pytest.raises(ValueError, match="given twice"):
        MlaProposal.model_validate({"found": True, "entries": [e, {**e, "space_type_label": "Office "}]})


def test_unreadable_pdf_on_reuse_warns_and_stale_file_is_cleared(tmp_path, monkeypatch):
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer(),
                           "extract_appraisal_mla": MLA_V4_ANSWER})
    _prepare(root, backend)
    mla_file = root / "properties" / LOAN / "origination" / "appraisal_mla.json"
    assert json.loads(mla_file.read_text())["terms"]
    # the reviewed appraisal extract is reused; opening the PDF for the MLA read is refused: a warning, not a refusal
    real = col.read_pdf

    def refuse(path):
        if path.suffix == ".pdf" and "apprais" in path.name:
            raise col.PrepareRefused(f"{path.name}: too large")
        return real(path)
    monkeypatch.setattr(col, "read_pdf", refuse)
    res = _prepare(root, backend)
    assert "APP-MLA-UNREAD" in [w["code"] for w in res.report["warnings"]]
    assert json.loads(mla_file.read_text())["terms"]  # same appraisal: its recorded MLA stays
    monkeypatch.setattr(col, "read_pdf", real)


def test_stale_mla_file_is_cleared_for_a_new_appraisal(tmp_path):
    """An earlier appraisal's MLA file never stands next to a new appraisal whose MLA was not read."""
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer(),
                           "extract_appraisal_mla": MLA_V4_ANSWER})
    _prepare(root, backend)
    mla_file = root / "properties" / LOAN / "origination" / "appraisal_mla.json"
    old_sha = json.loads(mla_file.read_text())["appraisal_sha256"]
    from tests.ingest.collateral_fakes import APPRAISAL_LINES, make_pdf

    backend.answers["extract_appraisal_mla"] = {"found": True, "note": "", "profiles": "garbled", "terms": [],
                                                "assignments": []}
    (root / "collateral" / LOAN / "fake_appraisal_summary.pdf").write_bytes(make_pdf([APPRAISAL_LINES + ["Revised"]]))
    res = _prepare(root, backend)
    now = json.loads(mla_file.read_text())
    assert now["read"] is False and now["terms"] == [] and now["appraisal_sha256"] not in (old_sha, None)


def test_dashboard_shows_the_most_recently_recorded_mla(tmp_path):
    from avm.monitor.metrics import loan_assessment

    db = Database(tmp_path / "app.db")
    migrate(db)
    e = {"space_type_label": "Office", "space_type": "office", "name": "market_rent", "value": 20.0, "text": "",
         "unit": "usd_psf_year", "page": 1, "quote": "x"}
    record_history(db, LOAN, {"appraisal_mla": {"file_sha256": "a" * 64, "file_name": "old.pdf", "entries": [e]}})
    record_history(db, LOAN, {"appraisal_mla": {"file_sha256": "b" * 64, "file_name": "new.pdf",
                                                "entries": [{**e, "value": 30.0}]}})
    rows = loan_assessment(db, LOAN)["appraisal_mla"]
    assert [(r["file_name"], r["value"]) for r in rows] == [("new.pdf", 30.0)]


def test_new_appraisal_after_a_reuse_run_is_not_taken_for_a_hand_edit(tmp_path):
    """Prepare twice (the second reuses the reviewed extract), then a new appraisal PDF: prepared, not refused as a
    hand edit of appraisal_extract.json (pre-existing bug found in review, 2026-11-22)."""
    from tests.ingest.collateral_fakes import APPRAISAL_LINES, make_pdf

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    backend = FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer()})
    _prepare(root, backend)
    res = _prepare(root, backend)
    ex = f"properties/{LOAN}/origination/appraisal_extract.json"
    assert any(w["path"] == ex and w["action"] == "unchanged" for w in res.report["written"])
    (root / "collateral" / LOAN / "fake_appraisal_summary.pdf").write_bytes(make_pdf([APPRAISAL_LINES + ["Revised"]]))
    res = _prepare(root, backend)
    assert any(w["path"] == ex and w["action"] == "replaced" for w in res.report["written"])
