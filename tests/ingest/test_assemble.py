"""WP5 acceptance: the assembled office EngineInput equals the WP0 golden exactly."""

from __future__ import annotations

import json

import pytest

from tests.ingest.helpers import GOLDEN, assemble, golden_office_input, make_data_root


def test_golden_office_engine_input_matches(tmp_path):
    golden = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    # assumptions and ncreif are WP4 outputs: taken from the golden and passed in.
    inp, flags = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    expected = json.loads((GOLDEN / "office_001" / "engine_input.json").read_text())
    # recovery tie-out facts (2026-11-23), recorded only
    assert inp.base_period.recoveries == 192000.0 and inp.base_period.other_reimbursements == {}
    assert inp.recovery.structure_basis == "property_yaml"
    assert {ln.recoverable_basis for ln in inp.opex_lines if ln.pct_of_egi is None} == {"statement"}
    got = json.loads(inp.model_dump_json())
    for key in expected:
        assert got[key] == expected[key], key
    assert inp.input_hash == golden.input_hash
    assert [f.rule_code for f in flags] == ["V-IN-14"]


def test_recovery_tieout_facts_from_the_statement(tmp_path):
    """2026-11-23: the base period records its reported recoveries, reimbursement lines kept out of them, and where
    each opex line's recoverable flag came from (the statement, or the type default when the statement is silent)."""
    from datetime import date

    from tests.ingest.test_overrides import GOOD

    golden = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    ops = next((root / "batches").glob("*/operations/office_001.csv"))
    lines = ops.read_text().splitlines()
    out = []
    for ln in lines:
        c = ln.split(",")
        if c[0] == "2025-10-01" and c[3] in ("insurance", "utilities"):
            c[7] = ""  # the statement does not mark these two
        out.append(",".join(c))
        if c[0] == "2025-10-01" and c[3] == "parking":
            out.append("2025-10-01,2026-09-30,actual,utility_reimbursement,Electric Reimbursement,revenue,12000,,0.80")
    ops.write_text("\n".join(out) + "\n")
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif,
                      overrides=[{**GOOD, "field": "opex.repairs_maintenance.recoverable", "value": False,
                                  "expires": date(2027, 3, 31)}])
    assert inp.base_period.recoveries == 192000.0
    assert inp.base_period.other_reimbursements == {"utility_reimbursement": 12000.0}
    basis = {ln.code.value: ln.recoverable_basis for ln in inp.opex_lines}
    assert basis["insurance"] == basis["utilities"] == "default"
    assert basis["real_estate_taxes"] == "statement" and basis["repairs_maintenance"] == "override"
    assert basis["management_fee"] is None  # the fee is never in the pool


# ---------------------------------------------------------------- recovery structure evidence (2026-11-23)


def _rr(**kw):
    from types import SimpleNamespace as R

    base = dict(unit_type="office", area_sf=1000.0, is_vacant=False, recovery_type=None, base_year=None,
                expense_stop_psf=None)
    return R(**{**base, **kw})


def test_effective_structure_gross_with_a_base_year_is_base_year():
    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import effective_structure

    assert effective_structure(_rr(recovery_type=S.GROSS, base_year=2021)) is S.BASE_YEAR
    assert effective_structure(_rr(recovery_type=S.GROSS, expense_stop_psf=9.0)) is S.BASE_YEAR
    assert effective_structure(_rr(recovery_type=S.NONE)) is S.GROSS
    assert effective_structure(_rr(recovery_type=S.NET)) is S.NET
    assert effective_structure(_rr()) is None


def test_rent_roll_structure_is_the_occupied_area_majority_when_stated():
    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import rent_roll_structure

    rows = [_rr(recovery_type=S.NET, area_sf=6000.0), _rr(recovery_type=S.BASE_YEAR, area_sf=3000.0),
            _rr(area_sf=1000.0), _rr(recovery_type=S.BASE_YEAR, area_sf=9000.0, is_vacant=True),
            _rr(unit_type="retail", recovery_type=S.GROSS, area_sf=500.0)]
    assert rent_roll_structure(rows) is S.NET
    assert rent_roll_structure(rows, "retail") is S.GROSS
    assert rent_roll_structure([_rr(recovery_type=S.NET, area_sf=400.0), _rr(area_sf=600.0)]) is None  # < half stated


