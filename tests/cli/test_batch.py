"""WP9 batch runner acceptance (PLAN G, WP9): the six golden loans as one batch, fake data only."""

from __future__ import annotations

import csv
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from avm.cli import batch as batch_mod
from avm.cli.batch import BatchError, run_batch
from avm.contracts import EngineInput
from avm.reporting import json_out
from tests.cli.conftest import GOLDEN, GOLDENS, LABEL

OK = {"OK", "OK_WITH_WARNINGS"}


def _out(root: Path) -> Path:
    return root / "batches" / LABEL / "output"


def _csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _doc_without_run_at(path: Path) -> dict:
    d = json_out.read_document(path)
    d["meta"].pop("run_at", None)
    return d


def test_example_batch_end_to_end(root, clock):
    rep = run_batch(root, LABEL, clock=clock)
    out = _out(root)
    assert sorted(p.name for p in (out / "bridge").glob("*.xlsx")) == sorted(f"{g}.xlsx" for g in GOLDENS)
    assert sorted(p.name for p in (out / "bridge").glob("*.json")) == sorted(f"{g}.json" for g in GOLDENS)
    rows = _csv(out / "valuations.csv")
    assert [r["loan_id"] for r in rows] == list(GOLDENS)  # loans.csv order
    assert {r["status"] for r in rows} <= OK
    assert all(r["value_reconciled"] for r in rows)
    assert all(r["workbook_path"] == f"batches/{LABEL}/output/bridge/{r['loan_id']}.xlsx" for r in rows)
    for name in ("validation.csv", "errors.log", "run_manifest.json"):
        assert (out / name).exists()
    assert (out / "errors.log").read_text() == ""
    assert not (root / "batches" / LABEL / "output.tmp").exists()
    # the store library reproduces the WP0 golden EngineInput exactly
    golden = EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())
    assert rep.outcomes[0].input_hash == golden.input_hash
    man = json.loads((out / "run_manifest.json").read_text())
    assert man["reference_vintages"]["assumptions_revision"] == "1"
    assert len(man["reference_vintages"]["assumptions_sha256"]) == 64
    assert {lo["loan_id"]: lo["status"] for lo in man["loans"]} == {r["loan_id"]: r["status"] for r in rows}


def test_one_bad_loan_does_not_stop_batch(root, clock, monkeypatch):
    (root / "properties" / "storage_001" / "property.yaml").write_text("nra_sf: [unclosed\n")
    real = batch_mod.value_loan

    def flaky(inp, *a, **kw):
        if inp.loan_id == "mall_001":
            raise ZeroDivisionError("synthetic engine failure")
        return real(inp, *a, **kw)

    monkeypatch.setattr(batch_mod, "value_loan", flaky)
    rep = run_batch(root, LABEL, clock=clock)
    status = {o.loan_id: o.status.value for o in rep.outcomes}
    assert status["storage_001"] == "FAILED_INPUT"
    assert status["mall_001"] == "FAILED_ENGINE"
    assert {status[g] for g in GOLDENS if g not in ("storage_001", "mall_001")} <= OK
    out = _out(root)
    rows = {r["loan_id"]: r for r in _csv(out / "valuations.csv")}
    assert len(rows) == 6 and rows["mall_001"]["value_reconciled"] == ""
    assert not (out / "bridge" / "mall_001.xlsx").exists() and not (out / "bridge" / "storage_001.json").exists()
    errs = [json.loads(ln) for ln in (out / "errors.log").read_text().splitlines()]
    assert {(e["loan_id"], e["stage"]) for e in errs} == {("storage_001", "property"), ("mall_001", "engine")}
    assert all(e["traceback"] and e["exception"] for e in errs)


def test_needs_mapping_status(root, clock):
    rr = root / "batches" / LABEL / "rent_roll" / "mall_001.csv"
    rr.write_text("Gizmo,Widget,Thing\n1,2,3\n4,5,6\n")
    rep = run_batch(root, LABEL, clock=clock)
    status = {o.loan_id: o.status.value for o in rep.outcomes}
    assert status["mall_001"] == "NEEDS_MAPPING"
    assert {status[g] for g in GOLDENS if g != "mall_001"} <= OK
    flags = [r for r in _csv(_out(root) / "validation.csv") if r["loan_id"] == "mall_001"]
    assert any(r["rule_code"] == "V-IN-03" and r["severity"] == "fail" for r in flags)


