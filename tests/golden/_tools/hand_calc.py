"""Golden regeneration tool (WP0): independent hand calculator for the golden loans. Deliberately imports nothing from `avm`.
Every number is typed in from the input files; the arithmetic is printed into NOTES.md."""
import json, math, sys
from datetime import date
ROOT = sys.argv[1]
AS_OF = date(2026, 9, 30); AN_START = date(2026, 10, 1)

def fmt(x, d=2):
    return f"{x:,.{d}f}"

class Notes:
    def __init__(self): self.lines = []
    def h(self, s): self.lines += ["", f"## {s}", ""]
    def p(self, s): self.lines.append(s)
    def eq(self, s): self.lines.append(f"    {s}")
    def text(self): return "\n".join(self.lines) + "\n"

import csv as _csv
def series(pt, st, gl, gc, q0):
    """Read capital_return for quarters q0..20263 from the shared input file."""
    rows = [r for r in _csv.DictReader(open(f"{ROOT}/_shared/ncreif_series.csv"))
            if r["property_type"] == pt and r["property_subtype"] == st and r["geo_level"] == gl and r["geo_code"] == gc
            and q0 <= int(r["yyyyq"]) <= 20263]
    rows.sort(key=lambda r: int(r["yyyyq"]))
    return [float(r["capital_return"]) for r in rows]

def quarter_days(y, q):
    starts = [date(y, 1, 1), date(y, 4, 1), date(y, 7, 1), date(y, 10, 1), date(y + 1, 1, 1)]
    return (starts[q] - starts[q - 1]).days

def indexing(n, v0, d0, q0_last_day, q0_days, cap_ret, label):
    """cap_ret: list for quarters q0..q1 inclusive (q1 = 20263)."""
    n.h("Indexing (B.10) - day-count convention stated here")
    n.p("Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);")
    n.p("`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.")
    n.p(f"Series: {label}; quarters q0..q1 = {len(cap_ret)} quarters; basis capital_return (the synthetic series has no MVI, so the "
        "configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).")
    w0 = (q0_last_day - d0).days / q0_days
    w1 = 1.0
    n.eq(f"w0 = ({q0_last_day} - {d0}).days / {q0_days} = {(q0_last_day - d0).days}/{q0_days} = {w0:.10f}")
    mid_c = cap_ret[1:-1]
    A = (1 + cap_ret[0]) ** w0
    for a in mid_c: A *= 1 + a
    A *= (1 + cap_ret[-1]) ** w1
    n.eq(f"A = (1{cap_ret[0]:+})^{w0:.6f} * " + " * ".join(f"(1{a:+})" for a in mid_c) + f" * (1{cap_ret[-1]:+})^1 = {A:.12f}")
    vm = v0 * A
    n.eq(f"V_idx = V_0 * A = {fmt(v0)} * {A:.12f} = {fmt(vm, 4)}")
    return {"convention": "w0=(q0_end-d0).days/days(q0); w1=((as_of-q1_start).days+1)/days(q1)",
            "w0": w0, "w1": w1, "A": A, "value_market": vm, "value": vm}

