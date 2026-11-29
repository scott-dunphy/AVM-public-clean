"""Every rule code in plan section D has a triggering and a clean fixture; thresholds come from config."""

from __future__ import annotations

import copy
import dataclasses
import re
from datetime import date
from pathlib import Path

import pytest

import avm.ingest.assemble as assemble_mod
from avm.contracts import (
    Config,
    EngineInput,
    MarketRentSource,
    EngineResult,
    MappingProvenance,
    MappingSpec,
    Fingerprint,
    OsarExtract,
    ResolvedAssumption,
    ReviewStatus,
    RuleSetting,
    UnitTypeRow,
    ValidationFlag,
)
from avm.contracts.benchmark import ValueBenchmark
from avm.contracts.inputs import BasisFlag
from avm.ingest import standardize
from avm.ingest.overrides import validate_overrides
from avm.validation import RULES, AiRequest, InputContext, run_ai_gate, run_engine, run_input
from avm.validation.runner import run_benchmark
from tests.ingest.helpers import GOLDEN, assemble, golden_office_input, make_data_root

PLAN = Path(__file__).resolve().parents[2] / "docs" / "PLAN.md"


def plan_codes() -> list[str]:
    text = PLAN.read_text()
    d = text[text.index("## D. Validation rules"):text.index("## E. AI standardization layer")]
    return re.findall(r"^\| (V-[A-Z]+-\d{2}[a-z]?) \|", d, re.M)


CODES = plan_codes()


def test_registry_matches_plan():
    assert len(CODES) == len(set(CODES)) and set(CODES) == set(RULES)


# ---------------------------------------------------------------- base subjects


@pytest.fixture(scope="module")
def base_ctx(tmp_path_factory) -> InputContext:
    captured = {}
    orig = assemble_mod.run_input

    def spy(ctx, cfg=None):
        captured["ctx"] = ctx
        return orig(ctx, cfg)

    assemble_mod.run_input = spy
    try:
        g = golden_office_input()
        assemble(make_data_root(tmp_path_factory.mktemp("rules"), "office_001"), "office_001", g.assumptions, g.ncreif)
    finally:
        assemble_mod.run_input = orig
    return captured["ctx"]


@pytest.fixture(scope="module")
def base_result() -> EngineResult:
    res = EngineResult.model_validate_json((GOLDEN / "office_001" / "sample_result.json").read_text())

    # clean subject: configured basis = basis used (the golden series has no MVI, so the mvi default falls back: V-EN-17)
    def cr(d):
        d["inputs"]["settings"]["index"]["basis"] = "capital_return"
        # recovery tie-out (V-EN-18): statement and appraisal recoveries in line with the model's year 1, per occupied share
        L, ppy = d["schedule"]["lines"], 12 // {"annual": 12, "quarterly": 3, "monthly": 1}[d["inputs"]["settings"]["frequency"]]
        per_occ = sum(L["recoveries"][:ppy]) / (sum(L["occupancy"][:ppy]) / ppy)
        d["inputs"]["base_period"]["recoveries"] = per_occ * d["inputs"]["base_period"]["occupancy"]
        o = d["inputs"]["origination"]
        o["base_rent"], o["egi"] = None, None  # appraisal recoveries net of its vacancy
        o["recoveries"]["value"] = per_occ * (1 - o["vacancy_pct"]["value"])

    return _res(res, cr)


def _ctx(base: InputContext, **kw) -> InputContext:
    c = copy.deepcopy(base)
    return dataclasses.replace(c, **kw)


def _rr(base, i, **upd):
    rows = list(base.rent_roll)
    rows[i] = rows[i].model_copy(update=upd)
    return rows


def _res(base: EngineResult, fn) -> EngineResult:
    d = base.model_dump(mode="json")
    fn(d)
    d["inputs"].pop("input_hash", None)
    d["meta"]["input_hash"] = EngineInput.model_validate(d["inputs"]).input_hash
    return EngineResult.model_validate(d)


