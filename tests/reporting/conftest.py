"""Fixtures for WP7a: the office sample result plus synthetic variants built from it.

``tests/golden/office_001/sample_result.json`` is schema-valid but not engine
output; it is the only result available in wave 1.  The variants below edit
its inputs and blocks to exercise layout branches (unit kernel, failed loan,
quarterly grid, index dropped, NCREIF series embedded).  Editing ``inputs``
changes ``input_hash``, so ``restamp`` recomputes it and copies it into
``meta`` before validating.
"""

from __future__ import annotations

import copy
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from avm.contracts import EngineInput, EngineResult, Grid

SAMPLE = Path(__file__).resolve().parents[1] / "golden" / "office_001" / "sample_result.json"


def sample_dict() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text())


def restamp(d: dict[str, Any]) -> EngineResult:
    """Validate a result dict after its inputs were edited (recompute and echo the input hash)."""
    d = copy.deepcopy(d)
    d["inputs"].pop("input_hash", None)
    inp = EngineInput.model_validate(d["inputs"])
    d["inputs"] = json.loads(inp.model_dump_json())
    d["meta"]["input_hash"] = inp.input_hash
    return EngineResult.model_validate(d)


def _lib(value: float, unit: str = "rate") -> dict[str, Any]:
    return {"value": value, "unit": unit, "prov": {"source_type": "library", "locator": "test", "resolution_level": "type"}}


def multifamily_dict() -> dict[str, Any]:
    d = sample_dict()
    inp = d["inputs"]
    inp["property"].update(property_type="multifamily", subtype="Residential: Apartment", unit_count=100, nra_sf=87000.0)
    inp["cohorts"] = []
    inp["rent_roll"] = []
    inp["unit_mix"] = [
        {"unit_type": "1br", "units": 60, "occupied": 57, "in_place_monthly": 1500.0, "market_monthly": 1550.0, "sf_per_unit": 750.0},
        {"unit_type": "2br", "units": 40, "occupied": 37, "in_place_monthly": 2000.0, "market_monthly": 2100.0, "sf_per_unit": 1050.0},
    ]
    a = inp["assumptions"]
    a["unit_types"] = {}
    a.update(ltl_burnoff_months=_lib(12.0, "months"), stab_months=_lib(12.0, "months"), concession_pct=_lib(0.01),
             turnover_rate=_lib(0.5), turn_cost_per_unit=_lib(1200.0, "usd_unit"))
    inp["recovery"].update(structure="other_income", efficiency=0.0, source="admin_default", reimb_hist=None,
                           rec_opex_hist=None, occ_hist=None, eff_util=0.6)
    inp["weights"] = {"dcf": 0.35, "cap": 0.45, "index": 0.20}
    lines = d["schedule"]["lines"]
    k = len(d["schedule"]["periods"])
    lines["gpr"] = [v * 1.1 for v in lines["potential_rent"]]
    lines["loss_to_lease"] = [v * 0.1 for v in lines["potential_rent"]]
    lines["other_income.utility_reimbursement"] = [1000.0] * k
    lines["recoveries"] = [0.0] * k
    d["rollover"] = []
    return d


def failed_dict(status: str = "FAILED_INPUT") -> dict[str, Any]:
    d = sample_dict()
    d["meta"]["status"] = status
    for key in ("schedule", "dcf", "in_place", "indexing", "reconciliation", "bridge"):
        d[key] = None
    d["rollover"] = []
    d["sensitivities"] = {}
    d["flags"] = [
        {"rule_code": "V-IN-01", "severity": "fail", "message": "No operations source", "loan_id": "office_001"},
        {"rule_code": "V-IN-14", "severity": "info", "message": "In-place escalation from library", "loan_id": "office_001"},
    ]
    return d


def index_dropped_dict() -> dict[str, Any]:
    d = sample_dict()
    d["indexing"] = None
    d["bridge"] = None
    rec = d["reconciliation"]
    ap = {a["approach"]: a for a in rec["approaches"]}
    ap["index"].update(value=None, low=None, high=None, confidence=0.0, weight=0.0)
    tot = ap["dcf"]["base_weight"] + ap["cap"]["base_weight"]
    ap["dcf"]["weight"] = ap["dcf"]["base_weight"] / tot
    ap["cap"]["weight"] = ap["cap"]["base_weight"] / tot
    V = ap["dcf"]["weight"] * ap["dcf"]["value"] + ap["cap"]["weight"] * ap["cap"]["value"]
    rec.update(value=V, value_rounded=float(round(V, -3)))
    d["sensitivities"]["index_alt"] = []
    return d


def embed_dict() -> dict[str, Any]:
    d = sample_dict()
    d["inputs"]["settings"]["index"]["embed_series"] = True
    return d


def mvi_embed_dict() -> dict[str, Any]:
    """Embedded series on the MVI basis; MVI set equal to the capital_return a_q so the sample's other numbers stay consistent."""
    d = embed_dict()
    d["inputs"]["ncreif"]["mvi"] = list(d["inputs"]["ncreif"]["capital_return"])
    d["inputs"]["settings"]["index"]["basis"] = "mvi"
    d["indexing"]["basis"] = "mvi"
    return d


