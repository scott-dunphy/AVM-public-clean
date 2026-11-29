# AVM build plan

Status: plan for review, 2026-11-19. No application code exists yet.
Scope: batch valuation of collateral behind commercial mortgage loans. Greenfield repo, Python 3.14 (`.venv`).

Contents: [0 Decisions and flags](#0-decisions-and-flags) · [A Architecture](#a-architecture) · [B Engine spec](#b-engine-spec) · [C Schemas](#c-schemas) · [D Validation rules](#d-validation-rules) · [E AI standardization](#e-ai-standardization-layer) · [F Excel workbook](#f-excel-workbook-per-loan) · [G Work packages](#g-build-plan-work-packages) · [H Risks, open questions, not in v1](#h-risks-open-questions-not-in-v1)

---

## 0. Decisions and flags

The six decisions given are adopted. Points where this plan refines or pushes back:

| # | Given decision | Flag / refinement adopted in this plan |
|---|---|---|
| 1 | New lean aggregate engine, no OpenDCF import | Adopted. The OpenDCF clone has **no LICENSE file**, so nothing is copied from it, including test modules. Parity fixtures are re-transcribed from the public filings (see G, WP8). |
| 3 | Constant recovery efficiency | A constant ratio is wrong for base-year/stop leases: recoveries there grow faster than expenses and reset to zero at rollover. Plan keeps constant efficiency as the default (`recovery_structure: net`) and adds a `base_year` structure that converts the calibrated efficiency into an implied dollar stop (B.5). Occupancy in the denominator is **physical, area-weighted** (defined in B.5). Management fee is kept out of the recoverable pool in v1 to avoid a circular reference in the workbook; its recovery is absorbed by the calibrated efficiency. |
| 4 | Rollover aggregated by expiry year and unit type | Adopted, with each cohort carrying its **area-weighted mean months-to-expiry** so downtime and rent changes land in the right part of the year. Second and later generations of rollover are generated so years 6-11 are not overstated. |
| 5a | **AI reads each document once, then never again** (decided 2026-11-19). An appraisal or OSAR PDF is extracted once per file sha256 into a reviewed structured extract. Every later use, including batch runs, quarterly re-runs and valuation reruns, reads that stored extract and makes no model call. A new model call happens only for a new file sha, gated by V-AI-02. The extract store is the system of record, so re-running a quarter costs nothing in AI. (2026-11-21: every file goes to MetIQ; there are no servicer column mappings or format fingerprints.) |
| 5 | AI mapping approved once per servicer/format | Works for tabular files (canonical-header files and unambiguous alias matches run without approval; only AI proposals wait for a human). It does **not** work for appraisal PDFs, which are free-form: every appraisal extract is reviewed per loan (`extract_review.md`, `status: reviewed`) before any number is used. This is the one place an AI-read number can reach a valuation (origination value, cap, NOI), so the review gate is a hard `fail` rule (V-APP-01). |
| 6 | Parity against published appraisals | "Truth" is the **published appraisal value**. Roughly half the public fixtures publish only annual aggregates, so parity is split in two tiers: Tier A replays published cash flows through the DCF kernel (should match within the band implied by the rounding of printed rates); Tier B strips lease terms from the published rent rolls and measures the lite-engine error. No public fixture covers storage, seniors, malls or data centers; those rely on hand-calculated goldens. |
| - | Number type | **float64 throughout the engine**, not Decimal. The workbook must reproduce the engine with live formulas and Excel computes in IEEE doubles; Decimal would make exact agreement impossible. Policy in B.1. |
| - | Output folder | `output/bridge/` holds the per-loan workbook and JSON (the "bridge" files). Kept as named. |

---

## A. Architecture

### A.1 Package tree

```
AVM/
  pyproject.toml                 # WP0
  docs/PLAN.md
  avm/
    contracts/                   # WP0. Pydantic v2 frozen models + enums. No I/O. Imported by every layer.
      enums.py                   # PropertyType, RentBasis, Frequency, DiscountTiming, Severity, SourceType, ...
      provenance.py              # Provenance, Sourced[T]
      inputs.py                  # EngineInput and children (C.9)
      results.py                 # EngineResult and children (C.10)
      flags.py                   # ValidationFlag
      modules.py                 # PropertyTypeModule Protocol, RevenueSchedule
    engine/                      # PURE. imports: stdlib math/datetime + avm.contracts only. No file, env, clock, network.
      grid.py  growth.py         # WP0 (shared helpers: period grid, overlap(), growth indices)
      rollover.py                # WP1 cohort generations
      revenue_leased.py          # WP1 leased-space kernel (office, industrial, retail, mall, data center base rent)
      opex.py recoveries.py capital.py cashflow.py dcf.py direct_cap.py sensitivity.py run.py   # WP1
      types/                     # WP2 property-type modules
        registry.py office.py industrial.py retail.py mall.py data_center.py
        unit_kernel.py multifamily.py storage.py seniors.py
      indexing.py reconcile.py bridge.py                                                      # WP3
    reference/                   # WP4. Loaders/resolvers for avm_data/reference. I/O lives here.
      library.py ncreif.py geo.py config.py
    ingest/                      # WP5. Files -> canonical tables -> EngineInput
      readers.py aliases.py mapping_store.py rent_roll.py operations.py osar.py appraisal.py
      calibration.py overrides.py assemble.py
    validation/                  # WP5. Rule registry and runner
      rules_input.py rules_engine.py runner.py
    ai/                          # WP6. Provider interface, proposal log. Optional at runtime. Nothing is masked.
      provider.py prompts.py schemas.py audit.py backends/{null.py,file_replay.py,http.py,anthropic.py}
    reporting/                   # WP7. EngineResult -> xlsx / json / csv
      workbook.py layout.py json_out.py portfolio_csv.py recalc.py
    cli/                         # WP9. Typer app; batch orchestration
      main.py batch.py
    parity/                      # WP8. Fixture adapters and error report (imports engine + contracts)
      adapters.py report.py
  scripts/build_ncreif_series.py # WP4. Run by a licensed user only
  tests/
    conftest.py golden/          # WP0
    engine/ types/ index/ reference/ ingest/ ai/ reporting/ parity/ cli/     # one dir per WP
  avm_data/                      # data root (outside package; path from --data-root or AVM_DATA_ROOT)
```

### A.2 Layer rules (enforced by `tests/test_import_boundaries.py`, WP0)

| Layer | May import | Must not |
|---|---|---|
| `contracts` | pydantic, stdlib | anything in `avm.*` |
| `engine` | `contracts`, stdlib | pandas, openpyxl, yaml, `ingest`, `reference`, `ai`, `reporting`; `open()`, `datetime.now()`, env vars, randomness |
| `reference`, `ingest`, `validation` | `contracts`, pyyaml, openpyxl, pdfplumber | `engine` internals (only `contracts`), `ai` except via `ai.provider` interface in `ingest.mapping_store` |
| `ai` | `contracts`, stdlib; backend libs only inside `ai/backends/*` | `engine`, `reporting` |
| `reporting` | `contracts`, xlsxwriter, openpyxl | `engine` (it renders an `EngineResult`; it never recomputes) |
| `cli` | everything | - |

Dependencies (all have Python 3.14 wheels, checked 2026-11-19): pydantic 2.14, PyYAML 6.0, openpyxl 3.1 (read xlsx), XlsxWriter 3.3 (write formulas with cached values), pdfplumber 0.11 (PDF text/tables), typer 0.29, pytest. pandas is allowed in `ingest` only. LibreOffice (`soffice`, present at `/opt/homebrew/bin/soffice`) is a test-time tool for recalculating workbooks.

### A.3 Batch data flow

```
avm run-batch <as_of_label>
 1 load manifest.yaml, loans.csv, reference/config/avm.yaml          cli.batch
 2 per loan (isolated; one failure never stops the batch):
   a locate files (manifest globs)                                   ingest.readers
   b standardize each file: header-alias mapping -> saved mapping YAML
        -> else status NEEDS_MAPPING (AI proposal is a separate, offline command)   ingest.mapping_store
   c parse to canonical tables with a Provenance per value           ingest.rent_roll/operations/osar/appraisal
   d input validation (D, V-IN-*)  -> any fail: loan status FAILED_INPUT, skip to g
   e resolve assumptions (library x CBSA x quality), NCREIF series, overrides
        -> EngineInput (frozen, hashable)                            reference.*, ingest.assemble
   f result = engine.run.value_loan(EngineInput)   (pure)            engine
     engine checks (V-EN-*) appended to result.flags                 validation.rules_engine
   g write bridge/{loan_id}.xlsx, bridge/{loan_id}.json; append rows to
     valuations.csv, validation.csv; exceptions to errors.log        reporting, cli.batch
 3 write output/run_manifest.json (input hashes, code version, config hash, counts)
```

`value_loan` is deterministic: same `EngineInput` gives byte-identical JSON. `EngineInput.input_hash` (SHA-256 of canonical JSON) is written to every output.

---

## B. Engine spec

### B.1 Conventions

- **Numbers**: Python `float` (IEEE-754 double). No rounding inside the engine. Rounding happens only (a) in presentation fields named `*_rounded` (`ROUND(x, -3)` for values >= $1m, else `-2`) and (b) in the bridge (B.12). All rounding is Excel `ROUND` (2026-11-21): halves away from zero, applied to the 15-significant-digit decimal of the float. This is `avm.contracts.excel_round`, the one implementation used by `RoundingConfig`, the bridge and the workbook formula evaluator, so `2.675 → 2.68` and `-2.5 → -3` (Python's `round` would give 2.67 and -2). Comparisons in tests: `rel=1e-9` engine vs golden, `abs=$1` workbook vs JSON on values, `rel=1e-6` on rates.
- **Rates** are decimal fractions per year (`0.0725`). **Money** in USD. **Area** in SF; units for unit-based types; kW for data center critical load. Rents are annual unless the field name ends `_monthly`.
- **Dates**: `as_of` = valuation date. `analysis_start` = `as_of + 1 day` snapped to the first of the next month if not already a month start. All projection timing is in **months from `analysis_start`** (`x`, a float).
- **Period grid**: frequency `annual` (default) or `quarterly`; `m` = months per period (12 or 3); `Δ = m/12`. Hold `N = hold_years/Δ` periods; projection runs `K = N + 12/m` periods so a forward 12-month NOI exists for the terminal. Period `t` covers months `[(t-1)m, tm)`. Analysis year `y(t) = ceil(t·Δ)`.
- **Fiscal vs calendar**: projection periods are analysis periods anchored at `analysis_start`, never fiscal or calendar years. Historical statements keep their own `period_start`/`period_end`; `fiscal_year_end_month` on the property labels them and selects the base period (B.4). Parity fixtures set `analysis_start` explicitly to the appraisal's first fiscal month.
- **Discount timing**: `end` (default) or `mid` period.
- **Helpers** (`grid.py`, `growth.py`):
  - `overlap(a, b, t) = max(0, min(b, t·m) − max(a, (t−1)·m))` months of `[a,b)` inside period `t`.
  - `per(x) = min(K, int(x // m) + 1)` period containing month `x`.
  - `G(series, t) = Π_{k=2..y(t)} (1 + g_k)`; growth steps at the start of each analysis year; year 1 = 1.0. `g_k` comes from a schedule (years 1..n, last value held).

### B.2 Leased-space rent and rollover (office, industrial, retail, mall, data center)

Input: suites → cohorts. A **cohort** `c` = (unit_type `u`, expiry bucket). Buckets: analysis years 1..(K·Δ), `BEYOND` (expires after month `K·m`), `MTM` (month-to-month, or lease_exp < as_of with a tenant: expiry set to `mtm_term_months`, default 6, with warn V-IN-12), `VACANT`.

Per cohort: `A_c` (area), `R_c` (annual contract rent at as-of, $), `x_c` = area-weighted mean months from `analysis_start` to expiry, `p_c` renewal probability (library, or area-weighted suite override).

**Vacant space split** (computed in the engine, `rollover.split_vacant`, from the `VACANT` cohorts; ingest passes vacant area unsplit) using library `stabilized_occupancy` `occ*`: `A_leaseup = max(0, occ*·NRA − A_occupied)` clipped to vacant area, allocated to unit types pro rata to their vacant area; the rest is `A_structural` (never leased). Lease-up cohort: `x_0 = 0`; its **first** generation uses `p = 0` and downtime `vacant_lease_up_months / 2` (even absorption, mean commencement at half the lease-up period).

**Library parameters per unit type `u`**: `MR_u` market rent ($/SF/yr at as-of), `g_mkt` schedule, `g_ip` in-place escalation, `g_new` new-lease escalation, `p` renewal probability, `d` downtime months, `T_new`, `T_ren` term months, `TI_new`, `TI_ren` ($/SF), `LC_new`, `LC_ren` (share of term rent), `FR_new`, `FR_ren` free months, `adj_ren` renewal rent adjustment (default 0), `g_lc` leasing-cost growth.

**Blended (probability-weighted) values**, computed **per generation**. Generation 1 (the first rollover) uses the cohort's own `p_c` (suite overrides, or the lease-up values above); generations ≥ 2 always use the library values for the unit type. Subscript `g` is omitted below:
```
d_b  = (1 − p)·d                    T_b  = p·T_ren + (1 − p)·T_new
fr_b = p·FR_ren + (1 − p)·FR_new    ti_b = p·TI_ren + (1 − p)·TI_new
rent_blend = p·(1 + adj_ren) + (1 − p)
lc_blend   = p·(1 + adj_ren)·LC_ren + (1 − p)·LC_new
```

**Generations** `g = 0..` for each cohort (g = 0 is the in-place lease):
```
x_0 = x_c                       (expiry of in-place lease; VACANT lease-up: 0; BEYOND: +inf)
s_g = x_{g−1} + d_b             (commencement of generation g ≥ 1)
x_g = s_g + T_b                 (its expiry)
S_g = MR_u · G(g_mkt, per(x_{g−1})) · rent_blend          ($/SF/yr starting rent, g ≥ 1)
generate while s_g < K·m
```

**Per period t**:
```
esc_ip(t)   = (1 + g_ip)^(y(t) − 1)                                  in-place bumps on analysis anniversaries
steps(g,t)  = max(0, int(((t − 0.5)·m − s_g) / 12))                  whole years since commencement at period midpoint
rent_0(t)   = R_c/12 · esc_ip(t) · overlap(0, x_0, t)
rent_g(t)   = A_c · S_g/12 · (1 + g_new)^steps(g,t) · overlap(s_g, x_g, t)          g ≥ 1
free_g(t)   = A_c · S_g/12 · overlap(s_g, s_g + fr_b, t)                            g ≥ 1
down_g(t)   = A_c · MR_u·G(g_mkt,t)/12 · overlap(x_{g−1}, s_g, t)                   turnover vacancy at market, g ≥ 1
struct(t)   = A_structural,u · MR_u·G(g_mkt,t)/12 · m
occ_mo_c(t) = overlap(0, x_0, t) + Σ_{g≥1} overlap(s_g, x_g, t)                     occupied months

BaseRent_t      = Σ_c [ rent_0 + Σ_g rent_g ]
FreeRent_t      = Σ_c Σ_g free_g
TurnoverVac_t   = Σ_c Σ_g down_g + Σ_u struct
PotentialRent_t = BaseRent_t + TurnoverVac_t
occ_t           = Σ_c A_c · occ_mo_c(t) / (m · NRA)                                 physical, area- and time-weighted
```

**Leasing capital**, booked in period `per(s_g)`, g ≥ 1:
```
avg_esc = ((1+g_new)^(T_b/12) − 1) / (g_new · T_b/12)   if g_new > 0 else 1
TI_g = A_c · ti_b · G(g_lc, per(s_g))
LC_g = A_c · MR_u · G(g_mkt, per(x_{g−1})) · (T_b/12) · avg_esc · lc_blend
```

**Quantity**: `A_c`, `NRA` and all "per SF" parameters are in the module's `quantity_unit`. For data center wholesale/colo cohorts that is kW (`A_c = capacity_kw`, `NRA = critical_kw`, rents and TI per kW); powered-shell cohorts stay in SF and are run as a second quantity group with its own occupancy.

**No-escalation-data policy**: rent rolls carry no step schedules, so in-place rent grows at library `g_ip` (flag V-IN-14 info on every loan; overridden by an optional `escalation_pct` rent-roll column). The tornado (B.13) always shows the `g_ip = 0` case.

### B.3 Vacancy, credit loss, EGI

```
Basis_t = PotentialRent_t + Recoveries_t + OtherIncome_t
GV_t    = max(0, gv · Basis_t − TurnoverVac_t)        general vacancy allowance, reduced by modeled turnover/structural vacancy
CL_t    = cl · (Basis_t − TurnoverVac_t)
EGI_t   = BaseRent_t − FreeRent_t + Recoveries_t + OtherIncome_t − GV_t − CL_t
```
`OtherIncome_t = Σ_j base_j · Δ · G(g_j, t)` for each other-income line (parking, percentage rent, RUBS, fees, power reimbursement).

### B.4 Operating expenses

**Base period** selection, first available: override → trailing 12 months ending within 12 months of `as_of` (widened from 6 on 2026-11-20) (sum of 4 quarters or latest annual) → latest OSAR normalized year → appraisal year-1 expenses grown at `g_opex` from the appraisal date (warn V-IN-22). Each base line: `base_l` (annual $), `category`, `recoverable` (bool), `growth_key` (`opex`|`tax`|`insurance`|`utilities`|`none`), `variable_share v_l ∈ [0,1]`, `pct_of_egi` (nullable).

```
Opex_{l,t} = base_l · Δ · G(g_{growth_key}, t) · [ (1 − v_l) + v_l · occ_t / occ_base ]      fixed-amount lines
Fee_t      = φ · EGI_t                                                                        pct_of_egi line (management)
RecOpex_t  = Σ_{l recoverable, not pct_of_egi} Opex_{l,t}
Opex_t     = Σ_l Opex_{l,t} + Fee_t
NOI_t      = EGI_t − Opex_t
```
`occ_base` = physical occupancy of the base period (rent roll as-of occupancy if the statement gives none). A statement occupancy of 0 counts as none: it is never a divisor (V-IN-45).

**Lump-sum statements** (ingest, before the lines are built; V-IN-45): a base period with no opex line but a `total_opex` subtotal gets one `other_opex` line equal to the subtotal. A base period with a single fixed opex line and no `management_fee` line is taken to include the fee: `fee = mgmt_fee_pct · statement EGI` (capped at the lump) is split out as a `management_fee` line, so the engine's `Fee_t` replaces it instead of being added on top. The appraisal base period is never changed.

**Year-1 level**: `G` is 1.0 in year 1, so `base_l` must already be at year-1 price level. Ingest restates each statement amount once: `base_l = stmt_l · (1 + g_{growth_key})^(gap/12)`, `gap` = months from the midpoint of the base period to the midpoint of analysis year 1 (a trailing-12 ending at `as_of` gives `gap = 12`, i.e. one year of growth). `gap` and the statement amount are both stored on the `OpexLine` and shown on the `Opex` tab. Other-income base amounts are restated the same way. `NOI_ip` (B.8) uses the unrestated statement amounts.

### B.5 Recoveries

**Calibration** (owned by WP5: pure function `ingest.calibration.recovery_efficiency`; the engine only receives the result in `EngineInput.recovery` and never recalibrates):
```
eff = Reimb_hist / (RecOpex_hist · occ_hist)            clamp to [0, 1.10]
```
Source order: (1) base-period operating statement with a reimbursement line, recoverable flags and occupancy (labelled `osar` when the base period comes from the OSAR); (1b) if that statement breaks out no recoverable opex (recoverable pool 0) and the structure is `net` or `base_year`: the total-expense ratio `eff = Reimb / (TotalOpex_ex_fee · occ_hist)` (source `total_expense_ratio`), every fixed opex line except the management fee (and data-center power under pass-through) then in the pool; the loan keeps its stated structure (`base_year` uses the implied stop below, reset at rollover; `net` the net formula); no fitted stop, no gross-up, no history calibration on this pool; (2) OSAR expense-reimbursement line; (3) appraisal: `reimb / (recoverable opex · (1 − vacancy))`; (4) admin default `recovery_efficiency_default` by property type. The source used is recorded in provenance; (1b), (3) and (4) raise V-IN-24 warn. **Zero efficiency** (any source): a `base_year` loan whose efficiency is 0 after the clamp and that has no fitted stop gets pass-through share `b = 0`, so its recoveries are 0 in every period (the implied stop `RecOpex_base · (1 − 0)` would otherwise recover cost growth on a building that recovered nothing); V-IN-24. `occ_hist` is **physical occupancy by area** for the same period (statement value, else average of rent-roll occupancy at period start and end, else as-of occupancy).

**Forward**, by `recovery_structure` (property.yaml, else library by type):

| structure | Formula |
|---|---|
| `net` (default; industrial, retail, mall, data center shell) | `Recoveries_t = RecOpex_t · [ occ_ip_t · eff + occ_roll_t · eff_mkt ]` where `occ_ip_t` = occupancy from generation-0 leases, `occ_roll_t` = occupancy from generations ≥ 1, `eff_mkt` = library `market_recovery_efficiency` (default = `eff`) |
| `base_year` (office default) | Implied stop from calibration: `Stop_0 = RecOpex_base · (1 − eff)` (annual $, whole building). In place: `Rec_ip_t = max(0, RecOpex_t − Stop_0·Δ) · occ_ip_t`. Generation g ≥ 1 of cohort c: `Stop_{c,g} = RecOpex_{per(s_g)}` (base year resets at commencement); `Rec_{c,g,t} = max(0, RecOpex_t − Stop_{c,g}) · (A_c/NRA) · overlap(s_g, x_g, t)/m`. `Recoveries_t = Rec_ip_t + Σ Rec_{c,g,t}` |
| `gross` / `none` | `Recoveries_t = 0` |
| `other_income` (multifamily, storage, seniors) | No recovery line. Utility/RUBS reimbursement: `RUBS_t = UtilOpex_t · occ_t · eff_util` with `eff_util = utility reimbursements / (utility expense · occ)` calibrated the same way; reported inside `OtherIncome_t` as line `utility_reimbursement`. Fees are ordinary other-income lines. |
| `power_pass_through` (data center, in addition to `net` for the non-power pool) | Power expense is excluded from `RecOpex`. `PowerCost_t = power_base · Δ · G(g_util, t) · (kW_leased_t / kW_leased_base)`; `PowerReimb_t = PowerCost_t · eff_power · (1 + power_markup)`; `eff_power = power reimbursements / power cost` from history (default 1.0, markup 0). Reported as its own revenue line; excluded from `eff`. |

No gross-up of variable expenses to a reference occupancy in v1.

### B.6 Capital and cash flow

```
Reserves_t = reserve_rate · quantity · Δ · G(g_opex, t)        quantity = NRA, units or kW per type
CapItems_t = Σ scheduled capital items falling in period t     (property.yaml / overrides; dated, nominal $)
CF_t       = NOI_t − TI_t − LC_t − Reserves_t − CapItems_t
```
NOI is **before reserves** (matches NCREIF NOI). `cap_noi_net_of_reserves` (config, default false) deducts reserves from the NOI used in B.8 and the terminal.

### B.7 DCF and terminal

```
DF_t      = (1 + r)^(−t·Δ)            timing = end
          = (1 + r)^(−(t − 0.5)·Δ)    timing = mid
NOI_term  = Σ_{t=N+1..K} NOI_t        terminal_noi_basis = forward (default)
          = Σ_{t=N−12/m+1..N} NOI_t   terminal_noi_basis = final_year
TV_gross  = NOI_term / exit_cap
TV_net    = TV_gross · (1 − selling_cost)
PV_TV     = TV_net · (1 + r)^(−N·Δ)                 always discounted from the end of the hold
V_dcf     = Σ_{t=1..N} CF_t · DF_t + PV_TV
```
Kernel signature (used directly by Tier A parity): `dcf.value(cash_flows: list[float], r, delta, timing, *, noi_terminal=None, exit_cap=None, selling_cost=0.0, reversion_net=None) -> DcfResult`. Hold length = `len(cash_flows)` (fixtures run 10 to 13 years). Exactly one of (`noi_terminal` + `exit_cap`) or `reversion_net` is given; `reversion_net` replaces `TV_net` for reports that print the net resale directly. A third timing, `monthly`, exists for parity only: each period's cash flow is spread evenly over its months and discounted at `(1 + r)^(−k/12)`, `k` = month number; the reversion is discounted from the end of the hold.
Reported: `pv_cash_flows`, `pv_terminal`, `terminal_share = PV_TV / V_dcf`, `implied_going_in_cap = Σ_{t≤12/m} NOI_t / V_dcf`, unlevered IRR check (equals `r` at `V_dcf`).
`r`, `exit_cap` from the library positioned by quality (B.14); `exit_cap` may be given as `going_in_cap + exit_cap_spread`.

### B.8 In-place cap value

```
Rev_ip   = Σ_c R_c (occupied suites, annualized contract rent at as-of)
         + Recoveries_ip (B.5 at as-of occupancy, base-period RecOpex, annual)
         + OtherIncome_base
CL_ip    = cl · Rev_ip
Fee_ip   = φ · (Rev_ip − CL_ip)
NOI_ip   = Rev_ip − CL_ip − Σ fixed base opex − Fee_ip             no lease-up, no general vacancy beyond actual
cap_ip   = library going_in_cap_rate (type × CBSA × quality)
           fallback: cap_orig + (ncreif_cap(q1) − ncreif_cap(q0))  origination cap moved by the NCREIF cap-rate series
CapDeduct = Σ CapItems in months [0, 24)                           scheduled items only, undiscounted
V_cap    = NOI_ip / cap_ip − CapDeduct
```
Cross-check `NOI_t12` (base-period statement NOI) is reported next to `NOI_ip`; rule V-EN-06 warns when they differ by more than 10%. `V_cap` is not produced when `NOI_ip ≤ 0` (approach weight 0, flag).

### B.9 Unit-occupancy kernel (multifamily, self storage, seniors)

Per unit type `u`: `n_u` units, `o_u` occupied, `ip_u` in-place rent ($/unit/month), `mr_u` market (street) rent, `sf_u`.
```
occ_0 = Σ o_u / Σ n_u
occ_t = occ_0 + (occ* − occ_0) · min(1, mid_t / stab_months)      mid_t = (t − 0.5)·m; linear to stabilized occupancy
```
| Type | Revenue build |
|---|---|
| Multifamily | `GPR_t = Σ n_u·mr_u·12·Δ·G(g_mkt,t)`; `LTL_t = Σ n_u·(mr_u − ip_u)·12·Δ·G(g_mkt,t)·max(0, 1 − mid_t/ltl_burnoff_months)`; `Vac_t = (1 − occ_t)·(GPR_t − LTL_t)`; `Conc_t = conc·(GPR_t − LTL_t − Vac_t)`; `BaseRent_t = GPR_t − LTL_t − Vac_t`, `FreeRent_t = Conc_t`, `TurnoverVac_t = Vac_t` (so `GV_t` in B.3 only tops up to the `gv` floor). Turn cost `= turn_cost_per_unit · Σn_u · occ_t · turnover_rate · Δ · G(g_opex,t)` booked as capital (`TI_t`). |
| Self storage | In-place rate rolls toward street with churn and existing-customer increases. `churn = 1 − (1 − moveout_monthly)^m`; `ip_{u,t} = (1 − churn)·ip_{u,t−1}·(1 + ecri_annual·Δ) + churn·street_{u,t}·(1 − move_in_discount)`, `street_{u,t} = mr_u·G(g_mkt,t)`, `ip_{u,0} = ip_u`. `BaseRent_t = Σ n_u·occ_t·ip_{u,t}·12·Δ`; `TurnoverVac_t = Σ n_u·(1 − occ_t)·street_{u,t}·12·Δ`; ancillary (tenant protection, fees, retail) `= anc_pct · BaseRent_t` in other income. No recoveries. |
| Seniors | Unit types are care levels (IL, AL, MC). `BaseRent_t = Σ n_u·occ_{u,t}·rate_u·12·Δ·G(g_rate,t)` (`rate_u` = monthly rate incl. base care; occupancy per care level); care/ancillary income `= care_pct · BaseRent_t`; community fees `= fee_per_move_in · Σ n_u·occ_t·turnover_rate·Δ`. Expenses use `variable_share` (default 0.45 on labor, dietary, utilities). Value is a going concern (real estate + business); stated on the Summary tab. |

Everything after revenue (B.3 onward) is shared. `NOI_ip` for unit types: occupied units × in-place rent × 12 + base-period other income, less `CL_ip`, base opex and fee.

### B.10 NCREIF indexing of the origination value

Inputs: `V_0` (appraised value), `d0` (appraisal effective date, in quarter `q0`), `as_of` in quarter `q1`, series for the resolved cut (C.7): quarterly `income_return`, `capital_return`, `price_change`, `mvi` (when exported), `cap_rate`. No NOI growth series is used.

```
a_q   = mvi_q                       index_basis = mvi            (default; NCREIF MVI, (SUM(MV)−SUM(MVLag1)+SUM(PSales))/SUM(MVLag1), MVIFLAG = 1)
      = capital_return_q            index_basis = capital_return (used when the series has no MVI: V-EN-17; else a sensitivity)
      = price_change_q              index_basis = price_change   (sensitivity)
w0    = days from d0 to end of q0 / days in q0
w1    = days from start of q1 to as_of / days in q1
A     = (1 + a_q0)^w0 · Π_{q=q0+1..q1−1} (1 + a_q) · (1 + a_q1)^w1          appreciation factor   (q0 = q1: (1+a_q0)^((as_of − d0)/days in q0))
I     = same product on income_return_q − 1                                   cumulative income return (reported, never applied to value)

V_idx = V_0 · A                                                               index value: market value change only
```
- **No NOI adjustment**: the index uses market value changes only. There is no market NOI factor, no implied pricing factor and no property NOI adjustment (V-EN-15 removed).
- **Capex**: the NPI capital return is net of capital expenditure, so the default assumes owner capex bought no value; `price_change` credits it. Property-specific capital spent since origination is not added back in v1.
- **Latest quarter**: if `q1` is not yet published, the product stops at the last published quarter `q_last`, `w1 = 1`, and V-IN-31 warns when the lag exceeds 2 quarters. No extrapolation.
- **Series resolution** (first cut with `prop_count ≥ min_prop_count` (default 20) for every quarter in `[q0, q1]`): subtype × CBSAorDiv → type × CBSAorDiv → subtype × Division → type × Division → type × Region → subtype national → type national → all-property national. The level used is recorded and shown.
- **Income vs appreciation**: workings show both products quarter by quarter; value moves on `A` only.

### B.11 Reconciliation

Approaches `k ∈ {dcf, cap, index}`. Base weights `w0_k` by property type (config; defaults in B.14). Confidence `s_k ∈ [0,1]` starts at 1 and is reduced by flags (config table; e.g. recovery efficiency from admin default: dcf −0.10, cap −0.10; market rent from fallback: dcf −0.20; NCREIF cut at national level: index −0.30; origination older than 7 years: index −0.30; `NOI_ip ≤ 0`: cap = 0; no reviewed appraisal: index = 0).
```
w_k  = w0_k·s_k / Σ_j w0_j·s_j
V    = Σ_k w_k · V_k
dispersion = (max_k V_k − min_k V_k) / V                                 V-EN-08 warn above 0.25
```
No low/high range is produced (removed 2026-11-21, user: "remove low and high"; the reconciled low was a weighted blend of the approach lows, which matched none of them). The sensitivity grid (B.13) shows how value moves with rates. `range_step_bp`, `min_range` and `index.sigma_*` are still accepted in config and ignored, because they are part of every `input_hash`.

If only one approach survives, `V` is that approach and V-EN-09 warns. If none survive, loan status `FAILED_ENGINE`.

### B.12 Value bridge (origination to current)

State function `F(occ, rev_occ, other, opex, cap) = (occ·Q·rev_occ + other − opex) / cap`, with `Q` = NRA (or units).

| | State 0 (origination, from appraisal extract) | State 1 (current) |
|---|---|---|
| `occ` | appraised occupancy | as-of physical occupancy |
| `rev_occ` | (rent + recoveries, net of vacancy/credit loss) / (occ·Q) | `(Rev_ip − CL_ip − OtherIncome_base)` / (occ·Q) |
| `other` | other income | `OtherIncome_base` |
| `opex` | total opex | base opex + `Fee_ip` |
| `cap` | `NOI_0 / V_0` (implied) | `NOI_ip / V` (implied yield on the reconciled value) |

Steps, **fixed order, sequential substitution** (each step changes one argument from state 0 to state 1, holding earlier steps at state 1):

| # | Step | Amount |
|---|---|---|
| 1 | Occupancy | `F(occ1, rev0, oth0, opx0, cap0) − V_0` |
| 2 | Rent and recoveries per occupied unit | `F(occ1, rev1, oth0, opx0, cap0) − F(prev)` |
| 3 | Other income | `F(occ1, rev1, oth1, opx0, cap0) − F(prev)` |
| 4 | Operating expenses | `F(occ1, rev1, oth1, opx1, cap0) − F(prev)` |
| 5 | Market cap-rate movement | `F(…, cap0 + Δcap_ncreif) − F(prev)`, `Δcap_ncreif = ncreif_cap(q1) − ncreif_cap(q0)` |
| 6 | Property-specific yield and reconciliation (closure) | `V − V_0 − Σ steps 1..5` |

- Step 6 is **defined as the residual**, so the bridge sums exactly by construction. Analytically it equals `F(…, cap1) − F(…, cap0 + Δcap_ncreif)`; the engine asserts both agree within `1e-6·|V|`.
- **Fallbacks**: appraisal has NOI and value but no components → steps 1-4 collapse into one "NOI change" step. `NOI_0 ≤ 0`, `NOI_ip ≤ 0`, or `cap0 + Δcap_ncreif ≤ 0` → two-step bridge: "Market appreciation" `V_0·(A − 1)` and closure.
- **Rounding**: `bridge.steps[i].amount` is unrounded. `amount_rounded` = `excel_round(amount, 0)` to whole dollars (halves away from zero, B.1) for steps 1..5, and step 6 rounded = `round(V) − round(V_0) − Σ rounded steps 1..5`, so the displayed column also sums exactly. Engine assertion and workbook check cell: `Σ amount_rounded − (round(V) − round(V_0)) == 0`.

### B.13 Sensitivities

| Table | Definition | Workbook |
|---|---|---|
| `dcf_grid` | `V_dcf` over discount rate × exit cap, 5×5, steps ±25bp and ±50bp, cash flows held | live formulas |
| `cap_grid` | `V_cap` over cap rate (±25/50bp) × NOI (−10%, −5%, 0, +5%, +10%) | live formulas |
| `tornado` | One-at-a-time full engine re-runs, reporting ΔV_dcf and ΔV: market rent ±10%; renewal probability ±0.10; downtime ±3 months; opex growth ±0.01; recovery efficiency ±0.10; `g_ip` = 0; stabilized occupancy ±0.05; TI/LC ±25% | static values (engine re-runs), labeled |
| `index_alt` | `V_idx` under each other basis (`capital_return`, `price_change`, `mvi` when the series has it) and at the next two fallback cuts | static values |

`engine.sensitivity.run(inp, base_result)` calls `value_loan` on `inp.model_copy(update=…)`; no separate code path.

### B.14 Property-type module interface and parameter sets

```python
class PropertyTypeModule(Protocol):            # avm/contracts/modules.py
    key: PropertyType
    kernel: Literal["leased", "unit"]
    quantity_unit: Literal["sf", "unit", "kw"]
    recovery_structure_default: RecoveryStructure
    ncreif_type: str                           # exact NPI strings (C.7)
    ncreif_subtype: str | None
    unit_types: tuple[str, ...]                # allowed unit_type values; first is the default
    required_fields: tuple[str, ...]           # assumption-library fields that must resolve
    base_weights: dict[Approach, float]
    def build_revenue(self, inp: EngineInput, grid: Grid) -> RevenueSchedule: ...
    def in_place_revenue(self, inp: EngineInput) -> InPlaceRevenue: ...
    def type_checks(self, inp: EngineInput, res: EngineResult) -> list[ValidationFlag]: ...
```
`RevenueSchedule` (per period lists of length K): `base_rent, free_rent, turnover_vacancy, other_income_lines{}, ti, lc, occupancy, occ_in_place, occ_rolled, generations[]`. `engine.run.value_loan` looks the module up in `types.registry` and runs B.3-B.13. New types are added by registering a module.

Parameter sets. Common to all: `discount_rate, going_in_cap_rate, exit_cap_rate, selling_cost_pct, general_vacancy_pct, credit_loss_pct, stabilized_occupancy, opex_growth, tax_growth, mgmt_fee_pct, reserve_rate, market_rent[u], market_rent_growth[yr]`. Optional for all types: `mgmt_fee_floor_pct`, a minimum management fee rate set in the admin library by property type (added 2026-11-20); the engine and workbook use `phi = max(fee rate, floor)`, where the fee rate is the statement fee line's % of EGI, else `mgmt_fee_pct`. Not set: no floor. Numbers below are **admin placeholders** for the type-level library row (quality 3); they exist so the engine runs and must be replaced by sourced library values before production use.

| Type (NPI type / subtype) | Kernel, quantity | Unit types | Type-specific parameters | Placeholder defaults | Recovery | Weights dcf/cap/index |
|---|---|---|---|---|---|---|
| office (`Office` / CBD, Suburban, Urban, Medical Office…) | leased, sf | office, retail, storage | common leasing set (`renewal_probability, downtime_months, term, ti, lc, free_rent, in_place_escalation_pct, lease_escalation_pct, vacant_lease_up_months, mtm_term_months`) | p 0.65, d 9, T 84/60, TI 60/20, LC 0.06/0.03, FR 6/3, g_ip 0.025, reserve 0.35/SF, gv 0.10, occ* 0.88 | `base_year` | 0.50 / 0.25 / 0.25 |
| industrial (`Industrial` / Warehouse, Flex, Manufacturing…) | leased, sf | warehouse, flex, office | leasing set; `clear_height_ft`, `office_finish_pct` (information only) | p 0.70, d 6, T 60/60, TI 4/1, LC 0.06/0.03, FR 2/0, g_ip 0.03, reserve 0.15, gv 0.05, occ* 0.95 | `net`, eff default 0.95 | 0.45 / 0.35 / 0.20 |
| retail (`Retail` / Strip, Street) | leased, sf | anchor, junior_anchor, inline, pad | leasing set per unit type; `pct_rent_base` (other income, flat growth); `anchor_renewal_probability` | inline p 0.65, d 9, T 60, TI 25/5, LC 0.06/0.03; anchor p 0.80, d 12, T 120, TI 15/0; reserve 0.25, gv 0.07, occ* 0.93 | `net`, eff default 0.85 | 0.45 / 0.35 / 0.20 |
| mall (`Retail` / `Retail: Mall`) | leased, sf | anchor, inline, food_court, kiosk, outparcel | retail set plus `specialty_leasing_income`, `pct_rent_base`, `sales_psf` and `occupancy_cost_ceiling` (check only: V-EN-12 warns when (rent+recoveries)/sales exceeds the ceiling), `anchor_owned_sf` (excluded from NRA) | inline p 0.60, d 12, T 60, TI 40/10; reserve 0.50; gv 0.10, occ* 0.88; recovery eff default 0.70 | `net` | 0.55 / 0.30 / 0.15 |
| data_center (`Other` / `Other: Data Center`) | leased, kw (sf for powered shell) | wholesale, colo, powered_shell | leasing set on kW; `critical_kw`, `leased_kw`, `power_base`, `eff_power`, `power_markup`, `reserve_per_kw` | p 0.80, d 6, T 84/60, TI $150/kW new, LC 0.04/0.02, g_ip 0.025, reserve $40/kW, occ* 0.92 | `net` + `power_pass_through` | 0.55 / 0.30 / 0.15 |
| multifamily (`Residential` / `Residential: Apartment`) | unit, unit | studio, 1br, 2br, 3br, other | `ltl_burnoff_months, stab_months, concession_pct, turnover_rate, turn_cost_per_unit, other_income_per_unit, eff_util` | burnoff 12, stab 12, conc 0.01, turnover 0.50, turn $1,200, reserve $300/unit, gv 0.05, cl 0.01, occ* 0.94, fee 0.03 | `other_income` | 0.35 / 0.45 / 0.20 |
| self_storage (`Self Storage`) | unit, unit (sf tracked) | cc_small, cc_large, du_small, du_large, parking | `moveout_monthly, ecri_annual, move_in_discount, stab_months, anc_pct` | moveout 0.06, ecri 0.08, move-in discount 0.10, stab 18, anc 0.05, reserve 0.15/SF, occ* 0.90, fee 0.06 | `other_income` | 0.40 / 0.40 / 0.20 |
| seniors (`Seniors Housing` / Assisted Living…) | unit, unit | il, al, mc | `rate_growth, care_pct, fee_per_move_in, turnover_rate, stab_months`, opex `variable_share` | care 0.10, turnover 0.40, stab 24, reserve $400/unit, occ* 0.88, fee 0.05, var share 0.45 | `other_income` | 0.40 / 0.40 / 0.20 |

Quality positioning (idea reused from OpenDCF): library fields hold low/base/high; property `quality_score` 1-5 maps 5 → favorable end, 3 → base, 1 → unfavorable end, linear between; each field has a `direction` (`higher_better` | `lower_better` | `none`).

---

## C. Schemas

Types: `str`, `int`, `float`, `date` (ISO `YYYY-MM-DD`), `bool`, `enum[...]`. `?` = optional. Canonical tabular files are CSV (UTF-8, header row) or xlsx with the same headers; servicer files in any other shape go through a mapping (C.6).

### C.1 Data root

```
avm_data/
  reference/
    assumptions/assumptions.csv            C.8
    assumptions/field_catalog.yaml         C.8a
    ncreif/                                ISOLATED, git-ignored, licence unconfirmed (H). ncreif_series.csv (C.7), LICENSE_STATUS.md
    geo/zip_cbsa.csv, cbsa.csv, cbsa_ncreif.csv   C.8a
    config/avm.yaml                        C.5
  properties/{loan_id}/
    property.yaml                          C.3
    origination/appraisal.pdf              immutable; sha256 recorded in appraisal_extract.json
    origination/appraisal_extract.json     C.4, reviewed
    origination/extract_review.md          reviewer notes, sign-off line
  mappings/{servicer}/{doc_type}/{format_id}.v{n}.yaml       C.6
  mappings/_audit/{run_id}.json                              AI proposal log (E)
  batches/{as_of_label}/                    e.g. 2026Q3
    manifest.yaml                          C.2
    loans.csv                              C.2
    rent_roll/{loan_id}.{csv|xlsx}
    operations/{loan_id}.{csv|xlsx}
    osar/{loan_id}.{xlsx|pdf}
    overrides/{loan_id}.yaml               C.2
    standardized/{loan_id}/{rent_roll,operations}.csv + provenance.jsonl    written by ingest; canonical form
    output/valuations.csv, validation.csv, errors.log, run_manifest.json
    output/bridge/{loan_id}.xlsx, {loan_id}.json
```

### C.2 Batch files

**manifest.yaml**
| Key | Type | Notes |
|---|---|---|
| `as_of_label` | str | folder name |
| `as_of` | date | valuation date for every loan (per-loan override in loans.csv) |
| `frequency` | enum[annual, quarterly] | default annual |
| `hold_years` | int | default 10 |
| `discount_timing` | enum[end, mid] | default end |
| `ncreif_vintage` | str | e.g. `2026Q3`; must exist in ncreif_series.csv |
| `assumptions_as_of` | date? | library rows newer than this are ignored (reproducibility) |
| `paths` | map | optional glob overrides per doc type |
| `ai.enabled` | bool | default false; batch runs never call a provider (E) |
| `created_by`, `created_at` | str, datetime | |

**loans.csv**
| Column | Type | Req | Notes |
|---|---|---|---|
| `loan_id` | str | y | key everywhere; `[A-Za-z0-9_-]+` |
| `property_name` | str | y | |
| `property_type` | enum | y | office, multifamily, self_storage, seniors, industrial, retail, mall, data_center, other |
| `servicer` | str | y | selects mapping folder |
| `as_of` | date | n | overrides manifest |
| `current_balance` | float | n | for LTV output |
| `maturity_date` | date | n | |
| `include` | bool | n | default true |

**rent_roll** (canonical)
| Column | Type | Req | Notes |
|---|---|---|---|
| `suite_id` | str | y | unique per loan |
| `tenant_name` | str | y | `VACANT` (case-insensitive) or empty = vacant |
| `area_sf` | float | y | > 0. Unit types: SF of the unit. Data center: SF (kW in `capacity_kw`) |
| `rent_psf` | float | y* | rent in the unit given by `rent_basis`; * blank allowed when vacant |
| `rent_basis` | enum | y | `psf_year`, `psf_month`, `total_year`, `total_month`, `unit_month`, `kw_month` |
| `lease_start` | date | n | |
| `lease_exp` | date | y* | blank = MTM when occupied |
| `unit_type` | str | n | must be in the module's `unit_types`; default first |
| `unit_count` | int | n | default 1; lets multifamily/storage rolls be given by unit type |
| `occupied_units` | int | n | with `unit_count` |
| `market_rent` | float | n | same basis; servicer-reported asking rent (information, and fallback 3 for market rent) |
| `capacity_kw` | float | n | data center |
| `recovery_type` | enum | n | `net`, `base_year`, `gross`, `none`; information + V-IN-25 consistency check |
| `escalation_pct` | float | n | replaces library `g_ip` for the suite |
| `free_rent_months` | float | n | remaining free rent at as-of (deducted in year 1) |
| `renewal_prob` | float | n | 0..1, overrides library for the suite |

Normalization to engine units: annual contract rent `R = rent × {psf_year: area; psf_month: 12·area; total_year: 1; total_month: 12; unit_month: 12·occupied_units; kw_month: 12·capacity_kw}`.

**operations** (canonical, long format: one row per line item per period)
| Column | Type | Req | Notes |
|---|---|---|---|
| `period_start`, `period_end` | date | y | inclusive; length decides quarterly (3 mo), annual (12 mo), T-12 |
| `period_type` | enum | y | `actual`, `budget`, `normalized` (OSAR), `appraisal` |
| `line_code` | enum | y | canonical chart: `base_rent, expense_reimbursement, percentage_rent, parking, utility_reimbursement, power_reimbursement, other_income, vacancy_loss, credit_loss, concessions, egi, real_estate_taxes, insurance, utilities, power, repairs_maintenance, payroll, management_fee, general_admin, marketing, janitorial, dietary, other_opex, total_opex, noi, ti, lc, capex, reserves, ncf` |
| `line_label` | str | y | label as in the source |
| `section` | enum | y | `revenue`, `opex`, `capital`, `subtotal` |
| `amount` | float | y | signed as printed on the statement (2026-11-21): a credit inside a revenue or expense category is negative and nets against it; NOI can be negative. Deduction lines (`vacancy_loss`, `credit_loss`, `concessions`) are the exception: positive magnitudes that every consumer subtracts, however they were printed. `OperationsRow` takes `abs()` of a deduction amount itself, so an older CSV that prints `vacancy_loss` negative reads correctly |
| `recoverable` | bool | n | opex lines; default from `field_catalog.yaml` by line_code and property type |
| `occupancy_pct` | float | n | physical occupancy for the period (repeat on any row or on a row with `line_code = occupancy`) |

**OSAR**: not a canonical format of its own. An OSAR mapping (C.6) emits `operations` rows with `period_type = normalized` (and `actual` where both columns exist) plus `occupancy_pct`, DSCR and statement dates into `standardized/{loan_id}/osar_meta.json`.

**overrides/{loan_id}.yaml**
```yaml
- field: assumptions.exit_cap_rate        # dotted path into EngineInput (assumptions.*, unit_types.<u>.*, opex.<line>.*, weights.*, capital_items)
  value: 0.0825
  reason: "Broker opinion of value 2026-09, see email ref 4471"     # required, min 10 chars
  expires: 2027-03-31                     # required; expired override = fail V-IN-41
  author: jdoe                            # required
  created: 2026-10-02                     # required
```

### C.3 property.yaml
| Key | Type | Req | Notes |
|---|---|---|---|
| `loan_id` | str | y | |
| `property_name`, `address`, `city`, `state`, `zip` | str | y | |
| `cbsa_code` | str(5) | n | filled from ZIP by `geo` if blank |
| `property_type`, `subtype` | enum, str | y, n | subtype uses NPI subtype strings |
| `quality_score` | float 1-5 | y | default 3 with V-IN-05 warn if absent |
| `nra_sf` | float | y | |
| `unit_count` | int | n | unit types |
| `critical_kw` | float | n | data center |
| `year_built`, `year_renovated` | int | n | |
| `fiscal_year_end_month` | int 1-12 | n | default 12 |
| `recovery_structure` | enum | n | `net`, `base_year`, `gross`, `none`; default from type module |
| `capital_items` | list[{date, amount, description}] | n | |
| `origination.loan_amount`, `origination.date` | float, date | n | |

### C.4 appraisal_extract.json
Every leaf is a `Sourced` value (C.11) with `page`. Top-level keys:
`status` (enum[draft, reviewed]), `reviewed_by`, `reviewed_at`, `appraisal_sha256`, `effective_date`, `appraiser`, `value_as_is`, `value_as_stabilized?`, `cap_rate`, `discount_rate?`, `exit_cap_rate?`, `noi` (+ `noi_basis`: enum[year1_dcf, stabilized, in_place]), `egi?`, `base_rent?`, `recoveries?`, `other_income?`, `vacancy_pct`, `total_opex?`, `recoverable_opex?`, `occupancy`, `market_rent` (list by unit type), `market_rent_growth?`, `renewal_probability?`, `downtime_months?`, `ti_new?`, `lc_new?`, `nra_sf`, `published_dcf?` {`years`: [...], `noi`: [...], `cash_flow`: [...], `reversion`, `value`}.

### C.5 config/avm.yaml
`hold_years`, `frequency`, `discount_timing`, `terminal_noi_basis`, `cap_noi_net_of_reserves`, `range_step_bp`, `min_range`, `index: {basis, min_prop_count, sigma_base, sigma_per_year, sigma_cap, max_lag_quarters}`, `weights: {<type>: {dcf, cap, index}}`, `confidence_deductions: [{flag_code, approach, deduction}]`, `validation: {<rule_code>: {severity?, threshold?}}` (threshold overrides for D), `rounding`.

### C.6 Mapping YAML (`mappings/{servicer}/{doc_type}/{format_id}.v{n}.yaml`)
```yaml
mapping_id: acme_servicing.rent_roll.std2024      # servicer.doc_type.format_id
version: 2                                        # immutable once approved; changes create v{n+1}
doc_type: rent_roll                               # rent_roll | operations | osar
status: approved                                  # proposed | approved | retired
fingerprint:                                      # how a file is recognised
  sheet_name_regex: "^Rent ?Roll"
  header_row_strategy: first_row_matching         # or fixed
  header_row: null
  required_headers: ["Unit", "Tenant", "Sq Ft", "Annual Rent", "Lease To"]
  header_hash: "sha256:…"                         # of normalised header tuple
columns:                                          # canonical field <- source
  suite_id:    {source: "Unit"}
  tenant_name: {source: "Tenant"}
  area_sf:     {source: "Sq Ft", transform: number}
  rent_psf:    {source: "Annual Rent", transform: number}
  rent_basis:  {const: total_year}
  lease_start: {source: "Lease From", transform: date, date_format: "%m/%d/%Y"}
  lease_exp:   {source: "Lease To",   transform: date, date_format: "%m/%d/%Y"}
row_filters:                                      # rows to drop
  - {column: "Unit", regex: "^(Total|Subtotal|Grand)"}
vacant_markers: ["VACANT", "Vacant Unit", ""]
line_map:                                         # operations/osar only: source label regex -> line_code, section, recoverable
  - {label_regex: "^Real Estate Tax", line_code: real_estate_taxes, section: opex, recoverable: true}
layout:                                           # operations/osar only
  orientation: lines_in_rows                      # periods in columns
  label_column: "A"
  period_header_row: 6
  period_parse: {regex: "(\\d{1,2})/(\\d{1,2})/(\\d{4})", meaning: period_end}
transforms_allowed: [number, date, percent, strip, upper, const, scale]     # closed list; no expressions
provenance:
  proposed_by: ai | human
  ai_run_id: "2026-10-02T14-11-09Z_7f3a"          # null if human
  approved_by: jdoe
  approved_at: 2026-10-02
  sample_file_sha256: "…"
  validation_report: "passed 14/14 rules on sample"
```

### C.7 NCREIF reference (`reference/ncreif/ncreif_series.csv`)
Field names and strings follow the transitioned NPI (official NPI from 2026Q1; `NPI_Plus = 1`; full-name property types; Classic single-letter codes are retired). Loader must not hard-code Classic codes.

| Column | Type | Notes |
|---|---|---|
| `vintage` | str | release, e.g. `2026Q3` |
| `yyyyq` | int | e.g. 20263 |
| `property_type` | str | exact NPI strings: `Residential`, `Industrial`, `Office`, `Retail`, `Hotel`, `Self Storage` (space, no hyphen), `Seniors Housing`, `Other` |
| `property_subtype` | str? | e.g. `Retail: Mall`, `Other: Data Center`, `Office: Central Business District`; blank = type level |
| `geo_level` | enum | `national`, `region`, `division`, `cbsa` |
| `geo_code` | str | `US`; Region `E/M/S/W`; Division `EN/ME/NE/SE/SW/WM/WN/WP`; `CBSAorDiv` code |
| `cbsa_vintage` | enum | `2010`, `2020` (NPI is moving to 2020-Census CBSAs; several division codes change) |
| `income_return` | float | `SUM(NOI)/SUM(Denom)` |
| `capital_return` | float | `(SUM(MV)−SUM(MVLag1)−SUM(CapEx)+SUM(PSales))/SUM(Denom)` |
| `price_change` | float | `(SUM(MV)−SUM(MVLag1)+SUM(PSales))/SUM(Denom)` |
| `mvi` | float? | NCREIF MVI `(SUM(MV)−SUM(MVLag1)+SUM(PSales))/SUM(MVLag1)`, `MVIFLAG = 1`; type-level rows pulled by type, not summed from subtypes; blank when not exported |
| `total_return` | float | check: income + capital |
| `cap_rate` | float | value-weighted appraisal cap: `SUM(NOI)/(SUM(MV)+SUM(PSales))·4` |
| `prop_count` | int | masked cuts (< 3 properties / 3 managers) are absent rows |

Module mapping: office → `Office`; multifamily → `Residential` / `Residential: Apartment`; self_storage → `Self Storage`; seniors → `Seniors Housing`; industrial → `Industrial`; retail → `Retail`; mall → `Retail` / `Retail: Mall`; data_center → `Other` / `Other: Data Center`.

### C.7c NCREIF value benchmark (`reference/ncreif/value_benchmark/`, VALUE_BENCHMARK_PLAN 2.5)

`{vintage}.csv` (one row per NCREIF cell: basis, type, subtype, geography level and code, age band, quarter, count, sums,
mean and sd of value per SF or unit, and their logs) and `{vintage}.meta.json` (sha256, quarters, build facts). Immutable;
built only by `scripts/build_ncreif_value_benchmark.py`; batches read it and never fetch. Tracked in the private repository
(user, 2026-11-25). Only the CBSA cells are read by the benchmark (user, 2026-11-25); the other levels may stay in the file.

### C.7a Rent growth index (`reference/rent_index/`, MARKET_RENT_PLAN 3.4)
Quarterly market rent growth by property type x CBSA, uploaded in our own template (parsed by code). One decimal per
quarter for that quarter alone: 0.008 is 0.8% that quarter; not annualised, not index levels.

| Column | Type | Notes |
|---|---|---|
| `property_type` | enum | the model's property types (`office`, `multifamily`, ...) |
| `cbsa_code` | str | 5 digits, leading zeros kept; stored as `geo_code` with `geo_level = cbsa` |
| `cbsa_name` | str? | informational; a mismatch with `cbsa.csv` is a warning |
| `quarter` | date | an Excel date; any date in the quarter is normalised to `yyyyq` (quarter-end recommended) |
| `rent_growth` | float | decimal growth for that quarter alone; refused above 0.25 in size |

Stored as `{vintage}.csv` (canonical rows, `source` per row) with `{vintage}.meta.json` and the uploaded file. The
vintage label is the quarter the file was published for. Latest vintage = the greatest label; a pin
(`Manifest.rent_index_vintage`, P3) names another. The series used is the uploaded series for the property type and CBSA only: no NCREIF or other proxy, no division, region or national fallback. If the uploaded series does not cover the window, there is no factor and the appraisal market rent is not used (V-IN-51). When the series ends before the date-of-value quarter, the whole window is extension from the date of value at the library's year-1 rate (2026-11-25 review; it was treated as a gap). A date of value after the analysis start is never grown: the figure is used unadjusted (factor 1.0) with a V-IN-51 warning. The factor is MARKET_RENT_PLAN 3.5, stored as `round(G, 6)`.

### C.7b Indexed appraisal market rent toggle (MARKET_RENT_PLAN 3.7, P3)

Default off in `Config` (`market_rent.from_appraisal: false`, `avm.yaml`). A batch overrides it with `Manifest.market_rent_from_appraisal` (nullable, the folder batch's radio, `folder_batches.market_rent_from_appraisal`, migration 14); a single run overrides it for that run only (the Value a Loan radio, `POST /api/runs/single`). Neither is in the engine `Settings` or in `_vintages`, so flipping the toggle changes the input hash of loans whose market rent changes, and of loans that gain or lose a V-IN-51 message (the messages are input flags, which the hash covers; the carried-input check names them). The rent index vintage is pinned by `Manifest.rent_index_vintage` (optional, a quarter label such as `2026Q4`, refused otherwise; latest otherwise). It is resolved once per batch in `_prepare` (`BatchEnv.rent_index`), every loan and worker reads that one, and `RunManifest.rent_index` records it. A pinned vintage that is not on file, or a file that cannot be read, is a V-IN-51 on each unit type, never a raise. The `market_rent:` parameters (`max_appraisal_age_years` 10, `warn_appraisal_age_years` 5, `min_obs`, `max_extension_quarters` 2, `factor_band` 0.60 to 2.00, `embed_series` false) are in the config hash only when changed.

### C.8 Assumption library (`reference/assumptions/assumptions.csv`, long format)
| Column | Type | Req | Notes |
|---|---|---|---|
| `property_type` | enum | n | blank = all types (house default) |
| `subtype` | str | n | |
| `cbsa_code` | str(5) | n | blank = not market-specific |
| `state` | str(2) | n | used when no CBSA row |
| `unit_type` | str | n | blank = all unit types |
| `quality` | int 1-5 | n | row specific to a quality score; overrides positioning |
| `field` | str | y | must exist in `field_catalog.yaml` |
| `year_index` | int | n | for schedules (`market_rent_growth` year 1..n) |
| `low`, `base`, `high` | float | base y | low/high ≈ 10th/90th percentile across properties in the market |
| `unit` | enum | y | `rate`, `usd_psf_year`, `usd_unit_month`, `usd_kw_month`, `usd_psf`, `months`, `share`, `usd_unit`, `usd_kw` |
| `source` | str | y | |
| `as_of` | date | y | V-IN-34 warn when older than 12 months |
| `source_quality` | int 1-5 | y | 5 = transaction/appraisal evidence, 1 = admin placeholder |
| `notes` | str | n | |

**Resolution**, field by field, most specific wins: type+CBSA+unit_type+quality → type+CBSA+unit_type → type+CBSA → type+state → type → house. Then quality positioning (B.14). Each resolved value is a `Sourced` with `locator = assumptions.csv row n` and `resolution_level`.
**Market rent** precedence: override → library type+CBSA+unit_type row (commercial types, 2026-11-24/25: geography first -- the sector's row for the CBSA, even with a blank unit type or subtype, beats the sector's state or national row; within one geography a unit-type row, then a subtype row, beats a blank one; never a house-wide row. E.g. strip retail in Sacramento with no strip row there uses retail for Sacramento) → appraisal market rent × `G(market_rent_growth)` since `d0` (V-IN-35 warn) → rent-roll `market_rent` column average → area-weighted in-place rent of leases started in the last 24 months (V-IN-36 warn) → all in-place rent (warn, dcf confidence −0.20).
The step taken is one `MarketRentSource` label (`avm/contracts/enums.py`): `override`, `library`, `appraisal_grown` / `appraisal` (V-IN-35), `rent_roll_market`, `recent_in_place` / `all_in_place` / `in_place` (V-IN-36; `in_place` is ingest's unit-mix and rent-roll fallback, recency not distinguished).

**Unit kernels (2026-11-25, plan P1, corrected the same day; user decision the same day: self storage and seniors take the same order as multifamily, reversing plan Q3).** Every unit kernel (multifamily, self storage, seniors): the rent roll's market rent first (per unit type, unit-weighted over the rows that carry a usable figure; a zero or a figure outside the `usd_unit_month` bounds is not used and raises V-IN-49), then the appraisal grown by the rent index (toggle on, P3), then the library unit-type row, then in-place. **No override or other edit layer applies to unit-kernel market rent** (user, 2026-11-25): an override of `unit_types.<u>.market_rent` does not change it, on self storage and seniors as on multifamily (V-IN-54). An override with no library row carries unit `value` and is read as monthly per unit (`usd_unit_month`, 2026-11-25 review; it was divided by 12 before); with a library row it takes that row's unit, so it is read as annual. A unit-kernel market-rent override is shown on the valuation page as not used, and V-IN-37 is not run on it. Implemented in `build_unit_mix` (`avm/ingest/rent_roll.py`), built from the library before overrides. This is the only place the unit-kernel order is written: `library.market_rent` has no unit-kernel branch (2026-11-25 review removed the duplicate). The unit mix row carries `market_source` and `market_note` (every unit kernel, 2026-11-25). Appraisal market rent grown by the rent index (P3-P4, `avm/ingest/market_rent.py`, toggle on only): the MLA read's market rent by MetIQ's space type (leased kernels) or identical label key (`residential`, unit kernels), else the reviewed extract's market rent. Grown from the date of value to the analysis start by `growth_factor` (type x CBSA, quarterly, C.7a); `market_rent = base x factor`, the factor rounded to six places once and the product not rounded. Multifamily: roll, then this, then the library, then in-place. Self storage and seniors: the same order as multifamily (roll, this, library, in-place), user decision 2026-11-25. Leased: override, this, library, the appraisal gap fill (V-IN-35), in-place x 1.05 (V-IN-36). The source is `appraisal_indexed` and the basis (`Assumptions.market_rent_basis`) is written only where it is used. V-IN-51 to V-IN-53 warn (D.1). Appraisals with no MLA file fall back with a warning and are never re-read. V-IN-50 warns when the roll's figure is outside 0.70 to 1.50 times in-place.
**Market-rent units** (2026-11-21): unit kernels (multifamily, self storage, seniors) are expressed and bounded in USD per unit per **month** (`usd_unit_month`); leased kernels in USD per SF per **year** (`usd_psf_year`; data center may use `usd_kw_month`). A monthly row resolves ×12 to `usd_unit_year` / `usd_kw_year` (the engine value is always annual per quantity), but its hard bounds stay monthly: the resolver and V-IN-37 both compare the monthly figure with `field_catalog.yaml` `bounds_by_unit` (`usd_unit_month` [0, 25000], `usd_psf_year` [0, 2500], `usd_kw_month` [0, 1000]).

### C.8a Geography and field catalog (`reference/geo/`, `reference/assumptions/field_catalog.yaml`)

| File | Columns (type) |
|---|---|
| `zip_cbsa.csv` | `zip` (str5), `cbsa_code` (str5), `land_share` (float; ZIP spanning CBSAs takes the largest share), `state` (str2), `census_vintage` (int, 2020) |
| `cbsa.csv` | `cbsa_code` (str5), `title` (str), `type` (enum[metro, micro]), `principal_state` (str2), `census_vintage` (int) |
| `cbsa_ncreif.csv` | `cbsa_code` (str5), `cbsa_vintage` (enum[2010, 2020]), `ncreif_cbsa_or_div` (str), `ncreif_division` (enum[EN, ME, NE, SE, SW, WM, WN, WP]), `ncreif_region` (enum[E, M, S, W]), `state` (str2) |

`field_catalog.yaml`, one entry per assumption field:
```yaml
exit_cap_rate:
  unit: rate                      # enum as assumptions.csv `unit`
  direction: lower_better         # higher_better | lower_better | none (quality positioning)
  applies_to: [all]               # property types
  per_unit_type: false
  schedule: false                 # true -> rows carry year_index
  required: true
  bounds: [0.02, 0.20]            # hard sanity range; outside = V-IN-37 fail instead of warn
                                  # optional bounds_by_unit: {usd_unit_month: [lo, hi], ...} wins for a value in that unit;
                                  # bounds stays the envelope over every unit (market_rent, C.8 market-rent units)
opex_recoverable_defaults:        # separate top-level block: line_code -> {property_type: bool}
  real_estate_taxes: {office: true, industrial: true, retail: true, mall: true, data_center: true, multifamily: false}
```

Sanity-band fields (2026-11-21; never engine inputs, `required: false`, `direction: none`; only `low`/`high` are read). Shipped rows are admin placeholders (`source_quality` 1) per property type until sourced ranges replace them:

| Field | Unit | Applies to | Observed value it bounds | Rule |
|---|---|---|---|---|
| `opex_psf` | `usd_psf_year` | office, industrial, retail, mall, data center, other | annual base-period opex excluding `% of EGI` lines (management fee) ÷ NRA SF | V-IN-23 |
| `opex_per_unit` | `usd_unit` (annual) | multifamily, self storage, seniors | same total ÷ `unit_count` (skipped when no unit count) | V-IN-23 |
| `value_psf` | `usd_psf` | office, industrial, retail, mall, data center, other | reconciled value ÷ NRA SF | V-EN-13 |
| `value_per_unit` | `usd_unit` | multifamily, self storage, seniors | reconciled value ÷ `unit_count` | V-EN-13 |

### C.8b OSAR metadata and PDF extracts

- xlsx OSARs go through a mapping (C.6) and need no per-loan review.
- **PDF OSARs** are extracted like appraisals: `batches/{label}/standardized/{loan_id}/osar_extract.json` with `status` (enum[draft, reviewed]), `reviewed_by`, `reviewed_at`, `osar_sha256`, and `lines[]` of `{line_code, period_start, period_end, period_type, amount: Sourced}`. Unreviewed → the OSAR is ignored (V-IN-28 warn; fail V-IN-01 if it was the only operations source).
- `osar_meta.json` (both routes): `statement_date` (date), `period_start`, `period_end` (date), `occupancy_pct` (float), `dscr_noi` (float?), `dscr_ncf` (float?), `servicer` (str), `normalized_available` (bool), `source_file`, `file_sha256`, `mapping_id?`, `mapping_version?`.

### C.9 EngineInput (contract; `avm/contracts/inputs.py`)
```
EngineInput
  loan_id: str; as_of: date; analysis_start: date; property: PropertyFacts
  settings: Settings(frequency, hold_years, discount_timing, terminal_noi_basis, cap_noi_net_of_reserves, range_step_bp, min_range)
  cohorts: tuple[Cohort]            # leased kernel: unit_type, bucket, area, annual_rent, months_to_expiry, renewal_prob, escalation_pct?, free_rent_remaining
  unit_mix: tuple[UnitTypeRow]      # unit kernel: unit_type, units, occupied, in_place_monthly, market_monthly, sf_per_unit
  assumptions: Assumptions          # every scalar in B.14 as Sourced[float]; per-unit-type sub-table; growth schedules
  opex_lines: tuple[OpexLine]       # code, label, base_amount, recoverable, growth_key, variable_share, pct_of_egi
  other_income_lines: tuple[IncomeLine]
  base_period: BasePeriod(start, end, occupancy, noi, source)
  recovery: RecoveryCalibration(structure, efficiency, eff_market, source, reimb_hist, rec_opex_hist, occ_hist, eff_util?, eff_power?, power_markup?)
  capital_items: tuple[CapitalItem]
  origination: Origination | None   # value, date, noi, noi_basis, cap_rate, occupancy, revenue components
  ncreif: IndexSeries | None        # quarters[], capital_return[], price_change[], income_return[], mvi[]?, cap_rate[], cut description, prop_count[]
  weights: dict[Approach, float]; confidence: dict[Approach, float]
  loan: LoanFacts | None            # current_balance, maturity_date
  input_flags: tuple[ValidationFlag]
  input_hash: str
```

### C.10 Outputs

**bridge/{loan_id}.json** = `EngineResult` + echo of `EngineInput`:
```
meta: {loan_id, as_of, engine_version, input_hash, config_hash, run_at, status}
inputs: EngineInput (a field of EngineResult, so reporting needs only the result) (with provenance on every Sourced value)
schedule: {periods: [{t, start, end, year}], lines: {<line_id>: [float × K]}}
   line_ids: potential_rent, turnover_vacancy, base_rent, free_rent, recoveries, power_reimbursement, other_income.<code>,
             general_vacancy, credit_loss, egi, opex.<code>, management_fee, total_opex, recoverable_opex, noi,
             ti, lc, reserves, capital_items, cash_flow, occupancy, occ_in_place, occ_rolled, discount_factor, pv
rollover: [{cohort_id, unit_type, bucket, generation, area, start_month, expiry_month, start_rent, renewal_prob, ti, lc, downtime_months}]
dcf: {discount_rate, exit_cap, selling_cost, noi_terminal, tv_gross, tv_net, pv_terminal, pv_cash_flows, value, terminal_share, implied_going_in_cap}
in_place: {rev_components{}, noi_in_place, noi_t12, cap_rate, cap_source, cap_deduct, value}
indexing: {v0, d0, cut, basis, quarters[], a_q[], income_q[], w0, w1, A, I, value_market, value}
reconciliation: {approaches: [{approach, value, base_weight, confidence, weight}], value, value_rounded, dispersion}
bridge: {mode: full|noi_collapsed|two_step, steps: [{n, label, amount, amount_rounded, cumulative}], v0, v1, check}
sensitivities: {dcf_grid, cap_grid, tornado[], index_alt[]}
flags: [ValidationFlag]
```

**output/valuations.csv** (one row per loan; column order as listed; blank when not produced)

| Columns | Type |
|---|---|
| `loan_id, property_name, property_type, cbsa_code, status, recovery_source, ncreif_cut, input_hash, engine_version, workbook_path` | str |
| `as_of, origination_date` | date |
| `value_reconciled, value_cap, value_dcf, value_indexed, origination_value, noi_in_place, noi_t12, noi_year1, current_balance, value_psf` | float (USD, unrounded except `value_reconciled`, which is the rounded figure; `value_reconciled_unrounded` follows it) |
| `weight_cap, weight_dcf, weight_index, change_pct, cap_rate_in_place, discount_rate, exit_cap_rate, implied_going_in_cap, terminal_share, occupancy, recovery_efficiency, ncreif_appreciation, ltv` | float (fraction) |
| `n_fail, n_warn, ai_extracted_inputs, overrides_applied` | int |
| `recovery_structure` (str); `recoveries_t12, recoveries_year1, recoveries_appraisal, recoveries_hold_avg, recoveries_final_year` (float, USD/yr); `recoveries_vs_t12, recoveries_vs_appraisal` (float, fraction, per occupied share) | recovery tie-out, added 2026-11-23 (V-EN-18) |

Order in file: `loan_id, property_name, property_type, cbsa_code, as_of, status, value_reconciled, value_reconciled_unrounded, value_cap, value_dcf, value_indexed, weight_cap, weight_dcf, weight_index, origination_value, origination_date, change_pct, noi_in_place, noi_t12, noi_year1, cap_rate_in_place, discount_rate, exit_cap_rate, implied_going_in_cap, terminal_share, occupancy, recovery_efficiency, recovery_source, ncreif_cut, ncreif_appreciation, current_balance, ltv, value_psf, n_fail, n_warn, ai_extracted_inputs, overrides_applied, input_hash, engine_version, workbook_path, recovery_structure, recoveries_t12, recoveries_year1, recoveries_vs_t12, recoveries_appraisal, recoveries_vs_appraisal, recoveries_hold_avg, recoveries_final_year`.

**output/validation.csv**: `loan_id` (str), `rule_code` (str), `severity` (enum[fail, warn, info]), `message` (str), `field` (str?), `observed` (float?), `threshold` (float?), `source_file` (str?), `locator` (str?).
**output/errors.log**: one JSON object per line: `{ts, loan_id, stage, exception, message, traceback}`.
**output/run_manifest.json**: batch label, start/end, code version, config hash, reference vintages, per-loan status and input_hash, counts by status.
Loan `status`: `OK`, `OK_WITH_WARNINGS`, `NEEDS_MAPPING`, `FAILED_INPUT`, `FAILED_ENGINE`.

Nine optional `benchmark_*` columns are appended to `valuations.csv` (VALUE_BENCHMARK_PLAN 5.2): value, low, high, ratio,
percentile, position, cut, level, vintage. Blank without a benchmark.

### C.11 Provenance record
```
Sourced[T]: {value: T, unit: str, prov: Provenance}
Provenance:
  source_type: enum[rent_roll, operations, osar, appraisal, library, ncreif, override, property_yaml, default, derived]
  source_file: str?            path relative to avm_data
  file_sha256: str?
  locator: str?                "Sheet1!D14" | "page 47" | "row 12" | "assumptions.csv row 318"
  raw_text: str?               the cell/page text before normalization
  extracted_by: enum[deterministic, ai, manual]
  ai_extracted: bool
  mapping_id: str?; mapping_version: int?
  ai_run_id: str?
  reviewed_by: str?; reviewed_at: date?
  as_of: date?
  source_quality: int?         1-5
  resolution_level: str?       library/NCREIF fallback level used
  derived_from: list[str]?     field paths, for derived values
  note: str?
```
`standardized/{loan_id}/provenance.jsonl` holds one record per canonical cell: `{table, row_key, column, …Provenance}`.

---

## D. Validation rules

Severity: **fail** = the value is not used; loan stops (`FAILED_INPUT` / `FAILED_ENGINE`) or, where stated, only one approach is dropped. **warn** = run continues, flag is written and may reduce approach confidence (B.11). **info** = recorded only. Thresholds are defaults, overridable in `config/avm.yaml: validation`.

### D.1 Input rules (before the engine)

| Code | Sev | Rule and threshold |
|---|---|---|
| V-IN-01 | fail | Required file missing: rent roll, or operations and OSAR both absent |
| V-IN-02 | fail | Required canonical column missing or unmapped after standardization |
| V-IN-03 | fail | File is not in the canonical layout (status `NEEDS_MAPPING`): put it in `collateral/{loan}/` and run `avm prepare-loan` so MetIQ reads it |
| V-IN-04 | fail | `property.yaml` missing or `property_type` not registered |
| V-IN-05 | warn | `quality_score` absent (3 assumed) or `cbsa_code` could not be resolved from ZIP |
| V-IN-06 | fail | Duplicate `suite_id` |
| V-IN-07 | fail | `area_sf ≤ 0`, non-numeric rent, unparseable date, `rent_basis` not in enum |
| V-IN-08 | fail / warn | Rent-roll total area vs `nra_sf`: difference > 10% fail, > 2% warn |
| V-IN-09 | warn | `lease_start > lease_exp` (row treated as MTM), or `lease_start > as_of` (signed-not-commenced: v1 treats the suite as occupied from `analysis_start`) |
| V-IN-10 | warn | Rent outlier: suite rent per SF outside [0.25×, 4×] the unit-type median; > 20% of area flagged → fail |
| V-IN-11 | warn | Occupied suite with zero or blank rent (never a stop: a tenant's rent for several suites or floors is often on one suite; 2026-11-23). V-IN-10 measures such a tenant's rent over all its suites |
| V-IN-12 | warn | Expired lease with tenant in place, or blank expiry: treated as MTM. A blank expiry beside a printed start says the roll may print a term instead of an end date (prepare derives the expiry from a term MetIQ read: `RR-EXP-FROM-TERM`, 2026-11-24) |
| V-IN-13 | warn | Rent roll date older than 6 months before `as_of` (> 12 months: fail) |
| V-IN-14 | info | In-place escalation from library default (no escalation data) |
| V-IN-15 | warn | Single tenant > 50% of occupied area and expiring inside the hold |
| V-IN-20 | fail | Operations arithmetic: `|Σ revenue lines − egi| / egi > 1%`, same for `total_opex`, and `|egi − total_opex − noi| / |noi| > 1%` (0.1%-1%: warn) |
| V-IN-21 | fail | Operations periods overlap or a quarter is missing inside the trailing-12 window (falls back to the latest full annual period; fail only if none) |
| V-IN-22 | warn | Base period from appraisal or older than 18 months |
| V-IN-23 | warn | Opex per SF (or per unit) outside the library low-high band × [0.5, 1.5]: annual opex excluding `% of EGI` lines ÷ NRA SF against `opex_psf` (leased kernels), ÷ `unit_count` against `opex_per_unit` (unit kernels; skipped without a unit count) (C.8a) |
| V-IN-24 | warn | Recovery efficiency from appraisal, admin default or the total-expense ratio (source `total_expense_ratio`); or calibrated value outside [0.30, 1.05] for `net`, outside [0, 0.60] for `base_year` (clamped at 1.10); or a negative ratio floored at 0; or `base_year` with efficiency 0 (pass-through share `b = 0`); or a `net`/`base_year` recoverable pool of 0; or a source tier skipped (reason given); or a stated `net`/`base_year` turned `gross` by a history without recoveries; or an appraisal gross-up not applied on the total-expense ratio tier |
| V-IN-25 | warn | Rent-roll `recovery_type` mix disagrees with `recovery_structure` for > 30% of area |
| V-IN-26 | warn | Statement occupancy vs rent-roll occupancy differ by > 5 points |
| V-IN-28 | warn | PDF OSAR extract not reviewed: OSAR ignored |
| V-IN-27 | warn | NOI margin outside type band (office 0.40-0.75, multifamily 0.40-0.70, storage 0.50-0.75, seniors 0.20-0.45, industrial 0.60-0.95, retail/mall 0.50-0.85, data center 0.40-0.75) |
| V-IN-30 | fail (index only) | NCREIF series missing for any quarter between `q0` and the last published quarter at every fallback level |
| V-IN-31 | warn | NCREIF last published quarter lags `as_of` by > 2 quarters |
| V-IN-32 | warn | NCREIF cut resolved at national level, `prop_count < 20` at the level used, or a more specific cut skipped as incomplete (some but not all quarters) |
| V-IN-33 | fail | Required assumption field does not resolve at any library level |
| V-IN-34 | warn | Library value `as_of` older than 12 months, or `source_quality = 1` (placeholder) on cap, discount or market rent |
| V-IN-35 | warn | Market rent from grown appraisal value |
| V-IN-36 | warn | Market rent from in-place rents (`MarketRentSource` `recent_in_place`, `all_in_place` or `in_place`, C.8) |
| V-IN-37 | warn / fail | Any override or resolved value outside the library low-high range (warn); outside the catalog hard bounds (fail). Compared in the catalog's unit: a unit-kernel market rent per unit per month, a leased one per SF per year (C.8) |
| V-IN-40 | fail | Override missing `reason`, `expires`, `author` or `created`, or unknown `field` path |
| V-IN-41 | fail | Override expired at `as_of` |
| V-IN-42 | warn | Recovery calibration (`avm.calibration.recovery`, `REC-STOP-DRIFT`): the effective base-year stop drifted during the history (stops reset as leases rolled); latest level used (added at I1, docs/CONTRACT_CHANGES.md) |
| V-IN-43 | warn | Recovery calibration (`REC-CAP-PROBABLE`, `REC-CAP-OR-DRIFT`): recoveries grew slower than expenses in high-growth years (probable cap), or a level shift cannot be told apart from a stop reset (added at I1) |
| V-IN-45 | warn | Operating statement repaired at ingest (B.4): `total_opex`-only statement used as one lump-sum line; management fee split out of a single lump-sum line with no fee line (`mgmt_fee_pct` × statement EGI); statement occupancy 0 treated as missing (rent-roll occupancy used) |
| V-IN-46 | warn | Library values dated after `as_of` were used: look-ahead in a backdated valuation; `assumptions_as_of` excludes them (added 2026-11-20) |
| V-IN-48 | warn | Printed rent or recovery schedule (rent roll): applied to a suite (rent steps; recovery charges stepping after as-of), extended its lease past the printed expiry, did not tie to the roll's current rent or recoveries (roll used), covers only some of a tenant's suites, or is ambiguous (the suite keeps the default rent and escalation, recoveries computed; batches run unattended) (added 2026-11-23) |
| V-IN-49 | warn | Multifamily: a market rent printed on the rent roll for a unit type is zero or outside the catalog's monthly bounds, so it is not used; the library row (or the next source) applies. One warning per unit type, counting the units not used and naming the source used instead (added 2026-11-25, plan P1; one per type since the 2026-11-25 review) |
| V-IN-50 | warn | Multifamily: the rent-roll market rent used for a unit type is outside 0.70 to 1.50 times its in-place rent (threshold = upper edge; `threshold_low` in `validation` config = lower edge, default 0.70). The figure is still used (added 2026-11-25, plan P1; lower edge configurable 2026-11-25 review) |
| V-IN-54 | warn | Unit kernel (multifamily, self storage, seniors): a market-rent override of a unit type (`unit_types.<u>.market_rent`) was ignored, because unit-kernel market rent comes from the rent roll, the indexed appraisal or the library (no override layer; extended to storage and seniors 2026-11-25). The value still ignores it; V-IN-37 is not run on it (added 2026-11-25 review; V-IN-51 to V-IN-53 are reserved for the P3 appraisal rules) |
| V-IN-51 | warn | Appraisal market rent (toggle on): the appraisal average for the suite's space type, else the property-wide average, is used because no profile matched (2026-11-26: "appraisal average used", no longer "ambiguous, not used"); or the appraisal figure is not used and the next source applies: no MLA read on file, no MLA column or matching label, an unreviewed extract, an appraisal older than `market_rent.max_appraisal_age_years`, no index series for the property type and CBSA, or a pinned vintage not on file or unreadable. A date of value after the analysis start is used unadjusted (factor 1.0). Each message names its unit type and source document (added 2026-11-25, plan P3; reworded 2026-11-26) |
| V-IN-52 | warn | The rent growth series used for an indexed appraisal market rent ends before the analysis start, and the rest is extended at the library's year-1 market rent growth (more than `max_extension_quarters` names the limit). A series ending before the date-of-value quarter extends the whole window from the date of value (2026-11-25 review). The figure is still used (added 2026-11-25, plan P3) |
| V-IN-53 | warn | Indexed appraisal market rent: the cumulative growth factor is outside `factor_band` (0.60 to 2.00), or the appraisal's date of value is more than `warn_appraisal_age_years` (5) before the as-of date. The figure is still used (added 2026-11-25, plan P3) |
| V-IN-55 | warn | Appraisal MLA v2 (leasing toggles on): a suite is not matched to an appraisal profile; the appraisal average for its space type is used, or the library when the appraisal has none (added 2026-11-26, MLA v2) |
| V-IN-56 | warn | Appraisal MLA v2: suites matched to a profile by inference (not by printed suite or tenant), or one profile spanning several suites (added 2026-11-26) |
| V-IN-57 | warn | Appraisal MLA v2: leasing terms recorded but not modelled (vacant TI and LC, free rent, option renewals, stepped terms, per-profile overage breakpoints) and at-expiry outcomes the engine does not model (option, reabsorb, none) (added 2026-11-26) |
| V-IN-58 | warn | Appraisal MLA v2: value by profile (`by_suite`) and by appraisal average differ by more than `mla.mla_mode_crosscheck_warn_pct` (5%); the other mode is always run as a cross-check (added 2026-11-26) |
| V-IN-59 | warn | Appraisal MLA: a suite's matched profile has no usable market rent (text left out, or none printed); the space type's appraisal average is used (added 2026-11-27) |
| V-IN-60 | fail | Hotel: a required input is missing: the hotel section of the loan package, a hotel period with the statement base period's dates, keys, room-night occupancy or sold room nights, ADR (or room revenue with sold room nights), room revenue, or the statement's rooms revenue line (`base_rent`). The loan is not valued; nothing is made up (added 2026-11-27, hotel review) |
| V-IN-61 | fail | Hotel: inputs disagree: property square feet equal to the keys (a room count is not a square footage), property unit count against keys, occupancy outside 0 to 1, printed occupancy against rooms sold / rooms available (0.5 point), printed ADR against room revenue / rooms sold (1%), rooms available against keys x days (1%). Warn tier: rent roll rows on file for a hotel are not used (added 2026-11-27) |
| V-IN-62 | fail | Hotel: room revenue does not reconcile within 2%: keys x days of the period x occupancy x ADR against the hotel section's room revenue, and the section's room revenue against the statement's `base_rent` (added 2026-11-27) |
| V-IN-63 | warn | Hotel fees need review (serious flag, NEEDS_REVIEW): no management fee line, a fee split from a lump sum or outside 0.5% to 10% of revenue (library rate used), the fee line equal to management + franchise + incentive fees, or a franchise or incentive fee with no `franchise_fee` / `incentive_fee` line of its own (added 2026-11-27) |
| V-IN-64 | warn | Hotel FF&E reserve needs review (serious flag): the hotel section gives no reserve for the base period, so the library reserve rate per key is used; or the NOI the direct cap capitalises is an OSAR's (not restated before the reserve at import). The reserve is deducted once, below NOI (added 2026-11-27) |
| V-IN-65 | warn | Hotel valued on assumptions that are not a hotel's (serious flag): discount, cap, exit cap, growth, reserve or stabilized occupancy resolved from a house-wide library row; without a hotel stabilized occupancy the path is held at the historical room-night occupancy (added 2026-11-27) |
| V-APP-05 | warn (index + bridge) | The appraisal states no valuation date and none was supplied at prepare (the as-of date stands in): index approach and bridge dropped (added 2026-11-20) |
| V-APP-01 | fail (index + bridge) | `appraisal_extract.json` absent or `status != reviewed`, or `appraisal_sha256` does not match the PDF |
| V-AI-01 | fail | Any value with `ai_extracted = true` whose mapping is not `approved` or whose extract is not `reviewed` |
| V-AI-02 | fail (blocks the AI call) | An AI extraction is requested for an appraisal or OSAR PDF whose `sha256` already has a `reviewed` extract in the store. Re-extraction needs `avm extract-appraisal --force --reason ...` and only when the PDF sha changed; the old extract is archived, not overwritten |

### D.2 Engine rules (on the result)

| Code | Sev | Rule and threshold |
|---|---|---|
| V-EN-01 | fail | Any NaN/inf, negative area, occupancy outside [0, 1], discount factor outside (0, 1] |
| V-EN-02 | fail | Schedule identities per period, `abs ≤ 0.01`: EGI (B.3), NOI = EGI − Opex, CF (B.6) |
| V-EN-03 | fail | Bridge check ≠ 0 (rounded) or `|Σ amount − (V − V_0)| > 1e-6·|V|` |
| V-EN-04 | fail | Reconciliation weights do not sum to 1 (`1e-9`), or `V` outside [min V_k, max V_k] |
| V-EN-05 | fail | `exit_cap ≤ 0`, `r ≤ 0`, `cap_ip ≤ 0`; warn if `r − exit_cap < 0.005` or `exit_cap < going_in_cap − 0.0025` |
| V-EN-06 | warn | `|NOI_ip − NOI_t12| / |NOI_t12| > 10%` |
| V-EN-07 | warn | `terminal_share > 0.75`; or terminal-year occupancy differs from stabilized by > 5 points |
| V-EN-08 | warn | Approach dispersion > 25% |
| V-EN-09 | warn | Only one approach contributed |
| V-EN-10 | warn | `implied_going_in_cap` outside library going-in low-high ± 100bp |
| V-EN-11 | warn | Year-1 NOI vs `NOI_t12` change outside [−15%, +20%] |
| V-EN-12 | warn | Type checks: mall occupancy cost above ceiling; data center `leased_kw > critical_kw`; seniors margin; storage in-place rate above street by > 25% |
| V-EN-13 | warn | `|V / V_0 − 1| > 50%` or value per SF/unit outside library sanity band (`value_psf` ÷ NRA SF, leased kernels; `value_per_unit` ÷ `unit_count`, unit kernels; C.8a) |
| V-EN-14 | warn | Any year NOI ≤ 0 inside the hold |
| ~~V-EN-15~~ | removed | Was: property adjustment clamped. Removed with the property NOI adjustment (B.10); code not reused |
| V-EN-16 | warn | Approach value ≤ 0 (DCF, or cap after `CapDeduct`): approach dropped, weight 0 (B.8, B.11) |
| V-EN-17 | warn | Index basis fallback: configured basis (mvi) not in the NCREIF series; capital_return used |
| V-EN-18 | warn | Recovery tie-out (added 2026-11-23): year-1 recoveries per occupied share differ from the trailing 12 months or the appraisal's year 1 by > 15% (the appraisal taken as stated); reimbursement income outside the recoveries line (utility reimbursement as other income: info; power reimbursement off a data center, not modelled: warn). Recorded in `valuations.csv` `recoveries_*` and the Valuations Excel `Recoveries` sheet |
| V-EN-19 | warn | Tenant-by-tenant recoveries (added 2026-11-23): calibration factor outside [0.80, 1.25], or a tenant's model year-1 recoveries more than 25% off the recovery charges the rent roll bills (`avm/engine/tenant_recoveries.py`; workbook `TenantRecoveries` tab) |
| V-EN-20 | warn | Hold extended one year (added 2026-11-24): the year after the set hold had NOI more than `hold_extension_noi_drop` (config, default 30%) below the final hold year, so the hold runs one more year and the sale is priced on the year after that (`avm/engine/run.py` `hold_extension`) |
| V-EN-21 | warn | NCREIF value benchmark (stage `benchmark`, added 2026-11-25): the DCF value is below the P10 or above the P90 of its NCREIF cell (per SF or per unit, metro, age band, quarter). Written to `validation.csv`, the workbook and the page only, never to `result.flags`: status, `n_warn`, confidence, review gate and value do not change (`docs/VALUE_BENCHMARK_PLAN.md` 4.2) |
| V-EN-22 | info | NCREIF value benchmark (stage `benchmark`, added 2026-11-25): no benchmark (no vintage, unsupported type, missing unit count, or no usable cell in the loan's CBSA: `no NCREIF data for CBSA <code>`), or a fallback age band or subtype within the CBSA, or a quarter lag above the limit was used. CBSA only, no geographic fallback (user, 2026-11-25). Same outputs and no effect on the valuation as V-EN-21 |
| V-EN-23 | warn | Index approach not computed (added 2026-11-25): the index builder raised `ValueError` for this origination and date; the approach is skipped (weight 0) and the message is kept (`EngineResult.index_error`). Was a silent drop; the engine keeps the fallback (a batch never blocks) |
| V-EN-24 | warn | Terminal NOI depressed (added 2026-11-29): the capitalized NOI is not positive (the reversion is negative after selling cost), or the hold was extended (V-EN-20) and the capitalized year is still more than `hold_extension_noi_drop` below the set hold's last year (staggered rollover in years hold + 1 and hold + 2). The hold extends once at most; the value is not floored (user, 2026-11-29) |

---

## E. AI standardization layer

**Scope**: column mapping, unit/basis normalization hints, line-item classification to `line_code`, appraisal and OSAR-PDF field location. Nothing else. The provider never returns a valuation assumption and its output is never read by the engine; it produces (a) a **proposed mapping YAML** or (b) a **draft extract**, both of which are inert until a human approves them.

### E.1 Position in the flow
(2026-11-21, user: "all files go to MetIQ"; the header-alias table, servicer mappings and `avm map` commands are gone.)
```
file in canonical layout (C.2 headers)  -> built-in identity mapping -> deterministic parse -> validation -> use
any other file                          -> V-IN-03 NEEDS_MAPPING; batch continues
offline:  collateral/{loan}/ + avm prepare-loan <loan_id>   MetIQ reads every document (one read per file sha; V-AI-02)
          avm import-package <batch> <package.json>        document data prepared elsewhere (avm.loan_package.v1)
          avm extract-appraisal <loan_id> [--force --reason "..."]
          avm extract-approve <loan_id> --approver jdoe  -> status=reviewed
```
`avm run-batch` has no code path that calls a provider (`test_batch_makes_no_provider_calls`).

### E.2 Interface (`avm/ai/provider.py`)
```python
class StandardizationProvider(Protocol):
    name: str
    model_version: str
    def extract_document(self, req: ExtractionRequest) -> ExtractionProposal: ...

ExtractionRequest:  doc_type (appraisal | osar_pdf), target_schema (C.4 fields with types), pages[{page_no, text, tables}]
ExtractionProposal: fields{name: {value, unit, page, quote, confidence}}, not_found[]
```
Backends in `avm/ai/backends/`: `null` (default; raises `ProviderDisabled`), `file_replay` (returns recorded responses; used by tests and for air-gapped review), `http` (generic JSON-over-HTTPS adapter configured by `AVM_AI_ENDPOINT`/`AVM_AI_MODEL`), and `anthropic` (first vendor backend, 2026-11-19; uses the Anthropic Python SDK; model id from `ai.model` in config, no hard-coded default). The backend is chosen in `config/avm.yaml: ai.backend` (`anthropic` for development, `null` for batch runs); nothing outside `avm/ai/backends/` imports a vendor SDK or opens a socket. The `anthropic` and `http` modules are the only ones allowed network access. Model identifiers and request shape must come from current Anthropic documentation (use the claude-api skill), not memory. The `anthropic` backend must return the same structured-JSON contract as every other backend. Tests never call the live API: they use `file_replay` and fake documents, with a recorded-request check of the exact bytes sent. Live runs against real files are a later, user-initiated step.

**Nothing is masked** (2026-11-20, user: "We do not need to mask anything"; replaces the earlier redaction defaults and `ai/redaction.py`, now deleted): tenant and resident names, property names, addresses, loan ids, emails and numbers reach MetIQ exactly as printed, on every path (prepare-step reads, `avm extract-appraisal`; PDF and JSON payloads). `ai.redact_numbers` is accepted and ignored. It is kept because the shipped config sets it and it is part of `config_hash`. The unused `redaction_terms` request field and the `RedactingProvider` alias were removed on 2026-11-21; request bytes were unchanged. Appraisal extraction sends page text; with `ai.allow_document_text: false` (default) the http backend refuses and only on-prem/replay backends run.

### E.3 Prompt contract (`avm/ai/prompts.py`, `schemas.py`)
- One versioned template per task (`mapping.v1`, `extract_appraisal.v1`, `extract_osar.v1`), stored in the repo and hashed.
- **Version bumps cost money** (2026-11-21). A template version is part of the store key of the reads built on it: the rent-roll, floor-plan and unit-mix keys, and the workbook statement key. A bump therefore re-reads every stored read under that key, so a version is bumped only for a real change in what is asked. For this reason `extract_rent_roll`, `extract_floor_plan` and `extract_unit_mix` stay on v5, which still carry the harmless sentence about masking tokens. Live versions: `mapping.v2`, `extract_appraisal.v7` (and `.v6` for the tie-out read), `extract_osar.v4`, `extract_statement.v7`, `extract_rent_roll.v5`, `extract_floor_plan.v5`, `extract_unit_mix.v5`. `extract_statement.v6` keeps printed signs (deductions are still deducted). `.v7` adds the workbook rules: one page per tab, given as `Sheet: <tab name>` (`(hidden)` for a hidden tab) and then `R{n}: cell | cell | ...` rows with empty cells kept. Tabs can hold several periods or statements, a period is never taken from two tabs, budget tabs are never actuals, and a `properties` list names each property covered.
- Request carries the JSON Schema of the expected response. **Response must be a single JSON object valid against that schema**; anything else (prose, markdown fences, extra keys, unknown `transform`, canonical field not in schema, `source` not among the supplied headers, `page` not among supplied pages) is rejected by `schemas.validate_proposal` with no repair attempt beyond one retry.
- `transform` is a closed enum (C.6). The model cannot emit expressions or code.
- Extraction fields must include `page` and a verbatim `quote` (≤ 200 chars); `ingest.appraisal` verifies the quote occurs on that page of the PDF text and that the number parses from the quote. Failures drop the field to `not_found`.

### E.4 Hard validation before approval can be offered
Retired 2026-11-21 with column-mapping proposals (every file goes to MetIQ; its reads are checked by the prepare step's tie-outs).

### E.5 Storage and audit
- `mappings/_audit/{run_id}.json`: `run_id, timestamp, task, provider, model_version, prompt_template_id, prompt_sha256, request_sha256 (of the exact bytes sent), response_raw, proposal, validation_report, file_sha256, approver?, approved_at?, resulting_mapping_id?/version?`. The request body, exactly as sent (nothing masked), is stored when `ai.store_requests: true` (default true). Audits written before 2026-11-20 also carry `redaction_summary` (token counts of the then-masked request); it is kept when such a file is read back, and new records have no such field.
- Approved mappings are immutable files; a change is a new version. `retired` mappings stay on disk.
- Every value parsed through an AI-proposed mapping or extract carries `ai_extracted = true`, `ai_run_id`, `reviewed_by`. `valuations.csv.ai_extracted_inputs` counts them per loan.

---

## F. Excel workbook per loan

Written by XlsxWriter. Every formula cell is written **with its cached value from the `EngineResult`**, so the file shows numbers when opened without recalculation and stays live in Excel. Formula vocabulary is restricted to functions that behave identically in Excel and LibreOffice: `SUM, SUMPRODUCT, MAX, MIN, IF, INT, ROUND, ABS, INDEX, MATCH, AND, OR, POWER` and arithmetic. No dynamic arrays, `LET`, `LAMBDA`, `XLOOKUP`, volatile functions, macros or external links. Iterative calculation is not required (no circular references by design, B.5).

Cell style convention: blue font = input value; black = formula; grey italic = static engine output (not live); orange fill = override applied; red fill = failed check.

| Tab | Contents | Live formulas vs values |
|---|---|---|
| `Summary` | Property facts, as-of, three approach values, weights, reconciled value, origination value and change, LTV, key ratios, flag counts, going-concern note for seniors | All formulas referencing other tabs |
| `Inputs` | Property facts, settings (frequency, hold, timing), base-period statement lines, recovery calibration inputs, origination facts. Columns: label, value, unit, source_type, source file, locator, AI flag, reviewed by | Values (blue). Provenance columns are text |
| `Assumptions` | Resolved library values per unit type with low/base/high, quality position, resolution level, source, as-of; growth schedules by year; overrides with reason and expiry | Values. Positioned value = formula from low/base/high and quality score |
| `RentRoll` | Standardized suite rows, annualized rent, months to expiry, bucket, unit type | Values; annual rent, months-to-expiry and bucket are formulas |
| `Rollover` | One row per cohort generation: area, `x`, `s`, start rent, blended downtime/term/TI/LC; then a period block per row with months in place, months down, rent, free rent, TI, LC | Blended values, `s_g`, `x_g`, `S_g` and all period cells are formulas (`overlap` written as `MAX(0, MIN(b, t*m) − MAX(a, (t−1)*m))`). The number of generation rows is fixed by the engine |
| `Opex` | Lines × periods with growth index, variable share, recoverable flag; recoverable pool; management fee | Formulas |
| `Recoveries` | Calibration (`eff` formula from history), structure, stops, occupancy split in-place vs rolled, recoveries by period; power pass-through block for data centers; RUBS block for unit types | Formulas |
| `CashFlow` | Period columns 1..K: potential rent → turnover vacancy → base rent → free rent → recoveries → other income → general vacancy → credit loss → EGI → opex lines → NOI → TI, LC, reserves, capital → cash flow; occupancy row. Unit-type kernels show GPR, loss to lease, vacancy, concessions in place of the rollover rows | Formulas referencing `Rollover`, `Opex`, `Recoveries`, `Assumptions` |
| `DCF` | Period, cash flow, discount factor, PV; terminal NOI, exit cap, gross/net reversion, PV of reversion; value; terminal share; implied going-in cap | Formulas |
| `InPlaceCap` | In-place revenue build, NOI in place, T-12 cross-check, cap rate and its source, capital deduction, value | Formulas |
| `Indexing` | Quarter rows: `a_q` (basis used), income return, price change, cap rate, weight (`w0`, 1, `w1`), growth factors; products `A`, `I`; indexed value `V_0 · A`; basis and cut used, property count | Series are values; factors, products and value are formulas |
| `Reconciliation` | Approach table: value, base weight, confidence, final weight; reconciled value, dispersion, rounded value | Formulas; confidence deductions listed as values with flag codes |
| `Bridge` | State 0 / state 1 table, six steps with amount, rounded amount, cumulative; check cell | Formulas; step 6 = residual; `Bridge_Check` must equal 0 |
| `Sensitivity` | DCF grid and cap grid (live); tornado and index alternatives (static, grey) | As stated |
| `Checks` | One row per check: schedule identities, bridge check, weights sum, workbook-vs-engine difference for each headline value (formula value minus the engine value stored as a constant), validation flags list | Formulas for identities; flags are values |
| `Provenance` | Flat dump of `provenance.jsonl` for values used: field, value, file, locator, sha, extracted-by, mapping id/version, AI run, reviewer | Values |

**Named ranges (contract between WP7 and tests)**: `Val_Cap`, `Val_DCF`, `Val_Index`, `Val_Reconciled`, `Val_Low`, `Val_High`, `NOI_InPlace`, `NOI_Terminal`, `Rate_Discount`, `Rate_ExitCap`, `Rate_CapInPlace`, `Idx_A`, `Bridge_Check`, `Bridge_Steps` (6×1), `CF_NOI` (1×K), `CF_CashFlow` (1×K), `Checks_AllPass`. Cell positions are otherwise free; `reporting/layout.py` is the single place that assigns them.

**Recalculation test** (`reporting/recalc.py`). Checked on this machine 2026-11-19: a plain `soffice --headless --convert-to xlsx` does **not** recalculate an XlsxWriter file; it returns the cached values unchanged (a formula `=A1+1` with a wrong cached 999 came back as 999). A test built on that would pass without evaluating anything. Required procedure:
1. `workbook.write(result, path, cached_values=False)` writes the test copy with every formula's cached value set to a sentinel (`-999999`), so no engine number is present in a formula cell.
2. `recalc.recalculate(path)` runs `soffice --headless -env:UserInstallation=file://<tmp profile> --convert-to xlsx --outdir <tmp>` with a generated profile whose `user/registrymodifications.xcu` sets `/org.openoffice.Office.Calc/Formula/Load` `OOXMLRecalcMode = 0` (always recalculate). Verified: with this setting the same file returns 6.
3. openpyxl (`data_only=True`) reads the named ranges; the test first asserts no formula cell still equals the sentinel, then each named range equals the JSON within $1 (values) / 1e-6 (rates), `Bridge_Check == 0`, `Checks_AllPass == TRUE`.

Tests are marked `recalc` and skip with a visible reason when `soffice` is absent; CI must have it. `workbook.write` reads only the `EngineResult`, which embeds the `EngineInput` under `result.inputs` (C.10).

---

## G. Build plan: work packages

Nine packages plus a short serial scaffold (WP0). Each package owns its directories exclusively, including its own `tests/<dir>/`. No package edits another's files; contract changes go through WP0's owner as a reviewed change to `avm/contracts/`.

```
Wave 0 (serial):      WP0
Wave 1 (concurrent):  WP1  WP2  WP3  WP4  WP5  WP6  WP7a (layout)  WP8a (fixture transcription)
Integration I1 (serial, WP1 owner): remove stubs, wire real WP2 modules and WP3 functions into engine.run,
                      produce engine goldens tests/engine/golden/{office_001,multifamily_001,storage_001,seniors_001,datacenter_002,mall_001}_expected.json
Wave 2 (concurrent):  WP7b (recalc parity vs engine goldens)   WP8b (needs I1)   WP9 (needs all; its recalc test needs WP7b)
```
`sample_result.json` from WP0 is schema-valid but is not engine output, so workbook formulas cannot reproduce it; it supports WP7a only.

| WP | Concurrent with | Depends on |
|---|---|---|
| WP0 Foundation | none (first) | - |
| WP1 Engine: leased kernel, cash flow, DCF, cap, sensitivities | 2,3,4,5,6,7,8a | WP0 |
| WP2 Engine: property-type modules and unit kernel | 1,3,4,5,6,7,8a | WP0 |
| WP3 Engine: indexing, reconciliation, bridge | 1,2,4,5,6,7,8a | WP0 |
| WP4 Reference data | 1,2,3,5,6,7,8a | WP0 |
| WP5 Ingest, mapping store, validation | 1,2,3,4,6,7,8a | WP0 (uses WP4 and WP6 through contracts only) |
| WP6 AI standardization layer | 1,2,3,4,5,7,8a | WP0 |
| WP7 Reporting (xlsx, JSON, CSV) | 7a: 1,2,3,4,5,6,8a; 7b: 8b, 9 | 7a: WP0 (sample result). 7b: I1 (engine goldens) |
| WP8 Parity harness | 8a with wave 1; 8b with 7b | WP0; 8b: I1 (WP1 + WP2 + WP3 integrated) |
| WP9 CLI and batch runner | WP8b | all |

### WP0 Foundation (serial, small)
- **Goal**: freeze the contracts so wave 1 can run in parallel.
- **Owns**: `pyproject.toml`, `.gitignore` (ignores `avm_data/reference/ncreif/*`, `avm_data/batches/*/output/`, confidential inputs), `avm/__init__.py`, `avm/contracts/**`, `avm/engine/__init__.py`, `avm/engine/grid.py`, `avm/engine/growth.py`, `tests/conftest.py`, `tests/test_import_boundaries.py`, `tests/contracts/**`, `tests/golden/**`.
- **Delivers**: all models in C.9-C.11 and `PropertyTypeModule`/`RevenueSchedule` (B.14); `Grid`, `overlap`, `per`, `G`; golden loan `tests/golden/office_001/` = canonical rent roll, operations, property.yaml, reviewed appraisal extract, mini library and NCREIF series (synthetic), the assembled `engine_input.json`, and `sample_result.json` (schema-valid `EngineResult` with internally consistent numbers built by a throwaway script; **not** an engine truth). Second golden input sets, inputs only: `multifamily_001`, `storage_001`, `seniors_001`, `datacenter_002`, `mall_001`.
- **Acceptance**: `tests/contracts/test_models.py::test_engine_input_roundtrip_json` (model → JSON → model equal; hash stable), `::test_models_are_frozen`, `::test_sample_result_validates`, `tests/contracts/test_grid.py::test_overlap_cases` (inside, straddling, outside, zero-length), `::test_growth_index_steps_on_year_boundaries` (annual and quarterly), `tests/test_import_boundaries.py::test_engine_imports_only_contracts_and_stdlib`, `::test_reporting_does_not_import_engine`.

### WP1 Engine: leased kernel, cash flow, DCF, in-place cap, sensitivities
- **Goal**: `engine.run.value_loan(EngineInput) -> EngineResult` for leased types, with B.2-B.8 and B.13.
- **Owns**: `avm/engine/{rollover,revenue_leased,opex,recoveries,capital,cashflow,dcf,direct_cap,sensitivity,run}.py`, `tests/engine/**`.
- **Contracts**: consumes `PropertyTypeModule` via `engine.types.registry.get(key)` (WP2; until merged, tests inject a stub module that calls `revenue_leased.build`); calls `indexing.index_value`, `reconcile.reconcile`, `bridge.build` (WP3) through signatures fixed in `contracts/modules.py`; stubs until merged. Once the engine runs, WP1 writes the engine-verified expected result to `tests/engine/golden/office_001_expected.json` (its own directory; WP0's `sample_result.json` is left untouched), after the single-lease hand-calculation test below passes.
- **Acceptance** (`tests/engine/`):
  - `test_rollover.py::test_generations_chain` (s_g, x_g, S_g for a 5-year lease, p = 0.65, d = 9), `::test_blended_downtime_and_term`, `::test_vacant_split_stabilized_vs_structural`, `::test_mtm_and_expired_treated_as_mtm`, `::test_beyond_horizon_never_rolls`.
  - `test_revenue_leased.py::test_single_lease_hand_calc` (one 10,000 SF lease expiring month 30: every period's rent, downtime, free rent, TI, LC equal a hand-computed table to 1e-9), `::test_occupancy_is_area_time_weighted`, `::test_in_place_escalation_default_and_override`.
  - `test_recoveries.py::test_net_constant_efficiency`, `::test_market_efficiency_on_rolled_space`, `::test_base_year_stop_resets_on_rollover` (rolled space recovers 0 in its base year, grows after), `::test_gross_zero`, `::test_fee_not_in_recoverable_pool`.
  - `test_opex.py::test_growth_keys`, `::test_variable_share_scales_with_occupancy`, `::test_mgmt_fee_pct_of_egi`.
  - `test_cashflow.py::test_egi_identity`, `::test_general_vacancy_offset_by_turnover` (GV never negative), `::test_quarterly_sums_to_annual_linear_lines` (quarterly `base_rent` of generation 0, `turnover_vacancy`, fixed opex lines, `reserves`, `ti`, `lc` aggregated to years equal the annual run within 1e-9; lines that pass through `steps()` or `max()` (new-lease rent, general vacancy, EGI, NOI) are only required to agree within 1% and are not asserted equal).
  - `test_dcf.py::test_end_vs_mid_period`, `::test_forward_vs_final_year_terminal`, `::test_selling_costs`, `::test_irr_at_value_equals_discount_rate`, `::test_flat_perpetuity_closed_form` (constant CF, exit cap = r, no costs → value = CF/r).
  - `test_direct_cap.py::test_noi_in_place_build`, `::test_cap_fallback_origination_plus_ncreif_delta`, `::test_nonpositive_noi_drops_approach`.
  - `test_sensitivity.py::test_grid_center_equals_base`, `::test_grid_monotone_in_rate_and_cap`, `::test_tornado_reruns_engine`.
  - `test_run.py::test_office_golden_end_to_end` (matches `tests/engine/golden/office_001_expected.json`), `::test_deterministic_bytes` (two runs, identical JSON), `::test_no_io` (run under a monkeypatched `open`/`socket` that raises).

### WP2 Engine: property-type modules and unit kernel
- **Goal**: registry plus the eight modules of B.14; unit-occupancy kernel B.9; data center power handling B.5.
- **Owns**: `avm/engine/types/**`, `tests/types/**`.
- **Contracts**: each module returns a `RevenueSchedule` of length K honoring line names in C.10; leased modules delegate to `revenue_leased.build(inp, grid, unit_types)` (WP1 signature fixed in WP0: tests use a recorded fake until WP1 merges). Module declares `required_fields`, `base_weights`, `ncreif_type/subtype` with the exact strings in C.7.
- **Acceptance** (`tests/types/`): `test_registry.py::test_all_eight_types_registered`, `::test_ncreif_strings_exact` (`'Self Storage'`, `'Other: Data Center'`, `'Retail: Mall'`…), `::test_base_weights_sum_to_one`; `test_multifamily.py::test_loss_to_lease_burns_off`, `::test_occupancy_path_to_stabilized`, `::test_rubs_in_other_income_not_recoveries`; `test_storage.py::test_in_place_rate_converges_to_street`, `::test_ecri_and_churn_hand_calc`, `::test_ancillary_pct`; `test_seniors.py::test_care_levels_and_variable_expense_flag`, `::test_community_fees`; `test_data_center.py::test_kw_rent_basis`, `::test_power_pass_through_scales_with_leased_kw`, `::test_power_excluded_from_recoverable_pool`; `test_mall.py::test_anchor_owned_excluded_from_nra`, `::test_occupancy_cost_flag`; `test_retail.py::test_anchor_vs_inline_parameters`; `test_office.py::test_default_structure_base_year`; `test_industrial.py::test_default_structure_net`.

### WP3 Engine: indexing, reconciliation, bridge
- **Goal**: B.10-B.12 as pure functions.
- **Owns**: `avm/engine/{indexing,reconcile,bridge}.py`, `tests/index/**`.
- **Contracts**: `index_value(orig: Origination, series: IndexSeries, as_of, cfg) -> IndexResult`; `reconcile(values: dict[Approach, ApproachValue], weights, confidence, cfg) -> ReconResult`; `bridge.build(orig, in_place: InPlaceResult, v: float, dcap_ncreif: float) -> BridgeResult`.
- **Acceptance** (`tests/index/`): `test_indexing.py::test_partial_quarter_weights` (d0 mid-quarter, as-of mid-quarter), `::test_same_quarter`, `::test_value_moves_on_appreciation_only` (changing income returns leaves `V_idx` unchanged), `::test_no_noi_growth_or_property_adjustment`, `::test_stops_at_last_published_quarter`, `::test_price_change_basis`; `test_reconcile.py::test_weights_renormalize_with_confidence`, `::test_dropped_approach`, `::test_range_min_width`, `::test_single_approach`; `test_bridge.py::test_sums_exactly_unrounded` (property-based over 500 seeded random states: `Σ == V − V_0` within 1e-6·|V|), `::test_sums_exactly_rounded` (integer equality), `::test_residual_equals_analytic_cap_step`, `::test_collapsed_mode_without_components`, `::test_two_step_mode_on_negative_noi`, `::test_step_order_fixed`.

### WP4 Reference data
- **Goal**: load and resolve the assumption library, NCREIF series, geography, config.
- **Owns**: `avm/reference/**`, `tests/reference/**`, `avm_data/reference/{assumptions,geo,config}/**` (templates and placeholder rows with `source_quality = 1`), `avm_data/reference/ncreif/README.md` and `LICENSE_STATUS.md` only (no data committed).
- **Contracts**: `library.resolve(property: PropertyFacts, module, as_of) -> Assumptions` (every value `Sourced` with `resolution_level`); `ncreif.series_for(module, cbsa_code, q0, q1, vintage, cfg) -> IndexSeries`; `geo.cbsa_for_zip(zip) -> str | None`; `config.load(path) -> Config`. `scripts/build_ncreif_series.py` (owned here) turns a user-supplied NCREIF export into `ncreif_series.csv` using the formulas in C.7; it is run by a licensed user, never in tests or batch.
- **Acceptance** (`tests/reference/`): `test_library.py::test_fallback_chain_order`, `::test_quality_positioning_and_direction` (5 → favorable end, 4 → halfway, `lower_better` fields), `::test_quality_specific_row_overrides_positioning`, `::test_schedule_fields_by_year`, `::test_missing_required_field_raises_v_in_33`, `::test_market_rent_precedence`, `::test_stale_and_placeholder_flags`; `test_ncreif.py::test_fallback_levels_and_prop_count`, `::test_exact_property_type_strings`, `::test_cbsa_vintage_crosswalk` (2010 → 2020 division codes), `::test_missing_quarter_fails_v_in_30`, `::test_total_equals_income_plus_capital`; `test_geo.py::test_zip_to_cbsa`, `::test_unknown_zip`; `test_config.py::test_defaults_and_threshold_overrides`.

### WP5 Ingest, mapping store, validation
- **Goal**: files → canonical tables with provenance → `EngineInput`; rule registry D.
- **Owns**: `avm/ingest/**`, `avm/validation/**`, `tests/ingest/**`, `avm_data/mappings/_examples/**`.
- **Contracts**: `ingest.standardize(file, doc_type, servicer, store) -> StandardizedTable | NeedsMapping`; `ingest.assemble.build_engine_input(loan_row, tables, property_yaml, extract, assumptions, series, overrides, cfg) -> (EngineInput, list[ValidationFlag])`; `validation.runner.run_input(...)`, `run_engine(result)`; mapping YAML exactly as C.6; uses `ai.provider` types only for the proposal file format, never calls a provider.
- **Acceptance** (`tests/ingest/`): `test_aliases.py::test_header_alias_match_and_ambiguity`; `test_mapping_store.py::test_fingerprint_selects_approved_latest_version`, `::test_proposed_mapping_not_used`, `::test_versions_immutable`; `test_rent_roll.py::test_rent_basis_normalization` (all six bases → same annual rent), `::test_vacant_markers`, `::test_cohort_bucketing_and_mean_months_to_expiry`, `::test_provenance_cell_locator`; `test_operations.py::test_t12_from_quarters`, `::test_fiscal_year_labels`, `::test_base_period_precedence`, `::test_recoverable_defaults_by_line_code`; `test_osar.py::test_xlsx_layout_via_mapping`, `::test_normalized_vs_actual_columns`; `test_appraisal.py::test_unreviewed_extract_blocks_index` (V-APP-01), `::test_sha_mismatch`; `test_overrides.py::test_requires_reason_and_expires`, `::test_expired_fails`, `::test_override_recorded_in_provenance`; `test_recovery_calibration.py::test_formula_and_clamp`, `::test_source_order`, `::test_occupancy_denominator_is_physical`; `test_rules.py::test_each_rule_has_fixture` (parametrized over every code in D: one triggering and one clean case), `::test_threshold_override_from_config`; `test_assemble.py::test_golden_office_engine_input_matches` (equals `tests/golden/office_001/engine_input.json`).

### WP6 AI standardization layer
- **Goal**: E in full, runnable with no network.
- **Owns**: `avm/ai/**`, `tests/ai/**`.
- **Contracts**: Protocols in E.2; proposal output is a C.6 mapping with `status: proposed`, or a C.4 extract with `status: draft`; audit record E.5.
- **Acceptance** (`tests/ai/`): `test_provider.py::test_null_backend_raises_disabled`, `::test_file_replay_roundtrip`; `test_schemas.py::test_rejects_non_json_and_extra_keys`, `::test_rejects_unknown_transform`, `::test_rejects_source_not_in_headers`, `::test_rejects_field_not_in_canonical_schema`; `test_no_masking.py::test_names_reach_the_backend_as_printed` (asserts on the bytes passed to the backend: nothing is masked), `::test_document_text_blocked_by_default_for_http`; `test_extraction.py::test_quote_must_exist_on_page`, `::test_number_must_parse_from_quote`; `test_audit.py::test_audit_record_fields` (model version, template id, prompt hash, proposal, approver), `::test_only_backends_import_network` (AST scan: `socket`, `http`, `urllib`, `requests`, `httpx` appear only under `avm/ai/backends/`).

### WP7 Reporting
- **Goal**: workbook (F), per-loan JSON, `valuations.csv`, `validation.csv` from an `EngineResult`.
- **Owns**: `avm/reporting/**`, `tests/reporting/**`.
- **Contracts**: `workbook.write(result: EngineResult, path)`; `json_out.write(result, path)`; `portfolio_csv.append(result, path)`; named ranges in F; formula vocabulary restriction; never imports `avm.engine`. `workbook.write(result, path, cached_values=True)`.
- **WP7a (wave 1)** builds layout, formulas and writers against `tests/golden/office_001/sample_result.json`; acceptance = everything below except `test_recalc.py`. **WP7b (wave 2)** runs against the engine goldens from I1 and must pass `test_recalc.py` for all six golden loans, fixing formulas until workbook and engine agree.
- **Acceptance** (`tests/reporting/`): `test_workbook.py::test_all_tabs_present_in_order`, `::test_named_ranges_exist`, `::test_formula_cells_have_cached_values`, `::test_only_allowed_functions` (regex scan of every formula), `::test_no_external_links_or_macros`, `::test_static_cells_are_marked`; `test_recalc.py::test_soffice_actually_recalculates` (canary: a poisoned `=A1+1` returns the computed value, proving the profile setting took effect), `::test_no_sentinel_left_after_recalc`, `::test_recalculated_values_match_json[golden]` (marker `recalc`; sentinel-cached copy; named ranges vs JSON within $1 / 1e-6), `::test_bridge_check_zero_after_recalc`, `::test_changing_exit_cap_moves_value` (edit `Rate_ExitCap` with openpyxl, recalc, `Val_DCF` equals `engine`-independent closed-form recomputation from the JSON schedule); `test_json_out.py::test_json_schema_and_roundtrip`; `test_portfolio_csv.py::test_columns_exact_order` (C.10), `::test_failed_loan_row_has_status_and_blanks`; `test_unit_type_layout.py::test_multifamily_cashflow_rows`.

### WP8 Parity harness
- **Goal**: measure the lite engine against published appraisals and report the error as a metric.
- **Owns**: `tests/parity/**` (fixtures, adapters, tests), `avm/parity/**` (`report.py`, `adapters.py`; tiny package, imports `engine` and `contracts`), `docs/PARITY.md` (results table, regenerated).
- **Fixtures** (`tests/parity/fixtures/{id}.yaml`): **transcribed from the primary filings** (URLs and accession numbers recorded per fixture), not copied from OpenDCF test modules. The OpenDCF clone is used only as a pointer to which filings exist and, optionally, to record its engine's value as a static `opendcf_reference_value` obtained by running OpenDCF's own tests out-of-process. Fixture schema: `id, source_url, accession, property_type, valuation_date, analysis_start, tier, published: {value, discount_rate, discount_rate_decimals, exit_cap?, selling_cost?, reversion_net?, hold_years, timing (end|mid|monthly), terminal_basis, annual: {noi[], cash_flow[], base_rent[]?, recoveries[]?, ti[]?, lc[]?}}, rent_roll[]? (C.2 canonical columns), opex_year1{}, market{} (appraisal's leasing assumptions per unit type), opendcf_reference_value?`.
- **Tier A (8a → 8b), DCF kernel replay**: Cascade Apartments and Sands Point Apartments (fiscal year ending April, 11 years printed for a 10-year hold, forward-year NOI), The Sterling, 4211 Cedar Springs mixed use (2011; 13 annual cash flows and a printed terminal sale → `reversion_net`), the three office value prints (printed net resale → `reversion_net`), Addison Circle and Collins Crossing (annual cash flows with a **monthly-discounted** value matrix → `timing: monthly`). Published annual cash flows and forward NOI or net resale go straight into `dcf.value`. Each fixture's conventions are transcribed from the filing when the fixture is written (WP8a), and any convention the kernel lacks is raised as a contract change before 8b. **Pass band**: the published value must lie within the values computed at the two ends of the printed rate's rounding interval (e.g. 11.00% → [10.995%, 11.005%]) for both discount and exit cap, widened by $1 per year of cash flow for whole-dollar rounding. The two `monthly` fixtures do not disclose their monthly schedule, so even spreading is an approximation: their band is ±0.5% and they are reported separately.
- **Tier B (8b), lite vs lease-level truth**: 301 E. Colorado, Upland, Magnolia, Montague, Royal Ridge, Kent GSA (2011, 2012), Epic office, CCPT net lease (18 properties). Adapter builds an `EngineInput` from the published rent roll **with escalation schedules and lease recovery terms removed**, the appraisal's own market assumptions as the library, year-1 expenses, and recovery efficiency calibrated from the published year-1 reimbursements (B.5 source 3). A second run, `informed`, keeps optional columns (`escalation_pct`, `recovery_type`). Metrics per fixture: `value_err = V_dcf/published − 1`; NOI error by year; year-1 and terminal NOI error. Portfolio metrics: median and max absolute value error, for both runs.
- **Targets** (not gates on first run): stripped median |err| ≤ 5%, max ≤ 12%; informed median ≤ 3%. After the first reviewed baseline is stored in `tests/parity/baseline.json`, the gate is regression: no fixture may worsen by more than 1.0 point.
- **Coverage gap**: no public fixture for storage, seniors, mall, data center. Substitutes: hand-calculated goldens (WP0 input sets; expected values computed in an independent spreadsheet checked into `tests/parity/hand_calc/`), stated as such in `docs/PARITY.md`.
- **Acceptance** (`tests/parity/`): `test_fixture_catalog.py::test_every_fixture_has_source_url_and_schema`, `::test_no_opendcf_imports` (AST scan of repo); `test_tier_a.py::test_published_value_within_rounding_band[fixture]`, `::test_cash_flow_replay_sum[fixture]`; `test_tier_b.py::test_runs_and_reports[fixture]` (engine runs, error recorded), `::test_no_regression_vs_baseline[fixture]`, `::test_portfolio_metrics_written` (`parity_report.csv` with columns `fixture, tier, run, published_value, avm_value, value_err, noi_y1_err, noi_term_err, opendcf_reference_value`); `test_hand_calc.py::test_unit_type_goldens[storage_001|seniors_001|multifamily_001|datacenter_002|mall_001]`.

### WP9 CLI and batch runner (serial, last)
- **Goal**: A.3 end to end.
- **Owns**: `avm/cli/**`, `tests/cli/**`, `README.md`, `avm_data/batches/_example/**` (synthetic batch of the six golden loans).
- **Commands**: `avm init-loan <loan_id>`; `avm validate-batch <label>` (stages a-d only; writes `validation.csv`); `avm run-batch <label> [--loans a,b] [--workers n] [--fail-fast]`; `avm value-loan <label> <loan_id>`; `avm prepare-loan`, `avm import-package`, `avm package-schema`; `avm extract-appraisal`, `avm extract-approve`; `avm parity`; `avm ncreif build <export>`. Global `--data-root` (env `AVM_DATA_ROOT`). Exit code 0 when the batch ran (even with failed loans), 2 on batch-level failure; `--strict` returns 1 if any loan failed.
- **Contracts**: output files and columns exactly C.10; per-loan isolation (exception → `errors.log`, status row, batch continues); re-running a batch overwrites `output/` atomically (write to `output.tmp/`, rename); `run_manifest.json`.
- **Acceptance** (`tests/cli/`): `test_batch.py::test_example_batch_end_to_end` (six loans → six workbooks, six JSON, `valuations.csv` six rows status OK*), `::test_one_bad_loan_does_not_stop_batch`, `::test_needs_mapping_status`, `::test_outputs_reproducible` (two runs: identical JSON and CSV apart from `run_at`), `::test_batch_makes_no_provider_calls` (provider replaced by one that raises), `::test_valuations_csv_matches_json`, `::test_expired_override_fails_loan`, `::test_atomic_output_replace`; `test_cli.py::test_validate_batch_writes_validation_only`, `::test_map_approve_refuses_on_failed_rules`, `::test_exit_codes`; `test_recalc_batch.py::test_every_workbook_recalcs_to_json` (marker `recalc`; re-writes each example-batch workbook with `cached_values=False` and uses `reporting.recalc`).

---

Reconciliation tab: a "Market value benchmark (cross-check; not in the reconciled value)" block, written only when the
result has a benchmark with status ok. Every step is a live formula: property basis, cell used, fallback trail, moments,
lognormal parameters with floor and cap, P10 to P90 per SF or unit and in dollars, DCF per quantity, ratio, DCF percentile
(NORM.S.DIST), V-EN-21 result (VALUE_BENCHMARK_PLAN 5.3). One line on Summary and one workbook-against-engine line on Checks.



## H. Risks, open questions, not in v1

### H.1 Risks

| Risk | Effect | Mitigation in plan |
|---|---|---|
| NCREIF data licence for storage and redistribution unconfirmed | Cannot commit or share series; index approach may be unusable for some users | Data isolated in `reference/ncreif/` (git-ignored), built by a licensed user from their own export; index approach drops cleanly (weight 0) when absent; workbook `Indexing` tab prints series values, so **workbooks containing NCREIF values inherit the same restriction**: config `index.embed_series: false` writes only the product `A` |
| NPI transition (Expanded NPI became the NPI in 2026Q1; 2020-Census CBSA codes; Classic retired) | Wrong strings silently return no rows; division codes change | Exact strings in C.7 and a test; `cbsa_vintage` column and crosswalk; no Classic codes anywhere |
| OpenDCF has no licence file | Copying code or its test modules is not cleared | Ideas only; fixtures re-transcribed from filings; AST test forbids imports |
| Aggregate model error on lease-heavy assets (office with stops, staggered steps, anchors with options) | DCF value bias | Tier B metric makes it visible per fixture; `informed` run shows how much optional columns recover; DCF weight reduced by confidence flags |
| Placeholder assumption values | Values look precise but rest on admin defaults | `source_quality = 1` rows raise V-IN-34 and are counted on the Summary tab; production use requires a sourced library |
| Constant recovery efficiency, fee excluded from pool | Recoveries mis-stated when lease mix shifts | `base_year` structure, `eff_mkt`, clamp and V-IN-24/25; tornado line on efficiency |
| Workbook formulas diverge from engine | Two sources of truth | Cached values from engine, `Checks` tab differences, recalculation test on every golden and every example-batch workbook |
| LibreOffice vs Excel function differences | Recalc test passes, Excel differs | Restricted function list; one manual Excel open per release recorded in `docs/PARITY.md` |
| AI extraction error on appraisal numbers | Wrong origination value drives index and bridge | Per-loan human review gate, quote-on-page verification, V-APP-02 arithmetic check |
| Confidential data leaving the environment | Breach | Batch never calls providers; default backend `null`; nothing is masked (2026-11-20 decision), so data handling rests on the backend choice and its privacy review; document text blocked for http backend by default |
| Python 3.14 wheel availability for PDF stack | Install failures | Versions checked today; pdfplumber is only imported in `ingest.appraisal`/`osar`; pin versions in `pyproject.toml` |
| Seniors, data center values are business values in part | Misread as real-estate-only value | Summary note; type flags; not reconciled against a real-estate-only index without a warn |
- NCREIF value benchmark cells (value per SF or unit by metro and age): the same licence question as the series. Per-quantity
  figures are written to workbooks, JSON and CSV (`value_benchmark.embed_cell`, default true, user 2026-11-25); set it to
  false to remove them from the outputs (VALUE_BENCHMARK_PLAN 5.5). All NCREIF files under `avm_data/reference/ncreif/` may
  be committed to the private repositories (user, 2026-11-25); the licence stays unconfirmed beyond them.


### H.2 Open questions (default taken if unanswered)

| # | Question | Default |
|---|---|---|
| 1 | May NCREIF series be stored in the repo/data root and printed in workbooks? | No: git-ignored local file, `embed_series: false` for anything leaving the team |
| 2 | Index basis: capital return (net of capex) or price change? | Capital return for the point value; price change shown as alternative and used in the high end |
| 3 | Is the value "as-is market value" at `as_of`, and should scheduled capital and lease-up costs be deducted in the cap approach? | As-is; scheduled capital items in the next 24 months deducted, lease-up costs not (they are in the DCF) |
| 4 | Reconciliation base weights and confidence deductions | Table in B.14 / B.11; adjustable in config |
| 5 | In-place escalation when the rent roll has none | Library `in_place_escalation_pct` by type, flagged, with the zero case in the tornado |
| 6 | MTM / holdover term | 6 months, then rolls at library renewal probability |
| 7 | Hold period, frequency, timing | 10 years, annual, end of period, forward-year terminal NOI, NOI before reserves |
| 8 | Which statement is the base period when borrower statements and OSAR disagree? | Trailing 12 months of borrower actuals; OSAR normalized as fallback and as the V-EN-06 cross-check |
| 9 | Who may approve mappings and appraisal extracts; is a second reviewer required? | Any named analyst; single approval; approver recorded |
| 10 | Which AI backend is permitted for confidential files? | Decided 2026-11-19: `anthropic` backend for development, behind the `ai.allow_document_text` gate (no masking since 2026-11-20). Batch runs still use `null`. Real confidential files need information-security sign-off before live use; tests use fake documents only |
| 11 | OpenDCF licence: may its engine output be recorded as a reference number? | Yes as a static number produced by running its tests separately; no code or test text copied |
| 12 | Loans with several properties (portfolio or crossed collateral) | One property per `loan_id` in v1; multi-property loans are entered as `loan_id-01`, `-02` and summed outside |
| 13 | Rounding of reported value | Nearest $1,000 at or above $1m, else $100; unrounded kept in JSON |
| 14 | Quality score source | Analyst-entered in `property.yaml`; 3 when blank, with a warn |
| 15 | Float vs Decimal | Float, for workbook agreement (B.1) |
| 16 | Property type "other" | Leased kernel with `net` recoveries and type-level house defaults; index at all-property national; warn on every loan |

### H.3 Not building in v1

- Lease-by-lease modeling: rent step schedules, options, expense stops per lease, caps, pro-rata share overrides, percentage-rent breakpoints, co-tenancy, anchor recapture.
- Expense gross-up to a reference occupancy; management fee inside the recoverable pool; property-tax reassessment on sale.
- Debt: loan cash flows, DSCR/debt-yield projections, refinance tests, loss or PD/LGD models. Only LTV = balance / value is reported.
- Monte Carlo or stochastic ranges; the range is deterministic (B.11).
- Hotels, land, development or lease-up-from-zero assets, ground leases, condo/unsold inventory, mixed-use as a single model (enter the dominant type).
- Sales-comparison approach, cost approach, automated comps or broker-data feeds.
- Automatic NCREIF API pulls inside the batch; forecasting of index quarters not yet published.
- Statistical calibration of the assumption library; submarket hierarchy below CBSA.
- AI choosing or adjusting any assumption, AI narrative commentary, AI calls during batch runs.
- Database, web UI, API service, user management, scheduling. Files in, files out.
- PDF rent-roll OCR for scanned images (text-layer PDFs only); non-USD currencies; non-US geographies.
- Multi-property loans and cross-collateral allocation; portfolio analytics beyond the roll-up CSV.
- Automatic re-valuation when the library or index changes; a batch is a frozen snapshot identified by its input hashes.

---

## Addendum (2026-11-19): storage, admin UI, production hosting

Decided by the user. Supersedes "files only" and "no database" wherever they conflict. Everything else in this plan still applies.

1. **Two stores, two jobs.**
   - **Documents and extracts stay files.** Appraisals, OSARs, rent rolls, operating statements, reviewed `appraisal_extract.json`, approved mapping YAML, batch inputs and outputs. These remain the system of record for evidence and audit, and the engine reads them as specified in section C.
   - **SQLite holds the app state:** the assumption library and its versions, the batch and run registry, valuation summaries, flag history, the index of documents (path, sha256, doc type, loan), and admin edit history. Each row keeps the file path and sha256 it refers to. A table is a rebuildable index of the files, plus the editable state that does not live in a file.
2. **Document access goes through one interface, `DocumentStore`.** Two methods: `open(path_or_key)` and `list(prefix)`. The local-folder adapter is the only one built now. The production adapter (SharePoint document library, via Microsoft Graph or a mounted library) is a later work package, and no other code may touch paths directly.
3. **Production: the SQLite file must not live in a synced folder.** SharePoint and OneDrive sync can corrupt an open SQLite file and cannot lock it. In production the database sits on the app server's local disk, with backups copied to SharePoint as files. Documents go to SharePoint. Enforce this with a startup check that refuses to open a database under a known sync root (for example, a path containing `OneDrive` or `SharePoint`) unless `AVM_ALLOW_SYNCED_DB=1` is set.
4. **SQLite constraints.** One writer at a time: the web app and the batch runner use short write transactions with WAL mode and a busy timeout. Schema versioned with migrations. Foreign keys on. No ORM-specific features the code depends on, so moving to Postgres later stays possible.
5. **Admin web app (v1 scope):** a FastAPI app with a plain HTML and JavaScript front-end, no build step. Pages: assumption library grid by property type and CBSA, with low, base and high, quality direction, source and as-of, and edits that create a new version rather than overwriting; batch list and run detail; valuation list with links to each loan's workbook and JSON; flags and validation report per batch. Read-only for valuation outputs. No authentication in v1; the app binds to localhost and the production auth decision is open (H.2).
6. **Ownership.** New packages `avm/store/` (schema, migrations, repositories, `DocumentStore`) and `avm/web/` (FastAPI app and static assets). Tests in `tests/store/` and `tests/web/`. They read `avm/contracts/` and do not change it except through `docs/CONTRACT_CHANGES.md`.

---

## Addendum (2026-11-20): MetIQ document reads, rent-roll rules, test runs

Decided by the user. Supersedes earlier text where they conflict.

1. **MetIQ reads every document.** Appraisals, statements and rent rolls go to the model as the actual file (PDF document block; spreadsheets as row text). No code parsing of documents and no code-vs-AI comparison; the only skip is a stored read for the same file sha and prompt version. Store keys carry the prompt version, so a changed prompt is read again. Arithmetic tie-outs on MetIQ's own numbers stay, as warnings. Nothing is masked: tenant names, loan ids, property names, addresses and emails go to MetIQ as printed (2026-11-20, user: "We do not need to mask anything").
2. **Model.** Sonnet 5.5 (`claude-sonnet-5-5`), max_tokens 128000. Opus 5.5 and gpt-6.1-sol were compared on the same loans and gave the same answers at best, with partial or split reads at worst; not used. An `openai` backend exists for comparisons only.
3. **Unit types (multifamily, seniors, self storage) need only the unit mix.** Order: the last 1, 2, 3 pages for a printed floor-plan summary; else one whole-roll read that returns per-type totals (the program divides) plus page-by-page tallies (summed by the program, compared with the groups; a count gap gets one independent re-read); unit-by-unit rows last. Only living units count: parking, garages, lockers and commercial units are left out and their count recorded so the printed total ties. Management, super, staff, office and do-not-rent units are set aside as non-revenue (no rent, no lease-up); model and down units stay vacant. Square feet are not needed: V-IN-08 skips unit types. The property's unit count is its apartments.
4. **Rent vs charges.** In-place rent is contract rent only; parking, pet, fees go to other charges; a printed all-charges total ties to rent plus other charges. RR-TIE warnings carry MetIQ's own explanation of a gap.
5. **Statements.** MetIQ marks each column actual / budget / pro forma / variance (only actuals build the TTM) and, for undated columns, which way they run when the document shows it.
6. **Workbook.** The rent-roll source sheet weights every figure by the units a row stands for, so Excel matches Python on unit-mix rolls (test: `test_unit_mix_rent_roll_figures_in_workbook_equal_code`).
7. **Test runs.** A 12-loan set (`synthetic20/test12.txt`) of the hardest documents replaces the 28-loan run; rerun only the loans a change affects. Synthetic runs use the Message Batches API (`ai.use_batch: true`, half price; each read waits minutes, with a deadline and cancel). Per-template effort (`ai.effort_by_template`) exists; `xhigh` on the unit-mix read gave identical results and is off.
8. **Open.** Servicer batch files must also go through MetIQ. Market rent when the roll prints none falls back to in-place (V-IN-36 warns); appraisal market rent per unit type is not read yet. R04's roll prints no rents, so it cannot value.

---

## Addendum (2026-11-21): signed statements, multi-tab workbooks, Excel rounding

Decided by the user. Supersedes earlier text where they conflict.

1. **Signed amounts** ("Store negatives as negatives"). Operating-statement amounts keep their printed sign (C.2 `operations.amount`). A credit inside a category nets against that category. Deduction lines (`vacancy_loss`, `credit_loss`, `concessions`) are the exception: they stay positive magnitudes and are subtracted however they were printed. This is enforced in one place, `OperationsRow`, which takes `abs()` of a deduction amount. So an operations CSV written earlier with `vacancy_loss` negative (`batches/synthetic_1234`, `synthetic_123456`) no longer adds vacancy to EGI. Prompt `extract_statement.v6`.
2. **Multi-tab workbooks.** A statement workbook goes to MetIQ as one page per tab, in workbook order. Each page is `Sheet: <tab name>` (`(hidden)` when hidden), then one `R{n}: cell | cell | ...` line per non-empty row (prompt `extract_statement.v7`; E.3). MetIQ lists every period once and never takes one period from two tabs. It names the properties covered in `StatementProposal.properties`. Prepare warnings: `OPS-SHEET-TRUNCATED` (a tab over 200,000 characters was cut at a row boundary), `OPS-PERIOD-REPEATED` (a subtotal read for one period from more than one tab), `OPS-MULTI-PROPERTY` (more than one property), `OPS-PERIOD-CONFLICT` (two columns cover the same months and their NOI differs by more than 0.5%; only one is used). A workbook statement's store key carries `extract_statement.v7`, so workbooks read under the old page format are read once more. PDF statements keep their file-sha key.
3. **Excel rounding.** Every rounding in Python is Excel `ROUND`, `avm.contracts.excel_round`: halves away from zero, on the 15-significant-digit decimal (B.1, B.12).
4. **The deterministic rent-roll parser is deleted.** MetIQ reads every rent roll (2026-11-20 addendum, item 1).
5. **Prompt versions.** `extract_rent_roll`, `extract_floor_plan` and `extract_unit_mix` stay on v5. A v6 that only dropped the masking-token sentence would have re-read every stored rent roll (E.3).

## Addendum (2026-11-24): loan terms and schedule

Full spec: `docs/LOAN_SCHEDULE_PLAN.md`. Built so far: P0 contracts and P1 (template, fixed-rate calculator, batch
attachment, V-LN rules, CLI). Not built: P2 workbook and web, P3 floating rate and curves, P5 extensions of the
calculation, P6 coverage and rating. P4 (MetIQ reads of loan documents) is cancelled: on 2026-11-25 the user decided that
MetIQ reads no loan documents, and no trace of it is kept.

**B.15 Loan schedule (fixed rate, P1).** Payment dates `D_m = add_months(first, (m-1) x p)`, interest in arrears on
the unadjusted calendar. Accrual factor: 30/360 regular periods `p/12`, stubs ISDA; Actual/360 and Actual/365F days
over 360 or 365; Actual/Actual ISDA by calendar year. Level payment `PMT = B r / (1 - (1+r)^-n)` with
`r = R x (1 or 365/360) x p/12` (30/360 or Actual/365-360 sizing), cents when `Config.loan.round_payment_cents`.
Interest is `B x R x yf`, not rounded. The reported balance anchors the period it falls in; the contractual
roll-forward from origination is reported as a check. Grid alignment: a row belongs to the grid period holding its
last accrual day. Worked figures of plan 6.2 were re-derived independently: all reproduce (the 30/360 and 365F
balances, the Actual/360 residual 56,714.53, the IO-24 balance 877,723.54).

**C.2 Batch files (added).** `batches/{label}/loan_terms.xlsx` (the template, optional), `batches/{label}/loan_terms/{loan_id}.yaml`
(page-edit layer, optional), `output/loan_schedules.csv` (written only when a batch has loan terms), and the
`debt` block in `bridge/{loan_id}.json`. `valuations.csv` gains the columns of CONTRACT_CHANGES row 53.

**D.3 V-LN rules (added, group LN, all WARN).** V-LN-02 (required term missing, schedule not built), -03 (defaults
used), -04 (date order), -05 (ranges), -06 (reported balance off the roll-forward by more than 0.5%), -07 (stated
payment vs computed), -08 (sources disagree), -09 (terms vs loans.csv balance or maturity), -11 (hedge cap expiry
or notional), -12 (principal table dates off the calendar), -14 (recorded but not modelled), -15 (template cell
errors), -20 to -23 (row identities, balance, interest over a level payment), -24 (fully amortizing with a
balloon), -25 (matured or matures within 12 months), -26 (aligned debt service ties to the rows). Deferred to later
phases: -10 (curves, P3), -16 (template version, n/a for v1). V-LN-01 is limited to the template (no document wording);
V-LN-13 is removed (no document reads, 2026-11-25). -17 (draws, P5) is built. The rules run from the loan stage, not through the validation registry: the
registry integration is a P2 item.

**Recorded exception (user, 2026-11-24).** Our own loan-terms template is parsed by code, not read by MetIQ. It is
recognised by the marker in `Read me!A1`, is never classified or sent to MetIQ, and follows the pattern of
`store/assumptions_xlsx.py`. **Updated 2026-11-25:** MetIQ reads no loan documents at all; P4 is removed.

**H.2 Open questions (plan section 8, recommended defaults used in P1).**
1. Overrides live per batch (`batches/{label}/loan_terms/`).
2. Schedule anchored on the reported current balance; roll-forward checked (V-LN-06).
3. A page edit outranks the template; a later template upload lists conflicts (V-LN-08).
4. A payment belongs to the grid period holding its last accrual day.
5. Blank day count: 30/360 fixed, Actual/360 floating. **Open with the user:** what the portfolio's lenders use.
6. Payment rounded to the cent; interest and principal unrounded.
7. Curve source (P3): Eris Futures fetch, Chatham cross-check. Open: Eris licence for internal storage and printing.
8. to 18. Unchanged from plan section 8 (indexes without curves, curve end, extensions, template scope,
    cell errors reject that loan only, several notes, lower confidence never, PIK not modelled, reclassification
    cost, business-day adjustment not modelled).