def test_appraisal_market_structures_come_from_metiq_classification_only():
    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import appraisal_market_structures

    entries = [{"name": "recovery_type", "space_type": "office", "text": "FSG"},
               {"name": "recovery_structure", "space_type": "office", "text": "base_year"},
               {"name": "recovery_structure", "space_type": "retail", "text": "net"},
               {"name": "recovery_structure", "space_type": "property", "text": "net"},
               {"name": "recovery_structure", "space_type": "flex", "text": "something"}]
    assert appraisal_market_structures(entries) == {"office": S.BASE_YEAR, "retail": S.NET}


def test_market_structures_appraisal_then_rent_roll_then_building():
    from types import SimpleNamespace as R

    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import market_structures

    cohorts = [R(unit_type="office", area=9000.0), R(unit_type="retail", area=1000.0), R(unit_type="flex", area=500.0)]
    rows = [_rr(unit_type="retail", recovery_type=S.NET), _rr(unit_type="flex", recovery_type=S.BASE_YEAR)]
    ms, basis = market_structures(rows, {"office": S.NET}, cohorts, S.BASE_YEAR)
    assert ms == {"office": S.NET, "retail": S.NET}  # flex rolls at the building's base year: not listed
    assert basis == {"office": "appraisal", "retail": "rent_roll"}


def test_rent_roll_gross_does_not_overrule_a_base_year_default_and_history_wins():
    """Code review: the rent-roll read writes FSG as gross; a gross majority never replaces base year.  When the
    operating history identified the structure, the rent roll's per-type majority is not used."""
    from types import SimpleNamespace as R

    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import _not_fsg, market_structures

    assert _not_fsg(S.GROSS, S.BASE_YEAR) is None and _not_fsg(S.GROSS, S.NET) is S.GROSS
    cohorts = [R(unit_type="office", area=1000.0), R(unit_type="retail", area=500.0)]
    rows = [_rr(unit_type="office", recovery_type=S.GROSS), _rr(unit_type="retail", recovery_type=S.NET)]
    assert market_structures(rows, {}, cohorts, S.BASE_YEAR)[0] == {"retail": S.NET}  # office gross ignored
    assert market_structures(rows, {}, cohorts, S.BASE_YEAR, use_rent_roll=False)[0] == {}
    assert market_structures(rows, {"retail": S.NET}, cohorts, S.BASE_YEAR, use_rent_roll=False)[0] == {"retail": S.NET}


def test_rent_roll_structure_resolves_a_blank_unit_type_as_the_cohorts_do():
    from avm.contracts import RecoveryStructure as S
    from avm.ingest.assemble import rent_roll_structure

    rows = [_rr(unit_type=None, recovery_type=S.NET)]
    assert rent_roll_structure(rows, "office") is None
    assert rent_roll_structure(rows, "office", ut_of=lambda r: r.unit_type or "office") is S.NET


def _office_root(tmp_path, *, reimb=None, yaml_structure=True, unflag=(), yaml_value=None):
    root = make_data_root(tmp_path, "office_001")
    ops = next((root / "batches").glob("*/operations/office_001.csv"))
    out = []
    for ln in ops.read_text().splitlines():
        c = ln.split(",")
        if c[3] in unflag:
            c[7] = "false"
            ln = ",".join(c)
        if c[0] == "2025-10-01" and c[3] == "expense_reimbursement" and reimb is not None:
            for code, amt in reimb:
                out.append(",".join([*c[:3], code, code, c[5], str(amt), *c[7:]]))
            continue
        out.append(ln)
    ops.write_text("\n".join(out) + "\n")
    if yaml_value is not None:
        py = root / "properties" / "office_001" / "property.yaml"
        py.write_text(py.read_text().replace("recovery_structure: base_year", f"recovery_structure: {yaml_value}"))
    if not yaml_structure:  # no stated structure anywhere: property.yaml and the rent roll silent
        rr = next((root / "batches").glob("*/rent_roll/office_001.csv"))
        lines = rr.read_text().splitlines()
        i = lines[0].split(",").index("recovery_type")
        rr.write_text("\n".join([lines[0]] + [",".join(c if j != i else "" for j, c in enumerate(x.split(",")))
                                               for x in lines[1:]]) + "\n")
        py = root / "properties" / "office_001" / "property.yaml"
        py.write_text("\n".join(x for x in py.read_text().splitlines() if not x.startswith("recovery_structure")) + "\n")
    return root


