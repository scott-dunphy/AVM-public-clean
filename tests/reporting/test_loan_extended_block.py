"""P5: the fully extended scenario shows on the Loan tab as a values block (engine rows, no formulas; plan P5).
Non-recalc: the workbook is written and read back with openpyxl, so no LibreOffice is needed."""

from __future__ import annotations

from datetime import date

import openpyxl

from avm.contracts.loan import ExtensionOption
from avm.engine.run import value_loan
from avm.reporting import workbook
from tests.reporting.parity import with_debt
from tests.reporting.test_workbook_parity import CASES, _loan_at, _s


def test_extended_scenario_block_is_written_as_values_on_the_loan_tab(tmp_path, monkeypatch):
    from avm.contracts.enums import AmortType
    from tests.engine.loan.helpers import S

    terms = _loan_at(date(2026, 10, 15), amort_type=S(AmortType.INTEREST_ONLY, "enum"),
                     maturity_date=_s(date(2028, 1, 1)),
                     extensions=(ExtensionOption(seq=1, months=24, fee_pct=0.0025),))
    res = value_loan(CASES["golden-office_001"](tmp_path, monkeypatch))
    res = with_debt(res, terms)
    assert res.debt is not None and res.debt.extended_schedule is not None
    out = tmp_path / "ext.xlsx"
    workbook.write(res, out, cached_values=False)
    ws = openpyxl.load_workbook(out)["Loan"]
    cells = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
    assert any(v.startswith("Fully extended scenario") for v in cells)
    assert "Fee" in cells