def _std_flags(tmp: Path, text: str, name: str):
    f = tmp / name
    f.write_text(text)
    t = standardize(f, "rent_roll")
    return list(t.flags)


def _ai_mapping(status: str) -> MappingSpec:
    return MappingSpec(mapping_id="acme.rent_roll.fmt", version=1, doc_type="rent_roll", status=status,
                       fingerprint=Fingerprint(required_headers=("Unit",)),
                       provenance=MappingProvenance(proposed_by="ai", ai_run_id="run1"))


def _series_drop(s, idx):
    d = s.model_dump()
    for k in ("quarters", "income_return", "capital_return", "price_change", "cap_rate", "prop_count"):
        d[k] = [v for i, v in enumerate(d[k]) if i != idx]
    return type(s).model_validate(d)


def _resolved(base, field, **upd):
    a = base.assumptions
    res = tuple(r.model_copy(update=upd) if r.field == field else r for r in a.resolved)
    return a.model_copy(update={"resolved": res})


def _band(base, low, high):
    extra = ResolvedAssumption(field="opex_psf", base=(low + high) / 2, low=low, high=high, quality_score=3, positioned=(low + high) / 2,
                               resolution_level="type", source="test", as_of=date(2026, 6, 30), source_quality=3)
    return base.assumptions.model_copy(update={"resolved": base.assumptions.resolved + (extra,)})


def _ops_mut(base, code, factor):
    return [r.model_copy(update={"amount": r.amount * factor}) if r.line_code.value == code and r.period_end == date(2026, 9, 30) else r
            for r in base.operations]


def _quarters_with_gap():
    from avm.contracts import OperationsRow

    qs = [(date(2025, 10, 1), date(2025, 12, 31)), (date(2026, 4, 1), date(2026, 6, 30)), (date(2026, 7, 1), date(2026, 9, 30))]
    return [OperationsRow(period_start=s, period_end=e, period_type="actual", line_code="base_rent", line_label="Rent", section="revenue",
                          amount=1.0) for s, e in qs]


