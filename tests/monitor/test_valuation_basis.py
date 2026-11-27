"""What each valuation used on the loan dashboard (avm/monitor/basis.py, detail.valuations): read from the bridge JSON,
kept for a batch run only while its bridge file is still the one that run wrote (2026-11-27)."""

import hashlib
import json

from avm.contracts import LoanStatus, ValuationRow
from avm.monitor.basis import basis_from_bridge
from avm.monitor.detail import valuations
from avm.store.db import Database
from avm.store.documents import LocalFolder
from avm.store.registry import RegistryRepo
from avm.store.doc_index import RunFile


class _Cbsa:
    title = "Test Metro"


class _Geo:
    def cbsa(self, code):
        return _Cbsa() if code == "12345" else None


def _src(v, unit, level, locator):
    return {"value": v, "unit": unit, "prov": {"source_type": "library", "resolution_level": level,
                                               "locator": locator, "as_of": "2025-01-01"}}


def _bridge(value=7_000_000.0, loan="L1"):
    return {
        "meta": {"as_of": "2025-12-31", "run_at": "2025-12-31T12:00:00Z", "status": "OK", "review_status": "FINAL"},
        "inputs": {
            "property": {"property_type": "office", "subtype": None, "state": "XX", "quality_score": 3.0,
                         "nra_sf": 60000.0, "unit_count": None, "year_built": None, "cbsa_code": "12345"},
            "settings": {"hold_years": 10, "discount_timing": "end", "terminal_noi_basis": "forward",
                         "frequency": "annual"},
            "assumptions": {
                "discount_rate": _src(0.08, "rate", "type+cbsa", "row 2"),
                "exit_cap_rate": _src(0.07, "rate", "type+cbsa", "row 4"),
                "market_rent_growth": {"rates": [_src(0.03, "rate", "type", "row 10")]},
                "unit_types": {"office": {"unit_type": "office",
                                          "market_rent": _src(30.0, "usd_psf_year", "type+cbsa", "row 9")}},
            },
            "unit_mix": [],
        },
        "dcf": {"discount_rate": 0.08, "exit_cap": 0.07, "noi_terminal": 500_000.0, "value": 7_000_000.0,
                "implied_going_in_cap": 0.06, "terminal_share": 0.5, "timing": "end"},
        "in_place": {"cap_rate": 0.065, "cap_source": "library", "noi_in_place": 450_000.0, "cap_deduct": 0.0,
                     "value": 6_923_077.0, "occupancy": 0.9, "noi_t12": 448_000.0},
        "indexing": {"v0": 6_900_000.0, "d0": "2025-06-30", "cut": {"description": "Office national"},
                     "basis": "mvi", "value_market": 6_950_000.0, "lag_quarters": 0, "quarters": [1]},
        "reconciliation": {"value_rounded": value, "approaches": [
            {"approach": "dcf", "value": 7_000_000.0, "low": 6_000_000.0, "high": 8_000_000.0, "weight": 0.4},
            {"approach": "cap", "value": 6_923_077.0, "weight": 0.4},
            {"approach": "index", "value": 6_950_000.0, "weight": 0.2}]},
        "flags": [],
    }


def test_basis_reads_each_approach_its_assumptions_and_the_cbsa_name():
    b = basis_from_bridge(_bridge(), _Geo())
    assert b["cbsa"] == {"code": "12345", "name": "Test Metro"}
    assert b["approaches"]["dcf"]["discount_rate"] == 0.08 and b["approaches"]["dcf"]["exit_cap_rate"] == 0.07
    assert b["approaches"]["cap"]["cap_rate"] == 0.065 and b["approaches"]["cap"]["cap_source"] == "library"
    assert b["approaches"]["index"]["cut"] == "Office national"
    rent = next(r for r in b["market_rents"] if r["field"] == "market_rent")
    assert rent["unit_type"] == "office" and rent["value"] == 30.0 and rent["level"] == "type+cbsa"
    growth = [r for r in b["assumptions"] if r["field"] == "market_rent_growth"]
    assert [r["year"] for r in growth] == [1]  # a growth path: one row a year


def test_basis_without_a_cbsa_table_keeps_the_code_only():
    assert basis_from_bridge(_bridge(), None)["cbsa"] == {"code": "12345", "name": None}


def _single(tmp_path, loan="L1"):
    run = "20251231T120000Z_r1"
    bridge = tmp_path / "batches" / "b1" / "single" / loan / run / "bridge"
    bridge.mkdir(parents=True)
    (bridge / f"{loan}.json").write_text(json.dumps(_bridge(loan=loan)))


def test_single_run_carries_its_basis(tmp_path):
    _single(tmp_path)
    run = valuations(Database(tmp_path / "app.sqlite"), LocalFolder(tmp_path), "L1", _Geo())["runs"][0]
    assert run["source"] == "single-loan run" and run["basis"]["approaches"]["dcf"]["discount_rate"] == 0.08


def _batch(tmp_path, body: bytes):
    """A batch run of one loan whose bridge JSON is registered with its sha, as a run does (``run_files``)."""
    store, path = LocalFolder(tmp_path), "batches/b1/output/bridge/L1.json"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_bytes(body)
    sha = hashlib.sha256(body).hexdigest()
    db = Database(tmp_path / "app.sqlite")
    row = ValuationRow(loan_id="L1", status=LoanStatus.OK, as_of="2025-12-31", value_reconciled=7_000_000.0)
    RegistryRepo(db).register_run("b1", "b1:run-1", valuations=[row], started_at="2025-12-31T12:00:00+00:00",
                                  run_files=[RunFile(path=path, kind="valuation_json", loan_id="L1", sha256=sha, size=len(body))])
    return db, store, path


def test_batch_run_basis_kept_while_its_bridge_file_is_unchanged(tmp_path):
    db, store, _ = _batch(tmp_path, json.dumps(_bridge()).encode())
    run = valuations(db, store, "L1", _Geo())["runs"][0]
    assert run["basis"]["approaches"]["cap"]["cap_rate"] == 0.065 and run["basis_note"] is None


def test_batch_run_basis_not_shown_once_a_later_run_replaced_the_file(tmp_path):
    db, store, path = _batch(tmp_path, json.dumps(_bridge()).encode())
    (tmp_path / path).write_bytes(json.dumps(_bridge(value=8_000_000.0)).encode())  # a later run overwrote it
    run = valuations(db, store, "L1", _Geo())["runs"][0]
    assert run["basis"] is None and "replaced" in run["basis_note"]
    assert run["value_reconciled"] == 7_000_000.0  # the run's own figures are unchanged
