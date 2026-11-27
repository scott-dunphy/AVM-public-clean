"""Regression tests for the engine / calibration review fixes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from avm.calibration import AppraisalRecoveryTerms, calibrate_recoveries
from avm.calibration import recovery as R
from avm.calibration._stats import wls
from avm.contracts import EngineInput, LineCode, OpexLine
from avm.contracts.periods import period_length_months
from avm.engine import opex
from avm.engine import run as run_mod
from avm.engine import sensitivity
from avm.engine.types import registry
from tests.recovery.truth import Tenant, TruthSpec, generate
from tests.types.conftest import annual_grid
from tests.types.test_multifamily import mf_input

GOLDEN = Path(__file__).resolve().parents[1] / "golden"


# ---------------------------------------------------------------- _stats.wls covariance


def test_wls_standard_errors_invariant_to_weight_scale():
    xs = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    ys = [2.1, 3.9, 6.2, 7.8, 10.1, 12.2]
    rows = [[x, 1.0] for x in xs]
    base = wls(rows, ys)
    for c in (4.0, 1.0 / 3.0):
        f = wls(rows, ys, [c] * len(xs))
        assert f.coef == pytest.approx(base.coef, rel=1e-12)
        assert f.se(0) == pytest.approx(base.se(0), rel=1e-9)
        assert f.se(1) == pytest.approx(base.se(1), rel=1e-9)


def test_wls_cov_is_sum_wr2_over_dof_times_inverse():
    # textbook WLS: cov = sum(w r^2)/(n-p) * (X'WX)^-1 ; one regressor, no intercept
    xs, ys, w = [1.0, 2.0, 3.0, 4.0], [1.1, 1.9, 3.2, 3.9], [1.0, 4.0, 4.0, 1.0]
    f = wls([[x] for x in xs], ys, w)
    xtx = sum(wi * x * x for wi, x in zip(w, xs))
    s2 = sum(wi * r * r for wi, r in zip(w, f.residuals)) / (len(xs) - 1)
    assert f.cov[0][0] == pytest.approx(s2 / xtx, rel=1e-12)


# ---------------------------------------------------------------- appraisal-stop annualisation


def test_appraisal_stop_fallback_annualises_with_calendar_months():
    tr = generate(TruthSpec([Tenant("A", 90_000, "base_year", date(2015, 1, 1), date(2035, 12, 31), stop=8.0)],
                            growth=0.0, quarter_noise=0.002, seed=15))  # fmt: skip
    terms = AppraisalRecoveryTerms(stated_stop_psf=8.1, locators={"stated_stop_psf": "page 52"})
    r = calibrate_recoveries("L1", tr.rows, nra_sf=tr.spec.nra, rent_roll=tr.rent_roll,
                             appraisal_terms=terms, structure_hint="base_year")  # fmt: skip
    assert r.stop_status == R.STOP_APPRAISAL
    t = r.t12
    ann = 12.0 / period_length_months(t.start, t.end)
    x12 = t.recoverable_opex_grossed / tr.spec.nra * ann
    y12 = t.recoveries_pass_through / (t.occupancy * tr.spec.nra) * ann
    assert x12 > 8.1
    assert r.b == pytest.approx(min(1.10, max(0.0, y12 / (x12 - 8.1))), rel=1e-12)


# ---------------------------------------------------------------- multifamily RUBS vs engine utilities opex


def test_multifamily_rubs_matches_engine_utilities_projection_when_base_occupancy_zero():
    util = OpexLine(code=LineCode.UTILITIES, label="Utilities", base_amount=100_000.0, statement_amount=100_000.0,
                    growth_key="opex", variable_share=0.5)  # fmt: skip
    inp = mf_input(occ_star=0.80, eff_util=0.8, opex=(util,))  # occ_t ramps away from occ0
    inp = inp.model_copy(update={"base_period": inp.base_period.model_copy(update={"occupancy": 0.0})})
    m = registry.get("multifamily")
    grid = annual_grid()
    rs = m.build_revenue(inp, grid)
    occ = rs.occupancy
    proj = opex.project(inp, grid, occ)["utilities"]
    rubs = rs.other_income_lines["utility_reimbursement"]
    for t in range(grid.k):
        assert rubs[t] == pytest.approx(proj[t] * occ[t] * 0.8, rel=1e-12)


# ---------------------------------------------------------------- tornado: failing stressed case


def _office() -> EngineInput:
    return EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())


def test_tornado_failing_case_is_blank_row_not_a_crash(monkeypatch):
    from avm.engine.run import no_deps
    from avm.engine.stubs import LeasedStubModule

    inp = _office()
    deps = no_deps(LeasedStubModule())
    base = run_mod.value_loan(inp, deps)
    real = run_mod.value_loan
    bad = sensitivity.market_rent(inp, 0.90)

    def flaky(i, d=None, *, sensitivities=True, extend=None):
        if i == bad:
            raise ValueError("no valuation approach survives reconciliation (FAILED_ENGINE)")
        return real(i, d, sensitivities=sensitivities, extend=extend)

    monkeypatch.setattr(run_mod, "value_loan", flaky)
    rows = sensitivity.tornado(inp, base, deps)
    assert [(r.driver, r.case) for r in rows] == [(d, c) for d, c, _ in sensitivity.TORNADO_CASES]
    failed = rows[0]
    assert (failed.driver, failed.case) == ("market_rent", "-10%")
    assert (failed.value_dcf, failed.value, failed.delta_dcf, failed.delta_value) == (None, None, None, None)
    # every other row is bit-identical to the unpatched run
    assert rows[1:] == base.sensitivities.tornado[1:]
