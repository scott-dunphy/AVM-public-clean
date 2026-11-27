"""Fixes from docs/RENT_ROLL_EDGE_CASES.md (2026-11-24).  Fakes only: no network, no model calls, so these prove the
code that uses MetIQ's read and the prompt text that is sent, never how MetIQ reads a real page.

* H1: a lease printed as a commencement date and a term (no expiration date) gets its expiry by arithmetic on the
  read (``lease_term_months``, extract_rent_roll.v8) instead of being valued as month-to-month.
* H2: leased rows skipped for want of square feet say how much rent left the valuation.
* H5 / H7 / H9: prompt rules (options are never schedule steps; non-collateral space; repeated suite numbers).
"""

from __future__ import annotations

from datetime import date

import openpyxl
import pytest

from avm.ai.documents import (RR_DATE_FIELDS, RR_NUM_FIELDS, RR_TEXT_FIELDS, rent_roll_response_schema,
                              validate_rent_roll)
from avm.ai.prompts import TEMPLATE_FOR_TASK, TEMPLATES
from avm.contracts import Grid, PropertyType, RentRollRow
from avm.contracts.prepare import RentRollEntry
from avm.ingest import collateral as col
from avm.ingest.rent_roll import place_suite
from avm.ingest.type_facts import TYPE_FACTS
from tests.ingest.collateral_fakes import FakeBackend
from tests.ingest.test_collateral import AS_OF, BATCH, LOAN, cli_conf, codes, run_prepare


def _row(**kw) -> dict:
    row = {"row_no": 1, "status": "occupied", **{k: "" for k in RR_TEXT_FIELDS + RR_NUM_FIELDS + RR_DATE_FIELDS}}
    row.update({"suite_id": "101", **kw})
    return row


def _read(**kw) -> dict:
    return {"rows": [_row(**kw)], "stated": [], "tie_out": []}


# ---------------------------------------------------------------- H1: the read


def test_leased_schema_asks_for_the_lease_term():
    leased = rent_roll_response_schema([1], leased=True)["properties"]["rows"]["items"]
    assert "lease_term_months" in leased["properties"] and "lease_term_months" in leased["required"]
    units = rent_roll_response_schema([1], tallies=True)["properties"]["rows"]["items"]
    assert "lease_term_months" not in units["properties"]  # unit-mix reads are unchanged (their templates too)


def test_lease_term_is_read_as_months():
    row = validate_rent_roll(_read(lease_start="2026-05-01", lease_term_months="120"), {1}).rows[0]
    assert row.lease_term_months == 120 and row.lease_exp is None and row.lease_start == date(2026, 5, 1)


@pytest.mark.parametrize("text", ["10 Years", "0", "5000", "n/a"])
def test_an_odd_lease_term_is_blank_not_a_rejection(text):
    assert validate_rent_roll(_read(lease_term_months=text), {1}).rows[0].lease_term_months is None


def test_a_reply_without_the_term_key_still_validates():
    """Stored reads, fakes and document JSONs made before v8 carry no ``lease_term_months``."""
    row = validate_rent_roll(_read(lease_exp="2030-12-31"), {1}).rows[0]
    assert row.lease_term_months is None and row.lease_exp == date(2030, 12, 31)
    assert "lease_term_months" not in row.model_dump()  # additive: left out of the dump while unset


# ---------------------------------------------------------------- H1: the arithmetic


def _e(**kw) -> RentRollEntry:
    return RentRollEntry(**{"row_no": 1, "status": "occupied", "suite_id": "A", "tenant_name": "Fakeco Eye LLC",
                            "area_sf": 4000.0, "rent_annual": 100000.0, **kw})


def test_expiry_is_the_start_plus_the_term_less_a_day():
    w: list = []
    out = col.expiries_from_terms([_e(lease_start=date(2026, 5, 1), lease_term_months=120.0),
                                   _e(suite_id="B", lease_start=date(2024, 1, 31), lease_term_months=13.0)], w, "rr.pdf")
    # a start on the 31st into February: the clamped anniversary (2/28) is itself the last day (code review)
    assert [e.lease_exp for e in out] == [date(2036, 4, 30), date(2025, 2, 28)]
    assert [x.code for x in w] == ["RR-EXP-FROM-TERM"] and "A 2026-05-01 + 120 months = 2036-04-30" in w[0].message
    assert w[0].document == "rr.pdf"