def quarterly_dict() -> dict[str, Any]:
    d = sample_dict()
    inp = d["inputs"]
    inp["settings"]["frequency"] = "quarterly"
    g = Grid.build("quarterly", inp["settings"]["hold_years"], date.fromisoformat(inp["analysis_start"]))
    d["schedule"]["periods"] = [{"t": p.t, "start": p.start.isoformat(), "end": p.end.isoformat(), "year": p.year} for p in g.periods]
    for name, vals in list(d["schedule"]["lines"].items()):
        if name in ("occupancy", "occ_in_place", "occ_rolled", "discount_factor"):
            d["schedule"]["lines"][name] = [vals[(t - 1) // 4] for t in range(1, g.k + 1)]
        else:
            d["schedule"]["lines"][name] = [vals[(t - 1) // 4] / 4 for t in range(1, g.k + 1)]
    for row in d["rollover"]:
        if row["booked_period"] is not None:
            row["booked_period"] = int(row["start_month"] // 3) + 1
    return d


def _unit_base(ptype: str, mix: list[dict[str, Any]], extra: dict[str, Any], oi_lines: dict[str, float]) -> dict[str, Any]:
    d = multifamily_dict()
    inp = d["inputs"]
    inp["property"].update(property_type=ptype, subtype=None)
    inp["unit_mix"] = mix
    a = inp["assumptions"]
    for k in ("ltl_burnoff_months", "concession_pct", "turn_cost_per_unit"):
        a[k] = None
    a.update(extra)
    lines = d["schedule"]["lines"]
    for k in ("gpr", "loss_to_lease", "other_income.utility_reimbursement"):
        lines.pop(k)
    n = len(d["schedule"]["periods"])
    for code, v in oi_lines.items():
        lines[f"other_income.{code}"] = [v] * n
    return d


def storage_dict() -> dict[str, Any]:
    mix = [{"unit_type": "cc_small", "units": 300, "occupied": 270, "in_place_monthly": 95.0, "market_monthly": 110.0, "sf_per_unit": 75.0},
           {"unit_type": "du_large", "units": 200, "occupied": 176, "in_place_monthly": 180.0, "market_monthly": 175.0, "sf_per_unit": 300.0}]
    extra = {"moveout_monthly": _lib(0.06), "ecri_annual": _lib(0.08), "move_in_discount": _lib(0.10), "stab_months": _lib(18.0, "months"),
             "anc_pct": _lib(0.05)}
    return _unit_base("self_storage", mix, extra, {"ancillary": 20000.0})


def seniors_dict() -> dict[str, Any]:
    mix = [{"unit_type": "al", "units": 80, "occupied": 70, "in_place_monthly": 5500.0, "market_monthly": 5600.0, "sf_per_unit": 600.0},
           {"unit_type": "mc", "units": 30, "occupied": 26, "in_place_monthly": 7500.0, "market_monthly": 7600.0, "sf_per_unit": 450.0}]
    extra = {"care_pct": _lib(0.10), "fee_per_move_in": _lib(3000.0, "usd_unit"), "turnover_rate": _lib(0.4),
             "stab_months": _lib(24.0, "months"), "rate_growth": {"rates": [_lib(0.035)]}}
    return _unit_base("seniors", mix, extra, {"care": 50000.0, "community_fees": 30000.0})


def datacenter_dict() -> dict[str, Any]:
    """Leased kernel on SF with the power pass-through block (B.5); critical kW informational."""
    d = sample_dict()
    inp = d["inputs"]
    inp["property"].update(property_type="data_center", subtype="Other: Data Center", critical_kw=50000.0)
    inp["opex_lines"].append({"code": "power", "label": "Power", "base_amount": 515000.0, "statement_amount": 500000.0,
                              "gap_months": 12.0, "recoverable": False, "growth_key": "utilities"})
    inp["recovery"].update(structure="net", power_pass_through=True, eff_power=0.98, power_markup=0.05)
    n = len(d["schedule"]["periods"])
    d["schedule"]["lines"]["power_reimbursement"] = [500000.0] * n
    d["schedule"]["lines"]["opex.power"] = [515000.0] * n
    return d


def cap_dropped_dict() -> dict[str, Any]:
    """NOI_ip <= 0: no in-place cap value; cap approach dropped (B.8, B.11)."""
    d = sample_dict()
    d["in_place"]["value"] = None
    rec = d["reconciliation"]
    ap = {a["approach"]: a for a in rec["approaches"]}
    ap["cap"].update(value=None, low=None, high=None, confidence=0.0, weight=0.0)
    tot = ap["dcf"]["base_weight"] + ap["index"]["base_weight"]
    for k in ("dcf", "index"):
        ap[k]["weight"] = ap[k]["base_weight"] / tot
    V = ap["dcf"]["weight"] * ap["dcf"]["value"] + ap["index"]["weight"] * ap["index"]["value"]
    rec.update(value=V, value_rounded=float(round(V, -3)))
    d["sensitivities"]["cap_grid"] = None
    return d


VARIANTS = {
    "office": sample_dict,
    "multifamily": multifamily_dict,
    "failed": failed_dict,
    "index_dropped": index_dropped_dict,
    "embed_series": embed_dict,
    "mvi_embed": mvi_embed_dict,
    "quarterly": quarterly_dict,
    "storage": storage_dict,
    "seniors": seniors_dict,
    "datacenter": datacenter_dict,
    "cap_dropped": cap_dropped_dict,
}


@pytest.fixture(scope="session")
def sample_result() -> EngineResult:
    return EngineResult.model_validate_json(SAMPLE.read_text())


@pytest.fixture(scope="session")
def variant_results() -> dict[str, EngineResult]:
    return {name: restamp(fn()) for name, fn in VARIANTS.items()}


@pytest.fixture(scope="session")
def written(tmp_path_factory, variant_results) -> dict[str, Path]:
    """Each variant written once with cached values."""
    from avm.reporting import workbook

    out = tmp_path_factory.mktemp("wb")
    return {name: workbook.write(r, out / f"{name}.xlsx") for name, r in variant_results.items()}
