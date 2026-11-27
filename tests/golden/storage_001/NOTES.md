# storage_001: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/storage_001_expected.json`; nothing here is an engine output.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Unit mix (B.9) from unit-type rent-roll rows (rent_basis unit_month)

    ST-CCS cc_small: R = 120 x 12 x 180 occupied = 259,200.00; sf_per_unit = 15000/200 = 75.0; market_monthly = library 130 (rent-roll asking 130 is precedence 4, not used)
    ST-DUL du_large: R = 200 x 12 x 88 occupied = 211,200.00; sf_per_unit = 30000/100 = 300.0; market_monthly = library 190 (rent-roll asking 190 is precedence 4, not used)
    Total in-place annual rent = 470,400.00; occ_0 = 268/300 = 0.8933333333; by area = 39,900/45,000 = 0.8866666667

## In-place cap value (B.8)

    Rev_ip = contract_rent 470,400.00 + recoveries 0.00 + other_income_base 25,000.00 = 495,400.00
    CL_ip = cl * Rev_ip = 0.01 * 495,400.00 = 4,954.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.06 * 490,446.00 = 29,426.76
    Fixed base opex (unrestated statement amounts, management fee excluded) = 60,000 + 12,000 + 15,000 + 10,000 + 45,000 + 8,000 + 10,000 = 160,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 495,400.00 - 4,954.00 - 160,000.00 - 29,426.76 = 301,019.24
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 300,600.00
    NOI_cap / cap_ip = 300,600.00 / 0.0575 = 5,227,826.0870
    V_cap = 5,227,826.0870 - CapDeduct 0.00 = 5,227,826.0870
    V_cap rounded (B.1 presentation rule) = 5,228,000
    NOI_t12 = 300,600.00; (NOI_ip - NOI_t12)/|NOI_t12| = 0.001395  (V-EN-06 warns above 0.10)

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Self Storage national (synthetic); quarters q0..q1 = 7 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2025-03-31 - 2025-02-10).days / 90 = 49/90 = 0.5444444444
    A = (1+0.0045)^0.544444 * (1+0.0025) * (1+0.0015) * (1+0.0035) * (1+0.0065) * (1+0.0045) * (1+0.0055)^1 = 1.026739195880
    V_idx = V_0 * A = 4,800,000.00 * 1.026739195880 = 4,928,348.1402
