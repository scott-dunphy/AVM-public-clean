# Market value benchmark (NCREIF value per SF or per unit): plan

Status: plan only (2026-11-25). Nothing here is implemented. No source file was changed and no NCREIF or MetIQ
call was made to write it.

**What it is.** A second opinion on the DCF value. NCREIF market value per square foot (or per unit) for the
property's type, metro (CBSA) and year-built band gives a benchmark value and a range. When the DCF value falls
outside the range the loan gets a warning. The benchmark never enters the reconciled value.

**Short version of the design.**

- The benchmark is computed **after** the engine, in its own step, the way the loan schedule is. It is not part of
  the engine input, so no input hash, golden hash or sign-off moves.
- One new licensed data pull per quarter (about 130 queries, about 25 minutes), stored as an immutable vintage file.
  Batches never fetch.
- NCREIF returns no medians or percentiles, only SUM, AVG, COUNT and StDev. The range comes from the mean and
  standard deviation of each cell, read as a lognormal distribution.
- Exact NCREIF field names for units, and whether `StDev` accepts an expression, are **not documented** in the
  skill. Phase 0 checks them with about a dozen small national queries. It needs the user's approval.

---

## 1. Findings

Line numbers are as of 2026-11-25. `avm/cli/batch.py`, the web files and the market-rent files were being edited
while this was written, so numbers there may have moved; the function names are the stable reference.

### 1.1 How NCREIF data gets into the repo today

