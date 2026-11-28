"""Input rules D.1 (before the engine) plus the AI gates V-AI-02/03 (decision 5a)."""

from __future__ import annotations

import math
import statistics
from datetime import date, timedelta

from avm.contracts.enums import ROLL_MARKET_FIRST_TYPES
from avm.contracts.files import tenant_key
from avm.contracts import (
    MarketRentSource,
    MARKET_RENT_FROM_APPRAISAL,
    MARKET_RENT_FROM_IN_PLACE,
    Approach,
    Assumptions,
    NoiBasis,
    PropertyType,
    ResolvedAssumption,
    ReviewStatus,
    RecoverySource,
    RecoveryStructure,
    Severity,
    SourceType,
    add_months,
    month_end,
    months_between,
    quarter_of,
    quarter_add,
    quarters_between,
    to_catalog_unit,
)
from avm.validation.context import AiRequest, InputContext
from avm.validation.ops_checks import has_annual_actual, period_issues, statement_arithmetic
from avm.validation.registry import Hit, RuleParams, rule, setting_for

F, W, I = Severity.FAIL, Severity.WARN, Severity.INFO
INDEX_AND_BRIDGE = "index + bridge"  # D-table scope; ValidationFlag stores approach=index, drops_bridge=True (I1)

NOI_MARGIN_BANDS: dict[str, tuple[float, float]] = {
    "office": (0.40, 0.75), "multifamily": (0.40, 0.70), "self_storage": (0.50, 0.75), "seniors": (0.20, 0.45),
    "industrial": (0.60, 0.95), "retail": (0.50, 0.85), "mall": (0.50, 0.85), "data_center": (0.40, 0.75),
}  # fmt: skip
KEY_LIBRARY_FIELDS = ("discount_rate", "going_in_cap_rate", "exit_cap_rate", "market_rent")


def _from_std(ctx: InputContext, code: str) -> list[Hit]:
    return [Hit(f.message, f.severity, f.field, f.observed, f.threshold, f.source_file, f.locator,
                f.scope if f.drops_bridge else f.approach)
            for f in ctx.standardization_flags if f.rule_code == code]


def _loc(ctx: InputContext, i: int) -> str | None:
    return ctx.rent_roll_locators[i] if i < len(ctx.rent_roll_locators) else None


def _later(ctx: InputContext, r) -> bool:
    """A lease signed but not started at as-of: vacant today (2026-11-23, user: "it is vacant until the lease starts")."""
    return (ctx.as_of is not None and r.lease_start is not None and r.lease_start > ctx.as_of
            and (r.lease_exp is None or r.lease_start <= r.lease_exp))


def _occupied(ctx: InputContext):
    return [(i, r) for i, r in enumerate(ctx.rent_roll) if not r.is_vacant and not _later(ctx, r)]


def _occupied_area(ctx: InputContext) -> float:
    return sum(r.area_sf for _, r in _occupied(ctx))


def _age_months(d: date, as_of: date) -> float:
    """Months from ``d`` to ``as_of``; month-end to month-end counts whole months (2026-06-30 -> 2026-12-31 = 6)."""
    if d == month_end(d) and as_of == month_end(as_of):
        return months_between(d + timedelta(days=1), as_of + timedelta(days=1))
    return months_between(d, as_of)


# ---------------------------------------------------------------- files and mapping


@rule("V-IN-01", F, "input", "Required file missing: rent roll, or operations and OSAR both absent")
def v_in_01(ctx: InputContext, p: RuleParams) -> list[Hit]:
    out = []
    if ctx.has_rent_roll is False:
        out.append(Hit("rent roll missing", field="rent_roll"))
    if ctx.has_operations is False and not ctx.has_osar:
        out.append(Hit("operations statement and OSAR both absent (or OSAR extract unreviewed)", field="operations"))
    return out


@rule("V-IN-02", F, "input", "Required canonical column missing or unmapped after standardization")
def v_in_02(ctx, p):
    return _from_std(ctx, "V-IN-02")


@rule("V-IN-03", F, "input", "File not in the canonical layout (NEEDS_MAPPING): MetIQ must read it (prepare-loan)")
def v_in_03(ctx, p):
    return _from_std(ctx, "V-IN-03")


@rule("V-IN-04", F, "input", "property.yaml missing or property_type not registered")
def v_in_04(ctx: InputContext, p):
    if ctx.property_yaml_present is False:
        return [Hit("property.yaml missing", field="property_yaml")]
    py = ctx.property_yaml
    if py is not None and ctx.registered_types is not None and py.property_type.value not in ctx.registered_types:
        return [Hit(f"property_type {py.property_type.value!r} has no registered module", field="property_type")]
    return []


@rule("V-IN-05", W, "input", "quality_score absent (3 assumed) or cbsa_code not resolved from ZIP")
def v_in_05(ctx: InputContext, p):
    out = []
    py = ctx.property_yaml
    if py is None:
        return out
    if py.quality_score is None:
        out.append(Hit("quality_score absent: 3 assumed", field="quality_score"))
    if (ctx.cbsa_code or py.cbsa_code) is None:
        out.append(Hit(f"cbsa_code could not be resolved from ZIP {py.zip}", field="cbsa_code"))
    return out


# ---------------------------------------------------------------- rent roll


