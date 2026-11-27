"""Document JSONs (avm.document_read.v1): one document's read made outside the app, used in place of MetIQ's read
(2026-11-22, user)."""

from __future__ import annotations

import csv
import json
import socket
from datetime import date
from pathlib import Path

import pytest

from avm.ai import guard
from avm.ingest import collateral as col
from avm.cli.document_json import (DOCUMENT_READ_FORMAT, DocumentReadError, GivenReads, document_read_schema,
                                      load_reads, parse_document_read, save_read)
from avm.store.extracts import extract_store
from tests.ingest.collateral_fakes import office_backend, write_office_docs
from tests.ingest.test_collateral import AS_OF, BATCH, LOAN, approve_extract, cli_conf, run_prepare

SKILL = Path(__file__).resolve().parents[2] / "skills" / "avm-loan-package"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a document JSON test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def _metiq_reads(root: Path) -> dict[str, dict]:
    """The fake MetIQ's reads of the office documents, as document JSONs (what the skill would write)."""
    store = extract_store(root)
    cdir = root / "collateral" / LOAN
    out = {}
    for f, kind, key in (("fake_appraisal_summary.pdf", "appraisal", lambda s: s),
                         ("fake_operating_statement.pdf", "operating_statement", lambda s: col._stmt_key(s, pdf=True)),
                         ("fake_rent_roll.xlsx", "rent_roll", col._rr_key)):
        sha = col.file_sha256(cdir / f)
        e = store.get(key(sha))
        read = {k: v for k, v in e.proposal.items() if k != "ai_run_id"}
        out[f] = {"format": DOCUMENT_READ_FORMAT, "kind": kind, "source": {"file_name": f, "sha256": sha},
                  "property_type": "office", "prepared_by": "test", "read": read}
    return out


def _wire_reads(root: Path) -> dict[str, dict]:
    """The same reads as MetIQ's replies (the shape its prompts ask for, and the skill writes)."""
    from avm.ingest.readers import read_file
    from tests.ingest.collateral_fakes import appraisal_answer, fixture_rent_roll_entries, statement_answer

    cdir = root / "collateral" / LOAN

    def cell(k, v):
        if k in ("row_no", "status"):
            return v
        return "" if v is None else (v.isoformat() if hasattr(v, "isoformat") else str(v))

    rr = {"rows": [{k: cell(k, v) for k, v in e.model_dump().items()}
                   for e in fixture_rent_roll_entries(read_file(cdir / "fake_rent_roll.xlsx"))],
          "stated": [], "tie_out": []}
    out = {}
    for f, kind, read in (("fake_appraisal_summary.pdf", "appraisal", appraisal_answer()),
                          ("fake_operating_statement.pdf", "operating_statement", statement_answer()),
                          ("fake_rent_roll.xlsx", "rent_roll", rr)):
        out[f] = {"format": DOCUMENT_READ_FORMAT, "kind": kind, "property_type": "office",
                  "source": {"file_name": f, "sha256": col.file_sha256(cdir / f)}, "read": read}
    return out


def _rows(path: Path) -> list[dict]:
    return list(csv.DictReader(path.open()))