def in_place(n, rent, rec, other, cl, fee, fixed_lines, cap, cap_deduct, noi_t12, comp_extra=None):
    n.h("In-place cap value (B.8)")
    comps = {"contract_rent": rent, "recoveries": rec, "other_income_base": other}
    if comp_extra: comps.update(comp_extra)
    rev = sum(comps.values())
    n.eq("Rev_ip = " + " + ".join(f"{k} {fmt(v)}" for k, v in comps.items()) + f" = {fmt(rev)}")
    CL = cl * rev
    n.eq(f"CL_ip = cl * Rev_ip = {cl} * {fmt(rev)} = {fmt(CL)}")
    F = fee * (rev - CL)
    n.eq(f"Fee_ip = phi * (Rev_ip - CL_ip) = {fee} * {fmt(rev - CL)} = {fmt(F)}")
    fixed = sum(v for _, v in fixed_lines)
    n.eq("Fixed base opex (unrestated statement amounts, management fee excluded) = " + " + ".join(fmt(v, 0) for _, v in fixed_lines) + f" = {fmt(fixed)}")
    noi = rev - CL - fixed - F
    n.eq(f"NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = {fmt(rev)} - {fmt(CL)} - {fmt(fixed)} - {fmt(F)} = {fmt(noi)}")
    # 2026-11-23: the direct cap capitalizes the trailing-12 NOI as the statement gives it (NOI_ip is a cross-check)
    v_unadj = noi_t12 / cap
    v = v_unadj - cap_deduct
    n.eq(f"NOI_cap = NOI_t12 (trailing 12 months, as stated) = {fmt(noi_t12)}")
    n.eq(f"NOI_cap / cap_ip = {fmt(noi_t12)} / {cap} = {fmt(v_unadj, 4)}")
    n.eq(f"V_cap = {fmt(v_unadj, 4)} - CapDeduct {fmt(cap_deduct)} = {fmt(v, 4)}")
    vr = float(round(v, -3)) if abs(v) >= 1e6 else float(round(v, -2))
    n.eq(f"V_cap rounded (B.1 presentation rule) = {fmt(vr, 0)}")
    diff = (noi - noi_t12) / abs(noi_t12)
    n.eq(f"NOI_t12 = {fmt(noi_t12)}; (NOI_ip - NOI_t12)/|NOI_t12| = {diff:.6f}  (V-EN-06 warns above 0.10)")
    return {"rev_components": comps, "rev_in_place": rev, "credit_loss": CL, "management_fee": F,
            "fixed_opex": fixed, "noi_in_place": noi, "cap_rate": cap, "cap_deduct": cap_deduct,
            "value_before_deduct": v_unadj, "value": v, "value_rounded": vr, "noi_t12": noi_t12, "noi_capitalized": noi_t12,
            "noi_ip_vs_t12": diff}

def grid_block(n):
    n.h("Grid (B.1)")
    n.eq("as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)")
    n.eq("annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)")
    n.eq("period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months")
    n.eq("quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2")
    return {"analysis_start": "2026-10-01", "annual": {"m": 12, "n": 10, "k": 11, "horizon_months": 132,
            "period_1": ["2026-10-01", "2027-09-30"], "period_k": ["2036-10-01", "2037-09-30"]},
            "quarterly": {"m": 3, "n": 40, "k": 44}}

def months_from_start(y, m):  # months from 2026-10-01 to first of (y, m)
    return (y - 2026) * 12 + (m - 10)

def leased_rent_roll(n, suites, nra, occ_star, unit="SF"):
    """suites: (id, unit_type, area_qty, R_formula_str, R, exp_next_first (y,m) or None)"""
    n.h("Rent roll normalisation (C.2) and cohorts (B.2)")
    n.p(f"Expiry month x = months from 2026-10-01 to the day after lease_exp; bucket = ceil(x/12), BEYOND if x > 144 (hold + 2 years). Quantity unit: {unit}.")
    rows = []; cohorts = {}
    occ_q = 0.0; vac = {}
    for sid, ut, q, rstr, R, nxt in suites:
        if nxt is None:
            n.eq(f"{sid} VACANT {fmt(q, 0)} {unit} ({ut})")
            vac[ut] = vac.get(ut, 0) + q
            rows.append({"suite_id": sid, "vacant": True, "quantity": q, "annual_rent": 0.0})
            cid = f"{ut}|VACANT"
            c = cohorts.setdefault(cid, {"cohort_id": cid, "unit_type": ut, "bucket": "VACANT", "area": 0.0, "annual_rent": 0.0, "months_to_expiry": None})
            c["area"] += q
            continue
        x = months_from_start(*nxt)
        b = "BEYOND" if x > 144 else math.ceil(x / 12)
        n.eq(f"{sid} ({ut}): R = {rstr} = {fmt(R)}; x = {x}; bucket {b}")
        occ_q += q
        rows.append({"suite_id": sid, "vacant": False, "quantity": q, "annual_rent": R, "months_to_expiry": float(x), "bucket": b})
        cid = f"{ut}|{b}"
        c = cohorts.setdefault(cid, {"cohort_id": cid, "unit_type": ut, "bucket": b, "area": 0.0, "annual_rent": 0.0, "_xa": 0.0})
        c["area"] += q; c["annual_rent"] += R; c["_xa"] += x * q
    for c in cohorts.values():
        if "_xa" in c:
            c["months_to_expiry"] = c.pop("_xa") / c["area"]
    total = sum(r["annual_rent"] for r in rows)
    occ = occ_q / nra
    n.eq(f"Total in-place annual rent = {fmt(total)}; occupied {fmt(occ_q, 0)} / {fmt(nra, 0)} = occupancy {occ:.6f}")
    n.h("Vacant split (B.2, rollover.split_vacant)")
    vac_total = sum(vac.values())
    lu = min(vac_total, max(0.0, occ_star * nra - occ_q)); st = vac_total - lu
    n.eq(f"A_leaseup = clip(max(0, occ* x NRA - A_occupied), vacant) = clip(max(0, {occ_star} x {fmt(nra, 0)} - {fmt(occ_q, 0)}), {fmt(vac_total, 0)}) = {fmt(lu)}")
    n.eq(f"A_structural = {fmt(vac_total, 0)} - {fmt(lu)} = {fmt(st)}")
    return rows, list(cohorts.values()), total, occ, {"lease_up": lu, "structural": st}

