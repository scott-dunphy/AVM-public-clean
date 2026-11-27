# office_001: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/office_001_expected.json`; nothing here is an engine output.

`engine_input.json` is the assembled EngineInput (WP5 must rebuild it exactly). `sample_result.json` is a schema-valid
EngineResult with internally consistent but **not engine-computed** numbers (built by a throwaway script, for WP7a only).

## engine_input.json assembly recipe (what WP5 must reproduce exactly)

Regenerate with `PYTHONPATH=. .venv/bin/python tests/golden/_tools/build_office.py tests/golden`
(it also rewrites `sample_result.json`). Blocks and owners:

| Block | Produced by | Rule used here |
|---|---|---|
| `assumptions` | WP4 `library.resolve` | Type-level office rows of `_shared/assumptions.csv` (resolution_level `type`); quality 3 so positioned = base; rows with blank `unit_type` apply to unit type `office`, `market_rent` from the `office` row; growth fields become one-element `GrowthSchedule`s; `resolved[]` lists every field used, in resolution order |
| `ncreif` | WP4 `ncreif.series_for` | Office x CBSA `99901` (level_rank 1, prop_count 25 >= 20) for quarters 20243..20263; one fallback = Office national (level_rank 6) |
| everything else | WP5 `assemble.build_engine_input` | as below |

- Dates: `as_of` 2026-09-30 (manifest), `analysis_start = analysis_start_for(as_of)` = 2026-10-01; `settings = Config().settings()`.
- Cohorts: `months_to_expiry = expiry_months(analysis_start, lease_exp)`; bucket `ceil(x/12)`, `BEYOND` if `x > 132`;
  `cohort_id = "{unit_type}|{bucket}"`; cohorts in first-appearance order of the rent roll; `suite_ids` in rent-roll order.
- `rent_roll`: every row echoed as `SuiteRow` with `annual_rent = normalized_annual_rent()`, provenance
  `source_type rent_roll`, `source_file "batches/2026Q3/rent_roll/office_001.csv"` (the golden file plays that role),
  `locator "row n"` (header = row 1), `mapping_id "system.rent_roll.identity"`, `mapping_version 1`
  (canonical-header identity mapping, E.1).
- Base period: T-12 2025-10-01..2026-09-30 (`trailing_12`), occupancy 0.80, `fiscal_year_label` 2026 (FYE month 9).
- Opex lines: T-12 opex rows in file order; growth key `real_estate_taxes -> tax`, `insurance -> insurance`,
  `utilities -> utilities`, all others `opex`; `gap = restatement_gap_months(...) = 12`;
  `base_amount = restate(statement, Assumptions.growth(key).rate(1), gap)` (contracts helper; exact float expression);
  `variable_share 0`; management fee: `pct_of_egi = mgmt_fee_pct` (0.03), not recoverable; provenance as rent roll
  but `batches/2026Q3/operations/office_001.csv`, `system.operations.identity`.
- Other income: `parking`, growth key `other_income` (falls back to market_rent_growth), restated the same way.
- Recovery: `efficiency = reimb_hist / (rec_opex_hist * occ_hist)` = 192000 / (600000 * 0.80); structure `base_year`
  (property.yaml); source `operating_statement`; `prov = derived_prov("operations.expense_reimbursement",
  "operations.recoverable_opex", "operations.occupancy_pct")`.
- Capital items from property.yaml (`locator "capital_items[0]"`); origination from the reviewed extract, with
  `rent_and_recoveries_net = base_rent + recoveries` (`derived_prov("appraisal.base_rent", "appraisal.recoveries")`).
- `weights = DEFAULT_WEIGHTS[office]`; `confidence` all 1.0; `confidence_deductions` and `overrides` empty;
  `loan` from loans.csv plus property.yaml origination loan amount; `input_flags` = one V-IN-14 info flag.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Growth index G (B.1), market_rent_growth schedule [0.03] (last value held)

    G(t) = prod_{k=2..y(t)} (1 + 0.03) = 1.03^(y-1): y1=1.0000000000, y2=1.0300000000, y3=1.0609000000, y4=1.0927270000, y5=1.1255088100, y6=1.1592740743, y7=1.1940522965, y8=1.2298738654, y9=1.2667700814, y10=1.3047731838, y11=1.3439163793
    quarterly grid: G(t=4) = 1.0 (year 1), G(t=5) = 1.03 (year 2)

## Rent roll normalisation (C.2) and cohorts (B.2)

