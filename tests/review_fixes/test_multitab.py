"""Operating statements in workbooks with several tabs and several statements (2026-11-21, user: "make sure we can
handle excels with multiple tabs and multiple operating statements in it").

A workbook goes to MetIQ as one page per sheet: ``Sheet: <tab name>`` (``(hidden)`` for a hidden tab), then one
``R{n}: a | b | c`` line per row, inner blank cells kept so each amount stays in its column.  The fake model below
answers like a faithful read of each layout (quotes are the row lines as sent); the code then picks the base period
(``avm.ingest.ttm``), writes the ops rows and warns.  Fake AI backend only (no network).  Every name and figure is
invented.
"""

from __future__ import annotations

import csv
import io
import json
import re
import socket
from datetime import date
from pathlib import Path

import openpyxl
import pytest

from avm.ai.documents import MAX_PERIODS, statement_response_schema, validate_statement
from avm.ai.errors import ProposalRejected
from avm.ai.prompts import TEMPLATE_FOR_TASK, get_template
from avm.ingest import collateral as col
from avm.ingest.readers import read_file

from tests.ingest.collateral_fakes import FakeBackend, appraisal_answer, tie, write_office_docs
from tests.ingest.test_collateral import BATCH, LOAN, cli_conf, run_prepare

AS_OF = date(2025, 12, 31)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    for var in ("ANTHROPIC_API_KEY", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def root(tmp_path) -> Path:
    return cli_conf.make_root(tmp_path, loans=("office_001",))


# ---------------------------------------------------------------- figures (tie to the office fixture's rent roll)

FY2024 = {"Base rent": 190000, "Expense recoveries": 20000, "Vacancy and credit loss": 10000,
          "Effective gross income": 200000, "Real estate taxes": 40000, "Insurance": 10000, "Management fee": 20000,
          "Total operating expenses": 70000, "Net operating income": 130000}
FY2025 = {"Base rent": 200000, "Expense recoveries": 20000, "Vacancy and credit loss": 10000,
          "Effective gross income": 210000, "Real estate taxes": 40000, "Insurance": 10000, "Management fee": 20000,
          "Total operating expenses": 70000, "Net operating income": 140000}
MONTHLY = {"Base rent": 16600, "Expense recoveries": 1600, "Vacancy and credit loss": 800,
           "Effective gross income": 17400, "Real estate taxes": 3300, "Insurance": 800, "Management fee": 1600,
           "Total operating expenses": 5700, "Net operating income": 11700}  # x 12 = a 2025 T-12 (NOI 140,400)
BUDGET = {k: round(v * 1.05) for k, v in FY2025.items()}
CODES = {"Base rent": "base_rent", "Expense recoveries": "expense_reimbursement",
         "Vacancy and credit loss": "vacancy_loss", "Effective gross income": "egi", "Real estate taxes":
         "real_estate_taxes", "Insurance": "insurance", "Management fee": "management_fee",
         "Total operating expenses": "total_opex", "Net operating income": "noi",
         # only on some tabs (other tabs' lines must not leak into the period used)
         "Base rental income": "base_rent", "Parking income": "parking"}
MAIN = tuple(CODES)[:9]
REVENUE = ("Base rent", "Expense recoveries", "Vacancy and credit loss", "Effective gross income")
EXPENSES = ("Real estate taxes", "Insurance", "Management fee", "Total operating expenses", "Net operating income")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _workbook(path: Path, tabs: list[tuple[str, list[list], bool]]) -> None:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows, hidden in tabs:
        ws = wb.create_sheet(title)
        for r in rows:
            ws.append(r)
        if hidden:
            ws.sheet_state = "hidden"
    wb.save(path)


def _single_period_tab(title: str, fig: dict, labels=MAIN) -> list[list]:
    return [[f"Quillfield Office Park - Operating Statement {title} (invented)"], ["Line", "Amount"],
            *[[k, fig[k]] for k in labels]]


COVER = [["Quillfield Office Park"], ["Owner's operating statements (invented)"], ["Prepared 2026-01-10"]]
RENT_ROLL_TAB = [["Suite", "Tenant", "Area (SF)"], ["100", "Fakeco Alpha LLC", 5000], ["200", "Fakeco Beta Inc", 3000]]


def _setup(root: Path, tabs: list[tuple[str, list[list], bool]], name: str = "operating_statements_2025.xlsx") -> Path:
    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    (cdir / "fake_operating_statement.pdf").unlink()  # the workbook is the only statement
    _workbook(cdir / name, tabs)
    return cdir / name


# ---------------------------------------------------------------- the fake model's read


def _pages(req: dict) -> dict[int, str]:
    user = req["user"]
    payload = json.loads(user[user.index("{"):])
    return {p["page_no"]: p["text"] for p in payload["pages"]}


def _row(text: str, label: str) -> str:
    """The ``R{n}: ...`` line of ``label`` on a page (what the model quotes)."""
    m = re.search(rf"^R\d+:(?: *\|)* *{re.escape(label)} \|.*$", text, re.M)
    assert m, f"{label!r} not on the page:\n{text[:400]}"
    return m.group(0)


def _period(label, end="", months=12, basis="actual", quote=""):
    return {"label": label, "end_date": end, "months": months, "basis": basis, "header_quote": quote or label}


def _answer(req: dict, periods: list[dict], reads: list[tuple[int, dict[int, dict], tuple[str, ...]]],
            properties=("Quillfield Office Park",)) -> dict:
    """``reads``: (page, {period index: figures}, labels) -- each tab's lines with amounts only in its own periods."""
    pages = _pages(req)
    lines = []
    for page, by_period, labels in reads:
        for lab in labels:
            amounts = [""] * len(periods)
            for k, fig in by_period.items():
                amounts[k] = f"{fig[lab]:,}"
            lines.append({"label": lab, "line_code": CODES[lab], "page": page, "quote": _row(pages[page], lab)[:300],
                          "amounts": amounts, "recoverable": "unknown", "mapping_note": ""})
    return {"scale": "1", "scale_quote": "", "column_order": "unknown", "column_order_quote": "",
            "periods": periods, "lines": lines, "tie_out": [], "properties": list(properties)}


def _backend(answer) -> FakeBackend:
    return FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": answer})


def _ops(root: Path) -> dict[str, dict]:
    text = (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").read_text()
    return {r["line_code"]: r for r in csv.DictReader(io.StringIO(text))}


def _codes(res) -> list[str]:
    return [w["code"] for w in res.report["warnings"]]


def _stmt_request(backend: FakeBackend) -> dict:
    return next(r for r in backend.requests if r["task"] == "extract_statement")


# ---------------------------------------------------------------- page text


def test_sheet_pages_carry_the_tab_name_and_keep_columns(tmp_path):
    p = tmp_path / "s.xlsx"
    _workbook(p, [("Cover", COVER, False),
                  ("Summary", [[None, "Line", "FY2024", "FY2025"], [None, "Base rent", 190000, 200000],
                               [None, "Parking income", None, 1200], [None, None, None, None]], False),
                  ("Old copy", [["Line", "FY2023"], ["Base rent", 180000]], True)])
    pages, cuts = col.statement_pages(read_file(p))
    assert [pg.page_no for pg in pages] == [1, 2, 3] and cuts == []
    assert pages[0].text.startswith("Sheet: Cover\nR1: Quillfield Office Park")
    assert pages[1].text == ("Sheet: Summary\nR1:  | Line | FY2024 | FY2025\nR2:  | Base rent | 190000 | 200000\n"
                             "R3:  | Parking income |  | 1200")  # blank FY2024 cell kept: 1200 is FY2025
    assert pages[2].text.startswith("Sheet: Old copy (hidden)\n")


def test_a_sheet_over_the_cap_is_cut_at_a_row_and_reported(tmp_path):
    p = tmp_path / "big.xlsx"
    _workbook(p, [("Detail", [["Line", "Amount"]] + [[f"GL {i:05d} misc expense", i] for i in range(1, 400)], False),
                  ("FY2025", _single_period_tab("FY2025", FY2025), False)])
    pages, cuts = col.statement_pages(read_file(p), max_chars=2000)
    assert len(cuts) == 1 and cuts[0].sheet == "Detail" and cuts[0].page_no == 1
    assert len(pages[0].text) <= 2000 and pages[0].text.splitlines()[-1].startswith(f"R{cuts[0].last_row}: ")
    assert cuts[0].rows_left_out == 400 - cuts[0].last_row
    assert "Net operating income | 140000" in pages[1].text  # the next sheet is whole


def test_truncated_sheet_warns_end_to_end(root, monkeypatch):
    big = [["Line", "Amount"]] + [[f"GL {i:05d} misc expense", i] for i in range(1, 400)]
    _setup(root, [("FY2025", _single_period_tab("FY2025", FY2025), False), ("GL detail", big, False)])
    monkeypatch.setattr(col, "STATEMENT_PAGE_CHARS", 3000)
    backend = _backend(lambda req: _answer(req, [_period("FY2025", "2025-12-31")], [(1, {0: FY2025}, MAIN)]))
    res = run_prepare(root, backend, as_of=AS_OF)
    w = next(w for w in res.report["warnings"] if w["code"] == "OPS-SHEET-TRUNCATED")
    assert "'GL detail'" in w["message"] and "later rows were left out" in w["message"]
    assert _ops(root)["noi"]["amount"] == "140000"


# ---------------------------------------------------------------- layouts end to end


def test_tab_per_year_with_budget_cover_and_rent_roll_tabs(root):
    """A tab per year: each line appears once per tab with an amount only in its own period; the budget tab and the
    non-statement tabs (cover, rent roll) give no actual period. Base period FY2025, nothing double counted."""
    _setup(root, [("Cover", COVER, False), ("FY2024", _single_period_tab("FY2024", FY2024), False),
                  ("FY2025", _single_period_tab("FY2025", FY2025), False),
                  ("Budget 2026", _single_period_tab("Budget 2026", BUDGET), False),
                  ("Rent Roll", RENT_ROLL_TAB, False)])
    periods = [_period("FY2024", "2024-12-31"), _period("FY2025", "2025-12-31"),
               _period("Budget 2026", "2026-12-31", basis="budget")]
    backend = _backend(lambda req: _answer(req, periods, [(2, {0: FY2024}, MAIN), (3, {1: FY2025}, MAIN),
                                                          (4, {2: BUDGET}, MAIN)]))
    res = run_prepare(root, backend, as_of=AS_OF)
    req = _stmt_request(backend)
    assert req["prompt_template_id"] == "extract_statement.v12"
    pages = _pages(req)
    assert [pages[i].splitlines()[0] for i in sorted(pages)] == [
        "Sheet: Cover", "Sheet: FY2024", "Sheet: FY2025", "Sheet: Budget 2026", "Sheet: Rent Roll"]
    ttm = res.report["ttm"]
    assert ttm["method"] == "annual" and [p["label"] for p in ttm["parts"]] == ["FY2025"]
    ops = _ops(root)
    assert {k: ops[k]["amount"] for k in ("base_rent", "egi", "total_opex", "noi")} == {
        "base_rent": "200000", "egi": "210000", "total_opex": "70000", "noi": "140000"}
    assert all(r["period_start"] == "2025-01-01" and r["period_end"] == "2025-12-31" for r in ops.values())
    assert not {"OPS-TIE", "OPS-PERIOD-REPEATED", "OPS-MULTI-PROPERTY", "OPS-SHEET-TRUNCATED", "OPS-PERIOD-CONFLICT",
                "DOC-DUPLICATE", "CROSS-DOC"} & set(_codes(res)), res.report["warnings"]
    assert any("5 sheets read as one document" in n for n in res.report["notes"])
    # preparing again reuses the stored read (one read per workbook)
    again = run_prepare(root, backend, as_of=AS_OF)
    assert [r["reused"] for r in again.report["ai_runs"]["operating_statement"]] == [True]


def test_lines_only_on_other_tabs_stay_out_of_the_period_used(root):
    """FY2024 prints "Base rental income" and a parking line; the budget tab has a parking line too. FY2025 (used)
    has neither: no zero parking row, no base-rent label joined from two tabs, nothing "combined"."""
    fy24_labels = ("Base rental income", "Parking income") + MAIN[1:]
    fy24 = {**FY2024, "Base rental income": 190000, "Parking income": 0}
    fy24["Effective gross income"] = 200000
    budget = {**BUDGET, "Parking income": 5000}
    _setup(root, [("FY2024", _single_period_tab("FY2024", fy24, fy24_labels), False),
                  ("FY2025", _single_period_tab("FY2025", FY2025), False),
                  ("Budget 2026", _single_period_tab("Budget 2026", budget, MAIN + ("Parking income",)), False)])
    periods = [_period("FY2024", "2024-12-31"), _period("FY2025", "2025-12-31"),
               _period("Budget 2026", "2026-12-31", basis="budget")]
    backend = _backend(lambda req: _answer(req, periods, [(1, {0: fy24}, fy24_labels), (2, {1: FY2025}, MAIN),
                                                          (3, {2: budget}, MAIN + ("Parking income",))]))
    res = run_prepare(root, backend, as_of=AS_OF)
    ops = _ops(root)
    assert set(ops) == {CODES[k] for k in MAIN} and ops["base_rent"]["line_label"] == "Base rent"
    assert not [m for m in res.report["mappings"] if "combined" in m["note"]]
    assert not [n for n in res.report["notes"] if "Parking" in n]
    assert all(ln["label"] != "Parking income" for ln in res.report["ttm"]["lines"])


def test_a_long_workbook_row_quote_is_cut_not_rejected():
    row = "R7: Base rent | " + " | ".join(["16,600"] * 36)
    data = {"scale": "1", "scale_quote": "", "periods": [_period("FY2025", "2025-12-31")], "tie_out": [],
            "lines": [{"label": "Base rent", "line_code": "base_rent", "page": 1, "quote": row, "amounts": ["199,200"],
                       "recoverable": "unknown", "mapping_note": ""}]}
    assert len(row) > 300
    assert validate_statement(data, {1}).lines[0].quote == row[:300]


def _t12_tab(fig_month: dict) -> list[list]:
    rows = [["Quillfield Office Park - Trailing 12 months ended Dec-25 (invented)"],
            ["Line", *[f"{m}-25" for m in MONTHS], "Total"]]
    for lab in MAIN:
        rows.append([lab, *([fig_month[lab]] * 12), fig_month[lab] * 12])
    return rows


def _t12_periods() -> list[dict]:
    ends = ["2025-01-31", "2025-02-28", "2025-03-31", "2025-04-30", "2025-05-31", "2025-06-30", "2025-07-31",
            "2025-08-31", "2025-09-30", "2025-10-31", "2025-11-30", "2025-12-31"]
    return [_period(f"{m}-25", e, 1) for m, e in zip(MONTHS, ends)] + [_period("T12 Dec-25 Total", "2025-12-31")]


@pytest.mark.parametrize("summary_noi,conflict", [(140400, False), (139000, True)])
def test_summary_tab_and_monthly_t12_tab_covering_the_same_year(root, summary_noi, conflict):
    """A wide summary tab (FY2024 | FY2025, totals only) beside a monthly T-12 tab (12 months + total) for the same
    year: the two 12-month periods ending 2025-12-31 are never added; the one with the line detail is used, the other
    is noted (and warned when its NOI differs)."""
    summary_fy25 = {"Effective gross income": 208800, "Total operating expenses": 68400,
                    "Net operating income": summary_noi}
    summary_fy24 = {"Effective gross income": 200000, "Total operating expenses": 70000, "Net operating income": 130000}
    summary = [["Summary (invented)"], [None, "Line", "FY2024", "FY2025"],
               *[[None, k, summary_fy24[k], summary_fy25[k]] for k in summary_fy25]]
    _setup(root, [("Summary", summary, False), ("T12 Dec-25", _t12_tab(MONTHLY), False)])
    periods = [_period("FY2024", "2024-12-31"), _period("FY2025", "2025-12-31")] + _t12_periods()
    month_fig = {k: MONTHLY for k in range(2, 14)}
    total = {k: v * 12 for k, v in MONTHLY.items()}
    tot_labels = tuple(summary_fy25)
    backend = _backend(lambda req: _answer(req, periods, [(1, {0: summary_fy24, 1: summary_fy25}, tot_labels),
                                                          (2, {**month_fig, 14: total}, MAIN)]))
    res = run_prepare(root, backend, as_of=AS_OF)
    pages = _pages(_stmt_request(backend))
    assert "R3:  | Effective gross income | 200000 | 208800" in pages[1]  # leading blank column kept
    assert pages[2].splitlines()[2].startswith("R2: Line | Jan-25 | Feb-25")
    ttm = res.report["ttm"]
    assert ttm["method"] == "annual" and [p["label"] for p in ttm["parts"]] == ["T12 Dec-25 Total"]
    ops = _ops(root)
    assert ops["base_rent"]["amount"] == "199200" and ops["noi"]["amount"] == "140400"  # once, not summed
    assert any("covers the same months as" in n and "[FY2025]" in n for n in res.report["notes"])
    assert ("OPS-PERIOD-CONFLICT" in _codes(res)) is conflict
    assert "OPS-PERIOD-REPEATED" not in _codes(res) and "OPS-TIE" not in _codes(res)


def test_revenue_and_expense_tabs_are_one_statement(root):
    _setup(root, [("Revenue", _single_period_tab("FY2025 revenue", FY2025, REVENUE), False),
                  ("Expenses", _single_period_tab("FY2025 expenses", FY2025, EXPENSES), False)])
    backend = _backend(lambda req: _answer(req, [_period("FY2025", "2025-12-31")],
                                           [(1, {0: FY2025}, REVENUE), (2, {0: FY2025}, EXPENSES)]))
    res = run_prepare(root, backend, as_of=AS_OF)
    ops = _ops(root)
    assert set(ops) == {CODES[k] for k in MAIN} and ops["egi"]["amount"] == "210000" and ops["noi"]["amount"] == "140000"
    assert not {"OPS-TIE", "OPS-PERIOD-REPEATED"} & set(_codes(res)), res.report["warnings"]


def test_one_period_read_from_two_tabs_is_warned(root):
    """The prompt says never to add one period from two tabs; a read that does (a hidden copy of the FY2025 tab put
    into the same period) is warned (the lines are not dropped by code: a reviewer decides)."""
    _setup(root, [("FY2025", _single_period_tab("FY2025", FY2025), False),
                  ("FY2025 copy", _single_period_tab("FY2025", FY2025), True)])
    backend = _backend(lambda req: _answer(req, [_period("FY2025", "2025-12-31")],
                                           [(1, {0: FY2025}, MAIN), (2, {0: FY2025}, MAIN)]))
    res = run_prepare(root, backend, as_of=AS_OF)
    assert _pages(_stmt_request(backend))[2].startswith("Sheet: FY2025 copy (hidden)\n")
    assert any("hidden sheet(s) 'FY2025 copy'" in n for n in res.report["notes"])
    rep = [w for w in res.report["warnings"] if w["code"] == "OPS-PERIOD-REPEATED"]
    assert {w["message"].split(":")[1].split()[0] for w in rep} == {"egi", "total_opex", "noi"}
    assert all("(1, 2)" in w["message"] for w in rep)


def test_workbook_with_two_properties_warns(root):
    other = _single_period_tab("FY2025", {k: v * 2 for k, v in FY2025.items()})
    other[0] = ["Brindlewood Plaza - Operating Statement FY2025 (invented)"]
    _setup(root, [("Quillfield FY2025", _single_period_tab("FY2025", FY2025), False), ("Brindlewood FY2025", other, False)])
    backend = _backend(lambda req: _answer(req, [_period("FY2025", "2025-12-31")], [(1, {0: FY2025}, MAIN)],
                                           properties=("Quillfield Office Park", "Brindlewood Plaza")))
    res = run_prepare(root, backend, as_of=AS_OF)
    w = next(w for w in res.report["warnings"] if w["code"] == "OPS-MULTI-PROPERTY")
    assert "Quillfield Office Park; Brindlewood Plaza" in w["message"]
    assert _ops(root)["noi"]["amount"] == "140000"


def test_pdf_statement_request_is_unchanged(root):
    """PDF statements still go as the file itself, stored under a key with the prompt version in it (2026-11-21,
    code review: under the bare file sha a prompt fix never reached a PDF already read)."""
    from tests.ingest.collateral_fakes import office_backend

    write_office_docs(root / "collateral" / LOAN)
    backend = office_backend()
    run_prepare(root, backend, as_of=AS_OF)
    req = _stmt_request(backend)
    assert req["attachments"] and "Sheet:" not in json.dumps(_pages(req))
    sha = col.file_sha256(root / "collateral" / LOAN / "fake_operating_statement.pdf")
    from avm.ai.provider import FileExtractStore

    assert FileExtractStore(root / "extracts").get(col._stmt_key(sha, pdf=True)) is not None
    assert FileExtractStore(root / "extracts").get(sha) is None


# ---------------------------------------------------------------- validator, schema, prompt


def test_validator_accepts_many_periods_blank_amounts_and_properties():
    periods = [_period(f"P{i}", "", 1) for i in range(40)]
    lines = [{"label": "Base rent", "line_code": "base_rent", "page": p, "quote": f"R3: Base rent | {p}",
              "amounts": ["1,000" if i % 2 == p % 2 else "" for i in range(40)], "recoverable": "unknown",
              "mapping_note": ""} for p in (1, 2)]
    data = {"scale": "1", "scale_quote": "", "periods": periods, "lines": lines,
            "tie_out": [tie("noi", 1, 1, True, "P1")], "properties": ["A", " ", "A", "B"]}
    prop = validate_statement(data, {1, 2})
    assert len(prop.periods) == 40 and prop.lines[0].amounts[0] is None and prop.lines[1].amounts[0] == 1000
    assert prop.properties == ("A", "B")
    del data["properties"]  # optional: earlier replies still validate
    assert validate_statement(data, {1, 2}).properties == ()
    too_many = dict(data, periods=[_period(f"P{i}") for i in range(MAX_PERIODS + 1)])
    with pytest.raises(ProposalRejected):
        validate_statement(too_many, {1, 2})


def test_schema_prompt_and_store_key_name_the_workbook_rules():
    assert "properties" in statement_response_schema([1])["required"]
    assert TEMPLATE_FOR_TASK["operating_statement"] == col.STATEMENT_PROMPT == "extract_statement.v12"
    system = get_template("extract_statement.v7").system
    for words in ("`Sheet: <tab name>`", "R<number>:", "Never count the same months twice", "basis budget",
                  "hidden tab", "`properties`", "Keep the printed sign"):
        assert words in system, words
    assert get_template("extract_statement.v6").system in system  # v6 text unchanged, rules appended
    assert col._stmt_key("a" * 64) != "a" * 64


def test_repeated_subtotals_only_across_pages():
    from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal

    def ln(code, page, amounts):
        return StatementLine(label=code, line_code=code, page=page, quote="q", amounts=amounts)

    per = (StatementPeriod(label="FY2024"), StatementPeriod(label="FY2025"))
    tab_per_year = StatementProposal(periods=per, lines=(ln("noi", 1, (1.0, None)), ln("noi", 2, (None, 2.0))))
    assert col.repeated_subtotals(tab_per_year) == []
    doubled = StatementProposal(periods=per, lines=(ln("noi", 1, (None, 2.0)), ln("noi", 3, (None, 2.0))))
    assert col.repeated_subtotals(doubled) == [("FY2025", "noi", [1, 3])]


def test_parse_rent_roll_is_gone():
    """MetIQ reads every rent roll: no deterministic parser or header rules remain."""
    for name in ("parse_rent_roll", "_HEADER_RULES", "TOTAL_RX", "TOTAL_ROW_RX", "header_field", "_find_header",
                 "_stated_blocks"):
        assert not hasattr(col, name), name
