"""Regression: cleanup after the 2026-11-20/21 user decisions.

* The rent-roll prompts stay on v5 (their versions are in stored-read keys; a bump only to drop the token sentence
  would force every stored rent-roll read to be paid for again).
* Deduction lines are positive magnitudes at the one point every operations row passes (``OperationsRow``), so an
  operations CSV written with ``vacancy_loss`` -50000 is read as 50000 and EGI subtracts it.
* The workbook ``ROUND`` uses the shared ``avm.contracts.excel_round`` (15 significant digits).
* Masking leftovers (``redaction_terms``, the ``RedactingProvider`` alias) are gone; request bytes are unchanged.
"""

from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from avm.ai.prompts import TEMPLATE_FOR_TASK, TEMPLATES, build_request_body, get_template
from avm.ai.schemas import CONTEXT_FIELDS, ExtractionRequest, wire_payload
from avm.contracts import OPERATIONS_DEDUCTION_CODES, LineCode, OperationsRow, excel_round
from avm.contracts.config import excel_round as config_excel_round
from avm.ingest import collateral
from avm.ingest.operations import statement_egi, trailing_12
from avm.ingest.standardizer import standardize
from avm.reporting import formula
from avm.validation.ops_checks import DEDUCTION_CODES

REPO = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- prompt versions


def test_rent_roll_prompts_in_the_store_keys():
    # 2026-11-21: the leased read moved to v6 (space type / recovery structure are MetIQ's); floor plan and unit mix
    # stay on v5 so multifamily, storage and seniors reads are not paid for again
    assert TEMPLATE_FOR_TASK["rent_roll"] == collateral.RENT_ROLL_PROMPT == "extract_rent_roll.v8"
    assert TEMPLATE_FOR_TASK["rent_roll_summary"] == collateral.FLOOR_PLAN_PROMPT == "extract_floor_plan.v5"
    assert TEMPLATE_FOR_TASK["rent_roll_mix"] == collateral.UNIT_MIX_PROMPT == "extract_unit_mix.v5"
    for tid in ("extract_floor_plan.v6", "extract_unit_mix.v6"):
        assert tid not in TEMPLATES


def test_workbook_statement_key_names_the_live_statement_prompt():
    assert collateral.STATEMENT_PROMPT == TEMPLATE_FOR_TASK["operating_statement"]


# ---------------------------------------------------------------- deductions are magnitudes


def _row(code: LineCode, section: str, amount: float) -> OperationsRow:
    return OperationsRow.model_validate({
        "period_start": "2026-01-01", "period_end": "2026-12-31", "period_type": "actual",
        "line_code": code.value, "line_label": code.value, "section": section, "amount": amount})


@pytest.mark.parametrize("code", sorted(OPERATIONS_DEDUCTION_CODES))
def test_negative_deduction_is_read_as_magnitude(code):
    assert _row(code, "revenue", -50000).amount == 50000.0
    assert _row(code, "revenue", 50000).amount == 50000.0


def test_other_negative_amounts_keep_their_sign():
    assert _row(LineCode.REPAIRS_MAINTENANCE, "opex", -500).amount == -500.0  # a credit nets against its category
    assert _row(LineCode.OTHER_INCOME, "revenue", -1200).amount == -1200.0
    assert _row(LineCode.NOI, "subtotal", -25000).amount == -25000.0


def test_deduction_sets_agree():
    assert DEDUCTION_CODES == set(OPERATIONS_DEDUCTION_CODES)


@pytest.mark.parametrize("batch, loan, egi", [
    ("synthetic_1234", "1234", 800000 + 200000 + 50000 - 50000),
    ("synthetic_123456", "123456", 2880000 + 500000 + 120000 - 100000),
])
def test_old_operations_csv_with_negative_vacancy_reads_correctly(tmp_path, batch, loan, egi):
    src = REPO / "avm_data" / "batches" / batch / "operations" / f"{loan}.csv"
    if not src.exists():
        pytest.skip(f"{src} not present")
    raw_vac = [ln for ln in src.read_text().splitlines() if ",vacancy_loss," in ln]
    assert raw_vac and all(",-" in ln for ln in raw_vac)  # the file itself still prints the deduction negative
    f = tmp_path / src.name
    shutil.copy(src, f)  # read a copy: the batch file is never touched
    table = standardize(f, "operations")
    vac = [r.amount for r in table.rows if r.line_code is LineCode.VACANCY_LOSS]
    assert vac and all(v > 0 for v in vac)
    as_of = max(r.period_end for r in table.rows)
    sel = trailing_12(table.rows, table.row_provs, as_of)
    assert sel is not None
    revenue = sum(ln.amount for ln in sel.lines if ln.section.value == "revenue" and ln.code not in DEDUCTION_CODES
                  and ln.code not in (LineCode.EGI,))
    deductions = sum(ln.amount for ln in sel.lines if ln.code in DEDUCTION_CODES)
    assert deductions > 0
    got = statement_egi(sel)
    if sel.amount(LineCode.EGI) is None:
        assert got == pytest.approx(revenue - deductions)  # vacancy comes off EGI, never onto it
    if egi is not None:
        assert got == pytest.approx(egi)


