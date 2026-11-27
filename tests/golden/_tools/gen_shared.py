"""Golden regeneration tool (WP0; not a test, not engine code): writes tests/golden/_shared/{assumptions.csv,ncreif_series.csv}. Synthetic values only."""
import csv, sys
root = sys.argv[1]
AS_OF = "2026-06-30"; SRC = "golden synthetic library (not market data)"; SQ = 3
rows = []
def add(pt, field, base, unit, low=None, high=None, ut=None, yi=None):
    r6 = lambda v: v if v is None else round(v, 6)
    low, base, high = r6(low), r6(base), r6(high)
    rows.append(dict(property_type=pt, subtype="", cbsa_code="", state="", unit_type=ut or "", quality="",
                     field=field, year_index=yi or "", low="" if low is None else low, base=base,
                     high="" if high is None else high, unit=unit, source=SRC, as_of=AS_OF, source_quality=SQ, notes=""))
def common(pt, dr, gic, ec, sell, gv, cl, occ, og, tg, fee, res, res_unit, mrg):
    add(pt, "discount_rate", dr, "rate", dr - 0.005, dr + 0.01)
    add(pt, "going_in_cap_rate", gic, "rate", gic - 0.005, gic + 0.01)
    add(pt, "exit_cap_rate", ec, "rate", ec - 0.005, ec + 0.01)
    add(pt, "selling_cost_pct", sell, "rate")
    add(pt, "general_vacancy_pct", gv, "rate")
    add(pt, "credit_loss_pct", cl, "rate")
    add(pt, "stabilized_occupancy", occ, "share")
    add(pt, "opex_growth", og, "rate", yi=1)
    add(pt, "tax_growth", tg, "rate", yi=1)
    add(pt, "mgmt_fee_pct", fee, "rate")
    add(pt, "reserve_rate", res, res_unit)
    add(pt, "market_rent_growth", mrg, "rate", yi=1)
def leasing(pt, p, d, tn, tr, tin, tir, lcn, lcr, frn, frr, gip, gnew, ut=None):
    for f, v, u in [("renewal_probability", p, "share"), ("downtime_months", d, "months"),
                    ("term_new_months", tn, "months"), ("term_renewal_months", tr, "months"),
                    ("ti_new", tin, "usd_psf"), ("ti_renewal", tir, "usd_psf"),
                    ("lc_new", lcn, "share"), ("lc_renewal", lcr, "share"),
                    ("free_rent_new_months", frn, "months"), ("free_rent_renewal_months", frr, "months"),
                    ("renewal_rent_adjustment", 0.0, "rate"),
                    ("in_place_escalation_pct", gip, "rate"), ("lease_escalation_pct", gnew, "rate"),
                    ("vacant_lease_up_months", 12, "months"), ("mtm_term_months", 6, "months")]:
        if ut and f in ("renewal_rent_adjustment", "vacant_lease_up_months", "mtm_term_months", "in_place_escalation_pct", "lease_escalation_pct"):
            continue
        add(pt, f, v, u, ut=ut)

common("office", 0.08, 0.065, 0.07, 0.02, 0.05, 0.01, 0.90, 0.03, 0.02, 0.03, 0.25, "usd_psf", 0.03)
add("office", "market_rent", 32.0, "usd_psf_year", 28.0, 36.0, ut="office")
leasing("office", 0.65, 9, 84, 60, 60, 20, 0.06, 0.03, 6, 3, 0.025, 0.025)

common("multifamily", 0.07, 0.055, 0.06, 0.02, 0.05, 0.01, 0.94, 0.03, 0.02, 0.03, 300, "usd_unit", 0.03)
add("multifamily", "market_rent", 1550, "usd_unit_month", 1450, 1650, ut="1br")
add("multifamily", "market_rent", 2100, "usd_unit_month", 1950, 2250, ut="2br")
for f, v, u in [("ltl_burnoff_months", 12, "months"), ("stab_months", 12, "months"), ("concession_pct", 0.01, "rate"),
                ("turnover_rate", 0.50, "rate"), ("turn_cost_per_unit", 1200, "usd_unit")]:
    add("multifamily", f, v, u)

common("self_storage", 0.075, 0.0575, 0.0625, 0.02, 0.05, 0.01, 0.90, 0.03, 0.02, 0.06, 0.15, "usd_psf", 0.03)
add("self_storage", "market_rent", 130, "usd_unit_month", 120, 140, ut="cc_small")
add("self_storage", "market_rent", 190, "usd_unit_month", 175, 205, ut="du_large")
for f, v, u in [("moveout_monthly", 0.06, "rate"), ("ecri_annual", 0.08, "rate"), ("move_in_discount", 0.10, "rate"),
                ("stab_months", 18, "months"), ("anc_pct", 0.05, "rate")]:
    add("self_storage", f, v, u)

