"""Raw golden files -> WP4 reference -> WP5 ingest/assemble -> EngineInput (I1 end-to-end path).

Mirrors A.3 steps a-f for one golden loan with the synthetic ``tests/golden/_shared``
library and NCREIF series (no stubs, no pre-assembled inputs).  WP9 will own
the batch version of this in ``avm.cli``.
"""

from __future__ import annotations

import csv
import json
from functools import lru_cache
from pathlib import Path

import yaml

from avm.contracts import AppraisalExtract, Config, EngineInput, PropertyYaml, ValidationFlag, quarter_of
from avm.engine.types import registry
from avm.ingest.assemble import property_facts
from avm.reference.library import AssumptionLibrary, resolve_with_flags
from avm.reference.ncreif import NcreifStore, resolve_series
from tests.ingest.helpers import GOLDEN, SHARED, assemble, make_data_root, manifest

GOLDENS = ("office_001", "multifamily_001", "storage_001", "seniors_001", "datacenter_002", "mall_001")


@lru_cache(maxsize=1)
def _library() -> AssumptionLibrary:
    return AssumptionLibrary.load(SHARED / "assumptions.csv", SHARED / "field_catalog.yaml")


@lru_cache(maxsize=1)
def _store() -> NcreifStore:
    return NcreifStore.load(SHARED / "ncreif_series.csv")


def build_input(tmp: Path, loan_id: str, cfg: Config | None = None) -> tuple[EngineInput, list[ValidationFlag]]:
    """Assemble ``loan_id`` from its raw golden files."""
    man = manifest()
    src = GOLDEN / loan_id
    py = PropertyYaml.model_validate(yaml.safe_load((src / "property.yaml").read_text()))
    ex = AppraisalExtract.model_validate(json.loads((src / "appraisal_extract.json").read_text()))
    module = registry.get(py.property_type)
    with (src / "rent_roll.csv").open(newline="") as f:
        uts = sorted({r["unit_type"] for r in csv.DictReader(f) if r.get("unit_type")}) or None
    lib = resolve_with_flags(property_facts(py), module, man.as_of, library=_library(), unit_types=uts,
                             assumptions_as_of=man.assumptions_as_of)  # fmt: skip
    sr = resolve_series(module, py.cbsa_code, quarter_of(ex.effective_date.value), quarter_of(man.as_of), man.ncreif_vintage,
                        cfg or Config(), store=_store(), geo=None, subtype=module.ncreif_subtype)  # fmt: skip
    root = make_data_root(tmp, loan_id)
    return assemble(root, loan_id, lib.assumptions, sr.series, cfg=cfg)
