"""MLA v2 read path (2026-11-26): v4 validation (a bad entry is left out, never the part), the in-memory adaptation of
v1 reads, the chunk-prefixed merge, the match rule, the forced re-read, and the store and dashboard shape.  No model
calls: every reply is a canned dict."""

from __future__ import annotations

import pytest

from avm.ai.documents import validate_locate, validate_match, validate_mla_v4
from avm.ai.stores import ExtractEntry, FileExtractStore
from avm.cli.prepare_ai import AiReader, _join_mla, _mla_chunks, _mla_key, _remap_mla, force_mla_reread, reread_mla
from avm.contracts.prepare import MlaProposalV2
from avm.ingest.collateral import DocPage, mla_legacy_entries, mla_needs_match
from avm.ingest.mla import adapt_v1


def _t(pid, name, value, unit, page=1, from_year=0, to_year=0):
    return {"profile_id": pid, "name": name, "value": value, "unit": unit, "from_year": from_year, "to_year": to_year,
            "page": page, "quote": f"{pid} {name}"}


def _p(pid, label, scope="space_type", stype="office", basis="dcf_input", page=1, **kw):
    return {"profile_id": pid, "label": label, "scope": scope, "space_type": stype, "basis": basis,
            "floors": kw.get("floors", ""), "size_min_sf": kw.get("size_min_sf", ""),
            "size_max_sf": kw.get("size_max_sf", ""), "area_sf": kw.get("area_sf", ""), "page": page,
            "quote": f"{label} column"}


def _reply(**kw):
    base = {"found": True, "note": "", "profiles": [_p("P1", "Category A", scope="suite", stype="office")],
            "terms": [_t("P1", "market_rent", "28.75", "usd_psf_year"),
                      _t("P1", "lc_new", "0.04", "rate"),
                      _t("P1", "lc_new", "0.03", "rate", from_year=6, to_year=10)],
            "assignments": [{"profile_id": "P1", "suite": "101", "tenant": "Category A", "area_sf": "1,200",
                             "floor": "1", "vacant": False, "at_expiry": "market", "page": 1, "quote": "101 Category A"}]}
    base.update(kw)
    return base


def test_v4_reply_validates_with_stepped_terms_and_assignments():
    prop = validate_mla_v4(_reply(), {1})
    assert prop.found and len(prop.profiles) == 1 and len(prop.assignments) == 1
    by = {(t.name, t.from_year): t for t in prop.terms}
    assert by[("market_rent", None)].value == 28.75
    assert by[("lc_new", 6)].to_year == 10 and by[("lc_new", None)].value == 0.04
    assert prop.assignments[0].area_sf == 1200.0 and prop.assignments[0].at_expiry == "market"


def test_a_bad_entry_is_left_out_and_named_the_part_is_kept():
    bad = _reply(terms=_reply()["terms"] + [_t("P1", "cap_rate", "0.07", "rate"),
                                            _t("P9", "market_rent", "30", "usd_psf_year"),
                                            _t("P1", "market_rent", "30", "usd_psf_year", page=7)])
    prop = validate_mla_v4(bad, {1})
    assert len(prop.terms) == 3 and "cap_rate" in prop.note and "P9" in prop.note and "page" in prop.note


def test_a_long_note_is_clipped_and_a_malformed_reply_is_refused():
    assert len(validate_mla_v4(_reply(note="n" * 2000), {1}).note) == 500
    with pytest.raises(Exception, match="found must be a boolean"):
        validate_mla_v4(_reply(found="yes"), {1})


def test_found_false_with_profiles_is_read_as_found():
    prop = validate_mla_v4(_reply(found=False), {1})
    assert prop.found and "found was false" in prop.note


def test_legacy_v1_read_is_adapted_in_memory_with_its_figures():
    v1 = {"found": True, "note": "", "entries": [
        {"space_type_label": "Office", "space_type": "office", "name": "market_rent", "value": 28.5,
         "text": "", "unit": "usd_psf_year", "page": 3, "quote": "q"},
        {"space_type_label": "", "space_type": "property", "name": "general_vacancy_pct", "value": 0.05,
         "text": "", "unit": "rate", "page": 4, "quote": "q"},
        {"space_type_label": "Office", "space_type": "office", "name": "recovery_structure", "value": None,
         "text": "net", "unit": "text", "page": 3, "quote": "q"}]}
    prop = adapt_v1(v1)
    assert {p.basis for p in prop.profiles} == {"legacy"} and len(prop.profiles) == 2
    assert [t.name for t in prop.terms if t.profile_id == prop.profiles[0].profile_id] == [
        "market_rent", "recovery_structure"]
    back = mla_legacy_entries(prop.model_dump(mode="json"))
    assert {(e["space_type_label"], e["name"]) for e in back} == {
        ("Office", "market_rent"), ("", "general_vacancy_pct"), ("Office", "recovery_structure")}


