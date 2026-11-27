"""MLA v2 leasing profiles end to end on the synthetic golden office loan (plan 2026-11-26).

The a multi-category office loan's rent roll is client data and is not committed, so the E2E runs on ``office_001`` (synthetic):
two appraisal profiles matched by name, one unmatched suite (the space-type average) and the vacant suite.  Asserts:
toggles off change nothing; toggles on split the cohorts by profile, lay the printed terms over the library row, and
both modes value.  No model call.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

from avm.contracts import Config, quarter_of
from avm.contracts.config import MlaSettings
from avm.contracts.enums import SourceType
from avm.contracts.prepare import MlaAssignment, MlaProfile, MlaProposalV2, MlaTerm
from avm.engine.run import value_loan
from avm.reporting import portfolio_csv
from avm.engine.types import registry
from avm.ingest.assemble import property_facts
from avm.reference.library import resolve_with_flags
from avm.reference.ncreif import resolve_series
from tests.ingest.helpers import GOLDEN, assemble, make_data_root, manifest
from tests.integration.pipeline import _library, _store, build_input

LOAN = "office_001"


def _proposal() -> MlaProposalV2:
    pg = 154
    return MlaProposalV2(
        found=True,
        profiles=(
            MlaProfile(profile_id="P1", label="Office A", scope="suite", space_type="office", basis="dcf_input",
                       area_sf=20000, page=pg, quote="Office A"),
            MlaProfile(profile_id="P2", label="Office B", scope="suite", space_type="office", basis="dcf_input",
                       area_sf=15000, page=pg, quote="Office B"),
        ),
        terms=(
            MlaTerm(profile_id="P1", name="term_new_months", value=10, unit="years", page=pg, quote="10"),
            MlaTerm(profile_id="P1", name="term_renewal_months", value=5, unit="years", page=pg, quote="5"),
            MlaTerm(profile_id="P1", name="renewal_probability", value=0.7, unit="rate", page=pg, quote="70%"),
            MlaTerm(profile_id="P1", name="downtime_months", value=6, unit="months", page=pg, quote="6"),
            MlaTerm(profile_id="P1", name="lc_new", value=0.04, unit="rate", page=pg, quote="4%"),
            MlaTerm(profile_id="P2", name="term_new_months", value=5, unit="years", page=pg, quote="5"),
            MlaTerm(profile_id="P2", name="term_renewal_months", value=5, unit="years", page=pg, quote="5"),
            MlaTerm(profile_id="P2", name="renewal_probability", value=0.5, unit="rate", page=pg, quote="50%"),
            MlaTerm(profile_id="P2", name="downtime_months", value=12, unit="months", page=pg, quote="12"),
        ),
        assignments=(
            MlaAssignment(profile_id="P1", suite="S100", area_sf=20000, page=156, quote="S100 see Office A"),
            MlaAssignment(profile_id="P2", suite="S200", area_sf=15000, page=156, quote="S200 see Office B"),
        ),
    )


def _inputs(tmp: Path, cfg: Config, *, profiles=None, suites=None):
    """The golden's assembled input with the given leasing profile sets (none = the toggle off)."""
    man = manifest()
    src = GOLDEN / LOAN
    py = yaml.safe_load((src / "property.yaml").read_text())
    from avm.contracts import PropertyYaml

    pyo = PropertyYaml.model_validate(py)
    module = registry.get(pyo.property_type)
    lib = resolve_with_flags(property_facts(pyo), module, man.as_of, library=_library(),
                             unit_types=["office"], assumptions_as_of=man.assumptions_as_of)
    ex = json.loads((src / "appraisal_extract.json").read_text())
    from avm.contracts import AppraisalExtract

    sr = resolve_series(module, pyo.cbsa_code, quarter_of(AppraisalExtract.model_validate(ex).effective_date.value),
                        quarter_of(man.as_of), man.ncreif_vintage, cfg, store=_store(), geo=None,
                        subtype=module.ncreif_subtype)
    root = make_data_root(tmp, LOAN)
    a = lib.assumptions
    kw = {}
    if profiles is not None:
        a = a.model_copy(update={"leasing_profiles": profiles[0]})
        kw = {"leasing_profiles": profiles[0], "leasing_suite_profiles": suites}
    return assemble(root, LOAN, a, sr.series, cfg=cfg, **kw)[0]