def input_trigger(code: str, b: InputContext, tmp: Path) -> InputContext:
    ex = b.extract
    match code:
        case "V-IN-01": return _ctx(b, has_operations=False, has_osar=False)
        case "V-IN-02": return _ctx(b, standardization_flags=_missing_col_flags(tmp))
        case "V-IN-03": return _ctx(b, standardization_flags=_needs_mapping_flags(tmp))
        case "V-IN-04": return _ctx(b, registered_types=frozenset({"multifamily"}))
        case "V-IN-05": return _ctx(b, property_yaml=b.property_yaml.model_copy(update={"quality_score": None}))
        case "V-IN-06": return _ctx(b, rent_roll=_rr(b, 1, suite_id="S100"))
        case "V-IN-07": return _ctx(b, standardization_flags=_std_flags(
            tmp, "suite_id,tenant_name,area_sf,rent_psf,rent_basis,lease_exp\nA,T,100,1,psf_year,31/31/2030\n", "d.csv"))
        case "V-IN-08": return _ctx(b, nra=44000.0)
        case "V-IN-09": return _ctx(b, rent_roll=_rr(b, 0, lease_start=date(2026, 12, 1)))
        case "V-IN-10": return _ctx(b, rent_roll=_rr(b, 2, rent_psf=50.0))
        case "V-IN-11": return _ctx(b, rent_roll=_rr(b, 0, rent_psf=None))
        case "V-IN-12": return _ctx(b, rent_roll=_rr(b, 1, lease_exp=date(2026, 6, 30)))
        case "V-IN-13": return _ctx(b, rent_roll_date=date(2026, 1, 31))
        case "V-IN-14": return b
        case "V-IN-15": return _ctx(b, rent_roll=_rr(b, 0, area_sf=30000.0))
        case "V-IN-20": return _ctx(b, operations=_ops_mut(b, "egi", 1.05))
        case "V-IN-21": return _ctx(b, operations=_quarters_with_gap())
        case "V-IN-22": return _ctx(b, base_period=b.base_period.model_copy(update={"start": date(2024, 1, 1), "end": date(2024, 12, 31)}))
        case "V-IN-23": return _ctx(b, assumptions=_band(b, 1.0, 2.0))
        case "V-IN-24": return _ctx(b, recovery=b.recovery.model_copy(update={"efficiency": 0.9}))
        case "V-IN-25": return _ctx(b, recovery_structure="net")
        case "V-IN-26": return _ctx(b, statement_occupancy=0.70)
        case "V-IN-27": return _ctx(b, base_period=b.base_period.model_copy(update={"noi": 100000.0}))
        case "V-IN-28": return _ctx(b, osar_extract=OsarExtract(status="draft", osar_sha256="x", lines=()))
        case "V-IN-30": return _ctx(b, series=_series_drop(b.series, 3))
        case "V-IN-31": return _ctx(b, as_of=date(2027, 9, 30))
        case "V-IN-32": return _ctx(b, series=b.series.fallbacks[0])
        case "V-IN-33": return _ctx(b, unresolved_fields=["discount_rate"])
        case "V-IN-34": return _ctx(b, assumptions=_resolved(b, "discount_rate", as_of=date(2025, 1, 1)))
        case "V-IN-35": return _ctx(b, market_rent_source={"office": "appraisal_grown"})
        case "V-IN-36": return _ctx(b, market_rent_source={"office": "in_place"})
        case "V-IN-37": return _ctx(b, assumptions=_resolved(b, "discount_rate", positioned=0.095))
        case "V-IN-40": return _ctx(b, override_flags=list(validate_overrides([{"field": "weights.dcf", "value": 0.5}], b.as_of).flags))
        case "V-IN-41": return _ctx(b, override_flags=list(validate_overrides(
            [{"field": "weights.dcf", "value": 0.5, "reason": "long enough reason", "expires": date(2026, 1, 1), "author": "a",
              "created": date(2025, 1, 1)}], b.as_of).flags))
        case "V-IN-42": return _ctx(b, recovery_warnings=[("V-IN-42", "warn", "[REC-STOP-DRIFT] stop drifted", -1.2, None)])
        case "V-IN-43": return _ctx(b, recovery_warnings=[("V-IN-43", "warn", "[REC-CAP-OR-DRIFT] level shift", None, None)])
        case "V-IN-45": return _ctx(b, recovery_warnings=[("V-IN-45", "warn", "statement occupancy reported as 0", 0.0, None)])
        case "V-IN-48": return _ctx(b, recovery_warnings=[("V-IN-48", "warn", "schedule: suite 1 rent step is ambiguous", None, None)])
        case "V-IN-49": return _ctx(b, market_rent_warnings=["market rent for 1br printed on the rent roll ($0.00 a unit a month, 60 units) not used: zero; library used instead"])
        case "V-IN-50": return _ctx(b, unit_mix=[UnitTypeRow(unit_type="1br", units=60, occupied=57, in_place_monthly=1000.0,
                                                       market_monthly=1600.0, sf_per_unit=750.0,
                                                       market_source=MarketRentSource.RENT_ROLL_MARKET)])
        case "V-IN-54":
            from avm.contracts import PropertyType, Provenance, Sourced, SourceType, UnitTypeAssumptions
            ov = Sourced[float](value=150.0, unit="value", prov=Provenance(source_type=SourceType.OVERRIDE))
            mf_assumptions = b.assumptions.model_copy(update={"unit_types": {"1br": UnitTypeAssumptions(unit_type="1br", market_rent=ov)}})
            return _ctx(b, property_yaml=b.property_yaml.model_copy(update={"property_type": PropertyType.MULTIFAMILY}),
                        assumptions=mf_assumptions)
        case "V-IN-51": return _ctx(b, market_basis_warnings=[BasisFlag("V-IN-51", "office", "office: appraisal market rent not used: no MLA read on file for this appraisal; the next source applies", "origination/appraisal_mla.json")])
        case "V-IN-52": return _ctx(b, market_basis_warnings=[BasisFlag("V-IN-52", "office", "office: uploaded CBSA 12060 ends 2026Q1 before the analysis start: 6.0 months extended", "reference/rent_index/2026Q4.csv")])
        case "V-IN-53": return _ctx(b, market_basis_warnings=[BasisFlag("V-IN-53", "office", "office: growth factor 2.400000 is outside the band 0.60 to 2.00: used anyway", "reference/rent_index/2026Q4.csv")])
        case "V-IN-55" | "V-IN-56" | "V-IN-57" | "V-IN-58" | "V-IN-59":
            return _ctx(b, market_basis_warnings=[BasisFlag(code, "office", f"{code} test message", "origination/appraisal_mla.json")])
        case "V-IN-62":
            return _ctx(b, hotel_facts={"implied_room_revenue": 10_000_000.0, "room_revenue": 12_700_000.0,
                                        "statement_room_revenue": 12_700_000.0})
        case "V-IN-60" | "V-IN-61":
            return _ctx(b, hotel_warnings=[(code, "fail", f"{code} test message", None, None)])
        case "V-IN-63" | "V-IN-64" | "V-IN-65":
            return _ctx(b, hotel_warnings=[(code, "warn", f"{code} test message", None, None)])
        case "V-APP-01": return _ctx(b, extract=ex.model_copy(update={"status": ReviewStatus.DRAFT}))
        case "V-IN-46": return _ctx(b, assumptions=_resolved(b, "discount_rate", as_of=date(2026, 12, 31)))
        case "V-APP-05": return _ctx(b, extract=ex.model_copy(update={"effective_date": ex.effective_date.model_copy(update={
            "prov": ex.effective_date.prov.model_copy(update={"raw_text": "[PLACEHOLDER: valuation date not found in the "
                                                                          "appraisal; set to the prepare as-of date 2026-09-30]"})})}))
        case "V-AI-01": return _ctx(b, mappings_used=[_ai_mapping("proposed")])
    raise KeyError(code)


