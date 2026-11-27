"""MetIQ's read of the rent roll's printed rent and recovery schedules (2026-11-23, user: "Build the code and logic
and prompts for rent schedules").  Fakes only: no network, no model calls."""

from __future__ import annotations

import json

import pytest

from avm.ai.documents import validate_schedule
from avm.ai.errors import ProposalRejected
from avm.ai.schemas import ExtractionRequest, Page, ScheduleSuite, extraction_response_schema
from avm.contracts import RentSchedule
from avm.contracts.prepare import ScheduleProposal
from avm.ingest import collateral as col
from tests.ingest.collateral_fakes import FakeBackend, appraisal_answer, statement_answer, write_office_docs
from tests.ingest.test_collateral import AS_OF, BATCH, LOAN, cli_conf, run_prepare


def _c(suites, start, amount, basis="total_month", kind="rent", status="explicit", page=1, end="", code=""):
    return {"suite_ids": suites, "kind": kind, "code": code, "start": start, "end": end, "amount": amount, "basis": basis,
            "status": status, "page": page, "quote": f"{start} {amount}", "note": ""}


ANSWER = {"found": True, "note": "", "charges": [
    _c(["100"], "2025-01-01", "10,416.67"), _c(["100"], "2027-01-01", "11,000.00"),
    _c(["100"], "2028-01-01", "11,500.00"),
    _c(["100", "200"], "2026-01-01", "8,000.00", kind="recovery"),
], "lease_through": [{"suite_ids": ["200"], "through": "2031-05-31", "status": "explicit", "page": 1,
                      "quote": "renewal to 5/31/2031", "note": ""}]}


def test_reply_validates_and_unknown_suites_drop_the_charge():
    p = validate_schedule({**ANSWER, "charges": ANSWER["charges"] + [_c(["100", "999"], "2027-01-01", "5")]},
                          {1}, {"100", "200"})
    assert p.found and len(p.charges) == 4 and "1 entries left out" in p.note
    assert p.charges[0].amount == 10416.67 and p.charges[3].suite_ids == ("100", "200")
    assert p.lease_through[0].through.isoformat() == "2031-05-31"


@pytest.mark.parametrize("bad, match", [
    ({**ANSWER, "charges": [_c(["100"], "2027-01-01", "1", page=9)]}, "page"),
    ({**ANSWER, "charges": [_c(["100"], "2027-01-01", "1", basis="per_unit")]}, "not allowed"),
    ({k: v for k, v in ANSWER.items() if k != "note"}, "missing keys"),
])
def test_malformed_replies_are_rejected(bad, match):
    with pytest.raises(ProposalRejected, match=match):
        validate_schedule(bad, {1}, {"100", "200"})


def test_response_schema_names_the_rent_roll_suites():
    req = ExtractionRequest(doc_type="rent_schedule", target_schema=(), pages=(Page(page_no=1, text=""),),
                            suites=(ScheduleSuite(suite_id="100"), ScheduleSuite(suite_id="200")))
    s = extraction_response_schema(req)
    assert s["properties"]["charges"]["items"]["properties"]["suite_ids"]["items"]["enum"] == ["100", "200"]


def test_a_charge_for_several_suites_is_split_by_area():
    p = ScheduleProposal.model_validate(validate_schedule(ANSWER, {1}, {"100", "200"}).model_dump())
    rows = [{"suite_id": "100", "area_sf": 5000}, {"suite_id": "200", "area_sf": 3000}]
    s = col.schedule_from_read(p, rows, "a" * 64, "rr.xlsx")
    rec = {x.suite_id: x.amount for x in s.steps if x.kind == "recovery"}
    assert rec == {"100": 5000.0, "200": 3000.0}
    assert all("together" in x.note for x in s.steps if x.kind == "recovery")


def _prepare(tmp_path, schedule):
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    write_office_docs(root / "collateral" / LOAN)
    answers = {"extract_appraisal": appraisal_answer(), "extract_statement": statement_answer()}
    if schedule is not None:
        answers["extract_rent_schedule"] = schedule
    backend = FakeBackend(answers)
    return root, backend, run_prepare(root, backend)


def test_prepare_writes_the_schedule_and_the_valuation_uses_it(tmp_path, monkeypatch):
    monkeypatch.delenv("AVM_NO_MODEL_CALLS", raising=False)
    from avm.cli.batch import value_one

    vals = {}
    for name, answer in (("none", None), ("sched", ANSWER)):
        root, backend, res = _prepare(tmp_path / name, answer)
        assert "RR-SCHEDULE-UNREAD" not in [w["code"] for w in res.report["warnings"]]
        f = root / "batches" / BATCH / "rent_schedule" / f"{LOAN}.json"
        s = RentSchedule.model_validate_json(f.read_text())
        assert s.file_sha256 and s.source_file
        assert len(s.steps) == (5 if answer else 0)
        req = next(r for r in backend.requests if r["task"] == "extract_rent_schedule")
        assert {x["suite_id"] for x in json.loads(req["user"].split("\n\n", 1)[1])["suites"]} == {"100", "200"}
        o, _ = value_one(root, BATCH, LOAN, as_of=AS_OF)
        vals[name] = o.row.value_dcf
        if answer:
            from avm.monitor.metrics import loan_assessment
            from avm.store.db import Database
            from avm.store.history import record_history
            from avm.store.migrations import migrate

            db = Database(tmp_path / "app.db")
            migrate(db)
            assert record_history(db, LOAN, res.history)["rent_schedule"] == 6  # 5 steps + 1 later lease end
            served = loan_assessment(db, LOAN)["rent_schedule"]
            assert {(r["suite_id"], r["kind"]) for r in served} >= {("100", "rent"), ("200", "lease_through")}
            # a later roll that prints no schedule: the tab shows none, never the earlier roll's (code review)
            import copy
            h2 = copy.deepcopy(res.history)
            for rr in h2["rent_rolls"]:
                rr["snapshot"]["file_sha256"] = "b" * 64
                rr["snapshot"]["as_of_date"] = "2099-01-01"
            h2["rent_schedule"] = {"file_sha256": "b" * 64, "file_name": "later.xlsx", "rows": []}
            record_history(db, LOAN, h2)
            assert loan_assessment(db, LOAN)["rent_schedule"] == []
            k = len(backend.requests)
            run_prepare(root, backend)  # read once: stored under its own key
            assert len(backend.requests) == k
    assert vals["sched"] != vals["none"]


def test_failed_schedule_read_warns_and_writes_an_empty_schedule(tmp_path):
    root, _, res = _prepare(tmp_path, {"found": True, "note": "", "charges": "garbled", "lease_through": []})
    assert "RR-SCHEDULE-UNREAD" in [w["code"] for w in res.report["warnings"]]
    s = RentSchedule.model_validate_json((root / "batches" / BATCH / "rent_schedule" / f"{LOAN}.json").read_text())
    assert not s.steps and not s.lease_through
