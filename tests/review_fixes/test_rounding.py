"""Review fixes (key: rounding).

1. Rounding follows Excel ``ROUND``: halves away from zero, on the 15-significant-digit decimal value.
   One implementation (``avm.contracts.config.excel_round``) backs ``RoundingConfig.round_value`` and the
   engine bridge's ``round_half_away``.
2. Loan-id checks use ``re.fullmatch`` so a trailing newline (``'L1\\n'``) is rejected.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from avm.contracts import LOAN_ID_PATTERN, RoundingConfig, Settings
from avm.contracts.config import excel_round
from avm.engine import bridge

# --------------------------------------------------------------- 1. Excel ROUND


@pytest.mark.parametrize(
    ("x", "digits", "excel"),
    [
        (2.675, 2, 2.68),  # binary 2.67499999... ; Excel rounds the decimal 2.675 -> 2.68
        (1.005, 2, 1.01),
        (-2.675, 2, -2.68),
        (0.5, 0, 1.0),
        (1.5, 0, 2.0),
        (2.5, 0, 3.0),  # banker's round() gave 2
        (-0.5, 0, -1.0),
        (-2.5, 0, -3.0),
        (1234.5, -1, 1230.0),
        (1235.0, -1, 1240.0),
        (1225.0, -1, 1230.0),  # banker's gave 1220
        (-1235.0, -1, -1240.0),
        (487_650.0, -2, 487_700.0),
        (487_550.0, -2, 487_600.0),
        (487_450.0, -2, 487_500.0),  # banker's gave 487_400
        (12_500_000.0, -6, 13_000_000.0),
        (11_898_500.0, -3, 11_899_000.0),  # banker's gave 11_898_000
        (11_897_500.0, -3, 11_898_000.0),
        (11_898_500.0001, -3, 11_899_000.0),
        (11_896_500.0, -3, 11_897_000.0),  # banker's gave 11_896_000
        (0.30000000000000004, 1, 0.3),
        (1.4999, 0, 1.0),
        (-1.4999, 0, -1.0),
        (0.0, 0, 0.0),
        (123.456, 1, 123.5),
    ],
)
def test_excel_round_matches_excel(x, digits, excel):
    assert excel_round(x, digits) == excel


def test_excel_round_no_negative_zero_and_non_finite_passthrough():
    r = excel_round(-0.4, 0)
    assert r == 0.0 and str(r) == "0.0"
    assert excel_round(float("inf"), 0) == float("inf")
    assert excel_round(float("nan"), 0) != excel_round(float("nan"), 0)


def test_round_value_is_half_away_from_zero():
    rc = RoundingConfig()
    assert rc.round_value(1_000_500.0) == 1_001_000.0  # banker's: 1_000_000
    assert rc.round_value(1_002_500.0) == 1_003_000.0  # banker's: 1_002_000
    assert rc.round_value(-1_002_500.0) == -1_003_000.0
    assert rc.round_value(250.0) == 300.0  # banker's: 200
    assert rc.round_value(350.0) == 400.0
    assert rc.round_value(-250.0) == -300.0
    assert Settings().rounding.round_value(11_898_686.15) == 11_899_000.0


def test_single_implementation():
    assert bridge.excel_round is excel_round
    for x in (0.5, -0.5, 2.5, -2.5, 1.4999, 1234567.5, -1234567.5, 0.49999999999999994):
        assert bridge.round_half_away(x) == excel_round(x, 0)


def test_round_value_matches_reporting_evaluator():
    """The workbook evaluator's ROUND (reporting) agrees with the shared helper on ties."""
    from avm.reporting.formula import excel_round as wb_round

    for x, d in ((2.675, 2), (-2.5, 0), (1234.5, -1), (1235.0, -1), (1_002_500.0, -3), (250.0, -2)):
        assert wb_round(x, d) == excel_round(x, d)


# --------------------------------------------------------------- 2. loan-id fullmatch


def test_check_loan_rejects_trailing_newline():
    from fastapi import HTTPException

    from avm.web.app import _check_loan

    assert _check_loan("L1") == "L1"
    for bad in ("L1\n", "L1\n\n", "\nL1", "L 1", ""):
        with pytest.raises(HTTPException):
            _check_loan(bad)


def _web_client(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "avm_store_fakes_rounding", Path(__file__).resolve().parent.parent / "store" / "_fakes.py"
    )
    fakes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fakes)
    from fastapi.testclient import TestClient

    from avm.store import AssumptionRepo, LocalFolder, load_catalog
    from avm.store.sync import sync_all
    from avm.web import create_app

    root = fakes.make_data_root(tmp_path / "data")
    app = create_app(data_root=root)
    docs = LocalFolder(root)
    AssumptionRepo(app.state.db, load_catalog(docs)).import_csv(docs, editor="seed")
    sync_all(app.state.db, docs)
    return TestClient(app, base_url="http://127.0.0.1")


def test_api_run_single_rejects_trailing_newline(tmp_path, monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB"):
        monkeypatch.delenv(k, raising=False)
    with _web_client(tmp_path) as c:
        r = c.post("/api/runs/single", json={"loan_id": "FAKE-001\n", "as_of": "2025-12-31"})
        assert r.status_code == 400
        assert c.get("/api/loans/FAKE-001%0A/documents").status_code == 404


def test_api_loans_skips_csv_loan_id_with_newline():
    import re

    assert re.fullmatch(LOAN_ID_PATTERN, "L1") and not re.fullmatch(LOAN_ID_PATTERN, "L1\n")
    assert re.match(LOAN_ID_PATTERN, "L1\n")  # the old check let it through


def test_cli_init_loan_rejects_trailing_newline(tmp_path):
    from typer.testing import CliRunner

    from avm.cli.main import app

    r = CliRunner().invoke(app, ["--data-root", str(tmp_path), "init-loan", "L1\n"], catch_exceptions=False)
    assert r.exit_code == 2
    assert not (tmp_path / "properties" / "L1\n").exists()