@pytest.mark.parametrize("kw", [
    {"lease_start": date(2026, 5, 1), "lease_exp": date(2031, 4, 30), "lease_term_months": 120.0},  # printed end wins
    {"lease_term_months": 120.0},                                                                   # no start
    {"lease_start": date(2026, 5, 1)},                                                              # no term
    {"lease_start": date(2026, 5, 1), "lease_term_months": 120.0, "status": "vacant"},
    {"lease_start": date(2026, 5, 1), "lease_term_months": 120.0, "unit_count": 12.0},              # a unit-mix row
])
def test_nothing_is_derived_without_a_start_and_a_term(kw):
    w: list = []
    e = _e(**kw)
    assert col.expiries_from_terms([e], w, "rr.pdf") == [e] and w == []


def test_a_fractional_term_is_rounded_to_the_month_and_said():
    """Code review 2026-11-24: "5.2 yrs" (62.4 months) was dropped without a word; now the nearest month."""
    w: list = []
    out = col.expiries_from_terms([_e(lease_start=date(2026, 5, 1), lease_term_months=62.4)], w, "rr.pdf")
    assert out[0].lease_exp == date(2031, 6, 30) and "rounded" in w[0].message


def test_no_area_rows_without_rent_raise_no_rent_warning():
    """Code review 2026-11-24: skipped rows that carry no rent add no rent warning (other leased rows have area)."""
    w: list = []
    kept = [{"tenant_name": "Acme", "rent_psf": 20.0, "area_sf": 1000.0}]
    col._warn_no_area_rent([_e(area_sf=None, rent_annual=None)], kept, w, "rr.pdf")
    assert w == []


def test_a_term_lease_is_placed_by_its_expiry_not_as_mtm():
    """The value error: a new 10-year lease with a blank expiry was a 6-month MTM cohort."""
    as_of = date(2026, 6, 30)
    grid = Grid.build("annual", 10, date(2026, 7, 1))
    facts = TYPE_FACTS[PropertyType.RETAIL]
    kw = dict(warnings=[], notes=[], placeholders=[], rr_file="rr.pdf", unit_mode=False, nra_sf=4000,
              property_type=PropertyType.RETAIL)
    blank = _e(lease_start=date(2026, 5, 1), lease_term_months=120.0, space_type="inline")
    rows = {}
    for name, ents in (("before", [blank]), ("after", col.expiries_from_terms([blank]))):
        r = col.rent_roll_rows(col.ParsedRentRoll(ents, {}, "ai", None), **kw)[0]
        rows[name] = place_suite(RentRollRow.model_validate({k: r.get(k) for k in col.RR_HEADER}), as_of, grid, facts, None)
    assert rows["before"].mtm and rows["before"].months_to_expiry == 6
    assert not rows["after"].mtm and rows["after"].months_to_expiry == pytest.approx(118, abs=0.1)
    assert rows["after"].bucket == 10