def test_taxes_printed_on_their_own_recover_outside_the_stop_pool(tmp_path):
    """2026-11-23 (Frisco review): tax recoveries printed as their own line make taxes a pass-through of their own;
    the base-year efficiency and stop are fitted on the other recoverable lines."""
    from avm.engine import recoveries
    from avm.engine.run import value_loan

    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("tax_reimbursement", 228000), ("expense_reimbursement", 30000)])
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    rc = inp.recovery
    assert rc.pass_through == {"real_estate_taxes": pytest.approx(228000 / (300000 * 0.8))}
    assert rc.reimb_hist == 30000 and rc.rec_opex_hist == 300000  # insurance + utilities + repairs
    assert inp.base_period.recoveries == 258000  # the reported total keeps the tax recoveries
    assert recoveries.rec_opex_base(inp) == 300000
    res = value_loan(inp, sensitivities=False)
    pt = res.schedule.lines["recoveries_pass_through"]
    occ = res.schedule.lines["occupancy"]
    tax = res.schedule.lines["opex.real_estate_taxes"]
    assert pt[0] == pytest.approx(tax[0] * occ[0] * 0.95)
    assert all(r >= p for r, p in zip(res.schedule.lines["recoveries"], pt))


def test_a_statement_that_recovers_the_whole_pool_turns_a_base_year_default_net(tmp_path):
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("expense_reimbursement", 500000)], yaml_structure=False)
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.structure.value == "net" and inp.recovery.structure_basis == "statement"
    root = _office_root(tmp_path / "b", reimb=[("expense_reimbursement", 192000)], yaml_structure=False)
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.structure_basis != "statement"


def test_reimbursements_above_the_cap_say_the_pool_is_too_narrow(tmp_path):
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("expense_reimbursement", 600000)])
    _, flags = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert any(f.rule_code == "V-IN-24" and "too narrow" in f.message for f in flags)


def test_office_common_area_lines_default_recoverable():
    import yaml

    from avm.contracts import FieldCatalog, OperationsRow
    from avm.ingest.operations import apply_recoverable_defaults

    cat = FieldCatalog.from_yaml_dict(yaml.safe_load(
        (GOLDEN.parents[1] / "avm_data" / "reference" / "assumptions" / "field_catalog.yaml").read_text()))
    rows = [OperationsRow(period_start="2025-01-01", period_end="2025-12-31", period_type="actual", line_code=c,
                          line_label=c, section="opex", amount=1.0) for c in ("payroll", "janitorial", "other_opex",
                                                                               "general_admin", "management_fee")]
    got = {r.line_code.value: r.recoverable for r in apply_recoverable_defaults(rows, "office", cat)}
    assert got == {"payroll": True, "janitorial": True, "other_opex": True, "general_admin": False,
                   "management_fee": False}


def test_a_stated_blended_stop_is_dropped_when_taxes_recover_on_their_own():
    from avm.calibration.recovery import AppraisalRecoveryTerms
    from avm.contracts import LineCode
    from avm.ingest.calibration import _exclude

    t = AppraisalRecoveryTerms(stated_stop_psf=9.5)
    assert _exclude(t, (LineCode.POWER,)).stated_stop_psf == 9.5
    got = _exclude(t, (LineCode.REAL_ESTATE_TAXES,))
    assert got.stated_stop_psf is None and got.recoverable_by_line["real_estate_taxes"] is False


def test_tax_escalations_below_net_stay_in_the_pool(tmp_path):
    """Review (Fable): a low tax share is an escalation over a tax base, not a net pass-through; it stays in the pool
    on the stops and their reset."""
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("tax_reimbursement", 72000), ("expense_reimbursement", 30000)])
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.pass_through == {} and inp.recovery.reimb_hist == 102000
    assert inp.recovery.rec_opex_hist == 600000