Expiry month x = months from 2026-10-01 to the day after lease_exp; bucket = ceil(x/12), BEYOND if x > 132. Quantity unit: SF.
    S100 (office): R = 30.00 x 20,000 = 600,000.00; x = 30; bucket 3
    S200 (office): R = 40,000 x 12 = 480,000.00; x = 60; bucket 5
    S300 (office): R = 2.50 x 12 x 5,000 = 150,000.00; x = 147; bucket BEYOND
    S400 VACANT 10,000 SF (office)
    Total in-place annual rent = 1,230,000.00; occupied 40,000 / 50,000 = occupancy 0.800000

## Vacant split (B.2, rollover.split_vacant)

    A_leaseup = clip(max(0, occ* x NRA - A_occupied), vacant) = clip(max(0, 0.9 x 50,000 - 40,000), 10,000) = 5,000.00
    A_structural = 10,000 - 5,000.00 = 5,000.00

## Recovery calibration (B.5), structure base_year

    RecOpex_hist = taxes 300,000 + insurance 50,000 + utilities 150,000 + R&M 100,000 = 600,000
    eff = Reimb_hist / (RecOpex_hist x occ_hist) = 192,000 / (600,000 x 0.80) = 0.4
    Stop_0 = RecOpex_base x (1 - eff) = 600,000 x 0.6 = 360,000.00
    Recoveries_ip = max(0, RecOpex_base - Stop_0) x occ = 240,000.00 x 0.8 = 192,000.00

## Year-1 restatement of base opex / other income (B.4), gap = 12 months

T-12 2025-10-01..2026-09-30: midpoint 2026-04-01; analysis year 1 midpoint 2027-04-01 -> gap = 12. base = stmt x (1 + g_1)^(12/12).
    real_estate_taxes: 300,000.00 x (1 + 0.02) [tax] = 306,000.00
    insurance: 50,000.00 x (1 + 0.03) [insurance->opex] = 51,500.00
    utilities: 150,000.00 x (1 + 0.03) [utilities->opex] = 154,500.00
    repairs_maintenance: 100,000.00 x (1 + 0.03) [opex] = 103,000.00
    general_admin: 40,000.00 x (1 + 0.03) [opex] = 41,200.00
    management_fee: 43,560.00 x (1 + 0.03) [opex] = 44,866.80
    parking: 60,000.00 x (1 + 0.03) [other_income->market_rent] = 61,800.00

## Capital deduction (B.8)

    Roof 150,000 dated 2027-06-30: x = months_between(2026-10-01, 2027-06-30) = 8 + 29/30 = 8.9666666667 < 24 -> deducted

## In-place cap value (B.8)

    Rev_ip = contract_rent 1,230,000.00 + recoveries 192,000.00 + other_income_base 60,000.00 = 1,482,000.00
    CL_ip = cl * Rev_ip = 0.01 * 1,482,000.00 = 14,820.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.03 * 1,467,180.00 = 44,015.40
    Fixed base opex (unrestated statement amounts, management fee excluded) = 300,000 + 50,000 + 150,000 + 100,000 + 40,000 = 640,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 1,482,000.00 - 14,820.00 - 640,000.00 - 44,015.40 = 783,164.60
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 768,440.00
    NOI_cap / cap_ip = 768,440.00 / 0.065 = 11,822,153.8462
    V_cap = 11,822,153.8462 - CapDeduct 150,000.00 = 11,672,153.8462
    V_cap rounded (B.1 presentation rule) = 11,672,000
    NOI_t12 = 768,440.00; (NOI_ip - NOI_t12)/|NOI_t12| = 0.019162  (V-EN-06 warns above 0.10)

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Office x CBSA 99901 (synthetic); quarters q0..q1 = 9 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2024-09-30 - 2024-08-15).days / 92 = 46/92 = 0.5000000000
    A = (1+0.004)^0.500000 * (1-0.002) * (1+0.003) * (1+0.001) * (1+0.0) * (1+0.002) * (1+0.005) * (1+0.003) * (1+0.004)^1 = 1.018124380294
    V_idx = V_0 * A = 11,000,000.00 * 1.018124380294 = 11,199,368.1832

## Statement checks (V-IN-20)

    FY2026 (T-12): EGI 1,200,000 + 192,000 + 60,000 = 1,452,000; opex 600,000 + 40,000 + 43,560 = 683,560; NOI = 768,440; fee 43,560 = 3% x 1,452,000
    FY2025: EGI 1,170,000 + 186,000 + 58,000 = 1,414,000; opex 585,500 + 39,000 + 42,420 = 666,920; NOI = 747,080
    fiscal_year_end_month 9: the T-12 2025-10-01..2026-09-30 is FY2026; the prior year is FY2025
