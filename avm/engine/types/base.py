"""Shared machinery for property-type modules (B.14).

* ``BaseModule``: class attributes of the ``PropertyTypeModule`` protocol plus
  integration hooks used by ``engine.run`` (WP1):

  - ``superseded_income_codes(inp)``: codes of ``EngineInput.other_income_lines``
    the engine must **not** project because the module models that income
    itself (storage ancillary, seniors care, multifamily RUBS).  In-place
    other income (B.8) still uses every input line's statement amount.
  - ``recoverable_opex_codes(inp)``: opex line codes in the recoverable pool
    (``RecOpex``); data centers drop power under pass-through (B.5).
  - ``placeholder_defaults``: B.14 admin placeholder values (information
    only; the assumption library owned by WP4 is the source of truth).

* ``LeasedModule``: delegates to ``revenue_leased.build(inp, grid, unit_types)``
  (WP1) after filling missing per-unit-type leasing parameters from a
  parent chain, then adds module-generated other-income lines.

* ``leased_builder()`` resolves the WP1 builder lazily; tests (and WP1 before
  integration) install a fake with ``set_leased_builder``.

Pure: stdlib + ``avm.contracts`` + ``avm.engine`` helpers only.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import ClassVar, Literal

from avm.contracts import (
    DEFAULT_WEIGHTS,
    Approach,
    Cohort,
    CohortBucket,
    EngineInput,
    EngineResult,
    Grid,
    GrowthKey,
    InPlaceRevenue,
    LeasedRevenueBuilder,
    LineCode,
    PropertyType,
    RecoveryStructure,
    RevenueSchedule,
    Severity,
    UnitTypeAssumptions,
    ValidationFlag,
)
from avm.engine.growth import growth_path as _growth_path

# ---------------------------------------------------------------- required-field sets (B.14)

COMMON_FIELDS: tuple[str, ...] = (
    "discount_rate",
    "going_in_cap_rate",
    "exit_cap_rate",
    "selling_cost_pct",
    "general_vacancy_pct",
    "credit_loss_pct",
    "stabilized_occupancy",
    "opex_growth",
    "tax_growth",
    "mgmt_fee_pct",
    "reserve_rate",
    "market_rent",
    "market_rent_growth",
)
"""Common to all types (B.14). ``exit_cap_rate`` may resolve as going-in + spread."""

LEASING_FIELDS: tuple[str, ...] = (
    "renewal_probability",
    "downtime_months",
    "term_new_months",
    "term_renewal_months",
    "ti_new",
    "ti_renewal",
    "lc_new",
    "lc_renewal",
    "free_rent_new_months",
    "free_rent_renewal_months",
    "in_place_escalation_pct",
    "lease_escalation_pct",
    "vacant_lease_up_months",
    "mtm_term_months",
)
"""Common leasing set for leased-kernel types (B.14 office row)."""

_UTA_FIELDS: tuple[str, ...] = tuple(f for f in UnitTypeAssumptions.model_fields if f != "unit_type")

# ---------------------------------------------------------------- WP1 leased builder indirection

_leased_builder_override: LeasedRevenueBuilder | None = None


def set_leased_builder(fn: LeasedRevenueBuilder | None) -> LeasedRevenueBuilder | None:
    """Install (or with ``None`` remove) a leased-revenue builder; returns the previous one."""
    global _leased_builder_override
    prev = _leased_builder_override
    _leased_builder_override = fn
    return prev


def leased_builder() -> LeasedRevenueBuilder:
    """The leased-space builder: the installed override, else ``engine.revenue_leased.build`` (WP1)."""
    if _leased_builder_override is not None:
        return _leased_builder_override
    from avm.engine import revenue_leased  # WP1; imported lazily so WP2 stands alone

    return revenue_leased.build


# ---------------------------------------------------------------- small helpers


def flag(inp: EngineInput, message: str, *, severity: Severity = Severity.WARN, code: str = "V-EN-12",
         field: str | None = None, observed: float | None = None, threshold: float | None = None) -> ValidationFlag:  # fmt: skip
    """Type-check flag (D.2 V-EN-12 by default)."""
    return ValidationFlag(rule_code=code, severity=severity, message=message, field=field, observed=observed,
                          threshold=threshold, loan_id=inp.loan_id)  # fmt: skip


def required_value(inp: EngineInput, name: str) -> float:
    """Value of a scalar ``Assumptions`` field; ``ValueError`` when unresolved (V-IN-33 upstream)."""
    sv = getattr(inp.assumptions, name)
    if sv is None:
        raise ValueError(f"{inp.property.property_type}: required assumption {name!r} not resolved")
    return float(sv.value)


def optional_value(inp: EngineInput, name: str, default: float) -> float:
    """Value of a scalar ``Assumptions`` field, or ``default`` when unresolved."""
    sv = getattr(inp.assumptions, name)
    return default if sv is None else float(sv.value)


def extra_value(inp: EngineInput, name: str) -> float | None:
    """Value of ``Assumptions.extra[name]`` or ``None``."""
    sv = inp.assumptions.extra.get(name)
    return None if sv is None else float(sv.value)


def growth_path(inp: EngineInput, key: GrowthKey | str, grid: Grid) -> tuple[float, ...]:
    """``G(schedule(key), t)`` for t = 1..K (``none`` gives 1.0)."""
    return _growth_path(inp.assumptions.growth(key), grid)


def year1_sum(res: EngineResult, line: str) -> float | None:
    """Sum of a schedule line over analysis year 1, or ``None`` when absent."""
    if res.schedule is None or line not in res.schedule.lines:
        return None
    vals = res.schedule.lines[line]
    return sum(v for p, v in zip(res.schedule.periods, vals, strict=True) if p.year == 1)


def with_updates(rs: RevenueSchedule, **updates: object) -> RevenueSchedule:
    """Validated copy of a ``RevenueSchedule`` with fields replaced."""
    data = rs.model_dump()
    data.update(updates)
    return RevenueSchedule.model_validate(data)


def occupied_cohorts(cohorts: Iterable[Cohort]) -> list[Cohort]:
    """Cohorts in place at as-of: not VACANT and not a lease that starts later (``start_months``)."""
    return [c for c in cohorts if c.bucket != CohortBucket.VACANT.value and c.start_months is None]


# ---------------------------------------------------------------- module bases


class BaseModule:
    """Protocol attributes and default hooks shared by every module."""

    key: ClassVar[PropertyType]
    kernel: ClassVar[Literal["leased", "unit"]]
    quantity_unit: ClassVar[Literal["sf", "unit", "kw"]]
    recovery_structure_default: ClassVar[RecoveryStructure]
    ncreif_type: ClassVar[str]
    ncreif_subtype: ClassVar[str | None] = None
    unit_types: ClassVar[tuple[str, ...]]
    required_fields: ClassVar[tuple[str, ...]]
    placeholder_defaults: ClassVar[Mapping[str, float]] = {}

    @property
    def base_weights(self) -> dict[Approach, float]:
        """B.14 base weights dcf/cap/index (same table as ``contracts.DEFAULT_WEIGHTS``)."""
        return dict(DEFAULT_WEIGHTS[self.key])

    def superseded_income_codes(self, inp: EngineInput) -> frozenset[str]:
        """Input other-income codes the engine must not project (module models them)."""
        return frozenset()

    def mark_superseded(self, inp: EngineInput, rs: RevenueSchedule) -> RevenueSchedule:
        """Copy ``superseded_income_codes(inp)`` onto the schedule (the field the engine reads, I1)."""
        codes = tuple(sorted(self.superseded_income_codes(inp)))
        if not codes or tuple(rs.superseded_income_codes) == codes:
            return rs
        return with_updates(rs, superseded_income_codes=codes)

    def recoverable_opex_codes(self, inp: EngineInput) -> tuple[LineCode, ...]:
        """Codes of opex lines in the recoverable pool ``RecOpex`` (B.4, B.5)."""
        return tuple(l.code for l in inp.opex_lines if l.recoverable and l.pct_of_egi is None)

    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]:
        """Type-specific engine checks (V-EN-12). Default: none."""
        return []

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.key.value}>"


class LeasedModule(BaseModule):
    """Leased-kernel module (B.2): office, industrial, retail, mall, data center, other."""

    kernel: ClassVar[Literal["leased", "unit"]] = "leased"
    quantity_unit: ClassVar[Literal["sf", "unit", "kw"]] = "sf"
    unit_type_parents: ClassVar[Mapping[str, str]] = {}
    """Fallback chain for missing per-unit-type leasing parameters (child -> parent)."""
    fallback_unit_type: ClassVar[str | None] = None
    """Last link of every chain; ``None`` = ``unit_types[0]``."""

    # ---- parameter filling

    def _chain(self, u: str) -> list[str]:
        seen = [u]
        while (p := self.unit_type_parents.get(seen[-1])) is not None and p not in seen:
            seen.append(p)
        last = self.fallback_unit_type or self.unit_types[0]
        if last not in seen and self._chain_may_end_at_default(u):
            seen.append(last)
        return seen

    def _chain_may_end_at_default(self, u: str) -> bool:
        return True

    def _unit_overrides(self, inp: EngineInput, u: str) -> dict[str, object]:
        """Type-specific per-unit-type values that win over the library row (retail anchors)."""
        return {}

    def fill_unit_type_assumptions(self, inp: EngineInput) -> EngineInput:
        """Copy of ``inp`` whose ``assumptions.unit_types`` covers every cohort unit type.

        Missing fields of unit type ``u`` are taken from the first unit type
        up its parent chain that has them.  Returns ``inp`` itself when
        nothing changes (input hash preserved).
        """
        table = dict(inp.assumptions.unit_types)
        needed = list(dict.fromkeys([c.unit_type for c in inp.cohorts] + list(table)))
        changed = False
        for u in needed:
            row = table.get(u) or UnitTypeAssumptions(unit_type=u)
            updates: dict[str, object] = {}
            for name in _UTA_FIELDS:
                if getattr(row, name) is not None:
                    continue
                for parent in self._chain(u)[1:]:
                    pover = self._unit_overrides(inp, parent)  # the parent's type-specific value wins, as for itself
                    if pover.get(name) is not None:
                        updates[name] = pover[name]
                        break
                    prow = inp.assumptions.unit_types.get(parent)
                    if prow is not None and getattr(prow, name) is not None:
                        updates[name] = getattr(prow, name)
                        break
            updates.update(self._unit_overrides(inp, u))
            if updates or u not in table:
                table[u] = row.model_copy(update=updates)
                changed = True
        if not changed:
            return inp
        return inp.model_copy(update={"assumptions": inp.assumptions.model_copy(update={"unit_types": table})})

    # ---- revenue

    def prepare(self, inp: EngineInput) -> EngineInput:
        """Input handed to the leased builder."""
        return self.fill_unit_type_assumptions(inp)

    def module_income_lines(self, inp: EngineInput, grid: Grid) -> dict[str, tuple[float, ...]]:
        """Other-income lines generated by the module (not in ``inp.other_income_lines``)."""
        return {}

    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule:
        """B.2 via ``revenue_leased.build`` plus module income lines."""
        rs = leased_builder()(self.prepare(inp), grid, self.unit_types)
        rs = self.mark_superseded(inp, rs)
        extra = self.module_income_lines(inp, grid)
        if not extra:
            return rs
        lines = dict(rs.other_income_lines)
        for code, vals in extra.items():
            lines[code] = tuple(a + b for a, b in zip(lines[code], vals, strict=True)) if code in lines else vals
        return with_updates(rs, other_income_lines=lines)

    def leased_quantity(self, inp: EngineInput) -> float:
        """NRA in the module's quantity unit."""
        return inp.property.nra_sf

    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue:
        """B.8 in-place revenue before recoveries: contract rent and base other income."""
        occ = occupied_cohorts(inp.cohorts)
        rent = sum(c.annual_rent for c in occ)
        q = self.leased_quantity(inp)
        occupied_q = sum(c.area for c in occ)
        other = sum(l.statement_amount for l in inp.other_income_lines)
        return InPlaceRevenue(
            rent=rent,
            other_income=other,
            occupied_quantity=occupied_q,
            quantity=q,
            occupancy=min(1.0, occupied_q / q),
            components={"contract_rent": rent, "other_income_base": other},
        )


def flat_line(amount_per_year: float, grid: Grid, growth: tuple[float, ...] | None = None) -> tuple[float, ...]:
    """``amount * Delta * G_t`` per period (``growth`` None = flat)."""
    g = growth or (1.0,) * grid.k
    return tuple(amount_per_year * grid.delta * g[t] for t in range(grid.k))


__all__ = [
    "BaseModule",
    "COMMON_FIELDS",
    "LEASING_FIELDS",
    "LeasedModule",
    "extra_value",
    "flag",
    "flat_line",
    "growth_path",
    "leased_builder",
    "occupied_cohorts",
    "optional_value",
    "required_value",
    "set_leased_builder",
    "with_updates",
    "year1_sum",
]
