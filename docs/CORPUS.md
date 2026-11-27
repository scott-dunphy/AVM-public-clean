# Messy test corpus: authoring guide

The corpus generator turns a clean description of a property (the **truth**) into
realistic, messy input files, the kind a servicer actually sends. It also writes a list
of every problem it planted. You then run the AVM pipeline on the messy files and
**score** how well it recovered the truth or flagged each problem.

Everything is repeatable: the same spec, level and seed always give byte-identical files.
Use fake names only: tenants like `Test Tenant 017` and properties like `Sample Office A`.
The generator rejects anything else.

## 1. Write a spec

Make one folder per property under `tests/messy/specs/<name>/` holding a `spec.yaml`.
Copy one of the samples and edit it:

| Sample | Property type |
|---|---|
| `office_a` | office, base-year recoveries, 13 suites |
| `multifamily_a` | multifamily, unit-level rent roll, 16 units |
| `retail_nnn_a` | retail, triple-net (NNN) leases with escalations |
| `storage_a` | self storage, rent roll by unit type |

A spec has these sections. Dates are `YYYY-MM-DD`. Rates are fractions (`0.065`, not `6.5`).

- `name`: lower case with underscores. `loan_id` is optional.
- `property`: `property_name`, `property_type` (office, multifamily, self_storage, seniors,
  industrial, retail, mall), address, `cbsa_code`, `nra_sf`, `unit_count`, `recovery_structure`.
- `analysis`: `as_of` (the valuation date) and `as_of_label` (for example `2026Q3`).
- `loan`: balance, maturity, origination date and amount.
- `unit_mix`: required for multifamily, storage and seniors. Gives units, occupied units,
  average SF and monthly rents per unit type.
- `rent_roll`: one row per suite with `suite_id`, `tenant_name` (`VACANT` for empty space),
  `area_sf`, `rent_psf` and `rent_basis` (`psf_year`, `psf_month`, `total_year`,
  `total_month` or `unit_month`), `lease_start`, `lease_exp`, and optionally `recovery_type`,
  `unit_type` and `escalation_pct`.
- `operations`: the `lines` (code, label, section, and `recoverable` for expenses),
  `quarters` (at least four, consecutive, with the last one ending on `as_of`) and optional
  `annual` periods. Amounts are positive, including deductions such as vacancy loss.
  Do not enter subtotals (EGI, total opex, NOI): the generator computes them.
- `osar`: statement date, period, occupancy, DSCRs and the `normalized` amounts that differ
  from the trailing twelve months.
- `appraisal`: value, effective date, cap and discount rates, NOI, vacancy, occupancy and
  market rents. NOI divided by the cap rate must land within 15% of the value.
- `messiness` (optional): a per-document level, for example `{osar: clean}`.

If anything is wrong, the generator lists every problem, one line each, with its location,
for example `rent_roll[3].area_sf: Input should be greater than 0`. The truth itself must
be clean: suite areas must add up to NRA within 2%, annual periods must tie to their
quarters, and so on.

## 2. Pick a messiness level

| Level | What you get |
|---|---|
| `clean` | Canonical CSVs and the house OSAR and appraisal layouts. No defects. |
| `light` | xlsx files with a few header aliases, text numbers, a blank row, relabelled vacancies and a stale appraisal value. |
| `heavy` | Every defect kind that fits the property, including duplicates, missing rows, a PDF OSAR and conflicting appraisal values. |

You can override the level per document: `--file-level osar=clean --file-level appraisal=heavy`.
A spec's own `messiness:` block overrides the run level. A command-line override beats both.

## 3. Add or change a defect rule

Rules are data in `avm/testkit/rules/levels.yaml`. Each level lists, per document, a
`format` and a list of defects:

```yaml
heavy:
  rent_roll:
    format: xlsx
    defects:
      - {kind: header_alias, params: {count: 4}}
      - {kind: duplicate_suite, probability: 0.5}
```

- To change what a level does, edit its list.
- To add a level, add a block, or keep your own file and pass `--rules my_rules.yaml`.
- To add wording, for example a new header alias, vacancy label or line label, extend the
  `vocab:` section. Use generic, fake wording only.

`python -m avm.testkit.messy kinds` lists every defect kind. A new *kind* of defect needs a
developer: one apply function and one verify function in `avm/testkit/defects.py`.

