# seniors_001: hand calculation

Synthetic golden loan (WP0). Every figure below is typed from the input files in this
folder and `../_shared/` and computed by plain arithmetic, independently of the `avm` code.
Machine-readable results: `expected_hand_calc.json` (same numbers, unrounded).

Scope: only quantities that are closed-form from the inputs (rent normalisation, occupancy,
cohorts / unit mix, vacant split, recovery efficiency, year-1 restatement, B.8 in-place cap value,
B.10 indexing). DCF values need the engine and are produced by integration I1 in
`tests/engine/golden/seniors_001_expected.json`; nothing here is an engine output.

Value is a going concern (real estate + business), B.9.

## Grid (B.1)

    as_of 2026-09-30 -> analysis_start = as_of + 1 day = 2026-10-01 (already a month start)
    annual: m = 12, Delta = 1, N = 10/1 = 10, K = N + 12/m = 11; period t covers months [(t-1)*12, t*12)
    period 1 = 2026-10-01..2027-09-30; period 11 = 2036-10-01..2037-09-30; horizon K*m = 132 months
    quarterly: m = 3, N = 40, K = 44; y(t) = ceil(t*3/12): t=4 -> 1, t=5 -> 2

## Unit mix (B.9) from unit-type rent-roll rows (rent_basis unit_month)

    SN-IL il: R = 3500 x 12 x 36 occupied = 1,512,000.00; sf_per_unit = 24000/40 = 600.0; market_monthly = library 3600 (rent-roll asking 3600 is precedence 4, not used)
    SN-AL al: R = 5500 x 12 x 51 occupied = 3,366,000.00; sf_per_unit = 48000/60 = 800.0; market_monthly = library 5600 (rent-roll asking 5600 is precedence 4, not used)
    SN-MC mc: R = 7500 x 12 x 17 occupied = 1,530,000.00; sf_per_unit = 9000/20 = 450.0; market_monthly = library 7600 (rent-roll asking 7600 is precedence 4, not used)
    Total in-place annual rent = 6,408,000.00; occ_0 = 104/120 = 0.8666666667; by area = 70,050/81,000 = 0.8648148148

## In-place cap value (B.8)

    Rev_ip = contract_rent 6,408,000.00 + recoveries 0.00 + other_income_base 600,000.00 = 7,008,000.00
    CL_ip = cl * Rev_ip = 0.01 * 7,008,000.00 = 70,080.00
    Fee_ip = phi * (Rev_ip - CL_ip) = 0.05 * 6,937,920.00 = 346,896.00
    Fixed base opex (unrestated statement amounts, management fee excluded) = 2,800,000 + 600,000 + 300,000 + 200,000 + 120,000 + 150,000 + 80,000 + 400,000 = 4,650,000.00
    NOI_ip = Rev_ip - CL_ip - fixed opex - Fee_ip = 7,008,000.00 - 70,080.00 - 4,650,000.00 - 346,896.00 = 1,941,024.00
    NOI_cap = NOI_t12 (trailing 12 months, as stated) = 1,952,500.00
    NOI_cap / cap_ip = 1,952,500.00 / 0.07 = 27,892,857.1429
    V_cap = 27,892,857.1429 - CapDeduct 0.00 = 27,892,857.1429
    V_cap rounded (B.1 presentation rule) = 27,893,000
    NOI_t12 = 1,952,500.00; (NOI_ip - NOI_t12)/|NOI_t12| = -0.005878  (V-EN-06 warns above 0.10)

## Indexing (B.10) - day-count convention stated here

Convention used (WP3 to confirm): `w0 = (last day of q0 - d0).days / days in q0` (value is as of the end of d0);
`w1 = ((as_of - first day of q1).days + 1) / days in q1`. as_of 2026-09-30 is the last day of 2026Q3, so `w1 = 92/92 = 1`.
Series: Seniors Housing national (synthetic); quarters q0..q1 = 9 quarters; basis capital_return (the synthetic series has no MVI, so the configured mvi basis falls back, V-EN-17); index value V_0 x A on market value change only (no NOI growth, no property adjustment).
    w0 = (2024-09-30 - 2024-07-31).days / 92 = 61/92 = 0.6630434783
    A = (1+0.0045)^0.663043 * (1-0.0015) * (1+0.0035) * (1+0.0015) * (1+0.0005) * (1+0.0025) * (1+0.0055) * (1+0.0035) * (1+0.0045)^1 = 1.023199130665
    V_idx = V_0 * A = 26,000,000.00 * 1.023199130665 = 26,603,177.3973
