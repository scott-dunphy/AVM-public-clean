"""B.5 forward recoveries."""

from __future__ import annotations

import pytest

from avm.engine import cashflow, recoveries, revenue_leased
from avm.engine.grid import build_grid


def _cf(inp):
    grid = build_grid(inp.settings, inp.analysis_start)
    return cashflow.build(inp, grid, revenue_leased.build(inp, grid)).lines


POOL = 100_000.0


def _beyond(h):
    return (h.cohort("office|BEYOND", 10_000.0, 250_000.0, 200.0, bucket="BEYOND"),)


def test_net_constant_efficiency(h):
    inp = h.make_input(
        cohorts=_beyond(h), structure="net", efficiency=0.9, opex_lines=(h.opex_line("real_estate_taxes", POOL, recoverable=True, growth_key="tax"),)
    )
    lines = _cf(inp)
    for t in range(11):
        assert lines["recoveries"][t] == pytest.approx(POOL * 1.02**t * 0.9, rel=1e-12)
        assert lines["recoverable_opex"][t] == pytest.approx(POOL * 1.02**t, rel=1e-12)


def test_market_efficiency_on_rolled_space(h):
    # lease expires month 12; downtime 0 and p = 1 so the space is re-let immediately for 60 months
    a = h.assumptions(unit_types={"office": h.uta(downtime_months=0.0, renewal_probability=1.0)})
    inp = h.make_input(
        cohorts=(h.cohort("office|1", 10_000.0, 250_000.0, 12.0),),
        a=a,
        structure="net",
        efficiency=0.9,
        eff_market=0.5,
        opex_lines=(h.opex_line("repairs_maintenance", POOL, recoverable=True),),
    )
    lines = _cf(inp)
    assert lines["recoveries"][0] == pytest.approx(POOL * 0.9)
    assert lines["occ_rolled"][1] == pytest.approx(1.0)
    assert lines["recoveries"][1] == pytest.approx(POOL * 1.03 * 0.5)


def test_base_year_stop_resets_on_rollover(h):
    # base_year, eff 0.4: Stop_0 = 100,000 * 0.6 = 60,000 (statement level)
    a = h.assumptions(unit_types={"office": h.uta(downtime_months=0.0, renewal_probability=1.0)})
    inp = h.make_input(
        cohorts=(h.cohort("office|1", 10_000.0, 250_000.0, 12.0),),
        a=a,
        structure="base_year",
        efficiency=0.4,
        opex_lines=(h.opex_line("repairs_maintenance", POOL * 1.03, recoverable=True, statement_amount=POOL),),
    )
    lines = _cf(inp)
    pool = lines["recoverable_opex"]
    assert lines["recoveries"][0] == pytest.approx(POOL * 1.03 - 60_000.0)
    # rolled space commences month 12 (period 2): its base year is period 2, so it recovers 0 there
    assert lines["recoveries"][1] == pytest.approx(0.0, abs=1e-9)
    assert lines["recoveries"][2] == pytest.approx(pool[2] - pool[1])
    assert lines["recoveries"][3] == pytest.approx(pool[3] - pool[1])
    assert lines["recoveries"][3] > lines["recoveries"][2] > 0


def test_gross_zero(h):
    for structure in ("gross", "none"):
        inp = h.make_input(structure=structure, efficiency=0.9, opex_lines=(h.opex_line("insurance", POOL, recoverable=True),))
        assert all(x == 0.0 for x in _cf(inp)["recoveries"])


def test_fee_not_in_recoverable_pool(h):
    def run(fee_pct):
        inp = h.make_input(
            cohorts=_beyond(h),
            structure="net",
            efficiency=1.0,
            opex_lines=(
                h.opex_line("insurance", POOL, recoverable=True),
                h.opex_line("management_fee", 10_000.0, pct_of_egi=fee_pct),
            ),
        )
        return inp, _cf(inp)

    inp, lines = run(0.03)
    assert recoveries.rec_opex_base(inp) == POOL
    assert lines["recoverable_opex"][0] == pytest.approx(POOL)
    assert "opex.management_fee" not in lines
    _, lines2 = run(0.10)
    assert lines2["recoveries"] == lines["recoveries"]
    assert lines2["management_fee"][0] > lines["management_fee"][0]


def test_power_excluded_from_pool_under_pass_through(h):
    inp = h.make_input(
        structure="net",
        efficiency=1.0,
        opex_lines=(h.opex_line("insurance", POOL, recoverable=True), h.opex_line("power", 50_000.0, recoverable=True)),
    )
    inp = inp.model_copy(update={"recovery": inp.recovery.model_copy(update={"power_pass_through": True, "eff_power": 1.05})})
    assert recoveries.rec_opex_base(inp) == POOL
    assert recoveries.power_in_place(inp) == pytest.approx(52_500.0)


def test_rubs_in_other_income(h):
    inp = h.make_input(
        cohorts=_beyond(h),
        structure="other_income",
        opex_lines=(h.opex_line("utilities", 90_000.0, growth_key="utilities"),),
        other_income_lines=(),
    )
    inp = inp.model_copy(update={"recovery": inp.recovery.model_copy(update={"eff_util": 0.5})})
    lines = _cf(inp)
    assert lines["other_income.utility_reimbursement"][0] == pytest.approx(90_000.0 * 1.0 * 0.5)
    assert all(x == 0.0 for x in lines["recoveries"])


def test_module_rubs_supersedes_engine_and_input_line(h):
    from avm.contracts import IncomeLine

    inp = h.make_input(
        cohorts=_beyond(h),
        structure="other_income",
        opex_lines=(h.opex_line("utilities", 90_000.0, growth_key="utilities"),),
        other_income_lines=(IncomeLine(code="utility_reimbursement", label="RUBS", base_amount=1.0, statement_amount=1.0),),
    )
    inp = inp.model_copy(update={"recovery": inp.recovery.model_copy(update={"eff_util": 0.5})})
    grid = build_grid(inp.settings, inp.analysis_start)
    rev = revenue_leased.build(inp, grid)
    rev = rev.model_copy(update={"other_income_lines": {"utility_reimbursement": tuple([7.0] * grid.k)}})
    lines = cashflow.build(inp, grid, rev).lines
    assert lines["other_income.utility_reimbursement"] == [7.0] * grid.k
