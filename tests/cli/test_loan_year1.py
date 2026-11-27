"""Year-one debt service is the first twelve months on any grid (review finding 6): one period on an annual grid,
four on a quarterly grid."""

from __future__ import annotations

from datetime import date

import pytest

from avm.cli.loan_stage import debt_columns, grid_for
from avm.contracts import Frequency
from avm.engine.loan.run import debt_result
from tests.engine.loan.helpers import fixed_terms, loan_input


@pytest.mark.parametrize("freq,per_year", [(Frequency.ANNUAL, 1), (Frequency.QUARTERLY, 4)])
def test_debt_service_year1_sums_the_first_twelve_months(freq, per_year):
    as_of = date(2026, 1, 1)
    grid = grid_for(freq, 10, 0, as_of)
    debt, _ = debt_result(loan_input(fixed_terms()), grid)
    assert debt.aligned is not None and len(debt.aligned.periods) >= per_year
    cols = debt_columns(debt, grid, "h")
    expected = sum(p.debt_service for p in debt.aligned.periods[:per_year])
    assert cols["debt_service_year1"] == pytest.approx(expected)
    if per_year == 4:  # the quarterly year is not one quarter
        assert cols["debt_service_year1"] > debt.aligned.periods[0].debt_service * 3.5
