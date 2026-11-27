# Market rent from the rent roll and from the appraisal's MLAs: plan

Status: P1 and P2 built 2026-11-25. P3 and P4 built 2026-11-25 (see the status block below). P5 is not started.

**Status of P3 and P4 (2026-11-25).** Implemented: `avm/ingest/market_rent.py` (MLA mapping, the indexed step, the
V-IN-51..53 messages); the batch wiring in `avm/cli/batch.py` stage d (leased types before the gap fill; unit kernels
through `build_unit_mix(indexed=...)`); `Assumptions.market_rent_basis`; the toggle (Config, Manifest, folder batch, the
Value a Loan run); the workbook basis block (leased types, `ut.<u>.market_rent` links to the formula); the valuation
page rows; migration 14; the `market_rent:` block in `avm.yaml`. Tests: `tests/ingest/test_market_rent_appraisal.py`,
`tests/ingest/test_market_rent_batch_wiring.py`, the P4 precedence test in `tests/ingest/test_market_rent_precedence.py`,
the layout test in `tests/reporting/test_layout_market_rent.py`, parity cases `market_rent-office_001-appraisal_indexed`,
`-extended`, `market_rent-mall_001-mixed` and `market_rent-office_001-quarterly`.

Deviations and gaps, stated plainly:
- Parity cases 5 and 6 are written (`unit_mix-multifamily_001-appraisal_indexed`, `...-roll_wins_over_indexed`): the
  unit kernel's indexed figure and the roll-wins order, recalculated in LibreOffice. The unit-kernel workbook still
  shows `um.mr` as an input; only the leased types get the formula block (basis rows and check cell not added).
- Package: the schema is regenerated from `loan_package_schema()` and the skill zip rebuilt; the SKILL.md rules and
  `rent_roll_date` are in. No multifamily example file was added (the shipped example is industrial only).
- The workbook basis block has no check cell (`actual x (1 + rate)^(months/365.25)` against the stored factor): the
  stored factor is the only figure kept, not the actual and extension split.
- Toggle flip (decided 2026-11-25; narrowed by the user in the 2026-11-25 review, finding 7): a loan with NO MLA read
  for its appraisal is untouched by the toggle: no V-IN-51, no change to any row, identical input flags and hash on or
  off. A loan that has an MLA read gets a V-IN-51 for each unit type that reaches the appraisal step and has no matching
  MLA column or reviewed extract figure. A unit type covered by a rent roll market rent (multifamily) gets no message,
  by the structured unit type the flag carries. Tested in
  `tests/cli/test_batch_market_rent_toggle.py` and `tests/ingest/test_market_rent_review_fixes.py`.
- 2026-11-25 review fixes (P2-P4; `tests/ingest/test_market_rent_review_fixes.py`, `tests/web/test_rent_index_labels.py`):
  (1) a date of value after the analysis start is used unadjusted (factor 1.0) with a V-IN-51 "date of value after
  analysis start; not grown"; never raises. (2) A series that ends before the date-of-value quarter is extension from
  the date of value at the year-1 rate, not a gap; the 2-quarter limit stays a warning (plan Q10). (3) V-IN-51..53
  messages carry their unit type as data (`BasisFlag`); the roll-covered filter reads that field, never the text. The
  loan-level age warning is now named per unit type, so it is dropped with the rest for a roll-covered unit. (4) The
  vintage is resolved once per batch (`BatchEnv.rent_index`, `resolve_rent_index`), passed to every loan and worker,
  and recorded in `RunManifest.rent_index`; a per-run toggle re-resolves it. (5) A missing or locked vintage CSV is a
  `RentIndexError` ("cannot be read"), named per loan. (6) Vintage labels are quarter labels on the manifest (contract),
  every rent index route (422) and `load_vintage`/`load_meta`; a path or quote never reaches a file name or a header.
  (7) Missing figures are named per unit type (above). (8) Extract figures key on the normalised label for unit
  kernels, as the MLA read does. (9) V-IN-51..53 point at the appraisal extract or MLA read, and the rent index
  vintage file for V-IN-52 and the factor band; `APPRAISAL_INDEXED` has the label "appraisal, grown by the rent index"
  in the unit mix note. (10) The valuation page and the batch settings show the effective toggle: on, off, or config
  default (on or off). A retry compares only the settings the earlier run recorded, so an earlier run does not refuse.
- Affected-loan reruns (a loan whose factor changes) are covered at function level (`indexed_market_rents_for`,
  `with_indexed_market_rents`), not by a full `process_loan` run with a seeded index and MLA read.
- A pinned rent index vintage that is not on file is a V-IN-51 warning, never a raise (batch and function level).
- Residential labels match only when the normalised keys are identical (Q8); no MetIQ matching read.


Two features:

1. **Rent-roll market rent (multifamily).** When the rent roll prints market rent, it is the market rent. It beats
   the assumptions library.
2. **Appraisal MLA market rent, grown by actual rent growth (toggle).** Market rent by space type from the original
   appraisal's market leasing assumptions, grown from the date of value to the analysis start by actual rent growth
   for the property type and CBSA. It beats the library when the toggle is on. For multifamily the rent roll still
   wins.

The short version of what the code review found:

- Both figures are **already read by MetIQ and already stored**. No prompt changes, no new template versions, and
  no stored read is invalidated by phases 1 to 3.
- Feature 1 is a **precedence change**, plus one override gap to close and a label for the workbook.
- Feature 2 **re-ranks a mechanism that exists** (`market_rent_from_appraisal`) and swaps its growth factor from the
  library's forecast schedule to actual growth.
- **The repo holds no rent series.** The NCREIF file has returns, cap rate and MVI only. This is the one real gap
  and the main open question (section 6, Q1).

---

## 1. Findings

### 1.1 Market rent precedence today