| Item | Where | Note |
|---|---|---|
| API client | `scripts/build_ncreif_market.py:45-61` (`Api`) | Logs in once (`:47`); `query` posts to `/QT_V2/ExecuteQuery` with `p_DataTypeId: 3` and sleeps `PAUSE = 8.0` (`:37`, `:57-61`). **It never logs in again**, and the token lasts 20 minutes (skill, Authentication) |
| Geography | `scripts/build_ncreif_market.py:39`, `:64-75` | Series are pulled by whole `[CBSA]` (2020 Census), with `[Division]`, `[Region]`. The crosswalk `reference/geo/cbsa_ncreif.csv` is built from the properties' own fields |
| What is stored | `avm_data/reference/ncreif/ncreif_series.csv`; row model `avm/contracts/library.py:134-151` | **Returns only**: income, capital, price change, total, cap rate, property count, MVI. One vintage (`2026Q3`), quarters 20131 to 20263, cuts by type and subtype at CBSA, division, region, national. **No value level, no square feet, no units, no year built.** A new pull is required |
| Store and cut chain | `avm/reference/ncreif.py` (`NcreifStore`, `_chain`, `resolve_series`) | Eight-step chain from subtype x CBSA to all-property national; a cut needs `prop_count >= IndexConfig.min_prop_count` (20, `avm/contracts/config.py:37`); thin or national cuts raise V-IN-32 |
| CLI | `avm/cli/main.py:30-31`, `:447-458` | `avm ncreif build` runs the **offline** `scripts/build_ncreif_series.py` on an export. The network builder is run as a script only |
| Engine input | `avm/contracts/inputs.py:626-660` (`IndexSeries`), `:710` (`EngineInput.ncreif`) | The series is inside the engine input, so it is inside `input_hash` |
| Vintage in a batch | `avm/cli/batch.py:1391` (`_vintages`) | `ncreif` vintage is one of the keys. A partial run (`--loans`) is **refused** when any key differs from the existing output (`_previous_outcomes`, `:1235`, the `changed` list at `:1256`) |
| Informational vintages | `avm/contracts/results.py:601-605` (`RunManifest.rate_curves`, `rent_index`) | Recorded in `run_manifest.json`, **not** in `_vintages`, so they never block a partial run |
| Immutable vintage files with a sha | `avm/reference/rent_index.py:7-10`, `:211-239`, `:292-302` | `{vintage}.csv` plus `{vintage}.meta.json` holding the sha256; same rows again are a no-op, different rows are refused; a file whose sha no longer matches is refused on load |
| Licence | `avm_data/reference/ncreif/LICENSE_STATUS.md`; `IndexConfig.embed_series` (`config.py:44`); `avm/reporting/json_out.py:8-25` | Redistribution is unconfirmed. Workbooks and JSON print products only unless `embed_series` is true |
| Git | `.gitignore:19-22` | Everything under `avm_data/reference/ncreif/` is ignored except the README, the licence note and `ncreif_series.csv` (tracked at the user's request, 2026-11-23). A new file there is ignored by default |
| Network rule | `docs/PLAN.md:43`, `:81`; the brief for this plan | The engine is pure (`tests/test_import_boundaries.py` enforces that part); backend libraries live only in `avm/ai/backends`. The package-wide "no network outside `avm/ai/backends`" rule is the brief's; no test enforces it for `reference` or `cli` today, so P2 adds one for the new modules. The builder stays in `scripts/` |

### 1.2 NCREIF query-tool fields (from the `ncreif-query-tool` skill)

| Need | Field | Evidence in the skill |
|---|---|---|
| Market value | `MV` | Used in every return template |
| Square feet | `SqFt` | "Filter by Size": `[SqFt] > 1000`; "Value per SF": `MV / [SqFt] > 300`; pitfall: add `[SqFt] > 0` because some properties do not report it |
| Year built | `YrBuilt` | "Recently Built": `[Year]-[YrBuilt]<=5` |
| Type, subtype | `PropertyType`, `PropertySubType` | Full names; `'Self Storage'` with a space |
| Metro, division, region | `CBSA`, `Division`, `Region` | 2020-Census codes after the 2026Q1 transition |
| Quarter | `YYYYQ` | Five digits, e.g. 20263 |
| Averages and spread | `AVG(...)`, `StDev(...)`, `COUNT(...)` | `AVG(NOI/(MV+PSales+1))` shows AVG takes an expression. `StDev(TotRet)` shows StDev on a plain field only |
| **Units** | **not documented** | No units field appears anywhere in the skill |
| Median, percentiles | **not available** | No template uses one |
| `LOG()` inside an aggregate | **not documented** | |

Rules that shape the builder (skill, Reliability Rules): `p_DataTypeId` 3; `NPI_Plus = 1`; full-name property
types; every WHERE field that is also in GROUP BY must be bracketed; GROUP BY must not be empty; cells with fewer
than 3 properties or 3 managers are dropped silently; a misspelled field is **ignored, not rejected**; about 8
seconds between queries; a 401 means the token expired.

### 1.3 Property facts and the DCF value

| Item | Where | Note |
|---|---|---|
| Property facts | `avm/contracts/inputs.py:55-77` (`PropertyFacts`) | `nra_sf` (required, > 0), `unit_count` (optional), `year_built` (optional), `year_renovated`, `subtype`, `cbsa_code`, `state`, `quality_score` (3.0 when absent) |
| Year built is usually blank | `avm/ingest/collateral.py:2633`, `avm/cli/main.py:122`, `skills/avm-loan-package/references/example_industrial.json:36` | The templates write `year_built: null`. The loan package schema has the field (`loan_package.schema.json:733`) but nothing requires it. **"No age band" will be the common path until it is filled in** |
| Type to NCREIF type | `avm/engine/types/*.py` (`ncreif_type`, `ncreif_subtype`); `avm/contracts/enums.py:37-50` (`NCREIF_SUBTYPE`) | Multifamily is `Residential: Apartment`; mall is `Retail: Mall`; data center is `Other: Data Center`; office "General" has no subtype |
| CBSA | `avm/cli/batch.py` in `process_loan`: `py.cbsa_code` or the ZIP lookup | The same code the index cut uses |
| DCF value | `avm/contracts/results.py:161` (`DcfResult.value`), `:445` (`EngineResult.dcf`) | `None` when the approach is dropped |
| Additive result fields | `avm/contracts/base.py:49-64` (`additive_field`); `results.py:452-453` (`tenant_recoveries`, `debt`) | Left out of the JSON while unset, so old documents and hashes stay byte-identical |
| Post-engine step precedent | `avm/cli/batch.py:598` (`process_loan`), block "e2. loan schedule" at `:750`, flags comment at `:774` | Its own `try`; a failure never changes the valuation. Its V-LN flags go to `validation.csv` only and "never enter `result.flags`, so no status, confidence or gate changes" |
| Why a normal engine rule will not do | `avm/contracts/flags.py:102-110` (`loan_status`); `avm/reporting/portfolio_csv.py:113-115`, `:158` | Any warn in `result.flags` turns the status into `OK_WITH_WARNINGS` and adds to `n_warn` |
| Rule registry | `avm/validation/registry.py`; `avm/validation/runner.py:12-17` | Rules run by `stage`. A rule registered under a new stage is not picked up by `run_engine`, and still gets the config severity and threshold overrides. The only other reader of `Rule.stage` is `tests/ingest/test_rules.py:316-318`, which treats every stage other than `input` and `engine` as the AI gate; it needs a `benchmark` branch when the new stage lands |
| Loan package | `avm/ingest/package.py:145` (`LoanPackage`); `skills/avm-loan-package/SKILL.md:216` | `year_built` is an optional property field of the package |
| Rule codes | `avm/contracts/flags.py:15`; `avm/validation/rules_engine.py` | Pattern allows `V-EN-nn`. Highest in use is V-EN-20. V-EN-15 was removed and is not reused |
| Existing per-SF check | `avm/validation/rules_engine.py:256-276` (V-EN-13) | Reconciled value per SF or unit against a **library** sanity band (hand-entered, by type). The benchmark differs: NCREIF data, by metro and age, against the **DCF** value, with a point estimate and a percentile. V-EN-13 stays as it is |
| Review gate | `avm/validation/review_gate.py` | Serious = any fail, V-EN-16, V-EN-08. A flag outside `result.flags` cannot reach it |
| Single-loan page | `avm/web/app.py:1131-1136` -> `value_one` (`batch.py:1485`) -> `process_loan` | Same function as the batch. The page reads `basis` from `_basis` (`app.py:238-250`) -> `valuation_basis` (`avm/web/assumptions_used.py:71`); rendered at `avm/web/static/valuate.js:208` |
| Workbook | `avm/reporting/layout.py:79-97` (tabs), `:2576` (Reconciliation), `:2354` (`Val_DCF`), `:3020` (Summary), `:504` (Year built input row) | Loan tabs are written only when there is a debt result (`:276`, `:419`): the precedent for a block that exists only when its data does |
| `valuations.csv` | `results.py:473-484`, `:487-554`; `avm/cli/loan_stage.py:315-343` | Debt columns were appended at the end; old files still load because every new column is optional |
| Risk rating | `docs/LOAN_SCHEDULE_PLAN.md:577-586` | `DebtResult.rating` is reserved, not built |

---

## 2. Data pull

### 2.1 What one cell is

A cell is: basis (per SF or per unit) x property type [x subtype] x geography x year-built band x quarter.

| Stored per cell | From |
|---|---|
| `prop_count` | `COUNT(MV)` |
| `sum_mv`, `sum_qty` | `SUM(MV)`, `SUM(SqFt)` or `SUM(<units field>)`. Value-weighted figure = `sum_mv / sum_qty` (information only) |
| `mean`, `sd` | `AVG(MV/SqFt)`, `StDev(MV/SqFt)`: equal-weighted mean and spread across properties |
| `ln_mean`, `ln_sd` | `AVG(LOG(MV/SqFt))`, `StDev(LOG(MV/SqFt))`, only if phase 0 shows `LOG` works; blank otherwise |

Every query carries `[NPI_Plus]=1`, a quarter range, `MV > 0`, quantity > 0, and an outlier guard on the ratio
(per SF: 5 to 5,000; per unit: 5,000 to 2,000,000). The guards are constants in the builder and are written to the
vintage's meta file.

### 2.2 Median and range without percentiles

NCREIF gives no median. Value per SF across properties is right-skewed, and a lognormal fit is the standard
treatment.

- With log moments (preferred, if `LOG` is accepted): `mu = ln_mean`, `sigma = ln_sd`.
- Without: `cv = sd / mean`, `sigma = sqrt(ln(1 + cv^2))`, `mu = ln(mean) - sigma^2 / 2`.
- Median = `exp(mu)`. Percentile p = `exp(mu + z_p x sigma)`. A property's percentile = `Phi((ln(x) - mu) / sigma)`.
- `sigma` is floored at 0.25 and capped at 1.00 (config), so a small cell that happens to be tight does not give a
  falsely narrow range.

Alternative considered: counting properties below fixed thresholds (`COUNT` with `MV/[SqFt] < t` in WHERE) to build
an empirical distribution. It needs one full pass of 128 queries **per threshold** (about 25 minutes each). Not
recommended; kept as the fallback if phase 0 shows `StDev` rejects an expression.

### 2.3 Year-built bands

Bands go in the **WHERE** clause, one query per band. Grouping by `[YrBuilt]` and adding years up in code would
lose every year with fewer than 3 properties and bias the result.

| Band | Filter |
|---|---|
| `pre1980` | `[YrBuilt] > 1800 AND [YrBuilt] < 1980` |
| `1980_1999` | 1980 to 1999 |
| `2000_2009` | 2000 to 2009 |
| `2010_2019` | 2010 to 2019 |
| `2020_plus` | `[YrBuilt] >= 2020` |
| `pre2000` (wide) | `[YrBuilt] > 1800 AND [YrBuilt] < 2000` |
| `2000_plus` (wide) | `[YrBuilt] >= 2000` |
| `all` | no year filter (includes properties with no year built) |

The lower bound keeps a missing year stored as 0 out of the oldest band; phase 0 confirms how NCREIF codes a
missing year.

The brief suggested four bands ending at "2010+". That band now spans 16 years and mixes 2011 product with new
construction, which is where value per SF differs most. Five bands plus two wide ones cost more queries but the wide
bands catch the thin cells.

### 2.4 Queries per build

| Dimension | Count |
|---|---|
| Geography: CBSA, division, region, national | 4 |
| By type, by subtype | 2 |
| Year-built filters | 8 |
| Basis: per SF (all types); per unit (Residential, Seniors Housing, Self Storage) | 2 |
| **Total** | **128 queries, about 25 minutes** |

Each query groups by `[YYYYQ]` over the last 4 quarters, so history costs no extra queries. The builder logs in
again on a 401 and retries that query once.

### 2.5 Storage

```
avm_data/reference/ncreif/value_benchmark/{vintage}.csv        canonical rows, written by code
avm_data/reference/ncreif/value_benchmark/{vintage}.meta.json  sha256 of the csv, rows, quarters, built_at,
                                                               field names used, guards, query count
```

- `vintage` is a quarter label (`2026Q3`), the last quarter in the file.
- Immutable, same rules as the rent index (`avm/reference/rent_index.py:211-239`): the same rows again are a no-op;
  different rows under the same label are refused; a file whose sha does not match its meta is refused on load.
- Columns: `basis, property_type, property_subtype, geo_level, geo_code, cbsa_vintage, age_band, yyyyq, prop_count,
  sum_mv, sum_qty, mean, sd, ln_mean, ln_sd`.
- Builder: `scripts/build_ncreif_value_benchmark.py`, outside the `avm` package. Tests and batches never run it.
- Git: ignored by default (`.gitignore:19`). See Q4.

---

## 3. Benchmark calculation

### 3.1 Basis by property type

| Property type | Basis | Quantity | NCREIF cut |
|---|---|---|---|
| Office, industrial, retail | per SF | `nra_sf` | type, and subtype where `NCREIF_SUBTYPE` maps one |
| Mall | per SF | `nra_sf` (owned area; anchor-owned area is already excluded) | `Retail: Mall` only, never the Retail type cell |
| Multifamily | per unit | `unit_count` | `Residential: Apartment` (or Student, Manufactured Housing) |
| Seniors | per unit | `unit_count` | `Seniors Housing` |
| Self storage | per SF | `nra_sf` | `Self Storage` (Q3) |
| Data center, other | none | | status `not_applicable` (Q7) |

A unit-basis property with no `unit_count` gets no benchmark (status `missing_quantity`), with a note.

### 3.2 Which cell: the fallback chain

**Superseded in part (user, 2026-11-25): CBSA only.** Loops, outermost first: subtype before type, then age (band, wide
band, all ages), all within the loan's CBSA. The first cell with `prop_count >= min_prop_count` (config, default 10) is
used; if none, there is no value (see the user decisions below). The division, region and national steps described
further down are not used.

```
 0 subtype x CBSA x band        3 type x CBSA x band        6..11  the same six at division
 1 subtype x CBSA x wide band   4 type x CBSA x wide band   12..17 at region
 2 subtype x CBSA x all ages    5 type x CBSA x all ages    18..23 national
```

- Subtype steps are skipped when the property has no NCREIF subtype. Type steps are skipped for mall.
- Age steps `band` and `wide band` are skipped when `year_built` is blank. This is the normal path today (1.3).
- Division and region come from the `cbsa_ncreif.csv` crosswalk. When the CBSA is not in it (NCREIF holds nothing
  there, or the property has no CBSA), they come from the property's state, using the state-to-division pairs the
  same file already holds. No state match: national.
- If no cell anywhere reaches the minimum count, the first cell that exists is used and the note says it is thin.
- The level used (`level_rank`, description, count) is recorded on the result and shown everywhere the benchmark is.
- Reason for the order: metro and subtype move value per SF far more than age does (a mall against a strip centre;
  San Francisco against the Midwest), so age is given up first.

### 3.3 Quarter and time adjustment

- The vintage used is the **newest on file**. Each file holds 4 quarters (2.4). The cell is read at the as-of
  quarter when the file holds that quarter; at the file's last quarter when the as-of quarter is later.
- As-of quarter before the file's first quarter: no benchmark, with a note (an older vintage file is not searched
  for; a run that far back is not what this check is for).
