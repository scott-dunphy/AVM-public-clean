"""Regression tests for the cross-package review findings (key: cross)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "avm_store_fakes_review_cross", Path(__file__).resolve().parents[1] / "store" / "_fakes.py"
)
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)

BOM = "﻿"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB"):
        monkeypatch.delenv(k, raising=False)


# ---------------------------------------------------------------- one batch-label rule


def _cli_ok(label: str) -> bool:
    from avm.cli.batch import BatchError, check_label

    try:
        check_label(label)
    except BatchError:
        return False
    return True


def _prepare_ok(label: str) -> bool:
    from avm.ingest.collateral import PrepareError, _check_ids

    try:
        _check_ids(label, "L1")
    except PrepareError:
        return False
    return True


def _web_ok(label: str) -> bool:
    from fastapi import HTTPException

    from avm.web.app import _check_label

    try:
        _check_label(label)
    except HTTPException:
        return False
    return True


LONG_ID = "A" * 64  # the longest loan id the upload and prepare paths accept
LABELS = ["2026Q3", "2026-Q3_retry", "a", "new_batch", f"loan_{LONG_ID}",
          "Q4.2026", "_x", "-x", "..", ".", "a/b", "a b", "", "x" * 81, "ok\n"]


@pytest.mark.parametrize("label", LABELS)
def test_prepare_web_and_batch_runner_agree_on_batch_labels(label):
    assert _cli_ok(label) == _prepare_ok(label) == _web_ok(label)


def test_default_single_loan_label_is_runnable():
    """The web's default ``loan_{id}`` for a 64-character loan id is a label run-batch/value-loan accept."""
    assert _cli_ok(f"loan_{LONG_ID}")
    assert _prepare_ok(f"loan_{LONG_ID}")


@pytest.mark.parametrize("label", ["Q4.2026", "_x", "x" * 81])
def test_labels_the_runner_refuses_are_refused_by_prepare(label):
    assert not _cli_ok(label)
    assert not _prepare_ok(label)
    assert not _web_ok(label)


# ---------------------------------------------------------------- loans.csv with a BOM (Excel "CSV UTF-8")


@pytest.fixture
def bom_client(tmp_path):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = fakes.make_data_root(tmp_path / "data")
    loans = root / "batches" / "2099Q1" / "loans.csv"
    loans.write_text(BOM + loans.read_text(), encoding="utf-8")
    app = create_app(data_root=root)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


def test_web_batch_loans_reads_a_bom_loans_csv(bom_client):
    r = bom_client.get("/api/batches/2099Q1/loans")
    assert r.status_code == 200
    assert [x["loan_id"] for x in r.json()["loans"]] == ["FAKE-001"]


def test_web_loan_picker_and_loan_batch_read_a_bom_loans_csv(bom_client):
    loans = bom_client.get("/api/loans").json()["loans"]
    assert [(x["loan_id"], x["batch"]) for x in loans] == [("FAKE-001", "2099Q1")]


def test_collateral_batch_type_reads_a_bom_loans_csv(tmp_path):
    from avm.contracts import PropertyType
    from avm.ingest.collateral import _batch_type

    (tmp_path / "loans.csv").write_text(BOM + "loan_id,property_type\nL1,office\n", encoding="utf-8")
    assert _batch_type(tmp_path, "L1") is PropertyType.OFFICE


def test_batch_runner_reads_a_bom_loans_csv(tmp_path):
    from avm.cli.batch import load_loans

    b = tmp_path / "batches" / "b1"
    b.mkdir(parents=True)
    (b / "loans.csv").write_text(BOM + "loan_id,property_name,property_type,servicer\nL1,One,office,s\n",
                                 encoding="utf-8")
    assert [r.loan_id for r in load_loans(tmp_path, "b1")] == ["L1"]


# ---------------------------------------------------------------- one data_root default


def test_reference_and_store_share_one_data_root_default(tmp_path, monkeypatch):
    from avm.reference._io import data_root as ref_root
    from avm.store.config import PROJECT_ROOT
    from avm.store.config import data_root as store_root

    monkeypatch.chdir(tmp_path)
    assert ref_root() == store_root() == PROJECT_ROOT / "avm_data"
    monkeypatch.setenv("AVM_DATA_ROOT", str(tmp_path / "env"))
    assert ref_root() == store_root() == tmp_path / "env"
    assert ref_root(tmp_path / "x") == store_root(tmp_path / "x") == tmp_path / "x"


# ---------------------------------------------------------------- a usage exit inside a batch command


def test_bad_as_of_on_run_batch_exits_with_the_usage_code(tmp_path):
    from typer.testing import CliRunner

    from avm.cli.main import EXIT_USAGE, app

    r = CliRunner().invoke(app, ["--data-root", str(tmp_path), "run-batch", "b1", "--as-of", "31/12/2025"])
    assert r.exit_code == EXIT_USAGE, r.output
    assert "batch failed" not in r.output


# ---------------------------------------------------------------- shared constants stay equal to their sources


def test_unit_kernel_types_match_the_engine_modules():
    from avm.contracts.enums import UNIT_KERNEL_TYPES
    from avm.engine.types import registry

    assert UNIT_KERNEL_TYPES == {m.key for m in registry.all_modules() if m.kernel == "unit"}


def test_shared_year_fraction_and_status_helpers():
    from datetime import date

    from avm.contracts import ValidationFlag
    from avm.contracts.enums import FAILED_STATUSES, LoanStatus, Severity
    from avm.contracts.flags import loan_status
    from avm.contracts.periods import years_between

    assert years_between(date(2020, 1, 1), date(2021, 1, 1)) == 366 / 365.25
    assert FAILED_STATUSES == {LoanStatus.NEEDS_MAPPING, LoanStatus.FAILED_INPUT, LoanStatus.FAILED_ENGINE}
    warn = ValidationFlag(rule_code="V-EN-01", severity=Severity.WARN, message="w")
    fail = ValidationFlag(rule_code="V-EN-01", severity=Severity.FAIL, message="f")
    assert loan_status([]) is LoanStatus.OK
    assert loan_status([warn]) is LoanStatus.OK_WITH_WARNINGS
    assert loan_status([warn, fail]) is LoanStatus.FAILED_ENGINE
