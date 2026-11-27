"""Registry sync from batch output files."""

from __future__ import annotations

from avm.store import RegistryRepo
from avm.store.sync import batch_labels, sync_all, sync_batch


def test_sync_registers_run(db, docs, fake):
    res = sync_batch(db, docs, fake.BATCH)
    assert res.created and res.n_valuations == 3 and res.n_flags == 4 and not res.skipped
    reg = RegistryRepo(db)
    run = reg.run(res.run_id)
    assert run["batch_label"] == fake.BATCH and run["n_loans"] == 3
    assert run["counts"] == {"OK": 1, "OK_WITH_WARNINGS": 1, "FAILED_INPUT": 1}
    assert run["flag_counts"] == {"fail": 1, "warn": 2, "info": 1}
    assert run["valuations_path"] == "batches/2099Q1/output/valuations.csv" and len(run["valuations_sha256"]) == 64
    assert reg.batch(fake.BATCH)["as_of"] == "2099-03-31"
    assert reg.batch(fake.BATCH)["manifest_path"] == "batches/2099Q1/manifest.yaml"


def test_sync_is_idempotent(db, docs, fake):
    a = sync_batch(db, docs, fake.BATCH)
    b = sync_batch(db, docs, fake.BATCH)
    assert a.run_id == b.run_id and not b.created
    assert len(RegistryRepo(db).runs(fake.BATCH)) == 1


def test_changed_outputs_make_a_new_run(db, docs, data_root, fake):
    first = sync_batch(db, docs, fake.BATCH).run_id
    vals = [dict(v) for v in fake.VALUATIONS]
    vals[0]["value_reconciled"] = 12_600_000.0
    (data_root / "batches/2099Q1/output/valuations.csv").write_text(fake.valuations_csv(vals))
    second = sync_batch(db, docs, fake.BATCH)
    assert second.created and second.run_id != first
    reg = RegistryRepo(db)
    assert reg.latest_run_id(fake.BATCH) == second.run_id
    assert reg.valuation_row(first, "FAKE-001")["value_reconciled"] == 12_500_000.0
    assert reg.valuation_row(second.run_id, "FAKE-001")["value_reconciled"] == 12_600_000.0


def test_library_revision_from_run_manifest(tmp_path, fake, repo, db):
    from avm.store import LocalFolder

    root = fake.make_data_root(tmp_path / "r2", run_manifest={
        "batch_label": fake.BATCH, "started_at": "2099-04-01T00:00:00", "code_version": "fake-0",
        "reference_vintages": {"assumptions_revision": 1}, "counts": {"OK": 1}})
    res = sync_batch(db, LocalFolder(root), fake.BATCH)
    run = RegistryRepo(db).run(res.run_id)
    assert run["library_revision"] == 1 and run["library_revision_source"] == "manifest"
    assert run["code_version"] == "fake-0" and run["counts"] == {"OK": 1}
    assert run["manifest_path"] == "batches/2099Q1/output/run_manifest.json"


def test_library_revision_from_csv_sha(tmp_path, fake, repo, db, docs):
    from avm.store import LocalFolder
    from avm.store.documents import sha256_of

    sha = sha256_of(docs, "reference/assumptions/assumptions.csv")
    root = fake.make_data_root(tmp_path / "r3", run_manifest={"reference_vintages": {"assumptions_sha256": sha}})
    run = RegistryRepo(db).run(sync_batch(db, LocalFolder(root), fake.BATCH).run_id)
    assert (run["library_revision"], run["library_revision_source"]) == (1, "manifest")


def test_library_revision_inferred_without_manifest(db, docs, repo, fake):
    run = RegistryRepo(db).run(sync_batch(db, docs, fake.BATCH).run_id)
    assert (run["library_revision"], run["library_revision_source"]) == (1, "inferred")


def test_a_bad_validation_row_refuses_the_whole_run(db, docs, data_root, fake):
    """A run registered without a row of its output would be short of it for good: nothing is registered (review
    2026-11-25); the same sync works once the file reads cleanly."""
    flags = list(fake.FLAGS) + [{"loan_id": "FAKE-001", "rule_code": "NOT-A-CODE", "severity": "warn", "message": "x"}]
    (data_root / "batches/2099Q1/output/validation.csv").write_text(fake.validation_csv(flags))
    res = sync_batch(db, docs, fake.BATCH)
    assert res.run_id is None and not res.created
    assert any("validation.csv row 6" in m for m in res.skipped) and any("not registered" in m for m in res.skipped)
    assert RegistryRepo(db).runs(fake.BATCH) == []
    (data_root / "batches/2099Q1/output/validation.csv").write_text(fake.validation_csv(fake.FLAGS))
    assert sync_batch(db, docs, fake.BATCH).created


def test_a_bad_valuations_row_refuses_the_whole_run(db, docs, data_root, fake):
    rows = [dict(fake.VALUATIONS[0], status="NOT_A_STATUS")] + list(fake.VALUATIONS[1:])
    (data_root / "batches/2099Q1/output/valuations.csv").write_text(fake.valuations_csv(rows))
    res = sync_batch(db, docs, fake.BATCH)
    assert res.run_id is None and not res.created and res.n_valuations == 0
    assert any("valuations.csv row 2" in m for m in res.skipped)
    assert RegistryRepo(db).runs(fake.BATCH) == []


