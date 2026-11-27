# Rent roll edge cases from real documents (2026-11-24)

Research only: no code was changed. 28 publicly posted rent rolls and tenant tables were read: broker offering
memorandums, CMBS filings on SEC EDGAR, a bankruptcy filing and zoning exhibits. Each finding is matched against
what the pipeline does today.

- **Code** — checked in the code; the outcome follows from it.
- **Read** — depends on how MetIQ reads the page. Expected from the prompt text, but no paid read was run.

Severity:
- **High** — silent value error, no warning.
- **Medium** — value error with a warning, or income left out that the T-12 partly covers.
- **Low** — cosmetic, or already handled.

Sources are numbered and listed at the end ([R1] retail, [O1] office/industrial, [M1] multifamily/storage/other).

---

## High

### H1. Term printed instead of an expiration date: new leases valued as month-to-month
- **Seen in:**
  - London KY [R3]: "EyeMart 5/1/26 … 10 Years"; there is no expiration column, only a commencement date and a term.
  - The AMain sale-leaseback [O6], "Commencement: Close of Escrow", has neither date.
- **What happens:** MetIQ copies dates as printed and never computes them, so `lease_exp` is blank. `place_suite` puts
  any occupied suite with no expiry in **MTM** with a 6-month term (`avm/ingest/rent_roll.py:99`). A new 10-year
  lease is valued as rent for 6 months, then rollover: downtime, TI/LC, renewal probability. **Code** (the blank
  expiry); **Read** (that MetIQ leaves it blank).
- **Also:**
  - Dates printed as month-year ("Jul-34", "April-30" [R1]): "April-30" means April 2030 but could be read as April 30.
  - Year-only commencement ("2013" [R4]).
- **No warning names it:** V-IN rules flag MTM share, not "term printed, expiry missing".

### H2. Rows without square feet are dropped, and their income with them
- **Code:** `rent_roll_rows` skips any row with no area (RR-NO-AREA, `avm/ingest/collateral.py:1184`).
- **Seen in:**
  - Cell tower: "AT&T Wireless … $61,407" [R8]; antenna "2,841 SF … $187.60" has SF, but many towers print none.
  - Ground lease with no SF: Taco Bell [R5], land only, "nearly a full acre".
  - **A whole roll with no SF column:** Madera Industrial, 74 units, 144,300 SF [O4]. Area is only on the site plan.
    Every row is skipped. The NRA gap becomes one VACANT row with no market rent, since there are no leased rows to
    average. A fully leased park would be valued as empty.
- **Effect:** the income is gone from the rent roll. Antenna and cell-tower income may survive as statement other
  income in direct cap. In the DCF it doesn't survive.

### H3. Mixed-use buildings valued as apartments lose their commercial income
- **Code (prompt):** `_APARTMENTS_ONLY` tells MetIQ to leave out commercial, retail and office units entirely on
  apartment, storage and seniors rolls (`avm/ai/prompts.py:470`).
- **Seen in:**
  - 428 Wythe [M4]: 5 commercial suites, about 40% of revenue ($961,928 commercial vs $1,448,378 residential).
  - 1707 E Main [M5] and Main St W 530 [M6]: commercial rows inside the residential roll.
- **Effect:** the commercial rent, leases and recoveries disappear from the rent roll path. The direct cap on the
  T-12 keeps them; the DCF does not. The two approaches diverge and nothing explains why.

### H4. Escalations are never read from the rent roll
> **Fixed 2026-11-24** (`docs/CONTRACT_CHANGES.md` rows 45–46): yearly percent escalations are read (`extract_rent_roll.v8`), and each suite with one is its own cohort (lease by lease). Not yearly bumps ("10% Every 5 Years") and CPI with no rate still take the library rate.

- **Code:** the rows built from MetIQ's read carry no `escalation_pct` and no `free_rent_months`
  (`avm/ingest/collateral.py:1200`). Every lease grows at the library default. Only the loan package sets them.
- **Printed forms that are lost:**
  - "3.00% 1/1/2027" [R4]; "2.0% 7/1/2026" [R4]; "2.00% annual" [O6].
  - "10% Every 5 Years" [R5]; "10% Year 6 (Anchors)" [R1].
  - "All tenant leases include annual CPI Increases" with no rate given [R8].
  - A step that goes **down**: Aspen Dental $28.00, then $25.50 on 11/1/26 [R10].
- The new rent-schedule read only catches dated dollar steps, so see H5.