def test_stated_gross_or_none_gets_no_tax_pass_through(tmp_path):
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("tax_reimbursement", 228000), ("expense_reimbursement", 30000)],
                        yaml_value="none")
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.pass_through == {}


def test_printed_tax_recoveries_override_a_non_recoverable_tax_flag(tmp_path):
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("tax_reimbursement", 228000), ("expense_reimbursement", 30000)],
                        unflag=("real_estate_taxes",))
    inp, flags = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert set(inp.recovery.pass_through) == {"real_estate_taxes"} and inp.recovery.reimb_hist == 30000
    assert any("taxes are recovered on their own" in f.message for f in flags)


def test_tax_recoveries_never_count_against_a_pool_without_taxes(tmp_path):
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("tax_reimbursement", 72000), ("expense_reimbursement", 30000)],
                        unflag=("real_estate_taxes",))
    inp, flags = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.pass_through == {} and inp.recovery.reimb_hist == 30000
    assert inp.recovery.rec_opex_hist == 300000
    assert any("left out of the calibration" in f.message for f in flags)


def test_net_switch_above_the_cap_needs_the_widest_pool_recovered(tmp_path):
    """Review (Fable): above 110% the pool may be too narrow; switch to net only when reimbursements still cover 85% of
    every fixed line."""
    golden = golden_office_input()
    root = _office_root(tmp_path, reimb=[("expense_reimbursement", 600000)], yaml_structure=False)
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.structure.value == "net"  # 600k / (640k x 0.8) = 117%
    root = _office_root(tmp_path / "b", reimb=[("expense_reimbursement", 350000)], yaml_structure=False,
                        unflag=("utilities", "repairs_maintenance"))
    inp, _ = assemble(root, "office_001", golden.assumptions, golden.ncreif)
    assert inp.recovery.structure_basis != "statement"  # 350k / (350k x 0.8) = 125%, but 350k / (640k x 0.8) = 68%


def test_run_setting_recoveries_at_the_t12_ratio(tmp_path):
    """2026-11-23, user: a run setting that projects recoveries at the trailing-12 recoveries / expenses ratio instead
    of the modeled structure.  One net pool of every fixed line; year-1 recoveries at the statement's occupancy are
    the statement's; no tenant terms or stops."""
    import yaml

    from avm.contracts import AppraisalExtract, Config, PropertyYaml
    from avm.engine import recoveries
    from avm.engine.run import value_loan
    from avm.ingest import build_engine_input, standardize
    from tests.ingest.helpers import LABEL, catalog, loan_row, manifest

    golden = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    b = root / "batches" / LABEL
    tables = {k: standardize(b / k / "office_001.csv", k, data_root=root, loan_id="office_001")
              for k in ("rent_roll", "operations")}
    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties/office_001/property.yaml").read_text()))
    ex = AppraisalExtract.model_validate(json.loads(
        (root / "properties/office_001/origination/appraisal_extract.json").read_text()))

    def build(ratio: bool):
        man = manifest().model_copy(update={"recoveries_t12_ratio": ratio})
        return build_engine_input(loan_row("office_001"), tables, py, ex, golden.assumptions, golden.ncreif, None,
                                  Config(), manifest=man, catalog=catalog())

    modeled, _ = build(False)
    assert modeled.input_hash == golden.input_hash  # the setting off changes nothing
    inp, flags = build(True)
    rc = inp.recovery
    assert rc.structure.value == "net" and rc.structure_basis == "t12_ratio" and inp.tenants == ()
    assert rc.efficiency == pytest.approx(192_000 / (640_000 * 0.80))
    assert recoveries.rec_opex_base(inp) == pytest.approx(sum(
        ln.statement_amount for ln in inp.opex_lines if ln.pct_of_egi is None))  # every fixed line
    assert recoveries.in_place(inp, 0.80) == pytest.approx(rc.efficiency * recoveries.rec_opex_base(inp) * 0.80)
    assert any("trailing-12 ratio" in f.message for f in flags if f.rule_code == "V-IN-24")
    res, res0 = value_loan(inp, sensitivities=False), value_loan(modeled, sensitivities=False)
    assert res.dcf.value != res0.dcf.value
    assert res.in_place.value == res0.in_place.value  # the direct cap capitalizes the statement NOI either way
