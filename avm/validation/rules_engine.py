"""Engine rules D.2, evaluated on an ``EngineResult`` (no engine import; A.2)."""

from __future__ import annotations

import math

from avm.contracts import Approach, EngineResult, PropertyType, Severity, TerminalNoiBasis
from avm.contracts.inputs import SENIORS_MARGIN_BAND, STORAGE_STREET_PREMIUM_LIMIT
from avm.validation.registry import Hit, RuleParams, rule

F, W = Severity.FAIL, Severity.WARN
TOL = 0.01


def _lines(res: EngineResult) -> dict[str, tuple[float, ...]]:
    return dict(res.schedule.lines) if res.schedule is not None else {}


def _n(res: EngineResult) -> int:
    if res.dcf is not None:
        return res.dcf.hold_periods
    return res.inputs.settings.hold_years * 12 // res.inputs.settings.frequency.months


def _ppy(res: EngineResult) -> int:
    return 12 // res.inputs.settings.frequency.months


def _bad(x: float | None) -> bool:
    return x is not None and (math.isnan(x) or math.isinf(x))


@rule("V-EN-01", F, "engine", "NaN/inf, negative area, occupancy outside [0, 1], discount factor outside (0, 1]")
def v_en_01(res: EngineResult, p: RuleParams) -> list[Hit]:
    out = []
    L = _lines(res)
    for name, vals in L.items():
        if any(_bad(v) for v in vals):
            out.append(Hit(f"schedule line {name} has NaN/inf", field=f"schedule.{name}"))
    for c in res.inputs.cohorts:
        if c.area < 0:
            out.append(Hit(f"cohort {c.cohort_id} negative area", field="cohorts.area", observed=c.area))
    for g in res.rollover:
        if g.area < 0:
            out.append(Hit(f"rollover {g.cohort_id} g{g.generation} negative area", field="rollover.area", observed=g.area))
    for name in ("occupancy", "occ_in_place", "occ_rolled"):
        for t, v in enumerate(L.get(name, ()), 1):
            if not -1e-9 <= v <= 1 + 1e-9:
                out.append(Hit(f"{name} period {t} = {v} outside [0, 1]", field=f"schedule.{name}", observed=v))
                break
    dfs = res.dcf.discount_factors if res.dcf is not None and res.dcf.discount_factors else L.get("discount_factor", ())[:_n(res)]
    for t, v in enumerate(dfs, 1):
        if not 0 < v <= 1:
            out.append(Hit(f"discount factor period {t} = {v} outside (0, 1]", field="discount_factor", observed=v))
            break
    return out


@rule("V-EN-02", F, "engine", "Schedule identities per period: EGI, NOI = EGI - Opex, CF", threshold=TOL)
def v_en_02(res: EngineResult, p: RuleParams) -> list[Hit]:
    L = _lines(res)
    if not L or "egi" not in L:
        return []
    k = len(L["egi"])
    z = (0.0,) * k

    def g(n: str) -> tuple[float, ...]:
        return L.get(n, z)

    oth = [sum(v[t] for n, v in L.items() if n.startswith("other_income.")) for t in range(k)]
    opx = [sum(v[t] for n, v in L.items() if n.startswith("opex.")) for t in range(k)]
    tol = p.threshold
    out = []
    for t in range(k):
        egi = g("base_rent")[t] - g("free_rent")[t] + g("recoveries")[t] + oth[t] + g("power_reimbursement")[t] - g("general_vacancy")[t] - g("credit_loss")[t]
        checks = [("egi", egi, g("egi")[t])]
        if "total_opex" in L:
            checks.append(("total_opex", opx[t] + g("management_fee")[t], g("total_opex")[t]))
            checks.append(("noi", g("egi")[t] - g("total_opex")[t], g("noi")[t]))
        if "cash_flow" in L:
            checks.append(("cash_flow", g("noi")[t] - g("ti")[t] - g("lc")[t] - g("reserves")[t] - g("capital_items")[t], g("cash_flow")[t]))
        for name, calc, rep in checks:
            if abs(calc - rep) > tol:
                out.append(Hit(f"period {t + 1}: {name} identity off by {calc - rep:,.4f}", field=f"schedule.{name}", observed=calc - rep))
    return out


