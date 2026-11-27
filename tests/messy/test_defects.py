"""One unit test per defect kind.

Each kind is injected alone (all other documents clean), then:
* the manifest lists only that kind and every entry verifies on re-read;
* the same entries FAIL verification against an identically formatted file
  without the defect (so verifiers are not vacuous);
* for kinds that expect a rule code, the rule's threshold is shown to trip,
  computed from the re-read file.
"""

from __future__ import annotations

import statistics
from datetime import date
from pathlib import Path

import pytest
import yaml

from avm.testkit.defects import KINDS, parse_number, verify_entry
from avm.testkit.files import read_grid
from avm.testkit.generate import generate, load_manifest, verify_corpus
from avm.testkit.rules import load_rules, parse_rules
from avm.testkit.spec import DOC_TYPES, load_spec

from tests.messy.conftest import MAIN_SPECS, SPECS

MESSY_FORMAT = {"rent_roll": "xlsx", "operations": "xlsx", "osar": "xlsx", "appraisal": "pdf"}
CLEAN_FORMAT = {"rent_roll": "csv", "operations": "csv", "osar": "xlsx", "appraisal": "pdf"}
CASES = [(k, d) for k in sorted(KINDS) for d in KINDS[k].doc_types]


def _rules(kind: str | None, doc: str):
    base = load_rules()
    level = {}
    for d in DOC_TYPES:
        if d == doc:
            level[d] = {"format": MESSY_FORMAT[d], "defects": [{"kind": kind}] if kind else []}
        else:
            level[d] = {"format": CLEAN_FORMAT[d], "defects": []}
    return parse_rules({"levels": {"unit": level}, "vocab": base.vocab}, "unit-test")


@pytest.fixture(scope="module")
def single(tmp_path_factory):
    """``single(kind, doc)`` -> (corpus with only that kind, same-format corpus with no defects)."""
    cache = {}

    def make(kind: str, doc: str):
        if (kind, doc) in cache:
            return cache[(kind, doc)]
        root = tmp_path_factory.mktemp(f"{kind}_{doc}")
        for spec in MAIN_SPECS:
            c = generate(SPECS / spec, root / "with", "unit", 9, rules=_rules(kind, doc))
            if any(e["kind"] == kind for e in load_manifest(c)["defects"]):
                plain = generate(SPECS / spec, root / "without", "unit", 9, rules=_rules(None, doc))
                cache[(kind, doc)] = (c, plain, spec)
                return cache[(kind, doc)]
        pytest.fail(f"{kind} never fired on {doc} for any sample spec")

    return make


@pytest.mark.parametrize(("kind", "doc"), CASES)
def test_kind_injected_alone_and_verified(single, kind, doc):
    corpus, plain, _ = single(kind, doc)
    m = load_manifest(corpus)
    assert {e["kind"] for e in m["defects"]} == {kind}
    assert {e["doc_type"] for e in m["defects"]} == {doc}
    assert verify_corpus(corpus) == {}
    for e in m["defects"]:
        assert e["description"] and e["target"]["key"] and e["tolerance"]
        if e["expected"]["outcome"] == "flag":
            assert e["expected"]["severity"] in ("fail", "warn", "info")


@pytest.mark.parametrize(("kind", "doc"), CASES)
def test_verifier_rejects_file_without_the_defect(single, kind, doc):
    corpus, plain, _ = single(kind, doc)
    m, mp = load_manifest(corpus), load_manifest(plain)
    grid = read_grid(plain / mp["files"][doc])
    for e in m["defects"]:
        assert verify_entry(e, grid), f"{e['id']} verifies against a file without the defect"


# ---------------------------------------------------------------- rule thresholds re-derived from the file


def _rent_table(path: Path) -> list[dict]:
    rows = read_grid(path).first
    header = [str(h) for h in rows[0]]
    return [dict(zip(header, r)) for r in rows[1:] if any(v is not None for v in r)]


def _annual(r: dict) -> float:
    v = parse_number(r["rent_psf"])
    area = parse_number(r["area_sf"])
    mult = {"psf_year": area, "psf_month": 12 * area, "total_year": 1, "total_month": 12,
            "unit_month": 12 * (r.get("occupied_units") or 1)}[r["rent_basis"]]  # fmt: skip
    return v * mult


@pytest.mark.parametrize("kind", ["monthly_as_annual", "annual_as_monthly"])
def test_outlier_trips_v_in_10_from_file(single, kind):
    corpus, _, _ = single(kind, "rent_roll")
    m = load_manifest(corpus)
    (e,) = m["defects"]
    rows = [r for r in _rent_table(corpus / e["file"]) if r["rent_psf"] is not None]
    ut = e["params"]["unit_type"]
    peers = [r for r in rows if r.get("unit_type") == ut]
    psf = {r["suite_id"]: _annual(r) / parse_number(r["area_sf"]) for r in peers}
    ratio = psf[e["params"]["suite_id"]] / statistics.median(psf.values())
    assert ratio < 0.25 if kind == "monthly_as_annual" else ratio > 4
    assert e["expected"]["rule_code"] == "V-IN-10"


