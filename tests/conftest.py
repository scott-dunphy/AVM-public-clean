"""Shared test fixtures: paths and loaders for the WP0 golden loans (tests/golden/)."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_DIR = REPO_ROOT / "tests" / "golden"
SHARED_DIR = GOLDEN_DIR / "_shared"
GOLDEN_LOANS = ("office_001", "multifamily_001", "storage_001", "seniors_001", "datacenter_002", "mall_001")
LEASED_GOLDENS = ("office_001", "datacenter_002", "mall_001")
UNIT_GOLDENS = ("multifamily_001", "storage_001", "seniors_001")


def read_csv(path: Path) -> list[dict[str, str]]:
    """Rows of a CSV file as dicts of strings."""
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def read_yaml(path: Path):
    """Parsed YAML document."""
    with path.open() as f:
        return yaml.safe_load(f)


def read_json(path: Path):
    """Parsed JSON document."""
    with path.open() as f:
        return json.load(f)


@pytest.fixture(scope="session")
def golden_dir() -> Path:
    """Root of the golden loan folders."""
    return GOLDEN_DIR


@pytest.fixture(scope="session")
def office_engine_input_text() -> str:
    """Raw text of tests/golden/office_001/engine_input.json."""
    return (GOLDEN_DIR / "office_001" / "engine_input.json").read_text()


@pytest.fixture(scope="session")
def office_engine_input(office_engine_input_text):
    """The office golden EngineInput."""
    from avm.contracts import EngineInput

    return EngineInput.model_validate_json(office_engine_input_text)


@pytest.fixture(scope="session")
def sample_result_text() -> str:
    """Raw text of tests/golden/office_001/sample_result.json (not engine truth)."""
    return (GOLDEN_DIR / "office_001" / "sample_result.json").read_text()
