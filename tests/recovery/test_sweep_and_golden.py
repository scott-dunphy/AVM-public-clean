"""Seeded accuracy sweep (reduced reps) and the golden-loan check."""

from __future__ import annotations

import csv
import json
import math

import pytest
import yaml

from avm.calibration import calibrate_recoveries
from avm.calibration import recovery as R
from avm.contracts import AppraisalExtract, OperationsRow, RentRollRow
from tests.conftest import GOLDEN_DIR, LEASED_GOLDENS, UNIT_GOLDENS
from tests.recovery.sweep import _one, format_table, run_sweep


def _cell(rows, st, nz, n):
    return next(r for r in rows if r["structure"] == st and r["noise"] == nz and r["quarters"] == n)


def test_sweep_error_distribution():
    rows = run_sweep(seed=7, reps=12)
    print("\n" + format_table(rows))
    # low noise, 5 years: tight
    assert _cell(rows, "nnn", 0.005, 20)["median_err"] < 0.005
    assert _cell(rows, "single_stop", 0.005, 20)["median_err"] < 0.01
    assert _cell(rows, "mixed_stagger", 0.005, 20)["median_err"] < 0.01
    # identified single-cohort stops come with honest SEs (truth within 2 SE in >= 75% of runs;
    # ~90% over 40 reps).  Staggered cohorts with <= 12 quarters under-cover because the
    # latest segment is a new lease's base year (REC-BASE-YEAR-IN-FIT); 20 quarters cover.
    for r in rows:
        if r["structure"] == "single_stop" or (r["structure"] == "mixed_stagger" and r["quarters"] == 20):
            if not math.isnan(r["se_coverage_2se"]):
                assert r["se_coverage_2se"] >= 0.75, r
    # accuracy degrades with noise: NNN e error grows from 0.5% to 5% recovery noise
    assert _cell(rows, "nnn", 0.05, 20)["median_err"] > _cell(rows, "nnn", 0.005, 20)["median_err"]
    # fewer periods / more noise -> fewer stops identified, never a confident wrong one
    assert _cell(rows, "single_stop", 0.05, 8)["ident_rate"] <= _cell(rows, "single_stop", 0.005, 20)["ident_rate"]
    for r in rows:
        if not math.isnan(r["p90_err"]):
            assert r["p90_err"] < 0.10


def test_flat_expenses_never_identified():
    rows = run_sweep(seed=3, reps=10, structures=("single_stop",), noises=(0.02,), lengths=(20,), qnoise=0.0, growth=0.0)
    assert rows[0]["ident_rate"] == 0.0


def test_estimate_trueup_billing_not_reported_as_identified():
    import random

    rng = random.Random(1)
    res = [_one("single_stop", 20, 0.005, rng, rng.randrange(1 << 30), billing="estimate_trueup") for _ in range(10)]
    assert all(not r["ident"] or r["err"] < 0.15 for r in res)


# ---------------------------------------------------------------- golden


def _load(loan):
    base = GOLDEN_DIR / loan
    with (base / "operations.csv").open() as f:
        ops = [OperationsRow(**r) for r in csv.DictReader(f)]
    with (base / "rent_roll.csv").open() as f:
        rr = [RentRollRow(**r) for r in csv.DictReader(f)]
    app = AppraisalExtract.model_validate(json.loads((base / "appraisal_extract.json").read_text()))
    py = yaml.safe_load((base / "property.yaml").read_text())
    return ops, rr, app, py


@pytest.mark.parametrize("loan", LEASED_GOLDENS)
def test_golden_leased_loans(loan):
    """Goldens hold one or two annual (Oct-Sep) periods: enough for the efficiency
    ratio, not for a regression.  The calibrator must say so, not fit a stop."""
    ops, rr, app, py = _load(loan)
    r = calibrate_recoveries(loan, ops, nra_sf=py["nra_sf"], structure_hint=py.get("recovery_structure"), fiscal_year_end_month=py.get("fiscal_year_end_month", 12), appraisal=app, rent_roll=rr)
    t = r.t12
    pool = sum(o.amount for o in ops if o.period_start == t.start and o.section.value == "opex" and o.recoverable)
    reimb = sum(o.amount for o in ops if o.period_start == t.start and o.line_code.value == "expense_reimbursement")
    occ = next(o.occupancy_pct for o in ops if o.period_start == t.start)
    assert r.efficiency == pytest.approx(reimb / (pool * occ), rel=1e-12)
    assert r.n_fit_points < R.RecoveryCalibrationConfig().min_fit_points
    assert R.W_INSUFFICIENT in r.warning_codes() and r.s_eff is None
    assert R.W_YEAR_MISALIGNED in r.warning_codes()  # Oct-Sep annuals vs calendar recovery years
    e_app = app.recoveries.value / (app.recoverable_opex.value * (1 - app.vacancy_pct.value))
    assert r.appraisal.e_appraisal == pytest.approx(e_app)
    assert r.appraisal.e_variance == pytest.approx(r.efficiency - e_app)
    assert r.structure == py["recovery_structure"]


def test_golden_office_matches_engine_input():
    ops, rr, app, py = _load("office_001")
    r = calibrate_recoveries("office_001", ops, nra_sf=py["nra_sf"], structure_hint="base_year", fiscal_year_end_month=9, appraisal=app, rent_roll=rr)
    assert r.efficiency == pytest.approx(192_000 / (600_000 * 0.80))
    assert r.appraisal.e_appraisal == pytest.approx(170_000 / (560_000 * 0.85))
    assert R.W_STOP_UNIDENTIFIED in r.warning_codes()
    golden = json.loads((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())["recovery"]
    c = r.to_contract().model_dump(mode="json")
    for k in ("structure", "efficiency", "source", "reimb_hist", "rec_opex_hist", "occ_hist"):
        assert c[k] == pytest.approx(golden[k]) if isinstance(golden[k], float) else c[k] == golden[k]


@pytest.mark.parametrize("loan", UNIT_GOLDENS)
def test_unit_type_goldens_out_of_scope(loan):
    ops, rr, app, py = _load(loan)
    with pytest.raises(ValueError, match="RUBS"):
        calibrate_recoveries(loan, ops, nra_sf=py.get("nra_sf") or 1.0, structure_hint="other_income")