def test_prepare_writes_the_derived_expiry_and_warns(tmp_path):
    root = cli_conf.make_root(tmp_path, loans=())
    cdir = root / "collateral" / LOAN
    cdir.mkdir(parents=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Spc", "Who", "Feet", "Monthly", "Commencement", "Term"])
    ws.append(["A1", "Fakeco Eye LLC", 1000, 2000, "5/1/2025", "10 Years"])
    ws.append(["A2", "Fakeco Pad Inc", 1000, 1500, "1/1/2020", None])
    wb.save(cdir / "fake_rent_roll.xlsx")
    ans = {"rows": [_row(row_no=2, suite_id="A1", tenant_name="Fakeco Eye LLC", area_sf="1000", rent_monthly="2000",
                         lease_start="2025-05-01", lease_term_months="120"),
                    _row(row_no=3, suite_id="A2", tenant_name="Fakeco Pad Inc", area_sf="1000", rent_monthly="1500",
                         lease_start="2020-01-01")],
           "stated": [], "tie_out": []}
    backend = FakeBackend({"extract_rent_roll": ans})
    res = run_prepare(root, backend)
    lines = (root / "batches" / BATCH / "rent_roll" / f"{LOAN}.csv").read_text().splitlines()
    by_suite = {ln.split(",")[0]: dict(zip(lines[0].split(","), ln.split(","))) for ln in lines[1:]}
    assert by_suite["A1"]["lease_exp"] == "2035-04-30" and by_suite["A2"]["lease_exp"] == ""
    w = [x for x in res.report["warnings"] if x["code"] == "RR-EXP-FROM-TERM"]
    assert len(w) == 1 and "A1 2025-05-01 + 120 months = 2035-04-30" in w[0]["message"] and "A2" not in w[0]["message"]
    req = next(r for r in backend.requests if r["task"] == "extract_rent_roll")
    assert req["prompt_template_id"] == "extract_rent_roll.v8"
    assert "lease_term_months" in req["response_schema"]["properties"]["rows"]["items"]["properties"]
    assert AS_OF < date(2035, 4, 30)


# ---------------------------------------------------------------- H2: rows without square feet


def _rows(entries, nra=None):
    w: list = []
    rows = col.rent_roll_rows(col.ParsedRentRoll(entries, {}, "ai", None), unit_mode=False, nra_sf=nra,
                              property_type=PropertyType.RETAIL, warnings=w, notes=[], placeholders=[],
                              rr_file="rr.pdf")
    return rows, w


def test_a_skipped_row_without_area_says_how_much_rent_left():
    rows, w = _rows([_e(suite_id="A", area_sf=9000.0, rent_annual=180000.0, lease_exp=date(2030, 1, 31)),
                     _e(suite_id="TWR", tenant_name="Fakeco Wireless", area_sf=None, rent_annual=None,
                        rent_monthly=5000.0)])
    assert [r["suite_id"] for r in rows] == ["A"]
    assert [x.code for x in w] == ["RR-NO-AREA-RENT", "RR-NO-AREA"]  # the summary first
    msg = w[0].message
    assert "TWR (Fakeco Wireless)" in msg and "60,000/yr" in msg and "25% of the roll's rent" in msg
    assert w[0].extracted == 60000.0


@pytest.mark.parametrize("rent_monthly", [1000.0, None])
def test_a_roll_with_no_square_feet_at_all_is_refused(rent_monthly):
    """Madera: 74 units and no SF column.  2026-11-24, user: "Refuse rent rolls with no square footage" (it would be
    valued as an empty building), with or without printed rent."""
    ents = [_e(suite_id=f"U{i}", area_sf=None, rent_annual=None, rent_monthly=rent_monthly) for i in range(3)]
    with pytest.raises(col.PrepareRefused, match="no square feet for any of its 3 row"):
        _rows(ents, nra=144300)


def test_a_mostly_vacant_roll_with_areas_and_a_tower_without_is_not_refused():
    """Code review 2026-11-24: the roll prints square feet (on its vacant suites), so it is valued; the tower lease
    without an area is skipped and its rent said."""
    rows, w = _rows([_e(suite_id=f"V{i}", status="vacant", tenant_name="", area_sf=5000.0, rent_annual=None)
                     for i in range(3)] + [_e(suite_id="TWR", tenant_name="Fakeco Wireless", area_sf=None,
                                              rent_annual=None, rent_monthly=2000.0)], nra=15000)
    assert [r["suite_id"] for r in rows] == ["V0", "V1", "V2"]
    big = [x for x in w if x.code == "RR-NO-AREA-RENT"]
    assert len(big) == 1 and "TWR (Fakeco Wireless)" in big[0].message and "100% of the roll's rent" in big[0].message


def test_vacant_or_rentless_rows_without_area_add_no_rent_warning():
    _, w = _rows([_e(suite_id="A", area_sf=9000.0, lease_exp=date(2030, 1, 31)),
                  _e(suite_id="V", status="vacant", tenant_name="", area_sf=None, rent_annual=None),
                  _e(suite_id="Z", area_sf=None, rent_annual=None)])
    assert [x.code for x in w] == ["RR-NO-AREA", "RR-NO-AREA"]


# ---------------------------------------------------------------- prompts (text only: behaviour needs a paid read)


def test_current_templates_and_their_rules():
    assert TEMPLATE_FOR_TASK["rent_roll"] == col.RENT_ROLL_PROMPT == "extract_rent_roll.v8"
    assert TEMPLATE_FOR_TASK["rent_schedule"] == "extract_rent_schedule.v2"
    rr, v7 = TEMPLATES["extract_rent_roll.v8"].system, TEMPLATES["extract_rent_roll.v7"].system
    assert rr.startswith(v7) and "lease_term_months" not in v7  # v7 kept as it was; v8 only adds
    added = rr[len(v7):]
    for words in ("`lease_term_months`", "the program adds the term to `lease_start`", "A term is never written in "
                  "`lease_exp`", "is not the lease term", "last day of that month for `lease_exp`", "not part of the collateral",
                  "a ground lease or pad that pays rent here) is a row", "so no id repeats"):
        assert words in added, words
    sc, v1 = TEMPLATES["extract_rent_schedule.v2"].system, TEMPLATES["extract_rent_schedule.v1"].system
    assert sc.startswith(v1) and "Option" not in v1
    for words in ("Option periods are not part of the lease", "never moves `lease_through`",
                  "never work one out from the commencement date", "A step can go down as well as up"):
        assert words in sc[len(v1):], words
    # the unit-mix and floor-plan reads are not bumped: apartment, storage and seniors rolls keep their stored reads
    assert (TEMPLATE_FOR_TASK["rent_roll_mix"], TEMPLATE_FOR_TASK["rent_roll_summary"]) == (
        "extract_unit_mix.v5", "extract_floor_plan.v5")


# ---------------------------------------------------------------- H4: printed yearly escalations


def test_leased_schema_asks_for_the_escalation():
    leased = rent_roll_response_schema([1], leased=True)["properties"]["rows"]["items"]
    assert "escalation_pct" in leased["properties"] and "escalation_pct" in leased["required"]
    units = rent_roll_response_schema([1], tallies=True)["properties"]["rows"]["items"]
    assert "escalation_pct" not in units["properties"]


@pytest.mark.parametrize("text,want", [("0.03", 0.03), ("0", 0.0), ("3", None), ("0.25", None), ("-0.02", None),
                                       ("(0.02)", None), ("3%", None), ("CPI", None), ("", None)])
def test_the_escalation_is_a_yearly_decimal_or_blank(text, want):
    """Never a rejected roll: a percent not given as a decimal, a multi-year bump or a decrease (never read as an
    increase: code review 2026-11-24) is left blank and the library rate applies; a filled cell that did not read is
    kept in ``unread_terms`` for the prepare warning."""
    row = validate_rent_roll(_read(escalation_pct=text), {1}).rows[0]
    assert row.escalation_pct == (pytest.approx(want) if want is not None else None)
    assert row.unread_terms == ({"escalation_pct": text} if want is None and text else {})


def test_a_term_that_did_not_read_is_warned_not_silent():
    """Batches run unattended: a printed escalation or term that fell back to the default says so."""
    rd = {"rows": [_row(suite_id="101", area_sf="4000", lease_exp="2030-12-31", escalation_pct="3"),
                   _row(row_no=2, suite_id="102", area_sf="4000", lease_start="2026-01-01", lease_term_months="10 Years"),
                   _row(row_no=3, suite_id="103", area_sf="4000", lease_exp="2030-12-31", escalation_pct="0.03")],
          "stated": [], "tie_out": []}
    ents = list(validate_rent_roll(rd, {1}).rows)
    _, w = _rows(ents)
    un = [x for x in w if x.code == "RR-TERM-UNREAD"]
    assert len(un) == 1 and "2 printed lease term(s)" in un[0].message
    assert "101 escalation_pct '3'" in un[0].message and "102 lease_term_months '10 Years'" in un[0].message


def test_a_reply_without_the_escalation_key_still_validates():
    row = validate_rent_roll(_read(lease_exp="2030-12-31"), {1}).rows[0]
    assert row.escalation_pct is None and "escalation_pct" not in row.model_dump()


def test_rent_roll_rows_carry_the_printed_escalation_and_say_so():
    rows, w = _rows([_e(suite_id="A", area_sf=9000.0, lease_exp=date(2030, 1, 31), escalation_pct=0.03),
                     _e(suite_id="B", area_sf=1000.0, lease_exp=date(2030, 6, 30))])
    assert [(r["suite_id"], r["escalation_pct"]) for r in rows] == [("A", 0.03), ("B", None)]
    esc = [x for x in w if x.code == "RR-ESC-PRINTED"]
    assert len(esc) == 1 and "1 suite(s)" in esc[0].message and "A 3.00%" in esc[0].message
    RentRollRow.model_validate({k: rows[0].get(k) for k in col.RR_HEADER})