def _profiles_for(tmp: Path, cfg: Config, mode: str):
    from avm.cli.batch import leasing_terms_for
    from avm.contracts.config import Config as C
    from avm.ingest.readers import load_manifest_yaml  # noqa: F401  (import check only)

    class _Env:
        pass

    env = _Env()
    env.batch_dir = tmp  # no mla_match.json here: the suites are matched in code
    env.rent_index = None
    env.cfg = cfg.model_copy(update={"mla": MlaSettings(leasing_terms_from_appraisal=True, mla_mode=mode)})
    from avm.contracts.files import RentRollRow
    from avm.contracts.enums import RentBasis

    rows = [RentRollRow(suite_id="S100", area_sf=20000, tenant_name="Alpha", unit_type="office",
                        rent_basis=RentBasis.PSF_YEAR, lease_exp=date(2029, 3, 31)),
            RentRollRow(suite_id="S200", area_sf=15000, tenant_name="Beta", unit_type="office",
                        rent_basis=RentBasis.TOTAL_MONTH, lease_exp=date(2031, 9, 30)),
            RentRollRow(suite_id="S300", area_sf=5000, tenant_name="Gamma", unit_type="office",
                        rent_basis=RentBasis.PSF_MONTH, lease_exp=date(2038, 12, 31)),
            RentRollRow(suite_id="S400", area_sf=10000, tenant_name="VACANT", unit_type="office",
                        rent_basis=RentBasis.PSF_YEAR)]
    from avm.contracts.inputs import Assumptions  # noqa: F401
    man = manifest()
    lib_a = resolve_with_flags(property_facts(_py()), registry.get(_py().property_type), man.as_of,
                               library=_library(), unit_types=["office"], assumptions_as_of=man.assumptions_as_of
                               ).assumptions
    profiles, info, suites, warns, _b = leasing_terms_for(env, _proposal(), lib_a, rows, date(2026, 1, 1), man.as_of, False,
                                                      loan_id=LOAN, property_type="office")
    return (profiles, info), suites


def _py():
    from avm.contracts import PropertyYaml

    return PropertyYaml.model_validate(yaml.safe_load((GOLDEN / LOAN / "property.yaml").read_text()))


def test_toggles_off_input_is_the_untouched_golden(tmp_path):
    cfg = Config()
    base, _ = build_input(tmp_path, LOAN, cfg)
    assert base.assumptions.leasing_profiles == {}
    assert all(c.leasing_profile is None for c in base.cohorts)
    assert "|m:" not in "".join(c.cohort_id for c in base.cohorts)


def test_by_suite_splits_cohorts_and_lays_the_terms_over_the_library(tmp_path):
    cfg = Config()
    (profiles, info), suites = _profiles_for(tmp_path, cfg, "by_suite")
    assert suites["S100"] == "P1" and suites["S200"] == "P2"
    assert suites["S300"] == "avg:office" and suites["S400"] == "avg:office"  # unmatched: the space-type average
    inp = _inputs(tmp_path / "on", cfg, profiles=(profiles, info), suites=suites)
    by = {c.suite_ids[0]: c for c in inp.cohorts if c.suite_ids}
    assert by["S100"].leasing_profile == "P1" and "|m:P1" in by["S100"].cohort_id
    assert by["S200"].leasing_profile == "P2"
    lp1 = inp.assumptions.leasing_profiles["P1"]
    assert lp1.term_new_months.value == 120 and lp1.term_renewal_months.value == 60
    assert lp1.renewal_probability.value == pytest.approx(0.7)
    assert lp1.downtime_months.value == 6
    assert lp1.lc_new.value == pytest.approx(0.04)
    assert inp.assumptions.leasing_profiles["P2"].downtime_months.value == 12
    assert inp.assumptions.leasing_profiles["P1"].lc_new.prov.source_type == SourceType.APPRAISAL
    assert portfolio_csv.valuation_row(value_loan(inp, sensitivities=False)).value_reconciled is not None


def test_average_mode_values_and_gives_every_office_suite_the_same_terms(tmp_path):
    cfg = Config()
    (profiles, info), suites = _profiles_for(tmp_path, cfg, "average")
    assert set(suites.values()) == {"avg:office"}
    inp = _inputs(tmp_path / "avg", cfg, profiles=(profiles, info), suites=suites)
    tn = {c.leasing_profile for c in inp.cohorts}
    assert tn == {"avg:office"}
    avg = inp.assumptions.leasing_profiles["avg:office"]
    # area-weighted renewal probability of the two profiles: (0.7 * 20000 + 0.5 * 15000) / 35000
    assert avg.renewal_probability.value == pytest.approx((0.7 * 20000 + 0.5 * 15000) / 35000)
    assert portfolio_csv.valuation_row(value_loan(inp, sensitivities=False)).value_reconciled is not None
