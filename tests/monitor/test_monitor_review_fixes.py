"""Monitor review fixes (2026-11-25): a single run's $/SF is not $/unit, a missing rent is not $0 a unit, and the
rating rounds half up."""

from __future__ import annotations

import json

from avm.monitor.detail import rent_unit_month, valuations
from avm.monitor.metrics import rating_for
from avm.store.db import Database
from avm.store.documents import LocalFolder


def test_rent_unit_month_is_blank_without_rent_or_units():
    assert rent_unit_month(None, 10) is None  # no printed rent: not $0
    assert rent_unit_month(120_000, None) is None
    assert rent_unit_month(120_000, 0) is None
    assert rent_unit_month(120_000, 10) == 1000.0


def test_rating_rounds_half_up():
    # points 5.5 is a total of 6.5: round() gave 6, the rule is 7; 6.5 is 7.5, which gave 8 either way
    assert rating_for(5.5) == 7
    assert rating_for(6.5) == 8
    assert rating_for(0) == 1
    assert rating_for(50) == 10


def test_single_run_has_no_per_sf_from_units(tmp_path):
    """A single run's 'quantity' is units for multifamily: no $/SF is derived from it."""
    loan, batch, run = "MF-1", "b1", "20251231T120000Z_r1"
    bridge = tmp_path / "batches" / batch / "single" / loan / run / "bridge"
    bridge.mkdir(parents=True)
    (bridge / f"{loan}.json").write_text(json.dumps({
        "meta": {"as_of": "2025-12-31"},
        "reconciliation": {"value_rounded": 6_000_000.0, "approaches": []},
        "in_place": {"quantity": 60, "noi_t12": 300_000.0},
        "flags": [],
    }))
    db = Database(tmp_path / "app.sqlite")
    runs = valuations(db, LocalFolder(tmp_path), loan)["runs"]
    assert len(runs) == 1 and runs[0]["quantity"] == 60
    assert runs[0].get("value_psf") is None  # not 6,000,000 / 60 = $100,000 a "SF"


def _single(tmp_path, loan, ptype):
    run = "20251231T120000Z_r1"
    bridge = tmp_path / "batches" / "b1" / "single" / loan / run / "bridge"
    bridge.mkdir(parents=True)
    inputs = {"property": {"property_type": ptype}} if ptype else {}
    (bridge / f"{loan}.json").write_text(json.dumps({
        "meta": {"as_of": "2025-12-31"}, "inputs": inputs,
        "reconciliation": {"value_rounded": 6_000_000.0, "approaches": []},
        "in_place": {"quantity": 60_000, "noi_t12": 300_000.0},
        "flags": [],
    }))
    return valuations(Database(tmp_path / "app.sqlite"), LocalFolder(tmp_path), loan)["runs"][0]


def test_single_run_of_an_sf_kernel_type_has_its_value_per_sf(tmp_path):
    """Review 2026-11-25 regression: the $/SF of a single office run is value over its SF (the fallback was dropped)."""
    run = _single(tmp_path, "OFF-1", "office")
    assert run["value_psf"] == 100.0  # 6,000,000 / 60,000 SF


def test_single_run_of_a_unit_kernel_type_has_no_per_sf(tmp_path):
    run = _single(tmp_path, "MF-2", "multifamily")
    assert run.get("value_psf") is None
