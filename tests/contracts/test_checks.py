"""Plain-string shape checks that replaced regular expressions (2026-11-21, user: "We should not be using any regular
expressions").  Each was fuzz-checked against the pattern it replaced; these pin the cases that matter."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from avm.contracts import PropertyYaml, ValidationFlag
from avm.contracts import checks as C
from avm.reference.geo import normalize_zip
from avm.store.doc_index import classify


@pytest.mark.parametrize("v, ok", [("L1", True), ("L-2_x", True), ("", False), ("L 1", False), ("L.1", False),
                                   ("L1\n", False), ("é", False), ("../x", False)])
def test_loan_id(v, ok):
    assert C.is_loan_id(v) is ok


@pytest.mark.parametrize("v, ok", [("2026Q3", True), ("2026Q4", True), ("2026Q5", False), ("2026q3", False),
                                   ("26Q3", False), ("٢٠٢٦Q3", False)])
def test_quarter(v, ok):
    assert C.is_quarter(v) is ok


@pytest.mark.parametrize("v, ok", [("V-IN-03", True), ("V-EN-12b", True), ("V-APP-01", True), ("V-AI-02", True),
                                   ("V-IN-3", False), ("V-XX-01", False), ("V-IN-03A", False), ("V-IN-003", False)])
def test_rule_code(v, ok):
    assert C.is_rule_code(v) is ok


@pytest.mark.parametrize("v, ok", [("report.pdf", True), ("Rent Roll 2026.xlsx", True), (".hidden", False),
                                   ("a/b.pdf", False), ("x" * 120, True), ("x" * 121, False)])
def test_file_name(v, ok):
    assert C.is_file_name(v) is ok


@pytest.mark.parametrize("v, ok", [("2026-09-30_20261121T165632Z", True), ("2026-09-30_20261121T165632Z_2", True),
                                   ("2026-09-30_20261121T165632Z_1234", False), ("2026-09-30_20261121T165632", False),
                                   ("2026-9-30_20261121T165632Z", False)])
def test_run_folder(v, ok):
    assert C.is_run_folder(v) is ok


@pytest.mark.parametrize("v, ok", [("app.js", True), ("valuate.css", True), ("App.js", False), ("a.html", False),
                                   (".js", False), ("a.b.js", False)])
def test_static_asset(v, ok):
    assert C.is_static_asset(v) is ok


@pytest.mark.parametrize("z, out", [("02110", "02110"), ("2110", "02110"), (2110, "02110"), ("02110-1234", "02110"),
                                    ("02110-12", None), ("123456", None), ("ABCDE", None), ("", None), (None, None)])
def test_normalize_zip(z, out):
    assert normalize_zip(z) == out


def test_contract_fields_use_the_checks():
    flag = {"loan_id": "L1", "rule_code": "V-IN-03", "severity": "fail", "message": "m"}
    ValidationFlag.model_validate(flag)
    with pytest.raises(ValidationError):
        ValidationFlag.model_validate({**flag, "rule_code": "REC-STOP"})
    py = {"loan_id": "L1", "property_name": "P", "address": "1 A St", "city": "C", "state": "TX", "zip": "75001",
          "property_type": "office", "nra_sf": 1000}
    PropertyYaml.model_validate(py)
    for bad in ({"loan_id": "L 1"}, {"cbsa_code": "1234"}):
        with pytest.raises(ValidationError):
            PropertyYaml.model_validate({**py, **bad})


@pytest.mark.parametrize("key, want", [
    ("properties/L1/property.yaml", ("property_yaml", "L1", None)),
    ("properties/L1/origination/appraisal_extract.json", ("appraisal_extract", "L1", None)),
    ("properties/L1/origination/a.pdf", ("appraisal", "L1", None)),
    ("properties/L1/origination/.pdf", ("property_other", "L1", None)),
    ("properties/L 1/property.yaml", ("other", None, None)),
    ("mappings/_audit/x.json", ("ai_audit", None, None)),
    ("mappings/s/rent_roll/f.v1.yaml", ("mapping", None, None)),
    ("reference/geo/zip.csv", ("reference_geo", None, None)),
    ("batches/b1/manifest.yaml", ("manifest", None, "b1")),
    ("batches/b1/rent_roll/L1.csv", ("rent_roll", "L1", "b1")),
    ("batches/b1/rent_roll/L1.a.csv", ("batch_other", None, "b1")),
    ("batches/b1/overrides/L1.yml", ("override", "L1", "b1")),
    ("batches/b1/standardized/L1/rent_roll.json", ("standardized", "L1", "b1")),
    ("batches/b1/output/bridge/L1.xlsx", ("workbook", "L1", "b1")),
    ("batches/b1/output/bridge/L1.json", ("valuation_json", "L1", "b1")),
    ("batches/b1/output/valuations.csv", ("valuations_csv", None, "b1")),
    ("batches//manifest.yaml", ("other", None, None)),
    ("elsewhere/x", ("other", None, None)),
])
def test_doc_index_classify(key, want):
    c = classify(key)
    assert (c.doc_type, c.loan_id, c.batch_label) == want
