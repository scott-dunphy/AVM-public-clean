"""In-place cap value (B.8).

```
Rev_ip    = rent + Recoveries_ip + OtherIncome_base [+ PowerReimb_ip]
CL_ip     = cl · Rev_ip
Fee_ip    = φ · (Rev_ip − CL_ip)
NOI_ip    = Rev_ip − CL_ip − Σ fixed base opex − Fee_ip
V_cap     = NOI_cap / cap_ip − CapDeduct           (None when NOI_cap <= 0)
```
``NOI_cap`` is the latest trailing-12 NOI as the statement gives it (``t12_noi``; 2026-11-23), inferred from partial
periods when no 12-month period is that recent; ``NOI_ip`` only when there is no operating statement.  ``NOI_ip`` is
still computed and reported (in-place cross-check, value bridge).
Opex and other income are at *statement* (unrestated) amounts; recoveries at
as-of occupancy on the base-period pool (``recoveries.in_place``).
``PowerReimb_ip`` is ``InPlaceRevenue.power_reimbursement`` (I1 field), else
``InPlaceRevenue.components["power_reimbursement"]`` when the module supplies
it, else ``recoveries.power_in_place`` under pass-through.
Other ``components`` keys are informational and not added.

Cap rate: ``choose_cap``.  The library ``going_in_cap_rate`` is used when its
provenance is ``library`` (``override`` -> source ``override``).  When it is
anything else (``default``/``derived``: not resolved from the library) and an
origination cap plus NCREIF series exist, the fallback
``cap_orig + (ncreif_cap(q1) − ncreif_cap(q0))`` is used.  The contract has no
explicit "library cap unresolved" signal; this provenance test is the
engine's trigger.

``cap_noi_net_of_reserves``: the NOI capitalized is ``NOI_ip − reserve_rate · quantity``;
``noi_in_place`` is still reported before reserves.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from datetime import date

from avm.contracts import (
    BasePeriodSource,
    CapSource,
    EngineInput,
    IndexSeries,
    InPlaceResult,
    InPlaceRevenue,
    SourceType,
    TenantRecoveries,
    quarter_of,
)
from avm.engine import capital, opex, recoveries

POWER_KEY = "power_reimbursement"


def ncreif_cap_delta(series: IndexSeries, d0: date, as_of: date) -> float | None:
    """``ncreif_cap(q1) − ncreif_cap(q0)``; q1 = as-of quarter capped at the last published one.

    ``None`` when ``as_of < d0``, ``q1 < q0`` (origination quarter not yet published), or the series does not
    contain ``q0`` or any quarter in ``[q0, q1]``.
    """
    if as_of < d0:
        return None
    q0 = quarter_of(d0)
    q1 = min(quarter_of(as_of), series.last_published)
    if q1 < q0:
        return None
    qs = series.quarters
    if q0 not in qs:
        return None
    i0 = qs.index(q0)
    cands = [i for i, q in enumerate(qs) if q0 <= q <= q1]
    if not cands:
        return None
    i1 = max(cands)
    return series.cap_rate[i1] - series.cap_rate[i0]


def origination_plus_ncreif(inp: EngineInput) -> float | None:
    """Fallback cap ``cap_orig + Δcap_ncreif``; ``None`` without origination or series."""
    if inp.origination is None or inp.ncreif is None:
        return None
    d = ncreif_cap_delta(inp.ncreif, inp.origination.date, inp.as_of)
    if d is None:
        return None
    return inp.origination.cap_rate.value + d


def choose_cap(inp: EngineInput) -> tuple[float, CapSource]:
    """``(cap_ip, source)`` per the rule in the module doc."""
    sv = inp.assumptions.going_in_cap_rate
    st = sv.prov.source_type
    if st is SourceType.OVERRIDE:
        return sv.value, CapSource.OVERRIDE
    if st is SourceType.LIBRARY:
        return sv.value, CapSource.LIBRARY
    fb = origination_plus_ncreif(inp)
    if fb is not None:
        return fb, CapSource.ORIGINATION_PLUS_NCREIF
    return sv.value, CapSource.LIBRARY


STATEMENT_BASES = (BasePeriodSource.TRAILING_12, BasePeriodSource.OSAR_NORMALIZED, BasePeriodSource.OVERRIDE)


def t12_noi(inp: EngineInput) -> tuple[float, str] | None:
    """``(NOI, basis)`` the direct cap capitalizes: the latest trailing-12 NOI as the statement gives it (2026-11-23,
    user: "the most recent trailing twelve months available even if it is inferred"; "take NOI and divide by the
    current cap rate").  ``EngineInput.cap_noi`` when assembly found a later or inferred one; else the base period's
    NOI (printed, else EGI - total opex) when the base period is a statement; ``None`` (no statement: the appraisal
    base period) -> the in-place NOI is capitalized."""
    if inp.cap_noi is not None:
        c = inp.cap_noi
        src = "OSAR " if c.source == "osar" else ""
        return c.noi, f"{src}trailing 12 months {c.start.isoformat()} to {c.end.isoformat()} ({c.method})"
    bp = inp.base_period
    if bp.source not in STATEMENT_BASES:
        return None
    noi = bp.noi if bp.noi is not None else (bp.egi - bp.total_opex if bp.egi is not None and bp.total_opex is not None
                                              else None)
    if noi is None:
        return None
    what = {BasePeriodSource.OSAR_NORMALIZED: "OSAR normalized", BasePeriodSource.OVERRIDE: "overridden base period"
            }.get(bp.source, "trailing 12 months")
    return noi, f"{what} {bp.start.isoformat()} to {bp.end.isoformat()} (stated)"


def value(
    inp: EngineInput,
    ip: InPlaceRevenue,
    *,
    cap_rate: float | None = None,
    cap_source: CapSource | None = None,
    reserve_quantity: float | None = None,
    tenants: TenantRecoveries | None = None,
) -> InPlaceResult:
    """B.8 in-place result.  ``cap_rate`` overrides ``choose_cap`` (sensitivities, tests).

    ``reserve_quantity`` is the basis reserves are charged on in the cash flow
    (``RevenueSchedule.quantity``: SF for storage, units elsewhere).  Defaults to
    ``ip.quantity`` for callers that have no revenue schedule.
    """
    if tenants is not None and tenants.drives:  # tenant by tenant (2026-11-23): k x base build, as the DCF's build,
        # at the as-of occupancy (the tenants' rent-roll occupancy may differ; code review)
        rec = tenants.in_place * (ip.occupancy / tenants.occupancy if tenants.occupancy > 0 else 1.0) \
            + recoveries.pass_through_base(inp) * ip.occupancy  # lines recovered on their own (taxes)
    else:
        rec = recoveries.in_place(inp, ip.occupancy)
    comps: dict[str, float] = {
        "contract_rent": ip.rent,
        "recoveries": rec,
        "other_income_base": ip.other_income,
    }
    if ip.power_reimbursement is not None:
        comps[POWER_KEY] = ip.power_reimbursement
    elif POWER_KEY in ip.components:
        comps[POWER_KEY] = ip.components[POWER_KEY]
    elif inp.recovery.power_pass_through:
        comps[POWER_KEY] = recoveries.power_in_place(inp)
    rev = sum(comps.values())
    cl = inp.assumptions.credit_loss_pct.value * rev
    fee = opex.fee_pct(inp) * max(0.0, rev - cl)  # as cashflow: a negative EGI pays no fee
    fixed = sum(line.statement_amount for line in opex.fixed_lines(inp))
    noi = rev - cl - fixed - fee
    if cap_rate is None:
        cap, src = choose_cap(inp)
    else:
        cap, src = cap_rate, (cap_source or CapSource.OVERRIDE)
    deduct = capital.cap_deduct(inp)
    q = ip.quantity if reserve_quantity is None else reserve_quantity
    t12 = t12_noi(inp)
    v = value_at(inp, t12[0] if t12 is not None else noi, cap, deduct, q)
    return InPlaceResult(
        rev_components=comps,
        rev_in_place=rev,
        credit_loss=cl,
        management_fee=fee,
        fixed_opex=fixed,
        noi_in_place=noi,
        noi_t12=inp.base_period.noi,
        cap_rate=cap,
        cap_source=src,
        cap_deduct=deduct,
        value=v,
        occupancy=ip.occupancy,
        quantity=ip.quantity,
        other_income_base=ip.other_income,
        noi_capitalized=t12[0] if t12 is not None else None,
        noi_basis=t12[1] if t12 is not None else "in place (no operating statement)",
    )


def capitalized_noi(inp: EngineInput, noi_ip: float, quantity: float) -> float:
    """NOI that is capitalized: net of one year of reserves when ``cap_noi_net_of_reserves``."""
    if inp.settings.cap_noi_net_of_reserves:
        return noi_ip - inp.assumptions.reserve_rate.value * quantity
    return noi_ip


def value_at(inp: EngineInput, noi_ip: float, cap: float, deduct: float, quantity: float) -> float | None:
    """``V_cap`` for a given NOI and cap; ``None`` when ``NOI_ip <= 0``, ``cap <= 0``
    or the result is not positive after ``CapDeduct`` (B.8: no V_cap, approach dropped).

    A negative result is not a value: reconciling it would pull the value down by
    the full capital schedule with no income left to pay for it.
    """
    if noi_ip <= 0 or cap <= 0:
        return None
    v = capitalized_noi(inp, noi_ip, quantity) / cap - deduct
    return v if v > 0 else None


__all__ = ["POWER_KEY", "STATEMENT_BASES", "t12_noi", "capitalized_noi", "choose_cap", "ncreif_cap_delta", "origination_plus_ncreif", "value", "value_at"]
