"""Appraisal MLA leasing profiles in the workbook (leasing_terms_from_appraisal): the profile sections, the RentRoll
and Rollover profile columns, the cohort split, and the Summary cross-check line.  The Python evaluator (no
LibreOffice) reproduces the engine in every engine-backed cell; the LibreOffice parity case is in test_workbook_parity."""

from __future__ import annotations

import pytest

from avm.engine.run import value_loan
from avm.reporting import layout
from avm.reporting.book import Book
from tests.reporting.parity import tol
from tests.reporting.test_workbook_parity import CASES


@pytest.fixture(scope="module")
def two_profiles(tmp_path_factory):
    return value_loan(CASES["mla-two-profiles-office_001"](tmp_path_factory.mktemp("mla"), None))


@pytest.fixture(scope="module")
def golden(tmp_path_factory):
    return value_loan(CASES["golden-office_001"](tmp_path_factory.mktemp("golden"), None))


def _engine_problems(res, book: Book) -> list[tuple]:
    vals = book.evaluate("pure")
    bad = []
    for sh in book.sheets.values():
        for (r, c), cell in sh.cells.items():
            if cell.kind != "formula" or not cell.has_engine or isinstance(cell.engine, bool):
                continue
            e, g = cell.engine, vals.get((sh.name, r, c))
            if not isinstance(e, (int, float)):  # text engine values (cohort ids, labels) are not compared, as parity.py
                continue
            if not isinstance(g, (int, float)) or isinstance(g, bool) or abs(g - float(e)) > tol(float(e)):
                bad.append((sh.name, r + 1, c + 1, g, e))
    return bad


def test_profiles_reproduce_engine_in_python_evaluator(two_profiles):
    book = layout.build(two_profiles)
    assert _engine_problems(two_profiles, book) == []


def test_profile_parameters_are_anchored_per_profile(two_profiles):
    book = layout.build(two_profiles)
    for pid in ("P1", "P2"):
        for name in ("renewal_probability", "downtime_months", "term_new_months", "ti_new", "lc_new", "market_rent",
                     "mtm_term_months"):
            assert book.has(f"lp.{pid}.{name}"), (pid, name)
    assert book.has("ut.office.market_rent")  # the library row stays for BEYOND (no profile)
    assert book.has("mrb.lp.P1.factor") and book.has("mrb.lp.P1.g.0")  # P1's indexed basis rows (grown figure)
    assert not book.has("mrb.lp.P2.factor")  # P2 is not indexed


def test_profile_sections_and_columns_present(two_profiles):
    book = layout.build(two_profiles)
    labels = {c.value for c in book.sheets["Assumptions"].cells.values() if c.kind in ("label", "header")}
    assert any(isinstance(x, str) and x.startswith("Profile P1: Suite A") for x in labels)
    assert "Leasing parameters by appraisal MLA profile" in \
        {c.value for c in book.sheets["Assumptions"].cells.values() if c.kind == "header"}
    rr = {c.value for c in book.sheets["RentRoll"].cells.values() if c.kind in ("label", "header")}
    assert {"MLA profile", "Match basis"} <= rr
    ro = {c.value for c in book.sheets["Rollover"].cells.values() if c.kind in ("label", "header")}
    assert "MLA profile" in ro


def test_toggles_off_workbook_has_no_profile_parts(golden):
    book = layout.build(golden)
    assert not any(k.startswith("lp.") for k in book.anchors)
    text = {c.value for sh in book.sheets.values() for c in sh.cells.values() if c.kind in ("label", "header")}
    assert "MLA profile" not in text and "Match basis" not in text
    assert not any(isinstance(x, str) and x.startswith("Appraisal MLA cross-check") for x in text)


def test_crosscheck_is_a_static_summary_line(two_profiles):
    cross = {"mode": "average", "value_reconciled": 1_234_567.0, "main_mode": "by_suite",
             "main_value_reconciled": 1_200_000.0, "diff_pct": 0.028333}
    book = layout.build(two_profiles, mla_crosscheck=cross)
    sh = book.sheets["Summary"]
    by_label = {c.value: (r, cc) for (r, cc), c in sh.cells.items() if c.kind == "label"}
    key = "Reconciled value by the other MLA mode (average)"
    assert key in by_label
    r, _ = by_label[key]
    value_cell = sh.cells[(r, 1)]
    assert value_cell.kind == "static" and value_cell.value == 1_234_567.0
    rd, _ = by_label["Difference vs this run's MLA mode (by_suite): other less this, over this"]
    assert sh.cells[(rd, 1)].kind == "static" and sh.cells[(rd, 1)].value == 0.028333
    assert "Appraisal MLA cross-check (static: second engine run)" in \
        {c.value for c in sh.cells.values() if c.kind == "header"}
    assert layout.build(two_profiles).sheets["Summary"].cells.keys() != sh.cells.keys()


def test_crosscheck_absent_adds_nothing(two_profiles):
    book = layout.build(two_profiles)
    text = {c.value for c in book.sheets["Summary"].cells.values() if c.kind in ("label", "header")}
    assert not any(isinstance(x, str) and x.startswith("Reconciled value by the other MLA mode") for x in text)


def test_a_profile_missing_from_the_dict_falls_back_to_the_unit_type_as_the_engine_does(tmp_path):
    """revenue_leased._params: a cohort whose profile is not in Assumptions.leasing_profiles takes the library row.  The
    workbook must do the same (lk_key), so the evaluator still reproduces the engine."""
    res = value_loan(CASES["mla-two-profiles-office_001"](tmp_path, None))
    asm = res.inputs.assumptions
    dropped = asm.model_copy(update={"leasing_profiles": {"P2": asm.leasing_profiles["P2"]}})
    inp = res.inputs.model_copy(update={"assumptions": dropped})
    eng = value_loan(inp)
    book = layout.build(eng)
    assert not book.has("lp.P1.renewal_probability") and book.has("lp.P2.renewal_probability")
    assert _engine_problems(eng, book) == []


def test_match_basis_is_each_suites_own_status(two_profiles):
    """The RentRoll "Match basis" column: each suite row shows its own status in plain English (2026-11-26), not the
    statuses joined across its profile; a suite without its own status keeps the profile's."""
    suite_pid = {sid: c.leasing_profile for c in two_profiles.inputs.cohorts if c.leasing_profile for sid in c.suite_ids}
    sids = sorted(suite_pid)
    assert len(sids) >= 2
    first, second = sids[0], sids[1]
    asm = two_profiles.inputs.assumptions.model_copy(update={"suite_match_status": {first: "named_suite",
                                                                                   second: "inferred"}})
    res = two_profiles.model_copy(update={"inputs": two_profiles.inputs.model_copy(update={"assumptions": asm})})
    book = layout.build(res)
    sh = book.sheets["RentRoll"]
    basis_col = next(c for (_r, c), cell in sh.cells.items() if cell.kind == "header" and cell.value == "Match basis")
    rows = {cell.value: r for (r, c), cell in sh.cells.items() if c == 0 and cell.value in sids}
    assert sh.cells[(rows[first], basis_col)].value == "Appraisal names the suite"
    assert sh.cells[(rows[second], basis_col)].value == "Inferred by MetIQ"
