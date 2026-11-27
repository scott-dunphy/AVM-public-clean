"""Indexed appraisal market rent, as the batch wires it (plan 3.1-3.7, P3): the golden office appraisal, a synthetic
rent growth vintage in a temporary data root, and a synthetic MLA read.  No model call, no network."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

from avm.cli.batch import indexed_market_rents_for, market_rent_indexed_on, with_indexed_market_rents
from avm.contracts import AppraisalExtract, Config, Manifest, PropertyType
from avm.contracts.periods import quarters_between
from avm.contracts.enums import MarketRentSource
from avm.contracts.inputs import Assumptions
from avm.reference import rent_index as ri
from tests.conftest import GOLDEN_DIR


_QUARTERS = quarters_between(20243, 20263)
"""2024Q3 (the golden date of value, 2024-08-15) to 2026Q3 (the quarter before the analysis start 2026-10-01)."""


def _extract():
    return AppraisalExtract.model_validate(json.loads((GOLDEN_DIR / "office_001" / "appraisal_extract.json").read_text()))


def _env(root: Path, cfg: Config, manifest: Manifest):
    """A stand-in for the batch env with the rent index vintage resolved as ``resolve_rent_index`` resolves it."""
    try:
        v, err = ri.load_vintage(root, manifest.rent_index_vintage), None
    except ri.RentIndexError as e:
        v, err = None, str(e)
    return SimpleNamespace(root=root, cfg=cfg, manifest=manifest, rent_index=v, rent_index_error=err)


def _seed_vintage(root: Path, cbsa: str, quarters: tuple[int, ...], growth: float) -> None:
    rows = [ri.RentGrowthRow(property_type="office", geo_level="cbsa", geo_code=cbsa, cbsa_name=None, quarter=q,
                             rent_growth=growth, source="synthetic") for q in quarters]
    ri.store(root, "2026Q3", rows, source="synthetic", upload_name=None, upload_bytes=None,
             imported_at=datetime(2026, 11, 25))


def test_the_office_appraisal_figure_is_grown_by_the_stored_quarters_and_wired_as_a_leased_figure(tmp_path):
    ex = _extract()
    cbsa = "16984"
    _seed_vintage(tmp_path, cbsa, _QUARTERS, 0.01)  # synthetic growth, every quarter from the date of value (2024Q3)
    cfg = Config()
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3",
                   market_rent_from_appraisal=True)
    env = _env(tmp_path, cfg, man)
    assert market_rent_indexed_on(env) is True
    # the MLA read: one office column, $30.00 per SF per year (synthetic), on page 47
    mla = [{"name": "market_rent", "space_type": "office", "space_type_label": "Office", "value": "30.00",
            "unit": "usd_psf_year", "page": 47, "quote": "Office 30.00"}]
    lib = Assumptions.model_validate(json.loads((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())["assumptions"])
    py = SimpleNamespace(property_type=PropertyType.OFFICE)
    extract = SimpleNamespace(extract=ex)
    res = indexed_market_rents_for(env, extract, mla, lib, list(lib.unit_types), py, cbsa, date(2026, 9, 30), False, "sf")
    assert res.flags == () or all(f.code == "V-IN-53" for f in res.flags)  # no fallback reason
    assert set(res.values) == set(lib.unit_types)
    value, unit, basis = res.values["office"]
    assert unit == "usd_psf_year" and basis.base_value == 30.0
    assert value == 30.0 * basis.growth_factor
    assert basis.growth_factor == round(basis.growth_factor, 6)
    wired = with_indexed_market_rents(lib, res, "appraisal_extract.json")
    rent = wired.unit_types["office"].market_rent
    assert rent.prov.resolution_level == MarketRentSource.APPRAISAL_INDEXED.value and rent.value == value
    assert wired.market_rent_basis["office"] == basis


def test_no_index_on_file_and_no_mla_file_each_fall_back_with_v_in_51(tmp_path):
    from avm.ingest.market_rent import FLAG_NOT_USED

    ex = _extract()
    cfg = Config()
    man = Manifest(as_of_label="2026Q4", as_of=date(2026, 9, 30), ncreif_vintage="2026Q3", market_rent_from_appraisal=True)
    lib = Assumptions.model_validate(json.loads((GOLDEN_DIR / "office_001" / "engine_input.json").read_text())["assumptions"])
    py = SimpleNamespace(property_type=PropertyType.OFFICE)
    no_index = indexed_market_rents_for(_env(tmp_path, cfg, man), SimpleNamespace(extract=ex), (), lib, ["office"], py,
                                        "16984", date(2026, 9, 30), False, "sf")
    assert no_index.values == {} and all(f.code == FLAG_NOT_USED for f in no_index.flags)
    assert any("no rent growth index" in f.message for f in no_index.flags)
    assert with_indexed_market_rents(lib, no_index, None) is lib  # nothing used: the library object is unchanged

    _seed_vintage(tmp_path, "16984", _QUARTERS, 0.01)  # now an index, but a pre-2026-11-22 appraisal with no MLA file
    doc_mode = ex.model_copy(update={"market_rent": ()})  # document mode: the extract carries no market rent (plan F16)
    no_mla = indexed_market_rents_for(_env(tmp_path, cfg, man), SimpleNamespace(extract=doc_mode), (), lib,
                                      ["office"], py,
                                      "16984", date(2026, 9, 30), False, "sf")
    # no MLA read for this appraisal: no message and no change (2026-11-25 narrowing of finding 7); the library row stays
    assert no_mla.values == {} and no_mla.flags == ()
