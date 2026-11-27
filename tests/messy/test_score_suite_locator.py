"""Testkit scoring (2026-11-25): a suite-level defect is caught only by a flag that names its suite."""

from __future__ import annotations

from avm.contracts import ValidationFlag
from avm.testkit.score import _defect_suites, _flag_matches


def _f(code: str, message: str, source: str | None = "input/rent_roll.csv", locator: str | None = None):
    return ValidationFlag(rule_code=code, severity="warn", message=message, source_file=source, locator=locator,
                          loan_id="L1")


FILES = ["input/rent_roll.csv"]


def test_flag_on_another_suite_with_the_same_code_does_not_catch():
    entry = {"params": {"suite_id": "A101"}}
    assert _flag_matches(_f("V-IN-10", "suite A101: rent 2.10/SF vs office median"), {"V-IN-10"}, FILES,
                         _defect_suites(entry))
    assert not _flag_matches(_f("V-IN-10", "suite B202: rent 2.10/SF vs office median"), {"V-IN-10"}, FILES,
                             _defect_suites(entry))


def test_suite_named_in_the_locator_counts_and_a_substring_does_not():
    entry = {"params": {"suite_id": "A1"}}
    assert _flag_matches(_f("V-IN-07", "duplicate", locator="suite A1 row 4"), {"V-IN-07"}, FILES,
                         _defect_suites(entry))
    assert not _flag_matches(_f("V-IN-07", "suite A101 row 4"), {"V-IN-07"}, FILES, _defect_suites(entry))


def test_tenant_defect_names_several_suites_and_a_loan_level_defect_names_none():
    entry = {"params": {"suite_ids": ["A1", "A2"]}}
    assert _flag_matches(_f("V-IN-06", "tenant X (suites A1, A2)"), {"V-IN-06"}, FILES, _defect_suites(entry))
    assert _defect_suites({"params": {}}) == []
    assert _flag_matches(_f("V-IN-06", "anything"), {"V-IN-06"}, FILES, _defect_suites({"params": {}}))


def test_file_and_code_rules_still_apply():
    assert not _flag_matches(_f("V-IN-06", "suite A1", source="input/other.csv"), {"V-IN-06"}, FILES, ["A1"])
    assert not _flag_matches(_f("V-IN-20", "suite A1"), {"V-IN-06"}, FILES, ["A1"])
