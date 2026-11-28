"""Contract models (C.9-C.11, B.14; WP0 acceptance)."""

from __future__ import annotations

import json
from datetime import date

import pytest
from pydantic import BaseModel, ValidationError

import avm.contracts as c
from avm.contracts import (
    DEFAULT_WEIGHTS,
    NCREIF_PROPERTY_TYPES,
    SCHEDULE_LINE_IDS,
    VALIDATION_CSV_COLUMNS,
    VALUATIONS_CSV_COLUMNS,
    Approach,
    Assumptions,
    Cohort,
    Config,
    EngineInput,
    EngineResult,
    GrowthKey,
    GrowthSchedule,
    IndexSeries,
    MappingSpec,
    OpexLine,
    OverrideEntry,
    PropertyType,
    PropertyTypeModule,
    Provenance,
    RecoveryCalibration,
    RentRollRow,
    RevenueSchedule,
    Schedule,
    SchedulePeriod,
    Settings,
    Sourced,
    UnitTypeRow,
    ValidationFlag,
    ValuationRow,
    canonical_json,
)

LIB = Provenance(source_type="library", locator="assumptions.csv row 1", resolution_level="type")


def sf(v: float, unit: str = "rate") -> Sourced[float]:
    return Sourced[float](value=v, unit=unit, prov=LIB)


# ---------------------------------------------------------------- EngineInput


def test_engine_input_roundtrip_json(office_engine_input_text, office_engine_input):
    inp = office_engine_input
    stored = json.loads(office_engine_input_text)
    # stored hash matches the content
    assert stored["input_hash"] == inp.input_hash
    # model -> JSON -> model equal; hash stable (via both JSON and python-dict loading)
    text = inp.model_dump_json()
    again = EngineInput.model_validate_json(text)
    assert again == inp
    assert again.input_hash == inp.input_hash
    via_dict = EngineInput.model_validate(json.loads(text))
    assert via_dict == inp and via_dict.input_hash == inp.input_hash
    # byte-identical re-serialisation
    assert again.model_dump_json() == text
    assert canonical_json(again) == canonical_json(inp)


def test_input_hash_detects_tampering(office_engine_input_text):
    data = json.loads(office_engine_input_text)
    data["property"]["nra_sf"] = 50001.0
    with pytest.raises(ValidationError, match="input_hash"):
        EngineInput.model_validate(data)
    with pytest.raises(ValidationError, match="input_hash"):
        EngineInput.model_validate_json(json.dumps(data))
    # without a claimed hash the edited document loads and gets a new hash
    data.pop("input_hash")
    edited = EngineInput.model_validate(data)
    assert edited.input_hash != json.loads(office_engine_input_text)["input_hash"]


def test_model_copy_rehashes(office_engine_input):
    """B.13 sensitivities use model_copy(update=...); the hash must follow the content."""
    inp = office_engine_input
    changed = inp.model_copy(update={"weights": {Approach.DCF: 1.0, Approach.CAP: 0.0, Approach.INDEX: 0.0}})
    assert changed.input_hash != inp.input_hash
    same = inp.model_copy()
    assert same.input_hash == inp.input_hash


def test_models_are_frozen(office_engine_input, sample_result_text):
    inp = office_engine_input
    with pytest.raises(ValidationError):
        inp.loan_id = "x"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        inp.property.nra_sf = 1.0  # type: ignore[misc]
    with pytest.raises(ValidationError):
        inp.assumptions.discount_rate.value = 0.5  # type: ignore[misc]
    with pytest.raises(ValidationError):
        inp.cohorts[0].area = 1.0  # type: ignore[misc]
    assert isinstance(inp.cohorts, tuple)
    with pytest.raises(TypeError):
        inp.cohorts[0] = inp.cohorts[1]  # type: ignore[index]
    res = EngineResult.model_validate_json(sample_result_text)
    with pytest.raises(ValidationError):
        res.dcf.value = 0.0  # type: ignore[union-attr,misc]


def test_every_contract_model_is_frozen_and_strict():
    models = [
        obj for name in c.__all__
        if isinstance(obj := getattr(c, name), type) and issubclass(obj, BaseModel)
    ]  # fmt: skip
    assert len(models) > 60
    for m in models:
        assert m.model_config.get("frozen") is True, m.__name__
        assert m.model_config.get("extra") == "forbid", m.__name__
        assert m.model_config.get("allow_inf_nan") is False, m.__name__


