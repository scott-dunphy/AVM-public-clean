"""Golden loan data files (tests/golden/): schema validity and agreement between the
raw inputs, the contract helpers and the independent hand calculations in
``expected_hand_calc.json`` / ``NOTES.md``.
"""

from __future__ import annotations

import math
from datetime import date

import pytest

from avm.contracts import (
    AppraisalExtract,
    AssumptionRow,
    FieldCatalog,
    LoanRow,
    Manifest,
    NcreifRow,
    OperationsRow,
    PropertyYaml,
    RentRollRow,
    analysis_start_for,
    expiry_months,
    quarter_bounds,
    quarter_of,
)
from avm.engine.grid import build_grid
from avm.engine.growth import G
from tests.conftest import GOLDEN_DIR, GOLDEN_LOANS, LEASED_GOLDENS, SHARED_DIR, UNIT_GOLDENS, read_csv, read_json, read_yaml

AS_OF = date(2026, 9, 30)
START = analysis_start_for(AS_OF)
REVENUE = {"base_rent", "expense_reimbursement", "percentage_rent", "parking", "utility_reimbursement",
           "power_reimbursement", "other_income"}  # fmt: skip


def lib_value(ptype: str, field: str) -> float:
    for r in read_csv(SHARED_DIR / "assumptions.csv"):
        if r["property_type"] == ptype and r["field"] == field and not r["unit_type"]:
            return float(r["base"])
    raise KeyError(field)


def t12(loan: str) -> dict[str, OperationsRow]:
    rows = [OperationsRow.model_validate(r) for r in read_csv(GOLDEN_DIR / loan / "operations.csv")]
    return {r.line_code.value: r for r in rows if r.period_start == date(2025, 10, 1)}


def test_every_golden_has_its_files():
    for loan in GOLDEN_LOANS:
        for name in ("property.yaml", "rent_roll.csv", "operations.csv", "appraisal_extract.json",
                     "expected_hand_calc.json", "NOTES.md"):  # fmt: skip
            assert (GOLDEN_DIR / loan / name).is_file(), f"{loan}/{name}"
    assert (GOLDEN_DIR / "office_001" / "engine_input.json").is_file()
    assert (GOLDEN_DIR / "office_001" / "sample_result.json").is_file()


def test_shared_reference_files_validate():
    rows = [AssumptionRow.model_validate(r) for r in read_csv(SHARED_DIR / "assumptions.csv")]
    cat = FieldCatalog.from_yaml_dict(read_yaml(SHARED_DIR / "field_catalog.yaml"))
    assert {r.field for r in rows} <= set(cat.fields)
    assert all(r.source_quality == 3 for r in rows)
    nc = [NcreifRow.model_validate(r) for r in read_csv(SHARED_DIR / "ncreif_series.csv")]
    for r in nc:
        assert r.total_return == pytest.approx(r.income_return + r.capital_return, abs=1e-9)
    manifest = Manifest.model_validate(read_yaml(SHARED_DIR / "manifest.yaml"))
    assert manifest.as_of == AS_OF
    loans = [LoanRow.model_validate(r) for r in read_csv(SHARED_DIR / "loans.csv")]
    assert tuple(r.loan_id for r in loans) == GOLDEN_LOANS


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_golden_inputs_validate(loan):
    d = GOLDEN_DIR / loan
    prop = PropertyYaml.model_validate(read_yaml(d / "property.yaml"))
    assert prop.loan_id == loan
    ex = AppraisalExtract.model_validate(read_json(d / "appraisal_extract.json"))
    assert ex.status == "reviewed"
    # V-APP-02 arithmetic: noi / cap within 15% of value
    assert abs(ex.noi.value / ex.cap_rate.value - ex.value_as_is.value) / ex.value_as_is.value < 0.15
    for r in read_csv(d / "rent_roll.csv"):
        RentRollRow.model_validate(r)


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_operations_arithmetic(loan):
    """V-IN-20 identities hold exactly on every golden statement period."""
    rows = [OperationsRow.model_validate(r) for r in read_csv(GOLDEN_DIR / loan / "operations.csv")]
    for start in {r.period_start for r in rows}:
        p = [r for r in rows if r.period_start == start]
        amt = {r.line_code.value: r.amount for r in p}
        assert sum(r.amount for r in p if r.line_code.value in REVENUE) == pytest.approx(amt["egi"])
        assert sum(r.amount for r in p if r.section.value == "opex") == pytest.approx(amt["total_opex"])
        assert amt["egi"] - amt["total_opex"] == pytest.approx(amt["noi"])


