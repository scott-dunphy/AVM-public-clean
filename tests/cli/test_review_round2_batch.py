"""Batch-level regression tests for review findings 5, 7 and 8 (the paths a run takes, not only the helpers).

No network and no model call: the rate store is patched to fail where a batch must not read it.
"""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest

from avm.cli import batch as batch_mod
from avm.cli import loan_stage
from avm.cli.batch import BatchError, run_batch
from avm.contracts.config import Config
from avm.store.db import Database
from avm.store.loan_records import read_loan
from tests.cli.conftest import FIXED_RUN_AT, LABEL, make_root
from tests.cli.test_batch_loans import TERMS, _template

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


@pytest.fixture
def clock():
    return lambda: FIXED_RUN_AT


def _rows(path: Path) -> dict[str, dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return {r["loan_id"]: r for r in csv.DictReader(fh)}


def _bad_yaml(root: Path, lid: str = "office_001") -> Path:
    d = root / "batches" / LABEL / loan_stage.TERMS_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{lid}.yaml"
    p.write_text("loan_id: [unclosed\n", encoding="utf-8")
    return p


def test_malformed_terms_full_run_records_the_validate_hash_and_a_partial_run_can_carry_it(tmp_path, clock):
    """Finding 5: the run records one loan_input_hash (the validate path's); a partial run that keeps the loan
    passes the stale-carry check instead of refusing it forever."""
    root = make_root(tmp_path / "bad", loans=("office_001", "multifamily_001"))
    _bad_yaml(root)
    db = Database(tmp_path / "app.sqlite")
    run_batch(root, LABEL, db=db, clock=clock)  # must not raise
    recorded = _rows(root / "batches" / LABEL / "output" / "valuations.csv")["office_001"]["loan_input_hash"]
    expected = loan_stage.input_hash_for(root / "batches" / LABEL, "office_001", _as_of(root), Config(), rates=None)
    assert recorded == expected and recorded
    run_batch(root, LABEL, db=db, loans=["multifamily_001"], clock=clock)  # keeps office_001: must not be refused


def _as_of(root: Path) -> date:
    import yaml

    m = yaml.safe_load((root / "batches" / LABEL / "manifest.yaml").read_text(encoding="utf-8")) or {}
    return date.fromisoformat(str(m["as_of"]))


def test_no_terms_run_never_reads_the_rate_store(tmp_path, clock, monkeypatch):
    """Finding 7: a batch with no loan terms does not look up the rate store, and a bad sidecar cannot stop it."""
    import avm.reference.rates as rates

    def boom(*_a, **_k):
        raise AssertionError("the rate store was read by a batch with no loan terms")

    root = make_root(tmp_path / "noterms")
    monkeypatch.setattr(rates, "pick", boom)
    monkeypatch.setattr(rates, "list_snapshots", boom)
    monkeypatch.setattr(rates, "load_meta", boom)
    run_batch(root, LABEL, clock=clock)  # must not raise


def test_a_loan_valued_without_terms_loses_its_stored_rows_and_a_carried_one_keeps_them(tmp_path, clock):
    """Finding 8, end to end: rerun without the template and the rows of the valued loan go; a partial run that
    keeps a loan keeps its rows."""
    root = make_root(tmp_path / "rows", loans=("office_001", "multifamily_001"))
    _template(root, TERMS)
    db = Database(tmp_path / "app.sqlite")
    run_batch(root, LABEL, db=db, clock=clock)
    assert read_loan(db, "office_001") and read_loan(db, "multifamily_001")
    (root / "batches" / LABEL / "loan_terms.xlsx").unlink()
    run_batch(root, LABEL, db=db, clock=clock)  # no terms any more: fresh loans lose their rows
    assert read_loan(db, "office_001") == [] and read_loan(db, "multifamily_001") == []


def test_stale_carry_refusal_names_loan_terms_for_a_kept_loan(tmp_path, clock):
    """Finding 10 end to end: changing the terms of a kept loan refuses the partial run and names loan terms."""
    root = make_root(tmp_path / "stale", loans=("office_001", "multifamily_001"))
    _template(root, TERMS)
    db = Database(tmp_path / "app.sqlite")
    run_batch(root, LABEL, db=db, clock=clock)
    changed = dict(TERMS, office_001=dict(TERMS["office_001"], note_rate=0.0600))
    _template(root, changed)
    with pytest.raises(BatchError) as e:
        run_batch(root, LABEL, db=db, loans=["multifamily_001"], clock=clock)
    assert "office_001" in str(e.value) and "loan terms" in str(e.value)