def test_models_are_hashable(office_engine_input):
    inp = office_engine_input
    assert hash(inp) == hash(inp.model_copy())
    assert len({inp, inp.model_copy()}) == 1
    assert isinstance(hash(inp.assumptions), int)  # contains dict fields
    assert hash(Settings()) == hash(Settings())


def test_nan_inf_and_extra_keys_rejected():
    with pytest.raises(ValidationError):
        Sourced[float](value=float("nan"), unit="rate", prov=LIB)
    with pytest.raises(ValidationError):
        Sourced[float](value=float("inf"), unit="rate", prov=LIB)
    with pytest.raises(ValidationError):
        Provenance(source_type="library", bogus=1)  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        Provenance(source_type="not_a_source")  # type: ignore[arg-type]


def test_engine_input_checks(office_engine_input):
    data = office_engine_input.model_dump(exclude={"input_hash"})
    bad = dict(data, analysis_start=date(2026, 9, 30))
    with pytest.raises(ValidationError, match="analysis_start"):
        EngineInput.model_validate(bad)
    bad = dict(data, opex_lines=(*data["opex_lines"], data["opex_lines"][0]))
    with pytest.raises(ValidationError, match="unique"):
        EngineInput.model_validate(bad)
    bad = dict(data, weights={"dcf": 1.5, "cap": 0.0, "index": 0.0})
    with pytest.raises(ValidationError):
        EngineInput.model_validate(bad)


# ---------------------------------------------------------------- children


def test_cohort_rules():
    Cohort(cohort_id="office|VACANT", unit_type="office", bucket="VACANT", area=10_000, annual_rent=0.0)
    Cohort(cohort_id="office|3", unit_type="office", bucket=3, area=1, annual_rent=1, months_to_expiry=30)
    Cohort(cohort_id="office|BEYOND", unit_type="office", bucket="BEYOND", area=1, annual_rent=1, months_to_expiry=147)
    with pytest.raises(ValidationError):
        Cohort(cohort_id="x", unit_type="office", bucket="VACANT", area=1, annual_rent=5.0)
    with pytest.raises(ValidationError):
        Cohort(cohort_id="x", unit_type="office", bucket=2, area=1, annual_rent=1.0)  # no expiry
    with pytest.raises(ValidationError):
        Cohort(cohort_id="x", unit_type="office", bucket=0, area=1, annual_rent=1.0, months_to_expiry=1)
    with pytest.raises(ValidationError):
        Cohort(cohort_id="x", unit_type="office", bucket="LATER", area=1, annual_rent=1.0, months_to_expiry=1)  # type: ignore[arg-type]
    rt = Cohort.model_validate_json(Cohort(cohort_id="a", unit_type="o", bucket=4, area=1, annual_rent=1, months_to_expiry=40).model_dump_json())
    assert rt.bucket == 4


def test_unit_type_row_and_opex_line_rules():
    with pytest.raises(ValidationError):
        UnitTypeRow(unit_type="1br", units=10, occupied=11, in_place_monthly=1, market_monthly=1, sf_per_unit=700)
    with pytest.raises(ValidationError):
        OpexLine(code="management_fee", label="Fee", base_amount=1, statement_amount=1, recoverable=True, pct_of_egi=0.03)
    with pytest.raises(ValidationError):
        RecoveryCalibration(structure="net", efficiency=1.2, source="operating_statement")
    rc = RecoveryCalibration(structure="net", efficiency=0.9, source="operating_statement")
    assert rc.eff_mkt == 0.9


def _assumptions(**kw) -> Assumptions:
    base = dict(
        discount_rate=sf(0.08), going_in_cap_rate=sf(0.065), exit_cap_rate=sf(0.07), selling_cost_pct=sf(0.02),
        general_vacancy_pct=sf(0.05), credit_loss_pct=sf(0.01), stabilized_occupancy=sf(0.9, "share"),
        mgmt_fee_pct=sf(0.03), reserve_rate=sf(0.25, "usd_psf"),
        market_rent_growth=GrowthSchedule(rates=(sf(0.03),)), opex_growth=GrowthSchedule(rates=(sf(0.025),)),
        tax_growth=GrowthSchedule(rates=(sf(0.02),)),
    )  # fmt: skip
    base.update(kw)
    return Assumptions(**base)


