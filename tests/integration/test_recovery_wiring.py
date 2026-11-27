"""I1: recovery calibration (avm.calibration.recovery) wired through ingest into the engine.

The engine never imports the calibration; ingest runs it and passes the
result in through the additive ``RecoveryCalibration`` fields.  Histories
come from the synthetic truth generator of ``tests/recovery``.
"""

from __future__ import annotations

import json
import random

import pytest

from avm.contracts import AppraisalExtract, EngineInput, RecoveryStructure, Sourced, default_prov
from avm.engine import recoveries
from avm.engine.run import value_loan
from avm.ingest.calibration import apply_history, calibrate_history, history_warnings
from avm.validation import InputContext, run_input
from tests.conftest import GOLDEN_DIR
from tests.recovery.sweep import _spec
from tests.recovery.truth import generate

OFFICE = EngineInput.model_validate_json((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())
EXTRACT = AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))


def _hist(structure: str, **kw):
    return generate(_spec(structure, 20, 0.005, random.Random(3), 3, **kw))


def _cal(tr, extract=None):
    return calibrate_history("L", tr.rows, nra_sf=tr.spec.nra, structure_hint=RecoveryStructure.BASE_YEAR,
                             fiscal_year_end_month=12, extract=extract, rent_roll=tr.rent_roll)  # fmt: skip


def _with_stop(extract: AppraisalExtract, stop_psf: float) -> AppraisalExtract:
    return extract.model_copy(update={"expense_stop_psf": Sourced[float](value=stop_psf, unit="usd_sf_year", prov=default_prov("t"))})


def test_identified_stop_drives_engine_recoveries():
    tr = _hist("single_stop")
    rec = _cal(tr)
    assert rec.method == "base_year_stop" and rec.s_eff == pytest.approx(tr.s_eff_true, rel=0.01)
    rc = apply_history(OFFICE.recovery, rec, OFFICE.property.nra_sf)
    assert rc.base_stop == pytest.approx(rec.s_eff * OFFICE.property.nra_sf)
    assert rc.stop_share == pytest.approx(rec.b) and rc.calibration_method == "base_year_stop"
    inp = OFFICE.model_copy(update={"recovery": rc})
    occ = 0.8
    pool = recoveries.rec_opex_base(inp)
    assert recoveries.in_place(inp, occ) == pytest.approx(rec.b * max(0.0, pool - rc.base_stop) * occ)
    res = value_loan(inp, sensitivities=False)
    occ_ip = res.schedule.lines["occ_in_place"][0]
    rec_pool = res.schedule.lines["recoverable_opex"][0]
    # period 1 (no rolled generation in year 1 of the office golden)
    assert res.schedule.lines["recoveries"][0] == pytest.approx(rec.b * max(0.0, rec_pool - rc.base_stop) * occ_ip)


def test_absent_fields_leave_engine_unchanged():
    assert OFFICE.recovery.base_stop is None and OFFICE.recovery.stop_share is None
    pool = recoveries.rec_opex_base(OFFICE)
    assert recoveries.base_stop(OFFICE) == pytest.approx(pool * (1 - OFFICE.recovery.efficiency))
    assert "base_stop" not in OFFICE.recovery.model_dump(mode="json")  # additive field not in the hash


def test_unidentified_history_keeps_b5_source_chain():
    rec = _cal(_hist("single_stop", growth=0.0, qnoise=0.0))
    assert rec.method == "efficiency_stop_unidentified"
    assert apply_history(OFFICE.recovery, rec, OFFICE.property.nra_sf) is OFFICE.recovery


def test_appraisal_stop_is_the_fallback_and_flags_v_in_24():
    rec = _cal(_hist("single_stop", growth=0.0, qnoise=0.0), _with_stop(EXTRACT, 8.0))
    assert rec.method == "base_year_appraisal_stop"
    rc = apply_history(OFFICE.recovery, rec, OFFICE.property.nra_sf)
    assert rc.stop_source == "appraisal" and rc.base_stop == pytest.approx(8.0 * OFFICE.property.nra_sf)
    flags = run_input(InputContext(loan_id="L", recovery=rc, recovery_structure="base_year"))
    assert any(f.rule_code == "V-IN-24" and f.field == "recovery.base_stop" for f in flags)


def test_drift_and_appraisal_variance_become_validation_flags():
    rec = _cal(_hist("mixed_stagger"), _with_stop(EXTRACT, 8.0))
    codes = [w[0] for w in history_warnings(rec)]
    assert "V-IN-42" in codes and "V-IN-44" not in codes  # appraisal variance not flagged (2026-11-20)
    flags = run_input(InputContext(loan_id="L", recovery_warnings=history_warnings(rec)))
    got = {f.rule_code for f in flags if f.rule_code in ("V-IN-42", "V-IN-43", "V-IN-44")}
    assert got == {"V-IN-42"}
    assert all("[REC-" in f.message for f in flags if f.rule_code in got)


def test_unit_kernel_is_not_calibrated():
    tr = _hist("single_stop")
    assert calibrate_history("L", tr.rows, nra_sf=1e5, structure_hint=RecoveryStructure.OTHER_INCOME, fiscal_year_end_month=12,
                             extract=None, rent_roll=None) is None  # fmt: skip


def test_engine_does_not_import_calibration():
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "avm" / "engine"
    for f in root.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("avm.calibration"), f
            if isinstance(node, ast.Import):
                assert not any(a.name.startswith("avm.calibration") for a in node.names), f


def test_assemble_runs_history_calibration_end_to_end(tmp_path):
    """Office golden with a 20-quarter base-year history: assemble -> base_stop -> value_loan."""
    import csv
    import dataclasses
    from datetime import date

    from tests.ingest.helpers import LABEL, assemble, golden_office_input, make_data_root

    spec = _spec("single_stop", 20, 0.005, random.Random(3), 3)
    spec = dataclasses.replace(spec, start=date(2021, 10, 1), nra=50_000.0,
                               tenants=[dataclasses.replace(t, area=40_000.0) for t in spec.tenants])  # fmt: skip
    tr = generate(spec)
    root = make_data_root(tmp_path, "office_001")
    cols = ["period_start", "period_end", "period_type", "line_code", "line_label", "section", "amount", "recoverable", "occupancy_pct"]
    with (root / "batches" / LABEL / "operations" / "office_001.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in tr.rows:
            d = r.model_dump(mode="json")
            w.writerow({c: ("" if d.get(c) is None else d[c]) for c in cols})
    g = golden_office_input()
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif)
    rc = inp.recovery
    assert rc.calibration_method == "base_year_stop" and rc.structure is RecoveryStructure.BASE_YEAR
    assert rc.base_stop == pytest.approx(tr.s_eff_true * 50_000.0, rel=0.02)
    assert rc.stop_share is not None
    assert "V-IN-44" not in {f.rule_code for f in flags}  # the appraisal is not checked (2026-11-20)
    assert "V-IN-44" not in {f.rule_code for f in inp.input_flags}
    res = value_loan(inp, sensitivities=True)
    assert res.dcf.value > 0 and res.in_place.rev_components["recoveries"] == pytest.approx(
        recoveries.in_place(inp, res.in_place.occupancy))
    # the recovery tornado bar moves the pass-through share, not a dead efficiency
    bars = [t for t in res.sensitivities.tornado if t.driver == "recovery_efficiency"]
    assert bars and any(abs(t.delta_value) > 0 for t in bars)
