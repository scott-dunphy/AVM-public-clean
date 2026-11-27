"""WP1 test helpers: small EngineInput builders, the stub module, golden loaders.

Kept in conftest (pytest runs with ``--import-mode=importlib``); helpers are
exposed as fixtures returning callables.
"""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import pytest
import yaml

from avm.contracts import (
    Assumptions,
    BasePeriod,
    Cohort,
    EngineInput,
    GrowthSchedule,
    IncomeLine,
    LineCode,
    OpexLine,
    PropertyFacts,
    Provenance,
    RecoveryCalibration,
    Settings,
    Sourced,
    UnitTypeAssumptions,
    DEFAULT_WEIGHTS,
    PropertyType,
)

GOLDEN = Path(__file__).resolve().parent.parent / "golden"
ENGINE_GOLDEN = Path(__file__).resolve().parent / "golden"
LIB = Provenance(source_type="library")


def S(v: float, unit: str = "rate", prov: Provenance = LIB) -> Sourced[float]:
    return Sourced[float](value=float(v), unit=unit, prov=prov)


def sched(*rates: float) -> GrowthSchedule:
    return GrowthSchedule(rates=tuple(S(r) for r in rates))


def uta(unit_type: str = "office", **kw: float) -> UnitTypeAssumptions:
    base = dict(
        market_rent=30.0,
        renewal_probability=0.6,
        downtime_months=10.0,
        term_new_months=60.0,
        term_renewal_months=60.0,
        ti_new=50.0,
        ti_renewal=20.0,
        lc_new=0.06,
        lc_renewal=0.03,
        free_rent_new_months=4.0,
        free_rent_renewal_months=2.0,
        renewal_rent_adjustment=0.0,
        in_place_escalation_pct=0.02,
        lease_escalation_pct=0.025,
        vacant_lease_up_months=12.0,
        mtm_term_months=6.0,
    )
    base.update(kw)
    return UnitTypeAssumptions(unit_type=unit_type, **{k: S(v) for k, v in base.items()})


def assumptions(unit_types: dict[str, UnitTypeAssumptions] | None = None, **kw) -> Assumptions:
    base = dict(
        discount_rate=S(0.08),
        going_in_cap_rate=S(0.065),
        exit_cap_rate=S(0.07),
        selling_cost_pct=S(0.02),
        general_vacancy_pct=S(0.05),
        credit_loss_pct=S(0.01),
        stabilized_occupancy=S(1.0),
        mgmt_fee_pct=S(0.03),
        reserve_rate=S(0.25),
        market_rent_growth=sched(0.03),
        opex_growth=sched(0.03),
        tax_growth=sched(0.02),
    )
    base.update(kw)
    return Assumptions(unit_types=unit_types if unit_types is not None else {"office": uta()}, **base)


