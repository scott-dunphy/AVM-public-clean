"""The Loan and LoanSchedule tabs are built only for a schedule their formulas mirror (plan 5.1).  Everything else keeps
its workbook: the gate is tested here without LibreOffice; the parity cases prove the built tabs."""

from __future__ import annotations

from datetime import date

import pytest

from avm.contracts import AmortType, DayCount, RateType
from avm.contracts.loan import DebtResult, DebtStatus
from avm.engine.loan.run import debt_result
from avm.ingest.loan_terms import build_loan_input
from avm.reporting import layout, loan_tabs
from avm.cli.loan_stage import grid_for
from avm.contracts import LoanSettings
from avm.contracts.enums import Frequency
from tests.engine.loan.helpers import S, fixed_terms
from tests.integration.pipeline import GOLDENS


def _debt(curve=None, **over):
    t = fixed_terms(**over)
    inp = build_loan_input(t, date(2026, 9, 30), LoanSettings()).model_copy(update={"curve": curve})
    grid = grid_for(Frequency.ANNUAL, 10, 0, date(2026, 9, 30))
    return debt_result(inp, grid)[0]


def test_a_plain_fixed_loan_is_supported():
    assert loan_tabs.supported(_debt(first_payment_date=S(date(2026, 11, 1), "date"),
                                     funding_date=S(date(2026, 10, 1), "date"),
                                     balance_date=S(date(2026, 10, 1), "date"),
                                     original_balance=S(1e6, "usd"), current_balance=S(1e6, "usd"),
                                     maturity_date=S(date(2056, 10, 1), "date")))


BASE = dict(first_payment_date=S(date(2026, 11, 1), "date"), funding_date=S(date(2026, 10, 1), "date"),
            balance_date=S(date(2026, 10, 1), "date"), original_balance=S(1e6, "usd"),
            current_balance=S(1e6, "usd"), maturity_date=S(date(2056, 10, 1), "date"))


@pytest.mark.parametrize("over", [
    {"day_count": S(DayCount.ACTUAL_ACTUAL, "enum")},
    {"amort_type": S(AmortType.FIXED_PRINCIPAL, "enum"), "fixed_principal_amount": S(1000.0, "usd")},
    {"io_months": S(24, "months")},
])
def test_the_structures_the_formulas_mirror_get_tabs(over):
    assert loan_tabs.supported(_debt(**{**BASE, **over}))


def test_a_floater_with_its_curve_gets_tabs_and_one_without_does_not():
    from avm.contracts import RateStep
    from avm.contracts.enums import RateIndex
    from avm.contracts.loan import RateCurve, RatePoint

    spread = _debt(**{**BASE, "rate_steps": (RateStep(effective=date(2029, 1, 1), kind="spread", value=0.01),)})
    assert loan_tabs.supported(spread) is False  # spread steps on a fixed loan are not modelled (V-LN-14)
    curve = RateCurve(curve="sofr", curve_date=date(2026, 10, 1), source="t",
                      points=(RatePoint(date=date(2026, 10, 1), df=1.0), RatePoint(date=date(2027, 10, 1), df=0.96)))
    floating = _debt(**{**BASE, "rate_type": S(RateType.FLOATING, "enum"), "index": S(RateIndex.TERM_SOFR_1M, "enum"),
                        "spread": S(0.02, "rate")}, curve=curve)
    assert loan_tabs.supported(floating) is True
    assert loan_tabs.supported(_debt(**{**BASE, "rate_type": S(RateType.FLOATING, "enum"),
                                        "index": S(RateIndex.TERM_SOFR_1M, "enum"), "spread": S(0.02, "rate")})) is False


def test_no_schedule_no_tabs():
    for d in (None, DebtResult(status=DebtStatus.INCOMPLETE), DebtResult(status=DebtStatus.FAILED)):
        assert loan_tabs.supported(d) is False


def test_the_layout_adds_no_loan_sheet_without_a_supported_schedule(tmp_path):
    from avm.engine.run import value_loan
    from tests.integration import pipeline

    inp = pipeline.build_input(tmp_path, GOLDENS[0])[0]
    book = layout.build(value_loan(inp))
    assert "Loan" not in book.sheets and "LoanSchedule" not in book.sheets
    assert "Loan_Payment" not in book.names
