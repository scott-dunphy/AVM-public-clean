# mall_001: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/mall_001_expected.json`; nothing here is an engine output.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Rent roll normalisation (C.2) and cohorts (B.2)

Expiry month x = months from 2026-10-01 to the day after lease_exp; bucket = ceil(x/12), BEYOND if x > 132. Quantity unit: SF.
    A100 (anchor): R = 6.00 x 100,000 = 600,000.00; x = 88; bucket 8
    I110 (inline): R = 35.00 x 40,000 = 1,400,000.00; x = 15; bucket 2
    I120 (inline): R = 40.00 x 30,000 = 1,200,000.00; x = 33; bucket 3
    F130 (food_court): R = 5.00 x 12 x 10,000 = 600,000.00; x = 18; bucket 2
    I140 VACANT 20,000 SF (inline)
    Total in-place annual rent = 3,800,000.00; occupied 180,000 / 200,000 = occupancy 0.900000

## Vacant split (B.2, rollover.split_vacant)

    A_leaseup = clip(max(0, occ* x NRA - A_occupied), vacant) = clip(max(0, 0.88 x 200,000 - 180,000), 20,000) = 0.00
    A_structural = 20,000 - 0.00 = 20,000.00
NRA 200,000 SF excludes 150,000 SF anchor-owned (information only).

## Recovery calibration (B.5), structure net

    RecOpex_hist = CAM 900,000 + taxes 700,000 + insurance 150,000 = 1,750,000; eff = 1,102,500 / (1,750,000 x 0.90) = 0.700000000000
    Recoveries_ip = 1,750,000 x 0.9 x eff = 1,102,500.00

## In-place cap value (B.8)

    Rev_ip = contract_rent 3,800,000.00 + recoveries 1,102,500.00 + other_income_base 200,000.00 = 5,102,500.00
    CL_ip = cl * Rev_ip = 0.01 * 5,102,500.00 = 51,025.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.04 * 5,051,475.00 = 202,059.00
    Fixed base opex (unrestated statement amounts, management fee excluded) = 900,000 + 700,000 + 150,000 + 60,000 + 140,000 = 1,950,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 5,102,500.00 - 51,025.00 - 1,950,000.00 - 202,059.00 = 2,899,416.00
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 2,900,400.00
    NOI_cap / cap_ip = 2,900,400.00 / 0.075 = 38,672,000.0000
    V_cap = 38,672,000.0000 - CapDeduct 0.00 = 38,672,000.0000
    V_cap rounded (B.1 presentation rule) = 38,672,000
    NOI_t12 = 2,900,400.00; (NOI_ip - NOI_t12)/|NOI_t12| = -0.000339  (V-EN-06 warns above 0.10)
Other income base = percentage_rent 120,000 + specialty leasing 80,000 = 200,000.

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Retail: Mall national (synthetic); quarters q0..q1 = 9 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2024-09-30 - 2024-09-30).days / 92 = 0/92 = 0.0000000000
    A = (1+0.002)^0.000000 * (1-0.004) * (1+0.001) * (1-0.001) * (1-0.002) * (1+0.0) * (1+0.003) * (1+0.001) * (1+0.002)^1 = 0.999981988069
    V_idx = V_0 * A = 38,000,000.00 * 0.999981988069 = 37,999,315.5466
