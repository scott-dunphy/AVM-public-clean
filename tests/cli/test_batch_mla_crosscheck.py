"""The appraisal leasing profiles through ``run_batch`` (plan 2026-11-26): the other MLA mode's cross-check, the
trailing valuations.csv columns, V-IN-58 above the warn percentage, and toggles-off identity.

The loan is the synthetic ``office_001`` golden.  Its appraisal read (``appraisal_mla.json``, attached to the extract's
own sha256, as the batch requires) has two leasing profiles named to suites S100 and S200, with very different
renewal, downtime and term, so the two modes value differently.  No model call, no network.
"""

from __future__ import annotations

import csv
import json

from avm.cli.batch import run_batch
from tests.cli.conftest import LABEL, make_root

LOAN = "office_001"


def _mla(root) -> None:
    ex = json.loads((root / "properties" / LOAN / "origination" / "appraisal_extract.json").read_text())
    doc = {
        "read": True, "found": True, "appraisal_sha256": ex["appraisal_sha256"], "note": "synthetic (test)",
        "profiles": [
            {"profile_id": "P1", "label": "Suite 100 category", "scope": "suite", "space_type": "office",
             "basis": "dcf_input", "page": 154, "quote": "S100"},
            {"profile_id": "P2", "label": "Suite 200 category", "scope": "suite", "space_type": "office",
             "basis": "dcf_input", "page": 154, "quote": "S200"},
        ],
        "terms": [
            {"profile_id": "P1", "name": "market_rent", "value": 45.0, "unit": "usd_psf_year", "page": 154, "quote": "45"},
            {"profile_id": "P2", "name": "market_rent", "value": 15.0, "unit": "usd_psf_year", "page": 154, "quote": "15"},
            {"profile_id": "P1", "name": "renewal_probability", "value": 1.0, "unit": "rate", "page": 154, "quote": "100%"},
            {"profile_id": "P1", "name": "downtime_months", "value": 0, "unit": "months", "page": 154, "quote": "0"},
            {"profile_id": "P1", "name": "term_new_months", "value": 1, "unit": "years", "page": 154, "quote": "1"},
            {"profile_id": "P2", "name": "renewal_probability", "value": 0.0, "unit": "rate", "page": 154, "quote": "0%"},
            {"profile_id": "P2", "name": "downtime_months", "value": 36, "unit": "months", "page": 154, "quote": "36"},
            {"profile_id": "P2", "name": "term_new_months", "value": 10, "unit": "years", "page": 154, "quote": "10"},
        ],
        "assignments": [
            {"profile_id": "P1", "suite": "S100", "page": 156, "quote": "S100"},
            {"profile_id": "P2", "suite": "S200", "page": 156, "quote": "S200"},
        ],
    }
    (root / "properties" / LOAN / "origination" / "appraisal_mla.json").write_text(json.dumps(doc))


def _rent_toggle(root) -> None:
    p = root / "batches" / LABEL / "manifest.yaml"
    p.write_text(p.read_text() + "market_rent_from_appraisal: true\n")


def _config(root, mode: str | None) -> None:
    if mode is None:
        return
    p = root / "reference" / "config" / "avm.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"mla:\n  leasing_terms_from_appraisal: true\n  mla_mode: {mode}\n")


def _valuations(root) -> dict[str, str]:
    with (root / "batches" / LABEL / "output" / "valuations.csv").open(newline="", encoding="utf-8") as fh:
        return next(csv.DictReader(fh))


def _validation_codes(root) -> set[str]:
    p = root / "batches" / LABEL / "output" / "validation.csv"
    with p.open(newline="", encoding="utf-8") as fh:
        return {r["rule_code"] for r in csv.DictReader(fh) if r["loan_id"] == LOAN}


def test_cross_check_fills_trailing_columns_and_fires_v_in_58(tmp_path, clock):
    root = make_root(tmp_path / "on", loans=(LOAN,))
    _mla(root)
    _config(root, "by_suite")
    _rent_toggle(root)
    run_batch(root, LABEL, clock=clock)
    row = _valuations(root)
    assert row["value_mla_crosscheck"] != "" and row["mla_crosscheck_diff_pct"] != ""
    other = float(row["value_mla_crosscheck"])
    diff = float(row["mla_crosscheck_diff_pct"])
    assert other > 0 and abs(diff) > 0.05  # the average mode differs by more than the 5% warn percentage
    assert abs(other / float(row["value_reconciled"]) - 1 - diff) < 1e-4
    assert "V-IN-58" in _validation_codes(root)


def test_toggles_off_is_identical_to_no_mla_file_at_all(tmp_path, clock):
    plain = make_root(tmp_path / "plain", loans=(LOAN,))
    run_batch(plain, LABEL, clock=clock)
    off = make_root(tmp_path / "off", loans=(LOAN,))
    _mla(off)  # the read is there, but the toggle is off
    run_batch(off, LABEL, clock=clock)
    a, b = _valuations(plain), _valuations(off)
    assert a == b  # every valuation column, the input hash included; the new columns are blank in both
    assert a["value_mla_crosscheck"] == "" and a["mla_crosscheck_diff_pct"] == ""
    assert "V-IN-58" not in _validation_codes(off)


def _validation_rows(root) -> list[dict[str, str]]:
    p = root / "batches" / LABEL / "output" / "validation.csv"
    with p.open(newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if r["loan_id"] == LOAN]


def test_a_failed_cross_check_warns_v_in_58_and_the_main_valuation_stands(tmp_path, clock, monkeypatch):
    # regression (review 2026-11-26): the cross-check ran inside the main engine try, so its exception failed the loan
    import avm.cli.batch as batch_mod

    real = batch_mod.leasing_terms_for

    def other_mode_fails(env, mla_doc, assumptions, rr_rows, ex_d0, as_of, rent_on, mode=None, **kw):
        if mode is not None:  # only the cross-check passes a mode; the main valuation does not
            raise RuntimeError("synthetic cross-check failure")
        return real(env, mla_doc, assumptions, rr_rows, ex_d0, as_of, rent_on, mode=mode, **kw)

    monkeypatch.setattr(batch_mod, "leasing_terms_for", other_mode_fails)
    root = make_root(tmp_path / "fail", loans=(LOAN,))
    _mla(root)
    _config(root, "by_suite")
    _rent_toggle(root)
    run_batch(root, LABEL, clock=clock)
    row = _valuations(root)
    assert row["value_reconciled"] != ""  # the loan is valued, not FAILED_ENGINE
    assert row["value_mla_crosscheck"] == "" and row["mla_crosscheck_diff_pct"] == ""  # left out
    warns = [r for r in _validation_rows(root) if r["rule_code"] == "V-IN-58"]
    assert len(warns) == 1 and warns[0]["severity"] == "warn"
    assert "cross-check under average not computed: synthetic cross-check failure" in warns[0]["message"]