### H5. The rent-schedule read faces layouts it was not built for
These are where the new `extract_rent_schedule.v1` is most likely to go wrong. **Read**, untested.
- **Steps as sub-rows with blank suite and tenant:** 360 Rosemary [O1], e.g. Goldman 12A $50.00 → 4/1/23 $51.25 …
  4/1/32 $64.00. MetIQ must carry the suite down. Likely fine; an orphaned row would be dropped as an unknown suite.
- **Option rents mixed into the step list:** Comvest's steps run into "Option 1 $57.08 (4/1/33)" [O1]; Taco Bell's
  table runs "Years 26-30 … Years 51-55" through six options [R5]; Buffalo Wild Wings [R6]; Applebee's [R7]; AMain [O6].
  - **Risk:** option rents read as contracted steps. Worse, `lease_through` extended to the end of the last option,
    so a lease would run decades past its real expiry with no rollover.
  - The prompt does not mention options. A rule like "option periods are not steps and never extend the lease" is
    worth adding.
- **Lease-year schedules with no dates:** "Years 6-10 $82,500" [R5]. A date needs the commencement plus year
  arithmetic, which the prompt forbids, so MetIQ should mark these ambiguous: the default applies with a warning.
  That's safe but loses the steps.
- **Increase printed as monthly $ beside a %:** "3.00% 1/1/2027 $1,327" [R4]. The basis is ambiguous (monthly total
  or the new rent?). A wrong basis fails the 1% tie and falls back to the roll's rent with a warning. That's safe.
- **Interleaved series on one tenant's line:** two series of one code on different dates (already found, still open).

### H6. Free rent and abatement printed only in comments or narrative
- **Seen in:**
  - "Free Rent: Month 1-8, 85-87, 1/2 of Year 9" [O1].
  - "Months 1-6, Months 7-15 (excl. recoveries)" [O1]: abatement that covers recoveries for some months.
  - "Credit in the amount of $125,000" [O1].
  - 1951 Canton [O3]: "five months free rent, then five months at half rent … Full rent begins October 2027" in the
    narrative only; the rent roll shows full rent.
- **Effect:** full rent from day one. `free_rent_months` is not read (see H4) and a comment is never a step. The
  value is overstated by the abated rent.

### H7. Shadow anchors and non-collateral space
- **Seen in:**
  - St. Johns Town Center [R11a]: "Dillard's and Target are not part of the collateral and have no attributable …
    base rent".
  - Colorado Mills [R11b]: an attached, non-collateral Target.
  - Hermitage [R10]: Walmart not listed.
- **Risk (Read):** a non-collateral anchor listed with SF and no rent could be read as either:
  - vacant, and then valued as space to lease up at market (value invented); or
  - occupied at $0, counted in occupancy and the NRA, with V-IN-11 warning.
- Nothing in the prompt says "not collateral / not owned: leave out".

### H8. Ground-leased pads modeled as building space
- **Seen in:**
  - KeyBank "GL … 4,282 SF … $31.08" [R2]: ground rent printed per SF of a building the tenant owns.
  - Nordstrom, ground-leased, 123,000 SF at $3.42 [R11a].
- **Effect:** the pad is valued as building space. At expiry it rolls to market inline rent with downtime and TI/LC.
  In reality it would revert or renew at ground rent. Its SF also adds to NRA and changes the occupancy and
  per-SF figures.
- `space_type` "pad" / "outparcel" exists, but no rule treats ground leases differently.

### H9. Multi-building apartment rolls with repeating unit numbers
- **Seen in:** Fordham Fulton [M1]: building headers ("Building No: F480", "F530") with units like "2D" that repeat in
  every building.
- **Risk (Read):** the prompt says "Each unit … once … no unit id appears twice". MetIQ may merge units with the same
  number across buildings and drop real units. The tie-out to the printed company total ("765 units") should catch
  it, but those totals include 159 parking spaces (see M4), so the tie-out itself is unreliable here.
- Unit mode then groups by type, so dropped units silently lower in-place rent.

---

## Medium

### M1. Percentage rent and % in lieu
- **Seen in:**
  - "Rent is 8% of sales, but assumed at $40 PSF" [O1].
  - Applebee's 6.25% over a natural breakpoint, tested quarterly [R7].
  - Colorado Mills "% in Lieu revenue … $1,159,110" [R11b].
  - St. Johns "Overage Rent $5,407,603" [R11a].
- **Effect:** a % in lieu tenant with $0 base rent is valued at $0 to expiry, with a V-IN-11 warning only. Overage
  rent comes only from the operating statement (`retail.py` flat line), never per tenant.

