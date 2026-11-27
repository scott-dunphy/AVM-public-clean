"""Generator: determinism, layout, truth isolation, verification, clean parsing, fake names."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from avm.contracts import RentRollRow
from avm.testkit.defects import KINDS
from avm.testkit.files import read_grid
from avm.testkit.generate import DATA_ROOT, generate, load_manifest, verify_corpus
from avm.testkit.readback import (
    read_appraisal_page1, read_batch_manifest, read_loans_csv, read_operations_csv, read_osar_house,
    read_property_yaml, read_rent_roll_csv,
)  # fmt: skip
from avm.testkit.rules import RulesError, load_rules, parse_rules
from avm.testkit.spec import load_spec
from avm.testkit.truth import build_truth

from tests.messy.conftest import ALL_SPECS, LEVELS, MAIN_SPECS, SPECS

REPO = Path(__file__).resolve().parents[2]


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _cli_generate(out: Path, spec: str, level: str, seed: int) -> Path:
    cmd = [sys.executable, "-m", "avm.testkit.messy", "generate", "--spec-dir", str(SPECS / spec),
           "--out", str(out), "--level", level, "--seed", str(seed)]  # fmt: skip
    subprocess.run(cmd, cwd=REPO, check=True, capture_output=True, text=True)
    return out / f"{spec}_{level}_{seed}"


@pytest.mark.parametrize("level", ["clean", "heavy"])
def test_determinism_byte_identical_across_processes(tmp_path, level):
    a = _cli_generate(tmp_path / "a", "office_a", level, 11)
    b = _cli_generate(tmp_path / "b", "office_a", level, 11)
    fa, fb = _files(a), _files(b)
    assert fa.keys() == fb.keys()
    diff = [k for k in fa if fa[k] != fb[k]]
    assert not diff, f"files differ between runs: {diff}"


def test_different_seed_changes_output(corpus_factory):
    a = load_manifest(corpus_factory("office_a", "heavy", seed=1))
    b = load_manifest(corpus_factory("office_a", "heavy", seed=2))
    assert a["file_sha256"] != b["file_sha256"]


@pytest.mark.parametrize("spec", ALL_SPECS)
@pytest.mark.parametrize("level", LEVELS)
def test_every_manifest_defect_is_present_on_reread(corpus_factory, spec, level):
    corpus = corpus_factory(spec, level)
    assert verify_corpus(corpus) == {}
    m = load_manifest(corpus)
    for e in m["defects"]:
        assert e["evidence"] or e["kind"] == "missing_suite", e["id"]
        assert (corpus / e["file"]).is_file()


def test_heavy_fires_every_kind_across_samples(corpus_factory):
    fired = set()
    for spec in MAIN_SPECS:
        fired |= {d["kind"] for d in load_manifest(corpus_factory(spec, "heavy"))["defects"]}
    assert fired == set(KINDS), f"never fired: {sorted(set(KINDS) - fired)}"


def test_layout_and_truth_isolation(corpus_factory):
    corpus = corpus_factory("office_a", "heavy")
    m = load_manifest(corpus)
    data_root = corpus / DATA_ROOT
    truth = corpus / m["truth_dir"]
    assert truth.is_dir() and (truth / "truth.json").is_file() and (truth / "defects_truth.json").is_file()
    assert not truth.resolve().is_relative_to(data_root.resolve()), "truth must be outside the pipeline data root"
    assert not any("truth" in p.name.lower() for p in data_root.rglob("*"))
    label, loan = m["as_of_label"], m["loan_id"]
    batch = data_root / "batches" / label
    for sub in ("rent_roll", "operations", "osar", "appraisal"):
        assert len(list((batch / sub).iterdir())) == 1, sub
    assert (batch / "loans.csv").is_file() and (batch / "manifest.yaml").is_file()
    assert (data_root / "properties" / loan / "property.yaml").is_file()
    assert (data_root / "properties" / loan / "origination" / "appraisal.pdf").is_file()
    assert (data_root / "GENERATED.txt").is_file()
    assert "GENERATED" in (data_root / "properties" / loan / "property.yaml").read_text()
    assert "GENERATED" in (batch / "manifest.yaml").read_text()
    # no leftovers from the atomic build
    assert not [p for p in corpus.parent.iterdir() if p.name.startswith(".")]


def test_manifest_carries_no_truth(corpus_factory):
    corpus = corpus_factory("office_a", "heavy")
    m = load_manifest(corpus)
    text = (corpus / "manifest.json").read_text()

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)

    assert "truth" not in set(keys(m["defects"]))
    truth = json.loads((corpus / "truth" / "defects_truth.json").read_text())
    for e in m["defects"]:
        t = truth[e["id"]]
        if isinstance(t, (int, float)) and not isinstance(t, bool) and t not in (0, 1):
            assert t not in e["params"].values(), f"{e['id']} params leak the truth value"
            for form in (f"{t:,.0f}", f"{t:.0f}", f"{t:,.2f}", repr(t)):
                assert form not in e["description"], f"{e['id']} description carries the truth value"
        assert e["expected"]["outcome"] in ("recovered", "flag")
        if e["expected"]["outcome"] == "flag":
            assert re.fullmatch(r"V-(IN|EN|APP|AI)-\d{2}[a-z]?", e["expected"]["rule_code"])
    # no absolute paths or user names
    assert str(corpus) not in text and "/Users/" not in text


def test_no_absolute_paths_in_any_file(corpus_factory):
    corpus = corpus_factory("multifamily_a", "heavy")
    for rel, data in _files(corpus).items():
        assert b"/Users/" not in data and str(corpus).encode() not in data, rel


def test_defect_ids_unique_and_truth_complete(corpus_factory):
    corpus = corpus_factory("retail_nnn_a", "heavy")
    m = load_manifest(corpus)
    ids = [e["id"] for e in m["defects"]]
    assert len(ids) == len(set(ids))
    truth = json.loads((corpus / "truth" / "defects_truth.json").read_text())
    assert set(truth) == set(ids)


@pytest.mark.parametrize("spec", ALL_SPECS)
def test_clean_level_parses_with_no_defects(corpus_factory, spec):
    corpus = corpus_factory(spec, "clean")
    m = load_manifest(corpus)
    assert m["defects"] == [] and m["skipped"] == []
    s = load_spec(SPECS / spec)
    truth = build_truth(s)
    root = corpus
    rr = read_rent_roll_csv(root / m["files"]["rent_roll"])
    assert [r.model_dump(mode="json", exclude_none=True) for r in rr] == truth["rent_roll"]
    header = (root / m["files"]["rent_roll"]).read_text().splitlines()[0].split(",")
    assert header == list(RentRollRow.model_fields)  # identity mapping: every canonical header
    ops = read_operations_csv(root / m["files"]["operations"])
    assert [o.model_dump(mode="json") for o in ops] == truth["operations"]
    batch = root / DATA_ROOT / "batches" / s.analysis.as_of_label
    loans = read_loans_csv(batch / "loans.csv")
    assert loans[0].loan_id == s.loan_key
    assert read_batch_manifest(batch / "manifest.yaml").as_of == s.analysis.as_of
    py = read_property_yaml(root / DATA_ROOT / "properties" / s.loan_key / "property.yaml")
    assert py.nra_sf == s.property.nra_sf and py.property_type == s.property.property_type
    osar = read_osar_house(root / m["files"]["osar"])
    assert osar["meta"]["Occupancy"] == pytest.approx(s.osar.occupancy_pct)
    assert osar["lines"]["Net Operating Income"] == (
        pytest.approx(truth["osar"]["actual"]["noi"]), pytest.approx(truth["osar"]["normalized"]["noi"]))
    ap = read_appraisal_page1(root / m["files"]["appraisal"])
    assert ap["value_as_is"] == s.appraisal.value_as_is
    assert ap["cap_rate"] == pytest.approx(s.appraisal.cap_rate)
    assert ap["noi"] == s.appraisal.noi


# ---------------------------------------------------------------- fake names only

SUSPICIOUS = [
    (r"[\w.+-]+@[\w-]+\.[\w.]+", "email address"),
    (r"\(?\b\d{3}\)?[-. ]\d{3}[-. ]\d{4}\b", "phone number"),
    (r"\b\d{3}-\d{2}-\d{4}\b", "SSN-like number"),
    (r"\b(LLC|L\.L\.C\.|Inc|Corp|Corporation|LLP|Ltd|L\.P\.)\b", "company suffix"),
    (r"https?://", "URL"),
]
STREET = re.compile(r"\b\d+ ([A-Z][a-z]+ )+(Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Way|Plaza|Lane|Drive)\b")


@pytest.mark.parametrize("spec", ALL_SPECS)
def test_no_real_looking_identifiers(corpus_factory, spec):
    corpus = corpus_factory(spec, "heavy")
    texts = []
    for p in sorted((corpus / DATA_ROOT).rglob("*")):
        if p.suffix in (".csv", ".xlsx", ".pdf"):
            texts.append(read_grid(p).all_text())
        elif p.is_file():
            texts.append(p.read_text())
    blob = "\n".join(texts)
    for pat, what in SUSPICIOUS:
        assert not re.search(pat, blob), f"{what} found: {re.search(pat, blob).group(0)!r}"
    for m in STREET.finditer(blob):
        assert re.search(r"\b(Sample|Test)\b", m.group(0)), f"street address not fake: {m.group(0)!r}"
    # every value in the written tenant column follows the fake pattern (read back from the file)
    rules = load_rules()
    allowed = set(rules.vocab["vacant_labels"]) | set(rules.vocab["spacer_texts"]) | {"VACANT"}
    tenant_headers = {"tenant_name", *rules.vocab["header_aliases"]["tenant_name"]}
    m = load_manifest(corpus)
    rows = read_grid(corpus / m["files"]["rent_roll"]).first
    h = next(i for i, r in enumerate(rows) if any(str(v) in tenant_headers for v in r))
    col = next(j for j, v in enumerate(rows[h]) if str(v) in tenant_headers)
    names = [r[col] for r in rows[h + 1:] if col < len(r) and r[col] not in (None, "")]
    assert names
    for name in names:
        ok = name in allowed or re.search(r"total", str(name), re.I) or re.match(r"(?i)(test|sample|tst)\b", str(name))
        assert ok, f"tenant cell {name!r} is not a fake name"
    assert re.search(r"\b(Sample|Test)\b", blob)


# ---------------------------------------------------------------- levels and rules


def test_per_file_level_override(corpus_factory):
    corpus = corpus_factory("office_a", "heavy", doc_levels={"osar": "clean", "appraisal": "clean"})
    m = load_manifest(corpus)
    assert m["doc_levels"]["osar"] == "clean" and m["doc_levels"]["rent_roll"] == "heavy"
    assert not [e for e in m["defects"] if e["doc_type"] in ("osar", "appraisal")]
    assert m["files"]["osar"].endswith(".xlsx")


@pytest.mark.parametrize("spec", MAIN_SPECS)
def test_aggregate_targets_keep_suites(corpus_factory, spec):
    """Aggregate rent-roll targets exclude only altered suites, so they still measure something."""
    corpus = corpus_factory(spec, "heavy")
    truth = json.loads((corpus / "truth" / "truth.json").read_text())
    for e in load_manifest(corpus)["defects"]:
        if e["target"]["key"] in ("rent_roll.total_annual_rent", "rent_roll.total_area"):
            kept = [k for k, v in truth["suites"].items() if k not in e["target"]["exclude_suites"] and not v["vacant"]]
            assert len(kept) >= 3, f"{e['id']} keeps only {kept}"


def test_rules_errors_are_clear():
    data = {"levels": {"odd": {"rent_roll": {"format": "docx", "defects": [{"kind": "nope"}]},
                               "operations": {"format": "csv", "defects": [{"kind": "area_sqm"}]},
                               "osar": {"format": "xlsx"}}}}  # fmt: skip
    with pytest.raises(RulesError) as ei:
        parse_rules(data, "test")
    joined = "\n".join(ei.value.problems)
    assert "format: 'docx' not allowed" in joined
    assert "unknown kind 'nope'" in joined
    assert "kind 'area_sqm' does not apply to operations" in joined
    assert "levels.odd.appraisal: missing" in joined


def test_user_rule_file_adds_a_level(tmp_path):
    extra = tmp_path / "mine.yaml"
    extra.write_text(
        "levels:\n  only_dupes:\n"
        "    rent_roll: {format: xlsx, defects: [{kind: duplicate_suite}]}\n"
        "    operations: {format: csv, defects: []}\n"
        "    osar: {format: xlsx, defects: []}\n"
        "    appraisal: {format: pdf, defects: []}\n"
    )
    rules = load_rules(extra=extra)
    corpus = generate(SPECS / "office_a", tmp_path / "out", "only_dupes", 3, rules=rules)
    m = load_manifest(corpus)
    assert [e["kind"] for e in m["defects"]] == ["duplicate_suite"]


def test_probability_zero_skips(tmp_path):
    rules = load_rules()
    data = {"levels": {lvl: {d: {"format": p.format, "defects": [{"kind": e.kind, "params": e.params,
                                                                     "probability": 0.0} for e in p.defects]}
                             for d, p in plans.items()} for lvl, plans in rules.levels.items()},
            "vocab": rules.vocab}  # fmt: skip
    corpus = generate(SPECS / "office_a", tmp_path, "heavy", 1, rules=parse_rules(data))
    m = load_manifest(corpus)
    assert m["defects"] == [] and all(s["reason"].startswith("not drawn") for s in m["skipped"])


def test_regenerate_replaces_atomically(tmp_path):
    a = generate(SPECS / "office_a", tmp_path, "light", 4)
    (a / "stray.txt").write_text("old")
    b = generate(SPECS / "office_a", tmp_path, "light", 4)
    assert a == b and not (b / "stray.txt").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["office_a_light_4"]


def test_cli_verify_and_kinds(corpus_factory):
    corpus = corpus_factory("office_a", "light")
    r = subprocess.run([sys.executable, "-m", "avm.testkit.messy", "verify", "--corpus", str(corpus)],
                       cwd=REPO, capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0 and "all defects verified" in r.stdout
    r = subprocess.run([sys.executable, "-m", "avm.testkit.messy", "kinds"], cwd=REPO, capture_output=True, text=True)
    assert all(k in r.stdout for k in KINDS)


def test_cli_rules_file_adds_level_and_keeps_default_vocab(tmp_path):
    extra = tmp_path / "mine.yaml"
    extra.write_text(
        "levels:\n  aliases_only:\n"
        "    rent_roll: {format: xlsx, defects: [{kind: header_alias, params: {count: 2}}]}\n"
        "    operations: {format: csv, defects: []}\n"
        "    osar: {format: xlsx, defects: []}\n"
        "    appraisal: {format: pdf, defects: []}\n"
    )
    r = subprocess.run([sys.executable, "-m", "avm.testkit.messy", "generate", "--spec-dir", str(SPECS / "office_a"),
                        "--out", str(tmp_path / "o"), "--level", "aliases_only", "--rules", str(extra)],
                       cwd=REPO, capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 0, r.stderr
    m = load_manifest(tmp_path / "o" / "office_a_aliases_only_0")
    assert [e["kind"] for e in m["defects"]] == ["header_alias", "header_alias"]


def test_cli_reports_spec_errors(tmp_path):
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "spec.yaml").write_text("name: bad\n")
    r = subprocess.run([sys.executable, "-m", "avm.testkit.messy", "generate", "--spec-dir", str(tmp_path / "bad"),
                        "--out", str(tmp_path / "o")], cwd=REPO, capture_output=True, text=True)  # fmt: skip
    assert r.returncode == 2 and "required key is missing" in r.stderr
