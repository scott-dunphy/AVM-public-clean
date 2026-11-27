"""Fixtures for WP9 tests: a data root in tmp_path holding the six golden loans as one batch.

Every file comes from ``tests/golden`` (synthetic data): the shared library,
field catalog and NCREIF series under ``reference/``, each loan's
property.yaml and reviewed appraisal extract under ``properties/``, and its
rent roll and operations under ``batches/2026Q3/``.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
SHARED = GOLDEN / "_shared"
LABEL = "2026Q3"
GOLDENS = ("office_001", "multifamily_001", "storage_001", "seniors_001", "datacenter_002", "mall_001")
FIXED_RUN_AT = datetime(2026, 11, 19, 12, 0, tzinfo=UTC)


def make_root(base: Path, loans: tuple[str, ...] = GOLDENS) -> Path:
    root = base / "avm_data"
    ref = root / "reference"
    (ref / "assumptions").mkdir(parents=True)
    (ref / "ncreif").mkdir(parents=True)
    shutil.copy(SHARED / "assumptions.csv", ref / "assumptions" / "assumptions.csv")
    shutil.copy(SHARED / "field_catalog.yaml", ref / "assumptions" / "field_catalog.yaml")
    shutil.copy(SHARED / "ncreif_series.csv", ref / "ncreif" / "ncreif_series.csv")
    b = root / "batches" / LABEL
    for sub in ("rent_roll", "operations"):
        (b / sub).mkdir(parents=True)
    shutil.copy(SHARED / "manifest.yaml", b / "manifest.yaml")
    lines = (SHARED / "loans.csv").read_text().splitlines()
    keep = [lines[0]] + [ln for ln in lines[1:] if ln.split(",", 1)[0] in loans]
    (b / "loans.csv").write_text("\n".join(keep) + "\n")
    for loan in loans:
        src = GOLDEN / loan
        shutil.copy(src / "rent_roll.csv", b / "rent_roll" / f"{loan}.csv")
        shutil.copy(src / "operations.csv", b / "operations" / f"{loan}.csv")
        p = root / "properties" / loan
        (p / "origination").mkdir(parents=True)
        shutil.copy(src / "property.yaml", p / "property.yaml")
        shutil.copy(src / "appraisal_extract.json", p / "origination" / "appraisal_extract.json")
    (root / "mappings").mkdir()
    return root


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def root(tmp_path) -> Path:
    return make_root(tmp_path)


@pytest.fixture
def clock():
    return lambda: FIXED_RUN_AT
