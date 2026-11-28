"""A hotel loan package through the whole batch (2026-11-27): imported, valued on the hotel section's room revenue,
written to the workbook and the valuations file; a hotel without its inputs is flagged and not valued.  Synthetic data."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from avm.cli.batch import run_batch
from avm.contracts import EngineInput
from avm.ingest.package import import_package
from tests.cli.conftest import GOLDEN, LABEL, make_root
from tests.ingest import hotel_fixtures as hx


def _root(tmp_path, *, loans=(), library_skip=()) -> Path:
    root = make_root(tmp_path, loans=loans)
    with (root / "reference" / "assumptions" / "assumptions.csv").open("a") as f:
        f.write(hx.hotel_library_rows(skip=library_skip))
    return root


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _run(root, clock, pkg=None):
    import_package(root, LABEL, json.dumps(pkg or hx.hotel_package()), today=date(2026, 11, 27))
    rep = run_batch(root, LABEL, clock=clock)
    out = root / "batches" / LABEL / "output"
    rows = {r["loan_id"]: r for r in _csv(out / "valuations.csv")}
    flags = [r for r in _csv(out / "validation.csv") if r["loan_id"] == hx.LOAN]
    return rep, out, rows, flags


def test_a_hotel_package_is_valued_on_the_hotel_sections_room_revenue(tmp_path, clock):
    root = _root(tmp_path)
    _, out, rows, flags = _run(root, clock)
    assert (out / "errors.log").read_text() == ""
    row = rows[hx.LOAN]
    assert row["status"] in ("OK", "OK_WITH_WARNINGS") and row["property_type"] == "hotel"
    assert float(row["value_dcf"]) > 0 and float(row["value_cap"]) > 0 and float(row["value_reconciled"]) > 0
    assert float(row["weight_dcf"]) == pytest.approx(0.55) and float(row["weight_cap"]) == pytest.approx(0.45)
    assert float(row["occupancy"]) == pytest.approx(hx.OCC)  # room-night occupancy
    assert float(row["noi_t12"]) == pytest.approx(hx.NOI)
    assert row.get("value_psf", "") == ""  # square feet unknown: no value per SF, and none per key count
    assert (out / "bridge" / f"{hx.LOAN}.xlsx").exists()  # the workbook is written with square feet unknown
    inp = EngineInput.model_validate_json((out / "engine_input" / f"{hx.LOAN}.json").read_text())
    (unit,) = inp.unit_mix
    assert (unit.unit_type, unit.units, unit.occupancy_rate) == ("hotel_keys", hx.KEYS, hx.OCC)
    assert unit.in_place_monthly == pytest.approx(hx.ADR * 365 / 12)
    assert inp.property.nra_sf is None and inp.property.unit_count == hx.KEYS
    assert inp.rent_roll == () and inp.cohorts == () and inp.tenants == ()
    doc = json.loads((out / "bridge" / f"{hx.LOAN}.json").read_text())
    lines = doc["schedule"]["lines"]
    assert lines["base_rent"][0] == pytest.approx(hx.KEYS * lines["occupancy"][0] * hx.ADR * 365)
    assert not any(lines["ti"]) and not any(lines["lc"]) and not any(lines["free_rent"])
    assert lines["reserves"][0] == pytest.approx(hx.FFE, rel=0.04)
    assert not {f["rule_code"] for f in flags} & {"V-IN-60", "V-IN-61", "V-IN-62", "V-IN-63", "V-IN-64", "V-IN-65"}


def test_a_hotel_missing_a_required_input_is_flagged_and_not_valued(tmp_path, clock):
    pkg = hx.hotel_package()
    del pkg["hotel"]["periods"][0]["adr"], pkg["hotel"]["periods"][0]["rooms_sold"]
    _, out, rows, flags = _run(_root(tmp_path), clock, pkg)
    row = rows[hx.LOAN]
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"] and not row["value_dcf"]
    assert not (out / "bridge" / f"{hx.LOAN}.xlsx").exists()
    hit = [f for f in flags if f["rule_code"] == "V-IN-60"]
    assert hit and hit[0]["severity"] == "fail" and "no ADR" in hit[0]["message"]


def test_a_hotel_classified_without_a_hotel_section_is_not_valued(tmp_path, clock):
    """A hotel whose inputs were written without the section (a document prepare, an older import): V-IN-60."""
    root = _root(tmp_path)
    import_package(root, LABEL, json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    (root / "batches" / LABEL / "hotel" / f"{hx.LOAN}.json").unlink()
    run_batch(root, LABEL, clock=clock)
    out = root / "batches" / LABEL / "output"
    (row,) = [r for r in _csv(out / "valuations.csv") if r["loan_id"] == hx.LOAN]
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"]
    assert any(f["rule_code"] == "V-IN-60" for f in _csv(out / "validation.csv"))


def test_review_flags_leave_the_hotel_valued_and_pending_sign_off(tmp_path, clock):
    pkg = hx.hotel_package()
    del pkg["hotel"]["periods"][0]["ffe_reserve"]
    _, out, rows, flags = _run(_root(tmp_path), clock, pkg)
    assert float(rows[hx.LOAN]["value_reconciled"]) > 0
    assert any(f["rule_code"] == "V-IN-64" and f["severity"] == "warn" for f in flags)
    doc = json.loads((out / "bridge" / f"{hx.LOAN}.json").read_text())
    assert doc["meta"]["review_status"] == "NEEDS_REVIEW"
    assert any(s["rule_code"] == "V-IN-64" for s in doc["meta"]["serious_flags"])


def test_a_leased_loan_beside_a_hotel_keeps_its_input_hash(tmp_path, clock):
    root = _root(tmp_path, loans=("office_001",))
    rep, _, rows, _ = _run(root, clock)
    golden = EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())
    by = {o.loan_id: o for o in rep.outcomes}
    assert by["office_001"].input_hash == golden.input_hash
    assert rows["office_001"]["status"] in ("OK", "OK_WITH_WARNINGS") and rows[hx.LOAN]["value_reconciled"]


# ---------------------------------------------------------------- with an appraisal


def _fig(v, quote="as printed"):
    return {"value": v, "page": 5, "quote": quote}


def _appraisal(nra: float | None) -> dict:
    app = {"effective_date": _fig("2024-06-30"), "appraiser": _fig("Test Appraisers"), "value_as_is": _fig(50_000_000),
           "cap_rate": _fig(0.08), "noi": _fig(4_000_000), "noi_basis": "year1_dcf", "vacancy_pct": _fig(0.22),
           "occupancy": _fig(0.78)}
    if nra is not None:
        app["nra_sf"] = _fig(nra)
    return app


@pytest.mark.parametrize("nra", [140_000, None])
def test_a_clean_hotel_with_an_appraisal_is_final_with_or_without_square_feet(tmp_path, clock, nra):
    from avm.cli.offline import approve_extract

    root = _root(tmp_path)
    pkg = hx.hotel_package(appraisal=_appraisal(nra))
    if nra is not None:
        pkg["property"]["nra_sf"] = nra
    res = import_package(root, LABEL, json.dumps(pkg), approve_extract=approve_extract, today=date(2026, 11, 27))
    assert res.warnings == []
    run_batch(root, LABEL, clock=clock)
    out = root / "batches" / LABEL / "output"
    assert (out / "errors.log").read_text() == ""
    (row,) = [r for r in _csv(out / "valuations.csv") if r["loan_id"] == hx.LOAN]
    assert float(row["value_reconciled"]) > 0 and row["n_fail"] == "0"
    assert float(row["weight_index"]) == 0.0  # no hotel index approach, and its absence is not a failed approach
    doc = json.loads((out / "bridge" / f"{hx.LOAN}.json").read_text())
    assert doc["meta"]["review_status"] == "FINAL"
    inp = EngineInput.model_validate_json((out / "engine_input" / f"{hx.LOAN}.json").read_text())
    assert inp.origination is not None and inp.origination.quantity == hx.KEYS  # per key, never per square foot
    assert inp.property.nra_sf == nra and inp.property.unit_count == hx.KEYS
    if nra is None:
        assert row.get("value_psf", "") == ""
    else:
        assert float(row["value_psf"]) == pytest.approx(float(row["value_reconciled_unrounded"]) / nra, rel=1e-3)
    flags = {f["rule_code"] for f in _csv(out / "validation.csv") if f["loan_id"] == hx.LOAN}
    assert not flags & {"V-IN-30", "V-APP-01", "V-IN-60", "V-IN-61", "V-IN-62", "V-IN-63", "V-IN-64", "V-IN-65"}


# ---------------------------------------------------------------- the review loans' path: "other" then hotel


def _as_other() -> dict:
    """The loan as it was first packaged: type ``other``, the room count in the square feet, a placeholder lease row."""
    pkg = hx.hotel_package()
    del pkg["hotel"]
    pkg["property"].update(property_type="other", nra_sf=hx.KEYS)
    pkg["rent_roll"] = [{"suite_id": "1", "tenant_name": "Hotel operator", "area_sf": hx.KEYS, "rent_basis": "total_year",
                         "lease_start": "2015-01-01", "lease_exp": "2026-10-31"}]
    return pkg


def test_reimporting_an_other_loan_as_a_hotel_and_back(tmp_path, clock):
    root = _root(tmp_path)
    b = root / "batches" / LABEL
    first = import_package(root, LABEL, json.dumps(_as_other()), today=date(2026, 11, 27))
    assert (b / "rent_roll" / f"{hx.LOAN}.csv").exists() and not (b / "hotel" / f"{hx.LOAN}.json").exists()
    assert "other" in [r["property_type"] for r in _csv(b / "loans.csv") if r["loan_id"] == hx.LOAN]

    # the same loan again, now a hotel: the old rent roll stays on disk, is named in a warning, and is not used
    second = import_package(root, LABEL, json.dumps(hx.hotel_package()), today=date(2026, 11, 27))
    assert any("not used for a hotel" in w for w in second.warnings)
    assert [r["property_type"] for r in _csv(b / "loans.csv") if r["loan_id"] == hx.LOAN] == ["hotel"]
    run_batch(root, LABEL, clock=clock)
    out = b / "output"
    (row,) = [r for r in _csv(out / "valuations.csv") if r["loan_id"] == hx.LOAN]
    assert row["property_type"] == "hotel" and float(row["value_reconciled"]) > 0
    inp = EngineInput.model_validate_json((out / "engine_input" / f"{hx.LOAN}.json").read_text())
    assert inp.rent_roll == () and inp.cohorts == () and inp.unit_mix[0].units == hx.KEYS
    assert inp.property.nra_sf is None  # the 185 "square feet" of the first package are gone
    doc = json.loads((out / "bridge" / f"{hx.LOAN}.json").read_text())
    assert not any(doc["schedule"]["lines"]["ti"]) and not any(doc["schedule"]["lines"]["lc"])
    warn = [f for f in _csv(out / "validation.csv") if f["rule_code"] == "V-IN-61"]
    assert warn and warn[0]["severity"] == "warn" and "not used" in warn[0]["message"]
    hotel_hash = inp.input_hash

    # and back to the first package: its files are replaced (not refused as hand edits); the hotel file is not read
    third = import_package(root, LABEL, json.dumps(_as_other()), today=date(2026, 11, 27))
    assert {w["path"] for w in third.written} >= {w["path"] for w in first.written}
    assert [r["property_type"] for r in _csv(b / "loans.csv") if r["loan_id"] == hx.LOAN] == ["other"]
    assert (b / "hotel" / f"{hx.LOAN}.json").exists()  # left on disk; only a hotel reads it
    from avm.contracts import PropertyYaml
    import yaml

    py = PropertyYaml.model_validate(yaml.safe_load((root / "properties" / hx.LOAN / "property.yaml").read_text()))
    assert py.property_type.value == "other" and py.nra_sf == hx.KEYS
    # the hotel run's stored engine input is the hotel's still: a re-import changes no earlier run's files
    again = EngineInput.model_validate_json((out / "engine_input" / f"{hx.LOAN}.json").read_text())
    assert again.input_hash == hotel_hash


# ---------------------------------------------------------------- failures and the library, through the batch


def _only(root, clock, pkg):
    import_package(root, LABEL, json.dumps(pkg), today=date(2026, 11, 27))
    run_batch(root, LABEL, clock=clock)
    out = root / "batches" / LABEL / "output"
    (row,) = [r for r in _csv(out / "valuations.csv") if r["loan_id"] == hx.LOAN]
    return row, [f for f in _csv(out / "validation.csv") if f["loan_id"] == hx.LOAN], out


def test_keys_in_the_square_feet_fail_the_loan_in_the_batch(tmp_path, clock):
    pkg = hx.hotel_package()
    pkg["property"]["nra_sf"] = hx.KEYS
    row, flags, out = _only(_root(tmp_path), clock, pkg)
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"]
    assert any(f["rule_code"] == "V-IN-61" and f["severity"] == "fail" for f in flags)
    assert not (out / "bridge" / f"{hx.LOAN}.xlsx").exists()


def test_room_revenue_that_does_not_reconcile_fails_the_loan_in_the_batch(tmp_path, clock):
    pkg = hx.hotel_package()
    for r in pkg["operations"]:
        if r["line_code"] == "base_rent":
            r["amount"] = round(hx.ROOM_REVENUE * 0.5, 2)
    row, flags, _ = _only(_root(tmp_path), clock, pkg)
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"]
    assert any(f["rule_code"] == "V-IN-62" and f["severity"] == "fail" for f in flags)


def test_a_hotel_with_no_library_rows_is_not_valued_on_another_types_rates(tmp_path, clock):
    """The test library (like the app's today) has no hotel rows and no house-wide rate growth, months to stabilize or
    reserve: the loan fails V-IN-33 and is not valued on ``other`` or house-wide rates."""
    root = make_root(tmp_path, loans=())
    row, flags, _ = _only(root, clock, hx.hotel_package())
    assert row["status"] == "FAILED_INPUT" and not row["value_reconciled"]
    assert any(f["rule_code"] == "V-IN-33" for f in flags)


def test_house_wide_rates_on_a_hotel_are_named_and_occupancy_is_held(tmp_path, clock):
    root = _root(tmp_path, library_skip=("discount_rate", "stabilized_occupancy"))
    with (root / "reference" / "assumptions" / "assumptions.csv").open("a") as f:
        for fld, v, unit in (("discount_rate", 0.09, "rate"), ("stabilized_occupancy", 0.93, "share")):
            f.write(f",,,,,,{fld},,,{v},,{unit},golden synthetic library (not market data),2026-06-30,3,\n")
    row, flags, out = _only(root, clock, hx.hotel_package())
    assert float(row["value_reconciled"]) > 0 and float(row["discount_rate"]) == pytest.approx(0.09)
    msgs = [f["message"] for f in flags if f["rule_code"] == "V-IN-65"]
    assert any("discount_rate" in m for m in msgs)
    # code review 2026-11-28: the held occupancy is reported once, in its own warning, not also in the house-wide list
    assert sum("stabilized_occupancy" in m or "stabilized occupancy" in m for m in msgs) == 1
    assert any("held at the historical room-night figure" in m for m in msgs)
    doc = json.loads((out / "bridge" / f"{hx.LOAN}.json").read_text())
    assert all(o == pytest.approx(hx.OCC) for o in doc["schedule"]["lines"]["occupancy"])  # never the house-wide 93%
    assert doc["meta"]["review_status"] == "NEEDS_REVIEW"
    assert (out / "bridge" / f"{hx.LOAN}.xlsx").exists()