@pytest.mark.parametrize("loan", LEASED_GOLDENS)
def test_leased_rent_roll_matches_hand_calc(loan):
    exp = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")
    grid = build_grid("annual", START, hold_years=10)
    by_id = {s["suite_id"]: s for s in exp["suites"]}
    occupied = total = 0.0
    for r in read_csv(GOLDEN_DIR / loan / "rent_roll.csv"):
        row = RentRollRow.model_validate(r)
        e = by_id[row.suite_id]
        assert row.normalized_annual_rent() == pytest.approx(e["annual_rent"], rel=1e-12)
        qty = row.area_sf  # every leased type, data center included (SF basis); kw_month only prices the contract rent
        assert qty == e["quantity"]
        if not row.is_vacant:
            x = expiry_months(START, row.lease_exp)
            assert x == e["months_to_expiry"]
            bucket = "BEYOND" if x > grid.bucket_horizon_months else math.ceil(x / 12)
            assert bucket == e["bucket"]
            occupied += qty
        total += row.normalized_annual_rent()
    assert total == pytest.approx(exp["total_annual_rent"])
    quantity = read_yaml(GOLDEN_DIR / loan / "property.yaml")["nra_sf"]  # SF basis: critical_kw is informational
    assert occupied / quantity == pytest.approx(exp["occupancy"])


@pytest.mark.parametrize("loan", UNIT_GOLDENS)
def test_unit_mix_matches_hand_calc(loan):
    exp = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")
    rows = [RentRollRow.model_validate(r) for r in read_csv(GOLDEN_DIR / loan / "rent_roll.csv")]
    assert sum(r.normalized_annual_rent() for r in rows) == pytest.approx(exp["total_annual_rent"])
    for r, e in zip(rows, exp["unit_mix"], strict=True):
        assert (r.unit_type, r.unit_count, r.occupied_units, r.rent_psf) == (e["unit_type"], e["units"], e["occupied"], e["in_place_monthly"])
        assert r.area_sf / r.unit_count == pytest.approx(e["sf_per_unit"])
    assert sum(r.occupied_units for r in rows) / sum(r.unit_count for r in rows) == pytest.approx(exp["occupancy"])


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_in_place_value_matches_hand_calc(loan):
    """Recompute B.8 from the raw statement and library rows; compare with the hand calc."""
    exp = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")["in_place"]
    ptype = read_yaml(GOLDEN_DIR / loan / "property.yaml")["property_type"]
    ops = t12(loan)
    cl, fee, cap = lib_value(ptype, "credit_loss_pct"), lib_value(ptype, "mgmt_fee_pct"), lib_value(ptype, "going_in_cap_rate")
    rev = sum(exp["rev_components"].values())
    assert rev == pytest.approx(exp["rev_in_place"])
    fixed = sum(r.amount for k, r in ops.items() if r.section.value == "opex" and k != "management_fee")
    assert fixed == pytest.approx(exp["fixed_opex"])
    noi = rev - cl * rev - fixed - fee * (rev - cl * rev)
    assert noi == pytest.approx(exp["noi_in_place"], rel=1e-12)
    assert exp["noi_t12"] == ops["noi"].amount
    # the direct cap capitalizes the trailing-12 NOI (2026-11-23); NOI in place stays a memo
    assert exp["noi_t12"] / cap - exp["cap_deduct"] == pytest.approx(exp["value"], rel=1e-12)