def test_missing_suite_trips_v_in_08_from_file(single):
    corpus, _, spec = single("missing_suite", "rent_roll")
    (e,) = load_manifest(corpus)["defects"]
    area = sum(parse_number(r["area_sf"]) for r in _rent_table(corpus / e["file"]))
    py = yaml.safe_load(next((corpus / "input" / "properties").rglob("property.yaml")).read_text())
    assert abs(area - py["nra_sf"]) / py["nra_sf"] > 0.02
    assert e["expected"]["rule_code"] == "V-IN-08"


def test_duplicate_suite_trips_v_in_06_from_file(single):
    corpus, _, _ = single("duplicate_suite", "rent_roll")
    (e,) = load_manifest(corpus)["defects"]
    ids = [r["suite_id"] for r in _rent_table(corpus / e["file"])]
    assert ids.count(e["params"]["suite_id"]) == 2 and e["expected"]["rule_code"] == "V-IN-06"


def _ops_table(path: Path) -> tuple[list[str], dict[str, list]]:
    rows = read_grid(path).first
    header = [str(h) for h in rows[0]]
    return header, {str(r[0]): list(r) for r in rows[1:] if r and r[0] is not None}


def test_annual_not_tie_trips_v_in_20_from_file(single):
    corpus, _, spec_name = single("annual_not_tie", "operations")
    (e,) = load_manifest(corpus)["defects"]
    spec = load_spec(SPECS / spec_name)
    header, rows = _ops_table(corpus / e["file"])
    col = next(i for i, h in enumerate(header) if h.startswith("12 Months Ended"))
    rev = ded = 0.0
    for ln in spec.operations.lines:
        if ln.section.value == "revenue":
            v = parse_number(rows[ln.label][col])
            if ln.code.value in ("vacancy_loss", "credit_loss", "concessions"):
                ded += v
            else:
                rev += v
    egi = parse_number(rows["Effective Gross Income"][col])
    assert abs(rev - ded - egi) / egi > 0.01
    assert e["expected"]["rule_code"] == "V-IN-20"


def test_missing_quarter_trips_v_in_21_from_file(single):
    corpus, _, spec_name = single("missing_quarter", "operations")
    (e,) = load_manifest(corpus)["defects"]
    as_of = load_spec(SPECS / spec_name).analysis.as_of
    header, _ = _ops_table(corpus / e["file"])
    ends = [h.rsplit(" ", 1)[1] for h in header if h.startswith("3 Months Ended")]
    ends = [date(int(x[6:]), int(x[:2]), int(x[3:5])) for x in ends]
    in_window = [d for d in ends if (as_of.year - d.year) * 12 + as_of.month - d.month < 12]
    assert len(in_window) == 3 and as_of in in_window
    assert e["expected"]["rule_code"] == "V-IN-21"


def test_osar_pdf_expects_v_in_28(single):
    corpus, _, _ = single("osar_pdf", "osar")
    (e,) = load_manifest(corpus)["defects"]
    assert e["file"].endswith(".pdf") and (corpus / e["file"]).read_bytes()[:5] == b"%PDF-"
    assert e["expected"]["rule_code"] == "V-IN-28"


@pytest.mark.parametrize("kind", ["appraisal_conflicting_value", "appraisal_stale_value"])
def test_appraisal_second_value_conflicts_by_more_than_15pct(single, kind):
    corpus, _, spec_name = single(kind, "appraisal")
    (e,) = load_manifest(corpus)["defects"]
    value = load_spec(SPECS / spec_name).appraisal.value_as_is
    assert abs(e["params"]["shown_value"] / value - 1) > 0.15
    assert e["acceptable_flags"] == []  # the appraisal is not checked (2026-11-20): the extract must just recover page 1


def test_mixed_dates_cover_three_formats(single):
    corpus, _, _ = single("mixed_dates", "rent_roll")
    fmts = sorted(e["params"]["format"] for e in load_manifest(corpus)["defects"])
    assert fmts == ["excel_serial", "mdy_text", "mon_yy"]
    suites = [e["params"]["suite_id"] for e in load_manifest(corpus)["defects"]]
    assert len(set(suites)) == 3, "each value defect lands on its own suite"


def test_parse_number():
    assert parse_number("$1,234.50") == 1234.5
    assert parse_number("(1,200)") == -1200
    assert parse_number("1,114.84 sq m") == 1114.84
    assert parse_number("") is None and parse_number(None) is None
