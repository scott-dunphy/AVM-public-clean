"""MLA v2 end to end on a SYNTHETIC multi-category office loan (plan 2026-11-26; lead decision 1).

The rent roll keeps the reference property's suite ids and areas with invented tenants; the appraisal read
(``fixtures/office_categories_synthetic/appraisal_mla_v2.json``) keeps the appraisal's category structure (ten profiles, term
years, months vacant, TI, LC, renewal probability) with invented rents.  MetIQ's match rows are in
``mla_match.json``.  No model call.  The workbook recalc assert is added by the workbook owner.
"""

from __future__ import annotations

import csv
import json
import math
import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml

from avm.cli.batch import leasing_terms_for
from avm.contracts import AppraisalExtract, Config, PropertyYaml, quarter_of
from avm.contracts.config import MlaSettings
from avm.contracts.enums import RentBasis
from avm.contracts.files import RentRollRow
from avm.contracts.periods import analysis_start_for
from avm.engine.run import value_loan
from avm.engine.types import registry
from avm.ingest.assemble import property_facts
from avm.ingest.mla import parse_stored
from avm.reference.library import growth_factor, resolve_with_flags
from avm.reference.ncreif import resolve_series
from avm.reporting import portfolio_csv
from tests.ingest.helpers import GOLDEN, LABEL, assemble, make_data_root, manifest
from tests.integration.pipeline import _library, _store

FIX = Path(__file__).parent / "fixtures" / "office_categories_synthetic"
LOAN = "office_001"


class _Env:
    def __init__(self, root: Path, cfg: Config, mode: str):
        self.batch_dir = root / "batches" / LABEL
        self.rent_index = None
        self.cfg = cfg.model_copy(update={"mla": MlaSettings(leasing_terms_from_appraisal=True, mla_mode=mode)})


@pytest.fixture()
def root(tmp_path):
    r = make_data_root(tmp_path, LOAN)
    b = r / "batches" / LABEL
    shutil.copy(FIX / "rent_roll.csv", b / "rent_roll" / f"{LOAN}.csv")
    (b / "standardized" / LOAN).mkdir(parents=True, exist_ok=True)
    shutil.copy(FIX / "mla_match.json", b / "standardized" / LOAN / "mla_match.json")
    prop = yaml.safe_load((r / "properties" / LOAN / "property.yaml").read_text())
    prop["nra_sf"] = 55055  # the synthetic rent roll's total area
    (r / "properties" / LOAN / "property.yaml").write_text(yaml.safe_dump(prop))
    return r


def _rent_roll_rows() -> list[RentRollRow]:
    out = []
    with (FIX / "rent_roll.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            vac = r["tenant_name"] == "VACANT"
            out.append(RentRollRow(suite_id=r["suite_id"], area_sf=float(r["area_sf"]),
                                   tenant_name=None if vac else r["tenant_name"], unit_type=r["unit_type"],
                                   rent_basis=RentBasis.PSF_YEAR,
                                   rent_psf=None if vac else float(r["rent_psf"])))
    return out


def _lib_and_series(root: Path, cfg: Config):
    man = manifest()
    pyo = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / LOAN / "property.yaml").read_text()))
    module = registry.get(pyo.property_type)
    lib = resolve_with_flags(property_facts(pyo), module, man.as_of, library=_library(), unit_types=["office"],
                             assumptions_as_of=man.assumptions_as_of)
    ex = AppraisalExtract.model_validate(json.loads((root / "properties" / LOAN / "origination" /
                                                     "appraisal_extract.json").read_text()))
    sr = resolve_series(module, pyo.cbsa_code, quarter_of(ex.effective_date.value), quarter_of(man.as_of),
                        man.ncreif_vintage, cfg, store=_store(), geo=None, subtype=module.ncreif_subtype)
    return lib.assumptions, sr.series, ex.effective_date.value, man


def _leasing(root: Path, cfg: Config, mode: str, lib_a, d0, as_of, rent_on: bool = True):
    prop = parse_stored(json.loads((FIX / "appraisal_mla_v2.json").read_text()))
    assert prop is not None and len(prop.profiles) == 10
    return leasing_terms_for(_Env(root, cfg, mode), prop, lib_a, _rent_roll_rows(), d0, as_of, rent_on, loan_id=LOAN,
                             property_type="office")[:4]


def _inputs(root: Path, cfg: Config, lib_a, series, profiles, info, suites):
    a = lib_a.model_copy(update={"leasing_profiles": profiles, "leasing_profile_info": info}) if profiles else lib_a
    kw = {"leasing_profiles": profiles or None, "leasing_suite_profiles": suites or None}
    return assemble(root, LOAN, a, series, cfg=cfg, **kw)[0]


def test_toggles_off_is_the_same_input_as_no_leasing_arguments(root):
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    plain = assemble(root, LOAN, lib_a, series, cfg=cfg)[0]  # the batch's call without any leasing argument
    off = _inputs(root, cfg, lib_a, series, {}, {}, {})
    assert off.assumptions.leasing_profiles == {}
    assert all(c.leasing_profile is None for c in off.cohorts)
    assert off.input_hash == plain.input_hash


