"""Fake data roots for store and web tests. Every value here is invented.

Shapes follow ``avm_data/reference/assumptions`` (C.8, C.8a) and the batch
output files of C.10; no real file is read.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path

from avm.contracts import VALIDATION_CSV_COLUMNS, VALUATIONS_CSV_COLUMNS

FAKE_CBSA = "99901"
BATCH = "2099Q1"

CATALOG_YAML = """\
discount_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.03, 0.20]}
going_in_cap_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.02, 0.20]}
exit_cap_rate: {unit: rate, direction: lower_better, applies_to: [all], required: true, bounds: [0.02, 0.20]}
stabilized_occupancy: {unit: share, direction: higher_better, applies_to: [all], required: true, bounds: [0.5, 1.0]}
opex_growth: {unit: rate, direction: lower_better, applies_to: [all], schedule: true, required: true, bounds: [-0.05, 0.15]}
market_rent: {unit: usd_psf_year, direction: higher_better, applies_to: [all], per_unit_type: true, required: true, bounds: [0.0, 100000.0]}
opex_recoverable_defaults:
  real_estate_taxes: {office: true, multifamily: false}
"""

ASSUMPTION_HEADER = (
    "property_type,subtype,cbsa_code,state,unit_type,quality,field,year_index,low,base,high,unit,source,as_of,"
    "source_quality,notes"
)
ASSUMPTION_ROWS = (
    ",,,,,,discount_rate,,0.07,0.08,0.10,rate,fake house default,2099-01-01,1,invented",
    ",,,,,,exit_cap_rate,,0.06,0.07,0.085,rate,fake house default,2099-01-01,1,",
    ",,,,,,opex_growth,1,,0.03,,rate,fake house default,2099-01-01,1,",
    ",,,,,,opex_growth,2,,0.03,,rate,fake house default,2099-01-01,1,",
    "office,,,,,,discount_rate,,0.075,0.085,0.105,rate,fake office survey,2099-01-01,2,",
    "office,,,,general,,market_rent,,30,35,40,usd_psf_year,fake office survey,2099-01-01,2,",
    f"office,,{FAKE_CBSA},,,,discount_rate,,0.07,0.08,0.095,rate,fake CBSA broker panel,2099-01-01,3,",
    f"office,,{FAKE_CBSA},,,,exit_cap_rate,,0.065,0.0725,0.08,rate,fake CBSA broker panel,2099-01-01,3,",
    "multifamily,,,,,,stabilized_occupancy,,0.90,0.94,0.97,share,fake MF survey,2099-01-01,2,",
)


def assumptions_csv(rows: tuple[str, ...] = ASSUMPTION_ROWS) -> str:
    return ASSUMPTION_HEADER + "\n" + "\n".join(rows) + "\n"


VALUATIONS = (
    {"loan_id": "FAKE-001", "property_name": "Fake Tower One", "property_type": "office", "cbsa_code": FAKE_CBSA,
     "as_of": "2099-03-31", "status": "OK", "value_reconciled": 12_500_000.0, "value_low": 11_000_000.0,
     "value_high": 14_000_000.0, "change_pct": -0.05, "ltv": 0.6, "n_fail": 0, "n_warn": 0,
     "workbook_path": "batches/2099Q1/output/bridge/FAKE-001.xlsx"},
    {"loan_id": "FAKE-002", "property_name": "Fake Garden Apartments", "property_type": "multifamily",
     "cbsa_code": "99902", "as_of": "2099-03-31", "status": "OK_WITH_WARNINGS", "value_reconciled": 30_000_000.0,
     "value_low": 27_000_000.0, "value_high": 33_000_000.0, "change_pct": 0.1, "ltv": 0.55, "n_fail": 0,
     "n_warn": 2},
    {"loan_id": "FAKE-003", "property_name": "Fake Storage Lot", "property_type": "self_storage",
     "cbsa_code": FAKE_CBSA, "as_of": "2099-03-31", "status": "FAILED_INPUT", "n_fail": 1, "n_warn": 0},
)

FLAGS = (
    {"loan_id": "FAKE-002", "rule_code": "V-IN-05", "severity": "warn", "message": "quality score missing; 3 used",
     "field": "quality_score"},
    {"loan_id": "FAKE-002", "rule_code": "V-IN-34", "severity": "warn", "message": "placeholder library value",
     "field": "assumptions.discount_rate", "observed": 1.0, "threshold": 2.0},
    {"loan_id": "FAKE-003", "rule_code": "V-IN-01", "severity": "fail", "message": "no operations source",
     "source_file": "batches/2099Q1/operations/FAKE-003.csv", "locator": "row 1"},
    {"loan_id": "FAKE-001", "rule_code": "V-EN-03", "severity": "info", "message": "<b>not html</b> & fine"},
)


def _csv(header, rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if r.get(c) is None else r.get(c) for c in header])
    return buf.getvalue()


def valuations_csv(rows=VALUATIONS) -> str:
    return _csv(VALUATIONS_CSV_COLUMNS, rows)


def validation_csv(rows=FLAGS) -> str:
    return _csv(VALIDATION_CSV_COLUMNS, rows)


WORKBOOK_BYTES = b"PK\x03\x04fake-xlsx-bytes-not-a-real-workbook"


def write_reference(root: Path) -> None:
    d = root / "reference" / "assumptions"
    d.mkdir(parents=True, exist_ok=True)
    (d / "field_catalog.yaml").write_text(CATALOG_YAML)
    (d / "assumptions.csv").write_text(assumptions_csv())


def write_batch(root: Path, label: str = BATCH, *, run_manifest: dict | None = None,
                valuations=VALUATIONS, flags=FLAGS) -> Path:
    b = root / "batches" / label
    out = b / "output"
    (out / "bridge").mkdir(parents=True, exist_ok=True)
    (b / "manifest.yaml").write_text(f"as_of_label: {label}\nas_of: 2099-03-31\nncreif_vintage: 2098Q4\n")
    (b / "loans.csv").write_text("loan_id,property_name,property_type,servicer\nFAKE-001,Fake Tower One,office,fake\n")
    (out / "valuations.csv").write_text(valuations_csv(valuations))
    (out / "validation.csv").write_text(validation_csv(flags))
    if run_manifest is not None:
        (out / "run_manifest.json").write_text(json.dumps(run_manifest))
    (out / "bridge" / "FAKE-001.xlsx").write_bytes(WORKBOOK_BYTES)
    (out / "bridge" / "FAKE-001.json").write_text(json.dumps({"meta": {"loan_id": "FAKE-001", "status": "OK"}}))
    (out / "bridge" / "FAKE-002.json").write_text(json.dumps({"meta": {"loan_id": "FAKE-002"}}))
    return b


def make_data_root(root: Path, *, batch: bool = True, run_manifest: dict | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    write_reference(root)
    if batch:
        write_batch(root, run_manifest=run_manifest)
    return root