@pytest.mark.parametrize("loan", GOLDEN_LOANS)
def test_indexing_weights_match_hand_calc(loan):
    exp = read_json(GOLDEN_DIR / loan / "expected_hand_calc.json")["indexing"]
    d0 = AppraisalExtract.model_validate(read_json(GOLDEN_DIR / loan / "appraisal_extract.json")).effective_date.value
    first, last = quarter_bounds(quarter_of(d0))
    days = (last - first).days + 1
    assert (last - d0).days / days == pytest.approx(exp["w0"], rel=1e-12)
    q1_first, _ = quarter_bounds(quarter_of(AS_OF))
    assert ((AS_OF - q1_first).days + 1) / 92 == exp["w1"] == 1.0
    assert exp["value"] == exp["value_market"]  # index value = V0 x A (market value change only)
    assert not {"M_noi", "P_noi", "adj", "value_adjusted"} & set(exp)


def test_office_grid_and_growth_match_hand_calc():
    exp = read_json(GOLDEN_DIR / "office_001" / "expected_hand_calc.json")
    grid = build_grid("annual", START, hold_years=10)
    assert START.isoformat() == exp["grid"]["analysis_start"]
    assert (grid.m, grid.n, grid.k, grid.horizon_months) == tuple(exp["grid"]["annual"][k] for k in ("m", "n", "k", "horizon_months"))
    assert [G([0.03], t, grid) for t in range(1, grid.k + 1)] == pytest.approx(exp["growth_index_market_rent_annual"], rel=1e-12)


def test_office_engine_input_matches_hand_calc(office_engine_input):
    exp = read_json(GOLDEN_DIR / "office_001" / "expected_hand_calc.json")
    inp = office_engine_input
    assert inp.analysis_start == START and inp.as_of == AS_OF
    cohorts = {c.cohort_id: c for c in inp.cohorts}
    assert set(cohorts) == {e["cohort_id"] for e in exp["cohorts"]}
    for e in exp["cohorts"]:
        c = cohorts[e["cohort_id"]]
        assert (c.unit_type, c.bucket, c.area, c.annual_rent, c.months_to_expiry) == (
            e["unit_type"], e["bucket"], e["area"], e["annual_rent"], e["months_to_expiry"])  # fmt: skip
    assert inp.recovery.efficiency == pytest.approx(exp["recovery"]["efficiency"])
    assert inp.recovery.structure == exp["recovery"]["structure"]
    restated = exp["restated"]
    for line in inp.opex_lines:
        e = restated[line.code.value]
        assert (line.statement_amount, line.gap_months) == (e["statement_amount"], e["gap_months"])
        assert line.base_amount == pytest.approx(e["base_amount"], rel=1e-12)
    (parking,) = inp.other_income_lines
    assert parking.base_amount == pytest.approx(restated["parking"]["base_amount"], rel=1e-12)
    fee = next(line for line in inp.opex_lines if line.pct_of_egi is not None)
    assert fee.code == "management_fee" and fee.pct_of_egi == 0.03 and not fee.recoverable
    assert inp.base_period.fiscal_year_label == 2026
    assert inp.origination.value.value == 11_000_000 and inp.origination.date == date(2024, 8, 15)
    assert inp.ncreif.quarters[0] == quarter_of(inp.origination.date) and inp.ncreif.quarters[-1] == quarter_of(AS_OF)
    assert inp.weights == {"dcf": 0.3, "cap": 0.4, "index": 0.3}  # 30/40/30 (user, 2026-11-28)


def test_office_locators_use_spreadsheet_rows(office_engine_input):
    """Provenance row locators: header = row 1, first data row = row 2 (C.11 convention)."""
    inp = office_engine_input
    lib = read_csv(SHARED_DIR / "assumptions.csv")
    row_no = int(inp.assumptions.discount_rate.prov.locator.rsplit(" ", 1)[1])
    rec = lib[row_no - 2]
    assert (rec["property_type"], rec["field"]) == ("office", "discount_rate")
    s100 = inp.rent_roll[0]
    assert (s100.suite_id, s100.prov.locator) == ("S100", "row 2")
    taxes = next(line for line in inp.opex_lines if line.code == "real_estate_taxes")
    ops = read_csv(GOLDEN_DIR / "office_001" / "operations.csv")
    assert ops[int(taxes.prov.locator.split()[1]) - 2]["line_code"] == "real_estate_taxes"
    assert inp.overrides == () and inp.confidence_deductions == ()
