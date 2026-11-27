"""Data center module (B.14, B.2 quantity note, B.5 power pass-through): SF basis by default, kW when priced per kW.

2026-11-21 (user: "Data center should be flexible to read kilowatt or square footage. The default ... should be
square footage because rarely do we see data centers priced in kilowatt").

* **SF (default):** every unit type (``wholesale``, ``colo``, ``powered_shell``) is one SF quantity group through
  the standard leased kernel: ``A_c`` = rent-roll ``area_sf``, ``NRA = nra_sf``, market rents and TI in $/SF,
  reserves in $/SF/yr.
* **kW:** a roll priced per kW (``avm.ingest.rent_roll.quantity_basis``: the property states ``critical_kw``, every
  suite has ``capacity_kw``, every leased suite's rent basis is ``kw_month``) gives kW cohorts: ``A_c`` =
  ``capacity_kw``, ``NRA = critical_kw``, market rent $/kW/yr, TI $/kW, reserves $/kW/yr.

One basis per property: SF and kW cohorts together, or a rate whose unit is of the other basis, is an input error
(no density is assumed to convert one into the other).  The assumption library picks the rows of the property's
basis.  A contract rent quoted ``kw_month`` is normalised to annual dollars with the suite's ``capacity_kw`` (C.2).

Power (B.5), when ``recovery.power_pass_through`` and a ``power`` opex line exist:
```
Q_leased_t    = occupancy_t * NRA          (SF or kW, the property's basis)
Q_leased_base = in-place leased quantity (cohorts not VACANT), else NRA when nothing is leased
power_scale_t = Q_leased_t / Q_leased_base
PowerCost_t    = power_base * Delta * G(power line growth_key, t) * power_scale_t
PowerReimb_t   = PowerCost_t * eff_power * (1 + power_markup)      eff_power default 1, markup 0
```
``power_base`` is the power line's ``base_amount`` (year-1 level).  The engine
scales its projection of the power opex line by the same ``power_scale``
(``RevenueSchedule.power_scale``).  Power is excluded from the recoverable
pool.  In-place (B.8) power reimbursement = ``eff_power * (1 + markup) * power
statement_amount``, reported as its own component ``power_reimbursement``.
"""

from __future__ import annotations

from avm.contracts import (
    EngineInput,
    Grid,
    GrowthKey,
    InPlaceRevenue,
    LineCode,
    OpexLine,
    PropertyType,
    QuantityUnit,
    RecoveryStructure,
    RevenueSchedule,
)
from avm.engine.types.base import (
    COMMON_FIELDS,
    LEASING_FIELDS,
    LeasedModule,
    growth_path,
    occupied_cohorts,
    with_updates,
)

UNIT_TYPES = ("wholesale", "colo", "powered_shell")
KW_RATE_UNITS = ("usd_kw", "usd_kw_year", "usd_kw_month")
SF_RATE_UNITS = ("usd_psf", "usd_psf_year", "usd_psf_month")
PER_QTY_UNIT_TYPE_FIELDS = ("market_rent", "ti_new", "ti_renewal")