### M2. Termination, kick-out and co-tenancy rights
- **Seen in:**
  - Massey's Pizza termination for $80,000 [R1].
  - 360 Rosemary: GSA-style rights at month 72, "all or part" [O1].
  - GSA right to terminate on 180 days' notice [O8].
  - Co-tenancy kick-outs at St. Johns and Colorado Mills [R11]; a sales-based kick-out for Round One [R11b].
- **Effect:** not modeled. Leases run to printed expiry. That's normal for an AVM, but the risk isn't flagged
  anywhere.

### M3. Tenant gone but paying, or notice given
- **Seen in:** "GSA (Not In Occupancy)" [O2]; "Level 3 has given notice of its intent to vacate" [O8].
- **Effect:** read as occupied, so rent runs to expiry, then 70%-style renewal probability. A known move-out still
  gets a renewal chance. Not flagged.

### M4. Parking, storage and RV income in unit-based rolls
- **Seen in:**
  - Fordham's garage as building FP530: 159 parking "units", $12,920/month [M1].
  - Wantage RV/boat spaces [R8].
  - Madera parking lot ($190/month, pro forma only) [O4].
- **Effect:** left out of the rent roll by design. The T-12 carries it in direct cap; the DCF does not, unless other
  income comes from the statement.
- The printed unit total (765) includes the parking, so occupancy and unit-count tie-outs disagree with the read.

### M5. Self-storage rates and gross potential
- **Seen in:**
  - McComb [M8]: one "Current Rates" column, no street vs in-place split. "Monthly GPI" is all units × rate, not
    occupied × rate.
  - Three occupancy figures: 90% unit, 92% SF, 74% economic.
- **Risk (Read):** the unit-mix read takes "rent of occupied units". With only one rate column, in-place = market,
  and economic occupancy (74%) is lost. Discounts and delinquency don't show, so in-place is overstated against the
  T-12.

### M6. Manufactured housing: lot rent vs park-owned homes
- **Seen in:** Rome MHP [M7]: lot rent plus "Park Owned Additional Rent" (negative on some rows), tenant-owned lots
  vacant but lot rent still totalled, all-in rent per home.
- **Effect:** MH is a multifamily subtype on the unit kernel. The read groups by type. Whether "rent" is lot rent or
  all-in depends on MetIQ's column choice: unchecked, and it can differ by a factor of two.

### M7. Student housing by the bed
- **Seen in:** Cardinal sample [M9]: rents and occupancy per bed (817 beds), with pre-lease rolls kept separately.
- **Risk:** the unit model counts units. Per-bed rent read as per-unit rent understates a 4-bed unit four times over.
  No rule in the prompt covers beds. (No real by-the-bed roll could be opened.)

### M8. Rent-regulated and subsidized units
- **Seen in:**
  - Fordham status cells "STABILIZED / NYCHA8", "SCRIE", "DRIE" [M1].
  - 428 Wythe "STAB" vs "MRKT" [M4].
- **Effect:** grouped with market units by type. Market rent growth and rollover to market apply to stabilized units
  that can't move to market. The value is overstated where regulated units are a large share.

### M9. Mixed recovery types and odd recovery terms
- **Seen in:**
  - "CAM Fixed, taxes and insurance PRS" in one row [R1].
  - "Fixed Cam" [R4]; "Net · BY" (CAM net plus taxes and insurance over a base year, year never printed) [O3].
  - "NNN +15%" admin fee folded into lease type [R8].
  - "10% CAM" admin and "5% CAM" cap [R10]; controllable-CAM cap of 5.25% [R6].
  - Gross tenants listed with pro-rata shares and $0 recoveries [R9].
  - "Absolute NNN + 3% Mgmt." on a ground lease [R6].
- **Effect:** `recovery_structure` is one value per suite: net, base_year, gross or none. Fixed CAM, CAM caps and
  split structures get one bucket, and the calibration absorbs the error. A base year with no printed year falls to
  estimated stops.

### M10. Vacant space with leasing already done
- **Seen in:**
  - 1951 Canton [O3]: "140 (Proposal Pending)", while the same OM lists suite 140 as "Executed Lease". The summary
    says 24 leased suites; the rent roll total says 22.
  - Vacant row "16B Available … Expansion Option" [O1].
- **Effect:** the rent roll wins: vacant, priced at market with downtime. That's conservative. The disagreement
  isn't surfaced.

---

## Low / handled

- **One tenant on several suites, or several tenants on one row** ("300, 450, 600 | GSA" [O2]; "133 & 135 & 137" [O4];
  New Day on three suites [O1]). Rows stay as printed; rent lumped on one suite doesn't block (V-IN-11). Tenant
  recovery steps need every suite of the tenant.