def test_legacy_adapter_keeps_a_package_entry_with_no_page():
    prop = adapt_v1({"found": True, "entries": [{"space_type_label": "office", "space_type": "office",
                                                         "name": "recovery_structure", "value": None, "text": "net",
                                                         "unit": "text", "page": None, "quote": ""}]})
    assert prop.terms[0].page == 0 and prop.profiles[0].page is None


def test_chunked_parts_merge_with_prefixed_profile_ids_and_moved_pages():
    part = validate_mla_v4(_reply(), {1, 2})
    one = _remap_mla(part, lambda p: p + 84, "c1-")
    two = _remap_mla(part, lambda p: p + 168, "c2-")
    merged = _join_mla([one, two])
    # the same column read in both parts is one profile: the first part's (2026-11-26 review), its terms kept once
    assert [p.profile_id for p in merged.profiles] == ["c1-P1"]
    assert all(t.profile_id == "c1-P1" for t in merged.terms)
    assert [t.page for t in merged.terms] == [85, 85, 85]
    MlaProposalV2.model_validate(merged.model_dump(mode="json"))  # consistent as a contract


def test_chunks_and_keys_keep_the_legacy_key_for_a_short_report():
    assert _mla_chunks(40, b"x") == [list(range(40))] and _mla_chunks(168, b"x")[1][0] == 84
    assert _mla_chunks(168, None) == [list(range(168))]
    import hashlib

    assert _mla_key("s", "extract_appraisal_mla.v3", [0], 1) == hashlib.sha256(
        b"s:appraisal_mla:extract_appraisal_mla.v3").hexdigest()
    assert _mla_key("s", "t", [84], 2) != _mla_key("s", "t", [84], 2, rev=1)


def test_locate_and_match_replies_leave_bad_entries_out():
    loc = validate_locate({"found": True, "note": "", "pages": [
        {"page": 154, "role": "mla_table", "quote": "Market Leasing Assumptions"},
        {"page": 999, "role": "mla_table", "quote": "x"},
        {"page": 33, "role": "rent_roll", "quote": "x"}]}, {33, 154})
    assert [(p.page, p.role) for p in loc.pages] == [(154, "mla_table")]
    m = validate_match({"note": "", "matches": [
        {"suite_id": "101", "profile_id": "P1", "status": "named_tenant", "note": ""},
        {"suite_id": "102", "profile_id": "P7", "status": "floor", "note": ""},
        {"suite_id": "999", "profile_id": "P1", "status": "floor", "note": ""}]}, {"101", "102"}, {"P1"})
    assert [(r.suite_id, r.profile_id, r.status) for r in m.rows] == [("101", "P1", "named_tenant"),
                                                                      ("102", "", "none")]


def test_match_only_when_the_space_type_join_cannot_place_the_profiles():
    one = [{"profile_id": "P1", "space_type": "office", "scope": "space_type", "basis": "dcf_input"},
           {"profile_id": "P2", "space_type": "retail", "scope": "space_type", "basis": "dcf_input"}]
    assert not mla_needs_match(one)
    assert mla_needs_match(one + [{"profile_id": "P3", "space_type": "office", "scope": "space_type",
                                   "basis": "dcf_input"}])
    assert mla_needs_match([{"profile_id": "P1", "space_type": "office", "scope": "floor", "basis": "dcf_input"}])
    assert not mla_needs_match(one + [{"profile_id": "P4", "space_type": "office", "scope": "space_type",
                                       "basis": "conclusion"}])


def test_forced_reread_needs_a_reason_and_is_scoped_to_the_context():
    from avm.cli.prepare_ai import _MLA_FORCE

    with pytest.raises(ValueError, match="reason"):
        reread_mla(None, "b", "L", as_of=None, reason="  ")
    with force_mla_reread("re-read"):
        assert _MLA_FORCE.get() is True
    assert _MLA_FORCE.get() is False


def test_dashboard_shows_v2_profiles_terms_and_matches(tmp_path):
    from avm.monitor.metrics import loan_assessment
    from avm.store.db import Database
    from avm.store.history import record_history
    from avm.store.migrations import migrate

    db = Database(tmp_path / "app.db")
    migrate(db)
    prop = validate_mla_v4(_reply(), {1}).model_dump(mode="json")
    record_history(db, "L1", {"appraisal_mla": {"file_sha256": "a" * 64, "file_name": "appr.pdf", "found": True,
                                                "note": "", **{k: prop[k] for k in ("profiles", "terms", "assignments")}},
                              "mla_match": {"file_sha256": "a" * 64, "source": "metiq",
                                            "rows": [{"suite_id": "101", "profile_id": "P1", "status": "named_tenant",
                                                      "note": ""}]}})
    out = loan_assessment(db, "L1")
    assert out["appraisal_mla"] == []  # the legacy table: nothing recorded for the loan
    assert len(out["appraisal_mla_profiles"]) == 1 and len(out["appraisal_mla_terms"]) == 3
    assert out["appraisal_mla_assignments"][0]["suite"] == "101"
    assert out["mla_matches"][0]["status"] == "named_tenant" and out["appraisal_mla_file"]["file_sha256"] == "a" * 64