def cohort(cid: str, area: float, rent: float, x: float | None, bucket=None, unit_type: str = "office", **kw) -> Cohort:
    if bucket is None:
        bucket = "VACANT" if x is None else max(1, int(-(-x // 12)))
    return Cohort(cohort_id=cid, unit_type=unit_type, bucket=bucket, area=area, annual_rent=rent, months_to_expiry=x, **kw)


def opex_line(code: str, amount: float, *, recoverable: bool = False, growth_key: str = "opex", **kw) -> OpexLine:
    return OpexLine(
        code=LineCode(code),
        label=code,
        base_amount=amount,
        statement_amount=kw.pop("statement_amount", amount),
        recoverable=recoverable,
        growth_key=growth_key,
        **kw,
    )


def make_input(
    *,
    cohorts: tuple[Cohort, ...] = (),
    nra: float = 10_000.0,
    a: Assumptions | None = None,
    opex_lines: tuple[OpexLine, ...] = (),
    other_income_lines: tuple[IncomeLine, ...] = (),
    structure: str = "gross",
    efficiency: float = 0.0,
    eff_market: float | None = None,
    base_occupancy: float = 1.0,
    settings: Settings | None = None,
    property_type: str = "office",
    **kw,
) -> EngineInput:
    if not cohorts:
        cohorts = (cohort("office|3", nra, 25.0 * nra, 30.0),)
    return EngineInput(
        loan_id="t1",
        as_of=date(2026, 9, 30),
        analysis_start=date(2026, 10, 1),
        property=PropertyFacts(property_name="test", property_type=property_type, nra_sf=nra),
        settings=settings or Settings(),
        cohorts=cohorts,
        assumptions=a or assumptions(),
        opex_lines=opex_lines,
        other_income_lines=other_income_lines,
        base_period=BasePeriod(
            start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=base_occupancy, noi=100_000.0, source="trailing_12"
        ),
        recovery=RecoveryCalibration(structure=structure, efficiency=efficiency, eff_market=eff_market, source="admin_default"),
        weights=dict(DEFAULT_WEIGHTS[PropertyType(property_type)]),
        **kw,
    )


@pytest.fixture
def h():
    """Namespace of builder helpers."""

    class _H:
        pass

    ns = _H()
    for name, fn in dict(S=S, sched=sched, uta=uta, assumptions=assumptions, cohort=cohort, opex_line=opex_line, make_input=make_input).items():
        setattr(ns, name, staticmethod(fn))
    return ns


@pytest.fixture
def stub_deps():
    """Deterministic deps: leased stub module, no index/bridge, stub reconciliation."""
    from avm.engine.run import no_deps
    from avm.engine.stubs import LeasedStubModule

    return no_deps(LeasedStubModule())


@pytest.fixture(scope="session")
def office_input() -> EngineInput:
    return EngineInput.model_validate_json((GOLDEN / "office_001" / "engine_input.json").read_text())


# ---------------------------------------------------------------- golden folders -> minimal B.8 inputs


def read_csv(p: Path) -> list[dict[str, str]]:
    with p.open(newline="") as f:
        return list(csv.DictReader(f))


def library(property_type: str) -> dict[str, float]:
    """Type-level base values (blank unit_type) for one property type of the shared library."""
    out: dict[str, float] = {}
    for r in read_csv(GOLDEN / "_shared" / "assumptions.csv"):
        if r["property_type"] == property_type and not r["unit_type"] and r["base"]:
            out.setdefault(r["field"], float(r["base"]))
    return out


NON_OTHER_REVENUE = {"base_rent", "expense_reimbursement", "power_reimbursement"}


def golden_in_place_input(loan: str, hand: dict) -> EngineInput:
    """EngineInput carrying exactly what B.8 reads, built from a golden folder's files."""
    d = GOLDEN / loan
    py = yaml.safe_load((d / "property.yaml").read_text())
    ptype = py["property_type"]
    lib = library(ptype)
    ops = [r for r in read_csv(d / "operations.csv") if r["period_start"] == "2025-10-01"]
    amt = {r["line_code"]: float(r["amount"]) for r in ops}
    occ_hist = float(ops[0]["occupancy_pct"])
    fee = lib["mgmt_fee_pct"]
    lines = []
    for r in ops:
        if r["section"] != "opex":
            continue
        is_fee = r["line_code"] == "management_fee"
        lines.append(
            OpexLine(
                code=LineCode(r["line_code"]),
                label=r["line_label"],
                base_amount=float(r["amount"]),
                statement_amount=float(r["amount"]),
                recoverable=r["recoverable"] == "true",
                pct_of_egi=fee if is_fee else None,
            )
        )
    inc = tuple(
        IncomeLine(code=r["line_code"], label=r["line_label"], base_amount=float(r["amount"]), statement_amount=float(r["amount"]))
        for r in ops
        if r["section"] == "revenue" and r["line_code"] not in NON_OTHER_REVENUE
    )
    rec = hand["recovery"]
    structure = rec["structure"]
    rec_pool = sum(float(r["amount"]) for r in ops if r["section"] == "opex" and r["recoverable"] == "true")
    recovery = RecoveryCalibration(
        structure=structure,
        efficiency=rec.get("efficiency", 0.0),
        source="operating_statement",
        reimb_hist=amt.get("expense_reimbursement"),
        rec_opex_hist=rec_pool,
        occ_hist=occ_hist,
        power_pass_through=bool(rec.get("power_pass_through", False)),
        eff_power=rec.get("eff_power"),
        power_markup=rec.get("power_markup"),
        eff_util=rec.get("eff_util"),
    )
    cohorts = tuple(
        Cohort(
            cohort_id=c["cohort_id"],
            unit_type=c["unit_type"],
            bucket=c["bucket"],
            quantity_unit=c.get("quantity_unit", "sf"),
            area=c["area"],
            annual_rent=c["annual_rent"],
            months_to_expiry=c["months_to_expiry"],
        )
        for c in hand.get("cohorts", [])
    )
    a = Assumptions(
        discount_rate=S(lib.get("discount_rate", 0.08)),
        going_in_cap_rate=S(lib["going_in_cap_rate"]),
        exit_cap_rate=S(lib.get("exit_cap_rate", 0.07)),
        selling_cost_pct=S(lib.get("selling_cost_pct", 0.02)),
        general_vacancy_pct=S(lib.get("general_vacancy_pct", 0.05)),
        credit_loss_pct=S(lib["credit_loss_pct"]),
        stabilized_occupancy=S(lib["stabilized_occupancy"]),
        mgmt_fee_pct=S(fee),
        reserve_rate=S(lib.get("reserve_rate", 0.0)),
        market_rent_growth=sched(lib.get("market_rent_growth", 0.03)),
        opex_growth=sched(lib.get("opex_growth", 0.03)),
        tax_growth=sched(lib.get("tax_growth", 0.03)),
        # leasing parameters do not enter B.8 or the vacant split; generic values let the kernel run
        unit_types={c.unit_type: uta(c.unit_type) for c in cohorts},
    )
    caps = tuple()
    return EngineInput(
        loan_id=loan,
        as_of=date(2026, 9, 30),
        analysis_start=date(2026, 10, 1),
        property=PropertyFacts(
            property_name=py["property_name"],
            property_type=ptype,
            nra_sf=py["nra_sf"],
            unit_count=py.get("unit_count"),
            critical_kw=py.get("critical_kw"),
            anchor_owned_sf=py.get("anchor_owned_sf") or 0.0,
        ),
        cohorts=cohorts,
        assumptions=a,
        opex_lines=tuple(lines),
        other_income_lines=inc,
        base_period=BasePeriod(
            start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=occ_hist, noi=amt["noi"], source="trailing_12"
        ),
        recovery=recovery,
        capital_items=caps,
        weights=dict(DEFAULT_WEIGHTS[PropertyType(ptype)]),
    )


@pytest.fixture
def golden_in_place():
    return golden_in_place_input
