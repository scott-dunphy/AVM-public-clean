"""Loan contracts: additive fields leave every existing document and hash unchanged; round trips (plan 2.3, 6)."""

from __future__ import annotations

import json

from avm.contracts import Config, EngineResult, ValuationRow
from avm.contracts.enums import DebtStatus
from avm.contracts.loan import DebtResult, LoanSettings, LoanTerms, loan_input_hash
from avm.contracts.results import RunManifest
from avm.ingest.loan_terms import build_loan_input
from avm.reference import config as ref_config
from tests.engine.loan.helpers import S, fixed_terms
from datetime import date


def test_config_loan_settings_are_left_out_while_at_defaults():
    dumped = Config().model_dump(mode="json")
    assert "loan" not in dumped
    assert Config().loan == LoanSettings()
    base = ref_config.config_hash(Config())
    assert ref_config.config_hash(Config(loan=LoanSettings())) == base
    changed = ref_config.config_hash(Config(loan=LoanSettings(round_payment_cents=False)))
    assert changed != base


def test_debt_result_is_absent_from_engine_results_until_the_batch_sets_it():
    fields = EngineResult.model_fields
    assert "debt" in fields and fields["debt"].default is None
    assert DebtResult(status=DebtStatus.NO_TERMS).model_dump(mode="json")["status"] == "no_terms"


def test_reserved_debt_slots_are_typed_none():
    dr = DebtResult(status=DebtStatus.OK)
    assert dr.coverage is None and dr.refinance is None and dr.rating is None
    assert "coverage" not in dr.model_dump(mode="json")


def test_valuation_row_new_columns_default_to_blank():
    row = ValuationRow(loan_id="x", status="OK")
    for col in ("debt_status", "loan_rate", "loan_input_hash", "dscr_year1", "debt_yield_year1", "ltv_at_maturity"):
        assert getattr(row, col) is None


def test_run_manifest_additive_fields_are_absent_when_unused():
    rm = RunManifest(batch_label="x", started_at="2026-01-01T00:00:00+00:00", code_version="t")
    doc = rm.model_dump(mode="json")
    assert "loan_input_hashes" not in doc and "rate_curves" not in doc


def test_loan_terms_round_trip_through_json_with_provenance():
    t = fixed_terms()
    again = LoanTerms.model_validate_json(t.model_dump_json())
    assert again == t


def test_loan_input_hash_is_stable_across_a_round_trip():
    inp = build_loan_input(fixed_terms(), date(2026, 1, 1), LoanSettings())
    h = loan_input_hash(inp)
    assert loan_input_hash(type(inp).model_validate_json(inp.model_dump_json())) == h


def test_unknown_keys_are_refused_on_loan_contracts():
    doc = json.loads(fixed_terms().model_dump_json())
    doc["not_a_field"] = 1
    try:
        LoanTerms.model_validate(doc)
    except Exception:
        return
    raise AssertionError("extra key accepted")


def test_scalar_helpers_produce_sourced_values():
    assert S(0.05, "rate").unit == "rate"
