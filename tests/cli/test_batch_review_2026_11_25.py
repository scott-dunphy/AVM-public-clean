"""Review findings of 2026-11-25 for the batch runner: thread-scoped guard, code fingerprint, dead workers, loan-stage
hash, sign-off carried by a partial run, forgotten loan terms, reviewed-extract test.  Fake data only; no network."""

from __future__ import annotations

import json
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from concurrent.futures.process import BrokenProcessPool

from avm.ai.errors import ModelCallForbidden
from avm.ai.guard import ensure_model_calls_allowed, model_calls_forbidden
from avm.cli import batch as batch_mod
from avm.cli import loan_stage
from avm.cli.batch import BatchError, LoanOutcome, code_fingerprint, run_batch, run_loans
from avm.contracts import LoanStatus, ReviewGate, ReviewSignoff, ReviewStatus
from tests.cli.conftest import GOLDENS, LABEL


def _out(root: Path) -> Path:
    return root / "batches" / LABEL / "output"


def _manifest(root: Path) -> dict:
    return json.loads((_out(root) / "run_manifest.json").read_text())


def _other_thread_may_call_models() -> bool:
    try:
        ensure_model_calls_allowed("probe")
    except ModelCallForbidden:
        return False
    return True


# ---------------------------------------------------------------- guard is scoped to the batch's thread


def test_a_batch_forbids_model_calls_on_its_own_thread_only(root, clock, monkeypatch):
    """Other threads of the process (the web app's MetIQ work) are not stopped while a batch values (review 2026-11-25)."""
    seen: dict[str, bool] = {}
    real = batch_mod.run_loans

    def spy(env, loans, staging, **kw):
        assert model_calls_forbidden()  # the batch's own thread: forbidden
        t = threading.Thread(target=lambda: seen.update(other=_other_thread_may_call_models()))
        t.start()
        t.join()
        return real(env, loans, staging, **kw)

    monkeypatch.setattr(batch_mod, "run_loans", spy)
    run_batch(root, LABEL, clock=clock)
    assert seen == {"other": True}
    assert not model_calls_forbidden()  # and the guard is off again afterwards


# ---------------------------------------------------------------- code fingerprint


def test_code_fingerprint_is_recorded_and_checked_by_a_partial_run(root, clock, monkeypatch):
    run_batch(root, LABEL, clock=clock)
    fp = code_fingerprint()
    assert len(fp) == 64 and fp == code_fingerprint()  # deterministic within a process
    assert _manifest(root)["code_hash"] == fp
    run_batch(root, LABEL, clock=clock, loans=["office_001"])  # same code: a partial run is allowed

    # the version string is unchanged, but the source differs: refused (the version alone did not change with the code)
    monkeypatch.setattr(batch_mod, "code_fingerprint", lambda: "0" * 64)
    with pytest.raises(BatchError, match="source changed"):
        run_batch(root, LABEL, clock=clock, loans=["office_001"])


def test_a_manifest_without_a_fingerprint_forces_a_full_run(root, clock):
    run_batch(root, LABEL, clock=clock)
    mf = _out(root) / "run_manifest.json"
    doc = json.loads(mf.read_text())
    doc.pop("code_hash", None)
    mf.write_text(json.dumps(doc))
    with pytest.raises(BatchError, match="predates the code fingerprint"):
        run_batch(root, LABEL, clock=clock, loans=["office_001"])


# ---------------------------------------------------------------- dead worker processes


class _Future:
    def __init__(self, value=None, exc: BaseException | None = None):
        self._value, self._exc = value, exc

    def result(self):
        if self._exc is not None:
            raise self._exc
        return self._value

    def cancel(self) -> bool:
        return True


def _loan(lid: str) -> SimpleNamespace:
    return SimpleNamespace(loan_id=lid, as_of=date(2026, 9, 30), property_name=f"P {lid}",
                           property_type=SimpleNamespace(value="office"), current_balance=1_000_000.0)


def _env(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(root=tmp_path, batch_dir=tmp_path, run_at=datetime(2026, 11, 25, tzinfo=UTC),
                           manifest=SimpleNamespace(as_of=date(2026, 9, 30)))


def _pool_fake(script, calls):
    """A fake ProcessPoolExecutor: ``script(attempt, loan_id)`` returns the exception a loan's worker dies with, or None
    for an outcome.  Each pool is one attempt, numbered in creation order."""

    class FakePool:
        def __init__(self, *a, max_workers=None, **kw):
            calls["pools"].append(max_workers)
            self.attempt = len(calls["pools"])

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, args):
            lid = args[0].loan_id
            exc = script(self.attempt, lid)
            if exc is not None:
                return _Future(exc=exc)
            return _Future(LoanOutcome(lid, LoanStatus.OK, None))

    return FakePool


