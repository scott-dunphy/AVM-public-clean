"""Data center on the SF basis (user decision: revenue, occupancy, power cost and reserves per SF).

Every data-centre unit type (``wholesale``, ``colo``, ``powered_shell``) is one SF
quantity group: ``A_c`` = rent-roll ``area_sf``, ``NRA`` = ``property.nra_sf``.

```
occupancy_t     = leased SF_t / NRA SF
SF_leased_t     = occupancy_t * NRA SF
power_scale_t   = SF_leased_t / SF_leased_base           (SF_leased_base = in-place leased SF, else NRA SF)
PowerCost_t     = power_base * Delta * G(power growth key, t) * power_scale_t
PowerReimb_t    = PowerCost_t * eff_power * (1 + power_markup)
Reserves_t      = reserve_rate ($/SF/yr) * NRA SF * Delta * G(opex, t)
```

``critical_kw`` and rent-roll ``capacity_kw`` are informational (the leased-kW check);
``capacity_kw`` still normalises a contract rent quoted ``kw_month`` to annual dollars.

The golden is 30 SF/kW in every suite, so these tests move the SF and leave the kW
fixed (or the reverse) to tell the two bases apart.
"""

from __future__ import annotations

import pytest

from avm.contracts import EngineInput, GrowthKey, QuantityUnit
from avm.engine.grid import build_grid
from avm.engine.types.base import growth_path
from avm.validation import run_engine
from avm.engine.run import value_loan
from avm.engine.types import registry
from tests.integration.pipeline import build_input

DC = registry.get("data_center")


def _golden(tmp_path) -> EngineInput:
    return build_input(tmp_path, "datacenter_002")[0]


def _revalidate(inp: EngineInput, **upd) -> EngineInput:
    d = inp.model_dump()
    d.pop("input_hash", None)
    d.update(upd)
    return EngineInput.model_validate(d)


def test_module_quantity_unit_is_sf():
    assert DC.quantity_unit == "sf"


def test_ingest_builds_sf_cohorts_from_area_sf(tmp_path):
    inp = _golden(tmp_path)
    assert {c.quantity_unit for c in inp.cohorts} == {QuantityUnit.SF}
    areas = {c.cohort_id: c.area for c in inp.cohorts}
    assert areas == {"wholesale|5": 45_000.0, "colo|2": 30_000.0, "wholesale|VACANT": 45_000.0}
    # contract rent quoted per kW-month is still normalised to annual dollars with capacity_kw
    rents = {c.cohort_id: c.annual_rent for c in inp.cohorts}
    assert rents["wholesale|5"] == 150 * 12 * 1500 and rents["colo|2"] == 200 * 12 * 1000


def test_occupancy_power_and_reserves_follow_sf_not_kw(tmp_path):
    """NRA 150,000 SF with the same kW: SF occupancy is 75,000 / 150,000 = 0.5 (the kW basis would say 0.625)."""
    base = _golden(tmp_path)
    nra = 150_000.0
    inp = _revalidate(base, property={**base.property.model_dump(), "nra_sf": nra})
    res = value_loan(inp, sensitivities=False)
    ip, L = res.in_place, res.schedule.lines
    assert (ip.quantity, ip.occupancy) == (nra, pytest.approx(75_000.0 / nra))

    grid = build_grid(inp.settings, inp.analysis_start)
    power = DC.power_line(inp)
    g_pow = growth_path(inp, power.growth_key or GrowthKey.UTILITIES, grid)
    g_opex = growth_path(inp, GrowthKey.OPEX, grid)
    f = DC.power_factor(inp)
    for t in range(grid.k):
        scale = L["occupancy"][t] * nra / 75_000.0  # SF_leased_t / in-place leased SF
        assert L["opex.power"][t] == pytest.approx(power.base_amount * grid.delta * g_pow[t] * scale, rel=1e-12)
        assert L["power_reimbursement"][t] == pytest.approx(L["opex.power"][t] * f, rel=1e-12)
        assert L["reserves"][t] == pytest.approx(inp.assumptions.reserve_rate.value * nra * grid.delta * g_opex[t], rel=1e-12)


def test_revenue_is_per_sf_of_leased_area(tmp_path):
    """Lease-up of the vacant hall: area in SF, start rent = market rent $/SF/yr; base rent = area x rent."""
    inp = _golden(tmp_path)
    res = value_loan(inp, sensitivities=False)
    (g1,) = [g for g in res.rollover if g.cohort_id.startswith("wholesale|VACANT") and g.generation == 1]
    assert g1.area == pytest.approx(0.92 * 120_000 - 75_000)  # lease-up share of the 45,000 SF vacant hall, in SF
    mr = inp.assumptions.unit_types["wholesale"].market_rent
    assert (mr.unit, mr.value) == ("usd_psf_year", 60.0)
    assert 60.0 <= g1.start_rent <= 60.0 * 1.03 ** 2  # $/SF/yr at market, grown to lease-up start


@pytest.mark.parametrize("crit", [None, 4000.0 * 1.25, 1.0])
def test_critical_kw_is_informational(tmp_path, crit):
    base = _golden(tmp_path)
    v0 = value_loan(base, sensitivities=False)
    inp = _revalidate(base, property={**base.property.model_dump(), "critical_kw": crit})
    v1 = value_loan(inp, sensitivities=False)
    assert v1.reconciliation.value == pytest.approx(v0.reconciliation.value, rel=1e-12)
    assert v1.schedule.lines["noi"] == pytest.approx(v0.schedule.lines["noi"], rel=1e-12)