def test_assumptions_exit_cap_and_growth_fallbacks():
    a = _assumptions()
    assert a.exit_cap() == 0.07
    spread = _assumptions(exit_cap_rate=None, exit_cap_spread=sf(0.005))
    assert spread.exit_cap() == pytest.approx(0.07)
    with pytest.raises(ValidationError):
        _assumptions(exit_cap_rate=None)
    assert a.growth("tax").rate(1) == 0.02
    assert a.growth(GrowthKey.INSURANCE) is a.opex_growth
    assert a.growth("utilities") is a.opex_growth
    assert a.growth("leasing_cost") is a.opex_growth
    assert a.growth("rate") is a.market_rent_growth
    assert a.growth("other_income") is a.market_rent_growth
    assert a.growth("none") is None
    own = _assumptions(insurance_growth=GrowthSchedule(rates=(sf(0.06),)))
    assert own.growth("insurance").rate(1) == 0.06
    with pytest.raises(ValidationError):
        _assumptions(unit_types={"office": {"unit_type": "retail"}})


def test_index_series_lengths():
    kw = dict(vintage="2026Q3", cut={"property_type": "Office", "geo_level": "national", "geo_code": "US", "level_rank": 6, "description": "x"},
              quarters=(20262, 20263), income_return=(0.01, 0.01), capital_return=(0.0, 0.0), price_change=(0.0, 0.0),
              cap_rate=(0.06, 0.06), prop_count=(30, 30), last_published=20263)  # fmt: skip
    IndexSeries(**kw)
    with pytest.raises(ValidationError):
        IndexSeries(**{**kw, "cap_rate": (0.06,)})
    with pytest.raises(ValidationError):
        IndexSeries(**{**kw, "quarters": (20263, 20262)})


def test_rent_basis_normalization_all_six_bases():
    """All six rent bases describing the same lease give the same annual rent (C.2)."""
    common = dict(suite_id="S1", tenant_name="T", area_sf=10_000, lease_exp="2030-01-31")
    rows = [
        RentRollRow(**common, rent_psf=36.0, rent_basis="psf_year"),
        RentRollRow(**common, rent_psf=3.0, rent_basis="psf_month"),
        RentRollRow(**common, rent_psf=360_000, rent_basis="total_year"),
        RentRollRow(**common, rent_psf=30_000, rent_basis="total_month"),
        RentRollRow(**common, rent_psf=1_500, rent_basis="unit_month", unit_count=25, occupied_units=20),
        RentRollRow(**common, rent_psf=150, rent_basis="kw_month", capacity_kw=200),
    ]
    assert {r.normalized_annual_rent() for r in rows} == {360_000.0}
    vac = RentRollRow(suite_id="V", tenant_name="vacant", area_sf=10, rent_psf=None, rent_basis="psf_year")
    assert vac.is_vacant and vac.normalized_annual_rent() == 0.0
    blank = RentRollRow.model_validate({"suite_id": "B", "tenant_name": "", "area_sf": "5", "rent_psf": "", "rent_basis": "psf_year"})
    assert blank.is_vacant and blank.rent_psf is None


# ---------------------------------------------------------------- results