- **No index adjustment is applied.** The NCREIF capital index and MVI come from the same release as the value
  levels, so they cannot move a cell past the last published quarter, and inside the published quarters the cell
  itself is already there. Pooling several quarters adds nothing either: they are the same properties.
- When the as-of quarter is after the file's last quarter, the lag in quarters is recorded and shown. Above
  `IndexConfig.max_lag_quarters` (2) the note says so.
- No vintage on file: no benchmark, with a note.

### 3.4 Value and range

```
benchmark value = median per quantity x quantity
low             = P10 per quantity x quantity
high            = P90 per quantity x quantity
ratio           = DCF value / benchmark value
percentile      = where the DCF value per quantity sits in the cell's distribution (0 to 1)
```

P25 and P75 are stored too and shown as the "typical" range. The warning uses P10 to P90 (Q2).

### 3.5 Adjustments considered

| Adjustment | Recommendation | Why |
|---|---|---|
| Time, by NCREIF capital index or MVI | No | 3.3 |
| Institutional quality (NCREIF holds core assets; loan collateral is often below that) | None in the first build. Show the percentile. Decide after the calibration report (phase 4) whether to add a factor by property type (Q5) | A factor guessed now would be a number nobody can defend. The percentile already says "this property sits low in the NCREIF range" |
| `quality_score` | Not used | It is 3.0 by default when blank (V-IN-05), and it ranks the property against the lender's book, not against NCREIF |
| Size | Median (equal-weighted) is the point estimate, not the value-weighted figure, which leans to very large assets. No size bands | Size bands would triple the queries and mask most metro cells |
| Occupancy | None. The warning message prints the property's occupancy | NCREIF values are for operating properties; a half-empty building is expected to sit low, and the reader should see why |
| Year renovated | Not used (Q6) | NCREIF has year built only |

