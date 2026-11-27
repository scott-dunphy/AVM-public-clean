"""The NCREIF value benchmark in a batch (docs/VALUE_BENCHMARK_PLAN 4, 5): a synthetic vintage, the six golden loans.

Nothing here reads the network.  The point of these tests: the benchmark adds outputs and nothing else.  Status,
flags on ``result.flags``, the reconciled value and the review gate are the same with and without a vintage on file.
"""

from __future__ import annotations

import csv
import json

import pytest

from avm.cli.batch import run_batch
from tests.benchmark_helpers import write_vintage
from tests.cli.conftest import GOLDENS, LABEL, make_root

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


def _rows(path):
    with open(path, newline="") as fh:
        return {r["loan_id"]: r for r in csv.DictReader(fh)}


def _out(root):
    return root / "batches" / LABEL / "output"


@pytest.fixture
def with_vintage(tmp_path, clock):
    root = make_root(tmp_path / "with")
    write_vintage(root)
    run_batch(root, LABEL, clock=clock)
    return root


@pytest.fixture
def without_vintage(tmp_path, clock):
    root = make_root(tmp_path / "without")
    run_batch(root, LABEL, clock=clock)
    return root


def test_benchmark_columns_are_filled_and_nothing_else_moves(with_vintage, without_vintage):
    a, b = _rows(_out(with_vintage) / "valuations.csv"), _rows(_out(without_vintage) / "valuations.csv")
    assert list(a) == list(b) == list(GOLDENS)
    for lid in GOLDENS:
        for col in ("status", "value_reconciled", "value_reconciled_unrounded", "n_fail", "n_warn", "confidence_is_absent"):
            if col in a[lid]:
                assert a[lid][col] == b[lid][col], (lid, col)
    # data center has no benchmark (plan Q7); the others have a range, position and cell
    assert a["datacenter_002"]["benchmark_value"] == ""
    for lid in GOLDENS:
        if lid == "datacenter_002":
            continue
        row = a[lid]
        assert row["benchmark_vintage"] == "2026Q3", lid
        assert float(row["benchmark_low"]) < float(row["benchmark_value"]) < float(row["benchmark_high"]), lid
        assert row["benchmark_position"] in ("below", "inside", "above"), lid
        assert row["benchmark_cut"], lid


def test_flags_on_validation_csv_only(with_vintage, without_vintage):
    v = list(csv.DictReader(open(_out(with_vintage) / "validation.csv", newline="")))
    codes = {r["rule_code"] for r in v}
    assert codes & {"V-EN-21", "V-EN-22"}, "a benchmark flag reaches validation.csv"
    base = list(csv.DictReader(open(_out(without_vintage) / "validation.csv", newline="")))
    assert {r["rule_code"] for r in base} & {"V-EN-21", "V-EN-22"} == set()
    # the valuation documents carry no benchmark flag on result.flags
    for lid in GOLDENS:
        doc = json.loads((_out(with_vintage) / "bridge" / f"{lid}.json").read_text())
        assert not [f for f in doc["flags"] if f["rule_code"] in ("V-EN-21", "V-EN-22")], lid


def test_bridge_json_and_manifest_carry_the_benchmark(with_vintage):
    doc = json.loads((_out(with_vintage) / "bridge" / "office_001.json").read_text())
    bm = doc["benchmark"]
    assert bm["status"] == "ok" and bm["vintage"] == "2026Q3" and len(bm["vintage_sha256"]) == 64
    assert bm["cut"]["geo_level"] == "cbsa" and bm["cut"]["geo_code"] == "99901"
    man = json.loads((_out(with_vintage) / "run_manifest.json").read_text())
    assert man["value_benchmark"]["vintage"] == "2026Q3"
    assert "value_benchmark" not in man["reference_vintages"]  # never a _vintages key