| # | Finding | Where |
|---|---|---|
| F1 | The documented chain is override, library, appraisal x `G(market_rent_growth)` (V-IN-35), rent-roll `market_rent` average, recent in-place (V-IN-36), all in-place. | `docs/PLAN.md:604`, `avm/reference/library.py:637-712` |
| F2 | `library.market_rent()` implements that chain but **nothing in the live path calls it**. Only tests do (`tests/reference/test_library.py:245`, `tests/review_fixes/test_fields.py:266`). | `avm/reference/library.py:637` |
| F3 | **Unit kernels** (multifamily, self storage, seniors; `UNIT_KERNEL_TYPES`, `avm/contracts/enums.py:82`) take market rent in `build_unit_mix`: the roll's `market_rent` weighted by units, then the indexed appraisal (toggle on), then the library (`unit_market_rent[u]`, else `unit_types[u].market_rent`), then in-place. No override layer (2026-11-25; storage and seniors reversed Q3 the same day). | `avm/ingest/rent_roll.py:425-465` |
| F4 | The engine reads `UnitTypeRow.market_monthly` for multifamily GPR and loss to lease. The row has no source field. | `avm/engine/types/multifamily.py:60-61`, `avm/contracts/inputs.py:152-162` |
| F5 | **Leased kernels**: library resolve (geography first for commercial since 2026-11-24/25, `library.py:397-402`), then `market_rent_from_appraisal` fills unit types the library left empty, then `market_rent_from_contract` (in-place x 1.05, V-IN-36). | `avm/cli/batch.py:605-619` |
| F6 | `market_rent_from_appraisal` has four gates: only where the library gave nothing; only leased kernels; only a **reviewed** extract; only an appraisal at most 3 years old (`APPRAISAL_MARKET_RENT_MAX_YEARS`, user decision 2026-11-23). It grows by the library's **forecast** schedule, not by actual growth. | `avm/cli/batch.py:147-185`, `library.py:608-624` |
| F7 | Unit-kernel library rows must match the unit type exactly (`require_unit_type`). The shipped library has only synthetic rows (`1br`, `2br`), so a real roll with floor plans such as `A1` already falls through to the roll's market rent. Feature 1 matters when the library does match. | `library.py:404-406`, `avm_data/reference/assumptions/assumptions.csv:148-149` |
| F8 | **Override gap for unit kernels.** `build_unit_mix` runs at `assemble.py:240`; overrides are applied later at `assemble.py:435`; `unit_mix=mix.rows` at `:484` uses the earlier result. `apply_overrides` updates `unit_types[u].market_rent` but not `unit_market_rent[u]`, which `build_unit_mix` reads first. An override of a multifamily market rent therefore does not appear to reach `market_monthly`. Confirm with a test in phase 1 and fix there. | `avm/ingest/assemble.py:240,435,484`, `avm/ingest/overrides.py:191-200`, `rent_roll.py:453` |
| F9 | Source labels: `MarketRentSource` (`override`, `library`, `appraisal_grown`, `appraisal`, `rent_roll_market`, `recent_in_place`, `all_in_place`, `in_place`). They travel in `InputContext.market_rent_source`, not in `EngineInput`. V-IN-35 and V-IN-36 read them. | `avm/contracts/enums.py:410-434`, `avm/validation/rules_input.py:622-630`, `avm/validation/context.py:74` |

### 1.2 What the rent-roll read already returns

| # | Finding | Where |
|---|---|---|
| F10 | The floor-plan summary read (last pages first) returns `market_rent_monthly` = the **average** market or street rent per unit type. | `avm/ai/prompts.py:280-296`, template `extract_floor_plan.v5` (`prompts.py:962`) |
| F11 | The unit-mix read (no printed summary) returns `market_rent_monthly` = the **total** monthly market rent of the type's units, and `vacant_market_rent_monthly`. Prepare divides by units. | `prompts.py:515-547` (`extract_unit_mix.v5`), `avm/ingest/collateral.py:1005-1006` |
| F12 | Prepare aggregates to one row per unit type and writes `market_rent` = unit-weighted average $/unit/month, **rounded to whole dollars**. | `collateral.py:1218-1238` |
| F13 | `RentRollRow.market_rent` exists (for a `unit_month` row it is $/unit/month). | `avm/contracts/files.py:133` |
| F14 | **The loan package already carries it.** `LoanPackage.rent_roll` is a tuple of `RentRollRow`; the shipped schema has `market_rent`; the skill says "`market_rent` = market rent per unit per month when stated" and "the floor-plan summary is usually on the last 1-3 pages: use it". | `avm/ingest/package.py:152`, `skills/avm-loan-package/references/loan_package.schema.json:486`, `skills/avm-loan-package/SKILL.md:274-279` |
| F15 | The package has no rent-roll date. `LoanRow.rent_roll_date` exists as an optional `loans.csv` column (V-IN-13). | `package.py:142-160`, `avm/contracts/files.py:92` |

### 1.3 What the appraisal reads already return

| # | Finding | Where |
|---|---|---|
| F16 | The main appraisal read does **not** return market rent. `market_rent` and `published_dcf` are skipped ("left to the reviewer in v1"). `AppraisalExtract.market_rent` is filled only by a loan package (`PackageAppraisal.market_rent`) or by a reviewer. | `avm/ai/schemas.py:191-199`, `package.py:242` |
| F17 | A separate MLA read exists (`extract_appraisal_mla.v3`). Per space type it returns `market_rent` (unit as printed), `market_rent_growth`, `rent_escalation`, `renewal_probability`, `renewal_rent_adjustment`, `term_new_months`, `term_renewal_months`, `downtime_months`, `free_rent_new_months`, `free_rent_renewal_months`, `ti_new`, `ti_renewal`, `lc_new`, `lc_renewal`, `recovery_type`, `recovery_structure`, `area_sf`. Each entry has `space_type_label` (as printed), `space_type` (MetIQ's class: a leased space type, `residential` or `property`), `value`, `unit`, `page`, `quote`. | `avm/ai/prompts.py:726-777`, `avm/ai/documents.py:102-120,167-177,328-372` |
| F18 | The read is stored as `properties/{loan}/origination/appraisal_mla.json` (`avm.appraisal_mla.v1`), tied to the appraisal's sha256, and in the history table `appraisal_mla`. It is taken as stated; nothing checks it. | `collateral.py:1648-1657,2009-2045`, `avm/store/history.py:82-89`, `avm/cli/batch.py:120-135` |
| F19 | Only its `recovery_structure` entries feed the valuation today, keyed by `space_type` matching the cohort's unit type. Market rent and the other terms are recorded and unused (user, 2026-11-22: "we will consider later if and how we want to use that information in the engine"). | `avm/ingest/assemble.py:673-684`, `prompts.py:723-725` |
| F20 | Package mode writes `appraisal_mla.json` with `recovery_structure` entries only. A package's market rents go to `extract.market_rent`, already keyed by the model's unit type. | `package.py:247-260,242` |
| F21 | Date of value: `AppraisalExtract.effective_date` (`Sourced[date]`). It already sets the start quarter of the NCREIF index series. | `avm/contracts/files.py:285`, `batch.py:624-627` |
| F22 | The stored-read key of the MLA read is `sha256("{appraisal sha}:appraisal_mla:{template id}")`. A new template id would mean a new paid read of every appraisal. | `avm/cli/prepare_ai.py:257-259` |

### 1.4 Market data in the repo

| # | Finding | Where |
|---|---|---|
| F23 | `ncreif_series.csv` columns: `income_return, capital_return, price_change, total_return, cap_rate, prop_count, mvi`. **No rent, no NOI level, no NOI growth.** | `avm_data/reference/ncreif/ncreif_series.csv` header, `avm/contracts/inputs.py:620-643` |
| F24 | The market builder queries `SUM(NOI), SUM(MV), SUM(MVLag1), SUM(CapEx), SUM(PSales), SUM(Denom), COUNT(MV)` and the MVI sums. The README's manual export lists `NOI_G` and `NOILag1_G` (same-property NOI sums) but the builders do not store them. | `scripts/build_ncreif_market.py:40-42`, `avm_data/reference/ncreif/README.md` |
| F25 | Cut resolution and fallback exist for NCREIF: subtype x CBSA, type x CBSA, subtype x division, type x division, type x region, subtype national, type national, all-property national; `min_prop_count`; partial cuts are listed in `skipped_cuts` and flagged V-IN-32; masked cuts are absent rows. | `avm/reference/ncreif.py:14-30,271-292` |
| F26 | CBSA to NCREIF division and region: `reference/geo/cbsa_ncreif.csv`, 2020-Census first, then 2010. | `ncreif.py:255-268`, `docs/PLAN.md` C.8a |
| F27 | NCREIF licence is unconfirmed; `index.embed_series: false` keeps series values out of workbooks and output files. | `avm_data/reference/ncreif/LICENSE_STATUS.md`, `avm/contracts/config.py:44` |
| F28 | No CoStar, RealPage, Yardi, Green Street or other rent series is in the repo. `avm_data/reference/` holds `assumptions`, `config`, `geo`, `ncreif`, `rates` only. | directory listing |

### 1.5 Hashing and partial reruns

| # | Finding | Where |
|---|---|---|
| F29 | `EngineInput.input_hash` covers every field, provenance included. | `avm/contracts/inputs.py:747-749` |
| F30 | `additive_field` leaves a field out of the dump and the hash while it equals its default. | `avm/contracts/base.py:48-63` |
| F31 | A partial run refuses when any `_vintages` key, the config hash or the code version differs from the existing output. | `avm/cli/batch.py:1080-1088,1201-1220` |
| F32 | A partial run also refuses when a kept loan's `input_hash` changed. This check alone identifies the loans a change touches. | `batch.py:1135-1149` |
| F33 | Precedent for market data that must not block partial runs: the forward curve is embedded per floating loan and recorded in `RunManifest.rate_curves`, not in `_vintages`. | `docs/LOAN_SCHEDULE_PLAN.md:12,425`, `avm/contracts/results.py:601` |
| F34 | Precedent for a per-batch run setting: `recoveries_t12_ratio` (Manifest, Settings, assemble, folder batch store and migration, web select, `_vintages` when on). | `avm/contracts/files.py:64`, `config.py:184`, `assemble.py:220`, `avm/web/folder_batch.py:99-182`, `avm/store/migrations.py:500`, `batch.py:1215` |

---

## 2. Feature 1: rent-roll market rent for multifamily

### 2.1 Data captured

Nothing new has to be read.

| Item | Value |
|---|---|
| Grain | One figure per unit type (floor plan), as the roll's summary prints it or as MetIQ totals it from the unit list |
| Unit | $ per unit per **month** (`RentRollRow.market_rent` on a `unit_month` row) |
| Effective date | The rent roll's date (`LoanRow.rent_roll_date`; MetIQ's classification `as_of_date` in document mode) |
| Read order | Unchanged: floor-plan summary on the last 1 to 3 pages first (`extract_floor_plan.v5`), the whole roll (`extract_unit_mix.v5`) only when there is no summary |
| Stored reads | All stay valid. No template changes |