class DataCenterModule(LeasedModule):
    """Data center (NPI ``Other`` / ``Other: Data Center``), SF basis by default, kW when priced per kW."""

    key = PropertyType.DATA_CENTER
    quantity_unit = "sf"
    recovery_structure_default = RecoveryStructure.NET  # plus power pass-through (RecoveryCalibration)
    ncreif_type = "Other"
    ncreif_subtype = "Other: Data Center"
    unit_types = UNIT_TYPES
    unit_type_parents = {"colo": "wholesale"}
    fallback_unit_type = "wholesale"
    required_fields = COMMON_FIELDS + LEASING_FIELDS
    placeholder_defaults = {
        "renewal_probability": 0.80, "downtime_months": 6, "term_new_months": 84, "term_renewal_months": 60,
        "ti_new": 150 / 30, "lc_new": 0.04, "lc_renewal": 0.02, "in_place_escalation_pct": 0.025,
        "reserve_rate": 40 / 30, "stabilized_occupancy": 0.92, "eff_power": 1.0, "power_markup": 0.0,
    }  # fmt: skip  ($/SF: exact conversions of the former $150/kW TI and $40/kW reserve at 30 SF/kW)

    # ---- quantity basis (one per property)

    @staticmethod
    def basis(inp: EngineInput) -> str:
        """``"kw"`` when the cohorts are in kW, else ``"sf"``."""
        return "kw" if any(c.quantity_unit == QuantityUnit.KW for c in inp.cohorts) else "sf"

    def leased_quantity(self, inp: EngineInput) -> float:
        if self.basis(inp) == "kw":
            if not inp.property.critical_kw:
                raise ValueError("data center priced per kW needs property.critical_kw (the NRA in kW)")
            return float(inp.property.critical_kw)
        return inp.property.nra_sf

    def check_basis(self, inp: EngineInput) -> None:
        """Raise on mixed SF / kW cohorts, or a rate in the other basis's unit: no density converts one to the other."""
        units = {QuantityUnit(c.quantity_unit) for c in inp.cohorts}
        if QuantityUnit.KW in units and units - {QuantityUnit.KW}:
            raise ValueError("data center cohorts mix kW and SF: one basis per property (no density is assumed)")
        kw = self.basis(inp) == "kw"
        other = SF_RATE_UNITS if kw else KW_RATE_UNITS
        bad = []
        a = inp.assumptions
        if a.reserve_rate is not None and a.reserve_rate.unit in other:
            bad.append(f"reserve_rate ({a.reserve_rate.unit})")
        for u, uta in a.unit_types.items():
            for f in PER_QTY_UNIT_TYPE_FIELDS:
                q = getattr(uta, f, None)
                if q is not None and q.unit in other:
                    bad.append(f"{u}.{f} ({q.unit})")
        if bad:
            raise ValueError(f"data center runs on the {'kW' if kw else 'SF'} basis; rates per "
                             f"{'SF' if kw else 'kW'} are not accepted: {', '.join(bad)}")

    check_sf_basis = check_basis  # earlier name

    # ---- power

    @staticmethod
    def power_line(inp: EngineInput) -> OpexLine | None:
        return next((l for l in inp.opex_lines if l.code == LineCode.POWER), None)

    def power_active(self, inp: EngineInput) -> bool:
        return inp.recovery.power_pass_through and self.power_line(inp) is not None

    @staticmethod
    def power_factor(inp: EngineInput) -> float:
        """``eff_power * (1 + power_markup)``."""
        eff = 1.0 if inp.recovery.eff_power is None else inp.recovery.eff_power
        markup = 0.0 if inp.recovery.power_markup is None else inp.recovery.power_markup
        return eff * (1.0 + markup)

    def sf_leased_base(self, inp: EngineInput) -> float:
        """In-place leased quantity (SF or kW), else the NRA when nothing is leased in the base period."""
        leased = sum(c.area for c in occupied_cohorts(inp.cohorts))
        return leased if leased > 0 else self.leased_quantity(inp)

    def power_scale(self, inp: EngineInput, occupancy: tuple[float, ...]) -> tuple[float, ...]:
        """``Q_leased_t / Q_leased_base`` with ``Q_leased_t = occupancy_t * NRA`` (SF or kW)."""
        nra, base = self.leased_quantity(inp), self.sf_leased_base(inp)
        return tuple(o * nra / base for o in occupancy)

    def power_cost(self, inp: EngineInput, grid: Grid, scale: tuple[float, ...]) -> tuple[float, ...]:
        """``PowerCost_t`` (B.5); the engine projects the power opex line with the same ``scale``."""
        line = self.power_line(inp)
        if line is None:
            return (0.0,) * grid.k
        g = growth_path(inp, line.growth_key or GrowthKey.UTILITIES, grid)
        return tuple(line.base_amount * grid.delta * g[i] * scale[i] for i in range(grid.k))

    def recoverable_opex_codes(self, inp: EngineInput) -> tuple[LineCode, ...]:
        codes = super().recoverable_opex_codes(inp)
        if inp.recovery.power_pass_through:
            codes = tuple(c for c in codes if c != LineCode.POWER)
        return codes

    # ---- revenue

    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule:
        self.check_basis(inp)
        rs = super().build_revenue(inp, grid)
        if not self.power_active(inp):
            return rs
        scale = self.power_scale(inp, rs.occupancy)
        f = self.power_factor(inp)
        reimb = tuple(c * f for c in self.power_cost(inp, grid, scale))
        return with_updates(rs, power_scale=scale, power_reimbursement=reimb)

    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue:
        base = super().in_place_revenue(inp)
        if not self.power_active(inp):
            return base
        line = self.power_line(inp)
        assert line is not None
        power = line.statement_amount * self.power_factor(inp)
        comps = {**base.components, "power_reimbursement": power}
        return base.model_copy(update={"components": comps, "power_reimbursement": power})


MODULE = DataCenterModule()
