"""A marked loan terms template is set aside before classification on both document paths (plan 4.1): the folder
batch scan never lists it as a paid read, and the collateral path never hands it to MetIQ.  The fake provider here
records every call; none may carry the template's sha256."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from avm.ingest import loan_template as lt
from tests.web.test_folder_batch import SETTINGS, _no_network, setup  # noqa: F401 - fixtures and settings


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_folder_batch_scan_sets_a_marked_template_aside(setup):  # noqa: F811
    c, app, root, folder = setup
    data = lt.template_bytes()
    (folder / "Test Office Tower (A)" / "loan_terms.xlsx").write_bytes(data)
    assert lt.is_marked_file(folder / "Test Office Tower (A)" / "loan_terms.xlsx")
    r = c.post("/api/folder-batches/pf-q4", json={**SETTINGS, "folder": str(folder)})
    assert r.status_code == 200, r.text
    s = c.post("/api/folder-batches/pf-q4/scan", json={}).json()
    tower = next(p for p in s["properties"] if p["loan_id"] == "Test-Office-Tower-A")
    row = next(f for f in tower["files"] if f["file"] == "loan_terms.xlsx")
    assert row["status"] == "skipped" and "set aside" in row["reason"]
    assert _sha(data) not in s["to_read_sha256"]  # no paid read is listed for it, so no call can carry it


def test_collateral_classification_never_sends_a_marked_template(tmp_path):
    from avm.ingest.collateral import classify_inputs, model_kinds

    marked = tmp_path / "loan_terms.xlsx"
    marked.write_bytes(lt.template_bytes())
    assert classify_inputs([marked]) == []

    calls: list[object] = []

    class FakeAi:
        def stored_classifications(self, shas):
            return {}

        def classify_documents(self, inputs):
            calls.append(inputs)
            return {}

    assert model_kinds(FakeAi(), [marked]) == {}
    assert calls == []  # the provider was not called at all for a marked file


def test_an_unmarked_workbook_is_not_set_aside(tmp_path):
    import openpyxl

    p = tmp_path / "rent_roll.xlsx"
    wb = openpyxl.Workbook()
    wb.active.title = "Rent"
    wb.active["A1"] = "Suite"
    wb.save(p)
    assert lt.is_marked_file(p) is False
    assert Path(p).exists()
