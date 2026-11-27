"""Synthetic truth for recovery calibration tests.

The history is built tenant by tenant from a known lease structure (each
tenant's area, recovery type, stop, cap and lease dates) by summing
``max(0, ...)`` per tenant per quarter.  It is NOT generated from the
aggregate ``y = b x + a`` line the calibrator fits, so tests are not circular.

Conventions (mirrored by the calibrator and stated in docs/RECOVERIES.md):
* expense level ``x`` = annualised recoverable expense per building SF,
  grossed up to ``gross_up_to`` occupancy when set (variable lines only);
* a base-year tenant pays ``area * max(0, x_q - stop) / 4`` per quarter
  (``accrual`` billing: monthly estimates track actual expense run-rate);
  its stop resets to the recovery-year average ``x`` of the year its new
  lease starts;
* an NNN tenant pays ``share * area * x_q / 4``; a gross tenant pays 0;
* a capped tenant's chargeable expense per SF in recovery year Y is
  ``min(x_Y, C_{Y-1} * (1 + cap))`` (compounding), applied pro rata to quarters;
* vacancy is uniform across tenants: recoveries scale by ``occ_q / occ_full``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Callable

from avm.contracts import LineCode, OperationsRow, RentBasis, RentRollRow, add_months

LINE_SPLIT = {
    "real_estate_taxes": 0.40,
    "insurance": 0.10,
    "utilities": 0.20,
    "repairs_maintenance": 0.20,
    "janitorial": 0.10,
}
FIXED = {"real_estate_taxes", "insurance"}


@dataclass
class Tenant:
    suite_id: str
    area: float
    kind: str  # nnn | base_year | gross
    lease_start: date
    lease_exp: date
    stop: float | None = None  # in-place stop $/SF/yr; None -> expense of the lease-start recovery year
    share: float = 1.0  # nnn pro-rata multiplier
    cap: float | None = None
    renew_term_years: int = 5


@dataclass
class TruthSpec:
    tenants: list[Tenant]
    nra: float = 100_000.0
    start: date = date(2019, 1, 1)
    n_quarters: int = 24
    base_expense_psf: float = 10.0
    growth: float = 0.03
    growth_by_year: dict[int, float] = field(default_factory=dict)
    quarter_noise: float = 0.0
    recovery_noise: float = 0.0
    variable_share: float = 0.0
    gross_up_to: float | None = None
    occupancy: Callable[[int], float] | None = None  # quarter index -> occupancy; default from tenants
    mgmt_fee_pct: float = 0.03
    ga_nonrecoverable_psf: float = 0.40
    admin_fee_rate: float = 0.0
    admin_fee_mode: str = "separate"  # separate | embedded
    billing: str = "accrual"  # accrual | estimate_trueup
    seed: int = 0
    rent_psf: float = 25.0
    forward_growth: float = 0.03


@dataclass
class Truth:
    spec: TruthSpec
    rows: list[OperationsRow]
    quarters: list[dict]  # per quarter detail
    year_x: dict[int, float]  # recovery-year average x (grossed)
    tenants_end: list[Tenant]  # tenants with current lease at end of history (stop resolved)
    rent_roll: list[RentRollRow]
    e_true: float | None  # NNN aggregate efficiency (pass-through share of leased area, S=0)
    b_true: float
    s_eff_true: float | None  # blended stop at end of history over pass-through area
    stop_history: list[tuple[date, float]]  # (quarter start, blended S_eff)

    def quarter_rows(self, i: int) -> list[OperationsRow]:
        q = self.quarters[i]
        return [r for r in self.rows if r.period_start == q["start"]]


def _qbounds(start: date, i: int) -> tuple[date, date]:
    s = add_months(start, 3 * i)
    return s, add_months(s, 3) - timedelta(days=1)


def generate(spec: TruthSpec) -> Truth:
    rng = random.Random(spec.seed)
    nra = spec.nra
    occ_full = sum(t.area for t in spec.tenants) / nra
    qs = []
    level = spec.base_expense_psf
    # pass 1: expense lines and x per quarter
    for i in range(spec.n_quarters):
        s, e = _qbounds(spec.start, i)
        y, qi = s.year, (s.month - 1) // 3
        g = spec.growth_by_year.get(y, spec.growth)
        if i > 0 and qi == 0:
            level *= 1 + spec.growth_by_year.get(y - 1, spec.growth)
        lvl = level * (1 + g) ** ((qi + 0.5) / 4)
        occ = spec.occupancy(i) if spec.occupancy else occ_full
        lines = {}
        grossed = 0.0
        for code, sh in LINE_SPLIT.items():
            v = 0.0 if code in FIXED else spec.variable_share
            eps = rng.gauss(0, spec.quarter_noise) if spec.quarter_noise else 0.0
            full = sh * lvl * nra / 4 * (1 + eps)
            lines[code] = full * ((1 - v) + v * occ)
            G = spec.gross_up_to
            grossed += full * ((1 - v) + v * (G if (G is not None and occ < G) else occ))
        if spec.gross_up_to is None:
            grossed = sum(lines.values())
        qs.append(dict(start=s, end=e, year=y, occ=occ, lines=lines, pool=sum(lines.values()), pool_g=grossed, x=4 * grossed / nra))
    year_x: dict[int, float] = {}
    for y in sorted({q["year"] for q in qs}):
        yq = [q for q in qs if q["year"] == y]
        if len(yq) == 4:
            year_x[y] = sum(q["pool_g"] for q in yq) / nra

    def year_level(y: int) -> float:
        if y in year_x:
            return year_x[y]
        # before history: back-cast with growth
        y0 = min(year_x)
        return year_x[y0] / (1 + spec.growth) ** (y0 - y)

    # pass 2: tenants
    tenants = [replace(t) for t in spec.tenants]
    for t in tenants:
        if t.kind == "base_year" and t.stop is None:
            t.stop = year_level(t.lease_start.year)
    cap_c: dict[str, float] = {}
    stop_hist: list[tuple[date, float]] = []
    for q in qs:
        # rollovers inside history: renew at quarter start following expiry
        for t in tenants:
            while t.lease_exp < q["start"]:
                ns = t.lease_exp + timedelta(days=1)
                t.lease_start = ns
                t.lease_exp = add_months(ns, 12 * t.renew_term_years) - timedelta(days=1)
                if t.kind == "base_year":
                    t.stop = year_level(ns.year)
        rec = 0.0
        y = q["year"]
        for t in tenants:
            xq = q["x"]
            if t.cap is not None:
                key = f"{t.suite_id}:{y}"
                if key not in cap_c:
                    prev = cap_c.get(f"{t.suite_id}:{y - 1}")
                    xy = year_x.get(y, xq)
                    cap_c[key] = xy if prev is None else min(xy, prev * (1 + t.cap))
                xq = xq * cap_c[key] / year_x.get(y, xq)
            if t.kind == "nnn":
                rec += t.share * t.area * xq / 4
            elif t.kind == "base_year":
                rec += t.area * max(0.0, xq - t.stop) / 4
        rec *= q["occ"] / occ_full
        if spec.recovery_noise:
            rec *= 1 + rng.gauss(0, spec.recovery_noise)
        q["rec_accrual"] = rec
        by = [t for t in tenants if t.kind == "base_year"]
        if by:
            stop_hist.append((q["start"], sum(t.area * t.stop for t in by) / sum(t.area for t in by)))
    # billing
    if spec.billing == "estimate_trueup":
        acc_by_year: dict[int, float] = {}
        for q in qs:
            acc_by_year[q["year"]] = acc_by_year.get(q["year"], 0.0) + q["rec_accrual"]
        for i, q in enumerate(qs):
            prev = acc_by_year.get(q["year"] - 1)
            est = (prev if prev is not None else acc_by_year[q["year"]]) / 4
            q["rec"] = est
            if q["start"].month == 4 and (q["year"] - 1) in acc_by_year:  # true-up booked in Q2
                prev2 = acc_by_year.get(q["year"] - 2)
                est_prev = (prev2 if prev2 is not None else acc_by_year[q["year"] - 1])
                q["rec"] += acc_by_year[q["year"] - 1] - est_prev
    else:
        for q in qs:
            q["rec"] = q["rec_accrual"]

    rows: list[OperationsRow] = []
    for q in qs:
        rows.extend(_rows_for(q, spec))

    # end-of-history truth parameters
    pass_area = sum(t.area for t in tenants if t.kind == "base_year") + sum(t.share * t.area for t in tenants if t.kind == "nnn")
    tot = sum(t.area for t in tenants)
    b_true = pass_area / tot
    by_area = sum(t.area for t in tenants if t.kind == "base_year")
    s_true = sum(t.area * t.stop for t in tenants if t.kind == "base_year") / pass_area if by_area else None
    e_true = b_true if not by_area else None
    rr = [
        RentRollRow(
            suite_id=t.suite_id,
            tenant_name=f"Tenant {t.suite_id}",
            area_sf=t.area,
            rent_psf=spec.rent_psf,
            rent_basis=RentBasis.PSF_YEAR,
            lease_start=t.lease_start,
            lease_exp=t.lease_exp,
        )
        for t in tenants
    ]
    vac = nra - tot
    if vac > 1:
        rr.append(RentRollRow(suite_id="VAC", tenant_name="VACANT", area_sf=vac, rent_basis=RentBasis.PSF_YEAR))
    return Truth(spec, rows, qs, year_x, tenants, rr, e_true, b_true, s_true, stop_hist)


def _row(q: dict, code: str, label: str, section: str, amount: float, recoverable: bool | None = None) -> OperationsRow:
    return OperationsRow(
        period_start=q["start"],
        period_end=q["end"],
        period_type="actual",
        line_code=code,
        line_label=label,
        section=section,
        amount=amount,
        recoverable=recoverable,
        occupancy_pct=round(q["occ"], 10),
    )


def _rows_for(q: dict, spec: TruthSpec) -> list[OperationsRow]:
    rec = q["rec"]
    out = []
    base_rent = spec.rent_psf * spec.nra * q["occ"] / 4
    out.append(_row(q, "base_rent", "Base Rent", "revenue", base_rent))
    if spec.admin_fee_rate and spec.admin_fee_mode == "separate":
        out.append(_row(q, "expense_reimbursement", "CAM / Tax / Ins Recoveries", "revenue", rec))
        out.append(_row(q, "admin_fee_reimbursement", "Admin Fee on CAM", "revenue", rec * spec.admin_fee_rate))  # MetIQ codes it
        rec_total = rec * (1 + spec.admin_fee_rate)
    elif spec.admin_fee_rate:
        rec_total = rec * (1 + spec.admin_fee_rate)
        out.append(_row(q, "expense_reimbursement", "Expense Recoveries", "revenue", rec_total))
    else:
        rec_total = rec
        if any(t.kind != "gross" for t in spec.tenants):
            out.append(_row(q, "expense_reimbursement", "Expense Recoveries", "revenue", rec))
    labels = {"real_estate_taxes": "Real Estate Taxes", "insurance": "Insurance", "utilities": "Utilities", "repairs_maintenance": "Repairs & Maintenance", "janitorial": "Janitorial"}
    for code, amt in q["lines"].items():
        out.append(_row(q, code, labels[code], "opex", amt, True))
    out.append(_row(q, "general_admin", "G&A", "opex", spec.ga_nonrecoverable_psf * spec.nra / 4, False))
    out.append(_row(q, "management_fee", "Management Fee", "opex", spec.mgmt_fee_pct * (base_rent + rec_total), False))
    return out


# ---------------------------------------------------------------- statement manipulations


def add_annuals(truth: Truth, fye: int = 12, perturb: dict[int, float] | None = None) -> list[OperationsRow]:
    """Append fiscal-year annual rows summing the quarters (optionally scaling the
    recoveries of fiscal year ``k`` by ``perturb[k]`` so it does not tie)."""
    rows = list(truth.rows)
    perturb = perturb or {}
    by_fy: dict[int, list[dict]] = {}
    for q in truth.quarters:
        fy = q["start"].year + 1 if q["start"].month > fye else q["start"].year
        by_fy.setdefault(fy, []).append(q)
    for fy, qs in by_fy.items():
        if len(qs) != 4:
            continue
        s, e = qs[0]["start"], qs[-1]["end"]
        qrows = [r for r in truth.rows if s <= r.period_start and r.period_end <= e]
        agg: dict[tuple, float] = {}
        meta: dict[tuple, OperationsRow] = {}
        for r in qrows:
            k = (r.line_code, r.line_label)
            agg[k] = agg.get(k, 0.0) + r.amount
            meta[k] = r
        occ = sum(q["occ"] for q in qs) / 4
        for k, amt in agg.items():
            r = meta[k]
            if r.line_code is LineCode.EXPENSE_REIMBURSEMENT:
                amt *= perturb.get(fy, 1.0)
            rows.append(r.model_copy(update=dict(period_start=s, period_end=e, amount=amt, occupancy_pct=occ)))
    return rows


def drop_quarter(rows: list[OperationsRow], start: date) -> list[OperationsRow]:
    return [r for r in rows if r.period_start != start or (r.period_end - r.period_start).days > 100]


def negate_recovery(rows: list[OperationsRow], start: date) -> list[OperationsRow]:
    out = []
    for r in rows:
        if r.period_start == start and r.line_code is LineCode.EXPENSE_REIMBURSEMENT and (r.period_end - r.period_start).days < 100:
            out.append(r.model_copy(update=dict(amount=-abs(r.amount) * 0.2)))
        else:
            out.append(r)
    return out


# ---------------------------------------------------------------- truth projection


def forward_expense(truth: Truth, years: list[int]) -> dict[int, float]:
    last = max(truth.year_x)
    return {y: truth.year_x[last] * (1 + truth.spec.forward_growth) ** (y - last) for y in years}


def truth_projection(truth: Truth, years: list[int], xmap: dict[int, float], occupancy: dict[int, float] | None = None) -> list[float]:
    """Tenant-level forward recoveries (pass-through, excl. admin fee) per calendar recovery year."""
    allx = {**truth.year_x, **xmap}
    nra = truth.spec.nra
    occ_full = sum(t.area for t in truth.tenants_end) / nra
    out = []
    tenants = [replace(t) for t in truth.tenants_end]
    gens: list[tuple[Tenant, list[tuple[date, date, float]]]] = []
    horizon = date(years[-1], 12, 31)
    for t in tenants:
        g = [(date.min, t.lease_exp, t.stop if t.kind == "base_year" else 0.0)]
        s = t.lease_exp + timedelta(days=1)
        while s <= horizon:
            e = add_months(s, 12 * t.renew_term_years) - timedelta(days=1)
            g.append((s, e, allx[s.year] if t.kind == "base_year" else 0.0))
            s = e + timedelta(days=1)
        gens.append((t, g))
    for y in years:
        ws, we = date(y, 1, 1), date(y, 12, 31)
        days = (we - ws).days + 1
        tot = 0.0
        for t, g in gens:
            for gs, ge, stp in g:
                lo, hi = max(gs, ws), min(ge, we)
                if hi < lo:
                    continue
                frac = ((hi - lo).days + 1) / days
                if t.kind == "nnn":
                    tot += t.share * t.area * allx[y] * frac
                elif t.kind == "base_year":
                    tot += t.area * max(0.0, allx[y] - stp) * frac
        occ = (occupancy or {}).get(y, occ_full)
        out.append(tot * occ / occ_full)
    return out