@pytest.mark.parametrize("shape", ["metiq_reply", "stored"])
def test_document_jsons_prepare_exactly_as_metiq_reads_with_no_model_call(tmp_path, monkeypatch, shape):
    a = cli_conf.make_root(tmp_path / "a", loans=("office_001",))
    write_office_docs(a / "collateral" / LOAN)
    run_prepare(a, office_backend())
    reads = _metiq_reads(a) if shape == "stored" else _wire_reads(a)

    b = cli_conf.make_root(tmp_path / "b", loans=("office_001",))
    import shutil
    shutil.copytree(a / "collateral" / LOAN, b / "collateral" / LOAN)  # the same bytes (a spreadsheet re-made differs)
    for body in reads.values():
        save_read(b, LOAN, json.dumps(body).encode())
    calls = []
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what))
    given = GivenReads(load_reads(b, LOAN))
    with guard.no_model_calls():
        res = col.prepare_loan(b, BATCH, LOAN, as_of=AS_OF, ai=given, approve_extract=approve_extract,
                               today=date(2026, 1, 15), only=sorted(reads))
    assert calls == []
    for rel in (f"batches/{BATCH}/operations/{LOAN}.csv", f"batches/{BATCH}/rent_roll/{LOAN}.csv"):
        assert _rows(b / rel) == _rows(a / rel), rel
    ex_a = json.loads((a / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())
    ex_b = json.loads((b / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())
    for k in ("value_as_is", "cap_rate", "noi"):
        assert ex_b[k]["value"] == ex_a[k]["value"]
    notes = " ".join(res.report["notes"])
    assert "read from document JSON properties/TST-1/document_reads/" in notes
    # history for the loan dashboard comes through as well
    assert res.history["rent_rolls"] and res.history["statement_periods"]
    # nothing was stored as a MetIQ read: MetIQ can still read these documents once it is on
    store = extract_store(b)
    for f in reads:
        assert store.get(col.file_sha256(b / "collateral" / LOAN / f)) is None


def test_a_document_without_json_is_refused_not_read(tmp_path):
    b = cli_conf.make_root(tmp_path / "b", loans=("office_001",))
    write_office_docs(b / "collateral" / LOAN)
    given = GivenReads({})
    with guard.no_model_calls(), pytest.raises(col.PrepareRefused):
        col.prepare_loan(b, BATCH, LOAN, as_of=AS_OF, ai=given, approve_extract=approve_extract,
                         only=["fake_operating_statement.pdf"])


def test_invalid_document_jsons_are_refused_with_a_reason():
    good = {"format": DOCUMENT_READ_FORMAT, "kind": "rent_roll", "source": {"file_name": "rr.xlsx", "sha256": "a" * 64},
            "read": {"rows": []}}
    parse_document_read(json.dumps(good))
    for bad, msg in (({**good, "format": "x"}, "not a document JSON"),
                     ({**good, "kind": "lease"}, "does not validate"),
                     ({**good, "source": {"file_name": "rr.xlsx", "sha256": "XYZ"}}, "does not validate"),
                     ({**good, "read": {"rows": "nope"}}, "not a valid rent_roll read")):
        with pytest.raises(DocumentReadError, match=msg):
            parse_document_read(json.dumps(bad))


def test_skill_ships_the_document_read_schema():
    shipped = json.loads((SKILL / "references" / "document_read.schema.json").read_text())
    assert shipped == json.loads(json.dumps(document_read_schema())), \
        "regenerate skills/avm-loan-package/references/document_read.schema.json"


def test_skill_ships_metiq_reading_rules_and_valid_examples():
    from avm.cli.document_json import read_rules_markdown

    assert (SKILL / "references" / "document_read_rules.md").read_text() == read_rules_markdown(), \
        "regenerate skills/avm-loan-package/references/document_read_rules.md"
    kinds = set()
    for p in sorted((SKILL / "references").glob("example_document_read_*.json")):
        kinds.add(parse_document_read(p.read_bytes()).kind)
    assert kinds == {"appraisal", "rent_roll", "operating_statement"}


def test_metiq_reply_shape_is_checked_like_metiq_reply():
    """The read is MetIQ's reply as its prompt asks: figures as printed are parsed the same way, and a reply MetIQ's
    checks would reject is refused."""
    ex = json.loads((SKILL / "references" / "example_document_read_statement.json").read_text())
    dr = parse_document_read(json.dumps(ex))
    first = dr.read["lines"][0]
    assert all(isinstance(a, float) for a in first["amounts"])
    bad = json.loads(json.dumps(ex))
    bad["read"]["lines"][0]["line_code"] = "not_a_code"
    with pytest.raises(DocumentReadError, match="line_code"):
        parse_document_read(json.dumps(bad))
    bad = json.loads(json.dumps(ex))
    bad["read"]["lines"][0]["amounts"] = bad["read"]["lines"][0]["amounts"][:1]
    with pytest.raises(DocumentReadError, match="amounts"):
        parse_document_read(json.dumps(bad))


def test_skill_document_checker(tmp_path):
    import subprocess
    import sys

    ref = SKILL / "references"
    ok = subprocess.run([sys.executable, str(ref / "validate_document_read.py"), *sorted(
        str(p) for p in ref.glob("example_document_read_*.json"))], capture_output=True, text=True)
    assert ok.returncode == 0 or "jsonschema is not installed" in ok.stdout, ok.stdout
    assert "ERROR" not in ok.stdout, ok.stdout
    docs = tmp_path / "docs"
    write_office_docs(docs)
    ex = json.loads((ref / "example_document_read_rent_roll.json").read_text())
    ex["source"]["sha256"] = "0" * 64
    (docs / "rr.json").write_text(json.dumps(ex))
    bad = subprocess.run([sys.executable, str(ref / "validate_document_read.py"), str(docs / "rr.json"),
                          "--docs", str(docs)], capture_output=True, text=True)
    assert bad.returncode == 1 and "matches no file" in bad.stdout and "has no document JSON" in bad.stdout


def test_one_document_json_at_a_time(tmp_path):
    """What the skill tells the user about one document's JSON: a rent roll or an appraisal alone is enough to
    prepare; a statement alone is not for a new property (no area); JSONs given one at a time are all kept and used."""
    b = cli_conf.make_root(tmp_path / "b", loans=("office_001",))
    write_office_docs(b / "collateral" / LOAN)
    reads = _wire_reads(b)

    def prep():
        with guard.no_model_calls():
            return col.prepare_loan(b, BATCH, LOAN, as_of=AS_OF, ai=GivenReads(load_reads(b, LOAN)),
                                    approve_extract=approve_extract, today=date(2026, 1, 15),
                                    only=sorted(f for f, r in reads.items()
                                                if col.file_sha256(b / "collateral" / LOAN / f) in load_reads(b, LOAN)))

    save_read(b, LOAN, json.dumps(reads["fake_operating_statement.pdf"]).encode())
    with pytest.raises(col.PrepareRefused, match="NRA"):
        prep()
    save_read(b, LOAN, json.dumps(reads["fake_rent_roll.xlsx"]).encode())
    res = prep()
    assert "DOC-MISSING" in codes_of(res)  # the appraisal
    save_read(b, LOAN, json.dumps(reads["fake_appraisal_summary.pdf"]).encode())
    assert len(load_reads(b, LOAN)) == 3
    assert "DOC-MISSING" not in codes_of(prep())


def codes_of(res) -> list[str]:
    return [w["code"] for w in res.report["warnings"]]


def test_json_reads_are_reported_as_json_and_never_mark_metiq_reads_reviewed(tmp_path, monkeypatch):
    """2026-11-22 code review: the report says the reads came from document JSONs (not MetIQ), and a MetIQ draft of
    the same appraisal stays a draft (only MetIQ's own read can be approved as MetIQ's)."""
    from avm.cli.offline import prepare_loan_inputs

    a = cli_conf.make_root(tmp_path / "a", loans=("office_001",))
    write_office_docs(a / "collateral" / LOAN)
    run_prepare(a, office_backend())
    reads = _wire_reads(a)
    store = extract_store(a)
    app_sha = col.file_sha256(a / "collateral" / LOAN / "fake_appraisal_summary.pdf")
    monkeypatch.setattr(type(store), "get", lambda self, sha, _g=type(store).get: (
        (lambda e: e.model_copy(update={"status": "draft"}) if e is not None and sha == app_sha else e)(_g(self, sha))))
    marked = []
    monkeypatch.setattr(type(store), "mark_reviewed", lambda self, *x, **k: marked.append(x))
    for body in reads.values():
        save_read(a, LOAN, json.dumps(body).encode())
    (a / "properties" / LOAN / "origination" / "appraisal_extract.json").unlink()  # drafted again, then approved
    with guard.no_model_calls_on_this_thread():
        res = prepare_loan_inputs(a, BATCH + "_j", LOAN, as_of=AS_OF, batch_files=False, only=sorted(reads),
                                  reader=GivenReads(load_reads(a, LOAN)), today=date(2026, 1, 15))
    assert marked == []
    notes = " ".join(res.report["notes"])
    assert "read by the model (MetIQ)" not in notes
    runs = res.report["ai_runs"]
    assert runs["rent_roll"]["given"] and runs["rent_roll"]["reused"] is False
    assert all(r["given"] for r in runs["operating_statement"]) and runs["appraisal"]["given"]


def test_appraisal_json_carries_market_leasing_assumptions(tmp_path, monkeypatch):
    """An appraisal JSON's ``mla`` (2026-11-22, user): recorded from the JSON with no model call, as MetIQ's MLA read
    would be; the other kinds cannot carry one, and a JSON without one records nothing."""
    a = cli_conf.make_root(tmp_path / "a", loans=("office_001",))
    write_office_docs(a / "collateral" / LOAN)
    run_prepare(a, office_backend())
    reads = _wire_reads(a)
    example = json.loads((SKILL / "references" / "example_document_read_appraisal.json").read_text())
    reads["fake_appraisal_summary.pdf"]["mla"] = example["mla"]
    b = cli_conf.make_root(tmp_path / "b", loans=("office_001",))
    import shutil
    shutil.copytree(a / "collateral" / LOAN, b / "collateral" / LOAN)
    for body in reads.values():
        save_read(b, LOAN, json.dumps(body).encode())
    calls = []
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what))
    with guard.no_model_calls():
        res = col.prepare_loan(b, BATCH, LOAN, as_of=AS_OF, ai=GivenReads(load_reads(b, LOAN)),
                               approve_extract=approve_extract, today=date(2026, 1, 15), only=sorted(reads))
    assert calls == [] and "APP-MLA-UNREAD" not in codes_of(res)
    doc = json.loads((b / "properties" / LOAN / "origination" / "appraisal_mla.json").read_text())
    assert doc["found"] and doc["given"].startswith("properties/TST-1/document_reads/")
    assert doc["format"] == "avm.appraisal_mla.v2"
    by = {(e["profile_id"], e["name"]): e for e in doc["terms"]}
    assert by[("P1", "market_rent")]["value"] == 28.5 and by[("P1", "recovery_type")]["text"] == "Base year"
    assert res.history["appraisal_mla"]["terms"] and any("appraisal MLA: read from document JSON" in n
                                                           for n in res.report["notes"])
    # only an appraisal carries one; a bad one is refused with a reason
    rr = dict(reads["fake_rent_roll.xlsx"], mla=example["mla"])
    with pytest.raises(DocumentReadError, match="only an appraisal"):
        parse_document_read(json.dumps(rr))
    bad = dict(reads["fake_appraisal_summary.pdf"], mla={**example["mla"], "found": False})
    got = parse_document_read(json.dumps(bad))  # warn, never block: the profiles are kept and read as found
    assert got.mla["found"] is True and "found was false" in got.mla["note"]
    # an appraisal JSON without `mla`: nothing recorded, no read attempted
    c = cli_conf.make_root(tmp_path / "c", loans=("office_001",))
    shutil.copytree(a / "collateral" / LOAN, c / "collateral" / LOAN)
    del reads["fake_appraisal_summary.pdf"]["mla"]
    for body in reads.values():
        save_read(c, LOAN, json.dumps(body).encode())
    with guard.no_model_calls():
        res = col.prepare_loan(c, BATCH, LOAN, as_of=AS_OF, ai=GivenReads(load_reads(c, LOAN)),
                               approve_extract=approve_extract, today=date(2026, 1, 15), only=sorted(reads))
    assert not (c / "properties" / LOAN / "origination" / "appraisal_mla.json").exists()
    assert res.history["appraisal_mla"] is None and calls == []


