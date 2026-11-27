"""The index vintage is a label: it is shown in the workbook but does not change an input's hash (MARKET_RENT_PLAN 3.4)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from avm.contracts.inputs import EngineInput, MarketRentBasis

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "office_001" / "engine_input.json"


def _basis(vintage: str | None) -> MarketRentBasis:
    return MarketRentBasis(base_value=30.0, base_unit="usd_psf_year", base_date=date(2025, 1, 1),
                           growth_to=date(2026, 9, 30), growth_factor=1.05, series_source="upload", cut="office",
                           rent_index_vintage=vintage)


def _with(vintage: str | None) -> EngineInput:
    d = json.loads(GOLDEN.read_text())
    d.pop("input_hash")
    d["assumptions"]["market_rent_basis"] = {"office": _basis(vintage).model_dump(mode="json")}
    return EngineInput.model_validate(d)


def test_vintage_label_does_not_change_the_hash():
    a, b = _with("2026Q3"), _with("2026Q4")
    assert a.assumptions.market_rent_basis["office"].rent_index_vintage == "2026Q3"  # still on the basis, so the workbook shows it
    assert a.input_hash == b.input_hash


def test_factor_change_still_changes_the_hash():
    a = _with("2026Q3")
    d = json.loads(a.model_dump_json())
    d.pop("input_hash")
    d["assumptions"]["market_rent_basis"]["office"]["growth_factor"] = 1.10
    assert EngineInput.model_validate(d).input_hash != a.input_hash


def test_golden_input_hash_unchanged():
    d = json.loads(GOLDEN.read_text())
    assert EngineInput.model_validate({k: v for k, v in d.items() if k != "input_hash"}).input_hash == d["input_hash"]