def test_outputs_reproducible(root):
    run_batch(root, LABEL, clock=lambda: datetime(2026, 11, 19, 9, 0, tzinfo=UTC))
    out = _out(root)
    first = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    docs1 = {p.name: _doc_without_run_at(p) for p in (out / "bridge").glob("*.json")}
    man1 = json.loads(first["run_manifest.json"])
    run_batch(root, LABEL, clock=lambda: datetime(2026, 11, 20, 17, 30, tzinfo=UTC))
    for name in ("valuations.csv", "validation.csv", "errors.log"):
        assert (out / name).read_bytes() == first[name], name
    docs2 = {p.name: _doc_without_run_at(p) for p in (out / "bridge").glob("*.json")}
    assert docs1 == docs2
    man2 = json.loads((out / "run_manifest.json").read_text())
    for k in ("started_at", "finished_at"):
        man1.pop(k), man2.pop(k)
    assert man1 == man2


def test_batch_makes_no_provider_calls(root, clock, monkeypatch):
    import avm.ai.backends as backends
    import avm.ai.provider as provider
    from avm.ai.guard import model_calls_forbidden

    def boom(*a, **kw):
        raise AssertionError("a provider was called during a batch run")

    monkeypatch.setattr(provider, "build_provider", boom)
    monkeypatch.setattr(provider.MetIQProvider, "_run", boom)
    monkeypatch.setattr(provider.MetIQProvider, "__init__", boom)
    monkeypatch.setattr(backends, "build_backend", boom)
    seen = []
    real = batch_mod.value_loan

    def spy(inp, *a, **kw):
        seen.append(model_calls_forbidden())
        return real(inp, *a, **kw)

    monkeypatch.setattr(batch_mod, "value_loan", spy)
    rep = run_batch(root, LABEL, clock=clock)
    assert {o.status.value for o in rep.outcomes} <= OK
    assert seen == [True] * len(GOLDENS)  # every loan ran under the no-model-calls guard
    assert not model_calls_forbidden()


def test_valuations_csv_matches_json(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    for r in _csv(out / "valuations.csv"):
        d = json_out.read_document(out / "bridge" / f"{r['loan_id']}.json")
        assert r["status"] == d["meta"]["status"]
        assert r["input_hash"] == d["meta"]["input_hash"]
        assert float(r["value_reconciled"]) == d["reconciliation"]["value_rounded"]
        assert float(r["value_reconciled_unrounded"]) == d["reconciliation"]["value"]
        assert float(r["value_dcf"]) == d["dcf"]["value"]
        assert float(r["value_cap"]) == d["in_place"]["value"]
        n_fail = sum(1 for f in d["flags"] if f["severity"] == "fail")
        assert int(r["n_fail"]) == n_fail


def test_expired_override_fails_loan(root, clock):
    ov = root / "batches" / LABEL / "overrides"
    ov.mkdir()
    (ov / "office_001.yaml").write_text(
        "- field: assumptions.exit_cap_rate\n  value: 0.0825\n  reason: broker opinion of value, synthetic test\n"
        "  expires: 2026-01-31\n  author: tester\n  created: 2025-12-01\n"
    )
    rep = run_batch(root, LABEL, clock=clock)
    office = rep.outcomes[0]
    assert office.loan_id == "office_001" and office.status.value == "FAILED_INPUT"
    assert {o.status.value for o in rep.outcomes[1:]} <= OK
    flags = [r for r in _csv(_out(root) / "validation.csv") if r["loan_id"] == "office_001"]
    assert any(r["rule_code"] == "V-IN-41" and r["severity"] == "fail" for r in flags)
    assert not (_out(root) / "bridge" / "office_001.xlsx").exists()


def test_atomic_output_replace(root, clock, monkeypatch):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}

    def fail_write(*a, **kw):
        raise OSError("disk full (synthetic)")

    monkeypatch.setattr(batch_mod.portfolio_csv, "write", fail_write)
    with pytest.raises(OSError):
        run_batch(root, LABEL, clock=clock)
    after = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert after == before  # a failed run leaves the previous output untouched
    assert not (root / "batches" / LABEL / "output.tmp").exists()
    monkeypatch.undo()
    # a partial re-run keeps the other loans' outputs (S1): see test_partial_rerun_keeps_other_loans
    run_batch(root, LABEL, loans=["office_001"], clock=clock)
    assert len(list((out / "bridge").iterdir())) == 2 * len(GOLDENS)
    assert [r["loan_id"] for r in _csv(out / "valuations.csv")] == list(GOLDENS)


