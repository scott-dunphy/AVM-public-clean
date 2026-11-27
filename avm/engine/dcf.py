"""DCF kernel and terminal value (B.7).

``value(cash_flows, r, delta, timing, *, noi_terminal, exit_cap, selling_cost,
reversion_net)`` is the kernel used by ``engine.run`` and directly by Tier A
parity.  Hold length = ``len(cash_flows)``.  Exactly one of
(``noi_terminal`` + ``exit_cap``) or ``reversion_net`` is given.

Timing:

* ``end``: ``DF_t = (1 + r)^(-t*delta)``
* ``mid``: ``DF_t = (1 + r)^(-(t - 0.5)*delta)``
* ``monthly`` (parity only): each period's cash flow is spread evenly over
  its ``12*delta`` months, month ``k`` (1-based from the analysis start)
  discounted at ``(1 + r)^(-k/12)``; the reported per-period discount factor
  is the mean of its monthly factors.

The reversion is always discounted from the end of the hold:
``PV_TV = TV_net * (1 + r)^(-N*delta)``.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from collections.abc import Sequence

from avm.contracts import DcfResult, DiscountTiming, TerminalNoiBasis


def discount_factors(n: int, r: float, delta: float, timing: DiscountTiming | str) -> tuple[float, ...]:
    """Per-period discount factors for periods 1..n."""
    tm = DiscountTiming(timing)
    if tm is DiscountTiming.END:
        return tuple((1.0 + r) ** (-t * delta) for t in range(1, n + 1))
    if tm is DiscountTiming.MID:
        return tuple((1.0 + r) ** (-(t - 0.5) * delta) for t in range(1, n + 1))
    months = round(12 * delta)
    if months < 1 or abs(months - 12 * delta) > 1e-9:
        raise ValueError("monthly timing needs a whole number of months per period")
    out = []
    for t in range(1, n + 1):
        ks = range((t - 1) * months + 1, t * months + 1)
        out.append(sum((1.0 + r) ** (-k / 12.0) for k in ks) / months)
    return tuple(out)


def value(
    cash_flows: Sequence[float],
    r: float,
    delta: float,
    timing: DiscountTiming | str,
    *,
    noi_terminal: float | None = None,
    exit_cap: float | None = None,
    selling_cost: float = 0.0,
    reversion_net: float | None = None,
) -> DcfResult:
    """Present value of a hold of ``len(cash_flows)`` periods plus reversion (B.7)."""
    n = len(cash_flows)
    if n < 1:
        raise ValueError("cash_flows must not be empty")
    if r <= -1.0:
        raise ValueError("discount rate must be > -1")
    by_cap = noi_terminal is not None or exit_cap is not None
    if by_cap == (reversion_net is not None):
        raise ValueError("give exactly one of (noi_terminal + exit_cap) or reversion_net")
    tm = DiscountTiming(timing)
    dfs = discount_factors(n, r, delta, tm)
    pv = tuple(float(cf) * df for cf, df in zip(cash_flows, dfs))
    pv_cf = sum(pv)
    if by_cap:
        if noi_terminal is None or exit_cap is None:
            raise ValueError("noi_terminal and exit_cap must be given together")
        if exit_cap <= 0:
            raise ValueError("exit_cap must be > 0")
        tv_gross: float | None = noi_terminal / exit_cap
        tv_net = tv_gross * (1.0 - selling_cost)
    else:
        tv_gross = None
        assert reversion_net is not None
        tv_net = float(reversion_net)
    pv_tv = tv_net * (1.0 + r) ** (-n * delta)
    v = pv_cf + pv_tv
    return DcfResult(
        discount_rate=r,
        exit_cap=exit_cap if by_cap else None,
        selling_cost=selling_cost if by_cap else 0.0,
        noi_terminal=noi_terminal if by_cap else None,
        tv_gross=tv_gross,
        tv_net=tv_net,
        pv_terminal=pv_tv,
        pv_cash_flows=pv_cf,
        value=v,
        terminal_share=pv_tv / v if v != 0 else 0.0,
        timing=tm,
        delta=delta,
        hold_periods=n,
        discount_factors=dfs,
        pv=pv,
    )


def terminal_noi(noi: Sequence[float], n: int, m: int, basis: TerminalNoiBasis | str) -> float:
    """``NOI_term`` (B.7): forward = sum of periods N+1..K; final_year = last 12 months of the hold."""
    per_year = 12 // m
    b = TerminalNoiBasis(basis)
    if b is TerminalNoiBasis.FORWARD:
        vals = noi[n : n + per_year]
        if len(vals) != per_year:
            raise ValueError("forward terminal NOI needs 12 months of projection after the hold")
        return float(sum(vals))
    return float(sum(noi[n - per_year : n]))


def npv_at(
    rate: float,
    cash_flows: Sequence[float],
    delta: float,
    timing: DiscountTiming | str,
    tv_net: float,
) -> float:
    """PV of ``cash_flows`` plus ``tv_net`` at ``rate`` (used by ``irr``)."""
    dfs = discount_factors(len(cash_flows), rate, delta, timing)
    return sum(c * d for c, d in zip(cash_flows, dfs)) + tv_net * (1.0 + rate) ** (-len(cash_flows) * delta)


def irr(
    price: float,
    cash_flows: Sequence[float],
    delta: float,
    timing: DiscountTiming | str,
    tv_net: float,
    *,
    lo: float = -0.99,
    hi: float = 10.0,
    tol: float = 1e-12,
    max_iter: int = 500,
) -> float:
    """Unlevered IRR: the rate at which the PV of the hold and reversion equals ``price`` (bisection)."""
    f = lambda x: npv_at(x, cash_flows, delta, timing, tv_net) - price  # noqa: E731
    flo, fhi = f(lo), f(hi)
    if flo * fhi > 0:
        raise ValueError("IRR not bracketed")
    for _ in range(max_iter):
        mid = 0.5 * (lo + hi)
        fm = f(mid)
        if fm == 0 or (hi - lo) < tol:
            return mid
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
    return 0.5 * (lo + hi)


__all__ = ["discount_factors", "irr", "npv_at", "terminal_noi", "value"]