---

## 4. Cross-check and flag

### 4.1 Where it runs

A new post-engine step in `process_loan`, after the loan schedule and before the outputs are written:

```
benchmark_stage.run(result, store, geo, cfg) -> (ValueBenchmark | None, flags)
```

- Its own `try`. Any failure is logged to `errors.log` under stage `benchmark` and the valuation is untouched.
- Pure calculation in `avm/reference/value_benchmark.py`; the store is loaded once per process in `Resources`
  (`avm/cli/batch.py:420`) beside the NCREIF series store.
- The result is attached as `EngineResult.benchmark` (additive). **Nothing is added to `EngineInput`.**
- `validate-batch` (stages a to d) does not run it.
- Batches run unattended: a missing vintage file, no usable cell, an unsupported type or a missing unit count all
  give "no benchmark" with a note. Nothing waits and nothing fails.

### 4.2 Flags

| Code | Severity | When | Message carries |
|---|---|---|---|
| V-EN-21 | warn | DCF value below `low` or above `high` | DCF value, benchmark value, ratio, percentile, the cut and its level, property count, the property's occupancy |
| V-EN-22 | info | No benchmark produced, or a fallback level beyond CBSA, or a thin cell, or a quarter lag above the limit | The reason |

- Both are registered in the rule registry under a new stage, `benchmark`, so `run_engine` does not run them and the
  config can still change the severity or switch them off (`validation.V-EN-21`).
- They go to `validation.csv` (and to the flags page, the workbook block and the single-loan page) **only**. They are
  not added to `result.flags`. So: status, `n_warn`, confidence, weights, the review gate and the reconciled value do
  not change. This is the V-LN treatment (Q1 asks whether the user wants more than this).
- No DCF value (approach dropped): the benchmark is still shown; V-EN-21 is not evaluated.
- The reconciled value's ratio to the benchmark is shown as information and is not flagged.

### 4.3 Vintages and partial reruns

- `RunManifest.value_benchmark` (additive, informational): `vintage`, `sha256`, `quarter`. **Not** in `_vintages`.
- Each loan's row carries its own `benchmark_vintage`.
- A new benchmark vintage therefore never blocks a partial run and never makes a kept loan stale
  (`_check_carried_inputs` compares `input_hash` and `loan_input_hash` only, `batch.py:1311`). Kept loans keep
  the benchmark they were written with; rerun loans get the new one; the per-loan column shows which.