# ---------------------------------------------------------------- one Excel ROUND


def test_workbook_round_is_the_shared_excel_round():
    assert excel_round is config_excel_round
    assert formula.excel_round is config_excel_round
    assert formula.excel_round(2.675, 2) == 2.68  # 15-significant-digit reading
    assert formula.excel_round(-2.5, 0) == -3.0
    assert formula.excel_round(1235, -1) == 1240.0
    assert formula.excel_round(1.0000000000000002e15 + 0.5, 0) == config_excel_round(1.0000000000000002e15 + 0.5, 0)


# ---------------------------------------------------------------- masking leftovers


def test_redaction_leftovers_are_gone():
    import avm.ai.provider as provider

    assert not hasattr(provider, "RedactingProvider")
    assert "redaction_terms" not in ExtractionRequest.model_fields
    assert "redaction_terms" not in CONTEXT_FIELDS
    assert set(CONTEXT_FIELDS) == {"file_sha256", "loan_id", "force_reason", "tie_out", "attachments", "unit_property"}
    with pytest.raises(ValueError):
        ExtractionRequest(doc_type="rent_roll", target_schema=(), pages=(), redaction_terms={"loan": ("X",)})


def test_request_bytes_unchanged_by_removing_redaction_terms():
    """The field was context only (never in ``wire_payload``), so removing it leaves the request body as it was:
    the payload is the request's non-context fields only (the bytes were compared before and after the edit)."""
    from avm.ai.provider import Page, response_schema

    req = ExtractionRequest(doc_type="rent_roll", target_schema=(), pages=(Page(page_no=1, text="R1: a | b"),),
                            file_sha256="z" * 64, tie_out=True)
    body = build_request_body(get_template(TEMPLATE_FOR_TASK["rent_roll"]),
                              {"request": wire_payload(req), "response_schema": response_schema(req)}, "x")
    sent = json.loads(body)
    assert "redaction_terms" not in body.decode() and "file_sha256" not in body.decode()
    # ``suites`` (rent-schedule read, 2026-11-23) is additive: left out while empty, so this body is unchanged
    assert set(wire_payload(req)) == set(ExtractionRequest.model_fields) - CONTEXT_FIELDS - {
        "suites", "mla_profiles", "mla_assignments", "match_suites"}  # additive (2026-11-26): left out while empty
    assert sent["prompt_template_id"] == "extract_rent_roll.v8"


def test_unit_property_statements_use_their_own_prompt_and_key():
    """v11 (2026-11-22, code review): an apartment, self-storage or seniors statement goes out under
    extract_statement.v11 with its own store key; every other type keeps v10 and its stored reads."""
    from avm.ai.prompts import TEMPLATES

    assert TEMPLATE_FOR_TASK["operating_statement_units"] == collateral.STATEMENT_PROMPT_UNITS == "extract_statement.v11"
    assert "ground-floor retail" in TEMPLATES["extract_statement.v11"].system
    sha = "d" * 64
    assert collateral._stmt_key(sha, units=True) != collateral._stmt_key(sha)
    assert collateral._stmt_key(sha) == collateral._stmt_key(sha, units=False)
    req = ExtractionRequest(doc_type="operating_statement", target_schema=(), pages=(), unit_property=True)
    assert "unit_property" not in wire_payload(req)


@pytest.mark.parametrize("units, template", [(True, "extract_statement.v11"), (False, "extract_statement.v12")])
def test_statement_template_follows_the_property(tmp_path, units, template):
    from avm.cli.prepare_ai import AiReader
    from tests.ingest.collateral_fakes import fake_factory, office_backend

    backend = office_backend()
    reader = AiReader(fake_factory(tmp_path, backend), None)
    try:
        reader.table("operating_statement", loan_id="L1", pages=(), sha="e" * 64, unit_property=units)
    except Exception:  # noqa: BLE001 - the canned answer need not fit empty pages; only the request matters here
        pass
    req = next(r for r in backend.requests if r["task"] == "extract_statement")
    assert req["prompt_template_id"] == template
