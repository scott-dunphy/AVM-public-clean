"""Recovery / base-stop calibration against synthetic truth (tests/recovery/truth.py).

Tolerances (stated once, used below):
* NNN efficiency: |e - e_true| <= 0.01 (1 point) at 1% recovery noise, 2% expense noise.
* Stop: |S_eff - S_true| / S_true <= 2% and within 3 standard errors.
* Pass-through share b: |b - b_true| <= 0.03.
* Round-trip projection: each forward year within 2% of the tenant-level truth.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from avm.calibration import (
    AppraisalRecoveryTerms,
    RecoveryCalibrationRecord,
    calibrate_recoveries,
    project_recoveries,
)
from avm.calibration import recovery as R
from avm.contracts import LineCode, RecoveryCalibration, Severity, ValidationFlag
from tests.recovery.truth import (
    Tenant,
    TruthSpec,
    add_annuals,
    drop_quarter,
    forward_expense,
    generate,
    negate_recovery,
    truth_projection,
)

E_TOL = 0.01
S_TOL_REL = 0.02
B_TOL = 0.03
PROJ_TOL = 0.02
FWD = list(range(2025, 2035))


def T(*a, **k):
    return Tenant(*a, **k)


def _cal(tr, **kw):
    kw.setdefault("rent_roll", tr.rent_roll)
    return calibrate_recoveries("L1", tr.rows if "rows" not in kw else kw.pop("rows"), nra_sf=tr.spec.nra, **kw)


@pytest.fixture(scope="module")
def nnn():
    return generate(
        TruthSpec(
            [T("A", 50_000, "nnn", date(2015, 1, 1), date(2035, 12, 31)), T("B", 40_000, "nnn", date(2016, 1, 1), date(2034, 12, 31))],
            quarter_noise=0.02,
            recovery_noise=0.01,
            seed=11,
        )
    )


@pytest.fixture(scope="module")
def single():
    return generate(TruthSpec([T("A", 90_000, "base_year", date(2018, 1, 1), date(2035, 12, 31))], quarter_noise=0.03, recovery_noise=0.005, seed=12))


@pytest.fixture(scope="module")
def mixed():
    return generate(
        TruthSpec(
            [
                T("A", 30_000, "base_year", date(2015, 1, 1), date(2020, 12, 31)),
                T("B", 30_000, "base_year", date(2017, 1, 1), date(2022, 6, 30)),
                T("C", 30_000, "base_year", date(2018, 1, 1), date(2030, 12, 31)),
            ],
            quarter_noise=0.03,
            recovery_noise=0.005,
            seed=13,
        )
    )


# ---------------------------------------------------------------- structures


def test_nnn_truth(nnn):
    r = _cal(nnn)
    assert r.method == R.METHOD_NET and r.structure == "net"
    assert abs(r.efficiency - nnn.e_true) <= E_TOL
    assert abs(r.b - 1.0) <= B_TOL
    assert r.stop_status == R.STOP_ABSENT and r.s_eff is None
    assert not r.drift_flag and not r.cap_flag


def test_single_base_year_cohort(single):
    r = _cal(single)
    assert r.method == R.METHOD_BASE_YEAR and r.stop_status == R.STOP_IDENTIFIED
    assert abs(r.s_eff / single.s_eff_true - 1) <= S_TOL_REL
    assert abs(r.s_eff - single.s_eff_true) <= 3 * r.s_eff_se
    assert abs(r.b - single.b_true) <= B_TOL
    assert not r.drift_flag and not r.cap_flag
    assert "s_eff" in r.sources


def test_mixed_cohorts_drift_and_reset_projection(mixed):
    r = _cal(mixed)
    assert r.stop_status == R.STOP_IDENTIFIED
    assert abs(r.s_eff / mixed.s_eff_true - 1) <= S_TOL_REL
    assert r.drift_flag and R.W_STOP_DRIFT in r.warning_codes()
    assert not r.cap_flag
    assert [s.attribution for s in r.segments[1:]] == ["reset", "reset"]
    # stops reset forward: the blended stop steps up at the 2030 rollover of tenant C
    xm = forward_expense(mixed, FWD)
    p = project_recoveries(r, years=FWD, expense_psf=xm, rent_roll=mixed.rent_roll, as_of=date(2024, 12, 31))
    held = project_recoveries(r, years=FWD, expense_psf=xm, rent_roll=mixed.rent_roll, as_of=date(2024, 12, 31), hold_stop_constant=True)
    i2031 = FWD.index(2031)
    assert p.blended_stop[i2031] > p.blended_stop[i2031 - 1] + 0.5
    assert p.pass_through[i2031] < 0.8 * held.pass_through[i2031]
    truth = truth_projection(mixed, FWD, xm)
    for got, want in zip(p.pass_through, truth):
        assert abs(got / want - 1) <= PROJ_TOL


def test_gross_no_recovery_is_info_not_error():
    tr = generate(TruthSpec([T("A", 90_000, "gross", date(2015, 1, 1), date(2035, 12, 31))], quarter_noise=0.02, seed=14))
    r = _cal(tr)
    assert r.method == R.METHOD_GROSS and r.structure == "gross"
    assert r.efficiency == 0.0
    codes = {w.code: w.severity for w in r.warnings}
    assert codes.get(R.W_NO_RECOVERY) == "info"
    assert not [w for w in r.warnings if w.severity in ("warn", "fail")]
    p = project_recoveries(r, years=FWD, expense_psf=forward_expense(tr, FWD))
    assert sum(p.total) == 0.0


def test_flat_expenses_fall_back_to_appraisal_stop():
    tr = generate(TruthSpec([T("A", 90_000, "base_year", date(2015, 1, 1), date(2035, 12, 31), stop=8.0)], growth=0.0, quarter_noise=0.002, seed=15))
    terms = AppraisalRecoveryTerms(stated_stop_psf=8.1, locators={"stated_stop_psf": "page 52"})
    r = _cal(tr, appraisal_terms=terms, structure_hint="base_year")
    assert r.x_cv < 0.03
    assert r.stop_status == R.STOP_APPRAISAL and r.stop_source == "appraisal"
    assert r.s_eff == 8.1 and r.method == R.METHOD_BASE_YEAR_APPRAISAL
    w = [w for w in r.warnings if w.code == R.W_STOP_FROM_APPRAISAL]
    assert w and w[0].d_rule_code == "V-IN-24"
    assert "page 52" in r.sources["s_eff"]
    # no appraisal stop: say so, do not invent one
    r2 = _cal(tr, structure_hint="base_year")
    assert r2.stop_status == R.STOP_UNIDENTIFIED and r2.s_eff is None
    assert R.W_STOP_UNIDENTIFIED in r2.warning_codes()


def test_occupancy_changes_and_gross_up():
    occ_path = lambda i: 0.95 if i < 8 else (0.80 if i < 16 else 0.70)  # noqa: E731
    spec = TruthSpec(
        [T("A", 50_000, "nnn", date(2015, 1, 1), date(2035, 12, 31), share=0.95), T("B", 45_000, "nnn", date(2015, 1, 1), date(2035, 12, 31), share=0.95)],
        occupancy=occ_path,
        variable_share=0.6,
        gross_up_to=0.95,
        quarter_noise=0.01,
        recovery_noise=0.005,
        seed=16,
    )
    tr = generate(spec)
    terms = AppraisalRecoveryTerms(gross_up_occupancy=0.95, variable_share=0.6)
    r = _cal(tr, appraisal_terms=terms)
    assert abs(r.efficiency - 0.95) <= E_TOL
    assert r.stop_status == R.STOP_ABSENT
    low = [o for o in r.periods_used if o.occupancy < 0.95]
    assert low and all(o.recoverable_opex_grossed > o.recoverable_opex for o in low)
    # ignoring the convention biases e upward (recoveries are billed on the grossed pool)
    r_naive = _cal(tr)
    assert r_naive.efficiency - 0.95 > 0.03
    # projection tracks occupancy proportionally
    xm = forward_expense(tr, FWD)
    p_hi = project_recoveries(r, years=FWD, expense_psf=xm, occupancy={y: 0.90 for y in FWD})
    p_lo = project_recoveries(r, years=FWD, expense_psf=xm, occupancy={y: 0.60 for y in FWD})
    assert all(abs(lo / hi - 0.60 / 0.90) < 1e-12 for lo, hi in zip(p_lo.pass_through, p_hi.pass_through))


@pytest.mark.parametrize("mode", ["separate", "embedded"])
def test_mgmt_fee_excluded_admin_fee_separated(mode):
    tr = generate(
        TruthSpec(
            [T("A", 90_000, "base_year", date(2018, 1, 1), date(2035, 12, 31))],
            admin_fee_rate=0.15,
            admin_fee_mode=mode,
            quarter_noise=0.03,
            recovery_noise=0.005,
            seed=17,
        )
    )
    terms = AppraisalRecoveryTerms(admin_fee_rate=0.15, admin_fee_in_recoveries=True)
    r = _cal(tr, appraisal_terms=terms)
    for o in r.periods_used:
        rows = [x for x in tr.rows if x.period_start == o.start]
        reported = sum(x.amount for x in rows if x.line_code in (LineCode.EXPENSE_REIMBURSEMENT, LineCode.ADMIN_FEE_REIMBURSEMENT))
        pool = sum(x.amount for x in rows if x.section.value == "opex" and x.recoverable)
        mgmt = sum(x.amount for x in rows if x.line_code is LineCode.MANAGEMENT_FEE)
        assert o.recoveries_reported == pytest.approx(reported, rel=1e-12)
        assert o.recoveries_pass_through + o.admin_fee == pytest.approx(reported, rel=1e-12)
        assert o.admin_fee == pytest.approx(o.recoveries_pass_through * 0.15, rel=1e-9)
        assert o.recoverable_opex == pytest.approx(pool, rel=1e-12)
        assert o.management_fee == pytest.approx(mgmt) and not o.management_fee_in_pool
    assert abs(r.s_eff / tr.s_eff_true - 1) <= S_TOL_REL
    assert abs(r.b - 1.0) <= B_TOL  # fee not absorbed into b
    assert R.W_ADMIN_FEE in r.warning_codes()
    # if the fee were left in, b would carry it (no double counting check)
    r_bad = _cal(tr)
    if mode == "embedded":
        assert r_bad.b == pytest.approx(r.b * 1.15, rel=0.01)
    # projected admin fee + pass-through == total
    xm = forward_expense(tr, FWD)
    p = project_recoveries(r, years=FWD, expense_psf=xm, rent_roll=tr.rent_roll, as_of=date(2024, 12, 31))
    for pt, fee, tot in zip(p.pass_through, p.admin_fee, p.total):
        assert pt + fee == pytest.approx(tot) and fee == pytest.approx(0.15 * pt)


def test_mgmt_fee_never_in_pool_even_when_appraisal_says_recoverable(nnn):
    """PLAN B.5 / H.3: the engine's RecOpex has no management fee, so the calibration fits without it.

    The appraisal's statement is kept as an info note (REC-MGMT-FEE-RECOVERABLE); the pool and the fit
    are the same as without it.  (Before the round-2 fix the fee went into the pool and the stop
    moved 9.908 -> 10.583 $/SF while the engine never added the fee: in place -37%.)
    """
    r = _cal(nnn, appraisal_terms=AppraisalRecoveryTerms(mgmt_fee_recoverable=True))
    plain = _cal(nnn)
    o = r.periods_used[0]
    assert not o.management_fee_in_pool and o.recoverable_opex == pytest.approx(plain.periods_used[0].recoverable_opex)
    assert r.efficiency == pytest.approx(plain.efficiency) and r.b == pytest.approx(plain.b)
    assert R.W_MGMT_FEE in r.warning_codes()


@pytest.mark.parametrize("kind,stop", [("nnn", None), ("base_year", 7.0)])
def test_cap_binding_flagged_no_silent_stop(kind, stop):
    tr = generate(
        TruthSpec(
            [T("A", 90_000, kind, date(2015, 1, 1), date(2035, 12, 31), stop=stop, cap=0.05)],
            growth_by_year={2021: 0.15, 2022: 0.12},
            quarter_noise=0.01,
            recovery_noise=0.005,
            seed=18,
        )
    )
    r = _cal(tr)
    assert r.cap_flag and R.W_CAP in r.warning_codes()
    assert r.method == R.METHOD_EFF_CAP
    assert r.s_eff is None and r.stop_status == R.STOP_UNIDENTIFIED
    assert not r.drift_flag  # cap truth must not raise drift
    assert r.cap_evidence


def test_drift_without_lease_starts_is_ambiguous(mixed):
    r = _cal(mixed, rent_roll=None)
    assert r.cap_or_drift_ambiguous and R.W_CAP_OR_DRIFT in r.warning_codes()
    assert not r.cap_flag


def test_calendar_recovery_year_vs_fiscal_year():
    tr = generate(TruthSpec([T("A", 90_000, "base_year", date(2018, 1, 1), date(2035, 12, 31))], quarter_noise=0.03, seed=19, start=date(2018, 7, 1), n_quarters=26))
    rows = add_annuals(tr, fye=6)
    r = _cal(tr, rows=rows, fiscal_year_end_month=6, appraisal_terms=AppraisalRecoveryTerms(recovery_year_basis="calendar"))
    assert r.recovery_year_basis == "calendar"
    for y in r.recovery_years:
        if not y.complete:
            continue
        cal_q = [q for q in tr.quarters if q["start"].year == y.label]
        assert len(cal_q) == 4
        assert y.recoveries_pass_through == pytest.approx(sum(q["rec"] for q in cal_q), rel=1e-12)
        assert (y.start, y.end) == (date(y.label, 1, 1), date(y.label, 12, 31))
    # fiscal annuals tie and are not double counted
    assert all(e.code == "REC-REDUNDANT" for e in r.periods_excluded)
    assert all(o.kind == "quarter" for o in r.periods_used)
    assert abs(r.s_eff / tr.s_eff_true - 1) <= S_TOL_REL
    # fiscal basis gives fiscal windows
    rf = _cal(tr, rows=rows, fiscal_year_end_month=6, appraisal_terms=AppraisalRecoveryTerms(recovery_year_basis="fiscal"))
    assert all((y.start.month, y.end.month) == (7, 6) for y in rf.recovery_years)
    # annual-only fiscal statements cannot be realigned to calendar recovery years
    annual_only = [x for x in rows if (x.period_end - x.period_start).days > 300]
    ra = _cal(tr, rows=annual_only, fiscal_year_end_month=6)
    assert R.W_YEAR_MISALIGNED in ra.warning_codes()
    assert ra.recovery_years == ()


def test_missing_quarter_non_tying_annual_negative_recovery(single):
    rows = add_annuals(single, fye=12, perturb={2021: 1.03})
    rows = drop_quarter(rows, date(2020, 4, 1))
    rows = negate_recovery(rows, date(2023, 7, 1))
    r = _cal(single, rows=rows)
    reasons = {(e.start, e.code): e.reason for e in r.periods_excluded}
    assert (date(2020, 4, 1), R.W_MISSING_QUARTER) in reasons
    assert (date(2021, 1, 1), R.W_ANNUAL_NOT_TIED) in reasons
    assert "does not tie" in reasons[(date(2021, 1, 1), R.W_ANNUAL_NOT_TIED)]
    assert any(e.start == date(2023, 7, 1) and "negative recovery" in e.reason for e in r.periods_excluded)
    # 2020 annual covers a missing quarter: excluded as overlapping, not used to fill
    assert any(e.start == date(2020, 1, 1) for e in r.periods_excluded)
    assert not any(o.start == date(2020, 4, 1) for o in r.periods_used)
    assert all(o.kind == "quarter" for o in r.periods_used)
    flags = r.to_validation_flags()
    assert {"V-IN-21", "V-IN-20"} <= {f.rule_code for f in flags}
    # a result is still produced and accurate
    assert r.stop_status == R.STOP_IDENTIFIED
    assert abs(r.s_eff / single.s_eff_true - 1) <= S_TOL_REL
    # 2020 has a missing quarter: not a complete recovery year
    assert not [y for y in r.recovery_years if y.label == 2020 and y.complete]


def test_appraisal_cross_check(single, nnn):
    r = _cal(single)
    x_app = 12.0
    pool = x_app * single.spec.nra
    occ = 0.90
    truth_rec = single.b_true * (x_app - r.s_eff) * single.spec.nra * occ
    close = AppraisalRecoveryTerms(year1_recoveries=truth_rec * 1.02, year1_recoverable_opex=pool, year1_occupancy=occ, stated_stop_psf=r.s_eff * 1.05)
    rc = _cal(single, appraisal_terms=close)
    a = rc.appraisal
    assert a.e_appraisal == pytest.approx(truth_rec * 1.02 / (pool * occ))
    assert a.e_variance is not None and a.e_within_tolerance
    assert a.stop_variance_rel == pytest.approx(rc.s_eff / (r.s_eff * 1.05) - 1)
    assert a.stop_within_tolerance and R.W_APPRAISAL_VARIANCE not in rc.warning_codes()
    assert rc.s_eff == r.s_eff and rc.stop_source == "history"  # history stays primary
    far = AppraisalRecoveryTerms(year1_recoveries=truth_rec * 2.5, year1_recoverable_opex=pool, year1_occupancy=occ, stated_stop_psf=r.s_eff * 0.6)
    rf = _cal(single, appraisal_terms=far)
    assert not rf.appraisal.e_within_tolerance and not rf.appraisal.stop_within_tolerance
    assert R.W_APPRAISAL_VARIANCE in rf.warning_codes()
    assert rf.s_eff == r.s_eff
    # tolerance from config
    loose = R.RecoveryCalibrationConfig.from_mapping({"appraisal_eff_tolerance_rel": 5.0, "appraisal_stop_tolerance_rel": 5.0})
    assert R.W_APPRAISAL_VARIANCE not in _cal(single, appraisal_terms=far, config=loose).warning_codes()
    # NNN: e compared directly
    rn = _cal(nnn, appraisal_terms=AppraisalRecoveryTerms(year1_recoveries=0.8 * 1e6 * 0.9, year1_recoverable_opex=1e6, year1_occupancy=0.9))
    assert rn.appraisal.e_variance_rel == pytest.approx(rn.efficiency / 0.8 - 1)
    assert rn.appraisal.e_variance == pytest.approx(rn.efficiency - 0.8)
    assert R.W_APPRAISAL_VARIANCE in rn.warning_codes()


@pytest.mark.parametrize("name", ["nnn", "single", "mixed"])
def test_round_trip_projection(name, request):
    tr = request.getfixturevalue(name)
    r = _cal(tr)
    xm = forward_expense(tr, FWD)
    p = project_recoveries(r, years=FWD, expense_psf=xm, rent_roll=tr.rent_roll, as_of=date(2024, 12, 31))
    truth = truth_projection(tr, FWD, xm)
    for got, want in zip(p.pass_through, truth):
        assert abs(got / want - 1) <= PROJ_TOL


def test_estimate_trueup_billing_is_a_limit():
    """Estimates billed on last year's actuals with a Q2 true-up: quarterly
    recoveries lag expenses.  Measured limit: about half the runs identify a
    stop, errors reach ~10%, but the SE widens with them (truth within 2.5 SE)."""
    import random

    rng = random.Random(1)
    ident = 0
    for _ in range(20):
        seed = rng.randrange(1 << 30)
        spec = TruthSpec([T("A", 90_000, "base_year", date(2016, 1, 1), date(2035, 12, 31), stop=rng.uniform(6.5, 9.5))], quarter_noise=0.03, recovery_noise=0.005, seed=seed, billing="estimate_trueup")
        tr = generate(spec)
        r = _cal(tr, structure_hint="base_year")
        if r.stop_status == R.STOP_IDENTIFIED:
            ident += 1
            assert abs(r.s_eff - tr.s_eff_true) <= 2.5 * r.s_eff_se
    assert ident < 20  # not uniformly identified: the lag inflates residuals


def test_net_leases_rolling_in_history_stay_net():
    tr = generate(
        TruthSpec(
            [
                T("A", 30_000, "nnn", date(2014, 1, 1), date(2020, 12, 31), share=0.95),
                T("B", 30_000, "nnn", date(2016, 1, 1), date(2022, 6, 30), share=0.95),
                T("C", 30_000, "nnn", date(2017, 1, 1), date(2035, 12, 31), share=0.95),
            ],
            quarter_noise=0.03,
            recovery_noise=0.02,
            seed=21,
        )
    )
    r = _cal(tr)
    assert r.method == R.METHOD_NET and r.stop_status == R.STOP_ABSENT
    assert not r.drift_flag and not r.cap_flag
    assert abs(r.efficiency - 0.95) <= 0.02


def test_short_history_base_year_in_fit_is_warned():
    """12 quarters with two rollovers: the latest segment is a new lease's base
    year, so the kinked periods must stay in; the record says so."""
    tr = generate(
        TruthSpec(
            [
                T("A", 30_000, "base_year", date(2014, 1, 1), date(2019, 12, 31)),
                T("B", 30_000, "base_year", date(2016, 1, 1), date(2020, 12, 31)),
                T("C", 30_000, "base_year", date(2017, 1, 1), date(2035, 12, 31)),
            ],
            n_quarters=12,
            quarter_noise=0.03,
            recovery_noise=0.005,
            seed=22,
        )
    )
    r = _cal(tr)
    assert R.W_KINK in r.warning_codes()
    assert r.drift_flag


def test_record_serialises_and_maps_to_contracts(mixed):
    r = _cal(mixed, appraisal_terms=AppraisalRecoveryTerms(year1_recoveries=1e5, year1_recoverable_opex=1e6, year1_occupancy=0.9))
    s = r.to_json()
    back = RecoveryCalibrationRecord.from_dict(json.loads(s))
    assert back == r
    assert back.to_json() == s
    c = r.to_contract()
    assert isinstance(c, RecoveryCalibration) and c.structure.value == "base_year"
    assert c.efficiency == pytest.approx(r.efficiency)
    for f in r.to_validation_flags():
        assert isinstance(f, ValidationFlag) and f.severity in (Severity.WARN, Severity.INFO, Severity.FAIL)
    assert set(r.sources) >= {"efficiency", "s_eff", "recoverable_pool"}
    for w in r.warnings:
        assert w.code in R.WARNING_CODES or w.code == "REC-REDUNDANT"


def _admin_separate():
    return generate(TruthSpec([T("A", 90_000, "base_year", date(2018, 1, 1), date(2035, 12, 31))], admin_fee_rate=0.15,
                              admin_fee_mode="separate", quarter_noise=0.03, recovery_noise=0.005, seed=17))


def test_admin_fee_is_selected_by_code_never_by_label():
    """2026-11-21: MetIQ codes a separately printed admin fee ``admin_fee_reimbursement``; calibration never reads
    labels.  A combined "CAM and Admin Fee" line (one ``expense_reimbursement`` row) stays pass-through, and a row
    labelled "Admin Fee" but coded ``expense_reimbursement`` is not separated either."""
    tr = _admin_separate()
    coded = _cal(tr)
    assert coded.periods_used and all(o.admin_fee > 0 for o in coded.periods_used)
    assert R.W_ADMIN_FEE in coded.warning_codes()

    combined, misleading = [], []
    by_period: dict[date, list] = {}
    for x in tr.rows:
        by_period.setdefault(x.period_start, []).append(x)
    for rows in by_period.values():
        reimb = [x for x in rows if x.line_code in (LineCode.EXPENSE_REIMBURSEMENT, LineCode.ADMIN_FEE_REIMBURSEMENT)]
        rest = [x for x in rows if x not in reimb]
        total = sum(x.amount for x in reimb)
        one = reimb[0].model_copy(update={"line_code": LineCode.EXPENSE_REIMBURSEMENT, "amount": total})
        combined += rest + [one.model_copy(update={"line_label": "CAM and Admin Fee"})]
        misleading += rest + [x.model_copy(update={"line_code": LineCode.EXPENSE_REIMBURSEMENT,
                                                   "line_label": "Admin Fee" if x.line_code is LineCode.ADMIN_FEE_REIMBURSEMENT
                                                   else x.line_label}) for x in reimb]
    for rows in (combined, misleading):
        r = _cal(tr, rows=rows)
        assert r.periods_used
        for o in r.periods_used:
            assert o.admin_fee == 0.0 and o.recoveries_pass_through == pytest.approx(o.recoveries_reported, rel=1e-12)
        assert R.W_ADMIN_FEE not in r.warning_codes()
        # the reported total is the same either way: nothing is lost, only not split out
        assert sum(o.recoveries_reported for o in r.periods_used) == pytest.approx(
            sum(o.recoveries_reported for o in coded.periods_used), rel=1e-12)


def test_admin_fee_line_is_a_reimbursement_not_other_income():
    """The engine side: an ``admin_fee_reimbursement`` row counts in ``BaseSelection.reimbursements()`` and never in
    other income (``build_income_lines`` skips ``NOT_OTHER_INCOME``)."""
    from avm.contracts import BasePeriodSource, PeriodType, Section
    from avm.ingest.operations import NOT_OTHER_INCOME, BaseSelection, StatementLine

    lines = (StatementLine(LineCode.EXPENSE_REIMBURSEMENT, "CAM Recoveries", Section.REVENUE, 100_000.0, None, None),
             StatementLine(LineCode.ADMIN_FEE_REIMBURSEMENT, "Admin Fee", Section.REVENUE, 15_000.0, None, None),
             StatementLine(LineCode.PARKING, "Parking", Section.REVENUE, 5_000.0, None, None))
    sel = BaseSelection(BasePeriodSource.TRAILING_12, date(2025, 1, 1), date(2025, 12, 31), PeriodType.ACTUAL, lines, 0.95)
    assert sel.reimbursements() == 115_000.0
    assert LineCode.ADMIN_FEE_REIMBURSEMENT in NOT_OTHER_INCOME and LineCode.PARKING not in NOT_OTHER_INCOME