common("seniors", 0.085, 0.07, 0.075, 0.025, 0.05, 0.01, 0.88, 0.035, 0.02, 0.05, 400, "usd_unit", 0.035)
add("seniors", "rate_growth", 0.035, "rate", yi=1)
for ut, v in [("il", 3600), ("al", 5600), ("mc", 7600)]:
    add("seniors", "market_rent", v, "usd_unit_month", v - 200, v + 200, ut=ut)
for f, v, u in [("care_pct", 0.10, "rate"), ("turnover_rate", 0.40, "rate"), ("stab_months", 24, "months"),
                ("fee_per_move_in", 3000, "usd_unit"), ("variable_share_default", 0.45, "share")]:
    add("seniors", f, v, u)

# data center (2026-11-21, user: "The data center assumption library should be in square feet"): every rate is per
# SF of NRA (no per-kW rows); invented synthetic numbers, not market data.
common("data_center", 0.08, 0.06, 0.065, 0.02, 0.03, 0.01, 0.92, 0.03, 0.02, 0.02, 1.35, "usd_psf", 0.03)
add("data_center", "market_rent", 60.0, "usd_psf_year", 54.0, 66.0, ut="wholesale")
add("data_center", "market_rent", 80.0, "usd_psf_year", 72.0, 88.0, ut="colo")
add("data_center", "market_rent", 15.0, "usd_psf_year", 13.0, 17.0, ut="powered_shell")
leasing("data_center", 0.80, 6, 84, 60, 5.0, 0, 0.04, 0.02, 0, 0, 0.025, 0.025)

common("mall", 0.09, 0.075, 0.08, 0.02, 0.10, 0.01, 0.88, 0.03, 0.02, 0.04, 0.50, "usd_psf", 0.02)
add("mall", "market_rent", 6.0, "usd_psf_year", 5.0, 7.0, ut="anchor")
add("mall", "market_rent", 38.0, "usd_psf_year", 32.0, 44.0, ut="inline")
add("mall", "market_rent", 60.0, "usd_psf_year", 50.0, 70.0, ut="food_court")
leasing("mall", 0.60, 12, 60, 60, 40, 10, 0.06, 0.03, 6, 3, 0.025, 0.025)
leasing("mall", 0.80, 12, 120, 120, 15, 0, 0.06, 0.03, 6, 3, 0.025, 0.025, ut="anchor")
add("mall", "occupancy_cost_ceiling", 0.15, "share")
add("mall", "sales_psf", 450, "usd_psf_year")

cols = ["property_type","subtype","cbsa_code","state","unit_type","quality","field","year_index","low","base","high","unit","source","as_of","source_quality","notes"]
with open(f"{root}/assumptions.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n"); w.writeheader(); w.writerows(rows)

# NCREIF: invented series by simple formulas. Quarters 20241..20263.
Q = [20241,20242,20243,20244,20251,20252,20253,20254,20261,20262,20263]
office_cap = [0.002,-0.001,0.004,-0.002,0.003,0.001,0.000,0.002,0.005,0.003,0.004]
office_caprate = [0.0650,0.0652,0.0655,0.0657,0.0660,0.0658,0.0656,0.0655,0.0653,0.0651,0.0650]
cuts = [  # (type, subtype, geo_level, geo_code, cap_shift, noi_shift (unused: NOI growth removed), caprate_base, inc, count)
    ("Office", "", "cbsa", "99901", 0.0, 0.0, None, 0.0125, 25),
    ("Office", "", "national", "US", -0.001, -0.001, 0.0670, 0.0120, 400),
    ("Residential", "Residential: Apartment", "national", "US", 0.001, 0.0, 0.0500, 0.0105, 900),
    ("Self Storage", "", "national", "US", 0.0015, 0.001, 0.0540, 0.0130, 120),
    ("Seniors Housing", "", "national", "US", 0.0005, 0.002, 0.0650, 0.0150, 60),
    ("Other", "Other: Data Center", "national", "US", 0.002, 0.0015, 0.0560, 0.0135, 22),
    ("Retail", "Retail: Mall", "national", "US", -0.002, -0.0005, 0.0700, 0.0160, 35),
]
out = []
for (pt, st, gl, gc, cs, ns, crb, inc, cnt) in cuts:
    for i, q in enumerate(Q):
        cap = round(office_cap[i] + cs, 6)
        cr = office_caprate[i] if crb is None else round(crb + 0.0001 * (i % 3), 6)
        pc = round(cap + 0.0015, 6)
        out.append(dict(vintage="2026Q3", yyyyq=q, property_type=pt, property_subtype=st, geo_level=gl, geo_code=gc,
                        cbsa_vintage="2020", income_return=inc, capital_return=cap, price_change=pc,
                        total_return=round(inc + cap, 6), cap_rate=cr, prop_count=cnt))
cols = ["vintage","yyyyq","property_type","property_subtype","geo_level","geo_code","cbsa_vintage","income_return","capital_return","price_change","total_return","cap_rate","prop_count"]
with open(f"{root}/ncreif_series.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n"); w.writeheader(); w.writerows(out)
print(len(rows), len(out))