- **Month-to-month and holdover rows** ("MTM" [R8], [R9]; leases already ended [M1]): placed as MTM with a 6-month
  term. Intended.
- **Signed, not yet started, with a printed start** (Crumbl 7/1/26 [R3]; Queen Honey 8/15/2025 [O4]; Comvest [O1]):
  `starts_later` keeps the suite vacant until then. Handled (added 2026-11-23).
- **Vacant rows printed as zeros** ("4 Vacant … $0.00" [O5]): handled. A totals-row PSF diluted by vacancy ($3.52)
  only matters if MetIQ quotes it as a stated rent figure.
- **Numbers with periods as thousands separators** ("9.500" SF, "$40.000" [M4]). **Read** risk: 9.5 SF instead of
  9,500. The total-SF tie-out would catch it if the printed total is right; here the totals row is mislabeled too.
- **Placeholder dates** ("01/01/80" move-ins [M1]): only lease start; harmless unless read as a lease start that
  sets a base year.
- **Owner-occupied suite "to be delivered vacant"** [M5]: should be vacant. Likely read correctly.
- **Data centers:** no public roll prints rent per kW. The one colocation agreement [O7-B] is per kW of contracted IT
  load, all-in including power, in phases. The collateral path forces every leased row to $/SF/yr (`rent_basis`
  `psf_year`); `kw_month` exists only through the loan package.

---

## Suggested next steps (not done)
1. **H1:** a prompt rule to compute `lease_exp` from a printed commencement plus term, marked as derived. Or a
   V-IN warning when an occupied suite has a start but no expiry.
2. **H2:** keep rows without SF as income lines (antenna, tower, ground lease), not suites. Warn when every row is
   skipped (the Madera case).
3. **H3:** for multifamily with commercial rows, read the commercial suites as leased space beside the unit mix.
4. **H4/H6:** read `escalation_pct` and `free_rent_months` (and abatement in comments) from the roll.
5. **H5:** schedule prompt rules for options (never steps, never `lease_through`), lease-year schedules and
   down-steps.
6. **H7/H8:** rules for non-collateral and ground-leased space.
7. **Paid-read test set:** the opened PDFs below would make good MetIQ test files: Matthews [R1], [R5], [R8];
   Revere [O3], [O4]; Fordham [M1]; 428 Wythe [M4]. Each is about one read per document.

---

## Sources

**Retail**
- [R1] Grove City Shopping Center, Grove City OH — https://cms.matthews.com/wp-content/uploads/2026/03/Grove-City-Shopping-Center-2290-Stringtown-Rd-OM-21.pdf
- [R2] Westlake Shopping Center, Westlake OH — https://cms.matthews.com/wp-content/uploads/2026/07/Westlake-Shopping-Center-1325-1499-Columbia-Road-Westlake-OH-OM-PP.pdf
- [R3] London Shopping Centers, London KY — https://cms.matthews.com/wp-content/uploads/2026/07/London-Shopping-Centers-1752-1758-KY-192-London-KY-OM-PP.pdf
- [R4] Dollar General Strip Center, Newville PA — https://cms.matthews.com/wp-content/uploads/2026/06/Dollar-General-Strip-Center-1-Mill-Rd-Newville-PA-OM-PP.pdf
- [R5] Taco Bell, North Randall OH — https://cms.matthews.com/wp-content/uploads/2026/04/Taco-Bell-North-Randall-OH-OM-PP.pdf
- [R6] Buffalo Wild Wings, Powell OH — https://cms.matthews.com/wp-content/uploads/2026/06/Buffalo-Wild-Wings-3878-Attucks-Drive-Powell-OH-OM-PP-2.pdf
- [R7] Applebee's, El Centro CA — https://cms.matthews.com/wp-content/uploads/2026/07/Applebees-2421-Cottonwood-Dr-El-Centro-CA-OM-PP.pdf
- [R8] Wantage Plaza & CubeSmart, Wantage NJ — https://cms.matthews.com/wp-content/uploads/2026/02/Wantage-CubeSmart-and-Retail-Center-PP-OM-copy.pdf
- [R9] Northcliffe Center, Spring Hill FL — https://cms.matthews.com/wp-content/uploads/2026/03/Northcliffe-Center-8365-Northcliffe-Blvd-Spring-Hill-FL-OM-PP.pdf
- [R10] Hermitage Crossing, Hermitage PA — https://cms.matthews.com/wp-content/uploads/2026/02/Hermitage-Crossing-Hermitage-PA-OM-PP.pdf
- [R11a] St. Johns Town Center (BANK 2024-BNK47) — https://www.sec.gov/Archives/edgar/data/0002023106/000153949724001160/n4265_x7-ts.htm
- [R11b] Colorado Mills (Benchmark 2026-B44) — https://www.sec.gov/Archives/edgar/data/0002160315/000153949726002839/n6200_x4-ts.htm

