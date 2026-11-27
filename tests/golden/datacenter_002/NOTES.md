# datacenter_002: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/datacenter_002_expected.json`; nothing here is an engine output.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Quantity basis (data center): SF

Every unit type is measured in area_sf (NRA 120,000 SF); contract rent, market rent, TI and reserves are all per SF. The roll states no kW figures.

## Rent roll normalisation (C.2) and cohorts (B.2)

Expiry month x = months from 2026-10-01 to the day after lease_exp; bucket = ceil(x/12), BEYOND if x > 132. Quantity unit: SF.
    D100 (wholesale): R = 60 x 45,000 SF = 2,700,000.00; x = 51; bucket 5
    D200 (colo): R = 80 x 30,000 SF = 2,400,000.00; x = 21; bucket 2
    D300 VACANT 45,000 SF (wholesale)
    Total in-place annual rent = 5,100,000.00; occupied 75,000 / 120,000 = occupancy 0.625000

## Vacant split (B.2, rollover.split_vacant)

    A_leaseup = clip(max(0, occ* x NRA - A_occupied), vacant) = clip(max(0, 0.92 x 120,000 - 75,000), 45,000) = 35,400.00
    A_structural = 45,000 - 35,400.00 = 9,600.00

## Recovery calibration (B.5): net on the non-power pool + power pass-through

    RecOpex_hist = taxes 400,000 + insurance 100,000 + R&M 300,000 = 800,000 (power excluded)
    eff = 450,000 / (800,000 x 0.625) = 0.9
    eff_power = power reimbursements / power cost = 3,150,000 / 3,000,000 = 1.05; power_markup 0 (default)
    Recoveries_ip (net) = RecOpex_base x occ x eff = 800,000 x 0.625 x 0.9 = 450,000.00

## In-place cap value (B.8)

    Rev_ip = contract_rent 5,100,000.00 + recoveries 450,000.00 + other_income_base 0.00 + power_reimbursement 3,150,000.00 = 8,700,000.00
    CL_ip = cl * Rev_ip = 0.01 * 8,700,000.00 = 87,000.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.02 * 8,613,000.00 = 172,260.00
    Fixed base opex (unrestated statement amounts, management fee excluded) = 400,000 + 100,000 + 300,000 + 3,000,000 + 250,000 + 150,000 = 4,200,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 8,700,000.00 - 87,000.00 - 4,200,000.00 - 172,260.00 = 4,240,740.00
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 4,228,000.00
    NOI_cap / cap_ip = 4,228,000.00 / 0.06 = 70,466,666.6667
    V_cap = 70,466,666.6667 - CapDeduct 0.00 = 70,466,666.6667
    V_cap rounded (B.1 presentation rule) = 70,467,000
    NOI_t12 = 4,228,000.00; (NOI_ip - NOI_t12)/|NOI_t12| = 0.003013  (V-EN-06 warns above 0.10)
Assumption: base-period power reimbursement is its own Rev_ip component and power cost is a fixed base opex line (B.5 power block).

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Other: Data Center national (synthetic); quarters q0..q1 = 6 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2025-06-30 - 2025-05-15).days / 91 = 46/91 = 0.5054945055
    A = (1+0.003)^0.505495 * (1+0.002) * (1+0.004) * (1+0.007) * (1+0.005) * (1+0.006)^1 = 1.025776066534
    V_idx = V_0 * A = 68,000,000.00 * 1.025776066534 = 69,752,772.5243
