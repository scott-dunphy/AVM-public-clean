"""Sensitivities (B.13).

* ``dcf_grid``: ``V_dcf`` over discount rate x exit cap (±25bp, ±50bp), cash
  flows and terminal NOI held.
* ``cap_grid``: ``V_cap`` over cap rate (±25/50bp) x NOI (−10%..+10%).
* ``tornado``: one-at-a-time *full engine re-runs* (``run.value_loan`` on
  ``inp.model_copy(update=...)``, sensitivities off), reporting ΔV_dcf and ΔV.
* ``index_alt``: ``V_idx`` under each other basis (``capital_return``,
  ``price_change``, ``mvi`` when the series has it) and at the next two
  fallback cuts (needs the WP3 index function).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from collections.abc import Callable

from avm.contracts import (
    EngineInput,
    EngineResult,
    GrowthSchedule,
    IndexAltRow,
    PropertyType,
    RecoveryStructure,
    Sensitivities,
    SensitivityGrid,
    Sourced,
    TornadoRow,
)
from avm.contracts.inputs import EFF_MAX, EFF_MIN
from avm.engine import direct_cap, tenant_recoveries

RATE_STEPS = (-0.005, -0.0025, 0.0, 0.0025, 0.005)
NOI_STEPS = (-0.10, -0.05, 0.0, 0.05, 0.10)


# ---------------------------------------------------------------- grids


def dcf_grid(inp: EngineInput, base: EngineResult) -> SensitivityGrid | None:
    """``V_dcf`` at (r + a, exit_cap + b) with cash flows held."""
    from avm.engine.run import dcf_at

    if base.dcf is None or base.schedule is None or base.dcf.exit_cap is None or base.dcf.noi_terminal is None:
        return None
    n = base.dcf.hold_periods
    cfs = list(base.schedule.lines["cash_flow"][:n])
    r, xc, nt = base.dcf.discount_rate, base.dcf.exit_cap, base.dcf.noi_terminal
    vals = tuple(
        tuple(dcf_at(inp, cfs, nt, r + da, xc + db).value if xc + db > 0 else None for db in RATE_STEPS)
        for da in RATE_STEPS
    )
    return SensitivityGrid(
        row_label="discount_rate",
        col_label="exit_cap",
        row_values=tuple(r + s for s in RATE_STEPS),
        col_values=tuple(xc + s for s in RATE_STEPS),
        values=vals,
    )


def cap_grid(inp: EngineInput, base: EngineResult, reserve_quantity: float | None = None) -> SensitivityGrid | None:
    """``V_cap`` at (cap + a, NOI · (1 + f)).  ``reserve_quantity``: the cash-flow reserve basis (default ``ip.quantity``)."""
    ip = base.in_place
    if ip is None:
        return None
    q = ip.quantity if reserve_quantity is None else reserve_quantity
    vals = tuple(
        tuple(direct_cap.value_at(inp, ip.noi_for_cap * (1.0 + f), ip.cap_rate + s, ip.cap_deduct, q) for f in NOI_STEPS)
        for s in RATE_STEPS
    )
    return SensitivityGrid(
        row_label="cap_rate",
        col_label="noi_change",
        row_values=tuple(ip.cap_rate + s for s in RATE_STEPS),
        col_values=NOI_STEPS,
        values=vals,
    )


# ---------------------------------------------------------------- input transforms


def _sv(s: Sourced, v: float) -> Sourced:
    return s.model_copy(update={"value": v})


def _clip(x: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, x))


def _map_unit_types(inp: EngineInput, fn: Callable) -> EngineInput:
    """``fn`` over every leasing parameter set: the unit types and the appraisal leasing profiles (2026-11-26), so a
    sensitivity moves a profiled cohort too."""
    uts = {k: fn(v) for k, v in inp.assumptions.unit_types.items()}
    lps = {k: fn(v) for k, v in inp.assumptions.leasing_profiles.items()}
    return inp.model_copy(update={"assumptions": inp.assumptions.model_copy(
        update={"unit_types": uts, "leasing_profiles": lps})})


def _scale_field(uta, names: tuple[str, ...], f: Callable[[float], float]):  # noqa: ANN001, ANN202
    upd = {n: _sv(getattr(uta, n), f(getattr(uta, n).value)) for n in names if getattr(uta, n) is not None}
    return uta.model_copy(update=upd)


def market_rent(inp: EngineInput, factor: float) -> EngineInput:
    """Market rent x factor (leased unit types and unit-kernel market rents)."""
    out = _map_unit_types(inp, lambda u: _scale_field(u, ("market_rent",), lambda v: v * factor))
    if inp.unit_mix:
        # seniors and hotel project from the in-place rate (their kernels never read market_monthly)
        rate_kernel = inp.property.property_type in (PropertyType.SENIORS, PropertyType.HOTEL)
        mix = tuple(r.model_copy(update={"in_place_monthly": r.in_place_monthly * factor} if rate_kernel else
                                 {"market_monthly": r.market_monthly * factor}) for r in inp.unit_mix)
        out = out.model_copy(update={"unit_mix": mix})
    return out


def renewal_probability(inp: EngineInput, d: float) -> EngineInput:
    """Library and cohort renewal probabilities + d, clipped to [0, 1]."""
    out = _map_unit_types(inp, lambda u: _scale_field(u, ("renewal_probability",), lambda v: _clip(v + d, 0.0, 1.0)))
    coh = tuple(
        c if c.renewal_prob is None else c.model_copy(update={"renewal_prob": _clip(c.renewal_prob + d, 0.0, 1.0)})
        for c in inp.cohorts
    )
    out = out.model_copy(update={"cohorts": coh})
    # an extra that a module re-applies to a unit type (retail's anchor renewal) is shocked too, or the module would
    # put the unshocked value back when it fills the unit types
    extra = dict(inp.assumptions.extra)
    sv = extra.get("anchor_renewal_probability")
    if sv is not None:
        extra["anchor_renewal_probability"] = sv.model_copy(update={"value": _clip(sv.value + d, 0.0, 1.0)})
        out = out.model_copy(update={"assumptions": out.assumptions.model_copy(update={"extra": extra})})
    return out


def downtime(inp: EngineInput, d: float) -> EngineInput:
    """Downtime months + d, floored at 0."""
    return _map_unit_types(inp, lambda u: _scale_field(u, ("downtime_months",), lambda v: max(0.0, v + d)))


def _shift(gs: GrowthSchedule | None, d: float) -> GrowthSchedule | None:
    if gs is None:
        return None
    return GrowthSchedule(rates=tuple(_sv(r, r.value + d) for r in gs.rates))


def opex_growth(inp: EngineInput, d: float) -> EngineInput:
    """Every expense growth schedule (opex, tax, insurance, utilities) + d."""
    a = inp.assumptions
    upd = {n: _shift(getattr(a, n), d) for n in ("opex_growth", "tax_growth", "insurance_growth", "utilities_growth")}
    return inp.model_copy(update={"assumptions": a.model_copy(update=upd)})


TENANT_SHOCK_EFF_FLOOR = 0.5
"""Tenant-by-tenant recovery shock: the factor moves by d / max(efficiency, this)."""


def recovery_efficiency(inp: EngineInput, d: float) -> EngineInput:
    """Recovery efficiency (and market efficiency when set) + d, clipped to [0, 1.10].

    With a calibrated base-year stop (``recovery.base_stop``, I1) the efficiency
    does not enter B.5, so the pass-through share ``stop_share`` (b) moves by d instead.
    """
    rc = inp.recovery
    upd = {"efficiency": _clip(rc.efficiency + d, EFF_MIN, EFF_MAX)}
    if rc.base_stop is not None:
        upd["stop_share"] = _clip((1.0 if rc.stop_share is None else rc.stop_share) + d, EFF_MIN, EFF_MAX)
    if rc.eff_market is not None:
        upd["eff_market"] = _clip(rc.eff_market + d, EFF_MIN, EFF_MAX)
    elif rc.market_structure and RecoveryStructure(rc.structure) is not RecoveryStructure.NET:
        # net market leases on a non-net building recover at eff_market, else 1 (recoveries.market_net_efficiency)
        upd["eff_market"] = _clip(1.0 + d, EFF_MIN, EFF_MAX)
    if rc.pass_through:  # lines recovered on their own (taxes) move with the shock too
        upd["pass_through"] = {c: _clip(e + d, EFF_MIN, EFF_MAX) for c, e in rc.pass_through.items()}
    if tenant_recoveries.any_own(inp):
        # tenant by tenant (2026-11-23): the in-place rows recalibrate to the statement, which absorbs the efficiency
        # shift, so the tenant factor moves instead, bounded: 1 + d / max(eff, 0.5).  Efficiency, stop share and market
        # efficiency still shift as above: they move the rolled space (eff_mkt falls back to the shifted efficiency),
        # and on uncalibrated builds the building-terms rows (the scale then moves only rent-roll-terms rows)
        upd["tenant_factor_scale"] = max(0.0, 1.0 + d / max(rc.efficiency, TENANT_SHOCK_EFF_FLOOR))
    return inp.model_copy(update={"recovery": rc.model_copy(update=upd)})


def no_in_place_escalation(inp: EngineInput) -> EngineInput:
    """``g_ip = 0``: library in-place escalation and every cohort override set to 0."""
    out = _map_unit_types(inp, lambda u: _scale_field(u, ("in_place_escalation_pct",), lambda v: 0.0))
    coh = tuple(c.model_copy(update={"escalation_pct": 0.0}) for c in inp.cohorts)
    return out.model_copy(update={"cohorts": coh})


def stabilized_occupancy(inp: EngineInput, d: float) -> EngineInput:
    """Stabilized occupancy + d, clipped to [0, 1]."""
    a = inp.assumptions
    so = _sv(a.stabilized_occupancy, _clip(a.stabilized_occupancy.value + d, 0.0, 1.0))
    return inp.model_copy(update={"assumptions": a.model_copy(update={"stabilized_occupancy": so})})


def ti_lc(inp: EngineInput, factor: float) -> EngineInput:
    """TI and LC (new and renewal) x factor; the multifamily turn cost per unit too."""
    names = ("ti_new", "ti_renewal", "lc_new", "lc_renewal")
    out = _map_unit_types(inp, lambda u: _scale_field(u, names, lambda v: v * factor))
    tc = out.assumptions.turn_cost_per_unit
    if tc is not None:
        out = out.model_copy(update={"assumptions": out.assumptions.model_copy(
            update={"turn_cost_per_unit": _sv(tc, tc.value * factor)})})
    return out


TORNADO_CASES: tuple[tuple[str, str, Callable[[EngineInput], EngineInput]], ...] = (
    ("market_rent", "-10%", lambda i: market_rent(i, 0.90)),
    ("market_rent", "+10%", lambda i: market_rent(i, 1.10)),
    ("renewal_probability", "-0.10", lambda i: renewal_probability(i, -0.10)),
    ("renewal_probability", "+0.10", lambda i: renewal_probability(i, 0.10)),
    ("downtime_months", "-3", lambda i: downtime(i, -3.0)),
    ("downtime_months", "+3", lambda i: downtime(i, 3.0)),
    ("opex_growth", "-0.01", lambda i: opex_growth(i, -0.01)),
    ("opex_growth", "+0.01", lambda i: opex_growth(i, 0.01)),
    ("recovery_efficiency", "-0.10", lambda i: recovery_efficiency(i, -0.10)),
    ("recovery_efficiency", "+0.10", lambda i: recovery_efficiency(i, 0.10)),
    ("in_place_escalation", "g_ip = 0", no_in_place_escalation),
    ("stabilized_occupancy", "-0.05", lambda i: stabilized_occupancy(i, -0.05)),
    ("stabilized_occupancy", "+0.05", lambda i: stabilized_occupancy(i, 0.05)),
    ("ti_lc", "-25%", lambda i: ti_lc(i, 0.75)),
    ("ti_lc", "+25%", lambda i: ti_lc(i, 1.25)),
)


def tornado(inp: EngineInput, base: EngineResult, deps=None) -> tuple[TornadoRow, ...]:  # noqa: ANN001
    """One-at-a-time full re-runs of ``value_loan``.

    Each re-run keeps the base run's hold extension (``extend``), so a row shows the driver's effect at the same hold
    and exit year, never a driver effect mixed with a one-year change of hold (2026-11-24, intended).
    """
    from avm.engine.run import value_loan

    v_dcf0 = base.dcf.value if base.dcf is not None else None
    ext = base.dcf.hold_extension_years if base.dcf is not None else 0  # same hold as the base run
    v0 = base.reconciliation.value if base.reconciliation is not None else None
    rows = []
    for driver, case, fn in TORNADO_CASES:
        try:
            res = value_loan(fn(inp), deps, sensitivities=False, extend=ext)
        except ValueError:
            # the stressed case fails (e.g. no approach survives reconciliation):
            # blank row; the base valuation stands
            rows.append(TornadoRow(driver=driver, case=case, value_dcf=None, value=None, delta_dcf=None, delta_value=None))
            continue
        vd = res.dcf.value if res.dcf is not None else None
        v = res.reconciliation.value if res.reconciliation is not None else None
        rows.append(
            TornadoRow(
                driver=driver,
                case=case,
                value_dcf=vd,
                value=v,
                delta_dcf=None if vd is None or v_dcf0 is None else vd - v_dcf0,
                delta_value=None if v is None or v0 is None else v - v0,
            )
        )
    return tuple(rows)


def index_alt(inp: EngineInput, base: EngineResult, index_fn) -> tuple[IndexAltRow, ...]:  # noqa: ANN001
    """Alternative indexed values (needs ``index_fn``, origination on/before as-of, and a series)."""
    if index_fn is None or inp.origination is None or inp.ncreif is None or inp.origination.date > inp.as_of:
        return ()
    cfg = inp.settings.index
    ser = inp.ncreif
    rows = []

    def one(label: str, series, c) -> None:  # noqa: ANN001
        try:
            r = index_fn(inp.origination, series, inp.as_of, c)
            rows.append(IndexAltRow(label=label, value=r.value, cut=series.cut.description))
        except (ValueError, LookupError):
            rows.append(IndexAltRow(label=label, value=None, cut=series.cut.description))

    from avm.engine.indexing import basis_used, other_bases

    # the other bases as sensitivities (mvi only when the series carries it)
    used = base.indexing.basis if base.indexing is not None else basis_used(ser, cfg.basis)
    for b in other_bases(ser, used):
        one(f"{b.value} basis", ser, cfg.model_copy(update={"basis": b}))
    for fb in ser.fallbacks[:2]:
        one(f"fallback cut: {fb.cut.description}", fb, cfg)
    return tuple(rows)


def run(inp: EngineInput, base_result: EngineResult, deps=None, *, reserve_quantity: float | None = None) -> Sensitivities:  # noqa: ANN001
    """All B.13 tables for a base result."""
    from avm.engine.run import resolve_deps

    d = resolve_deps(inp, deps)
    return Sensitivities(
        dcf_grid=dcf_grid(inp, base_result),
        cap_grid=cap_grid(inp, base_result, reserve_quantity),
        tornado=tornado(inp, base_result, d),
        index_alt=index_alt(inp, base_result, d.index_fn),
    )


__all__ = [
    "NOI_STEPS",
    "RATE_STEPS",
    "TORNADO_CASES",
    "cap_grid",
    "dcf_grid",
    "downtime",
    "index_alt",
    "market_rent",
    "no_in_place_escalation",
    "opex_growth",
    "recovery_efficiency",
    "renewal_probability",
    "run",
    "stabilized_occupancy",
    "ti_lc",
    "tornado",
]
