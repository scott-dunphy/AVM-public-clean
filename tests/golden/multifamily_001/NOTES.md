# multifamily_001: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/multifamily_001_expected.json`; nothing here is an engine output.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Unit mix (B.9) from unit-type rent-roll rows (rent_basis unit_month)

    MF-1BR 1br: R = 1500 x 12 x 57 occupied = 1,026,000.00; sf_per_unit = 45000/60 = 750.0; market_monthly = rent roll 1550 (precedence 2, 2026-11-25: the roll's market rent beats the library 1550; same figure in this golden)
    MF-2BR 2br: R = 2000 x 12 x 37 occupied = 888,000.00; sf_per_unit = 42000/40 = 1050.0; market_monthly = rent roll 2100 (precedence 2, 2026-11-25: the roll's market rent beats the library 2100; same figure in this golden)
    Total in-place annual rent = 1,914,000.00; occ_0 = 94/100 = 0.9400000000; by area = 81,600/87,000 = 0.9379310345

## RUBS efficiency (B.5 other_income)

    eff_util = utility reimbursements / (utility expense x occ) = 45,000 / (90,000 x 0.94) = 0.531914893617

## In-place cap value (B.8)

    Rev_ip = contract_rent 1,914,000.00 + recoveries 0.00 + other_income_base 105,000.00 = 2,019,000.00
    CL_ip = cl * Rev_ip = 0.01 * 2,019,000.00 = 20,190.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.03 * 1,998,810.00 = 59,964.30
    Fixed base opex (unrestated statement amounts, management fee excluded) = 250,000 + 60,000 + 90,000 + 120,000 + 180,000 + 20,000 + 40,000 = 760,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 2,019,000.00 - 20,190.00 - 760,000.00 - 59,964.30 = 1,178,845.70
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 1,184,850.00
    NOI_cap / cap_ip = 1,184,850.00 / 0.055 = 21,542,727.2727
    V_cap = 21,542,727.2727 - CapDeduct 0.00 = 21,542,727.2727
    V_cap rounded (B.1 presentation rule) = 21,543,000
    NOI_t12 = 1,184,850.00; (NOI_ip - NOI_t12)/|NOI_t12| = -0.005068  (V-EN-06 warns above 0.10)
Other income base = other_income 60,000 + utility_reimbursement 45,000 = 105,000 (unrestated).

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Residential: Apartment national (synthetic); quarters q0..q1 = 8 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2024-12-31 - 2024-11-20).days / 92 = 41/92 = 0.4456521739
    A = (1-0.001)^0.445652 * (1+0.004) * (1+0.002) * (1+0.001) * (1+0.003) * (1+0.006) * (1+0.004) * (1+0.005)^1 = 1.024803403319
    V_idx = V_0 * A = 20,000,000.00 * 1.024803403319 = 20,496,068.0664
