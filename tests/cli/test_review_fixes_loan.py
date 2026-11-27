"""Regression tests for the loan review findings 5, 7 and 8 (no network, no model call).

5. An unreadable loan-terms file is a loan input error with one hash, the same on the validate path and in a run.
7. The run manifest records only the curves loans used; a bad rate sidecar is logged and skipped.
8. A loan valued in a run without terms loses its stored rows; a carried loan keeps them.
"""

from __future__ import annotations

import logging
from datetime import date

import pytest

from avm.cli import loan_stage
from avm.cli.batch import LoanOutcome, _curves_used
from avm.contracts.config import Config
from avm.contracts.enums import LoanStatus
from avm.contracts.loan import DebtResult, LoanInput
from avm.contracts.enums import DebtStatus
from avm.reference import rates as ref
from avm.store.db import Database
from avm.store.loan_records import forget_loan, read_loan, record_loan
from tests.cli.conftest import LABEL, make_root
from tests.engine.loan.helpers import fixed_terms, loan_input
from tests.reference.test_rates import CD, eris_csv


def _bad_yaml(root):
    d = root / "batches" / LABEL / loan_stage.TERMS_DIR
    d.mkdir(parents=True, exist_ok=True)
    (d / "office_001.yaml").write_text("loan_id: [unclosed\n", encoding="utf-8")


def test_malformed_loan_terms_give_one_hash_on_the_validate_path_and_in_a_run(tmp_path):
    root = make_root(tmp_path, loans=("office_001",))
    _bad_yaml(root)
    batch_dir = root / "batches" / LABEL
    as_of = date(2026, 10, 15)
    h_validate = loan_stage.input_hash_for(batch_dir, "office_001", as_of, Config())
    assert h_validate is not None  # no exception: the error is the hash
    assert h_validate == loan_stage.input_hash_for(batch_dir, "office_001", as_of, Config())  # stable across calls
    stage = loan_stage.run(batch_dir, "office_001", as_of=as_of, cfg=Config(), result=None, grid=None)
    assert stage.loan_input_hash == h_validate
    assert stage.debt is not None and stage.debt.status is DebtStatus.INCOMPLETE
    assert any(f.rule_code == "V-LN-15" for f in stage.flags)


def test_outcomes_are_not_carried_unless_a_partial_run_kept_them():
    # the carried branch of _previous_outcomes sets carried=True; register_run then keeps the stored rows of that loan
    fresh = LoanOutcome("office_001", LoanStatus.OK, None)
    assert fresh.carried is False


def _curve_debt(curve_date: date) -> DebtResult:
    from avm.contracts.loan import RatePoint, RateCurve

    pts = (RatePoint(date=curve_date, df=1.0), RatePoint(date=date(2030, 1, 1), df=0.9))
    curve = RateCurve(curve="sofr", curve_date=curve_date, source="test", points=pts)
    inp: LoanInput = loan_input(fixed_terms()).model_copy(update={"curve": curve})
    return DebtResult(status=DebtStatus.OK, inputs=inp)


def test_manifest_curves_come_from_the_loans_that_used_them_only():
    a = LoanOutcome("float_001", LoanStatus.OK, None, debt=_curve_debt(date(2026, 10, 1)))
    b = LoanOutcome("office_001", LoanStatus.OK, None, debt=None)
    assert _curves_used([b]) == {}  # no loan with a curve: nothing recorded, nothing looked up
    assert _curves_used([a, b]) == {"sofr": "2026-10-01"}


def test_a_bad_rate_sidecar_is_skipped_with_a_warning(tmp_path, caplog):
    root = tmp_path / "avm_data"
    ref.store(root, "sofr", eris_csv(curve_date=CD, rate=0.04), curve_date=CD, source="eris", url=None,
              fetched_at=__import__("datetime").datetime(2026, 10, 2, tzinfo=__import__("datetime").UTC))
    meta = ref.curve_dir(root, "sofr") / f"{CD.isoformat()}.meta.json"
    meta.write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert ref.load_meta(root, "sofr", CD) is None
        assert ref.list_snapshots(root, "sofr") == []
    assert any("unreadable" in r.message for r in caplog.records)
    assert ref.pick(root, "sofr", date(2026, 10, 20), None) is None


