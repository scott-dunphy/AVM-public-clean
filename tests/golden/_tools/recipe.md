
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