def test_a_rent_roll_json_carries_its_printed_schedule(tmp_path, monkeypatch):
    """The rent roll JSON's ``schedule`` (2026-11-23) is the schedule read: written beside the roll, no model call."""
    from avm.contracts import RentSchedule

    a = cli_conf.make_root(tmp_path / "a", loans=("office_001",))
    write_office_docs(a / "collateral" / LOAN)
    run_prepare(a, office_backend())
    reads = _wire_reads(a)
    reads["fake_rent_roll.xlsx"]["schedule"] = {"found": True, "note": "", "lease_through": [], "charges": [
        {"suite_ids": ["100"], "kind": "rent", "code": "RNT", "start": "2025-01-01", "end": "", "amount": "10416.67",
         "basis": "total_month", "status": "explicit", "page": 1, "quote": "RNT 1/1/2025 10,416.67", "note": ""},
        {"suite_ids": ["100"], "kind": "rent", "code": "RNT", "start": "2027-01-01", "end": "", "amount": "11000",
         "basis": "total_month", "status": "explicit", "page": 1, "quote": "RNT 1/1/2027 11,000.00", "note": ""}]}
    b = cli_conf.make_root(tmp_path / "b", loans=("office_001",))
    import shutil
    shutil.copytree(a / "collateral" / LOAN, b / "collateral" / LOAN)
    for body in reads.values():
        save_read(b, LOAN, json.dumps(body).encode())
    calls = []
    monkeypatch.setattr(guard, "ensure_model_calls_allowed", lambda what="": calls.append(what))
    with guard.no_model_calls():
        res = col.prepare_loan(b, BATCH, LOAN, as_of=AS_OF, ai=GivenReads(load_reads(b, LOAN)),
                               approve_extract=approve_extract, today=date(2026, 1, 15), only=sorted(reads))
    assert calls == []
    s = RentSchedule.model_validate_json((b / "batches" / BATCH / "rent_schedule" / f"{LOAN}.json").read_text())
    assert [(x.suite_id, x.code, x.amount) for x in s.steps] == [("100", "RNT", 10416.67), ("100", "RNT", 11000.0)]
    assert res.report["ai_runs"]["rent_schedule"]["given"]


def test_v4_appraisal_mla_round_trips_through_the_document_json():
    """2026-11-26 (MLA v2 in the appraisal JSON): the skill example's v4 `mla` (profiles, terms with lease years and
    $/SF commissions, assignments with at_expiry) parses, keeps every entry, and re-parses to the same figures."""
    from avm.cli.document_json import parse_document_read

    raw = (SKILL / "references" / "example_document_read_appraisal.json").read_bytes()
    once = parse_document_read(raw)
    assert len(once.mla["profiles"]) >= 2 and len(once.mla["assignments"]) >= 2
    assert "left out" not in once.mla["note"]
    lc = sorted((t["from_year"], t["to_year"], t["unit"]) for t in once.mla["terms"] if t["name"] == "lc_new")
    assert lc == [(1, 5, "usd_psf"), (6, 10, "usd_psf")]
    assert {a["at_expiry"] for a in once.mla["assignments"]} == {"renew", "market"}
    again = parse_document_read(once.model_dump_json(by_alias=False).encode())
    assert again.mla == once.mla