def test_batch_without_outputs_is_skipped(db, docs, data_root):
    (data_root / "batches/2099Q2").mkdir(parents=True)
    assert batch_labels(docs) == ["2099Q1"]
    assert sync_batch(db, docs, "2099Q2").skipped
    assert [r.batch_label for r in sync_all(db, docs)] == ["2099Q1"]


def test_valuation_queries(db, docs, fake):
    run_id = sync_batch(db, docs, fake.BATCH).run_id
    reg = RegistryRepo(db)
    assert [r["loan_id"] for r in reg.valuations(run_id, sort="value_reconciled", descending=True)] == [
        "FAKE-002", "FAKE-001", "FAKE-003"]  # blank value sorts last
    assert [r["loan_id"] for r in reg.valuations(run_id, property_type="office")] == ["FAKE-001"]
    assert [r["loan_id"] for r in reg.valuations(run_id, cbsa_code="99901")] == ["FAKE-001", "FAKE-003"]
    by_loan = {r["loan_id"]: r for r in reg.flags_by_loan(run_id)}
    assert (by_loan["FAKE-002"]["n_warn"], by_loan["FAKE-003"]["n_fail"], by_loan["FAKE-001"]["n_info"]) == (2, 1, 1)
    assert reg.flag_summary(run_id)[0]["rule_code"] == "V-IN-01"


def test_sync_reads_what_the_reporting_writers_emit(tmp_path, fake, db, repo):
    """Files written by avm.reporting.portfolio_csv and a RunManifest dump parse without skips."""
    from datetime import datetime

    from avm.contracts import LoanStatus, RunManifest, RunManifestLoan, ValidationFlag, ValuationRow
    from avm.reporting import portfolio_csv
    from avm.store import LocalFolder

    root = tmp_path / "real_writers"
    out = root / "batches" / "2099Q2" / "output"
    out.mkdir(parents=True)
    rows = [ValuationRow.model_validate({k: v for k, v in r.items()}) for r in fake.VALUATIONS]
    portfolio_csv.write(rows, out / "valuations.csv")
    by_loan: dict[str, list] = {}
    for f in fake.FLAGS:
        by_loan.setdefault(f["loan_id"], []).append(ValidationFlag.model_validate(f))
    for loan_id, flags in by_loan.items():
        portfolio_csv.append_validation(flags, out / "validation.csv", loan_id=loan_id)
    man = RunManifest(batch_label="2099Q2", started_at=datetime(2099, 4, 1, 8), finished_at=datetime(2099, 4, 1, 9),
                      code_version="fake-1", loans=tuple(RunManifestLoan(loan_id=r.loan_id, status=r.status) for r in rows),
                      counts={LoanStatus.OK: 1, LoanStatus.OK_WITH_WARNINGS: 1, LoanStatus.FAILED_INPUT: 1},
                      reference_vintages={"assumptions_revision": "1"})
    (out / "run_manifest.json").write_text(man.model_dump_json())
    res = sync_batch(db, LocalFolder(root), "2099Q2")
    assert res.skipped == [] and res.n_valuations == 3 and res.n_flags == 4
    run = RegistryRepo(db).run(res.run_id)
    assert run["started_at"].startswith("2099-04-01T08:00") and run["code_version"] == "fake-1"
    assert run["counts"] == {"OK": 1, "OK_WITH_WARNINGS": 1, "FAILED_INPUT": 1}
    assert (run["library_revision"], run["library_revision_source"]) == (1, "manifest")
    assert RegistryRepo(db).valuation_row(res.run_id, "FAKE-001")["value_reconciled"] == 12_500_000.0


def test_guarded_text_cells_round_trip_without_apostrophe(db, docs, data_root, fake):
    """batch-cli writes text starting with = + - @ tab CR with a leading apostrophe; the store keeps the original."""
    from avm.reporting.portfolio_csv import guard_text

    vals = [dict(v) for v in fake.VALUATIONS]
    vals[0]["property_name"] = guard_text("=Sum A Towers")
    vals[1]["property_name"] = guard_text("-Minus Plaza")
    vals[2]["property_name"] = "Plain Name"
    (data_root / "batches/2099Q1/output/valuations.csv").write_text(fake.valuations_csv(vals))
    flags = [dict(f) for f in fake.FLAGS]
    flags[0]["message"] = guard_text("=formula-like message")
    (data_root / "batches/2099Q1/output/validation.csv").write_text(fake.validation_csv(flags))
    assert "'=Sum A Towers" in (data_root / "batches/2099Q1/output/valuations.csv").read_text()

    res = sync_batch(db, docs, fake.BATCH)
    assert res.created and not res.skipped
    reg = RegistryRepo(db)
    assert reg.valuation_row(res.run_id, "FAKE-001")["property_name"] == "=Sum A Towers"
    assert reg.valuation_row(res.run_id, "FAKE-002")["property_name"] == "-Minus Plaza"
    assert reg.valuation_row(res.run_id, "FAKE-003")["property_name"] == "Plain Name"
    assert any(f["message"] == "=formula-like message" for f in reg.flags(res.run_id))
