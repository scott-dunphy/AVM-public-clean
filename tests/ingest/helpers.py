"""Shared helpers for WP5 tests: build a data-root layout from a golden loan and assemble it."""

from __future__ import annotations

import csv
import json
import shutil
from datetime import date
from pathlib import Path

import yaml

from avm.contracts import (
    AppraisalExtract,
    Assumptions,
    Config,
    EngineInput,
    FieldCatalog,
    IndexSeries,
    LoanRow,
    Manifest,
    PropertyYaml,
)
from avm.ingest import build_engine_input, standardize

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
SHARED = GOLDEN / "_shared"
LABEL = "2026Q3"


def make_data_root(tmp: Path, loan_id: str) -> Path:
    """``avm_data`` layout for one golden loan (rent roll, operations, property.yaml, extract)."""
    root = tmp / "avm_data"
    src = GOLDEN / loan_id
    b = root / "batches" / LABEL
    for sub in ("rent_roll", "operations"):
        (b / sub).mkdir(parents=True, exist_ok=True)
    shutil.copy(src / "rent_roll.csv", b / "rent_roll" / f"{loan_id}.csv")
    shutil.copy(src / "operations.csv", b / "operations" / f"{loan_id}.csv")
    shutil.copy(SHARED / "manifest.yaml", b / "manifest.yaml")
    shutil.copy(SHARED / "loans.csv", b / "loans.csv")
    p = root / "properties" / loan_id / "origination"
    p.mkdir(parents=True, exist_ok=True)
    shutil.copy(src / "property.yaml", root / "properties" / loan_id / "property.yaml")
    shutil.copy(src / "appraisal_extract.json", p / "appraisal_extract.json")
    (root / "mappings").mkdir(exist_ok=True)
    return root


def loan_row(loan_id: str) -> LoanRow:
    with (SHARED / "loans.csv").open(newline="") as f:
        return next(LoanRow.model_validate(r) for r in csv.DictReader(f) if r["loan_id"] == loan_id)


def manifest() -> Manifest:
    return Manifest.model_validate(yaml.safe_load((SHARED / "manifest.yaml").read_text()))


def catalog() -> FieldCatalog:
    return FieldCatalog.from_yaml_dict(yaml.safe_load((SHARED / "field_catalog.yaml").read_text()))


def golden_office_input() -> EngineInput:
    return EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())


def assemble(root: Path, loan_id: str, assumptions: Assumptions, series: IndexSeries | None, *, overrides=None,
             cfg: Config | None = None, provider=None, **kw):
    """Standardize the loan's files and build its EngineInput (no provider is ever passed to ingest)."""
    b = root / "batches" / LABEL
    tables = {
        "rent_roll": standardize(b / "rent_roll" / f"{loan_id}.csv", "rent_roll", data_root=root, loan_id=loan_id),
        "operations": standardize(b / "operations" / f"{loan_id}.csv", "operations", data_root=root, loan_id=loan_id),
    }
    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / loan_id / "property.yaml").read_text()))
    ex = AppraisalExtract.model_validate(json.loads((root / "properties" / loan_id / "origination" / "appraisal_extract.json").read_text()))
    if "rent_schedule" not in kw:  # rent_schedule/{loan_id}.json beside the rent roll, as the batch reads it
        from avm.cli.batch import load_rent_schedule

        kw["rent_schedule"] = load_rent_schedule(b, loan_id)
    return build_engine_input(loan_row(loan_id), tables, py, ex, assumptions, series, overrides, cfg or Config(), manifest=manifest(),
                              catalog=catalog(), **kw)


AS_OF = date(2026, 9, 30)