| Kind | Documents | Expected outcome |
|---|---|---|
| header_alias, column_reorder, extra_columns, merged_header, report_preamble | rent roll | recovered |
| rent_header_basis (Annual Rent / Rent/SF / Monthly Rent column) | rent roll | recovered |
| monthly_as_annual, annual_as_monthly | rent roll | flag V-IN-10 |
| totals_row, blank_rows, spacer_rows | rent roll, operations | recovered |
| duplicate_suite | rent roll | flag V-IN-06 |
| missing_suite | rent roll | flag V-IN-08 |
| numbers_as_text | rent roll, operations, OSAR | recovered |
| mixed_dates (MM/DD/YYYY, Excel serial, Jan-26) | rent roll | recovered |
| area_sqm | rent roll | recovered |
| vacant_labels (Available, Model Unit) | rent roll | recovered |
| tenant_variants | rent roll | recovered |
| percent_whole (5 instead of 0.05) | rent roll, operations, OSAR | recovered |
| ops_label_alias, negatives_in_parens | operations, OSAR | recovered |
| missing_quarter | operations | flag V-IN-21 |
| annual_not_tie | operations | flag V-IN-20 |
| osar_alt_layout | OSAR | recovered |
| osar_pdf | OSAR | flag V-IN-28 |
| appraisal_conflicting_value, appraisal_stale_value | appraisal | recovered (V-APP-02 also counts) |

A defect that cannot provably happen on a given spec is left out and listed under
`skipped` in the manifest with its reason. For example, a missing suite too small to move
total area past the 2% threshold, or a spec with no vacant suite to relabel.

## 4. Run the generator

```bash
.venv/bin/python -m avm.testkit.messy generate --spec-dir tests/messy/specs/office_a --level heavy --seed 7
.venv/bin/python -m avm.testkit.messy generate --spec-dir tests/messy/specs --level light --seed 1   # every spec
.venv/bin/python -m avm.testkit.messy verify --corpus avm_data/corpus/office_a_heavy_7
```

The output goes to `avm_data/corpus/<spec>_<level>_<seed>/` (change the parent folder with `--out`):

```
input/        point the pipeline here (--data-root). Batch folders, loans.csv, property.yaml,
              rent_roll/, operations/, osar/, appraisal/. Every file is marked GENERATED.
manifest.json every planted defect and what the pipeline should do about it
truth/        the answers. The pipeline must never read this folder.
```

The appraisal PDF is written twice: to `properties/<loan>/origination/appraisal.pdf`, where
the plan expects it, and to `batches/<label>/appraisal/<loan>.pdf`.

## 5. Read the manifest

Each entry in `manifest.json` → `defects` has these fields:

- `id`, `kind`, `doc_type`, `file`: what the defect is and where it landed.
- `description`: plain English.
- `expected`: either `{"outcome": "recovered"}` (the pipeline should read the right value)
  or `{"outcome": "flag", "rule_code": "V-IN-06", "severity": "fail"}` (the pipeline must
  raise that rule).
- `target` and `tolerance`: which output value is checked and how close it must be.
- `evidence`: the cells, rows or pages (`Rent Roll!E12`, `page 2`) where the defect sits,
  with their raw contents. `verify` re-reads the file and checks each one.
- `acceptable_flags`: other rule codes that also count as catching the problem.

The manifest never contains the true values. Those are in `truth/defects_truth.json`.

## 6. Score a pipeline run

```bash
.venv/bin/python -m avm.testkit.messy score --corpus avm_data/corpus/office_a_heavy_7 \
    --outputs <data-root>/batches/2026Q3/output [--standardized <data-root>/batches/2026Q3/standardized]
```

The scorer reads `valuations.csv`, `validation.csv` and `bridge/<loan>.json`, plus the
optional standardized tables. It writes `score/score.json` (machine-readable) and
`score/score.txt` (short summary) in the corpus folder. Each defect gets one class:

| Class | Meaning |
|---|---|
| CAUGHT | A matching flag was raised for this loan and file. |
| RECOVERED | The output value is within tolerance of the truth. |
| SILENT_WRONG | The value is wrong and nothing was flagged. This is the worst case; fix these first. |
| MISSED | Nothing was flagged and the value never reached the outputs, for example because the loan failed for another reason. |

`meets_expectation` is true when a "recovered" defect is RECOVERED, or when a "flag" defect
is CAUGHT. Flags that fire whatever the input looks like are not credited, for example
V-APP-01 (no reviewed appraisal extract).
