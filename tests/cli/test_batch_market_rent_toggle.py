"""The indexed appraisal market rent toggle and a pinned rent index, through ``run_batch`` (plan 3.7, 3.9, P3).

The toggle changes a loan's input flags only where the appraisal-indexed step is reached: a unit type with a stored
appraisal market rent (an MLA read of this appraisal).  Only those types can get a V-IN-51 warning, and input flags are
part of the input hash, so only those loans' hashes move.  Loans where the toggle is irrelevant (no MLA read, or a
multifamily type covered by a roll market rent) keep their hashes, and their values never move.

Here: ``office_001`` has a stored MLA read (synthetic), so turning the toggle on adds its V-IN-51 warning and moves its
hash.  ``multifamily_001`` has no MLA read, so its hash does not move.  A pinned vintage that is not on file is the
same warning, never a raise.  No model call, no network."""

from __future__ import annotations

import csv
import json

from avm.cli.batch import run_batch
from tests.cli.conftest import LABEL, make_root

LOANS = ("office_001", "multifamily_001")
VALUE_COLS = ("value_reconciled", "value_cap", "value_dcf")


def _manifest_add(root, extra: str) -> None:
    p = root / "batches" / LABEL / "manifest.yaml"
    p.write_text(p.read_text() + extra)


def _mla_for_office(root) -> None:
    """A synthetic MLA read of office_001's appraisal: one office column, $30.00 per SF per year (page 47). The read
    must be of this appraisal (the extract's sha256), so it is attached to the extract's own sha."""
    ex = json.loads((root / "properties" / "office_001" / "origination" / "appraisal_extract.json").read_text())
    doc = {"read": True, "found": True, "appraisal_sha256": ex["appraisal_sha256"], "entries": [
        {"name": "market_rent", "space_type": "office", "space_type_label": "Office", "value": "30.00",
         "unit": "usd_psf_year", "page": 47, "quote": "Office 30.00"}]}
    (root / "properties" / "office_001" / "origination" / "appraisal_mla.json").write_text(json.dumps(doc))


def _out(root):
    return root / "batches" / LABEL / "output"


def _run(root, clock) -> tuple[dict[str, dict], dict[str, dict]]:
    """Run the batch; return (valuation rows by loan, engine input JSON by loan)."""
    run_batch(root, LABEL, clock=clock)
    with (_out(root) / "valuations.csv").open(newline="", encoding="utf-8") as fh:
        rows = {r["loan_id"]: r for r in csv.DictReader(fh)}
    engines = {lid: json.loads((_out(root) / "engine_input" / f"{lid}.json").read_text()) for lid in LOANS}
    return rows, engines


def _flags(engine: dict) -> set[tuple[str, str]]:
    return {(f["rule_code"], f["message"]) for f in engine["input_flags"]}


def _same_apart_from_flags(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in a if k not in ("input_flags", "input_hash"))


def test_the_toggle_touches_only_the_loan_it_affects(tmp_path, clock):
    root = make_root(tmp_path / "flip", loans=LOANS)
    _mla_for_office(root)
    rows0, eng0 = _run(root, clock)
    _manifest_add(root, "market_rent_from_appraisal: true\n")
    rows1, eng1 = _run(root, clock)
    # office_001: the appraisal figure is stored, so the step is reached: one V-IN-51 warning, and its hash moves
    added = _flags(eng1["office_001"]) - _flags(eng0["office_001"])
    assert {code for code, _ in added} == {"V-IN-51"}
    assert any(msg.startswith("office: ") and "no rent growth index" in msg for _, msg in added)
    assert _same_apart_from_flags(eng0["office_001"], eng1["office_001"])
    assert rows1["office_001"]["input_hash"] != rows0["office_001"]["input_hash"]
    # multifamily_001: no MLA read, so the toggle is irrelevant: no flag, the same hash, the same values
    assert _flags(eng1["multifamily_001"]) == _flags(eng0["multifamily_001"])
    assert rows1["multifamily_001"]["input_hash"] == rows0["multifamily_001"]["input_hash"]
    for lid in LOANS:
        assert {c: rows1[lid][c] for c in VALUE_COLS} == {c: rows0[lid][c] for c in VALUE_COLS}, lid


def test_a_pinned_rent_index_not_on_file_warns_and_the_batch_still_values(tmp_path, clock):
    root = make_root(tmp_path / "pin", loans=LOANS)
    _mla_for_office(root)
    rows0, eng0 = _run(root, clock)
    _manifest_add(root, "market_rent_from_appraisal: true\nrent_index_vintage: 2019Q1\n")
    rows1, eng1 = _run(root, clock)  # must not raise
    added = _flags(eng1["office_001"]) - _flags(eng0["office_001"])
    assert any(code == "V-IN-51" and "office: " in msg and "2019Q1" in msg for code, msg in added)
    assert _flags(eng1["multifamily_001"]) == _flags(eng0["multifamily_001"])
    for lid in LOANS:
        assert {c: rows1[lid][c] for c in VALUE_COLS} == {c: rows0[lid][c] for c in VALUE_COLS}, lid
    man = json.loads((_out(root) / "run_manifest.json").read_text())
    assert not man.get("rent_index")  # nothing used, so nothing recorded