- To refresh every loan's benchmark, run the whole batch. That makes no MetIQ call (all reads are stored).

---

## 5. Outputs

### 5.1 Contract (all additive)

`ValueBenchmark` (new, `avm/contracts/benchmark.py`):

| Field | Meaning |
|---|---|
| `status` | `ok`, `no_data`, `not_applicable`, `missing_quantity` |
| `basis`, `quantity` | `sf` or `unit`; the NRA or unit count used |
| `value`, `low`, `high`, `p25`, `p75` | Dollars |
| `per_quantity_median`, `per_quantity_low`, `per_quantity_high`, `sigma` | The cell's figures. All optional, so a JSON written without them (5.5) still loads |
| `dcf_value`, `ratio`, `percentile`, `position` | `position` = `below`, `inside`, `above` |
| `ratio_reconciled` | Information |
| `cut` | Type, subtype, geography level and code, age band, `level_rank`, description |
| `prop_count`, `quarter`, `lag_quarters`, `vintage`, `vintage_sha256` | Provenance |
| `ltv_at_benchmark`, `ltv_at_benchmark_low` | Current balance over the benchmark value and over `low`; blank without a balance. Reserved for the risk rating |
| `note` | Why a fallback was used or why there is no benchmark |

- `EngineResult.benchmark: ValueBenchmark | None` (`additive_field`).
- `Config.value_benchmark: ValueBenchmarkSettings` (`additive_field`, left out of `config_hash` at the defaults):
  `enabled` (true), `low_percentile` (0.10), `high_percentile` (0.90), `min_prop_count` (10), `sigma_floor` (0.25),
  `sigma_cap` (1.00), `embed_cell` (false).
- `RunManifest.value_benchmark: dict[str, str]` (`additive_field`).

Existing engine inputs, results, golden hashes and golden workbooks are unchanged: a result with no benchmark dumps
the same bytes as today.

### 5.2 `valuations.csv` (appended at the end)

`benchmark_value, benchmark_low, benchmark_high, benchmark_ratio, benchmark_percentile, benchmark_position,
benchmark_cut, benchmark_level, benchmark_vintage`

All optional on `ValuationRow`, so files written before still load, and kept rows in a partial run carry through.

### 5.3 Workbook

A block on the **Reconciliation** tab, below the approaches, titled "Market value benchmark (cross-check; not in the
reconciled value)", and one line on **Summary**. Written only when the result has a benchmark with status `ok`, so
workbooks for results without one are byte-identical to today's.

| Row | Cell |
|---|---|
| Benchmark value, low, high, typical range | Values from the engine step, marked as inputs with NCREIF provenance (cut, level, quarter, vintage, count) |
| DCF value | Reference to `Val_DCF` |
| DCF / benchmark | Live formula |
| Inside the range? | Live formula on the cells above |
| Percentile, level used, property count, quarter and lag, note | Values |

Two formulas, both cheap. The Checks tab gets one workbook-against-engine line for the ratio. Parity cases are
added for the block; existing parity cases do not change. Notes for each label go in `avm/reporting/notes.py`.

### 5.4 Value a Loan page and JSON

- `valuation_basis` (`avm/web/assumptions_used.py`) returns a `benchmark` key read from `EngineResult.benchmark`;
  `valuate.js` renders a "Market value benchmark" block: value, range, DCF ratio, percentile, the cut and level,
  count, quarter, and the warning text when outside. Nothing is recomputed in the page.
- Year built is added to the property facts shown on the page, with "not provided" when blank, since it decides
  whether an age band is used.
- The bridge JSON carries `benchmark` as dumped.

### 5.5 What may be printed (licence)

A cell's value per SF is NCREIF data, and redistribution is unconfirmed (`LICENSE_STATUS.md`). Default
(`embed_cell: false`): the workbook, JSON and CSV carry the dollar benchmark, the range, the ratio, the percentile,
the cut description, the level and the count; the per-quantity figures and `sigma` are removed from the JSON the way
`json_out` removes the series today, and are not written to the workbook. The dollar range divided by the NRA still
reveals the cell, so this is the same "products only" position the index approach already takes, not secrecy. With
`embed_cell: true` the per-quantity rows are shown and the dollar rows become live formulas (rate x quantity).

### 5.6 Risk-rating hook (reserved, not built)

`ValueBenchmark.percentile`, `ratio`, `position`, `cut.level_rank`, `ltv_at_benchmark` and `ltv_at_benchmark_low`
are the inputs a rating would read, beside `DebtResult.rating` (`docs/LOAN_SCHEDULE_PLAN.md:577-586`). Reserved
signature: `rating_inputs(result: EngineResult) -> dict`. No grade is computed in this plan.

---

## 6. Phases

