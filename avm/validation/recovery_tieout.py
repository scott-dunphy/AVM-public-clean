"""Recovery tie-out: the model's recoveries beside what the operating statement and the appraisal report.

2026-11-23, user: an office portfolio "significantly underestimated the recoveries", low against the operating
statement history and a current appraisal; "statement history is the better guide".  This is the diagnosis step: it
changes no value.  It shows, per loan, the trailing-12 recoveries, the appraisal's year-1 recoveries, the model's year
1, hold average and final year, and how the model got there (structure and where it came from, the efficiency
source, the recoverable pool line by line with where each line's flag came from).

Comparisons are per occupied share (recoveries / occupancy), so a change of occupancy alone is not a variance.  The
appraisal is taken as stated: a variance is the model's, never the appraisal's.

Pure: ``avm.contracts`` only (validation layer).
"""

from __future__ import annotations

from typing import Any

from avm.contracts import EngineResult, RecoveryStructure

ELSEWHERE_NOTE = {
    "utility_reimbursement": "projected as other income, not as recoveries",
    "power_reimbursement": "not modelled: left out of revenue",
}


BASE_LABEL = {"trailing_12": "trailing 12 months", "osar_normalized": "OSAR normalized year",
              "appraisal": "appraisal base year", "override": "overridden base period"}

RR_EGI_TOL = 0.005
"""Same tolerance as ``ingest.appraisal.RR_EGI_TOL``: rent + recoveries + other income within it of EGI = net of vacancy."""


def _appraisal_occupancy(o) -> float | None:
    """Occupancy the appraisal's recoveries are stated at.  Net of vacancy (rent + recoveries + other = EGI): the
    appraisal's occupancy (1 - vacancy).  Stated before vacancy (potential gross): 100%."""
    vac = o.vacancy_pct.value if o.vacancy_pct is not None else None
    if o.base_rent is not None and o.egi is not None:
        oth = o.other_income.value if o.other_income is not None else 0.0
        if abs(o.base_rent.value + o.recoveries.value + oth - o.egi.value) > RR_EGI_TOL * abs(o.egi.value):
            return 1.0
    if vac is not None:
        return 1.0 - vac
    return o.occupancy.value if o.occupancy is not None else None


def _ppy(res: EngineResult) -> int:
    return 12 // res.inputs.settings.frequency.months


def _hold_periods(res: EngineResult) -> int:
    if res.dcf is not None:
        return res.dcf.hold_periods
    return res.inputs.settings.hold_years * _ppy(res)


def _per_occ(amount: float | None, occ: float | None) -> float | None:
    if amount is None or not occ or occ <= 0:
        return None
    return amount / occ


def _change(model: float | None, ref: float | None) -> float | None:
    if model is None or ref is None or ref <= 0:
        return None
    return model / ref - 1.0


def tieout(res: EngineResult) -> dict[str, Any] | None:
    """The tie-out of one valued loan; ``None`` for a unit kernel (no recovery line: RUBS is other income)."""
    inp = res.inputs
    rc = inp.recovery
    if RecoveryStructure(rc.structure) is RecoveryStructure.OTHER_INCOME:
        return None
    lines = dict(res.schedule.lines) if res.schedule is not None else {}
    rec, occ = list(lines.get("recoveries", ())), list(lines.get("occupancy", ()))
    ppy, n = _ppy(res), _hold_periods(res)
    years = [sum(rec[i:i + ppy]) for i in range(0, min(n, len(rec)), ppy) if len(rec[i:i + ppy]) == ppy]
    y1 = years[0] if years else None
    occ_y1 = sum(occ[:ppy]) / ppy if len(occ) >= ppy else None
    bp = inp.base_period
    t12, occ_t12 = bp.recoveries, bp.occupancy
    o = inp.origination
    app = o.recoveries.value if o is not None and o.recoveries is not None else None
    app_occ = _appraisal_occupancy(o) if app is not None else None
    pool = [{"code": ln.code.value, "label": ln.label, "statement_amount": ln.statement_amount,
             "recoverable": ln.recoverable, "basis": ln.recoverable_basis,
             # outside the engine pool: recovered on its own, or power under pass-through (as _pool_statement)
             "pass_through": ln.code.value in rc.pass_through or (rc.power_pass_through and ln.code.value == "power")}
            for ln in inp.opex_lines if ln.pct_of_egi is None]
    return {
        "structure": RecoveryStructure(rc.structure).value,
        "structure_basis": rc.structure_basis,
        "market_structure": {u: RecoveryStructure(s).value for u, s in rc.market_structure.items()},
        "market_structure_basis": dict(rc.market_structure_basis),
        "pass_through": dict(rc.pass_through),
        "source": rc.source.value,
        "calibration_method": rc.calibration_method,
        "efficiency": rc.efficiency,
        "base_stop": rc.base_stop,
        "stop_share": rc.stop_share,
        "gross_up_occupancy": rc.gross_up_occupancy,
        "t12": t12,
        "t12_occupancy": occ_t12,
        "t12_period": f"{bp.start.isoformat()} to {bp.end.isoformat()}",
        "t12_label": BASE_LABEL.get(bp.source.value, bp.source.value),
        "year1": y1,
        "year1_occupancy": occ_y1,
        "vs_t12": _change(_per_occ(y1, occ_y1), _per_occ(t12, occ_t12)),
        "appraisal": app,
        "appraisal_occupancy": app_occ,
        "appraisal_date": o.date.isoformat() if o is not None and o.date is not None else None,
        "vs_appraisal": _change(_per_occ(y1, occ_y1), _per_occ(app, app_occ)),
        "hold_avg": sum(years) / len(years) if years else None,
        "final_year": years[-1] if years else None,
        "by_year": years,
        "pool": pool,
        "pool_recoverable": sum(p["statement_amount"] for p in pool if p["recoverable"] and not p["pass_through"]),
        "pool_pass_through": sum(p["statement_amount"] for p in pool if p["pass_through"]),
        "pool_not_recoverable": sum(p["statement_amount"] for p in pool if not p["recoverable"]),
        "other_reimbursements": dict(bp.other_reimbursements),
    }


def how(t: dict[str, Any]) -> str:
    """One line on how the model got its recoveries (for flag messages)."""
    basis = {"property_yaml": "property.yaml", "type_default": "property type default", "history": "operating history",
             "rent_roll": "rent roll", "appraisal": "appraisal market leasing assumptions", "statement": "the statement (it recovers nearly the whole pool, so no stop shows)",
             "t12_ratio": "the trailing-12 recoveries / expenses ratio (run setting)",
             None: "unknown"}.get(t["structure_basis"], t["structure_basis"])
    src = t["source"] + (f", history method {t['calibration_method']}" if t["calibration_method"] else "")
    defaulted = [p["code"] for p in t["pool"] if p["basis"] == "default"]
    out = f"structure {t['structure']} (from {basis}); efficiency {t['efficiency']:.1%} from {src}"
    ms = t.get("market_structure") or {}
    if ms:
        out += "; rolled leases " + ", ".join(f"{u} {s} (from {t['market_structure_basis'].get(u, '?')})"
                                              for u, s in ms.items())
    if t.get("pass_through"):
        out += "; recovered on their own, outside the pool: " + ", ".join(
            f"{c} {e:.0%}" for c, e in t["pass_through"].items())
    if defaulted:
        out += f"; recoverable flags defaulted (not on the statement): {', '.join(defaulted)}"
    return out


__all__ = ["ELSEWHERE_NOTE", "how", "tieout"]