def test_batch_level_failures_raise(root, clock):
    with pytest.raises(BatchError):
        run_batch(root, "2099Q9", clock=clock)
    with pytest.raises(BatchError):
        run_batch(root, LABEL, loans=["nope_001"], clock=clock)
    with pytest.raises(BatchError):
        run_batch(root, LABEL, library_revision=99, clock=clock)
    assert not _out(root).exists()


def test_workers_give_same_outputs(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    first = (out / "valuations.csv").read_bytes()
    run_batch(root, LABEL, clock=clock, workers=2)
    assert (out / "valuations.csv").read_bytes() == first


def test_fail_fast_stops_at_first_failed_loan(root, clock):
    (root / "properties" / "multifamily_001" / "property.yaml").unlink()
    rep = run_batch(root, LABEL, clock=clock, fail_fast=True)
    assert [o.loan_id for o in rep.outcomes] == ["office_001", "multifamily_001"]
    assert rep.aborted and rep.outcomes[1].status.value == "FAILED_INPUT"


def test_fail_fast_with_workers_publishes_only_reported_loans(root, clock):
    (root / "properties" / "office_001" / "property.yaml").unlink()
    rep = run_batch(root, LABEL, clock=clock, fail_fast=True, workers=3)
    assert [o.loan_id for o in rep.outcomes] == ["office_001"]
    out = _out(root)
    assert list((out / "bridge").iterdir()) == []  # loans still in flight are not published
    assert {f.path.rsplit("/", 1)[-1] for f in rep.run_files} == {
        "valuations.csv", "validation.csv", "errors.log", "run_manifest.json"}


# ---------------------------------------------------------------- path safety (S11)


@pytest.mark.parametrize("bad", ["..", "../x", "a/b", "a\\b", "/abs", ".hidden", "", "x y", "a..b", "2026Q3/../../x"])
def test_unsafe_label_is_refused_before_touching_disk(root, clock, bad):
    with pytest.raises(BatchError, match="label"):
        run_batch(root, bad, clock=clock)
    assert not (root.parent / "x").exists()
    assert not any(p.name == "output.tmp" for p in root.rglob("output.tmp"))


def test_label_check_accepts_normal_labels():
    from avm.cli.batch import check_label

    for ok in ("2026Q3", "2026-Q3_retry", "a"):
        assert check_label(ok) == ok
    with pytest.raises(BatchError):
        check_label("2026Q3/..")


@pytest.mark.parametrize("pattern", ["/etc/passwd", "../../outside/{loan_id}.csv", "rent_roll/../../{loan_id}.csv"])
def test_manifest_glob_must_stay_inside_batch(root, pattern):
    import yaml

    from avm.cli.batch import load_manifest

    mp = root / "batches" / LABEL / "manifest.yaml"
    data = yaml.safe_load(mp.read_text()) or {}
    data["paths"] = {"rent_roll": pattern}
    mp.write_text(yaml.safe_dump(data))
    with pytest.raises(BatchError, match="paths"):
        load_manifest(root, LABEL)


def test_symlinked_hit_outside_batch_is_not_used(root, tmp_path):
    from avm.cli.batch import BatchEnv, locate_files

    outside = tmp_path / "secret.csv"
    outside.write_text("secret")
    link = root / "batches" / LABEL / "rent_roll" / "office_001.csv"
    link.unlink()
    link.symlink_to(outside)
    env = _env(root)
    with pytest.raises(ValueError, match="outside"):
        locate_files(env, "office_001")


def _env(root):
    from datetime import UTC, datetime

    from avm.cli.batch import BatchEnv, load_config, load_manifest

    man = load_manifest(root, LABEL)
    return BatchEnv(root, LABEL, man, load_config(root), None, None, datetime(2026, 11, 19, tzinfo=UTC))


# ---------------------------------------------------------------- partial re-runs (S1)


def _tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_partial_rerun_keeps_other_loans(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = _tree(out)
    before_rows = {r["loan_id"]: r for r in _csv(out / "valuations.csv")}
    before_manifest = json.loads((out / "run_manifest.json").read_text())

    run_batch(root, LABEL, loans=["office_001"], clock=clock)
    after = _tree(out)
    # every untouched loan's bridge files are byte-identical to run 1 (the recorded hashes still hold)
    for name, data in before.items():
        if name.startswith("bridge/") and not name.startswith("bridge/office_001."):
            assert after[name] == data, name
    assert {k for k in after if k.startswith("bridge/")} == {k for k in before if k.startswith("bridge/")}
    after_rows = {r["loan_id"]: r for r in _csv(out / "valuations.csv")}
    assert set(after_rows) == set(before_rows)
    for lid in before_rows:
        if lid != "office_001":
            assert after_rows[lid] == before_rows[lid], lid
    after_manifest = json.loads((out / "run_manifest.json").read_text())
    assert [x["loan_id"] for x in after_manifest["loans"]] == [x["loan_id"] for x in before_manifest["loans"]]
    assert after_manifest["input_hashes"] == before_manifest["input_hashes"]


def test_partial_rerun_registers_every_loan_of_the_output(root, clock):
    run_batch(root, LABEL, clock=clock)
    rep = run_batch(root, LABEL, loans=["office_001"], clock=clock)
    with batch_mod.open_db(root).connect() as con:
        n = con.execute("SELECT COUNT(*) FROM valuations WHERE run_id = ?", (rep.run_id,)).fetchone()[0]
    assert n == len(GOLDENS)


def test_partial_rerun_refuses_a_different_library_or_config(root, clock):
    import yaml

    run_batch(root, LABEL, clock=clock)
    mp = root / "batches" / LABEL / "manifest.yaml"
    data = yaml.safe_load(mp.read_text())
    data["ncreif_vintage"] = "2026Q2" if data["ncreif_vintage"] != "2026Q2" else "2026Q1"
    mp.write_text(yaml.safe_dump(data))
    with pytest.raises(BatchError, match="whole batch"):
        run_batch(root, LABEL, loans=["office_001"], clock=clock)
    run_batch(root, LABEL, clock=clock)  # a full run under the new vintage is fine


# ---------------------------------------------------------------- partial re-run refusals (round 2, item 6)
# A partial run never merges anything new: when the existing output cannot be carried forward as it is, the
# run is refused, output/ is left untouched and the message says to run the whole batch (or fix the input).


def _set_include(root: Path, loan_id: str, value: str) -> None:
    p = root / "batches" / LABEL / "loans.csv"
    with p.open(newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        if r["loan_id"] == loan_id:
            r["include"] = value
    with p.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _refused(root: Path, clock, match: str, **kw) -> BatchError:
    out = _out(root)
    before = _tree(out) if out.is_dir() else None
    with pytest.raises(BatchError, match=match) as ei:
        run_batch(root, LABEL, clock=clock, **kw)
    assert (_tree(out) if out.is_dir() else None) == before  # output/ untouched
    assert not (root / "batches" / LABEL / "output.tmp").exists()
    return ei.value


def test_partial_rerun_refuses_fail_fast(root, clock):
    """--fail-fast would drop the loans it never reached from the kept output (a)."""
    run_batch(root, LABEL, clock=clock)
    e = _refused(root, clock, "--fail-fast", loans=["office_001", "multifamily_001"], fail_fast=True)
    assert "whole batch" in str(e)
    run_batch(root, LABEL, clock=clock, fail_fast=True)  # a full --fail-fast run is still allowed


def test_partial_rerun_refuses_an_excluded_loan(root, clock):
    """--loans naming an include=false loan was valued, then silently dropped (b)."""
    _set_include(root, "storage_001", "false")
    run_batch(root, LABEL, clock=clock)
    e = _refused(root, clock, "storage_001", loans=["storage_001"])
    assert "include" in str(e)


@pytest.mark.parametrize("before,after", [("false", "true"), ("true", "false")])
def test_partial_rerun_refuses_a_changed_set_of_included_loans(root, clock, before, after):
    """A loan included (or excluded) since the last run would be silently absent (or kept) (c)."""
    _set_include(root, "storage_001", before)
    run_batch(root, LABEL, clock=clock)
    _set_include(root, "storage_001", after)
    e = _refused(root, clock, "storage_001", loans=["office_001"])
    assert "whole batch" in str(e)


def test_partial_rerun_refuses_without_an_existing_output(root, clock):
    _refused(root, clock, "no existing output", loans=["office_001"])
    # naming every included loan is a full run and needs no existing output
    rep = run_batch(root, LABEL, clock=clock, loans=list(GOLDENS))
    assert [o.loan_id for o in rep.outcomes] == list(GOLDENS)


@pytest.mark.parametrize("key,value", [("as_of", "2026-12-31"), ("hold_years", 7), ("frequency", "quarterly"),
                                       ("discount_timing", "mid")])
def test_partial_rerun_refuses_changed_manifest_run_fields(root, clock, key, value):
    """A changed batch as_of / hold_years / frequency / discount timing would mix two settings in one output (d)."""
    import yaml

    run_batch(root, LABEL, clock=clock)
    mp = root / "batches" / LABEL / "manifest.yaml"
    data = yaml.safe_load(mp.read_text())
    assert str(data.get(key)) != str(value)
    data[key] = value
    mp.write_text(yaml.safe_dump(data))
    e = _refused(root, clock, "whole batch", loans=["office_001"])
    assert key in str(e)


def test_partial_rerun_refuses_an_output_made_before_the_hold_extension(root, clock):
    """2026-11-24: the hold-extension limit is a run setting; an output without it (made before the setting existed,
    or with it off) is not mixed with loans valued under it."""
    run_batch(root, LABEL, clock=clock)
    mf = root / "batches" / LABEL / "output" / "run_manifest.json"
    data = json.loads(mf.read_text())
    assert data["reference_vintages"]["hold_extension_noi_drop"] == "0.3"
    del data["reference_vintages"]["hold_extension_noi_drop"]
    mf.write_text(json.dumps(data))
    e = _refused(root, clock, "whole batch", loans=["office_001"])
    assert "hold_extension_noi_drop" in str(e)


def test_partial_rerun_refuses_another_code_version(root, clock, monkeypatch):
    run_batch(root, LABEL, clock=clock)
    monkeypatch.setattr(batch_mod, "CODE_VERSION", "9.9.9-test")
    _refused(root, clock, "code version", loans=["office_001"])


def test_partial_rerun_refuses_a_carried_loan_whose_inputs_changed(root, clock):
    """A kept loan whose rent roll changed since the output was written would keep a stale value (e)."""
    run_batch(root, LABEL, clock=clock)
    rr = root / "batches" / LABEL / "rent_roll" / "multifamily_001.csv"
    lines = rr.read_text().splitlines()
    rr.write_text("\n".join(lines[:-1]) + "\n")  # drop a unit
    e = _refused(root, clock, "multifamily_001", loans=["office_001"])
    assert "input_hash" in str(e) and "office_001" not in str(e)
    # rerunning the changed loan itself is fine
    run_batch(root, LABEL, clock=clock, loans=["multifamily_001"])


def test_partial_rerun_refuses_a_carried_failure_that_was_fixed(root, clock):
    """A kept loan that failed before its input was assembled (no input_hash) and has been fixed since (e)."""
    py = root / "properties" / "storage_001" / "property.yaml"
    saved = py.read_bytes()
    py.unlink()
    run_batch(root, LABEL, clock=clock)
    py.write_bytes(saved)
    _refused(root, clock, "storage_001", loans=["office_001"])


def test_partial_rerun_keeps_a_loan_that_failed_by_exception(root, clock, monkeypatch):
    """A loan whose engine raised records its input_hash, so it can be kept unchanged by a partial run."""
    real = batch_mod.value_loan

    def flaky(inp, *a, **kw):
        if inp.loan_id == "storage_001":
            raise RuntimeError("boom")
        return real(inp, *a, **kw)

    monkeypatch.setattr(batch_mod, "value_loan", flaky)
    run_batch(root, LABEL, clock=clock)
    monkeypatch.setattr(batch_mod, "value_loan", real)
    rows = {r["loan_id"]: r for r in _csv(_out(root) / "valuations.csv")}
    assert rows["storage_001"]["status"] == "FAILED_ENGINE" and rows["storage_001"]["input_hash"]
    rep = run_batch(root, LABEL, clock=clock, loans=["office_001"])
    assert [o.loan_id for o in rep.carried_failed] == ["storage_001"]
    assert "boom" in (_out(root) / "errors.log").read_text()


def test_partial_rerun_reports_carried_failures(root, clock):
    """A kept failed loan counts for --strict (f); rep.outcomes stays this run's loans only."""
    (root / "properties" / "storage_001" / "property.yaml").unlink()
    run_batch(root, LABEL, clock=clock)
    rep = run_batch(root, LABEL, clock=clock, loans=["office_001"])
    assert [o.loan_id for o in rep.outcomes] == ["office_001"]
    assert [o.loan_id for o in rep.carried_failed] == ["storage_001"]
    assert rep.any_failed


# ---------------------------------------------------------------- lock, restore, recovery (S8)


def test_second_run_of_a_label_is_refused_while_the_first_holds_the_lock(root, clock):
    from avm.cli.batch import batch_lock

    with batch_lock(root / "batches" / LABEL, LABEL):
        with pytest.raises(BatchError, match="already being run"):
            run_batch(root, LABEL, clock=clock)
    run_batch(root, LABEL, clock=clock)  # released on exit


def test_failed_registration_restores_the_previous_output(root, clock, monkeypatch):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = _tree(out)

    def boom(*a, **kw):
        raise RuntimeError("database locked (synthetic)")

    monkeypatch.setattr(batch_mod, "register_run", boom)
    with pytest.raises(BatchError, match="registering"):
        run_batch(root, LABEL, loans=["office_001"], clock=clock)
    assert _tree(out) == before
    assert not list(out.parent.glob(".output.old.*"))
    assert not (out.parent / "output.tmp").exists()


def test_failed_first_registration_leaves_no_unrecorded_output(root, clock, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("database locked (synthetic)")

    monkeypatch.setattr(batch_mod, "register_run", boom)
    with pytest.raises(BatchError):
        run_batch(root, LABEL, clock=clock)
    assert not _out(root).exists()


def test_recovery_restores_output_after_a_crash_between_the_renames(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = _tree(out)
    os.replace(out, out.parent / ".output.old.4242")  # killed between the two renames
    assert batch_mod.recover_output(root, LABEL) == "restored"
    assert _tree(out) == before
    assert batch_mod.recover_output(root, LABEL) == "none"


def test_recovery_rolls_back_an_unrecorded_swap(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = _tree(out)
    old = out.parent / ".output.old.4242"
    os.replace(out, old)
    shutil.copytree(old, out)
    (out / "valuations.csv").write_text("unrecorded new output\n")  # swapped in, never registered
    (out / "run_manifest.json").write_text((out / "run_manifest.json").read_text() + "\n")  # its own run key
    assert batch_mod.recover_output(root, LABEL) == "restored"
    assert _tree(out) == before


def test_recovery_keeps_a_recorded_swap_and_drops_the_leftover(root, clock):
    run_batch(root, LABEL, clock=clock)
    out = _out(root)
    before = _tree(out)
    shutil.copytree(out, out.parent / ".output.old.4242")  # cleanup was interrupted after the run was recorded
    assert batch_mod.recover_output(root, LABEL) == "cleaned"
    assert _tree(out) == before
    assert not list(out.parent.glob(".output.old.*"))