| Phase | What | Acceptance | Cost |
|---|---|---|---|
| **P0 Field check** | About a dozen national, single-quarter queries: (a) a control: the count with a deliberately fake field name in WHERE, to see what "ignored" looks like on this API (unfiltered rows or zero rows); (b) the units field: for each candidate name, two counts, `[name] > 0` (expect close to the full count) and an impossible filter `[name] > 100000000` (expect zero). A name is accepted only when both hold and the pair differs from the control; (b2) `SUM`, `AVG(MV/[name])`, `StDev(MV/[name])` give sane numbers for SqFt and units; (c) `AVG(LOG(MV/[SqFt]))` accepted or rejected; (d) how many properties have `YrBuilt`, `SqFt`, units, by type, and how a missing year built is coded (null or 0); (e) whether Self Storage and Seniors report units | A short table of confirmed field names and coverage, written into this document. Decides log moments or plain moments, and storage per SF or per unit | **User approval.** About 2 minutes of NCREIF queries |
| **P1 Builder and store** | `scripts/build_ncreif_value_benchmark.py` (re-login on 401; reads the confirmed field names); `avm/reference/value_benchmark.py` store (immutable vintage, sha check); `avm ncreif benchmark-list` (offline: vintages on file) | Tests with a fake API: query shapes obey the bracket and GROUP BY rules; bands are in WHERE; masked cells absent; same rows twice is a no-op; different rows refused; tampered file refused. One live build of `2026Q3` | **User approval.** About 128 queries, about 25 minutes, once per quarter |
| **P2 Calculation and flag** | Contracts; chain; lognormal range; `benchmark_stage`; V-EN-21, V-EN-22; `valuations.csv` columns; JSON; manifest key | Hand-worked cases for every chain step and both moment methods; `year_built` blank; no CBSA; mall never uses the type cell; data center gives `not_applicable`; missing file gives no benchmark and no error; **a stage failure leaves value, status, `n_warn`, confidence and gate identical**; golden hashes and golden workbooks unchanged; a partial run after a vintage change is not refused; as-of inside the file's quarters reads that quarter, as-of after it reads the last quarter with the lag, as-of before it gives no benchmark; a bridge JSON written with `embed_cell: false` loads back; an import-boundary test that the new `avm` modules import no network module | None |
| **P3 Workbook and page** | Reconciliation block, Summary line, Checks line, notes; Value a Loan block; year built on the page | Workbook parity for the new cases; recalculated ratio equals the engine's; workbook without a benchmark is byte-identical to today's; web tests for the block and for its absence | None |
| **P4 Calibration report** | A script over existing batch outputs: ratio and percentile by property type and level, share of loans outside the range, share with no age band | The user sees the report and settles Q2 and Q5. Rerun only the batches the user picks; no MetIQ calls | None |

Tests never touch the network: a synthetic vintage file under `tests/` and a fake API object for the builder.

### Files

| New | Purpose |
|---|---|
| `scripts/build_ncreif_value_benchmark.py` | The licensed pull |
| `scripts/ncreif_api.py` | Shared `Api` with re-login on 401 (the existing builder can move to it later; not required) |
| `avm/contracts/benchmark.py` | `ValueBenchmark`, `BenchmarkCut`, `BenchmarkCellRow`, `ValueBenchmarkSettings` |
| `avm/reference/value_benchmark.py` | Store, chain, pure calculation |
| `avm/cli/benchmark_stage.py` | The post-engine step and the CSV columns |
| `avm/validation/rules_benchmark.py` | V-EN-21, V-EN-22 (stage `benchmark`) |
| `tests/reference/test_value_benchmark.py`, `tests/cli/test_benchmark_stage.py`, `tests/validation/test_rules_benchmark.py`, `tests/scripts/test_build_value_benchmark.py`, additions to `tests/reporting/` and `tests/web/` | |

| Modified | Change |
|---|---|
| `avm/contracts/results.py`, `config.py`, `__init__.py` | Additive fields, CSV columns |
| `avm/cli/batch.py` | Load the store in `Resources`; call the stage; manifest key |
| `avm/cli/main.py` | `avm ncreif benchmark-list` |
| `avm/validation/runner.py` | `run_benchmark` |
| `avm/reporting/layout.py`, `notes.py`, `portfolio_csv.py`, `json_out.py` | Block, notes, columns, removal of cell figures when not embedded |
| `avm/web/assumptions_used.py`, `avm/web/static/valuate.js` | Benchmark block, year built |
| `avm_data/reference/ncreif/README.md`, `.gitignore` | Layout and build steps; tracking per Q4 |

### Rows for `docs/CONTRACT_CHANGES.md` (numbers assigned when added)

| Contract | Change | Why | Area |
|---|---|---|---|
| `EngineResult.benchmark` (`contracts/results.py`, additive) | `ValueBenchmark \| None`; left out of the JSON while unset | NCREIF value benchmark, cross-check on the DCF; no hash moves | contracts |
| `ValueBenchmark`, `BenchmarkCut`, `BenchmarkCellRow` (`contracts/benchmark.py`, new) | See plan 5.1 | Same | contracts |
| `Config.value_benchmark` (`contracts/config.py`, additive) | `ValueBenchmarkSettings`; left out of `config_hash` at the defaults | Range percentiles, minimum count, sigma limits, `embed_cell` | contracts |
| `ValuationRow`, `VALUATIONS_CSV_COLUMNS` | Nine `benchmark_*` columns appended; all optional | Portfolio view of the cross-check | contracts, reporting |
| `RunManifest.value_benchmark` (additive, `dict[str, str]`) | Informational: vintage, sha256, quarter. Not part of `_vintages` | A new vintage never blocks a partial run | contracts, cli |
| Validation (`validation/rules_benchmark.py`) | V-EN-21 (warn: DCF outside the benchmark range) and V-EN-22 (info: no benchmark, fallback level, thin cell, lag). Stage `benchmark`; written to `validation.csv` only, never to `result.flags` | Status, `n_warn`, confidence and the review gate do not change | validation |
| Reference store (`reference/value_benchmark.py`, `scripts/build_ncreif_value_benchmark.py`) | Immutable vintages under `reference/ncreif/value_benchmark/` with a sha256 meta file | Licensed pull outside the package; batches never fetch | reference |

