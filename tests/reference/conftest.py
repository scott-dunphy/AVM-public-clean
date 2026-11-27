"""WP4 fixtures: fake property-type modules (WP2 is not imported) and synthetic data writers."""

from __future__ import annotations

import csv
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
SHIPPED_REF = REPO / "avm_data" / "reference"
SHARED = REPO / "tests" / "golden" / "_shared"

LIB_COLUMNS = (
    "property_type", "subtype", "cbsa_code", "state", "unit_type", "quality", "field", "year_index",
    "low", "base", "high", "unit", "source", "as_of", "source_quality", "notes",
)  # fmt: skip


def fake_module(key="office", ncreif_type="Office", ncreif_subtype=None, unit_types=("office",), required_fields=()):
    """Duck-typed stand-in for a ``PropertyTypeModule`` (only the attributes WP4 reads)."""
    return SimpleNamespace(
        key=key,
        ncreif_type=ncreif_type,
        ncreif_subtype=ncreif_subtype,
        unit_types=tuple(unit_types),
        required_fields=tuple(required_fields),
    )


@pytest.fixture
def office_module():
    return fake_module()


@pytest.fixture
def write_csv(tmp_path):
    """``write_csv(name, columns, rows)`` -> path; rows are dicts (missing keys blank)."""

    def _w(name, columns, rows):
        p = tmp_path / name
        with p.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(columns), lineterminator="\n")
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in columns})
        return p

    return _w


@pytest.fixture
def make_library(tmp_path, write_csv):
    """``make_library(rows, catalog_yaml)`` -> AssumptionLibrary on synthetic rows."""
    from avm.reference.library import AssumptionLibrary

    def _m(rows, catalog_text):
        defaults = {"source": "synthetic test row", "as_of": "2026-06-30", "source_quality": "3"}
        p = write_csv("assumptions.csv", LIB_COLUMNS, [{**defaults, **r} for r in rows])
        c = tmp_path / "field_catalog.yaml"
        c.write_text(catalog_text)
        return AssumptionLibrary.load(p, c)

    return _m


@pytest.fixture
def module_factory():
    """Factory for fake modules: ``module_factory(key=..., ncreif_type=..., ...)``."""
    return fake_module