def input_clean(code: str, b: InputContext) -> InputContext:
    if code == "V-IN-14":
        return _ctx(b, rent_roll=[r.model_copy(update={"escalation_pct": 0.03}) if not r.is_vacant else r for r in b.rent_roll])
    if code == "V-IN-23":
        return _ctx(b, assumptions=_band(b, 10.0, 15.0))
    if code == "V-AI-01":
        return _ctx(b, mappings_used=[_ai_mapping("approved")])
    return b


def _missing_col_flags(tmp: Path):
    # standardize reads only canonical-layout files now (a file missing a required column is NEEDS_MAPPING), so the
    # V-IN-02 flag the rule passes through is built directly
    return [_std_flag("V-IN-02", "fail", "rent_roll: required canonical column 'area_sf' unmapped")]


def _std_flag(code: str, severity: str, message: str) -> ValidationFlag:
    return ValidationFlag(rule_code=code, severity=severity, message=message, source_file="b.csv")


def _needs_mapping_flags(tmp: Path):
    f = tmp / "n.csv"
    f.write_text("Foo,Bar\n1,2\n")
    return list(standardize(f, "rent_roll").flags)


def engine_trigger(code: str, b: EngineResult) -> EngineResult:
    def lines(name, fn):
        def go(d):
            v = list(d["schedule"]["lines"][name])
            fn(v)
            d["schedule"]["lines"][name] = v
        return go

    def setk(*path_val):
        *path, val = path_val

        def go(d):
            x = d
            for p in path[:-1]:
                x = x[p]
            x[path[-1]] = val(x[path[-1]]) if callable(val) else val
        return go

    def tenants_off(d):
        k = len(d["schedule"]["periods"])
        d["tenant_recoveries"] = {"tenants": [{"tenant": "A", "suite_ids": ["1"], "area": 1.0, "share": 0.1,
                                               "structure": "net", "terms": "rent_roll", "by_period": [1.0] * k}],
                                  "rolled": [0.0] * k, "factor": 2.0, "factor_raw": 2.0, "target": 2.0, "base_build": 1.0,
                                  "drives": True}

    def mall(d):
        d["inputs"]["property"]["property_type"] = "mall"
        a = d["inputs"]["assumptions"]
        prov = a["discount_rate"]["prov"]
        a["sales_psf"] = {"value": 1.0, "unit": "usd_psf_year", "prov": prov}
        a["occupancy_cost_ceiling"] = {"value": 0.15, "unit": "share", "prov": prov}

    def one_approach(d):
        for i, a in enumerate(d["reconciliation"]["approaches"]):
            a["weight"] = 1.0 if i == 0 else 0.0

    fns = {
        "V-EN-01": lines("occupancy", lambda v: v.__setitem__(2, 1.2)),
        "V-EN-02": lines("egi", lambda v: v.__setitem__(0, v[0] + 5)),
        "V-EN-03": setk("bridge", "check", 1.0),
        "V-EN-04": lambda d: d["reconciliation"]["approaches"][0].__setitem__("weight", 0.6),
        "V-EN-05": setk("dcf", "discount_rate", -0.01),
        "V-EN-06": setk("in_place", "noi_capitalized", lambda x: x * 0.5),  # the NOI the cap uses (2026-11-23)
        "V-EN-07": setk("dcf", "terminal_share", 0.8),
        "V-EN-08": setk("reconciliation", "dispersion", 0.3),
        "V-EN-09": one_approach,
        "V-EN-10": setk("dcf", "implied_going_in_cap", 0.2),
        "V-EN-11": lines("noi", lambda v: v.__setitem__(0, v[0] * 2)),
        "V-EN-12": mall,
        "V-EN-13": setk("inputs", "origination", "value", "value", lambda x: x / 3),
        "V-EN-14": lines("noi", lambda v: v.__setitem__(1, -1.0)),
        "V-EN-16": setk("dcf", "value", -1.0),
        "V-EN-17": setk("indexing", "basis", "price_change"),
        "V-EN-18": setk("inputs", "base_period", "recoveries", lambda x: x * 1.5),  # model 1/3 below the trailing 12
        "V-EN-19": tenants_off,  # used basis differs from the configured one
        "V-EN-20": setk("dcf", "hold_extension_years", 1),
        "V-EN-24": setk("dcf", "noi_terminal", -1.0),
        "V-EN-23": setk("index_error", "no NCREIF series for the CBSA at the origination date"),
    }
    return _res(b, fns[code])


