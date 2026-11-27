"""Recovery basis: the engine's recoveries equal the calibration that produced its inputs.

Promoted from the reviewer scripts ``rev-unreviewed/grossup_stop.py`` and
``mgmt_fee_stop.py``.  The history is a synthetic truth (one tenant, 60%
variable lines grossed up to 95% occupancy by the appraisal convention), run
through the ingest path ``calibrate_history -> apply_history`` into an
``EngineInput``; the engine's recoveries are then compared with

(a) the calibration's own ``project_recoveries`` at the T-12 expense level,
(b) the T-12 actual pass-through recoveries (regression residual: 0.5%),
(c) both after a +10% expense increase (a stop on the wrong basis can match
    in place and still drift on projection),

at 70% and 50% occupancy, for a base-year stop and for a net building.
The tenant's lease runs to 2035, so nothing rolls in the projected year.
"""

from __future__ import annotations

import pytest

from avm.calibration import project_recoveries
from avm.contracts import RecoveryStructure
from avm.engine import recoveries
from avm.engine.grid import build_grid, overlap
from avm.engine.run import value_loan
from avm.ingest.calibration import recovery_efficiency
from tests.recovery.engine_cases import OFFICE, calibrate, engine_input, extract, truth

CASES = [("base_year", 70_000), ("base_year", 50_000), ("nnn", 70_000), ("nnn", 50_000)]
HINT = {"base_year": RecoveryStructure.BASE_YEAR, "nnn": RecoveryStructure.NET}
YEAR = 2026


def _setup(kind: str, area: float, **kw):
    tr = truth(kind, area)
    rec = calibrate(tr, extract(**kw), HINT[kind])
    return tr, rec


def _calibration_projection(tr, rec, scale: float) -> float:
    x = rec.t12.recoverable_opex_grossed / tr.spec.nra * scale
    p = project_recoveries(rec, years=[YEAR], expense_psf={YEAR: x}, occupancy={YEAR: rec.t12.occupancy}, rent_roll=tr.rent_roll)
    return p.pass_through[0]


@pytest.mark.parametrize("kind,area", CASES)
def test_engine_in_place_matches_calibration_and_t12_actual(kind, area):
    tr, rec = _setup(kind, area)
    expected = {"base_year": "base_year_stop", "nnn": "net_efficiency"}[kind]
    assert rec.method == expected
    inp = engine_input(tr, rec)
    occ = rec.t12.occupancy
    eng = recoveries.in_place(inp, occ)
    # (a) the calibration's own projection at the T-12 expense level
    assert eng == pytest.approx(_calibration_projection(tr, rec, 1.0), rel=1e-9)
    # (b) the T-12 actual
    assert eng == pytest.approx(rec.t12.recoveries_pass_through, rel=0.005)


@pytest.mark.parametrize("kind,area", CASES)
def test_engine_tracks_calibration_after_expense_increase(kind, area):
    tr, rec = _setup(kind, area)
    inp = engine_input(tr, rec, scale=1.10)
    eng = recoveries.in_place(inp, rec.t12.occupancy)
    assert eng == pytest.approx(_calibration_projection(tr, rec, 1.10), rel=1e-9)


@pytest.mark.parametrize("kind,area", CASES)
def test_history_cells_reproduce_the_stored_efficiency(kind, area):
    """B.5 ``recovery_efficiency(reimb_hist, rec_opex_hist, occ_hist)`` = the efficiency handed to the engine."""
    tr, rec = _setup(kind, area)
    rc = engine_input(tr, rec).recovery
    assert recovery_efficiency(rc.reimb_hist, rc.rec_opex_hist, rc.occ_hist) == pytest.approx(rc.efficiency, rel=1e-12)


@pytest.mark.parametrize("mgmt", [False, True])
def test_management_fee_flag_does_not_move_the_engine(mgmt):
    """Promoted ``mgmt_fee_stop.py``: actual 172,461; the engine in place must match with either appraisal flag."""
    tr = truth("base_year", 90_000, gross_up=False)
    rec = calibrate(tr, extract(gross_up=False, mgmt_fee_recoverable=mgmt), RecoveryStructure.BASE_YEAR)
    inp = engine_input(tr, rec)
    eng = recoveries.in_place(inp, rec.t12.occupancy)
    assert rec.t12.recoveries_pass_through == pytest.approx(172_461, abs=1)
    assert eng == pytest.approx(rec.t12.recoveries_pass_through, rel=0.005)
    assert eng == pytest.approx(_calibration_projection(tr, rec, 1.0), rel=1e-9)


def test_rolled_generations_use_the_blended_share():
    """RECOVERIES.md section 9: a rolled lease is assumed to have the building's blended pass-through share b."""
    b, stop = 0.8, 0.5 * sum(ln.statement_amount for ln in OFFICE.opex_lines if recoveries.is_recoverable(ln, OFFICE))
    inp = OFFICE.model_copy(update={"recovery": OFFICE.recovery.model_copy(update={"base_stop": stop, "stop_share": b})})
    res = value_loan(inp, sensitivities=False)
    grid = build_grid(inp.settings, inp.analysis_start)
    L = res.schedule.lines
    pool, occ_ip, rec = L["recoverable_opex"], L["occ_in_place"], L["recoveries"]
    gens = [g for g in res.rollover if g.generation >= 1 and g.booked_period is not None]
    assert gens
    qty = OFFICE.property.nra_sf
    for t in range(1, grid.k + 1):
        want = b * max(0.0, pool[t - 1] - stop * grid.delta) * occ_ip[t - 1]
        for g in gens:
            x = g.expiry_month if g.expiry_month is not None else float("inf")
            ov = overlap(g.start_month, x, t, grid.m)
            if ov > 0:
                want += b * max(0.0, pool[t - 1] - pool[g.booked_period - 1]) * (g.area / qty) * ov / grid.m
        assert rec[t - 1] == pytest.approx(want, rel=1e-12), t


