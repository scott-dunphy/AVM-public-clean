"""One loan's debt result: schedule, alignment and status (docs/LOAN_SCHEDULE_PLAN.md 2.3, 2.4).

``debt_result`` never raises for missing terms: it returns ``status = incomplete`` and the missing names.  Flags (V-LN)
are added by the validation layer afterwards; a debt status never changes a valuation status (plan 0).  Pure.
"""

from __future__ import annotations

from avm.contracts.enums import DebtStatus
from avm.contracts.loan import DebtResult, LoanInput, LoanSchedule, loan_input_hash
from avm.contracts.periods import Grid
from avm.engine.loan.align import align
from avm.engine.loan.prepay import anniversaries, prepay_cost
from avm.engine.loan.rates import IncompleteTerms
from avm.engine.loan.schedule import build_extended, build_schedule


def debt_result(inp: LoanInput, grid: Grid | None) -> tuple[DebtResult, tuple[str, ...]]:
    """The debt result of ``inp`` on ``grid`` (``None`` when the engine produced no DCF grid, so no alignment).

    Returns the result and the reasons it is incomplete (empty when a schedule was built).
    """
    h = loan_input_hash(inp)
    try:
        sch = build_schedule(inp)
    except IncompleteTerms as e:
        return DebtResult(status=DebtStatus.INCOMPLETE, loan_input_hash=h, inputs=inp), e.missing
    aligned = align(sch, grid) if grid is not None else None
    status = DebtStatus.MATURED if sch.maturity_date <= inp.terms.balance_date.value else DebtStatus.OK
    # the extended scenario is a view on top of the base schedule: an option with neither months nor a date leaves it
    # out (``None``) and the base schedule stands.  Not returned as missing: V-LN-02 would say no schedule was built.
    # The reason is kept on the result as a note (review 2026-11-25), and V-LN-14 reports it as a warning.
    extended: LoanSchedule | None = None
    notes: tuple[str, ...] = ()
    if status is DebtStatus.OK:
        try:
            extended = build_extended(inp)
        except IncompleteTerms as e:
            notes = (f"extended scenario not built: {'; '.join(e.missing)}",)
    quotes = tuple(prepay_cost(inp.terms, sch, d) for d in anniversaries(inp.terms, sch))
    return DebtResult(status=status, loan_input_hash=h, inputs=inp, schedule=sch, aligned=aligned,
                      extended_schedule=extended, prepay=quotes, notes=notes), ()


__all__ = ["debt_result"]