# ---- the read path end to end over a fake provider (no model): AiReader.appraisal_mla over a file store

CANNED = _reply()


class _FakeProvider:
    """``extract_document`` answers as MetIQ would, storing each read the way the real provider does."""

    model_version = "fake"

    def __init__(self, store, reply=CANNED, locate=None):
        self.store, self.reply, self.locate = store, reply, locate or {"found": False, "note": "", "pages": []}
        self.calls: list[str] = []

    def extract_document(self, req):
        from datetime import UTC, datetime

        self.calls.append(req.doc_type)
        if req.doc_type == "appraisal_locate":
            prop = validate_locate(self.locate, {p.page_no for p in req.pages})
        else:
            prop = validate_mla_v4(self.reply, {p.page_no for p in req.pages})
        prop = prop.model_copy(update={"ai_run_id": f"fake-{len(self.calls)}"})
        self.store.save_draft(ExtractEntry(file_sha256=req.file_sha256, doc_type=req.doc_type, status="draft",
                                           ai_run_id=prop.ai_run_id, created_at=datetime.now(UTC),
                                           proposal=prop.model_dump(mode="json")))
        return prop


def _reader(tmp_path, provider_holder):
    store = FileExtractStore(tmp_path / "extracts")
    return AiReader(lambda: provider_holder[0], store), store


def _pages(n):
    return [DocPage(page_no=i, text=f"page {i} text") for i in range(1, n + 1)]


def test_a_stored_legacy_read_is_reused_with_no_call(tmp_path):
    """11111's case: a complete stored v3 read is adapted and reused, the v4 read is not asked for."""
    from avm.ai.prompts import TEMPLATE_FOR_TASK

    store = FileExtractStore(tmp_path / "extracts")
    sha = "c" * 64
    legacy = {"found": True, "note": "", "entries": [
        {"space_type_label": "Office", "space_type": "office", "name": "market_rent", "value": 28.5, "text": "",
         "unit": "usd_psf_year", "page": 2, "quote": "q"}]}
    key = _mla_key(sha, TEMPLATE_FOR_TASK["appraisal_mla"], list(range(3)), 1)
    from datetime import UTC, datetime

    store.save_draft(ExtractEntry(file_sha256=key, doc_type="appraisal_mla", status="draft", ai_run_id="old-run",
                                  created_at=datetime.now(UTC), proposal=legacy))
    holder = [_FakeProvider(store)]
    reader = AiReader(lambda: holder[0], store)
    got = reader.appraisal_mla(pages=_pages(3), sha=sha, pdf=None)
    assert holder[0].calls == [] and got["reused"] is True
    assert got["proposal"]["profiles"][0]["basis"] == "legacy"
    assert got["proposal"]["terms"][0]["name"] == "market_rent" and got["ai_run_id"] == "old-run"


def test_a_forced_reread_is_one_v4_request_and_the_next_read_reuses_it(tmp_path):
    store = FileExtractStore(tmp_path / "extracts")
    holder = [_FakeProvider(store)]
    reader = AiReader(lambda: holder[0], store)
    sha = "d" * 64
    first = reader.appraisal_mla(pages=_pages(2), sha=sha, pdf=None)
    assert holder[0].calls == ["appraisal_mla_v4"] and first["reused"] is False
    with force_mla_reread("test"):
        forced = reader.appraisal_mla(pages=_pages(2), sha=sha, pdf=None)
    assert holder[0].calls == ["appraisal_mla_v4", "appraisal_mla_v4"] and forced["reused"] is False
    k = len(holder[0].calls)
    again = reader.appraisal_mla(pages=_pages(2), sha=sha, pdf=None)
    assert len(holder[0].calls) == k and again["reused"] is True  # the latest revision, nothing asked again


def test_a_long_report_is_read_in_parts_and_the_parts_join_with_prefixed_ids(tmp_path):
    from tests.ingest.collateral_fakes import make_pdf

    store = FileExtractStore(tmp_path / "extracts")
    holder = [_FakeProvider(store)]
    reader = AiReader(lambda: holder[0], store)
    pdf = make_pdf([[f"page {i} line"] for i in range(1, 121)])
    stub = [DocPage(page_no=i, text="") for i in range(1, 121)]
    got = reader.appraisal_mla(pages=stub, sha="e" * 64, pdf=pdf)
    # the locate step found nothing: the report is read in two parts of 60 pages (no slice of pages)
    assert holder[0].calls == ["appraisal_locate", "appraisal_mla_v4", "appraisal_mla_v4"]
    ids = [p["profile_id"] for p in got["proposal"]["profiles"]]
    assert ids == ["c1-P1"]  # the same column in both parts is one profile (the first part's), 2026-11-26 review
    assert sorted({t["page"] for t in got["proposal"]["terms"]}) == [1]
    assert got["parts_rejected"] == []
