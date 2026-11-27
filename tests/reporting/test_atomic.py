"""Atomic replacement of output files and directories."""

from __future__ import annotations

import os
import stat

import pytest

from avm.reporting import atomic


def test_atomic_path_replaces_and_cleans_up(tmp_path):
    p = tmp_path / "out" / "f.txt"
    atomic.write_text(p, "one\n")
    assert p.read_text() == "one\n"
    with pytest.raises(RuntimeError):
        with atomic.atomic_path(p) as tmp:
            tmp.write_text("half")
            raise RuntimeError("crash")
    assert p.read_text() == "one\n"
    assert [x.name for x in p.parent.iterdir()] == ["f.txt"]


def test_replace_dir_swaps_whole_output(tmp_path):
    target = tmp_path / "output"
    target.mkdir()
    (target / "old.csv").write_text("old")
    staging = tmp_path / "output.tmp"
    (staging / "bridge").mkdir(parents=True)
    (staging / "valuations.csv").write_text("new")
    atomic.replace_dir(staging, target)
    assert sorted(x.name for x in target.iterdir()) == ["bridge", "valuations.csv"]
    assert not staging.exists()
    assert sorted(x.name for x in tmp_path.iterdir()) == ["output"]
    fresh = tmp_path / "fresh.tmp"
    fresh.mkdir()
    atomic.replace_dir(fresh, tmp_path / "fresh")
    assert (tmp_path / "fresh").is_dir()


def test_written_files_get_normal_mode(tmp_path):
    p = atomic.write_text(tmp_path / "m.csv", "x\n")
    mask = os.umask(0)
    os.umask(mask)
    assert stat.S_IMODE(p.stat().st_mode) == 0o666 & ~mask


# ---------------------------------------------------------------- swap, restore, recovery (S8)


def _tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_text() for p in folder.rglob("*") if p.is_file()}


def test_swap_dir_keeps_previous_until_discarded(tmp_path):
    target = tmp_path / "output"
    target.mkdir()
    (target / "a.txt").write_text("previous")
    staging = tmp_path / "output.tmp"
    staging.mkdir()
    (staging / "a.txt").write_text("new")
    old = atomic.swap_dir(staging, target)
    assert _tree(target) == {"a.txt": "new"} and old is not None and _tree(old) == {"a.txt": "previous"}
    atomic.restore_dir(target, old)
    assert _tree(target) == {"a.txt": "previous"} and not old.exists()


def test_swap_dir_first_run_has_nothing_to_keep(tmp_path):
    staging = tmp_path / "output.tmp"
    staging.mkdir()
    (staging / "a.txt").write_text("new")
    assert atomic.swap_dir(staging, tmp_path / "output") is None
    assert _tree(tmp_path / "output") == {"a.txt": "new"}


def test_recover_restores_after_crash_between_the_two_renames(tmp_path):
    """Killed after the old output was moved aside and before the new one moved in: output/ is missing."""
    target = tmp_path / "output"
    old = tmp_path / ".output.old.4242"
    old.mkdir()
    (old / "a.txt").write_text("previous")
    assert atomic.recover_dir(target, is_committed=lambda t: False) == "restored"
    assert _tree(target) == {"a.txt": "previous"} and not old.exists()


def test_recover_keeps_a_committed_output_and_drops_the_leftover(tmp_path):
    target = tmp_path / "output"
    target.mkdir()
    (target / "a.txt").write_text("new")
    old = tmp_path / ".output.old.4242"
    old.mkdir()
    (old / "a.txt").write_text("previous")
    assert atomic.recover_dir(target, is_committed=lambda t: True) == "cleaned"
    assert _tree(target) == {"a.txt": "new"} and not old.exists()


def test_recover_rolls_back_an_uncommitted_swap(tmp_path):
    target = tmp_path / "output"
    target.mkdir()
    (target / "a.txt").write_text("new, never recorded")
    old = tmp_path / ".output.old.4242"
    old.mkdir()
    (old / "a.txt").write_text("previous")
    assert atomic.recover_dir(target, is_committed=lambda t: False) == "restored"
    assert _tree(target) == {"a.txt": "previous"} and not old.exists()


def test_recover_is_a_no_op_without_leftovers(tmp_path):
    (tmp_path / "output").mkdir()
    assert atomic.recover_dir(tmp_path / "output", is_committed=lambda t: False) == "none"
