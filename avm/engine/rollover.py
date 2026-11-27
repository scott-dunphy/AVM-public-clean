"""Cohort rollover generations (B.2).

* ``leasing_params(uta)``: library leasing parameters of one unit type as
  plain floats (``LeasingParams``).
* ``blend(params, p)``: probability-weighted downtime, term, free rent, TI,
  rent and LC factors for one generation.
* ``split_vacant(cohorts, nra, occ_star)``: lease-up vs structural vacant
  area per unit type.
* ``generations(...)``: the generation chain ``g = 0..`` of one cohort.

Conventions: ``x_0 = +inf`` for BEYOND cohorts (never roll inside the
horizon).  MTM cohorts (and occupied cohorts whose lease has already expired,
``months_to_expiry <= 0``) expire at ``months_to_expiry`` if positive, else at
the library ``mtm_term_months`` (default 6), then roll at the library renewal
probability.  The vacant lease-up cohort has ``x_0 = 0``; its first generation
uses ``p = 0`` and downtime ``vacant_lease_up_months / 2``.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from avm.contracts import Cohort, CohortBucket, Grid, UnitTypeAssumptions
from avm.engine.grid import per
from avm.engine.growth import Rates, index_for_year

INF = math.inf
DEFAULT_MTM_TERM = 6.0


@dataclass(frozen=True)
class LeasingParams:
    """Library leasing parameters for one unit type (B.2), plain floats."""

    unit_type: str
    market_rent: float
    renewal_probability: float
    downtime_months: float
    term_new: float
    term_renewal: float
    ti_new: float = 0.0
    ti_renewal: float = 0.0
    lc_new: float = 0.0
    lc_renewal: float = 0.0
    free_new: float = 0.0
    free_renewal: float = 0.0
    renewal_rent_adjustment: float = 0.0
    in_place_escalation: float = 0.0
    lease_escalation: float = 0.0
    vacant_lease_up_months: float = 0.0
    mtm_term_months: float = DEFAULT_MTM_TERM


_REQUIRED = {
    "market_rent": "market_rent",
    "renewal_probability": "renewal_probability",
    "downtime_months": "downtime_months",
    "term_new": "term_new_months",
    "term_renewal": "term_renewal_months",
}
_OPTIONAL = {
    "ti_new": "ti_new",
    "ti_renewal": "ti_renewal",
    "lc_new": "lc_new",
    "lc_renewal": "lc_renewal",
    "free_new": "free_rent_new_months",
    "free_renewal": "free_rent_renewal_months",
    "renewal_rent_adjustment": "renewal_rent_adjustment",
    "in_place_escalation": "in_place_escalation_pct",
    "lease_escalation": "lease_escalation_pct",
    "vacant_lease_up_months": "vacant_lease_up_months",
    "mtm_term_months": "mtm_term_months",
}


def leasing_params(uta: UnitTypeAssumptions) -> LeasingParams:
    """Plain-float parameters; required fields must be resolved, optional ones default to 0 (MTM term 6)."""
    kw: dict[str, float] = {}
    for name, field in _REQUIRED.items():
        sv = getattr(uta, field)
        if sv is None:
            raise ValueError(f"unit type {uta.unit_type!r}: assumption {field!r} not resolved")
        kw[name] = float(sv.value)
    for name, field in _OPTIONAL.items():
        sv = getattr(uta, field)
        if sv is not None:
            kw[name] = float(sv.value)
    return LeasingParams(unit_type=uta.unit_type, **kw)


@dataclass(frozen=True)
class Blend:
    """Probability-weighted values for one generation (B.2)."""

    p: float
    downtime: float
    term: float
    free: float
    ti: float
    rent_factor: float
    lc_factor: float


def blend(lp: LeasingParams, p: float, *, downtime: float | None = None) -> Blend:
    """``d_b, T_b, fr_b, ti_b, rent_blend, lc_blend`` at renewal probability ``p``.

    ``downtime`` overrides ``d_b`` (lease-up first generation).
    """
    q = 1.0 - p
    adj = 1.0 + lp.renewal_rent_adjustment
    return Blend(
        p=p,
        downtime=q * lp.downtime_months if downtime is None else downtime,
        term=p * lp.term_renewal + q * lp.term_new,
        free=p * lp.free_renewal + q * lp.free_new,
        ti=p * lp.ti_renewal + q * lp.ti_new,
        rent_factor=p * adj + q,
        lc_factor=p * adj * lp.lc_renewal + q * lp.lc_new,
    )


def split_vacant(cohorts: Sequence[Cohort], nra: float, occ_star: float) -> tuple[dict[str, float], dict[str, float]]:
    """Split VACANT cohorts' area into lease-up and structural area by unit type (B.2).

    ``A_leaseup = clip(max(0, occ*·NRA − A_occupied), 0, vacant)`` allocated pro rata
    to unit types' vacant area; the rest is structural.  All cohorts passed are
    one quantity group (same unit); ``nra`` is that group's total quantity.
    """
    occupied = sum(c.area for c in cohorts if c.bucket != CohortBucket.VACANT.value)
    vac: dict[str, float] = {}
    for c in cohorts:
        if c.bucket == CohortBucket.VACANT.value:
            vac[c.unit_type] = vac.get(c.unit_type, 0.0) + c.area
    vac_total = sum(vac.values())
    lease_up_total = min(max(0.0, occ_star * nra - occupied), vac_total)
    lease_up: dict[str, float] = {}
    structural: dict[str, float] = {}
    for u, a in vac.items():
        lu = lease_up_total * a / vac_total if vac_total > 0 else 0.0
        lease_up[u] = lu
        structural[u] = a - lu
    return lease_up, structural


@dataclass(frozen=True)
class Generation:
    """One cohort generation (g = 0 is the in-place lease)."""

    g: int
    area: float
    start: float  # s_g (0 for g = 0)
    expiry: float  # x_g (inf when never expires inside the horizon)
    prev_expiry: float  # x_{g-1} (= start for g = 0)
    start_rent: float  # S_g $/qty/yr (g = 0: R_c / A_c)
    p: float
    downtime: float
    term: float | None
    free: float
    ti_psf: float
    lc_factor: float
    booked_period: int | None
    ti: float = 0.0
    lc: float = 0.0


def avg_escalation(g_new: float, term_months: float) -> float:
    """Average escalation factor over the term: ((1+g)^(T/12) − 1) / (g·T/12), 1 when g = 0."""
    if g_new == 0 or term_months <= 0:
        return 1.0
    yrs = term_months / 12.0
    return ((1.0 + g_new) ** yrs - 1.0) / (g_new * yrs)


def initial_expiry(cohort: Cohort, lp: LeasingParams) -> float:
    """``x_0`` for an occupied cohort: inf for BEYOND, MTM term for MTM/expired, else ``months_to_expiry``."""
    if cohort.bucket == CohortBucket.BEYOND.value:
        return INF
    x = cohort.months_to_expiry
    if cohort.bucket == CohortBucket.MTM.value or x is None or x <= 0:
        if x is not None and x > 0:
            return float(x)
        return lp.mtm_term_months
    return float(x)


def chain(
    *,
    area: float,
    x0: float,
    first: Blend,
    lp: LeasingParams,
    grid: Grid,
    g_mkt: Rates,
    g_lc: Rates,
) -> list[Generation]:
    """Generations g >= 1 following an in-place expiry (or lease-up start) ``x0``.

    Generation 1 uses ``first``; later ones the library blend.
    """
    out: list[Generation] = []
    horizon = grid.k * grid.m
    lib = blend(lp, lp.renewal_probability)
    prev_x = x0
    g = 1
    while math.isfinite(prev_x):
        b = first if g == 1 else lib
        s = prev_x + b.downtime
        if s >= horizon:
            break
        x = s + b.term
        g_prev = index_for_year(g_mkt, grid.year(per(prev_x, grid)))
        start_rent = lp.market_rent * g_prev * b.rent_factor
        tp = per(s, grid)
        ti = area * b.ti * index_for_year(g_lc, grid.year(tp))
        lc = area * lp.market_rent * g_prev * (b.term / 12.0) * avg_escalation(lp.lease_escalation, b.term) * b.lc_factor
        out.append(
            Generation(
                g=g,
                area=area,
                start=s,
                expiry=x,
                prev_expiry=prev_x,
                start_rent=start_rent,
                p=b.p,
                downtime=b.downtime,
                term=b.term,
                free=b.free,
                ti_psf=b.ti,
                lc_factor=b.lc_factor,
                booked_period=tp,
                ti=ti,
                lc=lc,
            )
        )
        prev_x = x
        g += 1
        if b.term <= 0:
            raise ValueError("lease term must be > 0")
    return out


def cohort_generations(
    cohort: Cohort,
    lp: LeasingParams,
    grid: Grid,
    g_mkt: Rates,
    g_lc: Rates,
) -> list[Generation]:
    """Generation 0 (in-place lease) and its rollover chain for an occupied cohort."""
    if cohort.bucket == CohortBucket.VACANT.value:
        raise ValueError("use lease_up_generations for VACANT cohorts")
    p_c = lp.renewal_probability if cohort.renewal_prob is None else cohort.renewal_prob
    x0 = initial_expiry(cohort, lp)
    s0 = cohort.start_months or 0.0  # a lease not started yet: vacant until s0 (2026-11-23)
    rent0 = cohort.annual_rent / cohort.area if cohort.area > 0 else 0.0
    if cohort.start_months is not None and rent0 <= 0:
        # no rent printed for the signed lease: market rent at its start (index of the year it starts)
        rent0 = lp.market_rent * index_for_year(g_mkt, grid.year(per(s0, grid)))
    g0 = Generation(
        g=0,
        area=cohort.area,
        start=s0,
        expiry=x0,
        prev_expiry=0.0,
        start_rent=rent0,
        p=p_c,
        downtime=0.0,
        term=None,
        free=cohort.free_rent_remaining,
        ti_psf=0.0,
        lc_factor=0.0,
        booked_period=None,
    )
    return [g0, *chain(area=cohort.area, x0=x0, first=blend(lp, p_c), lp=lp, grid=grid, g_mkt=g_mkt, g_lc=g_lc)]


def lease_up_generations(area: float, lp: LeasingParams, grid: Grid, g_mkt: Rates, g_lc: Rates) -> list[Generation]:
    """Generations of the vacant lease-up area: first uses p = 0, downtime = lease-up months / 2."""
    if area <= 0:
        return []
    first = blend(lp, 0.0, downtime=lp.vacant_lease_up_months / 2.0)
    return chain(area=area, x0=0.0, first=first, lp=lp, grid=grid, g_mkt=g_mkt, g_lc=g_lc)


__all__ = [
    "Blend",
    "DEFAULT_MTM_TERM",
    "Generation",
    "INF",
    "LeasingParams",
    "avg_escalation",
    "blend",
    "chain",
    "cohort_generations",
    "initial_expiry",
    "lease_up_generations",
    "leasing_params",
    "split_vacant",
]
