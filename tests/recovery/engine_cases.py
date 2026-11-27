"""Engine inputs built from a synthetic recovery history (truth generator).

The office golden ``EngineInput`` with its opex lines, base period and
recovery inputs replaced by the trailing-12 statement of a truth history, the
recovery inputs coming from ``calibrate_history`` -> ``apply_history`` (the
ingest path).  Used by the recovery-basis tests and the workbook parity cases.
"""

from __future__ import annotations

import json
from datetime import date

from avm.calibration.recovery import DEFAULT_RECOVERABLE, RecoveryCalibrationRecord
from avm.contracts import AppraisalExtract, EngineInput, LineCode, RecoveryStructure, Sourced, default_prov
from avm.ingest.calibration import apply_history, calibrate_history
from tests.conftest import GOLDEN_DIR
from tests.recovery.truth import Tenant, Truth, TruthSpec, generate

OFFICE = EngineInput.model_validate_json((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())
EXTRACT = AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))
MGMT_FEE_PCT = 0.03


def truth(kind: str, area: float, *, gross_up: bool = True, seed: int = 12) -> Truth:
    """One tenant (``base_year`` or ``nnn``) on 100,000 SF; 60% variable lines grossed up to 95% when ``gross_up``."""
    spec = TruthSpec([Tenant("A", area, kind, date(2018, 1, 1), date(2035, 12, 31))],
                     variable_share=0.6 if gross_up else 0.0, gross_up_to=0.95 if gross_up else None,
                     quarter_noise=0.03, recovery_noise=0.005, seed=seed)  # fmt: skip
    return generate(spec)


def extract(*, gross_up: bool = True, mgmt_fee_recoverable: bool | None = None) -> AppraisalExtract:
    sv = lambda v: Sourced[float](value=v, unit="share", prov=default_prov("test"))  # noqa: E731
    upd: dict = {}
    if gross_up:
        upd.update(gross_up_occupancy=sv(0.95), gross_up_variable_share=sv(0.6))
    if mgmt_fee_recoverable is not None:
        upd["mgmt_fee_recoverable"] = mgmt_fee_recoverable
    return EXTRACT.model_copy(update=upd)


def calibrate(tr: Truth, ex: AppraisalExtract, hint: RecoveryStructure) -> RecoveryCalibrationRecord:
    rec = calibrate_history("L", tr.rows, nra_sf=tr.spec.nra, structure_hint=hint, fiscal_year_end_month=12, extract=ex,
                            rent_roll=tr.rent_roll)  # fmt: skip
    assert rec is not None
    return rec


def t12_lines(tr: Truth, rec: RecoveryCalibrationRecord, scale: float = 1.0) -> dict[str, float]:
    """Trailing-12 statement amount per opex line code (times ``scale``)."""
    t = rec.t12
    out: dict[str, float] = {}
    for r in tr.rows:
        if r.section.value == "opex" and r.period_start >= t.start and r.period_end <= t.end:
            out[r.line_code.value] = out.get(r.line_code.value, 0.0) + r.amount * scale
    return out


def engine_input(tr: Truth, rec: RecoveryCalibrationRecord, *, scale: float = 1.0, base: EngineInput = OFFICE) -> EngineInput:
    """``base`` with the T-12 statement lines (x ``scale``), T-12 occupancy and the calibrated recovery inputs."""
    d = base.model_dump(mode="json")
    d.pop("input_hash", None)
    lines = []
    for code, amt in t12_lines(tr, rec, scale).items():
        if code == LineCode.MANAGEMENT_FEE.value:
            lines.append(dict(code=code, label="Management fee", base_amount=amt, statement_amount=amt,
                              pct_of_egi=MGMT_FEE_PCT, recoverable=False))  # fmt: skip
        else:
            lines.append(dict(code=code, label=code, base_amount=amt, statement_amount=amt, recoverable=DEFAULT_RECOVERABLE[code]))
    d["opex_lines"] = lines
    d["base_period"]["occupancy"] = rec.t12.occupancy
    rc = apply_history(base.recovery, rec, tr.spec.nra)
    d["recovery"] = json.loads(rc.model_dump_json())
    return EngineInput.model_validate(d)


__all__ = ["EXTRACT", "MGMT_FEE_PCT", "OFFICE", "calibrate", "engine_input", "extract", "t12_lines", "truth"]