### 2.2 Loan package and skill

The JSON already has the field (F14). The changes are small and optional fields only, so the format id stays
`avm.loan_package.v1`.

1. **`LoanPackage.rent_roll_date: date | None`** (new, optional). Import writes it to the loan's `loans.csv`
   `rent_roll_date`. Today a package loan has no rent-roll date, so the market rent has no effective date and
   V-IN-13 cannot run.
2. **`SKILL.md` wording** (units section, `SKILL.md:274-279`). Replace "market rent per unit per month when stated"
   with a rule that reads as a requirement:
   - when the roll prints a market, street or scheduled rent for the unit type, `market_rent` is required;
   - it is the average per unit per month for the type, over all units of the type (occupied and vacant);
   - never fill it from in-place rent, from the appraisal or from an estimate; leave it out when the roll prints none;
   - say that the app uses it as the property's market rent ahead of its assumption library.
3. **Regenerate** `skills/avm-loan-package/references/loan_package.schema.json` (`avm package-schema`), add
   `rent_roll_date` and a `market_rent` on a unit-type row to a multifamily example, and rebuild
   `skills/avm-loan-package.zip`. Tests that pin these: `tests/ingest/test_package.py:116` (schema) and `:202` (zip).
4. `document_read_rules.md` is generated from the prompts and does not change.

### 2.3 Precedence change

New order for **multifamily**, per unit type (user, 2026-11-25; no override or user edit layer applies to multifamily market rent):

1. **Rent-roll market rent** (first; it beats everything)
2. Appraisal market rent grown by the rent index (feature 2, P2-P4, only when the toggle is on and it maps). Not in P1;
   the chain is built so it slots in here
3. Library unit-type row
4. In-place rent (V-IN-36, unchanged)

Rules for step 2:

- Used for a unit type when at least one of its rows carries a market rent greater than zero. It is the
  unit-weighted average over the rows that carry it (today's arithmetic, `rent_roll.py:444-447,461`).
- Decided **per unit type**. A roll that prints market rent for some floor plans and not others uses it where
  printed and the next source elsewhere.
- Not used, with a warning, when the figure is zero or outside the catalog's monthly bounds
  (`usd_unit_month` [0, 25000], `docs/PLAN.md` C.8). The next source applies. The batch never stops for this.
- No growth from the rent-roll date to the analysis start. A roll older than 12 months already fails V-IN-13, so the
  gap is short, and the roll's figure is the owner's current asking rent. See Q4.
- Self storage and seniors take the same order as multifamily (user, 2026-11-25). See Q3.

Where the code changes:

- `build_unit_mix` (`avm/ingest/rent_roll.py:425`) takes the property type and the order above. It returns the
  source and a short note per unit type.
- **Override (F8).** The gap was real (an override of `unit_types.<u>.market_rent` never reached `market_monthly`;
  confirmed by a probe, 2026-11-25). Fixed for self storage and seniors: the unit mix is built after overrides, and an
  override is the first source there. Multifamily market rent has no override layer (user, 2026-11-25): its unit mix is
  built from the library before overrides, so an override cannot reach it (tested).
- `library.market_rent()` (`library.py:637`) is not on the live path (F2). Either reorder it to match and document
  it as the reference chain, or delete it with its tests. Recommendation: reorder it and add a `property_type`
  argument, so the documented chain and the code agree in one place.

### 2.4 Contract change

`UnitTypeRow.market_source: MarketRentSource | None = additive_field(None)` and
`UnitTypeRow.market_note: str | None = additive_field(None)` (`avm/contracts/inputs.py:152`). The note says, for
example, "rent roll dated 2026-09-30, 212 of 212 units".

The label has to be inside `EngineInput`: the workbook is built from the `EngineResult` alone
(`avm/reporting/layout.py:236,3094`), and today the label travels only in `InputContext.market_rent_source` (F9),
which the workbook never sees.

Hash effect, stated plainly:

- **Recommended: write the two fields for multifamily rows only.** Self storage and seniors rows keep them at the
  default, so their input hashes do not change. Leased types are untouched.
- Every **multifamily** loan gets a new input hash once. That includes multifamily loans already on the roll's
  market rent, whose value does not change. This cannot be avoided if the workbook is to show the source for them.
- The value itself changes only for multifamily loans that had both a matching library row and a market rent on the
  roll.
- Golden fixtures and tests that pin a multifamily input hash are regenerated in phase 1 (hashes are pinned under
  `tests/reporting/` and `tests/types/`).
- The alternative is to write the fields for every unit-kernel row, which is simpler to explain but rehashes self
  storage and seniors loans for no change in value (Q15).
- Not gated by a toggle: the user asked for it as the rule. See Q2 if a switch is wanted.

### 2.5 Validation

All warnings. None blocks a batch.

| Code | Severity | Fires when |
|---|---|---|
| V-IN-49 | warn | The roll printed a market rent for a unit type but it was not used (zero, or outside the monthly bounds). Names the source used instead |
| V-IN-50 | warn | Rent-roll market rent used and the ratio to in-place rent for the type is outside a band (default 0.70 to 1.50, threshold in `validation:` config). The figure is still used |

V-IN-36 and its 0.20 DCF confidence deduction are unchanged. `rent_roll_market` raises no flag of its own, as today.
V-IN-47 is unused in the code but sits between two used codes, so the new codes start at 49.

### 2.6 Workbook and web

- Unit mix block (`avm/reporting/layout.py:1081-1094`): two text columns **after** "SF per unit": "Market rent
  source" and "Source note". Appending keeps every existing cell reference where it is. No formula changes.
- `avm/reporting/notes.py:513` (GPR) and the unit mix notes: say market rent comes from the rent roll when printed.
- Valuation page (`avm/web/assumptions_used.py:40-42`): show the market rent used and its source from the unit mix,
  not only `unit_market_rent`.
- Collateral workbook: no change (it already shows the roll's market rent, `avm/ingest/collateral_workbook.py:174`).

### 2.7 Tests

- `tests/ingest/test_rent_roll.py`: roll beats a matching library row (multifamily); library still first for self
  storage and seniors; per-unit-type fallback; zero and out-of-bounds fall back with V-IN-49; an override never changes
  multifamily market rent (over the roll, or in the library's place)
  (F8 regression test).
- `tests/reference/test_library.py`: the reordered `market_rent()` chain.
- `tests/validation/`: V-IN-49, V-IN-50.
- `tests/ingest/test_package.py`: `rent_roll_date` round trip; schema and zip pins.
- `tests/reporting/test_workbook_parity.py`: a recalc case `unit_mix-multifamily_001-rent_roll_market` (roll rent
  differs from the library row). The formulas do not change, but the layout does, so the case is required.
- Replay fixtures only. No MetIQ call.

---

## 3. Feature 2: appraisal MLA market rent grown by actual rent growth

### 3.1 Source of the appraisal market rent

One function, `appraisal_market_rents(extract, mla_entries)`, returns candidates in this order:

1. **MLA read entries** with `name == "market_rent"` and a numeric unit (`appraisal_mla.json`, F17-F18). This is the
   source in document mode, where the main extract has no market rent (F16).
2. **`extract.market_rent`** (F16, F20). This is the source for loan packages and reviewer-entered figures. It is
   already keyed by the model's unit type.

No new read and no new template. `appraisal_mla.json` is read as it is on disk, whichever template version wrote
it (v1 to v3 all carry `market_rent` entries), so nothing is re-read.

Appraisals prepared before the MLA read existed (before 2026-11-22) have no `appraisal_mla.json`. Those need one MLA
read each. That is a first read, not a re-read, it costs money, and it is **asked for before it runs** and sent
through the Batch API. Until then such loans fall back with a warning.

### 3.2 Mapping MLA space types to the model's unit types

**Leased kernels.** Match on `space_type` (MetIQ's classification) equal to the cohort's unit type. This is the join
`appraisal_market_structures` already uses (`assemble.py:673-684`). No code reads the printed label.

| Case | Treatment |
|---|---|
| One MLA column for the space type | Use it |
| Several columns map to one space type, all with `area_sf` entries | Area-weighted average, noted |
| Several columns, no areas, values within 10% of each other | Simple average, warning |
| Several columns, no areas, values further apart | Ambiguous: not used, warning, next source |
| `unit` is `text` (for example "$0.50/SF annually") | Not used, warning, next source |
| Unit does not fit the quantity (per unit for a leased type, per SF when the property runs on kW) | Not used, warning (today's rule, `batch.py:157-158,172-173`) |
| `usd_psf_month`, `usd_unit_year` | Converted by arithmetic to the annual per-quantity figure |
| A model unit type with no MLA column | Next source |

**Unit kernels** (`space_type == "residential"`). The MLA label is the appraisal's unit type as printed; the roll's
unit types are keyed by `_unit_type_key` (`collateral.py:1207`). Phase 4 matches only when the two keys are identical
after that same normalisation. Anything else is not used, with a warning. For multifamily the roll's market rent
wins anyway, so this matters mainly when the roll prints none. A MetIQ label-matching read is an option, not part
of the default plan (Q8).

### 3.3 Date of value and the four existing gates

Base date `d0` = `extract.effective_date`. End date `d1` = the analysis start (`analysis_start_for(as_of)`,
`avm/contracts/periods.py:60`).

| Existing gate (F6) | With the toggle on |
|---|---|
| Fills only where the library gave nothing | Removed: the appraisal figure **replaces** the library row |
| Leased kernels only | Extended to unit kernels in phase 4, below the rent roll for multifamily |
| Reviewed extract only | Kept. The date of value comes from the extract, and an unreviewed extract feeds nothing today (V-APP-01). Package imports are approved on import. Not reviewed: fall back with a warning (Q7) |
| Appraisal at most 3 years old | Replaced by `max_appraisal_age_years`, default 10, for this path only. The 3-year cap was set for growth by a forecast schedule; with actual growth the reason for it is weaker, and origination appraisals are often older than 3 years. Older than the limit: fall back with a warning (Q6) |

With the toggle off, `market_rent_from_appraisal` behaves exactly as today (gap fill, forecast schedule, 3 years,
V-IN-35).

### 3.4 The rent growth series

**What is missing.** There is no market rent series in the repo (F23, F28). NCREIF does not publish one in the
fields the builders pull. This has to be decided before phase 2 (Q1).

**Recommended design: a source-neutral rent index store, filled by upload.**

- File: `avm_data/reference/rent_index/rent_index.csv`, with a downloadable template.
- Columns: `vintage` (the quarter the file was published for), `yyyyq`, `property_type` (the app's own types),
  `subtype` (optional), `geo_level` (`cbsa`, `division`, `region`, `national`), `geo_code`, `cbsa_vintage`,
  `rent_index` (a level; any base) **or** `rent_growth_q` (quarter-over-quarter, decimal), `obs_count` (optional),
  `source`, `as_of`.
- Loader: `avm/reference/rent_index.py` (`RentIndexStore`), a typed CSV parse of a structured upload, the same kind
  of file as `assumptions.csv`. Import command: `avm rent-index import FILE --vintage 2026Q3`, which validates and
  appends or replaces that vintage. Immutable per vintage, with a `.meta.json` (sha256, source, rows), like the rate
  snapshots.
- Candidate sources, for the user to pick and license: CoStar or Moody's CRE market asking rent by metro and type;
  RealPage or Yardi Matrix for apartments; Green Street. The app does not fetch any of them.

**Fallback source: REMOVED (2026-11-25, on hold).** The NCREIF same-property NOI proxy below is not built and its code is gone; only uploaded CBSA series are used. Kept here as history only:

- Add `noi_growth` to the NCREIF build from `SUM(NOI)` and `SUM(NOILag1)` over `PartialSaleQtr = 0 AND NOILag1 IS
  NOT NULL` (the official template; the README export already lists these sums, F24). Write it into the same rent
  index file with `source = ncreif_noi_proxy`.
- Caveats that the plan does not hide: NOI is not market rent. It moves with occupancy and expenses, lags market
  rent where leases are long (office, retail), is seasonal by quarter, and is noisy for small CBSA cuts. It is a
  proxy and is labelled as one in the workbook and in a warning.
- Building it needs a licensed NCREIF pull (never in tests or batches). Ask before running it.

**Cut resolution**, the same shape as `ncreif._chain` (F25), for the type and CBSA:

1. subtype x CBSA
2. type x CBSA
3. subtype x division
4. type x division
5. type x region
6. subtype national
7. type national

- No all-property step. If nothing resolves for the type, the appraisal figure is not used and the next source
  applies, with a warning.
- A cut is usable when it has every quarter from the quarter of `d0` to the last published quarter and, when
  `obs_count` is present, meets `min_obs` (default 20, the NCREIF default). A cut with some but not all quarters is
  never skipped silently: it is named in the warning (as `skipped_cuts` does).
- Masked NCREIF cuts (fewer than 3 properties or managers) are absent rows, so they fall down the chain by the same
  rule.
- Division and region come from `cbsa_ncreif.csv` (F26). A CBSA missing from the crosswalk goes straight to the
  national steps.
- Any step below type x CBSA raises a warning naming the cut used.

**Vintage and partial reruns.**

- The vintage used is the latest on file, or the one pinned by `Manifest.rent_index_vintage` (new, optional,
  `None` = latest), as `rate_curve_date` pins the forward curve.
- The vintage is **not** a `_vintages` key and is **not** written into `EngineInput`. It is recorded in
  `RunManifest.rent_index` (new, additive, informational), as `rate_curves` is (F33).
- What is hashed per loan is the growth factor (6 decimals), the cut description, the last quarter used and the
  number of quarters extended (3.6). A new vintage therefore makes a loan stale only when its own factor or cut
  changes, and `_check_carried_inputs` (F32) names exactly those loans.

### 3.5 Growth formula

Quarterly compounding with partial quarters at the ends:

```
G_actual = product over quarters q in [Q(d0), Q_last] of (1 + g_q) ^ w_q
```

- `g_q` = the series' growth in quarter `q` (`rent_index_q / rent_index_(q-1) - 1`, or `rent_growth_q`).
- `w_q` = the share of quarter `q` that lies inside `[d0, d1]`, by months. 1 for a whole quarter; a fraction for the
  quarter holding `d0` and the quarter holding `d1`.
- `Q_last` = the earlier of the quarter of `d1` and the series' last published quarter.

When the series ends before the analysis start:

```
G = G_actual x (1 + r_1) ^ (months_from_series_end_to_d1 / 12)
```

- `r_1` = year 1 of the library's `market_rent_growth` schedule (the model's own forecast for that stretch).
- A warning when the extension is longer than 2 quarters (the same limit as `index.max_lag_quarters`).
- When the series starts after `d0`, the cut is incomplete and the chain moves down. If no cut covers `d0`, the
  appraisal figure is not used.

Market rent at the analysis start:

```
MR_u = base_u x round(G, 6)                  # annual per quantity; a monthly base is x12 first
```

The product is **not rounded**. Python's `round` sends ties to the even digit and Excel's `ROUND` sends them away
from zero, so a rounded product could differ between the engine and the workbook. The factor is rounded once, in
code, and stored; the engine and the workbook both multiply the stored base by the stored factor. (Today's gap-fill
path rounds the product to 4 places, `batch.py:181`; it has no workbook formula, so it is left alone.)

From the analysis start on, the engine grows it by the library's `market_rent_growth` schedule as today. The
feature changes the starting level only.

### 3.6 Contract changes

All additive.

| Field | Meaning |
|---|---|
| `Assumptions.market_rent_basis: dict[str, MarketRentBasis] = additive_field(default_factory=dict)` | Per unit type, written **only** when the market rent came from the indexed appraisal figure |
| `MarketRentBasis` (new) | `base_value`, `base_unit`, `base_date`, `growth_factor`, `growth_to`, `series_source`, `cut` (description and level rank), `last_quarter`, `extension_months`, `extension_rate`, `locator` (page), `raw_text` (quote), `mla_label` |
| `MarketRentSource.APPRAISAL_INDEXED = "appraisal_indexed"` | New label. Not in `MARKET_RENT_FROM_APPRAISAL`, so V-IN-35 does not fire for the intended source |
| `Config.market_rent.from_appraisal: bool = False` | The toggle's default, in `reference/config/avm.yaml` |
| `Manifest.market_rent_from_appraisal: bool \| None = additive_field(None)` | The toggle per batch. `None` = the config default |
| `Manifest.rent_index_vintage: Quarter \| None = additive_field(None)` | Optional pin |
| `Config.market_rent: MarketRentSettings` (additive) | `from_appraisal` (above) and the parameters: `max_appraisal_age_years` 10, `min_obs` 20, `max_extension_quarters` 2, `factor_band` (0.60, 2.00), `embed_series` false (`min_obs` and `embed_series` are RESERVED: read by no code yet, review 2026-11-25) |
| `RunManifest.rent_index: dict[str, str]` (additive) | Vintage, file sha256, source |

Quarterly series values are not embedded while `market_rent.embed_series` is false: only the factor and the cut go
into the input and the workbook. This follows the NCREIF licence position (F27). An uploaded third-party series
carries its own licence terms.

### 3.7 Toggle semantics

- **Off (default): today's behaviour, byte for byte.** No new field is written, so every input hash is unchanged.
- **On:** per unit type the order becomes

  | Kernel | Order |
  |---|---|
  | Multifamily | **rent roll**, appraisal indexed, library, in-place (no override layer; 2026-11-25) |
  | Self storage, seniors | **rent roll**, appraisal indexed, library, in-place (no override layer; same as multifamily, 2026-11-25, Q3 reversed) |
  | Leased | override, appraisal indexed, library, appraisal x forecast (gap fill, V-IN-35), in-place x 1.05 (V-IN-36) |

- **Where the toggle lives.** The default is in Config: `market_rent.from_appraisal: false` in
  `reference/config/avm.yaml`. A batch can override it: `Manifest.market_rent_from_appraisal` (`None` = use the
  config default), set from the folder batch settings with a select on the batch page. The plumbing follows
  `recoveries_t12_ratio` (F34) except in two respects, below.
- **It is not put in the engine's `Settings`.** Market rent is resolved before the engine runs, so the engine does
  not need the switch. Writing it into `Settings` would change the input hash of every loan in the batch, including
  loans it does not affect. What the engine and the workbook need is in `market_rent_basis` (3.6).
- **Recommended: it is not a `_vintages` key.** Flipping the per-batch override then changes the input hash only of
  loans whose market rent actually changes, and the carried-input check (F32) lists those loans for `--loans`. Loans
  with no appraisal market rent, and multifamily loans using the roll, are carried forward. This is the "rerun only
  what a change touches" rule. The precedent forces a full batch instead; that is the alternative (Q5).
  - In practice: `_settings_dict` (`avm/web/folder_batch.py:380-384`) feeds the folder batch's vintages
    (`recovery_mode` is there today). The new setting must **not** be added to it, or it becomes a `_vintages` key
    anyway. Check `env.source.vintages` (`batch.py:1210`) when implementing.
- **Changing the Config default does force a full run**, because the config hash changes (F31). So do the parameters
  in `Config.market_rent`. Use the per-batch override to try the feature on one batch; change the config default
  when it becomes the house rule.
- This places the switch in Config and the Manifest, not in `Settings`. That is a deliberate narrowing of
  "Settings/Config", for the hash reason above.

### 3.8 The other MLA terms (TI, LC, downtime, renewal probability, free rent, terms)

Recommendation: **not in this feature. Keep them from the library.**

- Market rent is property specific and can be rolled forward by a rent index. That is the case the user made.
- TI and LC dollars are dated like rent but have no growth series in the repo. Renewal probability, downtime and
  free rent are the appraiser's judgement at one point in the cycle, and the library is the house view kept current.
- Taking every term from the appraisal moves the valuation toward a copy of the appraisal's DCF, which weakens it as
  an independent value.
- They are already read and stored (F17), so a later, separate toggle costs no new reads. It is phase 5 and off by
  default: unitless terms as stated; TI grown by the library's leasing cost growth; LC rate as stated.
- The recovery structure keeps coming from the MLA as it does today (F19).

### 3.9 Validation

All warnings. None blocks a batch. The appraisal is taken as stated: no rule looks for mistakes in it.

| Code | Fires when |
|---|---|
| V-IN-51 | Toggle on, and the appraisal market rent was not used for a unit type. The message names the reason (no MLA file, no column for the space type, text unit, ambiguous columns, unit mismatch, appraisal older than the limit, extract not reviewed, no label match for a residential type) and the source used instead |
| V-IN-52 | The growth series used is not type x CBSA (names the cut and any skipped partial cuts), or it ended before the analysis start (names the months extended and the rate), or the source is the NOI proxy |
| V-IN-53 | The cumulative factor is outside `factor_band`, or the appraisal is more than 5 years old. The figure is still used |
| V-IN-35 | Unchanged, gap-fill path only |

No confidence deduction is attached to the new codes by default (Q9).

### 3.10 Workbook

The workbook must show the source and the growth applied, with live formulas.

- New block "Market rent basis" on the assumptions tab, one row per unit type that has a `market_rent_basis` entry:

  | Column | Kind |
  |---|---|
  | Unit type | label |
  | Source ("Appraisal MLA, page 47") | text |
  | Appraisal market rent | input |
  | Date of value | input |
  | Growth series and cut ("Office x CBSA 16984") | text |
  | Last quarter of actual growth | text |
  | Growth factor, actual | input |
  | Months extended, extension rate | inputs |
  | Growth factor, total | input: the stored 6-decimal factor. Beside it, a check cell recomputes `actual x (1 + rate) ^ (months / 12)` and shows the difference |
  | Market rent at analysis start | formula: `base x factor`, no rounding (3.5) |

- The unit type's market rent cell (`ut.{u}.market_rent`, used at `layout.py:1160` and Rollover column 20 at
  `:1289`; `um.mr` at `:1092` for unit kernels) becomes a **link to that formula cell** for those unit types. For
  every other unit type it stays the input cell it is today, so existing workbooks and parity cases do not change.
- Quarterly growth values are listed under the block only when `market_rent.embed_series` is true.
- `avm/reporting/notes.py` entries for the new cells ("What / Calc / Feeds"), and the "Market rent MR_u" note
  (`notes.py:472`) no longer says "library market_rent" only.
- Valuation page (`avm/web/assumptions_used.py`): market rent source, base, date of value and factor per unit type.

Parity cases (`tests/reporting/test_workbook_parity.py`), each a recalc:

1. `market_rent-office_001-appraisal_indexed` (whole quarters, type x CBSA)
2. `market_rent-office_001-appraisal_indexed-extended` (series ends before the analysis start)
3. `market_rent-mall_001-mixed` (one unit type indexed, one from the library)
4. `market_rent-office_001-quarterly` (quarterly frequency)
5. `market_rent-multifamily_001-appraisal_indexed` (phase 4; roll prints no market rent)
6. `market_rent-multifamily_001-roll_wins` (phase 4; toggle on, roll prints market rent)

### 3.11 Tests

- `tests/reference/test_rent_index.py`: load and validation; the fallback chain step by step; partial cut skipped
  and named; `min_obs`; 2020 then 2010 CBSA vintage; growth by hand for whole and partial quarters; series ending
  early; series starting late; index-level and growth-rate inputs give the same factor.
- `tests/cli/test_rent_index_cli.py`: import, immutability, meta file.
- `tests/ingest/test_market_rent_appraisal.py`: MLA entries first, extract second; every row of the mapping table in
  3.2; unit conversion; the review gate; the age limit; toggle off equals today (hash equality on the golden inputs).
- `tests/cli/test_batch.py`: flipping the toggle makes only loans with a usable appraisal market rent stale; a new
  rent index vintage makes only loans whose factor changed stale; no network call in a batch.
- `tests/validation/`: V-IN-51 to V-IN-53; V-IN-35 not raised for `appraisal_indexed`.
- `tests/web/`: batch setting saved and shown; valuation page rows.
- `tests/contracts/test_models.py`: additive fields absent from the dump at their defaults.
- MLA and rent-roll reads come from replay fixtures. The rent index in tests is synthetic. No real MetIQ call and no
  NCREIF call.

---

## 4. Phases

| Phase | Scope | Acceptance |
|---|---|---|
| **P1 Rent roll wins (multifamily)** | 2.2 to 2.7: precedence in `build_unit_mix`, override fix, `UnitTypeRow.market_source` and note, V-IN-49 and V-IN-50, unit mix columns, valuation page, package `rent_roll_date`, skill wording, schema and zip | A multifamily loan with a matching library row and a market rent on the roll values at the roll's rent. No override changes multifamily market rent (tested). Self storage, seniors and every leased type produce the same values as before. Parity case passes. No template id changed. Multifamily golden hashes regenerated; self storage, seniors and leased golden hashes unchanged |
| **P2 Rent index store** | 3.4: template, loader, import command, resolver, growth factor function, `RunManifest.rent_index` | Factor matches a hand calculation for whole, partial, extended and late-starting windows. Chain and warnings as specified. Nothing in a valuation changes |
| **P3 Appraisal indexed market rent, leased types** | 3.1 to 3.3, 3.5 to 3.7, 3.9, 3.10: unified source, mapping, toggle in manifest and folder batch, `market_rent_basis`, V-IN-51 to V-IN-53, workbook block, valuation page | Toggle off: every golden input hash is unchanged. Toggle on: an office loan's market rent equals base x factor, the workbook recalculates to the engine value, and flipping the toggle makes only affected loans stale. Parity cases 1 to 4 pass |
| **P4 Unit kernels and packages** | Residential label match (identical keys only); multifamily order with the roll first; package `market_leasing` extended with optional market rent, or `extract.market_rent` used as is | Multifamily with a roll market rent is unchanged by the toggle. Without one, a matching appraisal unit type is used. Parity cases 5 and 6 pass |
| **P5 Optional** | NCREIF NOI proxy builder; MetIQ label-matching read for residential types; separate toggle for the other MLA terms | Each behind its own decision in section 6 |

P1 has no dependency on the open questions and can start now. P2 and P3 need Q1 answered.

### Files

Create:

- `avm/reference/rent_index.py`
- `avm/cli/rent_index.py` (import and check commands, registered in `avm/cli/main.py`)
- `avm/ingest/market_rent.py` (the unified appraisal source, the mapping, the precedence for leased types; moves
  `market_rent_from_appraisal` and `market_rent_from_contract` out of `cli/batch.py`)
- `avm_data/reference/rent_index/` (template, README with the licence note)
- the test files named in 2.7 and 3.11

Modify:

- `avm/ingest/rent_roll.py` (`build_unit_mix`), `avm/ingest/assemble.py` (unit mix built from the library before overrides; source labels, basis)
- `avm/reference/library.py` (`market_rent()` order)
- `avm/contracts/inputs.py` (`UnitTypeRow`, `Assumptions.market_rent_basis`, `MarketRentBasis`), `enums.py`
  (`APPRAISAL_INDEXED`), `files.py` (`Manifest`), `config.py` (`MarketRentSettings`), `results.py`
  (`RunManifest.rent_index`), `contracts/__init__.py`
- `avm/cli/batch.py`: stage d only (`batch.py:605-619`), a few lines calling `avm/ingest/market_rent.py`.
  **Another agent is editing this file for loan schedules. Sequence this change after that work lands and keep it to
  that block.**
- `avm/ingest/package.py` (`rent_roll_date`; phase 4 market leasing), `skills/avm-loan-package/SKILL.md`, the
  schema, the example, the zip
- `avm/validation/rules_input.py` (V-IN-49 to V-IN-53)
- `avm/reporting/layout.py`, `avm/reporting/notes.py`, `tests/reporting/parity.py`,
  `tests/reporting/test_workbook_parity.py`
- `avm/web/assumptions_used.py`, `avm/web/folder_batch.py`, `avm/web/app.py`, `avm/web/static/folder_batch.js` and
  its page, `avm/store/migrations.py` (one column on `folder_batches`)
- `avm_data/reference/config/avm.yaml` (`market_rent:` block), `scripts/build_ncreif_market.py` (phase 5 only)
- `docs/PLAN.md`, `docs/CONTRACT_CHANGES.md`

Not touched: `avm/engine/` (the engine reads resolved market rents), `avm/ai/prompts.py`, `avm/ai/documents.py`,
`avm/engine/loan`, `avm/ingest/loan_*`, `avm/reporting/loan_tabs.py`.

### Rows for `docs/CONTRACT_CHANGES.md`

| Change | Detail | Phase |
|---|---|---|
| `UnitTypeRow.market_source`, `market_note` (additive) | Source of the unit type's market rent. Written for multifamily rows, so multifamily input hashes change once | P1 |
| Multifamily market rent precedence | Rent roll, then library, then in-place (`build_unit_mix`). No override layer (2026-11-25) | P1 |
| `LoanPackage.rent_roll_date` (optional; format v1 unchanged) | Written to `loans.csv` `rent_roll_date` | P1 |
| V-IN-49, V-IN-50 | Warn | P1 |
| Rent index store and `avm rent-index` | `reference/rent_index/rent_index.csv`, immutable vintages, meta file; `RunManifest.rent_index` (additive, informational, not a `_vintages` key) | P2 |
| `Assumptions.market_rent_basis`, `MarketRentBasis` (additive) | Written only for unit types on the indexed appraisal source | P3 |
| `MarketRentSource.APPRAISAL_INDEXED` | Not a V-IN-35 source | P3 |
| `Manifest.market_rent_from_appraisal`, `Manifest.rent_index_vintage` (additive) | Per-batch override of the toggle and optional pin. Neither is a `_vintages` key | P3 |
| `Config.market_rent` (additive) | `from_appraisal` default (false) and parameters; in the config hash | P3 |
| V-IN-51, V-IN-52, V-IN-53 | Warn | P3 |

### Edits to `docs/PLAN.md`

- C.8 "Market rent precedence" (`PLAN.md:604-605`): the three orders in 3.7, the new label, and that the chain is
  implemented in `build_unit_mix` and `ingest/market_rent.py`.
- C.7: a short section for the rent index file, its chain and the growth formula.
- D.1: rows for V-IN-49 to V-IN-53.
- C.2: `Manifest` fields; C.5: the `market_rent:` config block.
- B.9: unit mix carries its market rent source.

---

## 5. Cost and stored reads

| Item | Effect |
|---|---|
| Rent-roll templates (`extract_floor_plan.v5`, `extract_unit_mix.v5`, `extract_rent_roll.v8`) | Unchanged. No stored read invalidated |
| Appraisal templates (`extract_appraisal.v7`, `extract_appraisal_mla.v3`) | Unchanged. No stored read invalidated |
| `appraisal_mla.json` written by MLA v1 or v2 | Used as is. The batch reads the file, not the stored read, so no re-read |
| Appraisals with no `appraisal_mla.json` | One MLA read each if the user wants them covered. Asked for first, with a count and a cost estimate, and sent through the Batch API |
| NCREIF NOI proxy (phase 5) | A licensed NCREIF pull. Asked for first |
| Tests | Replay fixtures and synthetic series only |

---

## 6. Open questions

| # | Question | Recommended default |
|---|---|---|
| Q1 | **Which series is "actual rent growth"?** The repo has none. Options: (a) an uploaded market rent index from a source the user licenses; (b) NCREIF same-property NOI growth as a proxy; (c) both, with (a) preferred per cut | (c): build the source-neutral store, load a real rent index when the user supplies one, and offer the NOI proxy labelled as a proxy. If the user can name the source now (CoStar, Moody's, RealPage, Yardi, Green Street), the template columns can be matched to its export |
| Q2 | Should feature 1 have a switch? | No. The request states it as the rule. If a switch is wanted, a per-batch setting, default on |
| Q3 | Does the rent roll also win for self storage (street rate) and seniors? | **Decided 2026-11-25 (user): yes, both take the same order as multifamily** (rent roll, then the indexed appraisal, then the library, then in-place), and an analyst override of their market rent is ignored (V-IN-54). The street-rate concern (storage rolls print street rates that existing-customer rents routinely exceed) was weighed and accepted. Storage and seniors loans with a roll that prints market rent change value; their workbooks gain the source columns |
| Q4 | Grow the roll's market rent from the rent-roll date to the analysis start? | No. The gap is under 12 months by V-IN-13 and the figure is the current asking rent |
| Q5 | Where does the toggle live, and does flipping it force a full batch? The brief says Settings/Config; the precedent (`recoveries_t12_ratio`) is Manifest plus `Settings` plus `_vintages`, which forces a full batch | Default in Config, per-batch override in the Manifest, not in the engine's `Settings`, not in `_vintages`. Flipping the per-batch override reruns only the affected loans; changing the config default forces a full run. Record the mode in `run_manifest.json` |
| Q6 | Oldest appraisal the indexed path accepts. **This replaces, for this path, the user's decision of 2026-11-23 that an appraisal market rent older than 3 years is not grown forward** | 10 years, warning above 5. The 3-year cap stays for the forecast gap-fill path. If the user wants 3 years kept here too, the feature will skip most origination appraisals |
| Q7 | Require a reviewed appraisal extract for the date of value? | Yes, as every other appraisal figure does. Unreviewed: fall back with a warning |
| Q8 | Residential unit types whose appraisal label differs from the roll's ("1BR/1BA" against "A1") | Not matched; fall back with a warning. A small MetIQ matching read is phase 5 and is asked for before it runs |
| Q9 | Confidence deductions for the new sources | None for `appraisal_indexed` at type x CBSA. Consider 0.10 on the DCF when the cut is national or the source is the NOI proxy |
| Q10 | After the series ends, extend by the library's year-1 market rent growth or hold flat? | Library year-1 rate, pro rata, with a warning past 2 quarters |
| Q11 | Take TI, LC, downtime, renewal probability and free rent from the appraisal too? | No. Library. A separate toggle later (3.8) |
| Q12 | May quarterly rent index values be printed in workbooks? | No until the licence of the chosen source allows it (`market_rent.embed_series: false`); the factor and the cut are shown |
| Q13 | Toggle default once the series is loaded | Off, so today's results stand until the user turns it on per batch |
| Q14 | `library.market_rent()` is unused on the live path | Reorder it to match and keep it as the reference chain, with tests |
| Q15 | Write the unit mix source label for multifamily only, or for every unit-kernel type? | **Decided 2026-11-25 with Q3: every unit kernel.** Self storage and seniors rows now carry the source and note, so their input hashes and workbooks change (the source columns appear) |

## User decisions (2026-11-25)

- **Q1 rent growth source:** uploaded rent index store (`reference/rent_index/`, any provider, by property type x CBSA), with NCREIF same-property NOI growth as a labelled proxy (warning) where no uploaded index covers the market.
- **Q5 toggle:** default OFF in Config. The UI gets a radio button (on/off) to turn it on for a batch (batch page) and for an individual loan (Value a Loan page). Per-batch value lives in the Manifest; per-loan value in the loan's run settings for the single run. Flipping it reruns only affected loans.
- **Q6 appraisal age:** MLA market rents may be grown forward from appraisals up to 10 years old; the 3-year cap stays for the appraisal forecast gap-fill only.
- **Rent index frequency (user, 2026-11-25):** the uploaded market rent growth data comes in QUARTERLY, by property type x CBSA. The store and growth formula work on quarterly periods natively (compound each quarter's growth from the appraisal date of value to analysis start; a partial first/last quarter is pro-rated by days). Format CONFIRMED by user: one growth rate per quarter, for that quarter alone (e.g. 0.008 = 0.8% that quarter; not annualized, not index levels).
- **Multifamily precedence (user, 2026-11-25):** rent roll market rent > appraisal market rent grown by our quarterly market rent growth data (only when the toggle is on; P2-P4) > library > in-place. No override or user edit layer for multifamily market rent at all; overrides must not affect it.
- **Rent growth upload template (user, 2026-11-25):** our own Excel/CSV template, parsed by code (not MetIQ), one row per property type x CBSA x quarter, columns in this order: `property_type` (the model's property type values, e.g. multifamily, office), `cbsa_code`, `cbsa_name`, `quarter` (an Excel date; any date inside the quarter is accepted and normalised to that quarter, quarter-end recommended, e.g. 2026-03-31), `rent_growth` (decimal growth for that quarter alone, e.g. 0.008). cbsa_name is informational and checked against the geo reference (warn on mismatch). Strict per-cell errors as in the loan template; duplicates (type x CBSA x quarter) rejected.

## Workbook: how the MLA growth is calculated (2026-11-25)

The Assumptions tab shows, for each leased unit type on the appraisal-indexed figure, the whole calculation with live
formulas (contract rows 110-112):

1. Inputs: the MLA figure as printed (input; page in the locator column, quote beside it), the date of value, the analysis
   start, the rent index vintage and level, and the series cut.
2. One row per growth period: the quarter; its quarterly growth (input from the uploaded index, source in the last
   column); the window's start and end dates (inputs); days in the window and in the period (formulas); the fraction
   `days in window / days in period`; the growth applied `(1 + rate) ^ fraction`; and the running product.
   Extension quarters (past the series end) have their own rows at the library year-1 rate, labelled as such, with a
   365.25-day year basis.
3. The chain product (unrounded), then the final factor `ROUND(product, 6)`, which is the factor the engine stores.
4. `ut.<u>.market_rent` = MLA figure x final factor. That is the cell every formula reading the unit type's rent reads.

An unadjusted figure (date of value after the analysis start) shows factor 1 and the reason, with no period table.
Parity: recalc cases `market_rent-office_001-mla_grown_full_quarters` (full quarters), `..._partial_ends` (partial start and
end), `..._extension` (extension quarters) and `..._mla_unadjusted`. Each recalculated workbook matches the engine's
factor and unit type rent.