# ---------------------------------------------------------------- tests


def test_base_subjects_are_clean(base_ctx, base_result):
    assert [f.rule_code for f in run_input(base_ctx)] == ["V-IN-14"]
    assert run_engine(base_result) == []


_BENCH_BASE = dict(basis="sf", quantity=10_000.0, value=1_000_000.0, low=700_000.0, high=1_300_000.0, p25=900_000.0,
                   p75=1_100_000.0, prop_count=30, quarter=20263, vintage="2026Q3", dcf_value=1_000_000.0,
                   dcf_per_quantity=100.0, ratio=1.0, percentile=0.5, position="inside", lag_quarters=0)
_BENCH_CLEAN = ValueBenchmark(status="ok", **_BENCH_BASE)
_BENCH_TRIGGER = {
    "V-EN-21": ValueBenchmark(status="ok", **{**_BENCH_BASE, "dcf_value": 2_000_000.0, "ratio": 2.0,
                                              "dcf_per_quantity": 200.0, "percentile": 0.99, "position": "above"}),
    "V-EN-22": ValueBenchmark(status="no_data", basis="sf", note="no NCREIF cell for Office in quarter 20263"),
}


@pytest.mark.parametrize("code", CODES)
def test_each_rule_has_fixture(code, base_ctx, base_result, tmp_path):
    r = RULES[code]
    if r.stage == "input":
        trig, clean = run_input(input_trigger(code, base_ctx, tmp_path)), run_input(input_clean(code, base_ctx))
    elif r.stage == "engine":
        trig, clean = run_engine(engine_trigger(code, base_result)), run_engine(base_result)
    elif r.stage == "benchmark":
        trig, clean = run_benchmark(_BENCH_TRIGGER[code]), run_benchmark(_BENCH_CLEAN)
    else:
        trig = run_ai_gate(AiRequest(kind="extraction", file_sha256="abc", existing_extract_status="reviewed",
                                     existing_extract_sha256="ABC"))
        clean = run_ai_gate(AiRequest(kind="extraction", file_sha256="def", existing_extract_status="reviewed",
                                      existing_extract_sha256="abc"))
    hits = [f for f in trig if f.rule_code == code]
    assert hits, f"{code} did not trigger"
    assert all(f.severity in (r.severity, *{"V-IN-08": ["warn"], "V-IN-10": ["fail"], "V-IN-11": ["warn"], "V-IN-13": ["fail"],
                                            "V-IN-20": ["warn"], "V-IN-21": ["warn"], "V-EN-05": ["warn"], "V-IN-37": ["fail"]}.get(code, []))
               for f in hits)
    assert not [f for f in clean if f.rule_code == code], f"{code} fired on the clean fixture"


