from __future__ import annotations

import json
from datetime import date

import pytest

from avm.contracts import AppraisalExtract, LineCode, RecoveryStructure
from avm.ingest import standardize
from avm.ingest.calibration import calibrate, power_efficiency, recovery_efficiency, utility_efficiency
from avm.ingest.operations import trailing_12
from avm.validation import InputContext, run_input
from avm.contracts import RecoveryCalibration
from tests.ingest.helpers import GOLDEN

AS_OF = date(2026, 9, 30)


def _t12(loan_id: str):
    t = standardize(GOLDEN / loan_id / "operations.csv", "operations")
    return trailing_12(t.rows, t.row_provs, AS_OF)


def test_formula_and_clamp():
    assert recovery_efficiency(192000, 600000, 0.80) == 192000 / (600000 * 0.80) == 0.4
    assert recovery_efficiency(900000, 600000, 0.80) == 1.10
    assert recovery_efficiency(-5, 600000, 0.80) == 0.0
    with pytest.raises(ValueError):
        recovery_efficiency(1, 0, 0.8)
    dc = _t12("datacenter_002")
    c = calibrate(RecoveryStructure.NET, statement=dc, statement_occ=dc.occupancy, admin_default=0.9, exclude_codes=(LineCode.POWER,))
    assert c.efficiency == pytest.approx(0.9) and c.rec_opex_hist == 800000  # power excluded from the pool
    assert power_efficiency(dc) == pytest.approx(1.05)
    mf = _t12("multifamily_001")
    exp = json.loads((GOLDEN / "multifamily_001" / "expected_hand_calc.json").read_text())["recovery"]
    assert utility_efficiency(mf, mf.occupancy) == pytest.approx(exp["eff_util"])
    # calibrated value out of range for base_year: V-IN-24 warn
    rc = RecoveryCalibration(structure="base_year", efficiency=0.8, source="operating_statement")
    assert [f.rule_code for f in run_input(InputContext(recovery=rc))] == ["V-IN-24"]


def test_source_order():
    ex = AppraisalExtract.model_validate_json((GOLDEN / "office_001" / "appraisal_extract.json").read_text())
    stmt = _t12("office_001")
    a = calibrate(RecoveryStructure.BASE_YEAR, statement=stmt, statement_occ=0.8, osar=stmt, osar_occ=0.5, extract=ex, admin_default=0.3)
    assert a.source.value == "operating_statement" and a.efficiency == 0.4
    b = calibrate(RecoveryStructure.BASE_YEAR, statement=None, statement_occ=None, osar=stmt, osar_occ=0.5, extract=ex, admin_default=0.3)
    assert b.source.value == "osar" and b.efficiency == pytest.approx(192000 / (600000 * 0.5))
    c = calibrate(RecoveryStructure.BASE_YEAR, statement=None, statement_occ=None, extract=ex, admin_default=0.3)
    assert c.source.value == "appraisal"
    assert c.efficiency == pytest.approx(ex.recoveries.value / (ex.recoverable_opex.value * (1 - ex.vacancy_pct.value)))
    d = calibrate(RecoveryStructure.BASE_YEAR, statement=None, statement_occ=None, admin_default=0.3)
    assert d.source.value == "admin_default" and d.efficiency == 0.3
    for cal in (c, d):
        rc = RecoveryCalibration(structure="base_year", efficiency=cal.efficiency, source=cal.source)
        assert [f.rule_code for f in run_input(InputContext(recovery=rc))] == ["V-IN-24"]


def test_occupancy_denominator_is_physical(tmp_path):
    """The statement's physical occupancy (by area) is the denominator, not the economic ratio collected/potential."""
    stmt = _t12("office_001")
    economic = stmt.amount(LineCode.BASE_RENT) / 1_600_000  # collected vs potential rent: 0.75
    c = calibrate(RecoveryStructure.BASE_YEAR, statement=stmt, statement_occ=stmt.occupancy, admin_default=0.3)
    assert c.occ_hist == 0.80 != economic and c.efficiency == 192000 / (600000 * 0.80)
    # with no statement occupancy, assemble falls back to rent-roll physical occupancy at period start/end
    from tests.ingest.helpers import assemble, golden_office_input, make_data_root

    root = make_data_root(tmp_path, "office_001")
    ops = root / "batches" / "2026Q3" / "operations" / "office_001.csv"
    lines = ops.read_text().splitlines()
    ops.write_text("\n".join(lines[0:1] + [ln.rsplit(",", 1)[0] + "," for ln in lines[1:]]) + "\n")
    g = golden_office_input()
    inp, _ = assemble(root, "office_001", g.assumptions, g.ncreif)
    # S100..S300 (40,000 of 50,000 SF) occupy the building at both 2025-10-01 and 2026-09-30, except S300 starting 2024-01-01: all in place
    assert inp.recovery.occ_hist == pytest.approx(0.80)
    assert inp.base_period.occupancy == pytest.approx(0.80)