### Edits to `docs/PLAN.md`

- C.7: the value benchmark file, its columns and the builder.
- C.10: the nine `benchmark_*` columns.
- D.2: rows V-EN-21 and V-EN-22, with the note that they do not enter `result.flags`.
- F: the Reconciliation block and the Summary line.
- H.1: the benchmark cell falls under the same licence question as the series; `value_benchmark.embed_cell`.

---

## 7. Open questions

| # | Question | Recommended default |
|---|---|---|
| Q1 | What should the warning change? | Nothing but the outputs: it is written to `validation.csv`, the workbook and the page, and does not change status, `n_warn`, confidence or the review gate. The alternatives are (b) count it as an ordinary warning, or (c) make it a serious flag that needs sign-off |
| Q2 | Which range triggers the warning? | P10 to P90 of the cell. About one loan in five would be flagged if the loan book looked like NCREIF; expect more on the low side. Revisit after the P4 report |
| Q3 | Self storage: per SF or per unit? | Per SF (unit sizes vary too much for per-unit to mean anything). Multifamily and seniors per unit. P0 confirms what NCREIF actually reports |
| Q4 | Printing and tracking of the cell data | Print the dollar benchmark, range, cut and count; keep the per-SF figures out unless `embed_cell` is true. Track the vintage file in git the same way `ncreif_series.csv` is (private repository), following the decision of 2026-11-23 |
| Q5 | Adjust for NCREIF's institutional quality? | Not in the first build. Show the percentile; decide on a factor by property type from the P4 report |
| Q6 | Use year renovated as the effective age? | No. Year built only; year renovated is shown beside it |
| Q7 | Data center and "other" | No benchmark (value per SF is not how data centers are priced, and the NCREIF cells are thin) |
| Q8 | Approvals | P0 (about a dozen queries) and the P1 build (about 128 queries) each need a yes before they run. Later quarters: one build per NCREIF release, on request |

Not a question, but a dependency: `year_built` is blank on most loans today. Until the loan package and property
files carry it, most benchmarks will be "all ages". Making it a prompted field in the `avm-loan-package` skill is a
small follow-up and is outside this plan.

## User decisions (2026-11-25)

**Later decisions (supersede the text above where they differ):**

- **CBSA only, no geographic fallback.** The benchmark reads the loan's own CBSA and nothing wider. The chain of 3.2 is
  cut to the CBSA steps: subtype (when there is one) then type (not mall), each at the specific band, the wide band, then
  all ages. Division, region, national and the state-to-division fallback are not read. The rows for them may stay in the
  data file, unused. If no CBSA cell has `prop_count >= min_prop_count` (masked or below the minimum, after the age bands
  and then the subtype are dropped), the loan gets **no value**: status `no_data`, note `no NCREIF data for CBSA <code>`,
  no range, blank `benchmark_*` values, no DCF test, and V-EN-22 (info) with that note. The workbook block shows the CBSA
  cells tried and why each was not used (masked or below minimum, with the count), and no range formulas. The page shows
  the same list.
- **All NCREIF data may be committed** to the private repositories (`avm_data/reference/ncreif/`); the `.gitignore`
  exclusion is removed. The licence is still unconfirmed for anything beyond the private repositories
  (`LICENSE_STATUS.md`). The test `tests/reference/test_ncreif.py::test_ncreif_folder_holds_no_credentials` replaces the
  old "not tracked" check: no file named like a credential, and no password, token, API key, secret, bearer header or
  private-key block in any file in the folder.

- **NCREIF pull approved:** run the P0 field-confirmation queries (~12) and the P1 pull (~128 queries, latest 4 quarters) with the saved login. Never print credentials.
- **Q1 flag effect:** warning only (V-EN-21); status, confidence, review gate and value unchanged.
- **Year built:** take it from the stored MetIQ appraisal read when already present; no new paid reads; blank otherwise.
- **Q4 licence/printing:** NCREIF cell figures may appear everywhere (workbooks, page, CSV), and the benchmark data file is committed to the private repos (`embed_cell` default true).
- Other open questions: take the plan's recommended defaults.

## P0 results (2026-11-25, quarter 20263)

Script: `scripts/ncreif_field_check.py` (28 queries, output kept outside the repo). Results:

| Check | Result | Decision |
|---|---|---|
| Control: misspelled field in WHERE (`[ZzNoSuchField]>0` and `>100000000`) | Both give **233** rows, not the baseline (13,225) and not zero | A name whose counts equal the control is rejected. Real fields give 0 for the impossible filter |
| Square feet `[SqFt]` | `>0`: 12,642 of 13,225; impossible: 0 | Accepted. `SqFt` is the per-SF quantity; `[SqFt]>0` is in every query |
| Units candidates | `Units` accepted (`>0`: 5,911; impossible: 0). `UnitCount`, `NumUnits`, `NumberOfUnits`, `Unit_Count` are the control signature (233) | **Units** is the field. Per-unit only for Residential and Seniors Housing; Units is 0 or blank for other types |
| Expressions `AVG(MV/[SqFt])`, `StDev(MV/[SqFt])` | Accepted | Used |
| `LOG` in aggregates: `AVG(LOG(MV/[SqFt]))`, `StDev(LOG(...))`, and both in one SELECT | Accepted | **Log moments** (`ln_mean`, `ln_sd`) are stored and used. Plain moments are the fallback |
| Outlier guard (5 to 5,000 per SF) | Unguarded mean MV/SF 5,734 with sd 277,041 (extreme outliers). Guarded: mean 330, sd 300, n 12,423 of 12,456 | The guard is needed and is applied in WHERE. Per-unit guard 5,000 to 2,000,000 |
| `YrBuilt` | `COUNT(YrBuilt)` equals the type count for every type. Missing year is coded **0** (Industrial 125, Office 10, Other 20) and a few rows match neither `>1800` nor `<=1800` (Residential 4, Self Storage 11, Retail 2) | Band clauses carry `>1800` explicitly; the all-ages cell holds every row. `MIN`/`MAX(YrBuilt)` return HTTP 500 and are not used |
| Units by type | Residential 2,909 rows, Self Storage 1,341, Seniors 242; mean units about 263 (Residential), 614 (Self Storage), 136 (Seniors) | Self Storage stays per SF (plan Q3) |
| Rejections | `MIN(YrBuilt)`/`MAX(YrBuilt)` only (HTTP 500 in 0.6 s, a query-shape error) | Dropped |

