---
name: avm-loan-package
description: Turn a commercial real estate property's source documents (appraisal, rent roll, operating statements / T-12) into JSON the AVM app accepts in place of its AI document reader (MetIQ) — either one document JSON per document (format avm.document_read.v1, the read MetIQ would return) or one loan package per property (format avm.loan_package.v1). Works on uploaded files (one property) or on a portfolio folder with one subfolder per property (only new or changed documents re-read). Use when the user asks for the AVM JSON, document JSONs, a JSON for one document (just this rent roll, this T-12, this appraisal), a JSON for a rent roll / operating statement / appraisal, a loan package, the input file for the valuation app, or JSONs for a batch folder.
---

# AVM JSON from source documents

Two outputs; ask which only if the user's words do not say:

- **Document JSONs (`avm.document_read.v1`), preferred.** One JSON per document (appraisal, rent roll, operating
  statement), holding the read MetIQ would return for it. The app keeps the document itself and runs its normal
  preparation (latest twelve months from monthly / year-to-date columns, tie-outs, capital items, the loan
  dashboard's history), taking each read from its JSON. See "Document JSONs" below.
- **Loan package (`avm.loan_package.v1`).** One JSON for the whole property with the inputs already prepared; it
  replaces the documents. The rest of this file, from "Two ways to work", is about the package.

**A hotel is always a loan package**, never document JSONs: the app values a hotel on the package's `hotel`
section (keys, room-night occupancy, ADR, room revenue), which document JSONs do not carry. A hotel prepared from
document JSONs is flagged and not valued. Put no document JSONs in a hotel's subfolder. See "`hotel`" below.

## Document JSONs

Read `references/document_read.schema.json`, `references/document_read_rules.md` (MetIQ's own reading rules, one
section per kind) and the three `references/example_document_read_*.json` before writing.

Document JSONs are made **one document at a time**, so the user may ask for just one ("the JSON for this rent
roll") or for every document of a property or portfolio; the steps are the same. See "Just one document" below.

1. **Hash first**: each document's sha256 from its bytes, by running code (the step 0 snippet in the loan package
   part, or for one file `python -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" FILE`).
   Never type or invent a hash; a document JSON without its document's exact sha256 is refused. If you cannot run
   code or see only extracted text, say you cannot make a document JSON (the app cannot match it to its document).
2. For each appraisal, final transaction memo (FTM), rent roll and operating statement, write one file:
   - `format` `"avm.document_read.v1"`; `kind` `appraisal`, `final_transaction_memo`, `rent_roll` or
     `operating_statement`;
   - `source`: `file_name` and `sha256` of the document;
   - `as_of_date` (rent roll: the date it is as of; appraisal: the date of value; statement: leave out),
     `property_type` (on every JSON: the app needs it to set the property up), `property_subtype` (see
     "Subtypes" below; on the appraisal's JSON whenever you can tell it, otherwise leave it out), `notes`;
   - `read`: exactly the JSON object MetIQ's rules for that kind ask for, against `x-read-schemas[kind]` in the
     schema (every key present; figures copied as printed, as text, e.g. `"(10,000)"`; dates YYYY-MM-DD or "").
     Appraisal fields are `x-appraisal-fields`: each found, or listed in `not_found`.
   - appraisal or final transaction memo, `mla`: the **market leasing assumptions (MLA)**, against
     `x-read-schemas.appraisal_mla_v4` and the "Appraisal market leasing assumptions" rules. Three lists:
     - `profiles`: one per **leasing profile**: a column or category of the appraisal's MLA table (one per space type,
       floor, size band, retail role, named suite or tenant, or unit type), or a narrative conclusion (`basis`
       `conclusion`). `scope` says which kind (`space_type`, `floor`, `size_band`, `retail_role` = anchor, junior anchor,
       inline or pad, `suite`, `tenant`, `unit_type`, `property` for a whole-property profile). `floors`, `size_min_sf` /
       `size_max_sf`, `area_sf` say what it covers.
     - `terms`: each printed term of a profile (`profile_id`, `name`, `value`, `unit`, `from_year` / `to_year` for a
       stepped term, `0`/`0` for the whole term). Whole-property terms (general vacancy, growth, exit cap rate, discount
       rate, holding period) are on the `property` profile.
     - `assignments`: per tenant or suite the appraisal ties to a profile (its per-tenant "assumption about subsequent
       terms"): `suite`, `tenant`, `area_sf`, `floor`, `vacant`, and `at_expiry` (`market`, `renew`, `vacate`, `option`,
       `reabsorb`, or `none` when the report does not say).
     **The final transaction memo backs up the appraisal (user, 2026-11-27).** The app uses the appraisal's MLAs; when
     the appraisal is missing or its MLAs cannot be read, it uses the FTM's. The FTM almost always has the market rents,
     the key input, so write its `mla` the same way whenever the memo states market rents or leasing assumptions by
     space type, unit type or tenant. Its figures are the underwriter's, not the appraiser's: record them as printed.
     Use `kind` `final_transaction_memo` for it, with `source`, `property_type` and `notes` like the others.
     **One market rent for the whole property.** When the appraisal or memo states a single market rent for the whole
     property (not by space type), write one profile with `scope` `property` and one `market_rent` term with the figure
     and its unit. The app uses it for every space type that has no market rent of its own. **A range is never a
     figure**: a market rent printed as a range (for example "$6 to $62/SF") goes in `note` as printed; do not write its
     low, high or midpoint as a `market_rent` term, and do not write two terms for it. When the document states both a
     single figure and a range, the single figure is the term and the range goes in `note`.
     **Market rents at any scope.** A memo (or appraisal) may state market rents by space type, unit type, retail role,
     floor, size band, suite or tenant (a rent "by lease" is scope `tenant` or `suite`), or as one whole-property
     figure. Write one profile per rent at the scope printed, never only a property average when the document gives
     more. For a `suite`, `tenant`, `floor`, `size_band` or `retail_role` profile, give `space_type` when you can tell
     it and one `assignments` entry per rent-roll suite it covers, with the suite id exactly as the rent roll JSON gives
     it: the app ties a suite to such a profile only by its suite id. Each suite takes the rent of its own profile
     first, then its space type's, then the whole-property figure. The order is the same for an appraisal's rents and
     a memo's, whenever the app's appraisal-market-rent setting is on. A rent for a suite, tenant, floor, size band or
     retail role is not averaged into its space type's market rent when the document also states a rent for the
     space type itself. A memo-only loan needs the
     memo's date to grow its rents from: in a loan package give `final_transaction_memo.memo_date`; a memo document
     JSON carries no memo date yet, so say so in `notes`.
     Record what is stated; never compute or fill in, never check the appraiser's figures. When the report states none:
     `{"found": false, "note": "...", "profiles": [], "terms": [], "assignments": []}`. The app records them for the loan
     (dashboard "Appraisal MLA" tab, tenant tooltips) and, when the leasing-terms settings say so, uses the terms in the
     valuation.

     **How to abstract an Argus MLA table.** Read the "Market Leasing Assumption Results" (or MLA) table column by column.
     Each column or category is one profile; use its heading as `label`. Take the **New** and **Renewal** rows (market
     rent, renewal probability, downtime, term, free rent, TI, LC) and **never the Result or Rounded rows**, which are the
     software's blend. Record a stepped LC (for example 6% in years 1 to 5, 3% in years 6 to 10) as two `lc_new` terms
     with lease years. A commission printed in dollars per SF is `unit` `usd_psf`; a commission as a share of rent is
     `rate`. For vacant space, give `absorption_months` (absorbed evenly over N months) or `months_to_lease_start` (a
     start after M months), whichever the report states, plus `ti_vacant` / `lc_vacant` when printed.

     **Per-tenant assignments.** The rent roll pages list each tenant with an "assumption about subsequent terms" that
     names a category ("See assumption: AFCU", "Suite 203", "202 and 205"). Each such tenant or suite is one assignment
     with the profile that category names, its `at_expiry` (market, renew, ...), its suite and area as printed. A tenant
     named after a category that is not a profile label: give the profile by its `profile_id` only when the report
     names it; otherwise leave it out.

     **Named categories.** A category tied to named suites or tenants has scope `suite` or `tenant`; a category for a
     floor (for example "Fourth Floor" or "1st Floor") is scope `floor`; a size range is `size_band`; anchor, junior
     anchor, inline and pad retail columns are `retail_role`.
   Leases, photos and other files get no JSON (the app leaves them out). A statement or rent roll spreadsheet with
   several properties or tabs: follow the rules on `properties`.
3. Name each file `{document file name}.json` (e.g. `T12 2025.xlsx.json`) and save it next to its document — in a
   portfolio folder, in the property's subfolder; with uploads, return them as downloads. A newer JSON for the same
   document replaces the earlier one. **Already processed?** A document whose `{name}.json` already names its
   current sha256 is not read again.
4. Check them, fix every `ERROR`, explain any total that does not tie in `notes`:
   ```bash
   python references/validate_document_read.py FOLDER/*.json --docs FOLDER
   ```
5. In the app: Batches page, "Save and find JSON files" then "Run from JSON files"; or on the loan's page, upload
   the documents, then the JSONs, then "Read from JSON files and value". MetIQ is not used. A subfolder with both
   document JSONs and a loan package uses the document JSONs.
6. Finish with one line per document (written, unchanged, or no JSON and why).

### Just one document

When the user gives or names one document (e.g. a new rent roll, this quarter's T-12, the appraisal):

- Read and write only that document's JSON. Do not ask for the other documents, do not re-read them, and do not
  touch their JSONs: the app keeps every JSON it has been given for the property and uses them all at the next
  prepare, so a new rent roll JSON joins the earlier statement and appraisal JSONs.
- Identify the kind from the document itself. A lease, photo or other file is not one of the kinds: say so and write
  nothing. A final transaction memo is a kind of its own (`final_transaction_memo`), not an appraisal.
- `property_type`: from the document; if it does not say, from an earlier JSON of the same property or the user's
  words; otherwise ask the user once (the app needs it for a property it has not seen).
- Name it `{document file name}.json`. In a portfolio folder, save it next to the document in the property's
  subfolder, replacing an earlier `{name}.json` only of that same document; with an upload, return it as a
  download.
- Check it alone: `python references/validate_document_read.py THE.json --docs FOLDER`. With `--docs`, the
  checker notes every other file in the folder that has no JSON; for a one-document request those notes are
  expected and need no action.
- Tell the user what the app does with it:
  - loan page: upload the document (if not already there), then the JSON, then "Read from JSON files and value";
  - batch folder: "Save and find JSON files", then "Run from JSON files" (the whole batch is prepared again from
    all its JSONs; nothing is read by MetIQ).
  - On its own the app can value a property from a rent roll JSON or an appraisal JSON (it warns that the other
    documents are missing). An operating statement JSON alone is not enough for a property the app has not seen:
    it needs the area (NRA) from a rent roll or appraisal JSON too.

## What the valuation does with what you write (edge cases)

These hold for both outputs. Report what the documents print; the app does the arithmetic.

- **Direct cap uses the latest trailing 12 months.** The app capitalizes the newest trailing-12 NOI it can build
  from the statement columns: a printed T-12, or one it builds itself (the months that make it up; this year's
  year-to-date + last full year - last year's same year-to-date; a year-to-date alone, annualized). So give **every
  actual column** the documents print, not just one year: monthly columns, quarters, year-to-date (this year's and
  last year's), full years, a T-12. Each needs its dates (document JSON: `end_date` and `months` whenever the label,
  tab name or page states them; package: `period_start` and `period_end`). Never add columns up into a T-12 yourself
  and never drop last year's year-to-date column. A year-to-date column ends on the last day of its last month. No
  statement at all: the app capitalizes in-place NOI from the rent roll. The DCF is not affected.
- **Recoveries.** The app either models recoveries from the leases or (a run setting on the Batches page) applies the
  trailing-12 ratio recoveries / (operating expenses excluding the management fee x occupancy). Both need:
  - every recovery line as printed: tax recoveries (`tax_reimbursement`) on their own when printed on their own,
    CAM / operating expense recoveries (`expense_reimbursement`), admin fees (`admin_fee_reimbursement`);
  - the management fee as `management_fee`, never `other_opex` (it is left out of the ratio);
  - occupancy for each period when the statement or rent roll states it (package: `occupancy_pct` on every row of
    the period; document JSON: the statement's occupancy line, if printed, coded as printed);
  - the statement's `recoverable` marks only when printed.
- **Recovery structure of a lease** (rent roll), the most common mistake:
  - a base year, expense stop or "over base" charge means `base_year`, even when the roll also prints a pro rata
    share; a pro rata share column on its own does not make a lease net;
  - full service gross with a base year, expense stop or escalation charge printed for the lease means `base_year`;
    full service gross with none of those printed means `gross` (as MetIQ's rent roll rule);
  - NNN, CAM, tax and insurance charges from the first dollar mean `net`;
  - charge codes whose meaning the roll does not explain: leave the structure out and say so in `notes`.
- **Rent lumped on one suite.** When a tenant's rent (or recovery charges) is printed on one of its suites and the
  others show none, keep it where printed; do not split it across the suites. The other suites stay leased to that
  tenant with no rent. The app does not stop a valuation over a zero-rent suite.
- **Leases that have not started** (lease start after the roll's date): keep the row as printed, with the tenant,
  rent and `lease_start`. Do not mark the suite vacant and do not move the rent to today. The app values the suite
  vacant until the lease starts, then leased at the printed rent (at market rent when the roll prints none), so the
  `lease_start` date matters: copy it exactly.
- **Rent steps and schedules** (future bumps, other-base-rent schedules, OBR, abatement periods): the rent field is
  the current contract rent as printed (the rent in force at the roll's date; during free rent, the contract rent,
  not 0). Write future steps with their dates and amounts in `notes`; the app does not yet model dated steps.
- **Month-to-month and holdover**: leave `lease_exp` out (package) or give it as printed (document JSON).
- **ZIP and market.** `zip` is the property's own 5-digit ZIP as text (leading zeros kept: `"02116"`), from the
  property address, not a mailing or PO box ZIP (those have no Census area and give no market). The app finds the
  CBSA (market) from it with the Census crosswalk; give `cbsa_code` only when the appraisal prints it.
- **Several properties in one statement**: follow the `properties` rule (consolidated statement if printed,
  otherwise the first property only) and say which in `notes`.

# Loan package

You read a property's documents and write one JSON file, format `avm.loan_package.v1`. The app adds its own
assumption library and market data and runs the valuation. **You report only what the documents say.** Never invent
market assumptions, and never fill a figure the documents do not give: leave optional fields out.

Read `references/loan_package.schema.json` (the exact schema) and `references/example_industrial.json` (a complete
package; `references/example_hotel.json` for a hotel) before writing. Check every package with `references/validate_package.py` before saving it (step 6).

## Two ways to work

**Uploaded files (one property, e.g. Claude chat).** The user uploads the documents. Write `{loan_id}_package.json`
and return it as a download; the user uploads it to the app ("Upload JSON" on the loan's page, `avm import-package`)
or puts it in the property's subfolder of a batch folder.

**Portfolio folder (Claude Code, Cowork, or any session with the folder).** The user names a folder with one
subfolder per property, the same folder the app's "Batch from a folder" points at. Do every subfolder, one at a time:

- `loan_id` is the subfolder name with every character other than a letter or digit turned into `-` (repeats
  collapsed, ends trimmed), e.g. `Test Office Tower (A)` -> `Test-Office-Tower-A`. Do not stop to ask; the app imports
  the package under the subfolder's property id anyway.
- Save the package in that subfolder as `{subfolder name}_package.json`, replacing the earlier package of that
  name. Keep one package per subfolder: the app uses the one with the latest `as_of` and refuses two with the same
  date. Put no other `.json` file there that is meant as input.
- A subfolder with no appraisal, rent roll or statement gets no package; say so at the end.
- Finish with one line per subfolder: written, unchanged (nothing new), or skipped and why.

The user then runs "Save and find JSON files" on the app's Batches page; MetIQ is not used. (If the subfolder also
has document JSONs, the app uses those instead of the package.)

## Steps

0. **Hash first, before reading anything.** Run code on the files' original bytes (the uploads, or every file in
   the property's subfolder and its subfolders except `.json` files and hidden files):
   ```python
   import hashlib, pathlib
   folder = pathlib.Path("/mnt/user-data/uploads")   # or the property's subfolder
   for p in sorted(x for x in folder.rglob("*") if x.is_file() and not x.name.startswith(".") and x.suffix != ".json"):
       print(hashlib.sha256(p.read_bytes()).hexdigest(), p.relative_to(folder))
   ```
   Copy each hash exactly as printed. Never type a hash from memory or make one up: an invented hash is worse than
   none. If you cannot run code, or you only see extracted text rather than the file, leave `sha256` out and say
   so in `notes`.
   **Already processed?** Look for an earlier package first: in a portfolio folder, the `*_package.json` already in
   the subfolder (the one with the latest `as_of`); with uploads, one the user gives or one earlier in the
   conversation. Compare its `documents` hashes with the hashes just printed, before reading anything:
   - every hash unchanged: keep the earlier package as it is (change only `as_of` if the user asks for a new one)
     and say nothing was re-read;
   - appraisal hash unchanged: copy `appraisal` (and the `property` facts) from the earlier package, do not re-read it;
   - rent roll hash unchanged: copy `rent_roll`, do not re-read it;
   - every operating statement hash unchanged: copy `operations`, do not re-read them;
   - read only the new or changed documents, then write the whole package. List which parts were reused in `notes`.
1. Identify each document: appraisal, operating statement (T-12, annual, quarterly or monthly), rent roll, other.
   List them in `documents` (`file_name`, `kind`, `sha256` from step 0): every file hashed in step 0, `other`
   included. In a subfolder with its own subfolders, `file_name` is the path as printed in step 0.
2. Fill `property` from the appraisal (and the rent roll for NRA when the appraisal lacks it).
3. Transcribe the rent roll into `rent_roll`, one row per suite or unit type. **A hotel has no rent roll:** write
   no `rent_roll` rows and fill `hotel` instead (see "`hotel`" below).
4. Transcribe the operating statement into `operations`, one row per line per period.
5. Fill `appraisal` with the appraisal's figures, each with its page and the words as printed.
6. Write the package to a file, run the checker on it, fix what it reports, then save or return it. Put anything
   you were unsure of in `notes`.
   ```bash
   python references/validate_package.py PACKAGE.json --docs FOLDER   # FOLDER: the uploads or the subfolder
   ```
   It checks the schema (install `jsonschema` if it says it is missing), ids and dates, that every `sha256` matches a
   file in the folder and every file is listed, each period's EGI / total opex / NOI arithmetic, and prints the rent
   roll totals to compare with the roll's printed totals. Any `ERROR` must be fixed. A `WARNING` that a printed
   total does not tie is kept as printed and explained in `notes`. Without code execution, do these checks by hand
   (below) and say so in `notes`.

## Top level

| key | value |
|---|---|
| `format` | `"avm.loan_package.v1"` |
| `loan_id` | uploads: the loan id the user gives (letters, digits, `-`, `_`); ask if none is given. Portfolio folder: from the subfolder name (above). |
| `as_of` | valuation date `YYYY-MM-DD`; usually the end of the latest statement period. Ask if unclear. |
| `rent_roll_date` | optional: the date the rent roll is as of, `YYYY-MM-DD` (the roll's own "as of" date, not the file date). Leave out when the roll shows none. The app uses it for the rent roll's age check and to date the roll's market rent. |
| `prepared_by` | `"claude-chat"` |
| `documents` | one entry per uploaded file: `{"file_name", "kind", "sha256"}`; `sha256` = 64 hex characters from step 0 |

## `property`

`loan_id` (same as above), `property_name`, `address`, `city`, `state` (2 letters), `zip` (text), `property_type`,
`nra_sf` (net rentable SF; required, > 0; a hotel alone may leave it out when no document prints the building's
square feet, and never puts its room count there). Optional: `subtype`, `unit_count` (apartments, storage units,
seniors units; for a hotel leave it out or give the keys), `year_built`, `year_renovated`, `fiscal_year_end_month`, `recovery_structure`, `critical_kw` (data centers
only, when stated), `cbsa_code` (5 digits, only when the appraisal prints it; otherwise leave it out: the app finds
it from the ZIP with the Census ZIP-to-CBSA crosswalk). `zip`: the property's 5-digit street ZIP as text (see
"ZIP and market" above).

`property_type`: `office`, `multifamily`, `self_storage`, `seniors`, `hotel` (a hotel or motel: rooms sold by the
night), `industrial`, `retail` (shopping center), `mall`, `data_center`, `other`. A hotel is `hotel`, never `other`.
`subtype`: see "Subtypes" below.
`recovery_structure` (how leases recover expenses): `net`, `base_year`, `gross`, `none`.

### Subtypes

The assumptions library is keyed by these subtypes, so give the property's subtype (document JSON
`property_subtype`, loan package `property.subtype`) exactly as written here. Infer it from the appraisal: its
title, letter of transmittal and property description say what the property is used as, how it is built and who
leases it. Leave it out when the documents do not let you tell; mall, data_center and other have none. Any other
value is refused.

| `property_type` | subtype |
|---|---|
| office | `General` (multi-tenant or single-tenant office, CBD or suburban), `Life Science (Off)` (laboratory, R&D or life science leased as office), `Medical Office` (medical office building, outpatient clinics) |
| industrial | `Warehouse` (warehouse, distribution, logistics, bulk, cold storage), `Flex` (flex, light industrial with a large office share, service center), `Specialized` (manufacturing, heavy industrial, truck terminal, outdoor storage, other special-purpose) |
| retail | `Strip` (strip, neighborhood, community or power center, grocery-anchored), `Street` (street, urban or high-street retail) |
| multifamily | `Apartment` (conventional apartments), `Student` (student housing), `Manufactured Housing` |
| self_storage | `Self Storage` |
| seniors | `Seniors Housing` |

## `rent_roll`

**Leased space** (office, industrial, retail, mall, data center, other): one row per suite.

- `suite_id`, `tenant_name` (`"VACANT"` for a vacant suite), `area_sf` (> 0).
- Rent: `rent_psf` with `rent_basis` saying what the number is: `psf_year` ($/SF/yr), `psf_month` ($/SF/mo),
  `total_year` (annual $), `total_month` (monthly $). Use the figure as printed. Leave rent out for vacant suites.
- `lease_start`, `lease_exp` (`YYYY-MM-DD`; leave out for month-to-month). A lease that starts after `as_of` stays
  as printed (tenant, rent, `lease_start`); rent is the current contract rent, future steps go in `notes` (see the
  edge cases above).
- `unit_type`: office: `office`, `retail`, `storage`; industrial: `warehouse`, `flex`, `office`; retail:
  `inline`, `anchor`, `junior_anchor`, `pad`; mall: `inline`, `anchor`, `food_court`, `kiosk`, `outparcel`; data
  center: `wholesale`, `colo`, `powered_shell`; other: `other`, `office`, `retail`, `warehouse`, `flex`, `storage`.
  Judge it from the type column, tenant, size and notes.
- `recovery_type` (`net`, `base_year`, `gross`, `none`) when the roll says; `market_rent` ($/SF/yr) for vacant
  suites when stated; optional `escalation_pct`, `free_rent_months`, `renewal_prob`.
- **Recovery terms, every leased suite the roll gives them for** (the valuation builds recoveries tenant by tenant
  from them; without them every tenant falls back to the property-type default):
  - `recovery_type`: read the lease type column and the recurring charge codes together. Charges that bill the
    tenant's share of operating expenses or taxes from the first dollar (NNN, CAM, operating expense recovery,
    real estate tax, insurance) mean `net`; charges over a base year or stop ("escalation", "over base", "OE
    escalation", a base year column) mean `base_year`, even beside a pro rata share; full service gross with a base
    year or escalation printed is `base_year`, with none printed `gross`. A pro rata share alone is not `net`. A charge
    code's meaning comes from the roll's own code legend or column heading; when the roll does not explain a code and
    the type column says nothing, leave `recovery_type` out and say so in `notes`.
  - `base_year` (four-digit year), `pro_rata_share` (decimal: 4.52% -> 0.0452), `expense_stop_psf` ($/SF/yr) when
    printed.
  - `recoveries_annual`: the annual total of the suite's expense-recovery charges (monthly x 12), never base rent,
    parking, storage, deposits or balances. When one tenant's charges are on one of its suites, give them there.
- Data centers are valued per SF. Only when a suite is priced per kW: `rent_basis` `kw_month` with `capacity_kw`.

**Units** (multifamily, self storage, seniors): one row per unit type (floor plan / unit mix), not per unit.

- `suite_id` = `"MF-"` + the type (for example `MF-2br2ba`), `tenant_name` `"VARIOUS"`, `unit_type` the type as
  printed (`2br2ba`, `10x10`, `al1br`).
- `unit_count` (units of the type), `occupied_units`, `area_sf` = total SF of the type (units x SF per unit).
- `rent_psf` = average in-place rent per occupied unit per month, `rent_basis` `unit_month`.
- `market_rent` is **required** on a unit-type row when the roll prints a market, street or scheduled rent for that type:
  the average rent per unit per month for the type, over all its units (occupied and vacant). Never fill it from
  in-place rent, from the appraisal or from an estimate; leave it out when the roll prints none. The app uses it as the
  property's market rent ahead of its assumption library, so put in the roll's own figure.
- For long apartment rolls the floor-plan summary is usually on the last 1-3 pages: use it.

## `hotel` (hotels only, required for a hotel)

A hotel is valued on its rooms, not on leases. A hotel package has **no `rent_roll` rows** (no tenant rows, no
placeholder "operator" or "hotel" row, no lease dates) and gives `hotel` instead; the app refuses a hotel package
that has rent roll rows or no `hotel`, and refuses `hotel` on any other property type.

```json
"hotel": {
  "keys": {"value": 185, "page": 2, "quote": "185 guest rooms"},
  "source_file": "2025 operating statement.pdf", "source_date": "2025-12-31",
  "periods": [{
    "period_start": "2025-01-01", "period_end": "2025-12-31",
    "occupancy": {"value": 0.781, "page": 3, "quote": "Occupancy 78.1%"},
    "rooms_sold": {"value": 52737, "page": 3, "quote": "Rooms sold 52,737"},
    "adr": {"value": 180.00, "page": 3, "quote": "ADR $180.00"},
    "room_revenue": {"value": 9492660, "page": 3, "quote": "Rooms revenue 9,492,660"},
    "management_fee": {"value": 366000, "page": 4, "quote": "Base management fee"},
    "franchise_fee": {"value": 474633, "page": 4, "quote": "Franchise fees"},
    "incentive_fee": {"value": 150000, "page": 4, "quote": "Incentive management fee"},
    "ffe_reserve": {"value": 488000, "page": 4, "quote": "FF&E reserve"}
  }]
}
```

- `keys`: the number of guest rooms, as printed. **Keys are never square feet:** they go here and nowhere else.
  `property.nra_sf` is the building's square feet when a document prints them, and is left out when none does.
- `source_file`, `source_date`: the document the figures are from (as in `documents`) and its date.
- `periods`: one per operating statement period, with the **same `period_start` and `period_end`** as that period's
  `operations` rows. Give every period the documents print. When the statement prints months or quarters and no
  twelve-month column, give `rooms_sold` and `room_revenue` for every month or quarter: the app adds them up for
  the trailing twelve months (it never averages occupancy or ADR across periods, and never estimates them).
  - `occupancy`: room-night occupancy as a decimal (78.1% -> 0.781), as printed. And/or `rooms_sold` (occupied or
    sold room nights) and `rooms_available` (available room nights, when printed). Give what is printed; at least
    one of `occupancy` or `rooms_sold` is needed.
  - `adr`: average daily rate in dollars, as printed. When the document prints no ADR, leave it out and give
    `room_revenue` and `rooms_sold`: the app divides them.
  - `room_revenue`: the rooms department revenue of the period (dollars).
  - `management_fee`, `franchise_fee`, `incentive_fee`, `ffe_reserve`: the period's dollars, each as printed and
    each on its own. Leave out a fee the statement does not print.
- **Never invent or estimate** keys, occupancy, ADR, room revenue or square feet. A figure the documents do not give
  is left out; the app then flags the loan (V-IN-60) and does not value it, which is the right outcome.

In `operations` for a hotel:

- Rooms revenue is `base_rent` (once). It must equal the hotel period's `room_revenue`; the app checks that keys x
  days in the period x occupancy x ADR, `room_revenue` and the statement's `base_rent` agree within 2%.
- Every other department (food and beverage, parking, spa, telephone, other operated departments, rentals) is its
  own revenue row: `parking` for parking, `other_income` for the rest, the department's name in `line_label`. Never
  add rooms revenue into them.
- Expenses as printed, one row per line. Fees stay apart: `management_fee` is the base management fee only;
  `franchise_fee` (franchise, royalty, brand and program fees) and `incentive_fee` (incentive management fee) are
  rows of their own, section `opex`. Never add the three together and never put them inside another expense line.
- The FF&E reserve (or replacement reserve, escrow contribution) is `reserves`, section `capital`, never an
  expense. Keep the printed `total_opex` and `noi` as printed; the app restates an NOI printed after the reserve so
  the reserve is deducted once.
- No `rent_schedule`, no `occupancy_pct` from a lease, no TI or leasing commissions for the hotel itself.

## `operations`

One row per statement line per period: `period_start`, `period_end` (`YYYY-MM-DD`, first and last day of the
period), `period_type` (`actual`; `budget` for a budget column), `line_code`, `line_label` (as printed),
`section`, `amount`, optional `recoverable` (true/false only when the statement marks it), optional
`occupancy_pct` (0-1, physical occupancy of the period, on every row of the period when known).

Give every actual period the documents print, each with its own `period_start` / `period_end`: monthly or
quarterly columns, this year's and last year's year-to-date, full years, a T-12. The app builds the latest trailing
12 months from them for the direct cap (see the edge cases above), so never sum columns into a T-12 yourself and
never drop a year-to-date column. Budget columns: `period_type` `budget`. Leave out variance columns. Give
`occupancy_pct` on every row of a period whose occupancy the statement or rent roll states.

`line_code` and its `section`:

- revenue: `base_rent` (gross potential or scheduled rent), `expense_reimbursement` (CAM / operating expense /
  insurance recoveries), `tax_reimbursement` (real estate tax recoveries, only when printed as their own line; a line
  combining taxes with other recoveries stays `expense_reimbursement`), `admin_fee_reimbursement` (an admin or
  overhead fee billed to tenants, only when printed as its own line), `percentage_rent`, `parking`, `utility_reimbursement` (RUBS), `power_reimbursement` (data center power),
  `other_income`, and the deductions `vacancy_loss`, `credit_loss` (bad debt), `concessions` (also loss to lease).
- opex: `real_estate_taxes`, `insurance`, `utilities`, `power`, `repairs_maintenance`, `payroll`,
  `management_fee`, `general_admin`, `marketing`, `janitorial`, `dietary` (seniors), `other_opex`; hotels only:
  `franchise_fee`, `incentive_fee`.
- subtotal: `egi`, `total_opex`, `noi`, `ncf`.
- capital (below NOI): `ti`, `lc`, `capex`, `reserves`.

**Capital items are never operating expenses**, wherever the statement prints them. A leasing commission, tenant
improvement, capital expenditure (roof, parking lot, unit renovations) or replacement reserve line printed among the
operating expenses still gets `lc`, `ti`, `capex` or `reserves` with section `capital`. Keep the printed
`total_opex` and `noi` exactly as printed even when they include it: the app sees that the printed total ties only
with the capital lines and takes them out itself. Say in `notes` which capital lines were printed inside operating
expenses. A line that only sounds capital ("repairs", "roof repairs" as an ordinary expense) stays an expense code.

A line with no exact code goes to the nearest one (landscaping and contract services -> `repairs_maintenance`) and
the original wording stays in `line_label`. Several statement lines with one code are separate rows.

Amounts: plain numbers in dollars (apply "in thousands" scaling yourself). Keep the printed sign: a credit inside a
category is negative. Deductions (`vacancy_loss`, `credit_loss`, `concessions`) are positive magnitudes.

## `appraisal`

Each figure is `{"value": ..., "page": N, "quote": "words as printed"}`. Rates as decimals (6.25% -> 0.0625);
dollars as plain numbers; `effective_date` as `YYYY-MM-DD`.

Required: `effective_date`, `appraiser`, `value_as_is`, `cap_rate`, `noi`, `noi_basis`, `vacancy_pct`,
`occupancy`, `nra_sf`. Optional: `value_as_stabilized`, `discount_rate`, `exit_cap_rate`, `egi`, `base_rent`,
`recoveries`, `other_income`, `total_opex`, `recoverable_opex`, `market_rent`, `file_name`, and the recovery
evidence below.

`noi_basis` (what the capped NOI is): `in_place`, `stabilized`, or `year1_dcf` (first year of the appraiser's DCF).
`market_rent`: one entry per unit type, `{"unit_type", "value", "unit", "page", "quote"}`, `unit` one of
`usd_psf_year`, `usd_psf_month`, `usd_unit_month`, `usd_kw_month`.

Recovery evidence (give each one the appraisal states):

- `market_leasing`: one entry per leasing profile of the market leasing assumptions. The original form,
  `{"unit_type", "recovery_structure", "page", "quote"}` (`recovery_structure` `net` = NNN, net, all expenses passed
  through; `base_year` = full service or modified gross over a base year or expense stop; `gross` = landlord pays every
  expense; `unit_type` as the rent roll names it), still valid. The v2 form adds `profile_id`, `label`, `scope`,
  `space_type`, `floors`, `size_min_sf` / `size_max_sf` / `area_sf`, `basis` and `terms` (the same terms as the appraisal
  JSON's `mla.terms`, each with `from_year` / `to_year`), and `recovery_structure` optional.
- `mla_assignments`: the tenants and suites the appraisal ties to a profile, `{"profile_id", "suite_ids": [...],
  "tenant", "area_sf", "floor", "vacant", "at_expiry", "page", "quote"}`. Each suite id listed is matched to that profile
  on import (the match is written with no model call). A tenant with no suite id is kept in the appraisal's record only.
- `expense_stop_psf` ($/SF/yr), `base_year` (`{"value": 2024, ...}`), `gross_up_occupancy` (95% -> 0.95) when
  stated.

Take the appraisal as stated; do not correct it. Leave `appraisal` out if there is no appraisal.

## `final_transaction_memo` (optional)

The final transaction memo's market leasing, the back-up for the appraisal's when the appraisal is missing or has none
usable (user, 2026-11-27). Figures as above: `{"value", "page", "quote"}`, rates as decimals.

- `file_name`.
- `memo_date`: the memo's own date as printed, `{"value": "YYYY-MM-DD", "page", "quote"}`. Give it whenever the memo
  prints one. When the package has no `appraisal`, it is the date the memo's whole-property market rent is grown from;
  without it that rent is not used.
- `market_leasing` and `mla_assignments`: the same rows and rules as the `appraisal`'s (above). Use them for the
  memo's market rents by space type, unit type or tenant, and its leasing terms (renewal probability, downtime, term,
  free rent, TI, LC).
- A single market rent for the whole property: one `market_leasing` row with a `profile_id`, `scope` `property`,
  `space_type` `property`, and one `market_rent` term, e.g. `{"profile_id": "P1", "label": "<as printed>", "scope":
  "property", "space_type": "property", "terms": [{"name": "market_rent", "value": 13.83, "unit": "usd_psf_year",
  "page": 5, "quote": "..."}]}`. The app uses it for every space type with no market rent of its own. A range ("$6 to
  $62/SF") is never written as a figure: put it in the package's `notes` as printed, with no `market_rent` term for it
  (not its low, high or midpoint, and not two rows). The same holds for the `appraisal`'s `market_leasing`.
- Market rents at a narrower scope (`suite`, `tenant`, `floor`, `size_band`, `retail_role`): one `market_leasing` row
  each with its `profile_id`, `scope` and a `market_rent` term, plus an `mla_assignments` entry listing the rent-roll
  `suite_ids` it covers (ids exactly as in `rent_roll`). Without suite ids the app cannot tie the rent to a suite and
  the space type's or the property's figure is used. By space type: `scope` `space_type` and `space_type` = the
  `unit_type` the rent roll rows use. By unit type (apartments, storage): `scope` `unit_type`, `label` = the unit type
  as the rent roll names it. Order of use for each suite: its own profile, then its space type, then the property
  figure, then the app's library.

Leave it out when the memo is not in the package. When the package has an `appraisal` with leasing rows, those win;
the memo is used only when they are missing.

## `rent_schedule` (optional)

In a document JSON instead (MetIQ's own read), a rent roll's printed schedules are the rent roll JSON's `schedule`,
shaped as `x-read-schemas.rent_schedule` (charges carry `suite_ids` as in the read's rows).

The rent roll's printed future rent steps (an "OBR"/"future rent" schedule per tenant), when it prints them:

```json
"rent_schedule": {
  "steps": [{"suite_id": "1", "kind": "rent", "code": "OBR", "start": "2027-11-01", "amount": 84552.88, "basis": "total_month",
             "status": "explicit", "page": 3, "quote": "11/1/2027 OBR 84,552.88"}],
  "lease_through": [{"suite_id": "1", "through": "2037-10-31", "status": "explicit", "note": "..."}]
}
```

- One step per suite, charge code and date, `amount` in `basis` units for that suite alone; `code` = the printed
  charge code ("RNT", "CAM", "RET"). Each code is its own series: a CAM step replaces the CAM charge only. A charge
  printed for several suites: split it by area and say so in `note`. Use the printed dollar amount, never a printed
  per-SF column (it may divide by another area).
- Include the step in force today; the rent steps must add up to the rent-roll row's rent (otherwise the valuation
  uses the row).
- `kind` `recovery` for a recovery charge (CAM, tax, insurance). The charges in force also go in
  `recoveries_annual`. The valuation bills a suite's printed recovery charges only when one steps after as_of (a
  lone current charge is the billed recoveries); the last step is held to the lease expiry.
- `lease_through` when the schedule runs past the printed expiry (an extension or signed successor lease).
- `status` `ambiguous` when you are not sure what a step is (put the other reading in `note`). An ambiguous suite
  keeps the default rent and escalation: batches run unattended, nobody confirms.

## Checks before writing

- Rent roll: total SF and total annual rent match the roll's printed totals (unit mix: unit counts and occupied
  units match).
- Hotel: no `rent_roll` rows; `hotel.keys` is the room count and `property.nra_sf` is not; each hotel period has an
  `operations` period with the same dates; keys x days x occupancy x ADR is the room revenue, which is the
  statement's `base_rent`.
- Statement, every period: EGI = revenue less deductions; total opex = sum of opex lines (plus any capital lines
  printed inside it); NOI = EGI - total opex. If a printed total does not tie, keep the lines as printed and say so
  in `notes`.
- `property.loan_id` equals `loan_id`; every date is `YYYY-MM-DD`; numbers are JSON numbers (`1580277`, not
  `"1580277"`) with no `$`, `,` or `%`.
- Every document has the `sha256` printed in step 0 (or `notes` says why not).

Uploads: return the JSON as a downloadable file named `{loan_id}_package.json`, then a short list of anything
uncertain. Portfolio folder: save each package in its subfolder (above), then the one-line-per-subfolder summary and
anything uncertain.