def unit_roll(n, rows_in, lib_mkt):
    n.h("Unit mix (B.9) from unit-type rent-roll rows (rent_basis unit_month)")
    out = []; total = 0.0; units = occ = 0; area = 0; occ_area = 0.0
    for sid, ut, area_sf, nu, no, ip, mr_roll in rows_in:
        R = ip * 12 * no
        sf = area_sf / nu
        n.eq(f"{sid} {ut}: R = {ip} x 12 x {no} occupied = {fmt(R)}; sf_per_unit = {area_sf}/{nu} = {sf}; market_monthly = rent roll {mr_roll} (precedence 2, 2026-11-25: the roll's market rent beats the library {lib_mkt[ut]}; same figure in this golden)")
        out.append({"unit_type": ut, "units": nu, "occupied": no, "in_place_monthly": float(ip),
                    "market_monthly": float(lib_mkt[ut]), "sf_per_unit": sf})
        total += R; units += nu; occ += no; area += area_sf; occ_area += sf * no
    occ0 = occ / units
    n.eq(f"Total in-place annual rent = {fmt(total)}; occ_0 = {occ}/{units} = {occ0:.10f}; by area = {fmt(occ_area, 0)}/{fmt(area, 0)} = {occ_area / area:.10f}")
    return out, total, occ0

def opex_restated(n, lines):
    """lines: (code, statement, growth_key, rate)"""
    n.h("Year-1 restatement of base opex / other income (B.4), gap = 12 months")
    n.p("T-12 2025-10-01..2026-09-30: midpoint 2026-04-01; analysis year 1 midpoint 2027-04-01 -> gap = 12. base = stmt x (1 + g_1)^(12/12).")
    out = {}
    for code, amt, key, g in lines:
        b = amt * (1 + g)
        n.eq(f"{code}: {fmt(amt)} x (1 + {g}) [{key}] = {fmt(b)}")
        out[code] = {"statement_amount": amt, "growth_key": key, "rate": g, "base_amount": b, "gap_months": 12.0}
    return out

def write(loan, header, n, data):
    with open(f"{ROOT}/{loan}/NOTES.md", "w") as f:
        f.write(header + n.text())
    with open(f"{ROOT}/{loan}/expected_hand_calc.json", "w") as f:
        json.dump(data, f, indent=2, sort_keys=True); f.write("\n")

HDR = """# {loan}: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/{loan}_expected.json`; nothing here is an engine output.
{extra}"""