def test_sample_result_validates(sample_result_text, office_engine_input):
    res = EngineResult.model_validate_json(sample_result_text)
    assert res.inputs == office_engine_input
    assert res.meta.input_hash == office_engine_input.input_hash
    assert "not-engine" in res.meta.engine_version
    lines = res.schedule.lines
    k = len(res.schedule.periods)
    assert k == 11 and all(len(v) == k for v in lines.values())
    opex_ids = [n for n in lines if n.startswith("opex.")]
    oi_ids = [n for n in lines if n.startswith("other_income.")]
    for t in range(k):
        egi = (lines["base_rent"][t] - lines["free_rent"][t] + lines["recoveries"][t] + sum(lines[n][t] for n in oi_ids)
               - lines["general_vacancy"][t] - lines["credit_loss"][t])  # fmt: skip
        assert lines["egi"][t] == pytest.approx(egi, abs=0.01)
        assert lines["total_opex"][t] == pytest.approx(sum(lines[n][t] for n in opex_ids) + lines["management_fee"][t], abs=0.01)
        assert lines["noi"][t] == pytest.approx(lines["egi"][t] - lines["total_opex"][t], abs=0.01)
        cf = lines["noi"][t] - lines["ti"][t] - lines["lc"][t] - lines["reserves"][t] - lines["capital_items"][t]
        assert lines["cash_flow"][t] == pytest.approx(cf, abs=0.01)
        assert lines["potential_rent"][t] == pytest.approx(lines["base_rent"][t] + lines["turnover_vacancy"][t], abs=0.01)
    d = res.dcf
    assert d.value == pytest.approx(d.pv_cash_flows + d.pv_terminal, rel=1e-12)
    assert d.value == pytest.approx(sum(lines["pv"][: d.hold_periods]) + d.pv_terminal, rel=1e-12)
    rec = res.reconciliation
    assert sum(a.weight for a in rec.approaches) == pytest.approx(1.0, abs=1e-9)
    assert rec.value == pytest.approx(sum(a.weight * a.value for a in rec.approaches), rel=1e-12)
    b = res.bridge
    assert b.check == 0
    assert sum(s.amount for s in b.steps) == pytest.approx(b.v1 - b.v0, abs=1e-6 * abs(b.v1))
    assert sum(s.amount_rounded for s in b.steps) == round(b.v1) - round(b.v0)
    assert [s.n for s in b.steps] == [1, 2, 3, 4, 5, 6]
    # JSON round-trip of the whole result
    assert EngineResult.model_validate_json(res.model_dump_json()) == res


def test_result_rejects_hash_mismatch(sample_result_text):
    data = json.loads(sample_result_text)
    data["meta"]["input_hash"] = "0" * 64
    with pytest.raises(ValidationError, match="input_hash"):
        EngineResult.model_validate(data)


def test_schedule_line_ids_and_lengths():
    periods = (SchedulePeriod(t=1, start=date(2026, 10, 1), end=date(2027, 9, 30), year=1),)
    Schedule(periods=periods, lines={"noi": (1.0,), "opex.insurance": (1.0,), "other_income.parking": (2.0,)})
    with pytest.raises(ValidationError, match="unknown"):
        Schedule(periods=periods, lines={"nol": (1.0,)})
    with pytest.raises(ValidationError, match="expected 1"):
        Schedule(periods=periods, lines={"noi": (1.0, 2.0)})
    assert len(set(SCHEDULE_LINE_IDS)) == len(SCHEDULE_LINE_IDS)


def test_valuations_csv_columns_match_row_model():
    assert tuple(ValuationRow.model_fields) == VALUATIONS_CSV_COLUMNS
    assert len(VALUATIONS_CSV_COLUMNS) == 73  # 48 + the loan columns (docs/LOAN_SCHEDULE_PLAN.md row 53) + 9 benchmark columns (VALUE_BENCHMARK_PLAN 5.2) + 2 MLA cross-check columns (2026-11-26) + the market rent source (2026-11-27)
    assert VALIDATION_CSV_COLUMNS[:3] == ("loan_id", "rule_code", "severity")


def test_revenue_schedule_lengths():
    z = (0.0,) * 3
    RevenueSchedule(base_rent=z, free_rent=z, turnover_vacancy=z, ti=z, lc=z, occupancy=z, occ_in_place=z, occ_rolled=z,
                    quantity=100.0, other_income_lines={"ancillary": z})  # fmt: skip
    with pytest.raises(ValidationError, match="ancillary"):
        RevenueSchedule(base_rent=z, free_rent=z, turnover_vacancy=z, ti=z, lc=z, occupancy=z, occ_in_place=z,
                        occ_rolled=z, quantity=100.0, other_income_lines={"ancillary": (0.0,)})  # fmt: skip


def test_property_type_module_protocol():
    class Dummy:
        key = PropertyType.OFFICE
        kernel = "leased"
        quantity_unit = "sf"
        recovery_structure_default = "base_year"
        ncreif_type = "Office"
        ncreif_subtype = None
        unit_types = ("office", "retail", "storage")
        required_fields = ("market_rent",)
        base_weights = DEFAULT_WEIGHTS[PropertyType.OFFICE]

        def build_revenue(self, inp, grid): ...
        def in_place_revenue(self, inp): ...
        def type_checks(self, inp, res): return []

    assert isinstance(Dummy(), PropertyTypeModule)


# ---------------------------------------------------------------- enums, config, flags, files