def test_threshold_override_from_config(base_ctx):
    trig = _ctx(base_ctx, statement_occupancy=0.70)
    assert [f.rule_code for f in run_input(trig)] == ["V-IN-14", "V-IN-26"]
    loose = Config(validation={"V-IN-26": RuleSetting(threshold=0.15)})
    assert "V-IN-26" not in {f.rule_code for f in run_input(trig, loose)}
    strict = Config(validation={"V-IN-26": RuleSetting(severity="fail", threshold=0.01)})
    f = [f for f in run_input(_ctx(base_ctx, statement_occupancy=0.78), strict) if f.rule_code == "V-IN-26"][0]
    assert f.severity.value == "fail" and f.threshold == 0.01
    # two-tier rule: the threshold moves the fail tier
    v8 = _ctx(base_ctx, nra=44000.0)
    assert [x.severity.value for x in run_input(v8) if x.rule_code == "V-IN-08"] == ["fail"]
    assert [x.severity.value for x in run_input(v8, Config(validation={"V-IN-08": RuleSetting(threshold=0.20)}))
            if x.rule_code == "V-IN-08"] == ["warn"]


def test_v_in_08_when_the_valuation_uses_the_roll_area(base_ctx):
    """assemble.effective_nra took the roll's area as NRA: within 10% it is a review; beyond 10% V-IN-08 still fails
    (2026-11-22, code review: a misread roll must not quietly become the building)."""
    total = sum(r.area_sf for r in base_ctx.rent_roll)
    near = [x for x in run_input(_ctx(base_ctx, nra=total / 1.05, nra_from_rent_roll=True)) if x.rule_code == "V-IN-08"]
    assert [x.severity.value for x in near] == ["warn"] and "uses the rent-roll area as NRA" in near[0].message
    far = [x for x in run_input(_ctx(base_ctx, nra=total / 1.5, nra_from_rent_roll=True)) if x.rule_code == "V-IN-08"]
    assert [x.severity.value for x in far] == ["fail"]


def test_effective_nra_takes_the_roll_area_only_within_ten_percent():
    from types import SimpleNamespace

    from avm.contracts import PropertyType
    from avm.ingest.assemble import effective_nra

    class P(SimpleNamespace):
        def model_copy(self, update):
            return P(**{**vars(self), **update})

    prop = P(property_type=PropertyType.OFFICE, nra_sf=10000.0)
    rows = lambda a: [SimpleNamespace(area_sf=a)]  # noqa: E731
    assert effective_nra(prop, rows(10800), unit_kernel=False, basis="sf").nra_sf == 10800
    assert effective_nra(prop, rows(13000), unit_kernel=False, basis="sf").nra_sf == 10000


