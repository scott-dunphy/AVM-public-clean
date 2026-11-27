"""Factories for WP2 tests: minimal ``EngineInput``s, a recorded fake of the WP1
leased builder, and ``EngineResult`` shells for ``type_checks``."""

from __future__ import annotations

import math
from datetime import date

import pytest

from avm.contracts import (
    DEFAULT_WEIGHTS,
    Assumptions,
    BasePeriod,
    BasePeriodSource,
    CohortBucket,
    EngineInput,
    EngineResult,
    Grid,
    GrowthSchedule,
    LoanStatus,
    PropertyFacts,
    PropertyType,
    RecoveryCalibration,
    RecoverySource,
    RecoveryStructure,
    RevenueSchedule,
    RunMeta,
    Schedule,
    SchedulePeriod,
    Sourced,
    UnitTypeAssumptions,
    default_prov,
)
from avm.engine.grid import build_grid, overlap
from avm.engine.types import base

AS_OF = date(2026, 9, 30)
START = date(2026, 10, 1)


def sv(x: float, unit: str = "rate") -> Sourced[float]:
    return Sourced[float](value=float(x), unit=unit, prov=default_prov("test"))


def sched(*rates: float) -> GrowthSchedule:
    return GrowthSchedule(rates=tuple(sv(r) for r in rates))


def uta(u: str, **vals: float) -> UnitTypeAssumptions:
    return UnitTypeAssumptions(unit_type=u, **{k: sv(v) for k, v in vals.items()})


def assumptions(*, unit_types: dict | None = None, growth: float = 0.03, **scalars) -> Assumptions:
    data = dict(
        discount_rate=sv(0.08), going_in_cap_rate=sv(0.065), exit_cap_rate=sv(0.07), selling_cost_pct=sv(0.02),
        general_vacancy_pct=sv(0.05), credit_loss_pct=sv(0.01), stabilized_occupancy=sv(0.90),
        mgmt_fee_pct=sv(0.03), reserve_rate=sv(0.25), market_rent_growth=sched(growth),
        opex_growth=sched(growth), tax_growth=sched(0.02),
    )  # fmt: skip
    extra = scalars.pop("extra", {})
    for k, v in scalars.items():
        if v is None:
            continue
        data[k] = v if isinstance(v, (GrowthSchedule, Sourced)) else sv(v)
    data["extra"] = {k: sv(v) for k, v in extra.items()}
    data["unit_types"] = unit_types or {}
    return Assumptions(**data)


def make_input(ptype: PropertyType, *, nra: float = 100_000.0, prop: dict | None = None,
               assumptions_: Assumptions | None = None, recovery: dict | None = None,
               base_occ: float = 0.9, **fields) -> EngineInput:  # fmt: skip
    p = PropertyFacts(property_name="Test", property_type=ptype, nra_sf=nra, **(prop or {}))
    struct = RecoveryStructure.OTHER_INCOME if ptype in (PropertyType.MULTIFAMILY, PropertyType.SELF_STORAGE,
                                                          PropertyType.SENIORS) else RecoveryStructure.NET  # fmt: skip
    rec = RecoveryCalibration(**({"structure": struct, "efficiency": 0.9, "source": RecoverySource.ADMIN_DEFAULT}
                                 | (recovery or {})))  # fmt: skip
    return EngineInput(
        loan_id="t_001", as_of=AS_OF, analysis_start=START, property=p,
        assumptions=assumptions_ or assumptions(), recovery=rec,
        base_period=BasePeriod(start=date(2025, 10, 1), end=AS_OF, occupancy=base_occ,
                               source=BasePeriodSource.TRAILING_12),
        weights=dict(DEFAULT_WEIGHTS[ptype]), **fields,
    )  # fmt: skip


def annual_grid(hold: int = 10) -> Grid:
    return build_grid("annual", START, hold)


class FakeLeasedBuilder:
    """Recorded fake of ``revenue_leased.build`` (WP1): in-place leases only, no rollover.

    ``base_rent_t = sum R_c/12 * overlap(0, x_c, t)``; vacant space at market
    (``unit_types[u].market_rent``) is turnover vacancy; occupancy is area- and
    time-weighted over ``inp.property.nra_sf``.  Every call is recorded.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[EngineInput, tuple[str, ...]]] = []

    def __call__(self, inp: EngineInput, grid: Grid, unit_types: tuple[str, ...]) -> RevenueSchedule:
        self.calls.append((inp, unit_types))
        k, m, nra = grid.k, grid.m, inp.property.nra_sf
        base, tv, occ = [0.0] * k, [0.0] * k, [0.0] * k
        for c in inp.cohorts:
            for t in range(1, k + 1):
                if c.bucket == CohortBucket.VACANT.value:
                    mr = inp.assumptions.unit_types[c.unit_type].market_rent.value
                    tv[t - 1] += c.area * mr / 12 * m
                    continue
                x0 = math.inf if c.bucket == CohortBucket.BEYOND.value else c.months_to_expiry
                months = overlap(0, x0, t, m)
                base[t - 1] += c.annual_rent / 12 * months
                occ[t - 1] += c.area * months / (m * nra)
        z = (0.0,) * k
        return RevenueSchedule(base_rent=tuple(base), free_rent=z, turnover_vacancy=tuple(tv), ti=z, lc=z,
                               occupancy=tuple(occ), occ_in_place=tuple(occ), occ_rolled=z, quantity=nra)  # fmt: skip


@pytest.fixture
def fake_builder():
    fake = FakeLeasedBuilder()
    prev = base.set_leased_builder(fake)
    yield fake
    base.set_leased_builder(prev)


def make_result(inp: EngineInput, lines: dict[str, tuple[float, ...]] | None = None, grid: Grid | None = None,
                **blocks) -> EngineResult:  # fmt: skip
    grid = grid or annual_grid()
    periods = tuple(SchedulePeriod(t=p.t, start=p.start, end=p.end, year=p.year) for p in grid.periods)
    schedule = Schedule(periods=periods, lines=lines) if lines is not None else None
    meta = RunMeta(loan_id=inp.loan_id, as_of=inp.as_of, engine_version="test", input_hash=inp.input_hash,
                   status=LoanStatus.OK)  # fmt: skip
    return EngineResult(meta=meta, inputs=inp, schedule=schedule, **blocks)