@pytest.mark.parametrize("kind", ["base_year", "nnn"])
def test_lease_up_keeps_the_grossed_pool_on_the_calibrated_basis(kind):
    """Lead decision (a): a gross-up loan's lines vary with occupancy by the gross-up share (opex.variable_share_used),
    so at 0.90 occupancy (from 0.70) the engine still equals the calibration's projection at the same expense level.
    Before (a) the engine was -38.7% (base-year) / -6.3% (net) here."""
    from avm.engine import opex
    from avm.engine.grid import build_grid

    tr, rec = _setup(kind, 70_000)
    inp = engine_input(tr, rec)
    grid = build_grid(inp.settings, inp.analysis_start)
    assert grid.delta == 1.0
    occ = 0.90
    projected = opex.project(inp, grid, [occ] * grid.k)
    pool = recoveries.recovery_pool(inp, projected, [occ] * grid.k)[0]  # year 1: G(1) = 1
    if kind == "base_year":
        eng = recoveries.stop_share(inp) * max(0.0, pool - recoveries.base_stop(inp)) * occ
    else:
        eng = pool * occ * inp.recovery.efficiency
    x = rec.t12.recoverable_opex_grossed / tr.spec.nra
    cal = project_recoveries(rec, years=[YEAR], expense_psf={YEAR: x}, occupancy={YEAR: occ}, rent_roll=tr.rent_roll)
    assert eng == pytest.approx(cal.pass_through[0], rel=1e-9)


def test_loans_without_gross_up_keep_their_b4_variable_share():
    """No gross-up convention: the B.4 projection uses the input variable share unchanged."""
    from avm.engine import opex
    from avm.engine.grid import build_grid

    lines = [ln.model_copy(update={"variable_share": 0.3}) if ln.pct_of_egi is None else ln for ln in OFFICE.opex_lines]
    inp = OFFICE.model_copy(update={"opex_lines": tuple(lines)})
    assert inp.recovery.gross_up_occupancy is None
    grid = build_grid(inp.settings, inp.analysis_start)
    occ = [0.95] * grid.k
    ob = inp.base_period.occupancy
    for ln in opex.fixed_lines(inp):
        assert opex.variable_share_used(ln, inp) == 0.3
        got = opex.project_line(ln, inp, grid, occ)[0]
        assert got == pytest.approx(ln.base_amount * grid.delta * (0.7 + 0.3 * 0.95 / ob), rel=1e-12)


def test_percent_entered_gross_up_is_rejected_not_zeroed():
    """A gross-up occupancy of 95 (percent, not share) used to make the calibration call the building gross
    (recoveries 0, no error).  It is now rejected before calibration with a clear error."""
    import dataclasses

    from pydantic import ValidationError

    from avm.calibration.recovery import AppraisalTermsError
    from avm.contracts import Sourced, default_prov
    from avm.ingest.calibration import apply_history, calibrate_history

    tr = truth("base_year", 70_000)
    ex = extract().model_copy(update={"gross_up_occupancy": Sourced[float](value=95.0, unit="share", prov=default_prov("t"))})
    with pytest.raises(AppraisalTermsError, match=r"\[0, 1\]"):
        calibrate_history("L", tr.rows, nra_sf=tr.spec.nra, structure_hint=RecoveryStructure.BASE_YEAR, fiscal_year_end_month=12,
                          extract=ex, rent_roll=tr.rent_roll)  # fmt: skip
    # the copy/update path validates too: a record carrying 95 cannot reach the engine
    rec = calibrate(tr, extract(), RecoveryStructure.BASE_YEAR)
    with pytest.raises(ValidationError, match="gross_up_occupancy"):
        apply_history(OFFICE.recovery, dataclasses.replace(rec, gross_up_occupancy=95.0), tr.spec.nra)


def test_fully_variable_line_at_zero_occupancy_has_factor_one():
    """v = 1 at 0% occupancy was 0/0; the factor uses o = 1 there (workbook: IF(occ > 0, occ, 1)) and equals 1."""
    from avm.engine import opex

    tr, rec = _setup("base_year", 70_000)
    inp = engine_input(tr, rec)
    rc = inp.recovery.model_copy(update={"gross_up_shares": {k: 1.0 for k in inp.recovery.gross_up_shares}})
    inp = inp.model_copy(update={"recovery": rc, "base_period": inp.base_period.model_copy(update={"occupancy": 0.0})})
    for ln in opex.fixed_lines(inp):
        assert recoveries.gross_up_factor(inp, ln, 0.0) == 1.0
        assert opex.variable_share_used(ln, inp) == ln.variable_share
    assert recoveries.rec_opex_base(inp) == pytest.approx(
        sum(ln.statement_amount for ln in inp.opex_lines if recoveries.is_recoverable(ln, inp)))
