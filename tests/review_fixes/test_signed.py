"""Statement amounts keep their printed sign (2026-11-21, user: "Store negatives as negatives").

A credit printed inside an expense or revenue category ('(1,200)' insurance refund, a negative other-income
adjustment) is stored negative and nets against its category; deduction lines (vacancy, credit loss, concessions)
stay positive magnitudes that consumers subtract, however they are printed.  Fake AI backend only (no network).
"""

from __future__ import annotations

import csv
import io
import json
import socket
from datetime import date
from pathlib import Path

import pytest

from avm.ai.documents import (
    DEDUCTION_LINE_CODES,
    parse_amount,
    parse_signed_amount,
    validate_statement,
)
from avm.ai.errors import ProposalRejected
from avm.ai.prompts import TEMPLATE_FOR_TASK, get_template
from avm.contracts import LineCode, PeriodType
from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal
from avm.ingest import StandardizedTable, standardize
from avm.ingest import collateral as col
from avm.validation.ops_checks import DEDUCTION_CODES, statement_arithmetic

from tests.ingest.collateral_fakes import (
    FakeBackend,
    _line,
    appraisal_answer,
    make_pdf,
    tie,
    write_office_docs,
)
from tests.ingest.test_collateral import AS_OF, BATCH, LOAN, cli_conf, run_prepare
from tests.ingest.test_osar import write_canonical_osar


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    for var in ("ANTHROPIC_API_KEY", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------- parsing


@pytest.mark.parametrize("text,value", [
    ("1,200", 1200.0), ("$1,200", 1200.0), ("(1,200)", -1200.0), ("($1,200)", -1200.0), ("$(1,200)", -1200.0),
    ("-1,200", -1200.0), ("1,200-", -1200.0), ("1,200 CR", -1200.0), ("1,200CR", -1200.0), ("1,200 cr", -1200.0),
    ("(1,200.50)", -1200.5), ("0", 0.0), ("", None), ("-", None), (" ", None),
])
def test_printed_sign_is_kept(text, value):
    assert parse_signed_amount(text, "x") == value


@pytest.mark.parametrize("text", ["abc", "(1,200", "1,200)", "CR", "1,2,00x", "((1,200))", "10,000 10,000", "1 200"])
def test_unreadable_amount_is_rejected(text):
    with pytest.raises(ProposalRejected):
        parse_signed_amount(text, "x")


def test_rent_roll_figures_stay_magnitudes():
    assert parse_amount("(1,200)", "x") == 1200.0 and parse_amount("-1,200", "x") == 1200.0
    with pytest.raises(ProposalRejected):
        parse_amount("750 800", "x")  # two numbers in one cell are never joined


def test_deduction_codes_agree_with_ops_checks():
    assert DEDUCTION_LINE_CODES == {c.value for c in DEDUCTION_CODES}


def _wire(lines, periods=("FY2025",)):
    return {"scale": "1", "scale_quote": "", "periods": [{"label": p, "end_date": "", "months": 12} for p in periods],
            "lines": lines, "tie_out": []}


def test_validate_statement_keeps_credits_negative_and_deductions_positive():
    prop = validate_statement(_wire([
        _line("Other income adjustment", "other_income", ["(500)"], "Other income adjustment (500)"),
        _line("Vacancy", "vacancy_loss", ["(10,000)"], "Vacancy (10,000)"),
        _line("Bad debt", "credit_loss", ["-2,000"], "Bad debt -2,000"),
        _line("Concessions", "concessions", ["3,000"], "Concessions 3,000"),
        _line("Insurance refund", "insurance", ["1,200 CR"], "Insurance refund 1,200 CR"),
        _line("NOI", "noi", ["(4,000)"], "NOI (4,000)"),
    ]), {1})
    got = {ln.label: ln.amounts[0] for ln in prop.lines}
    assert got == {"Other income adjustment": -500.0, "Vacancy": 10000.0, "Bad debt": 2000.0, "Concessions": 3000.0,
                   "Insurance refund": -1200.0, "NOI": -4000.0}


# ---------------------------------------------------------------- statement rows and arithmetic


def _prop(lines) -> StatementProposal:
    return StatementProposal(periods=(StatementPeriod(label="FY2025", months=12),),
                             lines=tuple(StatementLine(label=lb, line_code=c, page=1, quote=lb, amounts=(a,), recoverable=r)
                                         for lb, c, a, r in lines))


def test_credit_nets_against_its_category_and_arithmetic_ties():
    prop = _prop([("Base rent", "base_rent", 100000.0, None), ("Rent credit", "base_rent", -2000.0, None),
                  ("Vacancy", "vacancy_loss", -5000.0, None),  # printed negative, stored or combined as such
                  ("EGI", "egi", 93000.0, None),
                  ("Insurance", "insurance", 10000.0, True), ("Insurance refund", "insurance", -1200.0, True),
                  ("Taxes", "real_estate_taxes", 20000.0, True), ("Total opex", "total_opex", 28800.0, None),
                  ("NOI", "noi", 64200.0, None)])
    prop = col.deduction_magnitudes(prop)
    assert next(ln for ln in prop.lines if ln.line_code == "vacancy_loss").amounts == (5000.0,)
    w: list = []
    pc = col.choose_period(prop, date(2025, 12, 31), 12, None, "s.pdf", w)
    notes, maps = [], []
    rows = col.statement_rows(prop, pc, occupancy=0.9, unit_kernel=False, stmt_file="s.pdf", notes=notes, mappings=maps)
    by = {r.line_code: r for r in rows}
    assert by[LineCode.INSURANCE].amount == 8800.0  # 10,000 + (1,200), not 11,200
    assert by[LineCode.BASE_RENT].amount == 98000.0
    assert by[LineCode.VACANCY_LOSS].amount == 5000.0
    assert all(g.rel < 1e-9 for g in statement_arithmetic(rows)), statement_arithmetic(rows)
    assert not any("nets to" in n for n in notes)


def test_a_deduction_combined_negative_is_still_a_magnitude_and_a_net_negative_line_is_noted():
    # a TTM combination (YTD + FY - prior YTD) can leave a deduction below zero: still written as a magnitude
    prop = _prop([("Vacancy", "vacancy_loss", -700.0, None), ("Other income", "other_income", 300.0, None),
                  ("Other income reversal", "other_income", -800.0, None)])
    pc = col.choose_period(prop, date(2025, 12, 31), 12, None, "s.pdf", [])
    notes: list[str] = []
    rows = col.statement_rows(prop, pc, occupancy=None, unit_kernel=False, stmt_file="s.pdf", notes=notes, mappings=[])
    by = {r.line_code: r.amount for r in rows}
    assert by == {LineCode.VACANCY_LOSS: 700.0, LineCode.OTHER_INCOME: -500.0}
    assert any("other_income" in n and "nets to -500" in n for n in notes)


# ---------------------------------------------------------------- standardized spreadsheets (OSAR xlsx)


def test_standardizer_keeps_signs_but_deductions_are_magnitudes(tmp_path):
    write_canonical_osar(tmp_path / "osar.xlsx", (
        ("Base Rent", "base_rent", "revenue", 1000000, 980000, ""),
        ("Other Income", "other_income", "revenue", "(2,500)", 0, ""),
        ("Vacancy", "vacancy_loss", "revenue", "(50,000)", "50,000", ""),
        ("Insurance", "insurance", "opex", "(1,200)", 52000, "true"),
    ))
    t = standardize(tmp_path / "osar.xlsx", "osar", source_file="batches/2026Q3/osar/L1.xlsx")
    assert isinstance(t, StandardizedTable), t
    act = {r.line_code.value: r.amount for r in t.rows if r.period_type is PeriodType.ACTUAL}
    norm = {r.line_code.value: r.amount for r in t.rows if r.period_type is PeriodType.NORMALIZED}
    assert act["other_income"] == -2500.0 and act["insurance"] == -1200.0
    assert act["vacancy_loss"] == 50000.0 and norm["vacancy_loss"] == 50000.0


# ---------------------------------------------------------------- end to end: fake MetIQ read -> ops CSV -> engine

CREDIT_LINES = [
    "Synthetic Operating Statement with credits (invented)",
    "Line Recoverable FY2024 FY2025",
    "Base rent 190,000 200,000",
    "Expense recoveries 20,000 20,000",
    "Other income adjustment (500) (500)",
    "Less: vacancy and credit loss (10,000) (10,000)",
    "Effective gross income 199,500 209,500",
    "Real estate taxes Y 40,000 40,000",
    "Insurance Y 10,000 10,000",
    "Insurance refund Y (1,200) (1,200)",
    "Management fee N 20,000 20,000",
    "Total operating expenses 68,800 68,800",
    "NET OPERATING INCOME 130,700 140,700",
]


def credit_statement_answer() -> dict:
    L = CREDIT_LINES
    out = [
        _line("Base rent", "base_rent", ["190,000", "200,000"], L[2]),
        _line("Expense recoveries", "expense_reimbursement", ["20,000", "20,000"], L[3]),
        _line("Other income adjustment", "other_income", ["(500)", "(500)"], L[4]),
        _line("Less: vacancy and credit loss", "vacancy_loss", ["(10,000)", "(10,000)"], L[5]),
        _line("Effective gross income", "egi", ["199,500", "209,500"], L[6]),
        _line("Real estate taxes", "real_estate_taxes", ["40,000", "40,000"], L[7], "true"),
        _line("Insurance", "insurance", ["10,000", "10,000"], L[8], "true"),
        _line("Insurance refund", "insurance", ["(1,200)", "(1,200)"], L[9], "true"),
        _line("Management fee", "management_fee", ["20,000", "20,000"], L[10], "false"),
        _line("Total operating expenses", "total_opex", ["68,800", "68,800"], L[11]),
        _line("NET OPERATING INCOME", "noi", ["130,700", "140,700"], L[12]),
    ]
    return {"scale": "1", "scale_quote": "",
            "periods": [{"label": "FY2024", "end_date": "", "months": 12}, {"label": "FY2025", "end_date": "", "months": 12}],
            "lines": out,
            "tie_out": [tie("egi", 209500, 209500, True, "FY2025"), tie("total_opex", 68800, 68800, True, "FY2025"),
                        tie("noi", 140700, 140700, True, "FY2025")]}


@pytest.fixture
def root(tmp_path) -> Path:
    return cli_conf.make_root(tmp_path, loans=("office_001",))


def test_credits_flow_from_the_read_to_the_ops_csv_and_the_engine(root, tmp_path):
    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    (cdir / "fake_operating_statement.pdf").write_bytes(make_pdf([CREDIT_LINES]))
    backend = FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": credit_statement_answer()})
    res = run_prepare(root, backend)
    codes = [w["code"] for w in res.report["warnings"]]
    assert "OPS-TIE" not in codes and "MODEL-TIE-DISAGREES" not in codes, res.report["warnings"]
    # the request went out with the signed-amount prompt
    st = next(r for r in backend.requests if r["task"] == "extract_statement")
    # v7 (2026-11-21, workbook tabs) keeps the v6 sign rule
    assert st["prompt_template_id"] == TEMPLATE_FOR_TASK["operating_statement"] == "extract_statement.v12"
    assert "Keep the printed sign" in get_template("extract_statement.v6").system
    assert "Keep the printed sign" in get_template("extract_statement.v7").system

    ops_text = (root / "batches" / BATCH / "operations" / f"{LOAN}.csv").read_text()
    rows = {r["line_code"]: r for r in csv.DictReader(io.StringIO(ops_text))
            if r["period_end"] == "2025-12-31"}
    assert float(rows["insurance"]["amount"]) == 8800.0  # 10,000 + (1,200)
    assert rows["insurance"]["line_label"] == "Insurance and Insurance refund"
    assert float(rows["other_income"]["amount"]) == -500.0  # nets negative: written as printed (and noted)
    assert any("other_income" in n and "nets to -500" in n for n in res.report["notes"]), res.report["notes"]
    assert not rows["other_income"]["amount"].startswith("'")  # a number, not formula-guarded text
    assert float(rows["vacancy_loss"]["amount"]) == 10000.0  # printed (10,000): still a positive magnitude
    assert float(rows["total_opex"]["amount"]) == 68800.0 and float(rows["noi"]["amount"]) == 140700.0
    assert float(rows["egi"]["amount"]) == 209500.0

    from avm.cli.batch import value_one

    o, _ = value_one(root, BATCH, LOAN, as_of=AS_OF, out_dir=tmp_path / "out")
    assert o.row.value_reconciled and o.result is not None, (o.status, o.errors)
    inp = o.result.inputs
    opex = {ln.code: ln for ln in inp.opex_lines}
    assert opex[LineCode.INSURANCE].statement_amount == 8800.0 and opex[LineCode.INSURANCE].recoverable
    other = {ln.code: ln for ln in inp.other_income_lines}
    assert other["other_income"].statement_amount == -500.0 and other["other_income"].base_amount < 0
    bp = inp.base_period
    assert (bp.egi, bp.total_opex, bp.noi) == (209500.0, 68800.0, 140700.0)
    # a net-negative line is projected like any other (grown at its rate): it stays negative, never flips sign
    lines = o.result.schedule.lines
    oi = next(v for k, v in lines.items() if k.startswith("other_income") and "other_income" in k.split(".")[-1])
    assert all(v < 0 for v in oi), oi
    ins = next(v for k, v in lines.items() if k.endswith("insurance"))
    assert all(v > 0 for v in ins)
    assert json.dumps(o.row.model_dump(mode="json"))  # the valuation row serializes (no NaN from a negative line)


def test_a_recoverable_expense_netting_below_zero_values_and_projects_negative(root, tmp_path):
    """Insurance 1,000 + refund (1,200) nets to (200), a recoverable line: the loan values, the projected line stays
    negative and lowers the recoverable pool (recoveries fall by the credit's share), nothing is NaN."""
    lines = [ln.replace("Insurance Y 10,000 10,000", "Insurance Y 1,000 1,000")
             .replace("Total operating expenses 68,800 68,800", "Total operating expenses 59,800 59,800")
             .replace("NET OPERATING INCOME 130,700 140,700", "NET OPERATING INCOME 139,700 149,700") for ln in CREDIT_LINES]
    ans = credit_statement_answer()
    for ln, quote in zip(ans["lines"], lines[2:]):
        ln["quote"] = quote
    by = {ln["label"]: ln for ln in ans["lines"]}
    by["Insurance"]["amounts"] = ["1,000", "1,000"]
    by["Total operating expenses"]["amounts"] = ["59,800", "59,800"]
    by["NET OPERATING INCOME"]["amounts"] = ["139,700", "149,700"]
    ans["tie_out"] = [tie("egi", 209500, 209500, True, "FY2025"), tie("total_opex", 59800, 59800, True, "FY2025"),
                      tie("noi", 149700, 149700, True, "FY2025")]
    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    (cdir / "fake_operating_statement.pdf").write_bytes(make_pdf([lines]))
    res = run_prepare(root, FakeBackend({"extract_appraisal": appraisal_answer(), "extract_statement": ans}))
    assert "OPS-TIE" not in [w["code"] for w in res.report["warnings"]], res.report["warnings"]
    assert any("insurance" in n and "nets to -200" in n for n in res.report["notes"]), res.report["notes"]

    from avm.cli.batch import value_one

    o, _ = value_one(root, BATCH, LOAN, as_of=AS_OF, out_dir=tmp_path / "out")
    assert o.row.value_reconciled and o.result is not None, (o.status, o.errors)
    import math

    assert all(math.isfinite(v) for vals in o.result.schedule.lines.values() for v in vals)
    ins_line = {ln.code: ln for ln in o.result.inputs.opex_lines}[LineCode.INSURANCE]
    assert ins_line.statement_amount == -200.0 and ins_line.recoverable
    ins = next(v for k, v in o.result.schedule.lines.items() if k.endswith("insurance"))
    assert all(v < 0 for v in ins), ins
    rc = o.result.inputs.recovery
    assert 0.0 <= rc.efficiency <= 1.10


# ---------------------------------------------------------------- ratio guards with signed lines


def _sel(*lines, occ=0.9):
    from avm.contracts import BasePeriodSource, Section
    from avm.ingest.operations import BaseSelection, StatementLine as SL

    sec = {LineCode.UTILITY_REIMBURSEMENT: Section.REVENUE, LineCode.POWER_REIMBURSEMENT: Section.REVENUE,
           LineCode.BASE_RENT: Section.REVENUE, LineCode.EGI: Section.SUBTOTAL}
    return BaseSelection(BasePeriodSource.TRAILING_12, date(2025, 1, 1), date(2025, 12, 31), PeriodType.ACTUAL,
                         tuple(SL(c, c.value, sec.get(c, Section.OPEX), a, None, None) for c, a in lines), occ)


def test_rubs_and_power_efficiency_ignore_a_net_negative_line():
    from avm.ingest.calibration import power_efficiency, utility_efficiency

    assert utility_efficiency(_sel((LineCode.UTILITY_REIMBURSEMENT, 900.0), (LineCode.UTILITIES, 1000.0)), 0.9) == 1.0
    assert utility_efficiency(_sel((LineCode.UTILITY_REIMBURSEMENT, 900.0), (LineCode.UTILITIES, -100.0)), 0.9) is None
    assert utility_efficiency(_sel((LineCode.UTILITY_REIMBURSEMENT, -50.0), (LineCode.UTILITIES, 1000.0)), 0.9) is None
    assert power_efficiency(_sel((LineCode.POWER_REIMBURSEMENT, 800.0), (LineCode.POWER, 1000.0))) == 0.8
    assert power_efficiency(_sel((LineCode.POWER_REIMBURSEMENT, 800.0), (LineCode.POWER, -10.0))) == 1.0
    assert power_efficiency(_sel((LineCode.POWER_REIMBURSEMENT, -80.0), (LineCode.POWER, 1000.0))) == 1.0


def test_fee_rate_and_lump_split_with_zero_or_negative_egi():
    from avm.ingest.operations import repair_statement, statement_fee_rate

    assert statement_fee_rate(_sel((LineCode.EGI, -1000.0), (LineCode.MANAGEMENT_FEE, 30.0))) is None
    assert statement_fee_rate(_sel((LineCode.BASE_RENT, 0.0), (LineCode.MANAGEMENT_FEE, 30.0))) is None
    sel, notes = repair_statement(_sel((LineCode.EGI, -1000.0), (LineCode.OTHER_OPEX, 500.0)), 0.03)
    assert notes == () and sel.amount(LineCode.MANAGEMENT_FEE) is None  # no negative fee split out
    sel, notes = repair_statement(_sel((LineCode.EGI, 1000.0), (LineCode.OTHER_OPEX, -500.0)), 0.03)
    assert notes == ()  # a net-credit lump is never split