def test_a_poison_loan_fails_alone_and_the_loans_lost_with_its_worker_are_valued(tmp_path, monkeypatch):
    """Pool 1 dies on B (C, queued behind it, is lost with the pool).  B alone in a fresh pool dies again: FAILED_ENGINE at
    stage ``worker``.  C alone is valued, and A (returned by pool 1) is kept, all in loan order (review 2026-11-25)."""
    calls = {"pools": []}

    def script(attempt, lid):
        if attempt == 1:
            return BrokenProcessPool("worker killed") if lid in ("B", "C") else None
        return BrokenProcessPool("worker killed again") if lid == "B" else None

    monkeypatch.setattr(batch_mod, "ProcessPoolExecutor", _pool_fake(script, calls))
    staging = tmp_path / "staging"
    (staging / batch_mod.ENGINE_INPUT_DIR).mkdir(parents=True)
    (staging / batch_mod.ENGINE_INPUT_DIR / "B.json").write_text("{}")
    out = run_loans(_env(tmp_path), [_loan("A"), _loan("B"), _loan("C")], staging, workers=2)
    assert [o.loan_id for o in out] == ["A", "B", "C"]
    assert [o.status for o in out] == [LoanStatus.OK, LoanStatus.FAILED_ENGINE, LoanStatus.OK]
    assert out[1].errors[0].stage == "worker" and out[1].errors[0].exception == "BrokenProcessPool"
    assert out[1].row.loan_id == "B" and out[1].row.status is LoanStatus.FAILED_ENGINE
    assert not (staging / batch_mod.ENGINE_INPUT_DIR / "B.json").exists()  # its staged engine input is removed too
    assert calls["pools"] == [2, 1, 1]  # one shared pool, then one fresh single-worker pool per lost loan


def test_a_worker_that_breaks_once_is_retried_alone_and_succeeds(tmp_path, monkeypatch):
    calls = {"pools": []}

    def script(attempt, lid):
        return BrokenProcessPool("killed") if attempt == 1 else None

    monkeypatch.setattr(batch_mod, "ProcessPoolExecutor", _pool_fake(script, calls))
    monkeypatch.setattr(batch_mod.Resources, "build", classmethod(lambda cls, env: None))
    out = run_loans(_env(tmp_path), [_loan("A"), _loan("B")], None, workers=2)
    assert [(o.loan_id, o.status) for o in out] == [("A", LoanStatus.OK), ("B", LoanStatus.OK)]
    assert calls["pools"] == [2, 1, 1]


def test_a_systemic_start_up_failure_raises_the_real_error_and_does_not_fail_every_loan(tmp_path, monkeypatch):
    """Nothing comes back from the pool and the worker's start-up raises: the original error is raised, and no loan is
    written as FAILED_ENGINE (review 2026-11-25)."""
    calls = {"pools": []}

    def script(attempt, lid):
        return BrokenProcessPool("initializer failed")

    def boom(cls, env):
        raise ValueError("assumption library missing")

    monkeypatch.setattr(batch_mod, "ProcessPoolExecutor", _pool_fake(script, calls))
    monkeypatch.setattr(batch_mod.Resources, "build", classmethod(boom))
    with pytest.raises(ValueError, match="assumption library missing"):
        run_loans(_env(tmp_path), [_loan("A"), _loan("B"), _loan("C")], None, workers=2)
    assert calls["pools"] == [2]  # no retry pools: the failure is systemic



# ---------------------------------------------------------------- loan stage failure keeps the loan input hash


def test_a_loan_stage_failure_still_records_loan_input_hash(root, clock, monkeypatch):
    def broken_stage(*a, **kw):
        raise RuntimeError("loan stage broke")

    monkeypatch.setattr(loan_stage, "run", broken_stage)
    monkeypatch.setattr(loan_stage, "has_terms", lambda batch_dir, lid: True)
    monkeypatch.setattr(loan_stage, "input_hash_for", lambda *a, **kw: "LOANHASH")
    rep = run_batch(root, LABEL, clock=clock)
    assert {o.loan_id: o.loan_input_hash for o in rep.outcomes} == {lid: "LOANHASH" for lid in GOLDENS}
    assert _manifest(root)["loan_input_hashes"] == {lid: "LOANHASH" for lid in GOLDENS}
    assert "loan stage broke" in (_out(root) / "errors.log").read_text()


# ---------------------------------------------------------------- a partial run applies a sign-off given since