def test_leased_kw_check_reads_the_rent_roll(tmp_path):
    """critical_kw below the leased capacity_kw (2,500 kW) still warns (validation V-EN-12, from rent-roll capacity_kw)."""
    gold = _golden(tmp_path)  # the SF golden states no kW: give the leased suites 1,500 + 1,000 kW and the hall 4,000
    kw = {"D100": 1500.0, "D200": 1000.0, "D300": 1500.0}
    base = _revalidate(gold, property={**gold.property.model_dump(), "critical_kw": 4000.0},
                       rent_roll=[{**r.model_dump(), "capacity_kw": kw.get(r.suite_id)} for r in gold.rent_roll])
    inp = _revalidate(base, property={**base.property.model_dump(), "critical_kw": 2000.0})
    res = value_loan(inp, sensitivities=False)
    hits = [f for f in run_engine(res) if f.rule_code == "V-EN-12" and "kW" in f.message]
    assert [(f.observed, f.threshold) for f in hits] == [(2500.0, 2000.0)]
    ok = value_loan(base, sensitivities=False)
    assert not [f for f in run_engine(ok) if f.rule_code == "V-EN-12" and "kW" in f.message]


def test_kw_cohorts_with_sf_rates_are_rejected(tmp_path):
    """kW cohorts need per-kW rates: no density converts the SF rates (2026-11-21: kW is allowed, never mixed)."""
    base = _golden(tmp_path)
    cohorts = [{**c.model_dump(), "quantity_unit": "kw"} for c in base.cohorts]
    inp = _revalidate(base, cohorts=cohorts)
    with pytest.raises(ValueError, match="kW basis; rates per SF"):
        DC.build_revenue(inp, build_grid(inp.settings, inp.analysis_start))


def test_kw_basis_runs_on_critical_kw_with_kw_rates(tmp_path):
    """A data center priced per kW: kW cohorts, NRA = critical_kw, $/kW rates (2026-11-21)."""
    base = _golden(tmp_path)  # the golden is priced per SF: give it a critical kW (NRA / 30 SF per kW) for this test
    base = _revalidate(base, property={**base.property.model_dump(), "critical_kw": base.property.nra_sf / 30})
    cohorts = [{**c.model_dump(), "quantity_unit": "kw", "area": c.area / 30} for c in base.cohorts]
    asm = base.assumptions.model_dump()
    asm["reserve_rate"] = {**asm["reserve_rate"], "unit": "usd_kw", "value": asm["reserve_rate"]["value"] * 30}
    for uta in asm["unit_types"].values():
        for f, u in (("market_rent", "usd_kw_year"), ("ti_new", "usd_kw"), ("ti_renewal", "usd_kw")):
            if uta.get(f):
                uta[f] = {**uta[f], "unit": u, "value": uta[f]["value"] * 30}
    inp = _revalidate(base, cohorts=cohorts, assumptions=asm)
    assert DC.basis(inp) == "kw" and DC.leased_quantity(inp) == base.property.critical_kw
    rs = DC.build_revenue(inp, build_grid(inp.settings, inp.analysis_start))
    assert all(0 <= o <= 1.0 + 1e-9 for o in rs.occupancy)
    mixed = _revalidate(base, cohorts=cohorts[:1] + [c.model_dump() for c in base.cohorts[1:]], assumptions=asm)
    if len(base.cohorts) > 1:
        with pytest.raises(ValueError, match="mix kW and SF"):
            DC.build_revenue(mixed, build_grid(mixed.settings, mixed.analysis_start))


@pytest.mark.parametrize("field", ["reserve_rate", "market_rent", "ti_new"])
def test_per_kw_rate_is_rejected(tmp_path, field):
    base = _golden(tmp_path)
    asm = base.assumptions.model_dump()
    if field == "reserve_rate":
        asm["reserve_rate"] = {**asm["reserve_rate"], "unit": "usd_kw"}
    else:
        w = asm["unit_types"]["wholesale"]
        w[field] = {**w[field], "unit": "usd_kw_year" if field == "market_rent" else "usd_kw"}
    inp = _revalidate(base, assumptions=asm)
    with pytest.raises(ValueError, match="per kW"):
        DC.build_revenue(inp, build_grid(inp.settings, inp.analysis_start))


def test_library_picks_rates_of_the_property_basis():
    """SF (default) never takes a per-kW row; kW never takes a per-SF row (2026-11-21)."""
    from types import SimpleNamespace as NS

    from avm.ingest.rent_roll import quantity_basis
    from avm.reference.library import KW_RATE_UNITS, SF_RATE_UNITS

    assert {"usd_kw"} <= KW_RATE_UNITS and {"usd_psf"} <= SF_RATE_UNITS
    sf_row = NS(area_sf=1000.0, capacity_kw=100.0, rent_basis="kw_month", is_vacant=False)
    no_sf = NS(area_sf=0.0, capacity_kw=100.0, rent_basis="kw_month", is_vacant=False)
    assert quantity_basis([sf_row], 500.0, "data_center") == "sf"  # SF given: SF, even when priced per kW
    assert quantity_basis([no_sf], 500.0, "data_center") == "kw"
    assert quantity_basis([no_sf], None, "data_center") == "sf"  # no critical kW: no kW NRA
    assert quantity_basis([no_sf], 500.0, "office") == "sf"