Notes for the plan: the **per-SF** guard leaves about 0.3% of rows out; the **per-unit** national mean is not usable as a
point figure (equal-weighted, skewed by small assets), which is why the log moments and the median are used.
Only the P0 check's national single-quarter numbers are recorded here.

## P1 build (2026-11-25)

Vintage `2026Q3` (`avm_data/reference/ncreif/value_benchmark/2026Q3.csv`, `.meta.json`), built by
`scripts/build_ncreif_value_benchmark.py --last-quarter 20263`: 128 queries, window 20254 to 20263, one relogin
with one token refresh during the run (recorded as `relogins: 1` in the meta), 23,144 cells, exit 0.

| Basis / level | Cells |
|---|---|
| sf / cbsa | 10,573 |
| sf / division | 4,223 |
| sf / region | 2,657 |
| sf / national | 926 |
| unit / cbsa | 2,796 |
| unit / division | 1,054 |
| unit / region | 683 |
| unit / national | 232 |

Masked share: of the 588 CBSA x SF type cells (4 SF types, all ages, 2026Q3, from the 147 CBSAs on the crosswalk),
**64.6% are absent** (208 present). Cells below the default minimum of 10 properties: 6,491 of the 10,573 CBSA cells
over the window, so the fallback to division or region will be common. sha256 `56aac65c51603f8635c37e839d65bf4d1326faaaae2b1ce5380e13c09b4cc595`.
The vintage is git-ignored by `.gitignore:19-22` (`avm_data/reference/ncreif/*`); the user's decision to commit it needs
a `.gitignore` exception, which was not made (not in the allowed file list).
- **Workbook must show the calculation (user, 2026-11-25):** a Benchmark block with live formulas showing every step: property basis (NRA or units, with provenance), NCREIF cell used (type/subtype, geography level, year-built band, quarter, vintage + sha) and the fallback trail of levels skipped and why (masked / below min count), cell count, mean value per SF or unit, standard deviation, lognormal parameters (sigma = SQRT(LN(1+(sd/mean)^2)), mu = LN(mean) - sigma^2/2, with floor/cap shown), percentile values per SF/unit (P10/P25/P50/P75/P90 = EXP(mu + z x sigma) with z as shown constants), benchmark values = per-SF/unit x NRA/units, DCF value, ratio DCF/P50, DCF percentile = NORM.S.DIST((LN(DCF per unit) - mu)/sigma) or equivalent, and the V-EN-21 test result. Every formula gets a recalc parity case (formula DSL may need LN/EXP/SQRT/NORM.S.DIST; use only functions LibreOffice recalculates identically).
- **No geographic fallback (user, 2026-11-25):** the benchmark uses the loan's CBSA only. Within the CBSA the age band, then the subtype, may be dropped; if no usable CBSA cell remains, no benchmark value is produced (V-EN-22 info). Division, region and national cells are never used.

## Review 2026-11-25 (code review findings on the benchmark)

- **DCF percentile (workbook):** `IF(DCF per quantity > 0, NORM.S.DIST((LN(...) - mu) / sigma), 0)`. A zero or negative DCF
  gives 0, as `LognormalRange.percentile_of`; the workbook no longer errors with `#NUM!`.
- **Spread figures:** a cell with blank sd or ln_sd is skipped like `below_min` (trail reason `no_spread`, "no spread
  figures"). `compute` never raises for it.
- **Crosswalk (plan 3.2, CBSA only):** the property's CBSA maps to the 2020 NCREIF code the way `ncreif._geo_codes` does:
  the 2020 crosswalk first, then the 2010 crosswalk; a metro division keys its cells by its parent CBSA. A CBSA that is
  on a present crosswalk but not in it has no steps (no value, `no_data`, note "CBSA X is not on the NCREIF crosswalk").
  With no crosswalk file on the data root the code is its own, as in `_geo_codes` (the test root has none).
- **Vintage read once per batch:** `_prepare` resolves it (`resolve_benchmark`), only when `value_benchmark.enabled`. A
  read or parse failure of any kind becomes a V-EN-22 note naming the kind of failure (`unreadable (OSError)`), never a
  path, and never fails the batch or a web valuation.
- **Manifest:** `value_benchmark` records the batch's vintage (sha256, quarter); `value_benchmark_vintages` lists the
  vintages the loans carry (a partial run keeps loans read from an older vintage).
- **Settings:** `sigma_floor` above `sigma_cap` is refused when the settings load.
- **Page:** quantity is a number; the quarter lag reads "N quarter(s) before the as-of quarter".