@rule("V-EN-03", F, "engine", "Bridge check != 0 (rounded) or |sum(amount) - (V - V0)| > 1e-6 |V|")
def v_en_03(res: EngineResult, p: RuleParams) -> list[Hit]:
    b = res.bridge
    if b is None:
        return []
    out = []
    if b.check != 0:
        out.append(Hit(f"bridge rounded check = {b.check}", field="bridge.check", observed=b.check))
    diff = sum(s.amount for s in b.steps) - (b.v1 - b.v0)
    if abs(diff) > 1e-6 * abs(b.v1):
        out.append(Hit(f"bridge steps sum differs from V - V0 by {diff:,.6f}", field="bridge.steps", observed=diff))
    return out


@rule("V-EN-04", F, "engine", "Reconciliation weights do not sum to 1, or V outside [min V_k, max V_k]")
def v_en_04(res: EngineResult, p: RuleParams) -> list[Hit]:
    r = res.reconciliation
    if r is None:
        return []
    out = []
    s = sum(a.weight for a in r.approaches)
    if abs(s - 1.0) > 1e-9:
        out.append(Hit(f"reconciliation weights sum to {s}", field="reconciliation.weights", observed=s))
    vals = [a.value for a in r.approaches if a.weight > 0 and a.value is not None]
    if vals and not min(vals) - 1e-6 <= r.value <= max(vals) + 1e-6:
        out.append(Hit(f"reconciled value {r.value:,.0f} outside approach values [{min(vals):,.0f}, {max(vals):,.0f}]",
                       field="reconciliation.value", observed=r.value))
    return out


@rule("V-EN-05", F, "engine", "exit_cap <= 0, r <= 0, cap_ip <= 0; warn if r - exit_cap < 0.005 or exit_cap < going_in - 0.0025",
      threshold=0.005)
def v_en_05(res: EngineResult, p: RuleParams) -> list[Hit]:
    out = []
    d = res.dcf
    if d is not None:
        if d.discount_rate <= 0:
            out.append(Hit(f"discount rate {d.discount_rate} <= 0", F, "discount_rate", d.discount_rate, approach=Approach.DCF))
        if d.exit_cap is not None and d.exit_cap <= 0:
            out.append(Hit(f"exit cap {d.exit_cap} <= 0", F, "exit_cap", d.exit_cap, approach=Approach.DCF))
    if res.in_place is not None and res.in_place.cap_rate <= 0:
        out.append(Hit(f"in-place cap rate {res.in_place.cap_rate} <= 0", F, "cap_rate", res.in_place.cap_rate, approach=Approach.CAP))
    if out or d is None or d.exit_cap is None:
        return out
    spread = d.discount_rate - d.exit_cap
    if spread < p.threshold:
        out.append(Hit(f"discount rate - exit cap = {spread:.4f} < {p.threshold}", W, "exit_cap", spread, p.threshold))
    going_in = res.inputs.assumptions.going_in_cap_rate.value
    if d.exit_cap < going_in - 0.0025:
        out.append(Hit(f"exit cap {d.exit_cap:.4f} below going-in cap {going_in:.4f} - 25bp", W, "exit_cap", d.exit_cap, going_in - 0.0025))
    return out


@rule("V-EN-06", Severity.WARN, "engine", "|NOI_ip - NOI_t12| / |NOI_t12| > 10%", threshold=0.10)
def v_en_06(res: EngineResult, p):
    ip = res.in_place
    ref = ip.noi_capitalized if ip is not None and ip.noi_capitalized is not None else (ip.noi_t12 if ip else None)
    if ip is None or not ref:
        return []
    d = abs(ip.noi_in_place - ref) / abs(ref)
    if d > p.threshold:
        return [Hit(f"in-place NOI {ip.noi_in_place:,.0f} vs T-12 NOI {ref:,.0f} ({d:.1%})", field="noi_in_place", observed=d)]
    return []


@rule("V-EN-07", W, "engine", "terminal_share > 0.75, or terminal-year occupancy differs from stabilized by > 5 points", threshold=0.75)
def v_en_07(res: EngineResult, p):
    out = []
    d = res.dcf
    if d is not None and d.terminal_share > p.threshold:
        out.append(Hit(f"terminal value is {d.terminal_share:.0%} of DCF value", field="terminal_share", observed=d.terminal_share))
    occ = _lines(res).get("occupancy")
    if occ:
        n = _n(res)
        fwd = occ[n:] or occ[-_ppy(res):]
        term = sum(fwd) / len(fwd)
        stab = res.inputs.assumptions.stabilized_occupancy.value
        if abs(term - stab) > 0.05:
            out.append(Hit(f"terminal-year occupancy {term:.1%} vs stabilized {stab:.1%}", field="occupancy", observed=term - stab, threshold=0.05))
    return out