@rule("V-IN-06", F, "input", "Duplicate suite_id")
def v_in_06(ctx: InputContext, p):
    seen: dict[str, int] = {}
    out = []
    for i, r in enumerate(ctx.rent_roll):
        if r.suite_id in seen:
            out.append(Hit(f"duplicate suite_id {r.suite_id!r}", field="suite_id", locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
        seen.setdefault(r.suite_id, i)
    return out


@rule("V-IN-07", F, "input", "area_sf <= 0, non-numeric rent, unparseable date, rent_basis not in enum")
def v_in_07(ctx, p):
    return _from_std(ctx, "V-IN-07")


@rule("V-IN-08", F, "input", "Rent-roll total area vs nra_sf: > 10% fail, > 2% warn", threshold=0.10)
def v_in_08(ctx: InputContext, p):
    if not ctx.rent_roll or not ctx.nra:
        return []
    py = ctx.property_yaml
    if py is not None and py.property_type.value in ("multifamily", "self_storage", "seniors"):
        return []  # unit types are valued on units, not square feet (2026-11-20, user); a roll often prints no area

    total = sum(r.area_sf for r in ctx.rent_roll)
    d = abs(total - ctx.nra) / ctx.nra
    msg = f"rent-roll area {total:,.0f} vs nra_sf {ctx.nra:,.0f} ({d:.1%})"
    if ctx.nra_from_rent_roll:  # assemble.effective_nra took the roll's area (only within 10% of NRA)
        msg += "; the valuation uses the rent-roll area as NRA (occupancy, vacancy, per-SF figures)"
    if d > p.threshold:  # far apart: a misread roll is likelier than a truer building (2026-11-22, code review)
        return [Hit(msg, F, "area_sf", d, p.threshold, ctx.rent_roll_source)]
    if d > 0.02:
        return [Hit(msg, W, "area_sf", d, 0.02, ctx.rent_roll_source)]
    return []


@rule("V-IN-09", W, "input", "lease_start > lease_exp (MTM) or lease_start > as_of (signed-not-commenced)")
def v_in_09(ctx: InputContext, p):
    out = []
    for i, r in ((i, r) for i, r in enumerate(ctx.rent_roll) if not r.is_vacant):
        if r.lease_start and r.lease_exp and r.lease_start > r.lease_exp:
            out.append(Hit(f"suite {r.suite_id}: lease_start {r.lease_start} after lease_exp {r.lease_exp}: treated as MTM",
                           field="lease_start", locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
        elif r.lease_start and ctx.as_of and r.lease_start > ctx.as_of:
            rent = ("at its printed rent" if r.rent_psf else
                    "at market rent (the roll prints no rent for it)")
            out.append(Hit(f"suite {r.suite_id} ({r.tenant_name}): lease starts {r.lease_start}, after as_of (signed, not "
                           f"commenced): vacant until then, then leased {rent}; not in the in-place rent or occupancy",
                           field="lease_start", locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
    return out


def _tenant_key(r) -> str:
    return tenant_key(r.tenant_name)  # unnamed (TENANT placeholder) suites are never pooled


def _pooled_tenants(ctx: InputContext) -> set[str]:
    """Tenants with an occupied suite at zero or blank rent and another occupied suite with rent: the property manager
    put the tenant's whole rent on one suite (several floors or suites billed as one; 2026-11-23, user)."""
    paying, zero = set(), set()
    for _, r in _occupied(ctx):
        k = _tenant_key(r)
        if k:
            (paying if r.normalized_annual_rent() > 0 else zero).add(k)
    return paying & zero


@rule("V-IN-10", W, "input", "Rent outlier vs unit-type median [0.25x, 4x]; > 20% of area flagged -> fail", threshold=0.20)
def v_in_10(ctx: InputContext, p):
    # a tenant whose rent sits on one of its suites is measured over all its suites (its rent per SF across its space),
    # so the suite carrying the rent does not read as an outlier
    pooled = _pooled_tenants(ctx)
    items: list[tuple[int, str, str | None, float, float]] = []  # (row, label, unit type, rent, area)
    by_tenant: dict[tuple, list[tuple[int, object]]] = {}
    for i, r in _occupied(ctx):
        if _tenant_key(r) in pooled:  # pooled within one unit type only (as batch market rent; code review)
            by_tenant.setdefault((_tenant_key(r), r.unit_type), []).append((i, r))
        elif r.normalized_annual_rent() > 0:
            items.append((i, f"suite {r.suite_id}", r.unit_type, r.normalized_annual_rent(), r.area_sf))
    for rows in by_tenant.values():
        payer = next(((i, r) for i, r in rows if r.normalized_annual_rent() > 0), None)
        if payer is None:  # the tenant's zero-rent suites of a type it pays no rent on: no rent to measure
            continue
        items.append((payer[0], f"tenant {payer[1].tenant_name} (suites {', '.join(r.suite_id for _, r in rows)})",
                      payer[1].unit_type, sum(r.normalized_annual_rent() for _, r in rows),
                      sum(r.area_sf for _, r in rows)))
    items.sort()
    by_type: dict[str | None, list[float]] = {}
    for _, _, ut, rent, area in items:
        by_type.setdefault(ut, []).append(rent / area)
    out: list[Hit] = []
    flagged_area = 0.0
    for i, label, ut, rent, area in items:
        med = statistics.median(by_type[ut])
        psf = rent / area
        if med > 0 and not 0.25 * med <= psf <= 4.0 * med:
            flagged_area += area
            out.append(Hit(f"{label}: rent {psf:,.2f}/SF vs {ut} median {med:,.2f}", field="rent_psf",
                           observed=psf / med, locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
    occ_area = _occupied_area(ctx)
    if occ_area and flagged_area / occ_area > p.threshold:
        out.append(Hit(f"rent outliers cover {flagged_area / occ_area:.0%} of occupied area", F, "rent_psf", flagged_area / occ_area,
                       p.threshold, ctx.rent_roll_source))
    return out


@rule("V-IN-11", W, "input", "Occupied suites with zero or blank rent (a warning, never a stop)", threshold=0.10)
def v_in_11(ctx: InputContext, p):
    # 2026-11-23, user: "the property manager will put all the rent for a tenant in multiple floors or suites into a
    # single suite, so we shouldn't block that."  The suites are valued as leased at no rent until their leases end,
    # then roll to market like any other suite; the tenant's rent is on its other suite.
    occ = _occupied(ctx)
    area = _occupied_area(ctx)
    zero = [(i, r) for i, r in occ if not r.rent_psf]
    if not zero or not area:
        return []
    share = sum(r.area_sf for _, r in zero) / area
    pooled = _pooled_tenants(ctx)
    on_other = [r.suite_id for _, r in zero if _tenant_key(r) in pooled]
    alone = [r.suite_id for _, r in zero if _tenant_key(r) not in pooled]
    parts = []
    if on_other:
        parts.append(f"{', '.join(on_other)}: the tenant's rent is on its other suite")
    if alone:
        parts.append(f"{', '.join(alone)}: no rent for the tenant on any suite; check the rent roll")
    return [Hit(f"occupied suites with zero or blank rent, {share:.1%} of occupied area ({'; '.join(parts)})", W,
                "rent_psf", share, p.threshold, ctx.rent_roll_source)]


@rule("V-IN-12", W, "input", "Expired lease with tenant in place, or blank expiry: treated as MTM")
def v_in_12(ctx: InputContext, p):
    if ctx.kernel == "unit":
        return []
    out = []
    for i, r in _occupied(ctx):
        if r.lease_exp is None:
            # a start with no end is often a lease printed as a commencement date and a term (2026-11-24)
            why = (f" (lease_start {r.lease_start} is printed: if the rent roll gives a term and no end date, the "
                   "lease is being cut to the MTM term)") if r.lease_start else ""
            out.append(Hit(f"suite {r.suite_id}: blank lease_exp: treated as MTM{why}", field="lease_exp",
                           locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
        elif ctx.as_of and r.lease_exp < ctx.as_of:
            out.append(Hit(f"suite {r.suite_id}: lease expired {r.lease_exp} with tenant in place: treated as MTM", field="lease_exp",
                           locator=_loc(ctx, i), source_file=ctx.rent_roll_source))
    return out


@rule("V-IN-13", W, "input", "Rent roll older than 6 months before as_of (> 12 months: fail)", threshold=6.0)
def v_in_13(ctx: InputContext, p):
    if ctx.rent_roll_date is None or ctx.as_of is None:
        return []
    age = _age_months(ctx.rent_roll_date, ctx.as_of)
    msg = f"rent roll dated {ctx.rent_roll_date}: {age:.1f} months before as_of"
    if age > 12:
        return [Hit(msg, F, "rent_roll_date", age, 12.0, ctx.rent_roll_source)]
    if age > p.threshold:
        return [Hit(msg, W, "rent_roll_date", age, p.threshold, ctx.rent_roll_source)]
    return []


@rule("V-IN-14", I, "input", "In-place escalation from library default (no escalation data)")
def v_in_14(ctx: InputContext, p):
    if ctx.kernel == "unit":
        return []
    types: list[str] = []
    has: dict[str, bool] = {}
    for _, r in _occupied(ctx):
        ut = r.unit_type or ""
        if ut not in has:
            types.append(ut)
            has[ut] = False
        has[ut] = has[ut] or r.escalation_pct is not None
    return [Hit("In-place escalation from library default (no escalation data)",
                field=f"assumptions.unit_types.{ut}.in_place_escalation_pct") for ut in types if not has[ut]]


@rule("V-IN-15", W, "input", "Single tenant > 50% of occupied area and expiring inside the hold", threshold=0.50)
def v_in_15(ctx: InputContext, p):
    if ctx.kernel == "unit":  # unit rolls are aggregated by unit type ("VARIOUS"), not tenants
        return []
    occ = _occupied(ctx)
    area = _occupied_area(ctx)
    if not area or ctx.as_of is None:
        return []
    hold_end = add_months(ctx.as_of, 12 * ctx.hold_years)
    by_tenant: dict[str, list] = {}
    for _, r in occ:
        by_tenant.setdefault((r.tenant_name or "").strip().upper(), []).append(r)
    out = []
    for t, rs in by_tenant.items():
        share = sum(r.area_sf for r in rs) / area
        if share > p.threshold and any(r.lease_exp is None or r.lease_exp < hold_end for r in rs):
            out.append(Hit(f"tenant {rs[0].tenant_name} holds {share:.0%} of occupied area and expires inside the hold", field="tenant_name",
                           observed=share, source_file=ctx.rent_roll_source))
    return out


# ---------------------------------------------------------------- operations


@rule("V-IN-20", F, "input", "Operations arithmetic: > 1% fail, 0.1%-1% warn", threshold=0.01)
def v_in_20(ctx: InputContext, p):
    out = []
    for g in statement_arithmetic(ctx.operations):
        s, e, t = g.period
        finite = math.isfinite(g.rel)  # a reported 0 against non-zero components has no relative gap
        gap = f"{g.rel:.2%}" if finite else "reported 0, components not"
        msg = f"{t.value} {s}..{e}: {g.check} computed {g.computed:,.2f} vs reported {g.reported:,.2f} ({gap})"
        obs = g.rel if finite else None
        if g.rel > p.threshold:
            out.append(Hit(msg, F, g.check, obs, p.threshold, ctx.operations_source))
        elif g.rel > 0.001:
            out.append(Hit(msg, W, g.check, obs, 0.001, ctx.operations_source))
    return out


@rule("V-IN-21", F, "input", "Operations periods overlap or a quarter is missing in the T-12 window (fail only with no annual fallback)")
def v_in_21(ctx: InputContext, p):
    if not ctx.operations or ctx.as_of is None:
        return []
    issues = period_issues(ctx.operations, ctx.as_of)
    if not issues:
        return []
    sev = W if has_annual_actual(ctx.operations, ctx.as_of) else F
    tail = ": latest full annual period used" if sev is W else ": no annual period to fall back on"
    return [Hit("; ".join(issues) + tail, sev, "period_start", source_file=ctx.operations_source)]


@rule("V-IN-22", W, "input", "Base period from appraisal or older than 18 months", threshold=18.0)
def v_in_22(ctx: InputContext, p):
    bp = ctx.base_period
    if bp is None or ctx.as_of is None:
        return []
    if bp.source.value == "appraisal":
        return [Hit("base period from appraisal year-1 expenses grown at g_opex", field="base_period")]
    age = _age_months(bp.end, ctx.as_of)
    if age > p.threshold:
        return [Hit(f"base period ends {bp.end}: {age:.1f} months before as_of", field="base_period", observed=age)]
    return []


@rule("V-IN-23", W, "input", "Opex per SF / unit outside library low-high band x [0.5, 1.5]")
def v_in_23(ctx: InputContext, p):
    a = ctx.assumptions
    if a is None or not ctx.opex_lines or not ctx.quantity:
        return []
    band = next((r for r in a.resolved if r.field in ("opex_psf", "opex_per_unit") and r.low is not None and r.high is not None), None)
    if band is None:
        return []
    # ctx.quantity is units for a unit kernel with a unit count, else NRA SF: never compare $/SF to a per-unit band
    is_sf = ctx.nra is not None and ctx.quantity == ctx.nra
    if band.field == "opex_per_unit" and (ctx.kernel == "leased" or is_sf):
        return []
    if band.field == "opex_psf" and ctx.kernel == "unit" and not is_sf:
        return []
    per = sum(ln.statement_amount for ln in ctx.opex_lines if ln.pct_of_egi is None) / ctx.quantity
    lo, hi = 0.5 * band.low, 1.5 * band.high
    if not lo <= per <= hi:
        return [Hit(f"opex {per:,.2f} per {'SF' if band.field == 'opex_psf' else 'unit'} outside [{lo:,.2f}, {hi:,.2f}]", field=band.field,
                    observed=per)]
    return []


@rule("V-IN-24", W, "input", "Recovery efficiency from appraisal/admin default, or calibrated value out of range")
def v_in_24(ctx: InputContext, p):
    rc = ctx.recovery
    if rc is None:
        return []
    # B.5 source-chain warnings from ingest: skipped tiers, a negative ratio floored at 0, total-expense ratio caveats,
    # a stated net / base_year structure turned gross by a history without recoveries
    hits = _rec_hits(ctx, "V-IN-24")
    if rc.structure in (RecoveryStructure.OTHER_INCOME, RecoveryStructure.GROSS, RecoveryStructure.NONE):
        return hits
    if ctx.base_period is not None and _pool_statement(ctx) <= 0:  # assembled loan whose pool is empty: recoveries are 0
        no_lines = not any(ln.pct_of_egi is None for ln in ctx.opex_lines)
        hits.append(Hit(f"recoverable pool is 0 for a {rc.structure.value} structure: recoveries are 0 "
                        f"(efficiency {rc.efficiency:.3f} from {rc.source.value} has nothing to apply to)"
                        + ("; the base period has no fixed opex lines: opex is the management fee only" if no_lines else ""),
                        field="recovery.pool", observed=0.0))
    if rc.source in (RecoverySource.APPRAISAL, RecoverySource.ADMIN_DEFAULT):
        return hits + [Hit(f"recovery efficiency {rc.efficiency:.3f} from {rc.source.value}", field="recovery.efficiency",
                           observed=rc.efficiency)]
    if rc.source is RecoverySource.TOTAL_EXPENSE_RATIO:  # fallback tier: always flagged; the clamp top keeps its own message
        why = ("run setting: recoveries at the trailing-12 ratio" if rc.structure_basis == "t12_ratio"
               else "recoverable opex not broken out")
        hits.append(Hit(f"recovery efficiency {rc.efficiency:.3f} from total_expense_ratio: {why}; "
                        f"ratio = recoveries {rc.reimb_hist or 0:,.0f} / total expenses excl. fee {rc.rec_opex_hist or 0:,.0f}",
                        field="recovery.source", observed=rc.efficiency))
        if rc.efficiency > 1.05:
            hits.append(Hit(f"total-expense recovery efficiency {rc.efficiency:.3f} above 1.05 (clamped at 1.10)",
                            field="recovery.efficiency", observed=rc.efficiency))
        return hits
    if rc.stop_source == "appraisal" and rc.base_stop is not None:  # I1: history could not identify the stop
        return hits + [Hit(f"base-year stop {rc.base_stop:,.0f} from the appraisal (history could not identify it)",
                           field="recovery.base_stop", observed=rc.base_stop)]
    bands = p.config.recovery_calibration
    lo, hi = bands.eff_band_net if rc.structure is RecoveryStructure.NET else bands.eff_band_base_year
    if not lo <= rc.efficiency <= hi:
        hits.append(Hit(f"calibrated recovery efficiency {rc.efficiency:.3f} outside [{lo}, {hi}] for {rc.structure.value}",
                        field="recovery.efficiency", observed=rc.efficiency))
    return hits


def _pool_statement(ctx: InputContext) -> float:
    """Base-period recoverable pool as the engine builds it (``recoveries.is_recoverable``)."""
    ppt = ctx.recovery is not None and ctx.recovery.power_pass_through
    own = ctx.recovery.pass_through if ctx.recovery is not None else {}
    return sum(ln.statement_amount for ln in ctx.opex_lines
               if ln.recoverable and ln.pct_of_egi is None and not (ppt and ln.code.value == "power")
               and ln.code.value not in own)


def _rec_hits(ctx: InputContext, code: str) -> list[Hit]:
    out = []
    for c, sev, msg, obs, thr in ctx.recovery_warnings:
        if c == code:
            out.append(Hit(msg, None if sev == "warn" else Severity(sev), "recovery", obs, thr))
    return out


@rule("V-IN-42", W, "input", "Recovery calibration: effective expense stop drifted during the history (base years reset)")
def v_in_42(ctx: InputContext, p):
    return _rec_hits(ctx, "V-IN-42")


@rule("V-IN-43", W, "input", "Recovery calibration: probable expense cap, or a level shift that is cap-or-drift ambiguous")
def v_in_43(ctx: InputContext, p):
    return _rec_hits(ctx, "V-IN-43")


@rule("V-IN-45", W, "input", "Operating statement repaired at ingest: total_opex-only statement used as one lump-sum line; "
                            "management fee split out of a lump sum with no fee line; statement occupancy 0 treated as missing")
def v_in_45(ctx: InputContext, p):
    return _rec_hits(ctx, "V-IN-45")


@rule("V-IN-48", W, "input", "Printed rent schedule: applied, extended a lease, did not tie to the roll's rent, or is "
                            "ambiguous (default rent and escalation used)")
def v_in_48(ctx: InputContext, p):
    return _rec_hits(ctx, "V-IN-48")


MR_RATIO_LOW = 0.70
"""Default lower edge of the rent-roll market rent to in-place rent band (V-IN-50; plan 2.5). The ``validation`` config's
``threshold_low`` for V-IN-50 overrides it; the upper edge is the rule's threshold."""


@rule("V-IN-49", W, "input", "Market rent printed on the rent roll for a unit type was not used (zero, or outside the "
      "catalog's monthly bounds): the next source applies (unit kernels)")
def v_in_49(ctx: InputContext, p):
    return [Hit(msg, field="unit_mix", source_file=ctx.rent_roll_source) for msg in ctx.market_rent_warnings]


@rule("V-IN-50", W, "input", "Rent-roll market rent used for a unit type is outside the band to its in-place "
      "rent (default 0.70 to 1.50 times in-place; the figure is still used)", threshold=1.50)
def v_in_50(ctx: InputContext, p):
    low = setting_for("V-IN-50", p.config).threshold_low
    low = MR_RATIO_LOW if low is None else low
    out = []
    for u in ctx.unit_mix:
        if u.market_source is not MarketRentSource.RENT_ROLL_MARKET or u.in_place_monthly <= 0:
            continue
        ratio = u.market_monthly / u.in_place_monthly
        if not low <= ratio <= p.threshold:
            out.append(Hit(f"rent-roll market rent for {u.unit_type} ${u.market_monthly:,.0f} is {ratio:.2f} times its "
                           f"in-place rent ${u.in_place_monthly:,.0f} (band {low:.2f} to {p.threshold:.2f})",
                           field=f"unit_mix.{u.unit_type}", observed=ratio, threshold=p.threshold,
                           source_file=ctx.rent_roll_source))
    return out


@rule("V-IN-51", W, "input", "Appraisal market rent (toggle on): the appraisal average for the space type or property is "
      "used (no matched profile, or no unit-type match), or the appraisal figure is not used and the next source applies "
      "(no MLA read, no index series, unreviewed or too old appraisal); also named when the date of value is after the "
      "analysis start and the figure is used unadjusted")
def v_in_51(ctx: InputContext, p):
    return [Hit(f.message, field="market_rent_basis", source_file=f.source_file)
            for f in ctx.market_basis_warnings if f.code == "V-IN-51"]


@rule("V-IN-52", W, "input", "Rent growth series used for an appraisal market rent ends before the analysis start and is "
      "extended at the library's year-1 market rent growth (the figure is still used)")
def v_in_52(ctx: InputContext, p):
    return [Hit(f.message, field="market_rent_basis", source_file=f.source_file)
            for f in ctx.market_basis_warnings if f.code == "V-IN-52"]


@rule("V-IN-53", W, "input", "Growth factor on an appraisal market rent is outside the band, or the appraisal is older "
      "than the warning age (the figure is still used)")
def v_in_53(ctx: InputContext, p):
    return [Hit(f.message, field="market_rent_basis", source_file=f.source_file)
            for f in ctx.market_basis_warnings if f.code == "V-IN-53"]


# V-IN-55 to V-IN-58 are emitted by the batch (cli/batch.py) when the appraisal leasing toggles are on; these rules
# read flags carried on the context, so they also fire if a producer routes them there.


def _mla_hits(ctx: InputContext, code: str):
    return [Hit(f.message, field="appraisal_mla", source_file=f.source_file)
            for f in ctx.market_basis_warnings if f.code == code]


@rule("V-IN-55", W, "input", "Suite not matched to an appraisal MLA profile: the appraisal average for its space type is "
      "used (the library when the appraisal has none)")
def v_in_55(ctx: InputContext, p):
    return _mla_hits(ctx, "V-IN-55")


@rule("V-IN-56", W, "input", "Suites matched to an appraisal MLA profile by inference (not by a printed suite or tenant "
      "match), or one profile covering several suites")
def v_in_56(ctx: InputContext, p):
    return _mla_hits(ctx, "V-IN-56")


@rule("V-IN-57", W, "input", "Appraisal leasing terms recorded but not modelled (vacant TI and LC, free rent, option "
      "renewals, stepped terms) or an at-expiry outcome the engine does not model (option, reabsorb, none)")
def v_in_57(ctx: InputContext, p):
    return _mla_hits(ctx, "V-IN-57")


@rule("V-IN-58", W, "input", "Value by appraisal MLA profile (by_suite) and by appraisal average differ by more than "
      "the cross-check percentage (5% default, mla.mla_mode_crosscheck_warn_pct)")
def v_in_58(ctx: InputContext, p):
    return _mla_hits(ctx, "V-IN-58")


@rule("V-IN-59", W, "input", "Suite matched to an appraisal MLA profile whose market rent is not usable (a text rent left "
      "out, or none printed): the appraisal average for its space type is used (the library when the appraisal has none)")
def v_in_59(ctx: InputContext, p):
    return _mla_hits(ctx, "V-IN-59")


# ---------------------------------------------------------------- hotel (2026-11-27)
# The hotel section's checks are made where the hotel row is built (avm.ingest.hotel) and carried on the context; a
# missing required input also stops the assembly there (V-IN-60, the loan is not valued).


def _hotel_hits(ctx: InputContext, code: str, default: Severity) -> list[Hit]:
    return [Hit(f"hotel: {msg}", None if Severity(sev) is default else Severity(sev), "hotel", obs, thr)
            for c, sev, msg, obs, thr in ctx.hotel_warnings if c == code]


@rule("V-IN-60", F, "input", "Hotel: a required input is missing (the hotel section, a hotel period for the statement "
      "base period, keys, room-night occupancy or sold room nights, ADR, room revenue, the statement's rooms revenue "
      "line); the loan is not valued")
def v_in_60(ctx: InputContext, p):
    return _hotel_hits(ctx, "V-IN-60", F)


@rule("V-IN-61", F, "input", "Hotel: inputs disagree (square feet equal to the keys, unit count against keys, occupancy "
      "outside 0 to 1 or against sold room nights, ADR against room revenue per sold room night, rooms available "
      "against keys x days); warn: rent roll rows on file are not used")
def v_in_61(ctx: InputContext, p):
    return _hotel_hits(ctx, "V-IN-61", F)


@rule("V-IN-62", F, "input", "Hotel: room revenue does not reconcile within 2% (keys x days x occupancy x ADR against "
      "the hotel section's room revenue, and that against the statement's rooms revenue line)", threshold=0.02)
def v_in_62(ctx: InputContext, p):
    f = ctx.hotel_facts
    out = _hotel_hits(ctx, "V-IN-62", F)
    pairs = (("implied_room_revenue", "room_revenue", "keys x days x occupancy x ADR", "the hotel section's room revenue"),
             ("room_revenue", "statement_room_revenue", "the hotel section's room revenue",
              "the statement's rooms revenue (base_rent)"))
    for a, b, la, lb in pairs:
        if a not in f or b not in f:
            continue
        base = max(abs(f[a]), abs(f[b]))
        d = abs(f[a] - f[b]) / base if base else 0.0
        if d > p.threshold:
            out.append(Hit(f"hotel: {la} {f[a]:,.0f} against {lb} {f[b]:,.0f} ({d:.1%} apart, limit {p.threshold:.0%})",
                           field="hotel.room_revenue", observed=d))
    return out


@rule("V-IN-63", W, "input", "Hotel fees need review: the management fee is not the statement's own line and rate, or "
      "the franchise and incentive fees are not lines of their own (review flag: the loan is NEEDS_REVIEW)")
def v_in_63(ctx: InputContext, p):
    return _hotel_hits(ctx, "V-IN-63", W)


@rule("V-IN-64", W, "input", "Hotel FF&E reserve needs review: the hotel section gives none for the base period, so the "
      "library reserve rate per key is used; or the capitalised NOI is an OSAR's, not restated before the reserve "
      "(review flag)")
def v_in_64(ctx: InputContext, p):
    return _hotel_hits(ctx, "V-IN-64", W)


@rule("V-IN-65", W, "input", "Hotel valued on assumptions that are not a hotel's: the library has no hotel row for a "
      "rate the value rests on (the house-wide row is used), or occupancy is held at the historical room-night figure "
      "for want of a hotel stabilized occupancy (review flag)")
def v_in_65(ctx: InputContext, p):
    return _hotel_hits(ctx, "V-IN-65", W)


@rule("V-IN-54", W, "input", "Market-rent override for a unit type was ignored: unit-kernel market rent comes from the "
      "rent roll, the indexed appraisal or the library (no override layer, 2026-11-25; multifamily, self storage, seniors)")
def v_in_54(ctx: InputContext, p):
    """A unit-kernel ``unit_types.<u>.market_rent`` override is kept in the assumptions but never used, so it is flagged
    here rather than dropped silently (2026-11-25 review).  The value still ignores it; V-IN-37 is not run on it."""
    a = ctx.assumptions
    if a is None or ctx.property_yaml is None or ctx.property_yaml.property_type not in ROLL_MARKET_FIRST_TYPES:
        return []
    out = []
    for u, uta in a.unit_types.items():
        mr = uta.market_rent
        if mr is not None and mr.prov.source_type is SourceType.OVERRIDE:
            out.append(Hit(f"market-rent override for {u} ignored: unit-kernel market rent comes from the rent roll, the "
                           "indexed appraisal or the library", field=f"assumptions.unit_types.{u}.market_rent",
                           locator=mr.prov.locator))
    return out


@rule("V-IN-25", W, "input", "Rent-roll recovery_type disagrees with recovery_structure for > 30% of area", threshold=0.30)
def v_in_25(ctx: InputContext, p):
    if not ctx.recovery_structure:
        return []
    occ = [r for _, r in _occupied(ctx) if r.recovery_type is not None]
    area = _occupied_area(ctx)
    if not occ or not area:
        return []
    bad = sum(r.area_sf for r in occ if r.recovery_type.value != ctx.recovery_structure) / area
    if bad > p.threshold:
        return [Hit(f"{bad:.0%} of occupied area has recovery_type other than {ctx.recovery_structure}", field="recovery_type", observed=bad)]
    return []


@rule("V-IN-26", W, "input", "Statement vs rent-roll occupancy differ by > 5 points", threshold=0.05)
def v_in_26(ctx: InputContext, p):
    if ctx.statement_occupancy is None or ctx.rent_roll_occupancy is None:
        return []
    d = abs(ctx.statement_occupancy - ctx.rent_roll_occupancy)
    if d > p.threshold + 1e-12:
        return [Hit(f"statement occupancy {ctx.statement_occupancy:.1%} vs rent roll {ctx.rent_roll_occupancy:.1%}", field="occupancy_pct",
                    observed=d)]
    return []


@rule("V-IN-27", W, "input", "NOI margin outside the type band")
def v_in_27(ctx: InputContext, p):
    bp, py = ctx.base_period, ctx.property_yaml
    if bp is None or py is None or not bp.egi or bp.noi is None:
        return []
    band = NOI_MARGIN_BANDS.get(py.property_type.value)
    if band is None:
        return []
    m = bp.noi / bp.egi
    if not band[0] <= m <= band[1]:
        return [Hit(f"NOI margin {m:.1%} outside {py.property_type.value} band [{band[0]:.0%}, {band[1]:.0%}]", field="noi", observed=m)]
    return []


@rule("V-IN-28", W, "input", "PDF OSAR extract not reviewed: OSAR ignored")
def v_in_28(ctx: InputContext, p):
    ox = ctx.osar_extract
    if ox is not None and ox.status is not ReviewStatus.REVIEWED:
        return [Hit("PDF OSAR extract not reviewed: OSAR ignored", field="osar_extract")]
    return []


# ---------------------------------------------------------------- NCREIF and library


@rule("V-IN-30", F, "input", "NCREIF series missing for a quarter between q0 and the last published quarter", approach=Approach.INDEX)
def v_in_30(ctx: InputContext, p):
    s = ctx.series
    if s is None:
        return [Hit("no NCREIF series at any fallback level: index approach dropped", field="ncreif")] if ctx.series_expected else []
    q0 = ctx.q0 if ctx.q0 is not None else (s.quarters[0] if s.quarters else None)
    if q0 is None:
        return [Hit("NCREIF series is empty: index approach dropped", field="ncreif")]
    missing = [q for q in quarters_between(q0, s.last_published) if q not in set(s.quarters)]
    if missing:
        return [Hit(f"NCREIF quarters missing: {missing[:4]}{'...' if len(missing) > 4 else ''}: index approach dropped", field="ncreif",
                    observed=float(len(missing)))]
    return []


@rule("V-IN-31", W, "input", "NCREIF last published quarter lags as_of by > 2 quarters", approach=Approach.INDEX)
def v_in_31(ctx: InputContext, p):
    s = ctx.series
    if s is None or ctx.as_of is None:
        return []
    lim = p.threshold if p.threshold is not None else float(p.config.index.max_lag_quarters)
    q1 = quarter_of(ctx.as_of)
    lag = 0
    q = s.last_published
    while q < q1:
        q, lag = quarter_add(q, 1), lag + 1
    if lag > lim:
        return [Hit(f"NCREIF last published {s.last_published} lags as_of quarter {q1} by {lag} quarters", field="ncreif",
                    observed=float(lag), threshold=lim)]
    return []


@rule("V-IN-32", W, "input", "NCREIF cut at national level, or prop_count < 20", approach=Approach.INDEX)
def v_in_32(ctx: InputContext, p):
    s = ctx.series
    if s is None:
        return []
    lim = p.threshold if p.threshold is not None else float(p.config.index.min_prop_count)
    out = []
    if s.cut.geo_level.value == "national":
        out.append(Hit(f"NCREIF cut resolved at national level ({s.cut.description})", field="ncreif"))
    if s.prop_count and min(s.prop_count) < lim:
        out.append(Hit(f"NCREIF prop_count {min(s.prop_count)} < {lim:.0f} at {s.cut.description}", field="ncreif",
                       observed=float(min(s.prop_count)), threshold=lim))
    for m in s.skipped_cuts:  # a more specific cut passed over for missing quarters (never a silent skip)
        out.append(Hit(f"NCREIF cut skipped as incomplete: {m}; {s.cut.description} used", field="ncreif"))
    return out


def _required_missing(ctx: InputContext) -> list[str]:
    a, cat, py = ctx.assumptions, ctx.catalog, ctx.property_yaml
    if a is None or cat is None or py is None:
        return []
    pt = py.property_type.value
    out = []
    for name, ent in cat.fields.items():
        if not ent.required or ent.per_unit_type or not ("all" in ent.applies_to or pt in ent.applies_to):
            continue
        if name in type(a).model_fields:
            if getattr(a, name) is None and not (name == "exit_cap_rate" and a.exit_cap_spread is not None):
                out.append(name)
        elif name not in a.extra:
            out.append(name)
    return out


@rule("V-IN-33", F, "input", "Required assumption field does not resolve at any library level")
def v_in_33(ctx: InputContext, p):
    names = list(dict.fromkeys(list(ctx.unresolved_fields) + _required_missing(ctx)))
    return [Hit(f"required assumption {n!r} did not resolve at any library level", field=f"assumptions.{n}") for n in names]


@rule("V-IN-34", W, "input", "Library value older than 12 months, or placeholder (source_quality 1) on cap, discount or market rent",
      threshold=12.0)
def v_in_34(ctx: InputContext, p):
    a = ctx.assumptions
    if a is None or ctx.as_of is None:
        return []
    out = []
    for r in a.resolved:
        if r.overridden:
            continue
        age = months_between(r.as_of, ctx.as_of)
        name = r.field + (f"[{r.unit_type}]" if r.unit_type else "") + (f"[y{r.year_index}]" if r.year_index else "")
        placeholder = r.source_quality == 1 and r.field in KEY_LIBRARY_FIELDS
        if age > p.threshold:  # a stale placeholder keeps the word: review_gate.uses_placeholders looks for it
            out.append(Hit(f"library value {name} as of {r.as_of} ({age:.0f} months old)"
                           + ("; admin placeholder (source_quality 1)" if placeholder else ""), field=r.field, observed=age, locator=r.locator))
        elif placeholder:
            out.append(Hit(f"library value {name} is an admin placeholder (source_quality 1)", field=r.field, observed=1.0, locator=r.locator))
    return out


@rule("V-IN-46", W, "input", "Library values dated after the as-of date were used (look-ahead in a backdated valuation)")
def v_in_46(ctx: InputContext, p):
    a = ctx.assumptions
    if a is None or ctx.as_of is None:
        return []
    late = sorted({r.field for r in a.resolved if not r.overridden and r.as_of > ctx.as_of})
    if not late:
        return []
    last = max(r.as_of for r in a.resolved if not r.overridden and r.as_of > ctx.as_of)
    return [Hit(f"{len(late)} library field(s) dated after as_of {ctx.as_of} (latest {last}): {', '.join(late[:6])}"
                f"{' ...' if len(late) > 6 else ''}; set the batch's assumptions_as_of to exclude them", field="assumptions",
                observed=float(len(late)))]


def _market_rent_src(ctx: InputContext, kinds: frozenset[str]) -> list[str]:
    out = [u for u, s in ctx.market_rent_source.items() if s in kinds]
    a = ctx.assumptions
    if a is not None:
        for u, uta in a.unit_types.items():
            mr = uta.market_rent
            if mr is not None and (mr.prov.resolution_level or "") in kinds and u not in out:
                out.append(u)
    return out


@rule("V-IN-35", W, "input", "Market rent from grown appraisal value")
def v_in_35(ctx: InputContext, p):
    return [Hit(f"market rent for {u} from appraisal market rent grown since d0", field=f"assumptions.unit_types.{u}.market_rent")
            for u in _market_rent_src(ctx, MARKET_RENT_FROM_APPRAISAL)]


@rule("V-IN-36", W, "input", "Market rent from in-place rents")
def v_in_36(ctx: InputContext, p):
    return [Hit(f"market rent for {u} from in-place rents", field=f"assumptions.unit_types.{u}.market_rent")
            for u in _market_rent_src(ctx, MARKET_RENT_FROM_IN_PLACE)]


@rule("V-IN-37", W, "input", "Override or resolved value outside the library low-high range (outside catalog bounds: fail)")
def v_in_37(ctx: InputContext, p):
    a, cat = ctx.assumptions, ctx.catalog
    out = []
    if a is None:
        return out
    # unit-kernel market rent has no override layer (user, 2026-11-25): an override there is ignored, so it is not checked
    mf = ctx.property_yaml is not None and ctx.property_yaml.property_type in ROLL_MARKET_FIRST_TYPES
    for r in a.resolved:
        if mf and r.field == "market_rent" and r.overridden:
            continue
        # compare in the unit the catalog bounds are written in: a monthly market rent is stored x12 (usd_unit_year)
        v, unit = to_catalog_unit(r.positioned, _resolved_unit(a, r))
        k = v / r.positioned if r.positioned else 1.0
        entry = cat.fields.get(r.field) if cat is not None else None
        bounds = entry.bounds_for(unit) if entry is not None else None
        shown = f"{v:g} {unit}" if unit and k != 1.0 else f"{v}"
        if bounds is not None and not bounds[0] <= v <= bounds[1]:
            out.append(Hit(f"{r.field} = {shown} outside hard bounds {list(bounds)}", F, r.field, v, locator=r.locator))
        elif r.low is not None and r.high is not None and not min(r.low, r.high) <= r.positioned <= max(r.low, r.high):  # same scale
            out.append(Hit(f"{r.field} = {shown} outside library range [{r.low * k:g}, {r.high * k:g}]{' (override)' if r.overridden else ''}",
                           None, r.field, v, locator=r.locator))
    return out


def _resolved_unit(a: Assumptions, r: ResolvedAssumption) -> str | None:
    """Unit of the ``Sourced`` value a resolved row produced (``None`` if not found)."""
    s = None
    if r.unit_type is not None:
        if r.field == "market_rent":
            s = a.unit_market_rent.get(r.unit_type)
        uta = a.unit_types.get(r.unit_type)
        if s is None and uta is not None:
            s = getattr(uta, r.field, None)
        s = s if s is not None else a.extra.get(f"{r.field}.{r.unit_type}")
    else:
        s = getattr(a, r.field, None) if r.field in type(a).model_fields else a.extra.get(r.field)
    unit = getattr(s, "unit", None)
    return unit if isinstance(unit, str) else None


# ---------------------------------------------------------------- overrides


def _from_override(ctx: InputContext, code: str) -> list[Hit]:
    """Override-loader flags as hits (message, severity, field, source file, locator only)."""
    return [Hit(f.message, f.severity, f.field, source_file=f.source_file, locator=f.locator) for f in ctx.override_flags if f.rule_code == code]


@rule("V-IN-40", F, "input", "Override missing reason/expires/author/created, or unknown field path")
def v_in_40(ctx: InputContext, p):
    return _from_override(ctx, "V-IN-40")


@rule("V-IN-41", F, "input", "Override expired at as_of")
def v_in_41(ctx: InputContext, p):
    return _from_override(ctx, "V-IN-41")


# ---------------------------------------------------------------- appraisal


@rule("V-APP-01", F, "input", "appraisal_extract.json absent, not reviewed, or sha256 does not match the PDF (index + bridge)",
      approach=INDEX_AND_BRIDGE)
def v_app_01(ctx: InputContext, p):
    ex = ctx.extract
    if ex is None:
        return [Hit("appraisal_extract.json absent: index approach and bridge dropped", field="origination")] if ctx.extract_present is not None else []
    if ex.status is not ReviewStatus.REVIEWED:
        return [Hit(f"appraisal extract status {ex.status.value!r}: index approach and bridge dropped", field="origination")]
    if ctx.pdf_sha256 is not None and ctx.pdf_sha256.lower() != ex.appraisal_sha256.lower():
        return [Hit("appraisal_sha256 does not match the PDF: index approach and bridge dropped", field="origination")]
    return []


NO_APPRAISAL_DATE = "set to the prepare as-of date"
"""Marker prepare writes when the appraisal states no valuation date and none was supplied (avm.ingest.collateral)."""


@rule("V-APP-05", W, "input", "Appraisal states no valuation date and none was supplied: index approach and bridge dropped",
      approach=INDEX_AND_BRIDGE)
def v_app_05(ctx: InputContext, p):
    ex = ctx.extract
    if ex is None or NO_APPRAISAL_DATE not in (ex.effective_date.prov.raw_text or ""):
        return []
    return [Hit("the appraisal states no valuation date (placeholder: the as-of date); without it the index approach "
                "and the bridge cannot measure change since origination, so both are dropped. Prepare again with "
                "the appraisal date to restore them", field="effective_date")]


@rule("V-AI-01", F, "input", "AI-extracted value whose mapping is not approved or whose extract is not reviewed")
def v_ai_01(ctx: InputContext, p):
    out = []
    for m in ctx.mappings_used:
        if m.provenance.proposed_by == "ai" and m.status.value != "approved":
            out.append(Hit(f"values parsed through AI mapping {m.mapping_id} v{m.version} with status {m.status.value}", field="mapping"))
    ex = ctx.extract
    if ex is not None and ex.status is not ReviewStatus.REVIEWED:
        ai = [k for k, v in ex if getattr(v, "prov", None) is not None and v.prov.ai_extracted]
        if ai:
            # scoped to the index approach and the bridge (what an unreviewed appraisal drops, V-APP-01): a draft
            # appraisal never fails the whole loan, which an unattended batch would then leave in FAILED_INPUT
            out.append(Hit(f"AI-extracted appraisal values {ai[:5]} in an unreviewed extract", field="appraisal_extract",
                           approach=INDEX_AND_BRIDGE))
    ox = ctx.osar_extract
    if ox is not None and ox.status is not ReviewStatus.REVIEWED and any(ln.amount.prov.ai_extracted for ln in ox.lines):
        out.append(Hit("AI-extracted OSAR values in an unreviewed extract", field="osar_extract"))
    return out


# ---------------------------------------------------------------- AI gates (decision 5a; offline commands)


@rule("V-AI-02", F, "ai", "AI extraction requested for a PDF sha256 that already has a reviewed extract")
def v_ai_02(req: AiRequest, p):
    if req.kind != "extraction":
        return []
    if (req.existing_extract_status == ReviewStatus.REVIEWED.value and req.file_sha256 is not None
            and (req.existing_extract_sha256 or "").lower() == req.file_sha256.lower()):
        return [Hit(f"a reviewed extract already exists for sha256 {req.file_sha256[:12]}: AI call refused (use the stored extract)",
                    field="appraisal_extract")]
    return []


__all__ = ["KEY_LIBRARY_FIELDS", "NOI_MARGIN_BANDS"]