def test_a_loan_valued_without_terms_loses_its_stored_rows(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    sched = [{"k": 1, "due": "2026-11-01", "accrual_start": "2026-10-01", "accrual_end": "2026-11-01", "days": 31,
              "rate": 0.06, "begin": 100.0, "interest": 0.5, "principal": 0.5, "balloon": 0.0, "payment": 1.0,
              "end": 99.5}]
    record_loan(db, "office_001", LABEL, debt_status="ok", loan_input_hash="h", terms={}, payment=1.0, balloon=0.0,
                maturity="2056-10-01", reviewed_by=None, reviewed_at=None, schedule=sched)
    assert read_loan(db, "office_001")
    forget_loan(db, "office_001", LABEL)
    assert read_loan(db, "office_001") == []


def test_store_flags_keep_valuation_flags_and_drop_loan_flags():
    """Review finding 10: V-LN flags stay in validation.csv; the store's flag rows never get them."""
    from avm.cli.batch import _store_flags
    from avm.contracts.flags import ValidationFlag
    from avm.contracts.enums import Severity

    val = ValidationFlag(rule_code="V-IN-01", severity=Severity.WARN, message="valuation flag")
    loan = ValidationFlag(rule_code="V-LN-03", severity=Severity.WARN, message="loan flag")
    o = LoanOutcome("office_001", LoanStatus.OK, None, flags=(val, loan))
    assert [f.rule_code for f in _store_flags([o])] == ["V-IN-01"]


def test_the_reviewer_of_an_override_is_carried_into_the_record():
    from avm.cli.batch import _reviewer
    from avm.contracts.provenance import Provenance
    from avm.contracts.enums import SourceType
    from datetime import date as _d

    terms = loan_input(fixed_terms()).terms
    assert _reviewer(terms) == (None, None)
    prov = Provenance(source_type=SourceType.OVERRIDE, reviewed_by="R. Reviewer", reviewed_at=_d(2026, 10, 15))
    reviewed = terms.model_copy(update={"note_rate": terms.note_rate.model_copy(update={"prov": prov})})
    assert _reviewer(reviewed) == ("R. Reviewer", "2026-10-15")


# ---- second round: findings 5, 7, 8 on the decision paths, and item 10's message (review round 2)
from types import SimpleNamespace  # noqa: E402

from avm.cli import batch as batch_mod  # noqa: E402
from avm.store.loan_records import store_loans  # noqa: E402


def _env(root, label=LABEL, cfg=None):
    return SimpleNamespace(root=root, label=label, batch_dir=root / "batches" / label, cfg=cfg or Config(),
                           manifest=SimpleNamespace(rate_curve_date=None))


def test_stale_message_names_loan_terms_when_only_the_loan_hash_differs_and_never_raises():
    carried = {"a": LoanOutcome("a", LoanStatus.OK, None, input_hash="h1", loan_input_hash="L1"),
               "b": LoanOutcome("b", LoanStatus.OK, None, input_hash="h2", loan_input_hash=None)}
    now = {"a": ("h1", "L2"), "b": ("h2", None)}  # "a": only the loan hash moved; "b" is not in the run's stale set
    msg = batch_mod._stale_message(["a"], carried, now)
    assert "a (loan terms:" in msg and "input_hash:" not in msg
    # a kept loan missing from the recomputed map does not raise a KeyError
    missing = batch_mod._stale_message(["a"], carried, {})
    assert missing.startswith("the input of a (") and "loan terms:" in missing


def test_malformed_terms_hash_on_the_failure_path_matches_the_validate_path(tmp_path):
    """Review finding 5: the failure path (``_loan_hash``, used by failed()) and the stage record the same hash, so a
    partial run's carry-forward comparison (input_hash, loan_input_hash) agrees with what was recorded."""
    root = make_root(tmp_path, loans=("office_001",))
    _bad_yaml(root)
    env = _env(root)
    as_of = date(2026, 10, 15)
    validate_hash = batch_mod._loan_hash(env, "office_001", as_of)
    stage = loan_stage.run(env.batch_dir, "office_001", as_of=as_of, cfg=Config(), result=None, grid=None)
    assert validate_hash is not None and validate_hash == stage.loan_input_hash


def test_no_terms_means_no_rate_store_read_on_the_validate_or_failure_path(tmp_path, monkeypatch):
    def boom(env):
        raise AssertionError("the rate store was read for a loan without terms")

    monkeypatch.setattr(batch_mod, "_rates", boom)
    root = make_root(tmp_path, loans=("office_001",))
    env = _env(root)
    assert batch_mod._loan_hash(env, "office_001", date(2026, 10, 15)) is None


def test_carried_loan_with_terms_keeps_the_curves_its_run_recorded_and_others_do_not(tmp_path):
    kept_floater = LoanOutcome("float", LoanStatus.OK, None, loan_input_hash="L", carried=True)
    kept_fixed_no_terms = LoanOutcome("fix", LoanStatus.OK, None, loan_input_hash=None, carried=True)
    assert batch_mod._curves_used([kept_floater], {"sofr": "2026-10-01"}) == {"sofr": "2026-10-01"}
    assert batch_mod._curves_used([kept_fixed_no_terms], {"sofr": "2026-10-01"}) == {}


def test_a_partial_run_forgets_only_fresh_loans_without_terms(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    sched = [{"k": 1, "due": "2026-11-01", "accrual_start": "2026-10-01", "accrual_end": "2026-11-01", "days": 31,
              "rate": 0.06, "begin": 100.0, "interest": 0.5, "principal": 0.5, "balloon": 0.0, "payment": 1.0,
              "end": 99.5}]
    rec = dict(loan_id="fresh", debt_status="ok", loan_input_hash="h", terms={}, payment=1.0, balloon=0.0,
               maturity="2056-10-01", reviewed_by=None, reviewed_at=None, schedule=sched)
    store_loans(db, LABEL, records=[rec, {**rec, "loan_id": "kept"}], forgets=[])
    fresh_no_terms = LoanOutcome("fresh", LoanStatus.OK, SimpleNamespace(loan_id="fresh"), debt=None)
    kept = LoanOutcome("kept", LoanStatus.OK, SimpleNamespace(loan_id="kept"), debt=None, carried=True)
    batch_mod._store_loan_rows(db, _env(tmp_path, LABEL), [fresh_no_terms, kept])
    assert read_loan(db, "fresh") == []
    assert read_loan(db, "kept")  # carried: the rows it had stay


def test_store_loans_is_all_or_nothing(tmp_path):
    db = Database(tmp_path / "app.sqlite")
    ok = dict(loan_id="x", debt_status="ok", loan_input_hash="h", terms={}, payment=1.0, balloon=0.0,
              maturity="2056-10-01", reviewed_by=None, reviewed_at=None,
              schedule=[{"k": 1, "due": "2026-11-01", "accrual_start": "2026-10-01", "accrual_end": "2026-11-01",
                         "days": 31, "rate": 0.06, "begin": 100.0, "interest": 0.5, "principal": 0.5, "balloon": 0.0,
                         "payment": 1.0, "end": 99.5}])
    store_loans(db, LABEL, records=[ok], forgets=[])
    before = read_loan(db, "x")
    broken = {**ok, "loan_id": "x", "schedule": [{"k": 1}]}  # a schedule row with no keys fails mid-transaction
    with pytest.raises(Exception):  # noqa: B017 - any failure in the write
        store_loans(db, LABEL, records=[broken], forgets=[])
    assert read_loan(db, "x") == before


def test_v_ln_rules_never_emit_a_fail_severity():
    import inspect

    from avm.validation import rules_loan

    assert "Severity.FAIL" not in inspect.getsource(rules_loan)


def test_a_misnamed_rate_sidecar_is_skipped_not_raised(tmp_path):
    """Finding 7: list_snapshots names the curve date from the file name; a bad name is skipped, not an exception."""
    root = tmp_path / "avm_data"
    d = ref.curve_dir(root, "sofr")
    d.mkdir(parents=True)
    (d / "not-a-date.meta.json").write_text("{}", encoding="utf-8")
    assert ref.list_snapshots(root, "sofr") == []