@rule("V-EN-08", W, "engine", "Approach dispersion > 25%", threshold=0.25)
def v_en_08(res: EngineResult, p):
    r = res.reconciliation
    if r is not None and r.dispersion > p.threshold:
        return [Hit(f"approach dispersion {r.dispersion:.0%}", field="dispersion", observed=r.dispersion)]
    return []


@rule("V-EN-09", W, "engine", "Only one approach contributed")
def v_en_09(res: EngineResult, p):
    r = res.reconciliation
    if r is None:
        return []
    live = [a.approach.value for a in r.approaches if a.weight > 0 and a.value is not None]
    if len(live) == 1:
        return [Hit(f"only the {live[0]} approach contributed", field="reconciliation")]
    return []


@rule("V-EN-10", W, "engine", "implied_going_in_cap outside library going-in low-high +/- 100bp", threshold=0.01)
def v_en_10(res: EngineResult, p):
    d = res.dcf
    if d is None or d.implied_going_in_cap is None:
        return []
    band = next((r for r in res.inputs.assumptions.resolved if r.field == "going_in_cap_rate" and r.low is not None and r.high is not None), None)
    if band is None:
        return []
    lo, hi = band.low - p.threshold, band.high + p.threshold
    if not lo <= d.implied_going_in_cap <= hi:
        return [Hit(f"implied going-in cap {d.implied_going_in_cap:.4f} outside [{lo:.4f}, {hi:.4f}]", field="implied_going_in_cap",
                    observed=d.implied_going_in_cap, approach=Approach.DCF)]
    return []


@rule("V-EN-11", W, "engine", "Year-1 NOI vs NOI_t12 change outside [-15%, +20%]")
def v_en_11(res: EngineResult, p):
    noi = _lines(res).get("noi")
    t12 = res.in_place.noi_t12 if res.in_place is not None else res.inputs.base_period.noi
    if not noi or not t12:
        return []
    y1 = sum(noi[:_ppy(res)])
    ch = y1 / t12 - 1
    if not -0.15 <= ch <= 0.20:
        return [Hit(f"year-1 NOI {y1:,.0f} vs T-12 {t12:,.0f} ({ch:+.1%})", field="noi", observed=ch)]
    return []


@rule("V-EN-12", W, "engine", "Type checks: mall occupancy cost, data center leased kW, seniors margin, storage in-place vs street")
def v_en_12(res: EngineResult, p):
    """Fallback only: the module's ``type_checks`` (on ``result.flags``) are authoritative; ``run_engine``
    drops these hits when the result already carries V-EN-12 for the loan (I1 dedupe by code + loan)."""
    inp = res.inputs
    pt = inp.property.property_type
    a = inp.assumptions
    L = _lines(res)
    k = _ppy(res)
    out = []
    if pt is PropertyType.MALL and a.sales_psf is not None and a.occupancy_cost_ceiling is not None and L.get("base_rent"):
        occ = L.get("occupancy", ())[:k]  # same denominator as MallModule.occupancy_cost: year-1 mean occupancy x NRA
        occ_area = (sum(occ) / len(occ) if occ else 0.0) * inp.property.nra_sf
        sales = a.sales_psf.value * occ_area
        cost = sum(L["base_rent"][:k]) + sum(L.get("recoveries", (0.0,) * k)[:k])
        if sales > 0 and cost / sales > a.occupancy_cost_ceiling.value:
            out.append(Hit(f"mall occupancy cost {cost / sales:.1%} above ceiling {a.occupancy_cost_ceiling.value:.1%}", field="occupancy_cost",
                           observed=cost / sales, threshold=a.occupancy_cost_ceiling.value))
    if pt is PropertyType.DATA_CENTER and inp.property.critical_kw:
        # SF basis: kW is informational; leased kW = rent-roll capacity_kw of suites not vacant
        kw = sum(float(r.capacity_kw or 0.0) for r in inp.rent_roll if not r.is_vacant)
        if kw > inp.property.critical_kw:
            out.append(Hit(f"leased kW {kw:,.0f} exceeds critical kW {inp.property.critical_kw:,.0f}", field="leased_kw", observed=kw,
                           threshold=inp.property.critical_kw))
    if pt is PropertyType.SENIORS and L.get("egi") and L.get("noi"):
        egi, noi = sum(L["egi"][:k]), sum(L["noi"][:k])
        lo, hi = SENIORS_MARGIN_BAND
        if egi and not lo <= noi / egi <= hi:
            out.append(Hit(f"seniors year-1 NOI margin {noi / egi:.1%} outside [{lo:.0%}, {hi:.0%}]", field="noi_margin",
                           observed=noi / egi))
    if pt is PropertyType.SELF_STORAGE:
        for u in inp.unit_mix:
            if u.market_monthly > 0 and u.in_place_monthly > (1 + STORAGE_STREET_PREMIUM_LIMIT) * u.market_monthly:
                out.append(Hit(f"storage {u.unit_type}: in-place {u.in_place_monthly:,.2f} > street {u.market_monthly:,.2f} by "
                               f"{u.in_place_monthly / u.market_monthly - 1:.0%}", field="in_place_monthly",
                               observed=u.in_place_monthly / u.market_monthly - 1, threshold=STORAGE_STREET_PREMIUM_LIMIT))
    return out


