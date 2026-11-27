"""The benchmark stage and its rules (docs/VALUE_BENCHMARK_PLAN 4.1, 4.2): V-EN-21 and V-EN-22 reach the flags output
only, a failing stage never changes a valuation, and a refused vintage file is reported and never used."""

from __future__ import annotations

import csv
import json

import pytest

from avm.cli import benchmark_stage
from avm.cli.batch import run_batch
from avm.contracts import Config, RuleSetting, Severity
from avm.contracts.benchmark import ValueBenchmark, ValueBenchmarkSettings
from avm.reference import value_benchmark as vb
from avm.validation import run_engine
from avm.validation.runner import run_benchmark
from tests.benchmark_helpers import write_vintage
from tests.cli.conftest import GOLDENS, LABEL, make_root

BASE = dict(basis="sf", quantity=1e5, value=3e7, low=2e7, high=4e7, p25=2.5e7, p75=3.5e7, prop_count=50,
            quarter=20263, vintage="2026Q3", dcf_value=3e7, dcf_per_quantity=300.0, ratio=1.0, percentile=0.5,
            position="inside", lag_quarters=0)


def _codes(flags):
    return sorted(f.rule_code for f in flags)


def test_inside_range_gives_no_v_en_21():
    assert _codes(run_benchmark(ValueBenchmark(status="ok", **BASE), Config(), "L1")) == []


def test_outside_range_warns_with_ratio_and_percentile():
    bm = ValueBenchmark(status="ok", **{**BASE, "dcf_value": 5e7, "ratio": 5 / 3, "percentile": 0.99,
                                        "position": "above", "dcf_per_quantity": 500.0})
    fl = run_benchmark(bm, Config(), "L1")
    assert _codes(fl) == ["V-EN-21"] and fl[0].severity is Severity.WARN
    assert "above the NCREIF P90" in fl[0].message and "ratio DCF/median 1.67" in fl[0].message
    assert "percentile 99%" in fl[0].message and fl[0].loan_id == "L1"


def test_no_dcf_value_is_not_evaluated():
    assert _codes(run_benchmark(ValueBenchmark(status="ok", **{**BASE, "dcf_value": None, "position": None}))) == []


def test_no_benchmark_and_fallback_give_info():
    assert _codes(run_benchmark(ValueBenchmark(status="no_data", note="no cell"))) == ["V-EN-22"]
    assert run_benchmark(ValueBenchmark(status="no_data", note="no cell"))[0].severity is Severity.INFO
    fb = ValueBenchmark(status="ok", **BASE, trail=({"rank": 0, "geo_level": "cbsa", "geo_code": "99901",
                                                     "property_type": "Office", "age_band": "2000_2009",
                                                     "reason": "masked"},))
    assert _codes(run_benchmark(fb)) == ["V-EN-22"]


def test_lag_above_the_limit_gives_info():
    bm = ValueBenchmark(status="ok", **{**BASE, "lag_quarters": 3})
    assert _codes(run_benchmark(bm, Config(), None)) == ["V-EN-22"]


def test_config_can_switch_a_rule_off_or_change_its_severity():
    bm = ValueBenchmark(status="ok", **{**BASE, "dcf_value": 5e7, "position": "above", "percentile": 0.99})
    off = Config(validation={"V-EN-21": RuleSetting(severity=Severity.INFO)})
    assert run_benchmark(bm, off)[0].severity is Severity.INFO


def test_benchmark_flags_never_enter_run_engine():
    # the engine rules are the stage ``engine``; the benchmark rules are stage ``benchmark``
    from avm.validation.registry import RULES
    assert RULES["V-EN-21"].stage == "benchmark" and RULES["V-EN-22"].stage == "benchmark"


def test_settings_default_is_on_and_embed_cell_on():
    s = ValueBenchmarkSettings()
    assert s.enabled and s.embed_cell and s.min_prop_count == 10 and s.sigma_floor == 0.25


def test_no_vintage_on_file_gives_no_stage_output(tmp_path):
    root = make_root(tmp_path / "nov")
    v, note = benchmark_stage.resolve_vintage(root)
    assert v is None and note is None


