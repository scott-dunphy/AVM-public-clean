"""Golden regeneration tool (WP0; not a test, not engine code): writes tests/golden/<loan>/appraisal_extract.json (synthetic, reviewed)."""
import hashlib, json, sys
root = sys.argv[1]
def S(value, unit, page, quote=None):
    return {"value": value, "unit": unit, "prov": {
        "source_type": "appraisal", "source_file": "origination/appraisal.pdf", "locator": f"page {page}",
        "raw_text": quote, "extracted_by": "manual", "ai_extracted": False,
        "reviewed_by": "golden_reviewer", "reviewed_at": "2026-10-15"}}
def ex(loan, eff, value, cap, noi, basis, egi, base, rec, oth, vac, opex, recopex, occ, mr, nra, dr=None, ec=None):
    d = {"status": "reviewed", "reviewed_by": "golden_reviewer", "reviewed_at": "2026-10-15",
         "appraisal_sha256": hashlib.sha256(f"synthetic appraisal {loan}".encode()).hexdigest(),
         "effective_date": S(eff, "date", 1, f"effective date {eff}"),
         "appraiser": S("Synthetic Valuation Partners (fictitious)", "text", 1),
         "value_as_is": S(value, "usd", 3, f"As-is market value ${value:,.0f}"),
         "cap_rate": S(cap, "rate", 52), "noi": S(noi, "usd", 52), "noi_basis": basis,
         "egi": S(egi, "usd", 50), "base_rent": S(base, "usd", 50),
         "recoveries": None if rec is None else S(rec, "usd", 50),
         "other_income": S(oth, "usd", 50), "vacancy_pct": S(vac, "rate", 48),
         "total_opex": S(opex, "usd", 51),
         "recoverable_opex": None if recopex is None else S(recopex, "usd", 51),
         "occupancy": S(occ, "share", 12),
         "market_rent": [{"unit_type": u, "rent": S(r, unit, 40)} for u, r, unit in mr],
         "market_rent_growth": S(0.03, "rate", 44), "nra_sf": S(nra, "sf", 10)}
    if dr is not None: d["discount_rate"] = S(dr, "rate", 60)
    if ec is not None: d["exit_cap_rate"] = S(ec, "rate", 60)
    with open(f"{root}/{loan}/appraisal_extract.json", "w") as f:
        json.dump(d, f, indent=2); f.write("\n")
ex("office_001", "2024-08-15", 11000000, 0.065, 715000, "in_place", 1375000, 1150000, 170000, 55000, 0.15, 660000, 560000, 0.85, [("office", 30.0, "usd_psf_year")], 50000, 0.0775, 0.07)
ex("multifamily_001", "2024-11-20", 20000000, 0.055, 1100000, "in_place", 1880000, 1790000, None, 90000, 0.05, 780000, None, 0.95, [("1br", 1500, "usd_unit_month"), ("2br", 2050, "usd_unit_month")], 87000)
ex("storage_001", "2025-02-10", 4800000, 0.0575, 276000, "in_place", 446000, 424000, None, 22000, 0.12, 170000, None, 0.88, [("cc_small", 125, "usd_unit_month"), ("du_large", 195, "usd_unit_month")], 45000)
ex("seniors_001", "2024-07-31", 26000000, 0.07, 1820000, "in_place", 6600000, 6050000, None, 550000, 0.14, 4780000, None, 0.86, [("il", 3450, "usd_unit_month"), ("al", 5400, "usd_unit_month"), ("mc", 7400, "usd_unit_month")], 81000)
ex("datacenter_002", "2025-05-15", 68000000, 0.06, 4080000, "in_place", 8280000, 4800000, 430000, 3050000, 0.40, 4200000, 780000, 0.60, [("wholesale", 58, "usd_psf_year"), ("colo", 78, "usd_psf_year")], 120000)
ex("mall_001", "2024-09-30", 38000000, 0.075, 2850000, "in_place", 5000000, 3750000, 1060000, 190000, 0.12, 2150000, 1700000, 0.88, [("anchor", 6.0, "usd_psf_year"), ("inline", 37.0, "usd_psf_year"), ("food_court", 58.0, "usd_psf_year")], 200000)
print("ok")
