"""``avm loan-terms import``: a filled template is checked and copied into the batch (review finding 1).
Test runner and temp data root only; no network, no model call."""

from __future__ import annotations

import io

import openpyxl
from typer.testing import CliRunner

from avm.cli.loan_stage import TEMPLATE_NAME
from avm.cli.main import app
from avm.ingest import loan_template as lt
from tests.cli.conftest import LABEL, make_root
from tests.cli.test_batch_loans import TERMS

runner = CliRunner()


def _filled(tmp_path):
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    ws = wb["Loans"]
    codes = {str(cell.value): cell.column for cell in ws[1] if cell.value}
    for code, value in {"loan_id": "office_001", **TERMS["office_001"]}.items():
        ws.cell(3, codes[code], value)
    path = tmp_path / "filled.xlsx"
    wb.save(path)
    return path


def test_import_dry_run_checks_the_file_and_copies_nothing(tmp_path):
    root = make_root(tmp_path, loans=("office_001",))
    src = _filled(tmp_path)
    r = runner.invoke(app, ["--data-root", str(root), "loan-terms", "import", LABEL, str(src), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "ok: office_001" in r.output and "dry run" in r.output
    assert not (root / "batches" / LABEL / TEMPLATE_NAME).exists()


def test_import_copies_the_template_into_the_batch(tmp_path):
    root = make_root(tmp_path, loans=("office_001",))
    src = _filled(tmp_path)
    r = runner.invoke(app, ["--data-root", str(root), "loan-terms", "import", LABEL, str(src)])
    assert r.exit_code == 0, r.output
    dest = root / "batches" / LABEL / TEMPLATE_NAME
    assert dest.is_file() and dest.read_bytes() == src.read_bytes()
    assert "imported 1 loan(s)" in r.output
