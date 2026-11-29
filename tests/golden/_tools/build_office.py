"""Golden regeneration tool (WP0; not a test, not engine code): assemble tests/golden/office_001/engine_input.json by the plan's ingest rules, and a
schema-valid, internally consistent (NOT engine-computed) sample_result.json.
Tornado rows in the sample are placeholder multiples of V_dcf, not engine re-runs."""
import csv, json, sys, yaml
from datetime import date
from avm.contracts import *
from avm.contracts.periods import expiry_months, months_between, quarter_bounds, restate

G0 = sys.argv[1]; OD = f"{G0}/office_001"
AS_OF = date(2026, 9, 30); AS = analysis_start_for(AS_OF)
LIB_FILE = "reference/assumptions/assumptions.csv"
lib = list(csv.DictReader(open(f"{G0}/_shared/assumptions.csv")))
cat = FieldCatalog.from_yaml_dict(yaml.safe_load(open(f"{G0}/_shared/field_catalog.yaml")))
resolved = []
def lib_row(field, ut=None, yi=None):
    for i, r in enumerate(lib, 1):
        if r["property_type"] == "office" and r["field"] == field and (r["unit_type"] or None) in (ut, None) and (not yi or r["year_index"] == str(yi)):
            if ut and r["unit_type"] == "" and any(x["property_type"] == "office" and x["field"] == field and x["unit_type"] == ut for x in lib):
                continue
            return i, AssumptionRow.model_validate(r)
    raise KeyError(field)
def S(field, ut=None, yi=None):
    i, row = lib_row(field, ut, yi)
    prov = Provenance(source_type="library", source_file=LIB_FILE, locator=f"assumptions.csv row {i + 1}", as_of=row.as_of,
                      source_quality=row.source_quality, resolution_level="type")
    entry = cat.fields[field]
    resolved.append(ResolvedAssumption(field=field, unit_type=ut, year_index=row.year_index, low=row.low, base=row.base, high=row.high,
        quality_score=3.0, direction=entry.direction, positioned=row.base, resolution_level="type", source=row.source,
        as_of=row.as_of, source_quality=row.source_quality, locator=f"assumptions.csv row {i + 1}"))
    return Sourced[float](value=row.base, unit=row.unit.value, prov=prov)
def sched(field): return GrowthSchedule(rates=(S(field, yi=1),))
uta = UnitTypeAssumptions(unit_type="office", market_rent=S("market_rent", "office"),
    **{f: S(f, "office") for f in ["renewal_probability", "downtime_months", "term_new_months", "term_renewal_months", "ti_new", "ti_renewal",
       "lc_new", "lc_renewal", "free_rent_new_months", "free_rent_renewal_months", "renewal_rent_adjustment", "in_place_escalation_pct",
       "lease_escalation_pct", "vacant_lease_up_months", "mtm_term_months"]})
assumptions = Assumptions(discount_rate=S("discount_rate"), going_in_cap_rate=S("going_in_cap_rate"), exit_cap_rate=S("exit_cap_rate"),
    selling_cost_pct=S("selling_cost_pct"), general_vacancy_pct=S("general_vacancy_pct"), credit_loss_pct=S("credit_loss_pct"),
    stabilized_occupancy=S("stabilized_occupancy"), mgmt_fee_pct=S("mgmt_fee_pct"), reserve_rate=S("reserve_rate"),
    market_rent_growth=sched("market_rent_growth"), opex_growth=sched("opex_growth"), tax_growth=sched("tax_growth"),
    unit_types={"office": uta}, resolved=tuple(resolved))

py = PropertyYaml.model_validate(yaml.safe_load(open(f"{OD}/property.yaml")))
prop = PropertyFacts(property_name=py.property_name, address=py.address, city=py.city, state=py.state, zip=py.zip, cbsa_code=py.cbsa_code,
    property_type=py.property_type, subtype=py.subtype, quality_score=py.quality_score, nra_sf=py.nra_sf, year_built=py.year_built,
    year_renovated=py.year_renovated, fiscal_year_end_month=py.fiscal_year_end_month)