def test_tampered_vintage_is_refused_and_reported(tmp_path, clock):
    root = make_root(tmp_path / "tamper")
    write_vintage(root)
    csvp = vb.vintage_dir(root) / "2026Q3.csv"
    csvp.write_text(csvp.read_text() + "\n")  # sha no longer matches the sidecar
    v, note = benchmark_stage.resolve_vintage(root)
    assert v is None and note and "sha mismatch" in note
    run_batch(root, LABEL, clock=clock)  # the batch still runs, with no benchmark
    rows = list(csv.DictReader(open(root / "batches" / LABEL / "output" / "validation.csv", newline="")))
    assert any(r["rule_code"] == "V-EN-22" and "value benchmark not used" in r["message"] for r in rows)
    doc = json.loads((root / "batches" / LABEL / "output" / "bridge" / "office_001.json").read_text())
    assert doc["benchmark"]["status"] == "no_data"


def test_failing_stage_leaves_the_valuation_unchanged(tmp_path, clock, monkeypatch):
    base_root = make_root(tmp_path / "base")
    write_vintage(base_root)
    run_batch(base_root, LABEL, clock=clock)
    base = list(csv.DictReader(open(base_root / "batches" / LABEL / "output" / "valuations.csv", newline="")))

    def boom(*a, **k):
        raise RuntimeError("stage broke")

    root = make_root(tmp_path / "boom")
    write_vintage(root)
    monkeypatch.setattr(benchmark_stage, "run", boom)
    run_batch(root, LABEL, clock=clock)
    rows = list(csv.DictReader(open(root / "batches" / LABEL / "output" / "valuations.csv", newline="")))
    keys = ("loan_id", "status", "value_reconciled", "value_dcf", "n_warn", "n_fail", "confidence", "review_status")
    for a, b in zip(base, rows):
        assert {k: a.get(k) for k in keys} == {k: b.get(k) for k in keys}, a["loan_id"]
        assert b["benchmark_value"] == ""
    errs = (root / "batches" / LABEL / "output" / "errors.log").read_text()
    assert '"stage":"benchmark"' in errs and "stage broke" in errs
    assert [r["loan_id"] for r in rows] == list(GOLDENS)


def test_switched_off_reads_nothing(tmp_path, monkeypatch):
    """review 2026-11-25: with value_benchmark.enabled false the vintage is not loaded at all."""
    root = make_root(tmp_path / "off")
    write_vintage(root)

    def boom(*a, **k):
        raise AssertionError("the vintage must not be read when the benchmark is off")
    monkeypatch.setattr(vb, "load", boom)
    assert benchmark_stage.resolve_vintage(root, enabled=False) == (None, None)


def test_unreadable_vintage_is_a_note_that_names_no_path(tmp_path, monkeypatch):
    root = make_root(tmp_path / "unreadable")
    write_vintage(root)

    def unreadable(*a, **k):
        raise OSError("/private/secret/path.csv")
    monkeypatch.setattr(vb, "load", unreadable)
    v, note = benchmark_stage.resolve_vintage(root)
    assert v is None and note == "value benchmark not used: unreadable (OSError)"
    assert "secret" not in note  # the note names the kind of failure, never a path


def test_parse_failure_is_caught_too(tmp_path, monkeypatch):
    import csv as csvmod
    root = make_root(tmp_path / "parse")
    write_vintage(root)

    def bad_csv(*a, **k):
        raise csvmod.Error("line contains NUL")
    monkeypatch.setattr(vb, "load", bad_csv)
    v, note = benchmark_stage.resolve_vintage(root)
    assert v is None and note == "value benchmark not used: unreadable (Error)"


def test_floor_above_cap_is_refused():
    import pydantic
    with pytest.raises(pydantic.ValidationError, match="sigma_floor"):
        ValueBenchmarkSettings(sigma_floor=0.5, sigma_cap=0.25)
    assert ValueBenchmarkSettings(sigma_floor=0.25, sigma_cap=0.25).sigma_cap == 0.25
