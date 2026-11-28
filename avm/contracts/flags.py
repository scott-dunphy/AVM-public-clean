"""Validation flag (D; one row of ``output/validation.csv``, C.10)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from pydantic import Field, model_validator
from avm.contracts.checks import RuleCode

from avm.contracts.base import Contract, additive_field
from avm.contracts.enums import Approach, LoanStatus, Severity

RULE_CODE_PATTERN = r"^V-(IN|EN|APP|AI|LN)-\d{2}[a-z]?$"

VALIDATION_CSV_COLUMNS: tuple[str, ...] = (
    "loan_id",
    "rule_code",
    "severity",
    "message",
    "field",
    "observed",
    "threshold",
    "source_file",
    "locator",
)
"""Exact column order of ``output/validation.csv`` (C.10)."""


class ValidationFlag(Contract):
    """A rule outcome (D.1 input rules, D.2 engine rules).

    ``approach`` is set when the flag drops or reduces a single approach
    (e.g. V-APP-01 drops ``index``); ``None`` means loan level.

    ``approach`` also accepts the D-table scope ``"index + bridge"``
    (V-APP-01/02): it is stored as ``approach = index`` plus
    ``drops_bridge = True`` (additive, I1; ``drops_bridge`` is omitted from
    the JSON while False, so earlier documents and hashes are unchanged).
    """

    rule_code: RuleCode
    severity: Severity
    message: str
    field: str | None = None
    observed: float | None = None
    threshold: float | None = None
    source_file: str | None = None
    locator: str | None = None
    loan_id: str | None = None
    approach: Approach | None = None
    drops_bridge: bool = additive_field(default=False)

    @model_validator(mode="before")
    @classmethod
    def _index_plus_bridge(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("approach"), str):
            a = data["approach"].replace(" ", "").lower()
            if a == "index+bridge":
                data = {**data, "approach": Approach.INDEX, "drops_bridge": True}
        return data

    @property
    def scope(self) -> str:
        """``loan``, the approach value, or ``index + bridge`` (D-table wording)."""
        if self.approach is None:
            return "loan"
        return "index + bridge" if self.drops_bridge else self.approach.value


class SeriousFlag(Contract):
    """One reason a valued loan needs a human sign-off (``avm.validation.review_gate.serious_flags``).

    ``criterion``: 1 = a fail flag, 2 = an approach dropped (V-EN-16), 3 = approach dispersion
    above the V-EN-08 threshold.  4 (an uncited or out-of-range appraisal extract field) was
    removed 2026-11-20 and is no longer produced; it stays in range so older sign-off files load.  5 = a hotel input
    a person must look at (V-IN-63 fees, V-IN-64 FF&E reserve, V-IN-65 library rows; 2026-11-27).
    """

    criterion: int = Field(ge=1, le=5)
    rule_code: str | None = None
    field: str | None = None
    message: str


class ReviewSignoff(Contract):
    """``properties/{loan_id}/review_signoff.json``: a human sign-off of a ``NEEDS_REVIEW`` loan.

    Valid only for the engine input it was given for: a later run whose ``input_hash`` differs
    ignores it (the loan is ``NEEDS_REVIEW`` again).
    """

    loan_id: str
    input_hash: str
    approved_by: str = Field(min_length=1)
    approved_at: date
    batch_label: str | None = None
    serious_flags: tuple[SeriousFlag, ...] = ()
    """The serious flags the reviewer saw (from the run that was signed off)."""


def loan_status(flags: Iterable[ValidationFlag]) -> LoanStatus:
    """Status of a valued loan from its flags: a loan-level fail (no approach) -> FAILED_ENGINE; any fail or warn ->
    OK_WITH_WARNINGS; else OK.  Used by ``engine.run`` and by ``cli.batch`` when it adds flags after the engine."""
    flags = tuple(flags)
    if any(f.severity is Severity.FAIL and f.approach is None for f in flags):
        return LoanStatus.FAILED_ENGINE
    if any(f.severity in (Severity.FAIL, Severity.WARN) for f in flags):
        return LoanStatus.OK_WITH_WARNINGS
    return LoanStatus.OK


__all__ = ["RULE_CODE_PATTERN", "VALIDATION_CSV_COLUMNS", "ReviewSignoff", "SeriousFlag", "ValidationFlag",
           "loan_status"]