def test_tenant_rent_on_one_suite_never_blocks(base_ctx):
    """2026-11-23, user: the property manager puts a tenant's whole rent for several floors or suites on one suite; the
    other suites show zero rent.  That is a warning (V-IN-11), never a stop, and the suite carrying the rent is not a
    rent outlier (V-IN-10 measures the tenant over all its suites)."""
    occ = [(i, r) for i, r in enumerate(base_ctx.rent_roll) if not r.is_vacant]
    (a, ra), (b, rb) = occ[0], occ[1]
    rows = list(base_ctx.rent_roll)
    rent = ra.normalized_annual_rent() + rb.normalized_annual_rent()
    rows[a] = ra.model_copy(update={"tenant_name": "Acme Corp", "rent_psf": rent / ra.area_sf})
    rows[b] = rb.model_copy(update={"tenant_name": " ACME  corp ", "rent_psf": None})
    # make the zero-rent share large: well over the old 10% stop
    big = sum(r.area_sf for _, r in occ)
    rows[b] = rows[b].model_copy(update={"area_sf": rows[b].area_sf + big})
    rows[a] = rows[a].model_copy(update={"rent_psf": (rent + rb.normalized_annual_rent()) / rows[a].area_sf})
    flags = run_input(_ctx(base_ctx, rent_roll=rows))
    v11 = [f for f in flags if f.rule_code == "V-IN-11"]
    assert v11 and all(f.severity == "warn" for f in v11) and "other suite" in v11[0].message
    assert not [f for f in flags if f.rule_code in ("V-IN-10", "V-IN-11") and f.severity == "fail"]
    assert not [f for f in flags if f.rule_code == "V-IN-10" and "Acme" not in f.message and rb.suite_id in f.message]


def test_zero_rent_with_no_rent_anywhere_is_a_warning_naming_it(base_ctx):
    occ = [i for i, r in enumerate(base_ctx.rent_roll) if not r.is_vacant]
    rows = [r.model_copy(update={"rent_psf": None}) if i in occ[:3] else r for i, r in enumerate(base_ctx.rent_roll)]
    v11 = [f for f in run_input(_ctx(base_ctx, rent_roll=rows)) if f.rule_code == "V-IN-11"]
    assert len(v11) == 1 and v11[0].severity == "warn" and "check the rent roll" in v11[0].message


def test_v_in_12_names_a_start_with_no_end(base_ctx):
    """docs/RENT_ROLL_EDGE_CASES.md H1: a blank expiry beside a printed start is often a lease printed as a
    commencement date and a term; the MTM warning says so (a warning, never a stop)."""
    i = next(i for i, r in enumerate(base_ctx.rent_roll) if not r.is_vacant)
    for start, said in ((date(2025, 5, 1), True), (None, False)):
        rows = _rr(base_ctx, i, lease_exp=None, lease_start=start)
        v12 = [f for f in run_input(_ctx(base_ctx, rent_roll=rows)) if f.rule_code == "V-IN-12"]
        assert len(v12) == 1 and v12[0].severity == "warn" and "blank lease_exp: treated as MTM" in v12[0].message
        assert ("lease_start 2025-05-01 is printed" in v12[0].message) is said


def test_v_in_10_pools_a_tenant_within_one_unit_type(base_ctx):
    """Code review: a tenant paying on office with a zero-rent suite of another type is measured on its office only."""
    occ = [(i, r) for i, r in enumerate(base_ctx.rent_roll) if not r.is_vacant]
    (a, ra), (b, rb) = occ[0], occ[1]
    rows = list(base_ctx.rent_roll)
    rows[a] = ra.model_copy(update={"tenant_name": "Acme"})
    rows[b] = rb.model_copy(update={"tenant_name": "acme", "rent_psf": None, "unit_type": "storage",
                                    "area_sf": rb.area_sf * 20})
    flags = run_input(_ctx(base_ctx, rent_roll=rows))
    assert not [f for f in flags if f.rule_code == "V-IN-10" and "Acme" in f.message]