# ---------------------------------------------------------------- office_001
n = Notes(); d = {"loan_id": "office_001", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
n.h("Growth index G (B.1), market_rent_growth schedule [0.03] (last value held)")
G = [1.03 ** (y - 1) for y in range(1, 12)]
n.eq("G(t) = prod_{k=2..y(t)} (1 + 0.03) = 1.03^(y-1): " + ", ".join(f"y{y}={g:.10f}" for y, g in enumerate(G, 1)))
n.eq("quarterly grid: G(t=4) = 1.0 (year 1), G(t=5) = 1.03 (year 2)")
d["growth_index_market_rent_annual"] = G
rows, cohorts, total, occ, split = leased_rent_roll(n, [
    ("S100", "office", 20000, "30.00 x 20,000", 600000.0, (2029, 4)),
    ("S200", "office", 15000, "40,000 x 12", 480000.0, (2031, 10)),
    ("S300", "office", 5000, "2.50 x 12 x 5,000", 150000.0, (2039, 1)),
    ("S400", "office", 10000, "", 0.0, None)], 50000, 0.90)
d.update(suites=rows, cohorts=cohorts, total_annual_rent=total, occupancy=occ, vacant_split=split)
n.h("Recovery calibration (B.5), structure base_year")
eff = 192000 / (600000 * 0.80)
n.eq(f"RecOpex_hist = taxes 300,000 + insurance 50,000 + utilities 150,000 + R&M 100,000 = 600,000")
n.eq(f"eff = Reimb_hist / (RecOpex_hist x occ_hist) = 192,000 / (600,000 x 0.80) = {eff}")
stop0 = 600000 * (1 - eff)
n.eq(f"Stop_0 = RecOpex_base x (1 - eff) = 600,000 x {1 - eff} = {fmt(stop0)}")
rec_ip = max(0.0, 600000 - stop0) * occ
n.eq(f"Recoveries_ip = max(0, RecOpex_base - Stop_0) x occ = {fmt(600000 - stop0)} x {occ} = {fmt(rec_ip)}")
d["recovery"] = {"structure": "base_year", "efficiency": eff, "rec_opex_hist": 600000.0, "reimb_hist": 192000.0, "occ_hist": 0.8, "stop_0": stop0, "recoveries_ip": rec_ip}
d["restated"] = opex_restated(n, [("real_estate_taxes", 300000, "tax", 0.02), ("insurance", 50000, "insurance->opex", 0.03),
    ("utilities", 150000, "utilities->opex", 0.03), ("repairs_maintenance", 100000, "opex", 0.03),
    ("general_admin", 40000, "opex", 0.03), ("management_fee", 43560, "opex", 0.03), ("parking", 60000, "other_income->market_rent", 0.03)])
n.h("Capital deduction (B.8)")
x_cap = 8 + 29 / 30
n.eq(f"Roof 150,000 dated 2027-06-30: x = months_between(2026-10-01, 2027-06-30) = 8 + 29/30 = {x_cap:.10f} < 24 -> deducted")
d["capital_item_month"] = x_cap
d["in_place"] = in_place(n, total, rec_ip, 60000.0, 0.01, 0.03,
    [("real_estate_taxes", 300000), ("insurance", 50000), ("utilities", 150000), ("repairs_maintenance", 100000), ("general_admin", 40000)],
    0.065, 150000.0, 768440.0)
d["in_place"]["cap_source"] = "library"
d["indexing"] = indexing(n, 11000000, date(2024, 8, 15), date(2024, 9, 30), 92, series("Office", "", "cbsa", "99901", 20243), "Office x CBSA 99901 (synthetic)")
n.h("Statement checks (V-IN-20)")
n.eq("FY2026 (T-12): EGI 1,200,000 + 192,000 + 60,000 = 1,452,000; opex 600,000 + 40,000 + 43,560 = 683,560; NOI = 768,440; fee 43,560 = 3% x 1,452,000")
n.eq("FY2025: EGI 1,170,000 + 186,000 + 58,000 = 1,414,000; opex 585,500 + 39,000 + 42,420 = 666,920; NOI = 747,080")
n.eq("fiscal_year_end_month 9: the T-12 2025-10-01..2026-09-30 is FY2026; the prior year is FY2025")
d["fiscal_year_labels"] = {"2025-10-01..2026-09-30": 2026, "2024-10-01..2025-09-30": 2025}
RECIPE = open(__file__.rsplit("/", 1)[0] + "/recipe.md").read()
write("office_001", HDR.format(loan="office_001", extra="\n`engine_input.json` is the assembled EngineInput (WP5 must rebuild it exactly). `sample_result.json` is a schema-valid\nEngineResult with internally consistent but **not engine-computed** numbers (built by a throwaway script, for WP7a only).\n") + RECIPE, n, d)

# ---------------------------------------------------------------- multifamily_001
n = Notes(); d = {"loan_id": "multifamily_001", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
um, total, occ0 = unit_roll(n, [("MF-1BR", "1br", 45000, 60, 57, 1500, 1550), ("MF-2BR", "2br", 42000, 40, 37, 2000, 2100)], {"1br": 1550, "2br": 2100})
d.update(unit_mix=um, total_annual_rent=total, occupancy=occ0)
n.h("RUBS efficiency (B.5 other_income)")
eu = 45000 / (90000 * 0.94)
n.eq(f"eff_util = utility reimbursements / (utility expense x occ) = 45,000 / (90,000 x 0.94) = {eu:.12f}")
d["recovery"] = {"structure": "other_income", "efficiency": 0.0, "eff_util": eu}
d["in_place"] = in_place(n, total, 0.0, 105000.0, 0.01, 0.03,
    [("real_estate_taxes", 250000), ("insurance", 60000), ("utilities", 90000), ("repairs_maintenance", 120000), ("payroll", 180000), ("marketing", 20000), ("general_admin", 40000)],
    0.055, 0.0, 1184850.0)
n.p("Other income base = other_income 60,000 + utility_reimbursement 45,000 = 105,000 (unrestated).")
d["indexing"] = indexing(n, 20000000, date(2024, 11, 20), date(2024, 12, 31), 92, series("Residential", "Residential: Apartment", "national", "US", 20244), "Residential: Apartment national (synthetic)")
write("multifamily_001", HDR.format(loan="multifamily_001", extra=""), n, d)

# ---------------------------------------------------------------- storage_001
n = Notes(); d = {"loan_id": "storage_001", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
um, total, occ0 = unit_roll(n, [("ST-CCS", "cc_small", 15000, 200, 180, 120, 130), ("ST-DUL", "du_large", 30000, 100, 88, 200, 190)], {"cc_small": 130, "du_large": 190})
d.update(unit_mix=um, total_annual_rent=total, occupancy=occ0)
d["recovery"] = {"structure": "other_income", "efficiency": 0.0}
d["in_place"] = in_place(n, total, 0.0, 25000.0, 0.01, 0.06,
    [("real_estate_taxes", 60000), ("insurance", 12000), ("utilities", 15000), ("repairs_maintenance", 10000), ("payroll", 45000), ("marketing", 8000), ("general_admin", 10000)],
    0.0575, 0.0, 300600.0)
d["indexing"] = indexing(n, 4800000, date(2025, 2, 10), date(2025, 3, 31), 90, series("Self Storage", "", "national", "US", 20251), "Self Storage national (synthetic)")
write("storage_001", HDR.format(loan="storage_001", extra=""), n, d)

# ---------------------------------------------------------------- seniors_001
n = Notes(); d = {"loan_id": "seniors_001", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
um, total, occ0 = unit_roll(n, [("SN-IL", "il", 24000, 40, 36, 3500, 3600), ("SN-AL", "al", 48000, 60, 51, 5500, 5600), ("SN-MC", "mc", 9000, 20, 17, 7500, 7600)], {"il": 3600, "al": 5600, "mc": 7600})
d.update(unit_mix=um, total_annual_rent=total, occupancy=occ0)
d["recovery"] = {"structure": "other_income", "efficiency": 0.0}
d["in_place"] = in_place(n, total, 0.0, 600000.0, 0.01, 0.05,
    [("payroll", 2800000), ("dietary", 600000), ("utilities", 300000), ("real_estate_taxes", 200000), ("insurance", 120000), ("repairs_maintenance", 150000), ("marketing", 80000), ("general_admin", 400000)],
    0.07, 0.0, 1952500.0)
d["indexing"] = indexing(n, 26000000, date(2024, 7, 31), date(2024, 9, 30), 92, series("Seniors Housing", "", "national", "US", 20243), "Seniors Housing national (synthetic)")
write("seniors_001", HDR.format(loan="seniors_001", extra="\nValue is a going concern (real estate + business), B.9.\n"), n, d)

# ---------------------------------------------------------------- datacenter_002
n = Notes(); d = {"loan_id": "datacenter_002", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
n.h("Quantity basis (data center): SF"); n.p("Every unit type is measured in area_sf (NRA 120,000 SF); contract rent, market rent, TI and "
    "reserves are all per SF. The roll states no kW figures.")
rows, cohorts, total, occ, split = leased_rent_roll(n, [
    ("D100", "wholesale", 45000, "60 x 45,000 SF", 2700000.0, (2031, 1)),
    ("D200", "colo", 30000, "80 x 30,000 SF", 2400000.0, (2028, 7)),
    ("D300", "wholesale", 45000, "", 0.0, None)], 120000, 0.92, unit="SF")
for c in cohorts: c["quantity_unit"] = "sf"
d.update(suites=rows, cohorts=cohorts, total_annual_rent=total, occupancy=occ, vacant_split=split)
n.h("Recovery calibration (B.5): net on the non-power pool + power pass-through")
eff = 450000 / (800000 * 0.625)
n.eq(f"RecOpex_hist = taxes 400,000 + insurance 100,000 + R&M 300,000 = 800,000 (power excluded)")
n.eq(f"eff = 450,000 / (800,000 x 0.625) = {eff}")
ep = 3150000 / 3000000
n.eq(f"eff_power = power reimbursements / power cost = 3,150,000 / 3,000,000 = {ep}; power_markup 0 (default)")
rec_ip = 800000 * occ * eff
n.eq(f"Recoveries_ip (net) = RecOpex_base x occ x eff = 800,000 x {occ} x {eff} = {fmt(rec_ip)}")
d["recovery"] = {"structure": "net", "efficiency": eff, "eff_power": ep, "power_markup": 0.0, "power_pass_through": True, "recoveries_ip": rec_ip}
d["in_place"] = in_place(n, total, rec_ip, 0.0, 0.01, 0.02,
    [("real_estate_taxes", 400000), ("insurance", 100000), ("repairs_maintenance", 300000), ("power", 3000000), ("payroll", 250000), ("general_admin", 150000)],
    0.06, 0.0, 4228000.0, comp_extra={"power_reimbursement": 3150000.0})
n.p("Assumption: base-period power reimbursement is its own Rev_ip component and power cost is a fixed base opex line (B.5 power block).")
d["indexing"] = indexing(n, 68000000, date(2025, 5, 15), date(2025, 6, 30), 91, series("Other", "Other: Data Center", "national", "US", 20252), "Other: Data Center national (synthetic)")
write("datacenter_002", HDR.format(loan="datacenter_002", extra=""), n, d)

# ---------------------------------------------------------------- mall_001
n = Notes(); d = {"loan_id": "mall_001", "as_of": "2026-09-30"}
d["grid"] = grid_block(n)
rows, cohorts, total, occ, split = leased_rent_roll(n, [
    ("A100", "anchor", 100000, "6.00 x 100,000", 600000.0, (2034, 2)),
    ("I110", "inline", 40000, "35.00 x 40,000", 1400000.0, (2028, 1)),
    ("I120", "inline", 30000, "40.00 x 30,000", 1200000.0, (2029, 7)),
    ("F130", "food_court", 10000, "5.00 x 12 x 10,000", 600000.0, (2028, 4)),
    ("I140", "inline", 20000, "", 0.0, None)], 200000, 0.88)
d.update(suites=rows, cohorts=cohorts, total_annual_rent=total, occupancy=occ, vacant_split=split)
n.p("NRA 200,000 SF excludes 150,000 SF anchor-owned (information only).")
n.h("Recovery calibration (B.5), structure net")
eff = 1102500 / (1750000 * 0.90)
n.eq(f"RecOpex_hist = CAM 900,000 + taxes 700,000 + insurance 150,000 = 1,750,000; eff = 1,102,500 / (1,750,000 x 0.90) = {eff:.12f}")
rec_ip = 1750000 * occ * eff
n.eq(f"Recoveries_ip = 1,750,000 x {occ} x eff = {fmt(rec_ip)}")
d["recovery"] = {"structure": "net", "efficiency": eff, "recoveries_ip": rec_ip}
d["in_place"] = in_place(n, total, rec_ip, 200000.0, 0.01, 0.04,
    [("repairs_maintenance", 900000), ("real_estate_taxes", 700000), ("insurance", 150000), ("marketing", 60000), ("general_admin", 140000)],
    0.075, 0.0, 2900400.0)
n.p("Other income base = percentage_rent 120,000 + specialty leasing 80,000 = 200,000.")
d["indexing"] = indexing(n, 38000000, date(2024, 9, 30), date(2024, 9, 30), 92, series("Retail", "Retail: Mall", "national", "US", 20243), "Retail: Mall national (synthetic)")
write("mall_001", HDR.format(loan="mall_001", extra=""), n, d)
print("done")