**Office / industrial / data center**
- [O1] 360 Rosemary, West Palm Beach FL (BMO 2022-C1) — https://www.sec.gov/Archives/edgar/data/0001861132/000153949722000157/n2921_x2-fwp.htm
- [O2] 2051 Jamieson, Alexandria VA (JLL) — https://res.cloudinary.com/jll-global-cmg/image/upload/v1769523211/Prod/DealX/Doc/7d1096c2-0897-4ba4-855b-f6dac658a0ce/JLL___2051_Jamieson___Offering_Memorandum.pdf
- [O3] 1951 Canton Road, Marietta GA — https://platform.reverecre.com/api/project-file/818fef85-99f8-401b-8d30-dfe3bcfec703/1951-Canton-Rd-Offering-Memorandum_October%202026.pdf
- [O4] Madera Industrial, Madera CA — https://platform.reverecre.com/api/project-file/3770a0f0-cea7-4b37-9dcb-5eced00b3e67/325-355_S_SchnoorAve_OM_08.26.25.pdf
- [O5] 2370 N Palafox St, Pensacola FL — https://cms.matthews.com/wp-content/uploads/2026/07/2370-N-Palafox-St-Pensacola-FL-OM-PP.pdf
- [O6] AMain Hobbies sale-leaseback, Chico CA — https://platform.reverecre.com/api/project-file/8bf37f67-c3f2-4461-b120-aec04b700b2c/AMain%20Hobbies%20-%20Sale-Leaseback,%20Chico,%20CA%20-%20OM.pdf
- [O7] McLean Data Center Portfolio (WFCM 2017-RC1) — https://www.sec.gov/Archives/edgar/data/850779/000153949717000198/n858_x3-teaser.htm
- [O7-B] Colocation agreement, 40 MW (SEC exhibit 10.1) — https://www.sec.gov/Archives/edgar/data/1854368/000121390026053566/ea028958501ex10-1.htm
- [O8] CD 2017-CD3 term sheet (Medical Centre of Santa Monica, Prudential Plaza, 85 Tenth Ave) — https://www.sec.gov/Archives/edgar/data/1258361/000153949717000008/n840_ts-x3.htm

**Multifamily / storage / MH / student**
- [M1] Fordham Fulton Realty, Bronx NY (Ch. 11, EDNY 1-25-45747) — https://www.pincusco.com/wp-content/uploads/2025/12/1-3.pdf
- [M2] 907 Barry Place NW, Washington DC (BZA exhibit) — https://app.dcoz.dc.gov/Exhibits/2010/BZA/BZATmp988/Exhibit9.pdf
- [M3] The Buchanan, Washington DC (BZA exhibit) — https://app.dcoz.dc.gov/Exhibits/2010/BZA/19811/Exhibit13.pdf
- [M4] 428 Wythe Ave, Brooklyn NY — https://s3.amazonaws.com/exrny.site-prod.media/media/listing_brochures/b33a986a-9ae3-4d42-8e58-628b83d096b7.pdf
- [M5] 1707 E Main St, Richmond VA — https://s3.amazonaws.com/commonwealthcommercial/Properties/1707%20E%20Main%20Street/F1_1707%20E%20Main%20Street%20-%20OM.pdf
- [M6] Main St W 530 — https://www.propertydrive.com/content/uploads/Properties/17694624651530450896.pdf
- [M7] Rome Mobile Home Park, Rome GA — https://cms.matthews.com/wp-content/uploads/2026/03/Rome-Mobile-Home-Park-Rome-GA-OM-4.pdf
- [M8] McComb Storage Portfolio, McComb MS — https://cms.matthews.com/wp-content/uploads/2026/08/McComb-Storage-Portfolio-1315-24th-Street-6001-MS-48-McComb-MS-OM-PP.pdf
- [M9] Cardinal Group student due-diligence sample — https://cardinalgroup.com/wp-content/uploads/CGC-Sample-Full-Due-Diligence-Package-Student.pdf

**Not found in any opened document:** a seniors care-level census (IL/AL/MC), a tenant-vs-HAP Section 8 split, a
by-the-bed unit roll, a Yardi/RealPage roll with charge codes and a floor-plan summary on its last pages, data-center
rent per kW in a rent roll, a negative rent row. Many LoopNet/CityFeet PDFs returned 403, and several were over the
10 MB fetch limit.
