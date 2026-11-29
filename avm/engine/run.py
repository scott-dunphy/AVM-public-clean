"""``value_loan(EngineInput) -> EngineResult`` (B.3-B.13; G, WP1).

Pure and deterministic: same input, byte-identical JSON.  Dependencies owned
by other work packages are injectable through ``Deps``:

* ``module``: the ``PropertyTypeModule`` (WP2 ``types.registry.get``);
* ``index_fn``, ``reconcile_fn``, ``bridge_fn``: WP3 functions.

With ``deps=None`` (or a field left ``None``) they are resolved *at call
time* to the WP2 registry module and the WP3 functions (integration I1).
There is no stub fallback on the default path; ``engine.stubs`` is used only
when a test injects it explicitly (``no_deps``).

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from avm.contracts import (
    Approach,
    ApproachValue,
    BridgeResult,
    DcfResult,
    EngineInput,
    EngineResult,
    IndexResult,
    InPlaceResult,
    PropertyTypeModule,
    ReconResult,
    RunMeta,
    Schedule,
    SchedulePeriod,
    Sensitivities,
    TerminalNoiBasis,
)
from avm.contracts.flags import loan_status
from avm.engine import cashflow, dcf, direct_cap
from avm.engine.dcf import terminal_noi
from avm.engine.grid import build_grid

ENGINE_VERSION = "0.1.0"


@dataclass(frozen=True)
class Deps:
    """Injectable cross-package dependencies (``None`` = resolve at call time)."""

    module: Any = None
    index_fn: Any = None
    reconcile_fn: Any = None
    bridge_fn: Any = None
    resolved: bool = False


def resolve_deps(inp: EngineInput, deps: Deps | None = None) -> Deps:
    """Fill missing dependencies with the real WP2 registry module and WP3 functions.

    Since integration I1 there is no stub fallback on the default path: a
    missing WP2/WP3 module is an ``ImportError`` and an unregistered property
    type a ``KeyError``.  ``engine.stubs`` remains for explicit test injection
    only (``no_deps``).
    """
    d = deps or Deps()
    if d.resolved:
        return d
    from avm.engine import bridge, indexing, reconcile  # WP3
    from avm.engine.types import registry  # WP2

    return Deps(
        module=d.module if d.module is not None else registry.get(inp.property.property_type),
        index_fn=d.index_fn if d.index_fn is not None else indexing.index_value,
        reconcile_fn=d.reconcile_fn if d.reconcile_fn is not None else reconcile.reconcile,
        bridge_fn=d.bridge_fn if d.bridge_fn is not None else bridge.build,
        resolved=True,
    )


def no_deps(module: PropertyTypeModule | None = None) -> Deps:
    """Resolved deps with no index, no bridge, stub reconciliation (explicit test injection only).

    ``module=None`` uses the leased stub module (``engine.stubs``).
    """
    from avm.engine.stubs import stub_reconcile

    return Deps(module=module, index_fn=None, reconcile_fn=stub_reconcile, bridge_fn=None, resolved=True)


def dcf_at(inp: EngineInput, cash_flows: list[float], noi_term: float, r: float, exit_cap: float) -> DcfResult:
    """DCF kernel on held cash flows at a given discount rate and exit cap."""
    st = inp.settings
    m = st.frequency.months
    return dcf.value(
        cash_flows,
        r,
        m / 12.0,
        st.discount_timing,
        noi_terminal=noi_term,
        exit_cap=exit_cap,
        selling_cost=inp.assumptions.selling_cost_pct.value,
    )


def _approach_values(dres: DcfResult, ip: InPlaceResult, idx: IndexResult | None,
                     inp: EngineInput) -> dict[Approach, ApproachValue]:
    """Point value of each approach (no range since 2026-11-21, user: "remove low and high")."""
    out: dict[Approach, ApproachValue] = {Approach.DCF: ApproachValue(approach=Approach.DCF, value=dres.value)}
    if ip.value is not None:
        out[Approach.CAP] = ApproachValue(approach=Approach.CAP, value=ip.value)
    if idx is not None and inp.origination is not None:
        out[Approach.INDEX] = ApproachValue(approach=Approach.INDEX, value=idx.value)
    return out


def _cap_noi(cf: Any, st: Any) -> list[float]:
    """NOI as capitalized at exit: net of reserves when configured."""
    if st.cap_noi_net_of_reserves:
        return [cf.noi[t] - cf.reserves[t] for t in range(len(cf.noi))]
    return list(cf.noi)


def hold_extension(noi_cap: list[float], n: int, m: int, st: Any) -> int:
    """1 when the forward year's NOI is more than ``st.hold_extension_noi_drop`` below the final hold year's.

    Forward terminal basis only (a final-year basis never capitalizes the forward year); no extension when the
    final hold year's NOI is not positive.  Extended once at most.
    """
    x = st.hold_extension_noi_drop
    if x is None or TerminalNoiBasis(st.terminal_noi_basis) is not TerminalNoiBasis.FORWARD:
        return 0
    k = 12 // m
    last, fwd = sum(noi_cap[n - k:n]), sum(noi_cap[n:n + k])
    return 1 if last > 0 and fwd < (1.0 - x) * last else 0


def value_loan(inp: EngineInput, deps: Deps | None = None, *, sensitivities: bool = True,
               extend: int | None = None) -> EngineResult:
    """Value one loan's collateral (pure).  ``sensitivities=False`` skips B.13 (tornado re-runs).

    ``extend`` pins the hold extension (the tornado re-runs keep the base run's); ``None`` decides it here.
    """
    d = resolve_deps(inp, deps)
    module = d.module
    if module is None:  # explicit ``no_deps()`` injection without a module
        from avm.engine.stubs import LeasedStubModule

        module = LeasedStubModule(key=inp.property.property_type)
    st = inp.settings
    grid = build_grid(st, inp.analysis_start)
    rev = module.build_revenue(inp, grid)
    cf = cashflow.build(inp, grid, rev)
    ext = hold_extension(_cap_noi(cf, st), grid.n, grid.m, st) if extend is None else extend
    if ext:  # the forward year's rollover sits inside the hold; the sale is priced on the year after it
        grid = build_grid(st, inp.analysis_start, hold_years=st.hold_years + ext)
        rev = module.build_revenue(inp, grid)
        cf = cashflow.build(inp, grid, rev)
    K, N, m = grid.k, grid.n, grid.m
    ip_rev = module.in_place_revenue(inp)

    noi_cap = _cap_noi(cf, st)
    noi_term = terminal_noi(noi_cap, N, m, st.terminal_noi_basis)
    a = inp.assumptions
    cfs = cf.cash_flow[:N]
    dres = dcf_at(inp, cfs, noi_term, a.discount_rate.value, a.exit_cap())
    if ext:
        dres = dres.model_copy(update={"hold_extension_years": ext})
    yr1 = sum(cf.noi[: 12 // m])
    dres = dres.model_copy(update={"implied_going_in_cap": yr1 / dres.value if dres.value != 0 else None})

    lines = dict(cf.lines)
    lines["discount_factor"] = list(dres.discount_factors) + [0.0] * (K - N)
    lines["pv"] = list(dres.pv) + [0.0] * (K - N)
    schedule = Schedule(
        periods=tuple(SchedulePeriod(t=p.t, start=p.start, end=p.end, year=p.year) for p in grid.periods),
        lines={k: tuple(v) for k, v in lines.items()},
    )

    ip = direct_cap.value(inp, ip_rev, reserve_quantity=rev.quantity, tenants=cf.tenants)

    idx: IndexResult | None = None
    index_error: str | None = None
    # an origination after the as-of date has no appraisal-to-today path: no index and no bridge (V-EN-23 warns)
    orig_ok = inp.origination is not None and inp.origination.date <= inp.as_of
    if (inp.origination is not None and not orig_ok and d.index_fn is not None and inp.ncreif is not None
            and inp.weights.get(Approach.INDEX, 0.0) > 0):  # only where an index approach would otherwise run
        index_error = (f"origination date {inp.origination.date.isoformat()} is after the as-of date "
                       f"{inp.as_of.isoformat()}")
    if d.index_fn is not None and orig_ok and inp.ncreif is not None:
        try:
            idx = d.index_fn(inp.origination, inp.ncreif, inp.as_of, st.index)
        except ValueError as e:  # the index cannot be built for this origination and date: the approach is skipped
            idx, index_error = None, str(e)  # kept on the result; the rule V-EN-23 reports it (warn, never a stop)

    values = _approach_values(dres, ip, idx, inp)
    confidence = {k: v for k, v in inp.confidence.items()}
    if ip.value is None:
        confidence[Approach.CAP] = 0.0
    if dres.value <= 0.0:  # B.8 / B.11: a non-positive approach value is dropped (weight 0), like the cap
        confidence[Approach.DCF] = 0.0
    recon: ReconResult | None = d.reconcile_fn(values, dict(inp.weights), confidence, st)

    bridge: BridgeResult | None = None
    if d.bridge_fn is not None and orig_ok and recon is not None:
        dcap = 0.0
        if inp.ncreif is not None:
            dd = direct_cap.ncreif_cap_delta(inp.ncreif, inp.origination.date, inp.as_of)
            dcap = 0.0 if dd is None else dd
        bridge = d.bridge_fn(inp.origination, ip, recon.value, dcap, appreciation=idx.A if idx is not None else None)

    flags = tuple(inp.input_flags)
    meta = RunMeta(
        loan_id=inp.loan_id, as_of=inp.as_of, engine_version=ENGINE_VERSION, input_hash=inp.input_hash, status=loan_status(flags)
    )
    result = EngineResult(
        meta=meta,
        inputs=inp,
        schedule=schedule,
        rollover=rev.generations,
        dcf=dres,
        in_place=ip,
        indexing=idx,
        reconciliation=recon,
        bridge=bridge,
        flags=flags,
        tenant_recoveries=cf.tenants,
        index_error=index_error,
    )
    extra = tuple(module.type_checks(inp, result))
    if extra:
        flags = flags + extra
        result = result.model_copy(update={"flags": flags, "meta": meta.model_copy(update={"status": loan_status(flags)})})
    if sensitivities:
        from avm.engine import sensitivity

        sens: Sensitivities = sensitivity.run(inp, result, deps=d, reserve_quantity=rev.quantity)
        result = result.model_copy(update={"sensitivities": sens})
    return EngineResult.model_validate(result.model_dump())


__all__ = ["Deps", "ENGINE_VERSION", "dcf_at", "hold_extension", "no_deps", "resolve_deps", "value_loan"]
