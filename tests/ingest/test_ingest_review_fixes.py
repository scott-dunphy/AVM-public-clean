"""Code-review fixes to the ingest and AI layers: a draft appraisal scoped to index and bridge (V-AI-01), rent-roll
sheets labelled and cut with a warning, a reply cut at the output limit read again as halves, unreadable dates and
credits blanked with a warning, a short CSV row listed, overrides' dict fields not scalars, the maturity V-LN-25 names."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from avm.contracts.enums import ReviewStatus
from avm.ai.documents import validate_rent_roll
from avm.ingest import collateral as col
from avm.ingest.overrides import ASSUMPTION_SCALARS, path_known
from avm.ingest.readers import RawFile, RawSheet
from avm.ingest.rent_growth_template import COLUMNS, parse_upload
from avm.validation.registry import RULES
from avm.validation.rules_input import INDEX_AND_BRIDGE


# ---------------------------------------------------------------- V-AI-01: a draft appraisal drops index and bridge only


class _Val:
    def __init__(self):
        self.prov = SimpleNamespace(ai_extracted=True)


class _Extract:
    def __init__(self, status):
        self.status = status

    def __iter__(self):
        yield "cap_rate", _Val()


def test_v_ai_01_draft_ai_extract_is_scoped_to_index_and_bridge():
    ctx = SimpleNamespace(mappings_used=[], extract=_Extract(ReviewStatus.DRAFT), osar_extract=None)
    hits = RULES["V-AI-01"].check(ctx, None)
    assert len(hits) == 1
    assert hits[0].approach == INDEX_AND_BRIDGE  # a loan-level fail would stop an unattended batch


def test_v_ai_01_mapping_branch_stays_loan_level():
    m = SimpleNamespace(provenance=SimpleNamespace(proposed_by="ai"), status=SimpleNamespace(value="proposed"),
                        mapping_id="m1", version=1)
    ctx = SimpleNamespace(mappings_used=[m], extract=None, osar_extract=None)
    hits = RULES["V-AI-01"].check(ctx, None)
    assert len(hits) == 1 and hits[0].approach is None


# ---------------------------------------------------------------- rent roll sheets: label, hidden marker, cut with a warning


def _raw(*sheets: RawSheet) -> RawFile:
    from pathlib import Path
    return RawFile(path=Path("rr.xlsx"), sha256="abc", sheets=tuple(sheets))


def test_rent_roll_sheet_is_labelled_and_hidden_marked():
    raw = _raw(RawSheet("Current", (("101", "4000"),)),
               RawSheet("Prior month", (("101", "3900"),), state="hidden"))
    pages, cuts = col.rent_roll_pages_cut(raw)
    assert cuts == []
    assert pages[0].text.splitlines() == ["Sheet: Current", "R1: 101 | 4000"]
    assert pages[1].text.splitlines()[0] == "Sheet: Prior month (hidden)"


def test_rent_roll_sheet_over_row_cap_is_cut_at_a_row_and_reported():
    rows = tuple((f"U{i}", "100") for i in range(1, 11))
    pages, cuts = col.rent_roll_pages_cut(_raw(RawSheet("Roll", rows)), max_rows=4)
    assert [ln.split(":")[0] for ln in pages[0].text.splitlines()[1:]] == ["R1", "R2", "R3", "R4"]
    assert len(cuts) == 1 and cuts[0].sheet == "Roll" and cuts[0].last_row == 4 and cuts[0].rows_left_out == 6


def test_rent_roll_sheet_over_char_cap_is_cut_at_a_row_boundary():
    rows = tuple(("x" * 30, "y") for _ in range(20))
    pages, cuts = col.rent_roll_pages_cut(_raw(RawSheet("Roll", rows)), max_chars=200)
    body = pages[0].text.splitlines()[1:]
    assert all(ln.startswith("R") and ln.endswith("y") for ln in body)  # no row cut mid-line
    assert cuts and cuts[0].rows_left_out == 20 - len(body)


def test_rent_roll_pages_signature_unchanged():
    pages = col.rent_roll_pages(_raw(RawSheet("Roll", (("101", "1"),))))
    assert pages[0].text == "Sheet: Roll\nR1: 101 | 1"


# ---------------------------------------------------------------- a reply cut at the output limit is read as halves


class _Limited:
    """Answers the rows it is sent; a request with more than ``limit`` rows is cut at the output limit."""

    def __init__(self, limit):
        self.limit, self.calls, self.keys = limit, [], []

    def table(self, kind, *, loan_id, pages, sha):
        rows = [ln for p in pages for ln in p.text.splitlines() if ln.startswith("R")]
        self.calls.append(len(rows))
        self.keys.append(sha)
        if len(rows) > self.limit:
            raise RuntimeError("response truncated at max_tokens (128000)")
        out = [{"row_no": i, "suite_id": ln.split(": ", 1)[1].split(" |")[0], "status": "occupied"}
               for i, ln in enumerate(rows, start=1)]
        return {"proposal": {"rows": out, "stated": [], "tie_out": [], "dropped": {}}, "ai_run_id": f"run{len(self.calls)}"}


def _pages(n):
    return (col.DocPage(page_no=1, text="\n".join(f"R{i}: U{i} | 100" for i in range(1, n + 1))),)


def test_single_read_cut_at_output_limit_is_halved_not_failed():
    ai = _Limited(limit=150)
    notes: list[str] = []
    got = col.read_rent_roll(ai, _pages(300), "sha", "L1", notes)
    ids = [r["suite_id"] for r in got["proposal"]["rows"]]
    assert ids == [f"U{i}" for i in range(1, 301)]
    assert max(c for c in ai.calls if c <= 150) <= 150 and any("halves" in n for n in notes)


def test_chunked_read_cut_at_output_limit_keeps_every_unit_once():
    n = col.RR_CHUNK_ROWS + col.RR_CONTEXT_ROWS + 100
    ai = _Limited(limit=400)
    notes: list[str] = []
    got = col.read_rent_roll(ai, _pages(n), "sha", "L1", notes)
    ids = [r["suite_id"] for r in got["proposal"]["rows"]]
    assert ids == [f"U{i}" for i in range(1, n + 1)]
    assert [r["row_no"] for r in got["proposal"]["rows"]] == list(range(1, n + 1))


def test_halved_reads_use_deterministic_keys():
    notes: list[str] = []
    a, b = _Limited(limit=150), _Limited(limit=150)
    col.read_rent_roll(a, _pages(300), "sha", "L1", notes)
    col.read_rent_roll(b, _pages(300), "sha", "L1", notes)
    assert a.keys == b.keys  # a repeat run finds the stored halves


def test_a_single_row_too_big_for_the_limit_still_fails_the_read():
    with pytest.raises(RuntimeError, match="max_tokens"):
        col.read_rent_roll(_Limited(limit=0), _pages(1), "sha", "L1", [])


# ---------------------------------------------------------------- documents: an unreadable date and a credit are blanked


def _rr_row(**kw) -> dict:
    from avm.ai.documents import RR_DATE_FIELDS, RR_NUM_FIELDS, RR_TEXT_FIELDS
    row = {"row_no": 1, "status": "occupied", **{k: "" for k in RR_TEXT_FIELDS + RR_NUM_FIELDS + RR_DATE_FIELDS}}
    row.update({"suite_id": "101", "area_sf": "4000", **kw})
    return row


def test_unreadable_lease_date_is_blank_on_its_row_and_recorded():
    rd = {"rows": [_rr_row(lease_exp="12/31/2030"), _rr_row(row_no=2, suite_id="102", lease_exp="2031-06-30")],
          "stated": [], "tie_out": []}
    ents = list(validate_rent_roll(rd, {1}).rows)
    assert ents[0].lease_exp is None and ents[0].unread_terms == {"lease_exp": "12/31/2030"}
    assert ents[1].lease_exp == date(2031, 6, 30) and not ents[1].unread_terms


def test_unreadable_lease_date_warns_month_to_month():
    from avm.contracts import PropertyType
    rd = {"rows": [_rr_row(lease_exp="12/31/2030")], "stated": [], "tie_out": []}
    ents = list(validate_rent_roll(rd, {1}).rows)
    w: list = []
    col.rent_roll_rows(col.ParsedRentRoll(ents, {}, "ai", None), unit_mode=False, nra_sf=None,
                       property_type=PropertyType.RETAIL, warnings=w, notes=[], placeholders=[], rr_file="rr.pdf")
    dates = [x for x in w if x.code == "RR-DATE-UNREAD"]
    assert len(dates) == 1 and "month-to-month" in dates[0].message and "12/31/2030" in dates[0].message
    assert not [x for x in w if x.code == "RR-TERM-UNREAD"]


def test_printed_credit_in_a_recovery_figure_is_blank_not_a_charge():
    rd = {"rows": [_rr_row(recoveries_monthly="(1,200)", expense_stop_psf_year="6.50")], "stated": [], "tie_out": []}
    e = list(validate_rent_roll(rd, {1}).rows)[0]
    assert e.recoveries_monthly is None and e.unread_terms.get("recoveries_monthly") == "(1,200)"
    assert e.expense_stop_psf_year == 6.5


# ---------------------------------------------------------------- growth-rate CSV: a short data row is a listed row error


def test_short_growth_csv_row_is_a_listed_error_not_a_crash():
    from avm.reference.rent_index import RentIndexError
    header = ",".join(COLUMNS)
    data = f"{header}\noffice,12060\n".encode()
    with pytest.raises(RentIndexError) as e:  # a listed row error, not an IndexError
        parse_upload(data)
    assert "row 2" in str(e.value)


# ---------------------------------------------------------------- overrides: dict fields are not scalar assumptions


def test_dict_assumption_fields_are_not_scalars():
    assert "extra" not in ASSUMPTION_SCALARS and "unit_market_rent" not in ASSUMPTION_SCALARS
    assert not path_known("assumptions.unit_market_rent") and not path_known("assumptions.extra")
    assert path_known("assumptions.discount_rate")


# ---------------------------------------------------------------- V-LN-25 names the maturity the schedule runs to


def test_v_ln_25_names_the_extended_maturity():
    from avm.contracts.enums import DebtStatus
    from avm.contracts.loan import DebtResult
    from avm.engine.loan import debt_result
    from avm.validation.rules_loan import loan_rules
    from tests.engine.loan.helpers import S, fixed_terms, loan_input

    t = fixed_terms(maturity_date=S(date(2026, 6, 1), "date"))
    inp = loan_input(t)
    sched = debt_result(inp, None)[0].schedule.model_copy(update={"maturity_date": date(2027, 6, 1)})
    debt = DebtResult(status=DebtStatus.OK, inputs=inp, schedule=sched)
    msgs = [f.message for f in loan_rules(loan_id="L1", terms=t, debt=debt, as_of=date(2026, 9, 30))
            if f.rule_code == "V-LN-25"]
    assert msgs == ["loan matures within 12 months (2027-06-01)"]


# ---------------------------------------------------------------- package re-import without an appraisal retires the earlier one


def test_reimport_without_appraisal_does_not_leave_the_reviewed_extract_in_use(tmp_path):
    import json

    from avm.ingest.package import import_package
    from tests.ingest.test_package import _approve, _package

    import_package(tmp_path, "b1", json.dumps(_package()), approve_extract=_approve)
    pkg = _package()
    pkg.pop("appraisal")
    res = import_package(tmp_path, "b1", json.dumps(pkg))
    ex = json.loads((tmp_path / "properties/office_001/origination/appraisal_extract.json").read_text())
    assert ex["status"] == "draft"  # the next batch drops the index approach and bridge, as V-APP-01 says
    assert any("kept as a draft" in w for w in res.warnings)
