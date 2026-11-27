"""Regression tests for the avm/ingest review findings (key: ingest)."""

from __future__ import annotations

import importlib.util
import json
import socket
from datetime import date
from pathlib import Path

import pytest

from avm.contracts import OperationsRow
from avm.contracts.prepare import StatementLine, StatementPeriod, StatementProposal
from avm.ingest import standardize
from avm.ingest import collateral as col
from avm.ingest.operations import statement_egi, trailing_12
from avm.ingest.standardizer import TransformError, parse_date

from tests.ingest.collateral_fakes import office_backend, write_office_docs

AS_OF = date(2025, 12, 31)
LOAN = "TST-1"
BATCH = "prep_test"
_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_review_ingest",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in a review-fix test")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    for var in ("ANTHROPIC_API_KEY", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(var, raising=False)


# ---------------------------------------------------------------- standardizer


def test_optional_column_missing_from_file_is_none_not_last_cell(tmp_path):
    f = tmp_path / "rr.csv"
    f.write_text("suite_id,tenant_name,area_sf,rent_psf,rent_basis,lease_exp,escalation_pct\n"
                 "A1,Acme,1000,24000,total_year,2030-12-31,0.03\n")
    t = standardize(f, "rent_roll")
    assert len(t.rows) == 1
    assert t.rows[0].market_rent is None and t.rows[0].escalation_pct == pytest.approx(0.03)


def test_year_only_date_is_not_an_excel_serial():
    with pytest.raises(TransformError):
        parse_date("2030")
    with pytest.raises(TransformError):
        parse_date("2030.0")
    assert parse_date("45000") == date(2023, 3, 15)  # a real serial still parses


# ---------------------------------------------------------------- operations


def test_statement_egi_subtracts_revenue_deductions():
    s, e = date(2025, 1, 1), date(2025, 12, 31)

    def op(code, amount, section):
        return OperationsRow(period_start=s, period_end=e, period_type="actual", line_code=code,
                             line_label=code.replace("_", " ").title(), section=section, amount=amount)

    sel = trailing_12([op("base_rent", 1_000_000.0, "revenue"), op("vacancy_loss", 100_000.0, "revenue"),
                       op("other_opex", 400_000.0, "opex")], None, AS_OF)
    assert statement_egi(sel) == pytest.approx(900_000.0)


# ---------------------------------------------------------------- collateral


def _chunk_reader(replies):
    class R:
        def __init__(self):
            self.k = 0

        def table(self, kind, **kw):
            rows = replies[self.k]
            self.k += 1
            return {"proposal": {"rows": rows, "stated": [], "tie_out": []}, "ai_run_id": f"r{self.k}"}

    return R()


def test_chunked_rent_roll_keeps_a_reused_unit_id_not_in_the_context_lines():
    from avm.ingest.collateral import DocPage, read_rent_roll

    head = ["Rent roll (invented)", "Unit Tenant SF", "100 Alpha 900", "line 3", "line 4", "line 5"]
    text = "\n".join(head + [f"line {i}" for i in range(6, col.RR_CHUNK_ROWS + col.RR_CONTEXT_ROWS + 10)])
    r = _chunk_reader([
        [{"row_no": 1, "suite_id": "100"}, {"row_no": 2, "suite_id": "101"}],  # 101 in Bldg A
        [{"row_no": 1, "suite_id": "100"}, {"row_no": 2, "suite_id": "101"}],  # 100 repeated context; 101 in Bldg B
    ])
    notes: list[str] = []
    got = read_rent_roll(r, (DocPage(page_no=1, text=text),), "sha", "L1", notes)
    assert [x["suite_id"] for x in got["proposal"]["rows"]] == ["100", "101", "101"]
    assert any("100" in n and "context" in n for n in notes)


def test_message_formatter_used_for_warnings():
    w: list = []
    col.warn_failed([col.TieCheck("rr", "occupancy_pct", 0.977, 0.95, 0.0, ties=False),
                     col.TieCheck("rr", "inplace_rent_annual", 1_234_567.0, 1_100_000.25, 0.0),
                     col.TieCheck("rr", "unit_count", 1.0, 2.0, 0.0)], "RR-TIE", w)
    msgs = [x.message for x in w]
    assert "stated 97.7% vs recomputed 95.0%" in msgs[0]
    assert "stated 1,234,567 vs recomputed 1,100,000" in msgs[1]
    assert "stated 1 vs recomputed 2" in msgs[2]
    assert col._csv_bytes(("a",), [{"a": 1234567.5}]) == b"a\n1234567.5\n"  # CSV cells keep the plain form


def test_adopted_reconcile_read_is_not_flagged_incomplete():
    from avm.ingest.collateral import read_unit_mix

    def reply(units_pages, tie_out):
        return {"proposal": {"rows": [{"row_no": 1, "status": "occupied", "suite_id": "1x1", "unit_count": "10",
                                       "occupied_units": "9", "rent_monthly": "9000"}],
                             "stated": [], "page_tallies": [{"page": 1, "units": units_pages, "occupied": "9",
                                                             "rent_monthly": "9000"}],
                             "tie_out": [{"check": "unit_count", "stated": "", "recomputed": "10", "ties": True,
                                          "note": ""}] if tie_out else []}, "ai_run_id": "r"}

    class R:
        def __init__(self):
            self.n = 0

        def table(self, kind, **kw):
            self.n += 1
            return reply("10", True) if self.n == 3 else reply("11", False)

    r = R()
    notes: list[str] = []
    got = read_unit_mix(r, (), "abc", "L1", notes)
    assert r.n == 3 and any("is used" in n for n in notes)
    assert not got.get("incomplete")


def test_choose_period_feb28_after_leap_year_is_365_days():
    prop = StatementProposal(periods=(StatementPeriod(label="FY ending Feb 2025", end_date=date(2025, 2, 28), months=12,
                                                      basis="actual"),),
                             lines=(StatementLine(label="Base rent", line_code="base_rent", page=1, quote="x",
                                                  amounts=(1000.0,)),))
    w: list = []
    pc = col.choose_period(prop, date(2025, 3, 31), 2, None, "s.pdf", w)
    assert (pc.start, pc.end) == (date(2024, 3, 1), date(2025, 2, 28))
    undated = StatementProposal(periods=(StatementPeriod(label="Year 1"),),
                                lines=(StatementLine(label="Base rent", line_code="base_rent", page=1, quote="x",
                                                     amounts=(1000.0,)),))
    pc = col.choose_period(undated, date(2025, 2, 28), 12, None, "s.pdf", w)
    assert (pc.start, pc.end) == (date(2024, 3, 1), date(2025, 2, 28))


# ---------------------------------------------------------------- prepare_loan


@pytest.fixture
def root(tmp_path) -> Path:
    return cli_conf.make_root(tmp_path, loans=("office_001",))


def run_prepare(root: Path, backend):
    from avm.ai.provider import FileExtractStore
    from avm.cli.offline import approve_extract
    from avm.cli.prepare_ai import AiReader
    from tests.ingest.collateral_fakes import fake_factory

    return col.prepare_loan(root, BATCH, LOAN, as_of=AS_OF, ai=AiReader(fake_factory(root, backend),
                                                                         FileExtractStore(root / "extracts"),
                                     classify_db=_classify_db(root)),
                            approve_extract=approve_extract, today=date(2026, 1, 15))


def test_rent_roll_over_nra_does_not_claim_a_vacant_row_was_added(root):
    import openpyxl

    cdir = root / "collateral" / LOAN
    write_office_docs(cdir)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Rent Roll"
    ws.append(["Synthetic rent roll (invented)"])
    ws.append([])
    ws.append(["Suite", "Tenant", "Area (SF)", "Rent ($/SF/yr)", "Annual Rent ($)", "Lease Start", "Lease Expiry",
               "Recovery Type"])
    ws.append(["100", "Fakeco Alpha LLC", 6000, 25, 150000, "2025-01-01", "2030-12-31", "Net"])
    ws.append(["200", "Fakeco Beta Inc", 5000, 25, 125000, "2025-06-01", "2029-05-31", "Net"])
    ws.append([None, "Total", 11000, 25, 275000])
    wb.save(cdir / "fake_rent_roll.xlsx")
    res = run_prepare(root, office_backend())
    codes = [w["code"] for w in res.report["warnings"]]
    assert "RR-AREA-OVER-NRA" in codes and "RR-NRA" not in codes


def test_corrupt_appraisal_extract_is_refused_not_a_traceback(root):
    write_office_docs(root / "collateral" / LOAN)
    ex = root / "properties" / LOAN / "origination" / "appraisal_extract.json"
    ex.parent.mkdir(parents=True, exist_ok=True)
    ex.write_text('{"status": "reviewed", "appraisal_sha')
    with pytest.raises(col.PrepareRefused, match="appraisal_extract.json is not valid"):
        run_prepare(root, office_backend())
    ex.write_text(json.dumps(["not", "an", "object"]))
    with pytest.raises(col.PrepareRefused, match="appraisal_extract.json is not valid"):
        run_prepare(root, office_backend())


def _classify_db(root):
    from avm.store.db import Database

    return Database(root / "app.sqlite")
