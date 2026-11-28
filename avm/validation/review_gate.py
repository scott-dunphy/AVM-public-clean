"""Serious-flag review gate: which valued loans need a human sign-off.

Valuation runs on every loan whose input assembles; no approval is needed before
it.  A loan is ``NEEDS_REVIEW`` (valued, pending sign-off) when ``serious_flags``
returns anything, otherwise ``FINAL``.  Every other flag (info, routine warn) is
logged in the outputs and does not block.

The whole rule is ``serious_flags`` below; it only reads flags the D rules
already raised (thresholds come from those rules and ``avm.yaml``).  A serious flag is any of

1. a flag with severity ``fail`` (loan level or approach scoped);
2. an approach dropped: V-EN-16;
3. approach dispersion above the V-EN-08 threshold: V-EN-08;
4. (removed 2026-11-20: the appraisal is third-party and taken as correct, so its
   fields are not range-checked or citation-checked).
5. a hotel input that needs a person (2026-11-27): V-IN-63 (fees), V-IN-64 (FF&E reserve),
   V-IN-65 (no hotel rows in the assumptions library).

A loan with serious flags becomes ``FINAL`` only through a human sign-off: ``avm extract-approve``
for a draft appraisal extract (the next run no longer raises V-APP-01), or ``avm review-approve``
(``properties/{loan_id}/review_signoff.json``), which holds for that ``input_hash`` only.

Imports contracts only (A.2); the engine never calls this.
"""

from __future__ import annotations

from collections.abc import Iterable

from avm.contracts import (
    AppraisalExtract,
    ReviewGate,
    ReviewSignoff,
    SeriousFlag,
    Severity,
    ValidationFlag,
)

DROPPED_APPROACH_RULE = "V-EN-16"
DISPERSION_RULE = "V-EN-08"

HOTEL_REVIEW_RULES = ("V-IN-63", "V-IN-64", "V-IN-65")
"""Hotel inputs a person must look at (2026-11-27): fees not on their own, the FF&E reserve from the library, no hotel
rows in the library.  The loan is valued and is NEEDS_REVIEW until signed off."""

_CRITERION_BY_CODE = {DROPPED_APPROACH_RULE: 2, DISPERSION_RULE: 3, **{c: 5 for c in HOTEL_REVIEW_RULES}}


def serious_flags(flags: Iterable[ValidationFlag], extract: AppraisalExtract | None = None) -> list[SeriousFlag]:
    """The serious flags of one valued loan (empty = final without human sign-off).

    ``flags``: every input and engine flag of the loan; ``extract``: the appraisal
    extract the loan was assembled with (``None`` when there is none; its absence is
    already a V-APP-01 fail).
    """
    out: list[SeriousFlag] = []
    for f in flags:
        crit = _CRITERION_BY_CODE.get(f.rule_code) or (1 if f.severity is Severity.FAIL else None)
        if crit is not None:
            out.append(SeriousFlag(criterion=crit, rule_code=f.rule_code, field=f.field, message=f.message))
    return out


def signoff_applies(signoff: ReviewSignoff | None, loan_id: str, input_hash: str,
                    legacy_hash: str | None = None) -> bool:
    """A sign-off counts only for the loan and the exact engine input it was given for.  ``legacy_hash`` is the input's
    hash before the index vintage label was left out (``EngineInput.legacy_input_hash``): a sign-off given under that
    form still applies to the same input (review 2026-11-25)."""
    if signoff is None or signoff.loan_id != loan_id:
        return False
    return signoff.input_hash == input_hash or (legacy_hash is not None and signoff.input_hash == legacy_hash)


def uses_placeholders(flags: Iterable[ValidationFlag]) -> bool:
    """True when the value rests on placeholder assumptions: an admin-placeholder library rate (V-IN-34) or market rent
    taken from in-place rents (V-IN-36). Shown next to FINAL so a placeholder-based value is not read as final."""
    return any(f.rule_code == "V-IN-36" or (f.rule_code == "V-IN-34" and "placeholder" in (f.message or "")) for f in flags)


def review_status_label(status: ReviewGate | None, flags: Iterable[ValidationFlag]) -> str | None:
    """Status as people read it: ``FINAL - placeholder assumptions`` when FINAL rests on placeholders."""
    if status is None:
        return None
    if status is ReviewGate.FINAL and uses_placeholders(flags):
        return "FINAL - placeholder assumptions"
    return status.value


def review_status(serious: Iterable[SeriousFlag], signoff_valid: bool = False) -> ReviewGate:
    """``FINAL`` when there is no serious flag or a valid human sign-off (``signoff_applies``), else ``NEEDS_REVIEW``."""
    return ReviewGate.NEEDS_REVIEW if any(True for _ in serious) and not signoff_valid else ReviewGate.FINAL


__all__ = ["DISPERSION_RULE", "DROPPED_APPROACH_RULE", "HOTEL_REVIEW_RULES", "review_status", "review_status_label",
           "serious_flags", "uses_placeholders",
           "signoff_applies"]