@rule("V-EN-13", W, "engine", "|V/V0 - 1| > 50% or value per SF/unit outside library sanity band", threshold=0.50)
def v_en_13(res: EngineResult, p):
    r = res.reconciliation
    if r is None:
        return []
    out = []
    orig = res.inputs.origination
    if orig is not None and orig.value.value > 0:
        ch = r.value / orig.value.value - 1
        if abs(ch) > p.threshold:
            out.append(Hit(f"value moved {ch:+.0%} since origination", field="value", observed=ch))
    band = next((x for x in res.inputs.assumptions.resolved if x.field in ("value_psf", "value_per_unit") and x.low is not None
                 and x.high is not None), None)
    if band is not None:
        q = (res.inputs.property.unit_count if band.field == "value_per_unit" else res.inputs.property.nra_sf) or 0
        if q:
            per = r.value / q
            if not band.low <= per <= band.high:
                out.append(Hit(f"value {per:,.0f} per {'unit' if band.field == 'value_per_unit' else 'SF'} outside [{band.low:,.0f}, {band.high:,.0f}]",
                               field=band.field, observed=per))
    return out


@rule("V-EN-14", W, "engine", "Any year NOI <= 0 inside the hold")
def v_en_14(res: EngineResult, p):
    noi = _lines(res).get("noi")
    if not noi:
        return []
    k, n = _ppy(res), _n(res)
    out = []
    for y in range(n // k):
        v = sum(noi[y * k:(y + 1) * k])
        if v <= 0:
            out.append(Hit(f"analysis year {y + 1} NOI {v:,.0f} <= 0", field="noi", observed=v))
    return out


# V-EN-15 removed: the property NOI adjustment no longer exists (index = V0 x A on market value changes only).


@rule("V-EN-18", W, "engine", "Recovery tie-out: year-1 recoveries per occupied share vs the trailing 12 months or the "
      "appraisal's year 1 differ by > 15%; reimbursement income outside the recoveries line", threshold=0.15)
def v_en_18(res: EngineResult, p):
    """2026-11-23, user: recoveries came in low against the statement history and a current appraisal.  The
    statement is the better guide; the appraisal is taken as stated (a variance is the model's)."""
    from avm.validation.recovery_tieout import ELSEWHERE_NOTE, how, tieout

    t = tieout(res)
    if t is None:
        return []
    out: list[Hit] = []
    th = p.threshold
    if t["vs_t12"] is not None and abs(t["vs_t12"]) > th:
        out.append(Hit(f"year-1 recoveries {t['year1']:,.0f} at {t['year1_occupancy']:.1%} occupancy vs "
                       f"{t['t12_label']} {t['t12']:,.0f} at {t['t12_occupancy']:.1%} ({t['t12_period']}): {t['vs_t12']:+.1%} per "
                       f"occupied share; {how(t)}", field="recoveries", observed=t["vs_t12"], threshold=th))
    elif t["t12"] and t["year1"] is not None and t["year1"] <= 0:
        out.append(Hit(f"no recoveries in year 1, {t['t12_label']} {t['t12']:,.0f}; {how(t)}", field="recoveries",
                       observed=-1.0, threshold=th))
    if t["vs_appraisal"] is not None and abs(t["vs_appraisal"]) > th:
        out.append(Hit(f"year-1 recoveries {t['year1']:,.0f} vs the appraisal's year 1 {t['appraisal']:,.0f} "
                       f"({'appraisal of ' + t['appraisal_date'] + ', ' if t['appraisal_date'] else 'appraisal '}"
                       f"at {t['appraisal_occupancy']:.1%} occupancy): "
                       f"{t['vs_appraisal']:+.1%} per occupied share; {how(t)}", field="recoveries",
                       observed=t["vs_appraisal"], threshold=th))
    for code, amt in t["other_reimbursements"].items():
        sev = W if code == "power_reimbursement" else Severity.INFO
        out.append(Hit(f"statement {code.replace('_', ' ')} {amt:,.0f}: {ELSEWHERE_NOTE.get(code, 'not in recoveries')}",
                       sev, field=f"other_reimbursements.{code}", observed=amt))
    return out


FACTOR_BAND = (0.80, 1.25)
"""V-EN-19: tenant-by-tenant calibration factor band (the rule threshold is the per-tenant billed tolerance)."""


@rule("V-EN-19", W, "engine", "Tenant-by-tenant recoveries: the estimated stops explain the statement only outside "
      "[0.80, 1.25], or a residual factor is left; or a tenant's model year 1 more than 25% off its billed recoveries",
      threshold=0.25)
def v_en_19(res: EngineResult, p):
    """2026-11-23 (tenant-by-tenant recoveries).  The calibration moves the estimated stops to the statement; a large
    move (the estimated build far from the statement) or a residual factor (the stops cannot close the gap) means the
    rent-roll terms, the pool or the statement disagree (e.g. charges that are not base-year escalations in the
    statement recoveries, a line pooled that tenants do not pay).  Billed = the rent roll's recovery charges."""
    tr = res.tenant_recoveries
    if tr is None or not tr.drives:
        return []
    out: list[Hit] = []
    lo, hi = FACTOR_BAND
    est = tr.base_build_estimated
    if tr.target is not None and est is not None and est > 0 and not lo <= tr.target / est <= hi:
        out.append(Hit(f"tenant recoveries: the estimated stops give {est:,.0f} at the base-period pool vs statement "
                       f"{tr.target:,.0f} ({tr.target / est:.2f}x, outside [{lo:.2f}, {hi:.2f}]); the estimated stops "
                       f"moved by {tr.stop_shift:,.0f} (TenantRecoveries tab)", field="tenant_recoveries.stop_shift",
                       observed=tr.target / est))
    if tr.factor_raw is not None and not lo <= tr.factor_raw <= hi:
        out.append(Hit(f"tenant recoveries residual factor {tr.factor_raw:.2f} outside [{lo:.2f}, {hi:.2f}]"
                       + (f" (clamped to {tr.factor:.2f})" if tr.factor != tr.factor_raw else "")
                       + f": the stops cannot close the gap (base build {tr.base_build:,.0f} vs statement "
                         f"{tr.target:,.0f}); every tenant row is scaled by it (TenantRecoveries tab)",
                       field="tenant_recoveries.factor", observed=tr.factor_raw))
    ppy = _ppy(res)
    off = []
    for r in tr.tenants:
        if r.billed and r.billed > 0:
            y1 = sum(r.by_period[:ppy]) + r.share * tr.pass_through_base  # billed includes its tax share
            ch = y1 / r.billed - 1
            if abs(ch) > p.threshold:
                off.append((abs(ch), f"{r.tenant} {y1:,.0f} vs billed {r.billed:,.0f} ({ch:+.0%})"))
    if off:
        off.sort(reverse=True)
        more = f" and {len(off) - 5} more" if len(off) > 5 else ""
        out.append(Hit(f"{len(off)} tenant(s) with model year-1 recoveries more than {p.threshold:.0%} off billed: "
                       + "; ".join(t for _, t in off[:5]) + more, field="tenant_recoveries.billed",
                       observed=off[0][0], threshold=p.threshold))
    return out


@rule("V-EN-17", W, "engine", "Index basis fallback: configured basis (mvi) not in the NCREIF series; capital_return used",
      approach=Approach.INDEX)
def v_en_17(res: EngineResult, p):
    """``indexing.basis`` (used) differs from ``settings.index.basis`` (configured): the series has no MVI (B.10)."""
    ix = res.indexing
    want = res.inputs.settings.index.basis
    if ix is not None and ix.basis != want:
        return [Hit(f"index basis {want.value} not in NCREIF series {ix.cut.description}; {ix.basis.value} used",
                    field="indexing.basis")]
    return []


@rule("V-EN-16", W, "engine", "Approach value <= 0 (DCF, or cap after CapDeduct): approach dropped, weight 0")
def v_en_16(res: EngineResult, p):
    """B.8 / B.11: a non-positive approach is dropped from reconciliation; one hit per dropped approach."""
    out = []
    d = res.dcf
    if d is not None and d.value <= 0:
        out.append(Hit(f"DCF value {d.value:,.0f} <= 0: approach dropped (weight 0)", field="dcf.value", observed=d.value,
                       approach=Approach.DCF))
    ip = res.in_place
    if ip is not None and ip.value is None:
        out.append(Hit(f"direct cap value not positive (NOI capitalized {ip.noi_for_cap:,.0f}, capital deduction "
                       f"{ip.cap_deduct:,.0f}): approach dropped (weight 0)", field="in_place.value", observed=ip.noi_for_cap,
                       approach=Approach.CAP))
    return out


@rule("V-EN-23", W, "engine", "Index approach not computed: the index could not be built for this origination and date; "
      "the approach is skipped (weight 0)", approach=Approach.INDEX)
def v_en_23(res: EngineResult, p):
    """2026-11-25 review: the index builder raised ValueError, which used to drop the approach silently.  The engine
    keeps the fallback (a batch never blocks) and returns the message; this rule reports it with the approach."""
    if res.index_error is None:
        return []
    return [Hit(f"index approach not computed ({res.index_error}): approach skipped (weight 0)", field="indexing",
                approach=Approach.INDEX)]


@rule("V-EN-20", W, "engine", "Hold extended one year: the year after the set hold had NOI more than the configured share "
      "below the final hold year (rollover); the sale is priced on the year after it")
def v_en_20(res: EngineResult, p):
    """2026-11-24 (user): the extension is reported, with the NOI of the years involved, never silent."""
    d = res.dcf
    if d is None or not d.hold_extension_years:
        return []
    st, k = res.inputs.settings, _ppy(res)
    noi = list(_lines(res).get("noi", ()))
    if st.cap_noi_net_of_reserves:
        noi = [a - b for a, b in zip(noi, _lines(res).get("reserves", ()))]
    h, n = st.hold_years, d.hold_periods
    yr = lambda y: sum(noi[(y - 1) * k:y * k])  # noqa: E731
    last, drop, after = yr(h), yr(h + 1), yr(h + 2)
    x = st.hold_extension_noi_drop
    fall = 1 - drop / last if last > 0 else 1.0
    limit = f"limit {x:.0%}" if x is not None else "extension pinned, setting off"
    msg = (f"hold extended from {h} to {n // k} years: year {h + 1} NOI {drop:,.0f} is {fall:.0%} below year {h} "
           f"NOI {last:,.0f} ({limit}); the sale is priced on year {h + 2} NOI {after:,.0f}")
    return [Hit(msg, field="dcf.hold_extension_years", observed=fall, threshold=x, approach=Approach.DCF)]


@rule("V-EN-24", W, "engine", "Terminal NOI depressed: the capitalized NOI is not positive, or after the one-year hold "
      "extension it is still more than the configured share below the set hold's last year (the hold extends once at most)")
def v_en_24(res: EngineResult, p):
    """2026-11-29 (user): the hold extends once at most; a rollover that carries into the capitalized year (staggered
    expirations in years 11 and 12) is warned, not extended again or floored."""
    d = res.dcf
    if d is None or d.noi_terminal is None:
        return []
    st, k = res.inputs.settings, _ppy(res)
    fwd_basis = TerminalNoiBasis(st.terminal_noi_basis) is TerminalNoiBasis.FORWARD
    term, yt = d.noi_terminal, d.hold_periods // k + (1 if fwd_basis else 0)
    if term <= 0:
        return [Hit(f"terminal NOI (year {yt}) {term:,.0f} is not positive: the reversion is {d.tv_net:,.0f} "
                    f"after selling cost", field="dcf.noi_terminal", observed=term, threshold=0.0, approach=Approach.DCF)]
    x = st.hold_extension_noi_drop
    if not d.hold_extension_years or x is None:
        return []
    noi = list(_lines(res).get("noi", ()))
    if st.cap_noi_net_of_reserves:
        noi = [a - b for a, b in zip(noi, _lines(res).get("reserves", ()))]
    h = st.hold_years
    last = sum(noi[(h - 1) * k:h * k])
    if last <= 0 or term >= (1.0 - x) * last:
        return []
    fall = 1 - term / last
    return [Hit(f"terminal NOI (year {yt}) {term:,.0f} is {fall:.0%} below year {h} NOI {last:,.0f} after the one-year "
                f"hold extension (limit {x:.0%}); the hold extends once at most, so the sale is priced on the depressed "
                f"year", field="dcf.noi_terminal", observed=fall, threshold=x, approach=Approach.DCF)]


__all__: list[str] = []