def test_enum_vocabularies_exact():
    assert [p.value for p in PropertyType] == [
        "office", "multifamily", "self_storage", "seniors", "hotel", "industrial", "retail", "mall", "data_center",
        "other",
    ]  # fmt: skip
    assert "Self Storage" in NCREIF_PROPERTY_TYPES and "Seniors Housing" in NCREIF_PROPERTY_TYPES
    assert [s.value for s in c.SourceType] == [
        "rent_roll", "operations", "osar", "appraisal", "library", "ncreif", "override", "property_yaml", "default", "derived", "loan_template",
    ]  # fmt: skip
    assert [s.value for s in c.LoanStatus] == ["OK", "OK_WITH_WARNINGS", "NEEDS_MAPPING", "FAILED_INPUT", "FAILED_ENGINE"]
    assert [s.value for s in c.Transform] == ["number", "date", "percent", "strip", "upper", "const", "scale"]
    assert c.Frequency.ANNUAL.months == 12 and c.Frequency.QUARTERLY.months == 3


def test_config_defaults_and_settings_projection():
    cfg = Config()
    for pt in PropertyType:
        assert sum(cfg.weights[pt].values()) == pytest.approx(1.0), pt
    s = cfg.settings()
    assert (s.frequency, s.hold_years, s.discount_timing, s.terminal_noi_basis) == ("annual", 10, "end", "forward")
    assert s.cap_noi_net_of_reserves is False and s.range_step_bp == 50 and s.min_range == 0.05
    assert s.index.min_prop_count == 20
    assert s.index.basis == "mvi"  # STEP C: NCREIF MVI is the default appreciation basis
    assert cfg.ai.enabled is False and cfg.ai.backend == "null" and cfg.ai.allow_document_text is False
    assert s.rounding.round_value(11_898_686.15) == 11_899_000.0
    assert s.rounding.round_value(487_651.0) == 487_700.0
    with pytest.raises(ValidationError):
        Settings(discount_timing="monthly")


def test_validation_flag_codes():
    for code in ("V-IN-01", "V-IN-03a", "V-EN-16", "V-APP-02", "V-AI-01"):
        ValidationFlag(rule_code=code, severity="warn", message="m")
    for code in ("V-IN-1", "IN-01", "V-XX-01"):
        with pytest.raises(ValidationError):
            ValidationFlag(rule_code=code, severity="warn", message="m")


def test_override_entry_requires_audit_fields():
    ok = dict(field="assumptions.exit_cap_rate", value=0.0825, reason="Broker opinion of value 2026-09",
              expires="2027-03-31", author="jdoe", created="2026-10-02")  # fmt: skip
    OverrideEntry(**ok)
    with pytest.raises(ValidationError):
        OverrideEntry(**{**ok, "reason": "short"})
    for k in ("reason", "expires", "author", "created"):
        with pytest.raises(ValidationError):
            OverrideEntry(**{kk: v for kk, v in ok.items() if kk != k})


def test_mapping_spec_plan_example():
    spec = MappingSpec.model_validate({
        "mapping_id": "acme_servicing.rent_roll.std2024", "version": 2, "doc_type": "rent_roll", "status": "approved",
        "fingerprint": {"required_headers": ["Unit", "Tenant", "Sq Ft", "Annual Rent", "Lease To"]},
        "columns": {"suite_id": {"source": "Unit"}, "area_sf": {"source": "Sq Ft", "transform": "number"},
                    "rent_basis": {"const": "total_year"},
                    "lease_exp": {"source": "Lease To", "transform": "date", "date_format": "%m/%d/%Y"}},
        "vacant_markers": ["VACANT", "Vacant Unit", ""],
        "transforms_allowed": ["number", "date", "percent", "strip", "upper", "const", "scale"],
        "provenance": {"proposed_by": "ai", "ai_run_id": "2026-10-02T14-11-09Z_7f3a", "approved_by": "jdoe",
                       "approved_at": "2026-10-02", "sample_file_sha256": "x", "validation_report": "passed 14/14 rules on sample"},
    })  # fmt: skip
    assert spec.columns["rent_basis"].const == "total_year"
    with pytest.raises(ValidationError):
        MappingSpec.model_validate({**spec.model_dump(), "columns": {"x": {"source": "A", "transform": "eval"}}})
    with pytest.raises(ValidationError):
        MappingSpec.model_validate({**spec.model_dump(), "columns": {"x": {"source": "A", "const": 1}}})