def test_by_suite_matches_every_suite_and_warns(root):
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    profiles, info, suites, warns = _leasing(root, cfg, "by_suite", lib_a, d0, man.as_of)
    assert suites["101"] == "P1" and suites["102"] == "P2" and suites["202"] == "P4" and suites["205"] == "P4"
    assert suites["3/4"] == "P6" and suites["410"] == "P6"  # MetIQ row: inferred, the vacant 410 by its named floor
    assert suites["BSMT"] == "P10"
    assert suites["BSMT-B"] == "avg:office"  # unmatched: the space-type average (user rule)
    codes = {c for c, _m in warns}
    assert {"V-IN-55", "V-IN-56", "V-IN-57"} <= codes
    assert any("BSMT-B" in m for c, m in warns if c == "V-IN-55")
    assert any("vacant_ti_new" in m for c, m in warns if c == "V-IN-57")
    assert any("3/4" in m for c, m in warns if c == "V-IN-56")

    inp = _inputs(root, cfg, lib_a, series, profiles, info, suites)
    by = {c.suite_ids[0]: c for c in inp.cohorts}
    assert by["101"].leasing_profile == "P1" and "|m:P1" in by["101"].cohort_id
    assert by["BSMT-B"].leasing_profile == "avg:office"
    p1 = inp.assumptions.leasing_profiles["P1"]
    assert p1.term_new_months.value == 120 and p1.term_renewal_months.value == 60
    assert p1.renewal_probability.value == pytest.approx(0.7)
    assert p1.downtime_months.value == 6
    assert p1.ti_new.value == pytest.approx(10.0)
    # rent: the profile's printed rent grown by the library growth (no rent index on this test's env)
    g = growth_factor(lib_a.market_rent_growth, d0, analysis_start_for(man.as_of))
    assert p1.market_rent.value == pytest.approx(28.00 * g)
    # P2's stepped LC (6% years 1-5, 3% years 6-10) on a 5-year term: only years 1-5 are in the term, so 6%
    assert inp.assumptions.leasing_profiles["P2"].lc_new.value == pytest.approx(0.06)
    assert math.isfinite(portfolio_csv.valuation_row(value_loan(inp, sensitivities=False)).value_reconciled)


def test_average_mode_gives_every_office_suite_the_same_terms(root):
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    profiles, info, suites, warns = _leasing(root, cfg, "average", lib_a, d0, man.as_of)
    assert set(suites.values()) == {"avg:office"}
    inp = _inputs(root, cfg, lib_a, series, profiles, info, suites)
    assert {c.leasing_profile for c in inp.cohorts} == {"avg:office"}
    rents = {round(inp.assumptions.leasing_profiles["avg:office"].market_rent.value, 6)}
    assert len(rents) == 1
    g = growth_factor(lib_a.market_rent_growth, d0, analysis_start_for(man.as_of))
    prop = parse_stored(json.loads((FIX / "appraisal_mla_v2.json").read_text()))
    rent_vals = [t.value for t in prop.terms if t.name == "market_rent"]
    assert inp.assumptions.leasing_profiles["avg:office"].market_rent.value == pytest.approx(
        (sum(rent_vals) / len(rent_vals)) * g)  # simple average: no areas printed on the profiles
    assert math.isfinite(portfolio_csv.valuation_row(value_loan(inp, sensitivities=False)).value_reconciled)


def test_both_modes_value_differently_on_the_same_loan(root):
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    vals = {}
    for mode in ("by_suite", "average"):
        profiles, info, suites, _w = _leasing(root, cfg, mode, lib_a, d0, man.as_of)
        inp = _inputs(root, cfg, lib_a, series, profiles, info, suites)
        vals[mode] = portfolio_csv.valuation_row(value_loan(inp, sensitivities=False)).value_reconciled
    assert vals["by_suite"] != vals["average"]


def test_profile_market_rents_have_a_basis_entry_keyed_lp(root):
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    out = leasing_terms_for(_Env(root, cfg, "by_suite"), parse_stored(json.loads((FIX / "appraisal_mla_v2.json").read_text())),
                            lib_a, _rent_roll_rows(), d0, man.as_of, True, loan_id=LOAN, property_type="office")
    bases = out[4]
    assert "lp:P1" in bases and "lp:avg:office" in bases
    b = bases["lp:P1"]
    assert b.base_value == pytest.approx(28.00) and b.base_date == d0
    assert b.growth_factor == pytest.approx(growth_factor(lib_a.market_rent_growth, d0, analysis_start_for(man.as_of)), rel=1e-5)
    assert b.series_source == "library market_rent_growth" and b.locator == "page 154"


def test_matched_suite_whose_profile_has_no_usable_rent_takes_the_space_type_average(root):
    """2026-11-27 (user): a matched profile with no usable market rent (a text rent left out, or none printed) takes
    its space type's appraisal average, not the library row, and V-IN-55 says which suites and why."""
    cfg = Config()
    lib_a, series, d0, man = _lib_and_series(root, cfg)
    prop = parse_stored(json.loads((FIX / "appraisal_mla_v2.json").read_text()))
    prop = prop.model_copy(update={"terms": tuple(t for t in prop.terms
                                                  if not (t.profile_id == "P1" and t.name == "market_rent"))})
    profiles, info, suites, warns = leasing_terms_for(_Env(root, cfg, "by_suite"), prop, lib_a, _rent_roll_rows(), d0,
                                                      man.as_of, True, loan_id=LOAN, property_type="office")[:4]
    assert suites["101"] == "avg:office"
    assert suites["102"] == "P2"  # a profile with its rent is untouched
    assert any(c == "V-IN-59" and "101" in m and "no usable market rent" in m for c, m in warns)
