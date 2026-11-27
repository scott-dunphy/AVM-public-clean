"""Regression tests for the testkit / synthetic20 review fixes."""

from __future__ import annotations

import csv
import importlib.util
import io
import sys
from pathlib import Path

import openpyxl
import pytest
import yaml

from avm.testkit.defects import KINDS
from avm.testkit.generate import generate, load_manifest, verify_corpus
from avm.testkit.rules import load_rules, parse_rules
from avm.testkit.spec import DOC_TYPES

REPO = Path(__file__).resolve().parents[2]
SPECS = REPO / "tests" / "messy" / "specs"
CLEAN = {"rent_roll": "csv", "operations": "csv", "osar": "xlsx", "appraisal": "pdf"}


def _rules(doc: str, fmt: str, defects: list[dict]):
    level = {d: {"format": fmt if d == doc else CLEAN[d], "defects": defects if d == doc else []} for d in DOC_TYPES}
    return parse_rules({"levels": {"u": level}, "vocab": load_rules().vocab}, "review-fix-test")


def _spec_copy(tmp_path: Path, name: str, edit) -> Path:
    data = yaml.safe_load((SPECS / name / "spec.yaml").read_text())
    edit(data)
    d = tmp_path / "spec" / name
    d.mkdir(parents=True)
    (d / "spec.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return d


# ---------------------------------------------------------------- loans.csv quoting


def test_loans_csv_quotes_a_property_name_with_a_comma(tmp_path):
    spec = _spec_copy(tmp_path, "office_a", lambda d: d["property"].update(property_name="Sample Office, Phase A"))
    corpus = generate(spec, tmp_path / "out", "clean", 1)
    (loans,) = list(Path(corpus).rglob("loans.csv"))
    rows = list(csv.DictReader(io.StringIO(loans.read_text())))
    assert len(rows) == 1
    assert rows[0]["property_name"] == "Sample Office, Phase A"
    assert rows[0]["property_type"] == "office"
    assert None not in rows[0]


def test_loans_csv_bytes_unchanged_for_plain_names(tmp_path):
    corpus = generate(SPECS / "office_a", tmp_path / "out", "clean", 1)
    (loans,) = list(Path(corpus).rglob("loans.csv"))
    text = loans.read_text()
    header, row = text.split("\n")[:2]
    assert text == f"{header}\n{row}\n"
    assert '"' not in text and "\r" not in text


# ---------------------------------------------------------------- operations CSV + period-column kinds

OPS_CSV_KINDS = sorted(k for k, v in KINDS.items() if "operations" in v.doc_types and "csv" in v.formats)


@pytest.mark.parametrize("kind", OPS_CSV_KINDS)
def test_operations_csv_plan_does_not_crash(tmp_path, kind):
    corpus = generate(SPECS / "office_a", tmp_path / "out", "u", 9, rules=_rules("operations", "csv", [{"kind": kind}]))
    assert verify_corpus(corpus) == {}


def test_numbers_as_text_and_parens_skip_operations_csv(tmp_path):
    rules = _rules("operations", "csv", [{"kind": "numbers_as_text"}, {"kind": "negatives_in_parens"}])
    corpus = generate(SPECS / "office_a", tmp_path / "out", "u", 9, rules=rules)
    assert [e for e in load_manifest(corpus)["defects"] if e["doc_type"] == "operations"] == []


# ---------------------------------------------------------------- fractional area as text


def test_numbers_as_text_fractional_area_has_no_dollar_sign(tmp_path):
    def edit(d):
        for s in d["rent_roll"]:
            s["area_sf"] = s["area_sf"] + 0.5

    spec = _spec_copy(tmp_path, "office_a", edit)
    rules = _rules("rent_roll", "xlsx", [{"kind": "numbers_as_text", "params": {"share": 1.0}}])
    corpus = generate(spec, tmp_path / "out", "u", 9, rules=rules)
    (entry,) = [e for e in load_manifest(corpus)["defects"] if e["kind"] == "numbers_as_text"]
    ws = openpyxl.load_workbook(Path(corpus) / entry["file"]).active
    header = [c.value for c in ws[1]]
    area_col = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[header.index("area_sf")]
    text_areas = [e["raw"] for e in entry["evidence"] if e["locator"].split("!")[-1].startswith(area_col)]
    assert text_areas, entry
    assert all("$" not in a and "." in a for a in text_areas), text_areas
    assert verify_corpus(corpus) == {}


# ---------------------------------------------------------------- synthetic20 generator


@pytest.fixture(scope="module")
def s20():
    src = REPO / "synthetic20" / "generate.py"
    spec = importlib.util.spec_from_file_location("synthetic20_generate_review_fix", src)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop(spec.name, None)


def test_floor_plan_total_with_no_occupied_units(s20):
    lo = s20.Loan("X1", "multifamily", "Sample X1", "Sampleton", "ZZ", "99901", 2000)
    lo.units = [s20.UnitRow("101", "1BR", 700, None, None, 1500), s20.UnitRow("102", "1BR", 700, None, None, 1500)]
    total = s20.floor_plan_rows(lo)[-1]
    assert total[0] == "Total" and total[2] == 0 and total[-1] == 0


def test_s18_older_rent_roll_differs_from_current(s20, tmp_path):
    lo = next(x for x in s20.build() if x.loan_id == "S18")
    rr = [(v, kw) for k, v, kw in lo.docs if k == "rent_roll"]
    assert len(rr) == 2
    for variant, kw in rr:
        s20.doc_rent_roll(kw.get("source", lo), tmp_path, variant, **kw)
    vals = {}
    for _, kw in rr:
        ws = openpyxl.load_workbook(tmp_path / kw["file"]).active
        vals[kw["file"]] = [list(r) for r in ws.iter_rows(values_only=True)]
    old, cur = vals["S18_rent_roll_2025-12-31.xlsx"], vals["S18_rent_roll_2026-09-30.xlsx"]
    assert old != cur
    # the current roll still matches the loan the truth file is computed from
    assert sum(r[3] or 0 for r in cur[1:-1]) == pytest.approx(sum(s.area * s.rent_psf for s in lo.suites
                                                                   if s.tenant and s.rent_psf))


def test_main_with_loan_ids_clears_stale_files(s20, tmp_path, monkeypatch):
    monkeypatch.setattr(s20, "ROOT", tmp_path / "root")
    monkeypatch.setattr(s20, "TRUTH", tmp_path / "truth")
    stale = tmp_path / "root" / "collateral" / "S06" / "old_name.xlsx"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    monkeypatch.setattr(sys, "argv", ["generate.py", "S06"])
    s20.main()
    assert not stale.exists()
    assert any((tmp_path / "root" / "collateral" / "S06").iterdir())