def test_without_a_vintage_no_benchmark_appears(without_vintage):
    doc = json.loads((_out(without_vintage) / "bridge" / "office_001.json").read_text())
    assert "benchmark" not in doc
    man = json.loads((_out(without_vintage) / "run_manifest.json").read_text())
    assert "value_benchmark" not in man


def test_data_center_is_not_applicable(with_vintage):
    doc = json.loads((_out(with_vintage) / "bridge" / "datacenter_002.json").read_text())
    assert doc["benchmark"]["status"] == "not_applicable"


def test_embed_cell_false_removes_cell_figures(tmp_path, clock):
    root = make_root(tmp_path / "noembed")
    write_vintage(root)
    cfg = root / "reference" / "config" / "avm.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("value_benchmark:\n  embed_cell: false\n")
    run_batch(root, LABEL, clock=clock)
    doc = json.loads((_out(root) / "bridge" / "office_001.json").read_text())
    bm = doc["benchmark"]
    assert bm["value"] is not None and bm["ratio"] is not None
    for k in ("per_quantity_median", "per_quantity_low", "per_quantity_high", "mean", "sd", "mu", "sigma"):
        assert bm.get(k) is None, k


def test_a_partial_run_is_not_refused_by_a_new_vintage(with_vintage, clock):
    # a new benchmark vintage is informational: the partial run keeps the other loans and does not refuse
    from avm.reference import value_benchmark as vb
    from tests.benchmark_helpers import cell_rows
    vb.store(vb.vintage_dir(with_vintage), "2026Q4", cell_rows(quarters=(20263, 20264)),
             built_at="2027-02-01T00:00:00+00:00", source="synthetic")
    run_batch(with_vintage, LABEL, clock=clock, loans=["office_001"])
    assert list(_rows(_out(with_vintage) / "valuations.csv")) == list(GOLDENS)


def test_manifest_lists_the_vintage_resolved_once_and_the_kept_loans_vintages(tmp_path, clock):
    """review 2026-11-25: the batch's vintage is recorded once; a partial run's kept loans keep their own vintage and
    the manifest lists the set of vintages the loans carry."""
    from avm.reference import value_benchmark as vb
    from tests.benchmark_helpers import cell_rows
    root = make_root(tmp_path / "set")
    write_vintage(root)
    run_batch(root, LABEL, clock=clock)
    vb.store(vb.vintage_dir(root), "2026Q4", cell_rows(quarters=(20263, 20264)),
             built_at="2027-02-01T00:00:00+00:00", source="synthetic")
    run_batch(root, LABEL, clock=clock, loans=["office_001"])
    man = json.loads((_out(root) / "run_manifest.json").read_text())
    assert man["value_benchmark"]["vintage"] == "2026Q4"  # the batch's one resolved vintage
    assert man["value_benchmark_vintages"] == ["2026Q3", "2026Q4"]  # kept loans from 2026Q3, the rest from 2026Q4
    rows = _rows(_out(root) / "valuations.csv")
    assert rows["multifamily_001"]["benchmark_vintage"] == "2026Q3"
    assert rows["office_001"]["benchmark_vintage"] == "2026Q4"


def test_vintage_is_read_once_per_batch(with_vintage, clock, monkeypatch):
    from avm.reference import value_benchmark as vb
    calls = []
    real = vb.load

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(vb, "load", counting)
    run_batch(with_vintage, LABEL, clock=clock)
    assert len(calls) == 1


def test_switched_off_means_no_read_and_no_manifest_entry(tmp_path, clock, monkeypatch):
    from avm.reference import value_benchmark as vb
    root = make_root(tmp_path / "switched_off")
    write_vintage(root)
    cfg = root / "reference" / "config" / "avm.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("value_benchmark:\n  enabled: false\n")

    def boom(*a, **k):
        raise AssertionError("no vintage read when the benchmark is off")
    monkeypatch.setattr(vb, "load", boom)
    run_batch(root, LABEL, clock=clock)
    man = json.loads((_out(root) / "run_manifest.json").read_text())
    assert "value_benchmark" not in man and "value_benchmark_vintages" not in man