RR_FILE = "batches/2026Q3/rent_roll/office_001.csv"
suites, cohorts_acc = [], {}
for i, r in enumerate(csv.DictReader(open(f"{OD}/rent_roll.csv"))):
    row = RentRollRow.model_validate(r)
    prov = Provenance(source_type="rent_roll", source_file=RR_FILE, locator=f"row {i + 2}", mapping_id="system.rent_roll.identity", mapping_version=1)
    if row.is_vacant:
        x, b = None, "VACANT"
    else:
        x = expiry_months(AS, row.lease_exp); b = "BEYOND" if x > 144 else -(-int(x) // 12) if x == int(x) else int(x // 12) + 1
    R = row.normalized_annual_rent()
    cid = f"{row.unit_type}|{b}"
    suites.append(SuiteRow(**row.model_dump(), annual_rent=R, months_to_expiry=x, bucket=b, cohort_id=cid, prov=prov))
    c = cohorts_acc.setdefault(cid, dict(cohort_id=cid, unit_type=row.unit_type, bucket=b, area=0.0, annual_rent=0.0, xa=0.0, ids=[]))
    c["area"] += row.area_sf; c["annual_rent"] += R; c["ids"].append(row.suite_id); c["xa"] += (x or 0.0) * row.area_sf
cohorts = tuple(Cohort(cohort_id=c["cohort_id"], unit_type=c["unit_type"], bucket=c["bucket"], area=c["area"], annual_rent=c["annual_rent"],
    months_to_expiry=None if c["bucket"] == "VACANT" else c["xa"] / c["area"], suite_ids=tuple(c["ids"])) for c in cohorts_acc.values())

OPS_FILE = "batches/2026Q3/operations/office_001.csv"
ops = [(i + 2, OperationsRow.model_validate(r)) for i, r in enumerate(csv.DictReader(open(f"{OD}/operations.csv")))]
t12 = [(i, o) for i, o in ops if o.period_start == date(2025, 10, 1)]
def oprov(i): return Provenance(source_type="operations", source_file=OPS_FILE, locator=f"row {i}", mapping_id="system.operations.identity", mapping_version=1)
gap = restatement_gap_months(date(2025, 10, 1), date(2026, 9, 30), AS)
gk = {"real_estate_taxes": "tax", "insurance": "insurance", "utilities": "utilities"}
opex = []
for i, o in t12:
    if o.section.value != "opex": continue
    key = gk.get(o.line_code.value, "opex")
    g1 = assumptions.growth(key).rate(1)
    fee = o.line_code.value == "management_fee"
    opex.append(OpexLine(code=o.line_code, label=o.line_label, base_amount=restate(o.amount, g1, gap), statement_amount=o.amount,
        gap_months=gap, recoverable=bool(o.recoverable), growth_key=key, variable_share=0.0,
        pct_of_egi=assumptions.mgmt_fee_pct.value if fee else None, prov=oprov(i)))
inc = []
for i, o in t12:
    if o.line_code.value == "parking":
        g1 = assumptions.growth("other_income").rate(1)
        inc.append(IncomeLine(code="parking", label=o.line_label, base_amount=restate(o.amount, g1, gap), statement_amount=o.amount,
            gap_months=gap, growth_key="other_income", prov=oprov(i)))
amt = {o.line_code.value: o.amount for _, o in t12}
base_period = BasePeriod(start=date(2025, 10, 1), end=date(2026, 9, 30), occupancy=0.80, noi=amt["noi"], egi=amt["egi"], total_opex=amt["total_opex"],
    source="trailing_12", fiscal_year_label=fiscal_year_label(date(2026, 9, 30), 9))
rec_opex = sum(o.amount for _, o in t12 if o.recoverable)
recovery = RecoveryCalibration(structure="base_year", efficiency=amt["expense_reimbursement"] / (rec_opex * 0.80), source="operating_statement",
    reimb_hist=amt["expense_reimbursement"], rec_opex_hist=rec_opex, occ_hist=0.80, prov=derived_prov("operations.expense_reimbursement", "operations.recoverable_opex", "operations.occupancy_pct"))
cap_items = tuple(CapitalItem(date=c.date, amount=c.amount, description=c.description,
    prov=Provenance(source_type="property_yaml", source_file="properties/office_001/property.yaml", locator="capital_items[0]")) for c in py.capital_items)

ex = AppraisalExtract.model_validate(json.load(open(f"{OD}/appraisal_extract.json")))
rr = Sourced[float](value=ex.base_rent.value + ex.recoveries.value, unit="usd", prov=derived_prov("appraisal.base_rent", "appraisal.recoveries"))
orig = Origination(value=ex.value_as_is, date=ex.effective_date.value, noi=ex.noi, noi_basis=ex.noi_basis, cap_rate=ex.cap_rate, occupancy=ex.occupancy,
    quantity=ex.nra_sf.value, rent_and_recoveries_net=rr, base_rent=ex.base_rent, recoveries=ex.recoveries, other_income=ex.other_income,
    egi=ex.egi, vacancy_pct=ex.vacancy_pct, total_opex=ex.total_opex, discount_rate=ex.discount_rate, exit_cap_rate=ex.exit_cap_rate)

nc = [NcreifRow.model_validate(r) for r in csv.DictReader(open(f"{G0}/_shared/ncreif_series.csv"))]
def series(gl, gc, rank, desc):
    rows = sorted([r for r in nc if r.property_type == "Office" and r.geo_level.value == gl and r.geo_code == gc and 20243 <= r.yyyyq <= 20263], key=lambda r: r.yyyyq)
    return IndexSeries(vintage="2026Q3", cut=NcreifCut(property_type="Office", geo_level=gl, geo_code=gc, cbsa_vintage="2020", level_rank=rank, description=desc),
        quarters=tuple(r.yyyyq for r in rows), income_return=tuple(r.income_return for r in rows), capital_return=tuple(r.capital_return for r in rows),
        price_change=tuple(r.price_change for r in rows), cap_rate=tuple(r.cap_rate for r in rows),
        prop_count=tuple(r.prop_count for r in rows), last_published=20263,
        prov=Provenance(source_type="ncreif", source_file="reference/ncreif/ncreif_series.csv", resolution_level=desc, as_of=date(2026, 9, 30)))
nat = series("national", "US", 6, "Office national")
ser = series("cbsa", "99901", 1, "Office x CBSAorDiv 99901").model_copy(update={"fallbacks": (nat,)})
ser = IndexSeries.model_validate(ser.model_dump())

inp = EngineInput(loan_id="office_001", as_of=AS_OF, analysis_start=AS, property=prop, settings=Config().settings(), cohorts=cohorts,
    rent_roll=tuple(suites), assumptions=assumptions, opex_lines=tuple(opex), other_income_lines=tuple(inc), base_period=base_period,
    recovery=recovery, capital_items=cap_items, origination=orig, ncreif=ser, weights=dict(DEFAULT_WEIGHTS[PropertyType.OFFICE]),
    loan=LoanFacts(servicer="golden_servicer", current_balance=6900000, maturity_date=date(2034, 9, 15), origination_loan_amount=7150000),
    input_flags=(ValidationFlag(rule_code="V-IN-14", severity="info", message="In-place escalation from library default (no escalation data)",
                                field="assumptions.unit_types.office.in_place_escalation_pct", loan_id="office_001"),))
open(f"{OD}/engine_input.json", "w").write(inp.model_dump_json(indent=2) + "\n")
print("input_hash", inp.input_hash)

# ======================= sample_result.json (crude, self-consistent, NOT engine output) =======================
hc = json.load(open(f"{OD}/expected_hand_calc.json"))
grid = Grid.build("annual", 10, AS); K, N, m = grid.k, grid.n, grid.m
def ov(a, b, t): return max(0.0, min(b, t * m) - max(a, (t - 1) * m))
g = lambda y, r=0.03: (1 + r) ** (y - 1)
MR = 32.0; p = 0.65; d_b = (1 - p) * 9; T_b = p * 60 + (1 - p) * 84; fr_b = p * 3 + (1 - p) * 6; ti_b = p * 20 + (1 - p) * 60; lcb = p * 0.03 + (1 - p) * 0.06
base, free, tv, ti, lc, occ_ip, occ_r = ([0.0] * K for _ in range(7))
roll = []
for c in cohorts:
    if c.bucket == "VACANT":
        A_lu = 5000.0
        for t in range(1, K + 1):
            tv[t - 1] += 5000 * MR * g(t) / 12 * m
        prev_x, gen, first = 0.0, 1, True
        while True:
            s1 = 6.0 if first else prev_x + d_b
            if s1 >= K * m: break
            Tg = 84.0 if first else T_b; frg = 6.0 if first else fr_b; tig = 60.0 if first else ti_b; lcg = 0.06 if first else lcb
            x1 = s1 + Tg; tp = int(s1 // 12) + 1; S1 = MR * g(int(prev_x // 12) + 1)
            for t in range(1, K + 1):
                base[t - 1] += A_lu * S1 / 12 * ov(s1, x1, t); free[t - 1] += A_lu * S1 / 12 * ov(s1, s1 + frg, t)
                tv[t - 1] += A_lu * MR * g(t) / 12 * ov(prev_x, s1, t); occ_r[t - 1] += A_lu * ov(s1, x1, t) / (m * 50000)
            TI = A_lu * tig; LC = A_lu * S1 * Tg / 12 * lcg; ti[tp - 1] += TI; lc[tp - 1] += LC
            roll.append(RolloverRow(cohort_id=c.cohort_id, unit_type="office", bucket="VACANT", generation=gen, area=A_lu, start_month=s1, expiry_month=x1,
                start_rent=S1, renewal_prob=0.0 if first else p, ti=TI, lc=LC, downtime_months=s1 - prev_x, term_months=Tg, free_rent_months=frg, booked_period=tp))
            prev_x, gen, first = x1, gen + 1, False
        continue
    x0 = 1e9 if c.bucket == "BEYOND" else c.months_to_expiry
    roll.append(RolloverRow(cohort_id=c.cohort_id, unit_type="office", bucket=c.bucket, generation=0, area=c.area, start_month=0.0,
        expiry_month=None if c.bucket == "BEYOND" else x0, start_rent=c.annual_rent / c.area, renewal_prob=p))
    for t in range(1, K + 1):
        base[t - 1] += c.annual_rent / 12 * 1.025 ** (grid.year(t) - 1) * ov(0, x0, t); occ_ip[t - 1] += c.area * ov(0, x0, t) / (m * 50000)
    if c.bucket != "BEYOND":
        prev_x, gen = x0, 1
        while prev_x + d_b < K * m:
            s1 = prev_x + d_b; x1 = s1 + T_b; S1 = MR * g(int(prev_x // 12) + 1)
            for t in range(1, K + 1):
                base[t - 1] += c.area * S1 / 12 * ov(s1, x1, t); free[t - 1] += c.area * S1 / 12 * ov(s1, s1 + fr_b, t)
                tv[t - 1] += c.area * MR * g(t) / 12 * ov(prev_x, s1, t); occ_r[t - 1] += c.area * ov(s1, x1, t) / (m * 50000)
            tp = int(s1 // 12) + 1; TI = c.area * ti_b; LC = c.area * S1 * T_b / 12 * lcb
            ti[tp - 1] += TI; lc[tp - 1] += LC
            roll.append(RolloverRow(cohort_id=c.cohort_id, unit_type="office", bucket=c.bucket, generation=gen, area=c.area, start_month=s1, expiry_month=x1,
                start_rent=S1, renewal_prob=p, ti=TI, lc=LC, downtime_months=d_b, term_months=T_b, free_rent_months=fr_b, booked_period=tp))
            prev_x, gen = x1, gen + 1
occ = [a + b for a, b in zip(occ_ip, occ_r)]
opl = {o.code.value: o for o in opex if o.pct_of_egi is None}
gr = {"tax": 0.02}
opex_lines = {f"opex.{k}": [o.base_amount * g(t, gr.get(o.growth_key.value, 0.03)) for t in range(1, K + 1)] for k, o in opl.items()}
rec_pool = [sum(opex_lines[f"opex.{k}"][t] for k, o in opl.items() if o.recoverable) for t in range(K)]
recov = [max(0.0, rec_pool[t] - 360000) * occ[t] for t in range(K)]
park = [61800 * g(t) for t in range(1, K + 1)]
pot = [b + v for b, v in zip(base, tv)]
basis = [pot[t] + recov[t] + park[t] for t in range(K)]
gv = [max(0.0, 0.05 * basis[t] - tv[t]) for t in range(K)]
cl = [0.01 * (basis[t] - tv[t]) for t in range(K)]
egi = [base[t] - free[t] + recov[t] + park[t] - gv[t] - cl[t] for t in range(K)]
fee = [0.03 * e for e in egi]
tot = [sum(opex_lines[k][t] for k in opex_lines) + fee[t] for t in range(K)]
noi = [egi[t] - tot[t] for t in range(K)]
res = [0.25 * 50000 * g(t) for t in range(1, K + 1)]
capi = [150000.0] + [0.0] * (K - 1)
cf = [noi[t] - ti[t] - lc[t] - res[t] - capi[t] for t in range(K)]
r, xc, sc = 0.08, 0.07, 0.02
def dcf(r, xc):
    dfs = [(1 + r) ** -t for t in range(1, N + 1)]
    pvc = sum(cf[t] * dfs[t] for t in range(N)); tvg = noi[N] / xc; tvn = tvg * (1 - sc); pvt = tvn * (1 + r) ** -N
    return dfs, pvc, tvg, tvn, pvt, pvc + pvt
dfs, pvc, tvg, tvn, pvt, vd = dcf(r, xc)
df_line = dfs + [0.0]; pv_line = [cf[t] * df_line[t] for t in range(K)]
lines = {"potential_rent": pot, "turnover_vacancy": tv, "base_rent": base, "free_rent": free, "recoveries": recov, "other_income.parking": park,
         "general_vacancy": gv, "credit_loss": cl, "egi": egi, **opex_lines, "management_fee": fee, "total_opex": tot, "recoverable_opex": rec_pool,
         "noi": noi, "ti": ti, "lc": lc, "reserves": res, "capital_items": capi, "cash_flow": cf, "occupancy": occ, "occ_in_place": occ_ip,
         "occ_rolled": occ_r, "discount_factor": df_line, "pv": pv_line}
schedule = Schedule(periods=tuple(SchedulePeriod(t=pp.t, start=pp.start, end=pp.end, year=pp.year) for pp in grid.periods),
                    lines={k: tuple(v) for k, v in lines.items()})
dres = DcfResult(discount_rate=r, exit_cap=xc, selling_cost=sc, noi_terminal=noi[N], tv_gross=tvg, tv_net=tvn, pv_terminal=pvt, pv_cash_flows=pvc,
                 value=vd, terminal_share=pvt / vd, implied_going_in_cap=noi[0] / vd, timing="end", delta=1.0, hold_periods=N,
                 discount_factors=tuple(dfs), pv=tuple(pv_line[:N]))
ip = hc["in_place"]
inplace = InPlaceResult(rev_components=ip["rev_components"], rev_in_place=ip["rev_in_place"], credit_loss=ip["credit_loss"], management_fee=ip["management_fee"],
    fixed_opex=ip["fixed_opex"], noi_in_place=ip["noi_in_place"], noi_t12=ip["noi_t12"], cap_rate=ip["cap_rate"], cap_source="library",
    cap_deduct=ip["cap_deduct"], value=ip["value"], occupancy=0.8, quantity=50000, other_income_base=60000)
ix = hc["indexing"]; q = ser
idx = IndexResult(v0=11000000, d0=date(2024, 8, 15), cut=q.cut, quarters=q.quarters, a_q=q.capital_return, income_q=q.income_return,
    w0=ix["w0"], w1=ix["w1"], A=ix["A"], I=0.0, value_market=ix["value_market"], value=ix["value"])
Iv = (1 + q.income_return[0]) ** ix["w0"]
for v in q.income_return[1:]: Iv *= 1 + v
idx = idx.model_copy(update={"I": Iv - 1}); idx = IndexResult.model_validate(idx.model_dump())
# reconciliation
vals = {"dcf": (vd, dcf(r + .005, xc + .005)[-1], dcf(r - .005, xc - .005)[-1]),
        "cap": (ip["value"], ip["noi_t12"] / (0.065 + .005) - 150000, ip["noi_t12"] / (0.065 - .005) - 150000)}
yrs = (AS_OF - date(2024, 8, 15)).days / 365.25; sig = min(0.25, 0.05 + 0.02 * yrs)
vals["index"] = (ix["value"], ix["value"] * (1 - sig), ix["value"] * (1 + sig))
w0 = {a.value: w for a, w in DEFAULT_WEIGHTS[PropertyType.OFFICE].items()}  # 30/40/30 (user, 2026-11-28)
V = sum(w0[k] * vals[k][0] for k in vals); lo = min(sum(w0[k] * vals[k][1] for k in vals), V * 0.95); hi = max(sum(w0[k] * vals[k][2] for k in vals), V * 1.05)
recon = ReconResult(approaches=tuple(ReconApproach(approach=k, value=v[0], low=v[1], high=v[2], base_weight=w0[k], confidence=1.0, weight=w0[k]) for k, v in vals.items()),
    value=V, low=lo, high=hi, value_rounded=float(round(V, -3)), dispersion=(max(v[0] for v in vals.values()) - min(v[0] for v in vals.values())) / V)
# bridge
Q = 50000; V0 = 11000000
s0 = BridgeState(occ=0.85, rev_occ=1320000 / (0.85 * Q), other=55000, opex=660000, cap=715000 / V0, quantity=Q)
s1 = BridgeState(occ=0.8, rev_occ=(ip["rev_in_place"] - ip["credit_loss"] - 60000) / (0.8 * Q), other=60000, opex=ip["fixed_opex"] + ip["management_fee"], cap=ip["noi_in_place"] / V, quantity=Q)
F = lambda o, rv, ot, op, c: (o * Q * rv + ot - op) / c
dcap = q.cap_rate[-1] - q.cap_rate[0]
seq = [F(s1.occ, s0.rev_occ, s0.other, s0.opex, s0.cap), F(s1.occ, s1.rev_occ, s0.other, s0.opex, s0.cap), F(s1.occ, s1.rev_occ, s1.other, s0.opex, s0.cap),
       F(s1.occ, s1.rev_occ, s1.other, s1.opex, s0.cap), F(s1.occ, s1.rev_occ, s1.other, s1.opex, s0.cap + dcap)]
amts = [seq[0] - V0] + [seq[i] - seq[i - 1] for i in range(1, 5)]; amts.append(V - V0 - sum(amts))
rnd = [float(round(a)) for a in amts[:5]]; rnd.append(float(round(V) - round(V0) - sum(rnd)))
labels = ["Occupancy", "Rent and recoveries per occupied unit", "Other income", "Operating expenses", "Market cap-rate movement", "Property-specific yield and reconciliation (closure)"]
cum = 0.0; steps = []
for i, (a, ar) in enumerate(zip(amts, rnd)):
    cum += a; steps.append(BridgeStep(n=i + 1, label=labels[i], amount=a, amount_rounded=ar, cumulative=cum))
bridge = BridgeResult(mode="full", steps=tuple(steps), v0=V0, v1=V, check=sum(rnd) - (round(V) - round(V0)), state0=s0, state1=s1, dcap_ncreif=dcap)
# sensitivities
steps_bp = (-0.005, -0.0025, 0.0, 0.0025, 0.005)
dg = SensitivityGrid(row_label="discount_rate", col_label="exit_cap", row_values=tuple(r + s for s in steps_bp), col_values=tuple(xc + s for s in steps_bp),
    values=tuple(tuple(dcf(r + a, xc + b)[-1] for b in steps_bp) for a in steps_bp))
nf = (-0.10, -0.05, 0.0, 0.05, 0.10)
cg = SensitivityGrid(row_label="cap_rate", col_label="noi_change", row_values=tuple(0.065 + s for s in steps_bp), col_values=nf,
    values=tuple(tuple(ip["noi_t12"] * (1 + b) / (0.065 + a) - 150000 for b in nf) for a in steps_bp))
A_pc = (1 + q.price_change[0]) ** ix["w0"]
for v in q.price_change[1:]: A_pc *= 1 + v
torn = tuple(TornadoRow(driver=drv, case=case, value_dcf=vd * f, value=V * (1 + (f - 1) * 0.5), delta_dcf=vd * (f - 1), delta_value=V * (f - 1) * 0.5)
    for drv, case, f in [("market_rent", "-10%", 0.93), ("market_rent", "+10%", 1.07), ("renewal_probability", "-0.10", 0.985),
                         ("renewal_probability", "+0.10", 1.015), ("in_place_escalation", "g_ip = 0", 0.97)])
sens = Sensitivities(dcf_grid=dg, cap_grid=cg, tornado=torn, index_alt=(IndexAltRow(label="price_change basis", value=V0 * A_pc, cut=q.cut.description),))
result = EngineResult(meta=RunMeta(loan_id="office_001", as_of=AS_OF, engine_version="0.1.0-sample-not-engine", input_hash=inp.input_hash, status="OK"),
    inputs=inp, schedule=schedule, rollover=tuple(roll), dcf=dres, in_place=inplace, indexing=idx, reconciliation=recon, bridge=bridge,
    sensitivities=sens, flags=inp.input_flags)
open(f"{OD}/sample_result.json", "w").write(result.model_dump_json(indent=2) + "\n")
print("V_dcf", round(vd), "V_cap", round(ip["value"]), "V_idx", round(ix["value"]), "V", round(V), "check", bridge.check)