def test_a_partial_run_values_again_a_kept_loan_whose_signoff_since_changed_its_gate(root, clock):
    """A kept loan with a sign-off given after the output was written is valued again (its gate changes to FINAL), so its
    bridge says FINAL; a carried bridge would still say NEEDS_REVIEW (review 2026-11-25)."""
    run_batch(root, LABEL, clock=clock)
    mf = _out(root) / "run_manifest.json"
    doc = json.loads(mf.read_text())
    rec = next(x for x in doc["loans"] if x["loan_id"] == "storage_001")
    rec["review_status"] = ReviewGate.NEEDS_REVIEW.value  # as if its serious flags were not yet signed off
    mf.write_text(json.dumps(doc))
    bj = _out(root) / "bridge" / "storage_001.json"
    bridge = json.loads(bj.read_text())
    bridge["meta"]["review_status"] = ReviewGate.NEEDS_REVIEW.value
    bj.write_text(json.dumps(bridge))
    so = ReviewSignoff(loan_id="storage_001", input_hash=rec["input_hash"], approved_by="Reviewer",
                       approved_at=date(2026, 11, 25), batch_label=LABEL, serious_flags=())
    pdir = root / "properties" / "storage_001"
    (pdir / "review_signoff.json").write_text(so.model_dump_json(indent=2))

    run_batch(root, LABEL, clock=clock, loans=["office_001"])
    rec2 = next(x for x in _manifest(root)["loans"] if x["loan_id"] == "storage_001")
    assert rec2["review_status"] == ReviewGate.FINAL.value
    assert json.loads((_out(root) / "bridge" / "storage_001.json").read_text())["meta"]["review_status"] \
        == ReviewGate.FINAL.value


# ---------------------------------------------------------------- reviewed extract is also the PDF on file


def test_reviewed_extract_must_be_of_the_pdf_on_file():
    ex = SimpleNamespace(status=ReviewStatus.REVIEWED, appraisal_sha256="AB12")
    assert batch_mod._extract_reviewed(SimpleNamespace(extract=ex, pdf_sha256="ab12")) is ex
    assert batch_mod._extract_reviewed(SimpleNamespace(extract=ex, pdf_sha256=None)) is ex
    assert batch_mod._extract_reviewed(SimpleNamespace(extract=ex, pdf_sha256="ff00")) is None  # another appraisal
    draft = SimpleNamespace(status=ReviewStatus.DRAFT, appraisal_sha256="ab12")
    assert batch_mod._extract_reviewed(SimpleNamespace(extract=draft, pdf_sha256=None)) is None
    assert batch_mod._extract_reviewed(SimpleNamespace(extract=None, pdf_sha256=None)) is None


# ---------------------------------------------------------------- loan terms forgotten only for valued loans


def test_only_a_valued_loan_without_terms_forgets_its_stored_terms(monkeypatch):
    from avm.store import loan_records

    seen: dict[str, list] = {}
    monkeypatch.setattr(loan_records, "store_loans",
                        lambda db, label, records, forgets: seen.update(forgets=list(forgets)))
    outs = [
        LoanOutcome("valued", LoanStatus.OK, SimpleNamespace(loan_id="valued")),
        LoanOutcome("failed_input", LoanStatus.FAILED_INPUT, SimpleNamespace(loan_id="failed_input")),
        LoanOutcome("kept", LoanStatus.OK, SimpleNamespace(loan_id="kept"), carried=True),
    ]
    batch_mod._store_loan_rows(None, SimpleNamespace(label=LABEL), outs)
    assert seen["forgets"] == ["valued"]


def test_a_loan_that_kills_its_own_retry_fails_alone_and_is_not_a_systemic_failure(tmp_path, monkeypatch):
    """Only B kills its worker, also when run alone: B is FAILED_ENGINE, A and C are valued (review 2026-11-25)."""
    calls = {"pools": []}

    def script(attempt, lid):
        if attempt == 1:
            return BrokenProcessPool("worker killed") if lid in ("B", "C") else None
        return BrokenProcessPool("again") if lid == "B" else None

    monkeypatch.setattr(batch_mod, "ProcessPoolExecutor", _pool_fake(script, calls))
    monkeypatch.setattr(batch_mod.Resources, "build", classmethod(lambda cls, env: None))
    out = run_loans(_env(tmp_path), [_loan("A"), _loan("B"), _loan("C")], None, workers=2)
    assert [o.status for o in out] == [LoanStatus.OK, LoanStatus.FAILED_ENGINE, LoanStatus.OK]


def test_when_every_loan_kills_its_own_worker_too_the_error_is_raised_not_written_per_loan(tmp_path, monkeypatch):
    """Every pool dies, every loan run alone dies too: a systemic failure.  The error is raised; no loan is written as
    FAILED_ENGINE (review 2026-11-25)."""
    calls = {"pools": []}
    monkeypatch.setattr(batch_mod, "ProcessPoolExecutor",
                        _pool_fake(lambda attempt, lid: BrokenProcessPool("always"), calls))
    monkeypatch.setattr(batch_mod.Resources, "build", classmethod(lambda cls, env: None))
    with pytest.raises(BrokenProcessPool):
        run_loans(_env(tmp_path), [_loan("A"), _loan("B")], None, workers=2)
    assert calls["pools"] == [2, 1, 1]
