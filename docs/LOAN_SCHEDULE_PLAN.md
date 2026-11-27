# Loan terms and forecast loan schedule: implementation plan

Status: plan, 2026-11-24. The user has approved building all phases. Nothing is implemented yet. The reference figures in section 6 came from a throwaway script; re-derive them by hand before using them as goldens.

## 0. Findings that shape the design

| Finding (file) | Consequence |
|---|---|
| `EngineInput.loan: LoanFacts` holds only `servicer`, `current_balance`, `maturity_date`, `origination_loan_amount` ("used for LTV only", `avm/contracts/inputs.py`). `LoanRow` (`files.py`) carries balance and maturity from `loans.csv`. | Loan terms are a new contract. `LoanFacts` stays as is for LTV. |
| `ReviewSignoff` is valid only for one `input_hash` (`flags.py`, `review_gate.signoff_applies`). | Loan terms must not go into `EngineInput`, or every terms edit voids valuation sign-offs. They get their own `LoanInput` and `loan_input_hash`. |
| `loan_status()` turns a loan-level FAIL into `FAILED_ENGINE`; `has_fail` turns it into `FAILED_INPUT`; `serious_flags` criterion 1 is any fail flag. | Every loan rule is WARN at most. "No schedule" is a status on the debt result, never a failed valuation. |
| `_previous_outcomes` refuses a partial run when any `_vintages` key differs (`cli/batch.py`). | The forward curve must not be a vintage. It is embedded in the `LoanInput` of floating loans only, as `IndexSeries` is embedded in `EngineInput`. |
| The batch runs under `no_model_calls()`; MetIQ reads happen in prepare (`ingest/collateral.prepare_loan` through `cli/prepare_ai.AiReader`). | Loan documents are never read by MetIQ (user, 2026-11-25). The batch reads only files on disk. |
| `collateral.property_yaml_text` writes an INVENTED `origination.loan_amount` (65% of value). | The schedule never reads `property.yaml origination.loan_amount`. |
| `stored_classifications` keeps only rows whose `template_id` equals the current classify template. | Moot: no `classify_document.v4` (P4 cancelled, 2026-11-25). |
| The engine decides the hold extension after it runs (`engine/run.hold_extension`); `Layout` builds its grid from `hold_years + ext`. | The schedule runs on the loan's own payment calendar to maturity. A separate pure function aligns it to the effective `Grid` afterwards. |
| `reporting/formula.py` has `EDATE, EOMONTH, YEAR, MONTH, POWER, ROUND, SUMPRODUCT, INDEX, MATCH, IF, MIN, MAX`, but no `DAY` or `DATE`. | Add `DAY` and `DATE` to the formula DSL. Day counts are written from primitives, not `DAYS360` or `YEARFRAC`, because LibreOffice does the recalc. |
| Rule codes are limited to `IN, EN, APP, AI` (`contracts/checks.is_rule_code`, `flags.RULE_CODE_PATTERN`). | Add a group `LN` (`V-LN-NN`). |
| `tests/test_import_boundaries.py` restricts `avm/engine/**` to contracts and stdlib, with no I/O or clock. | The calculator goes in `avm/engine/loan/` and inherits those tests. |
| `avm/store/assumptions_xlsx.py` is the app's own Excel template, parsed by code ("not a loan document, so it is not sent to MetIQ"), with a download route and a `dry_run` upload in `web/app.py`. | The loan-terms template follows that pattern (user decision: code parses our own template; a deliberate, limited exception to "AI reads every document"). |
| The repo has no curve source. User decision: the forward curve comes from the free daily Eris Futures SOFR discount-factor file (daily rows, about 50 years). The `sofr-forward-curve` skill's Chatham endpoint (1-Month Term SOFR, monthly points, about 10 years) is an optional cross-check only. | Add an offline rates store under `avm_data/reference/rates/sofr/`. A separate CLI command fetches; the batch never does. |
| The `cre-loan-cashflows` skill covers fixed/floating, IO and three day counts with a flat index. | Useful as a cross-check only. |

Caution on that skill: its table says 30/360 is the norm for "most CRE loans, CMBS" and Actual/365 for agency. My understanding differs and should be confirmed by the user (open question 5):

- **Actual/360:** conduit CMBS, agency, bank, bridge and nearly all floating-rate loans.
- **30/360:** common on life-company fixed-rate loans.
- **Actual/365 (Fixed) and Actual/Actual:** rare in US CRE.

## 1. Scope and phases

| Phase | Content | Acceptance criteria |
|---|---|---|
| **P0 Contracts** | `LoanTerms` (all term groups of 2.2, including extensions, prepayment, future funding, reserves, covenants, hedges, recourse), `LoanInput`, `LoanSchedule`, `DebtResult`, enums, `V-LN` group, doc rows. No behaviour. | Golden `engine_input.json` loads with the same hash (`tests/integration/test_contract_additions.py`). Existing result JSON and `valuations.csv` load unchanged. |
| **P1 Template, fixed-rate calculator (MVP)** | Upload template (download, code parser, strict validation, versioning). Pure calculator: four day counts, full IO, partial IO, amortizing, balloon, amortization longer than term, stated payment, 30/360-sized with Actual/360 accrual, anchoring on the reported balance. Batch attach, JSON, `loan_schedules.csv`, new `valuations.csv` columns, `V-LN` rules, `loan_input_hash` and partial-rerun handling. | Hand-check tests pass. A batch with terms for 2 of 5 loans values all 5 with unchanged `input_hash`. Re-uploading the template with one loan changed makes `--loans` for another loan refuse and name only the changed loan. No MetIQ call anywhere. |
| **P2 Workbook and web** | Tabs `Loan` and `LoanSchedule` with live formulas, parity cases, "Loan terms" section on the Value a Loan page (template upload, form, preview), Loan tab on the monitor page. | The parity suite passes with new cases. Workbooks of loans without terms are cell-for-cell unchanged. Terms entered on the page produce the same schedule as the template. |
| **P3 Floating rate** | Eris discount-factor snapshots (`avm rates fetch`, `avm rates import`, optional `avm rates check` against Chatham), pinning, forwards from discount factors, index plus spread, floors, loan caps, reset frequency, lookback, floating amortization bases. | The same batch with the same pinned curve gives byte-identical output. A new curve changes `loan_input_hash` for floating loans only. |
| **P4 MetIQ reads of loan documents** | Cancelled by the user, 2026-11-25: MetIQ reads no loan documents. Nothing built or planned. | None. |
| **P5 Extensions of the calculation** | Rate step-ups, explicit principal tables, fixed-principal amortization, stubs, non-monthly payments, fully extended scenario, future funding draws, simple prepayment cost. | One unit test and one parity case per feature. |
| **P6 Coverage and rating (design only)** | DSCR, debt yield and LTV per period, covenant and sweep tests, reserves in cash flow, yield maintenance and defeasance, refinance test, risk rating. | Interfaces reserved in section 7; nothing is built. |

P3 follows P2. P4 is cancelled (user, 2026-11-25).

## 2. Data model

### 2.1 Enums (`avm/contracts/enums.py`, new `StrEnum`s)

- `DayCount`: `thirty_360`, `actual_360`, `actual_365f`, `actual_actual`
- `RateType`: `fixed`, `floating`
- `AmortType`: `interest_only`, `level_payment`, `fixed_principal`, `table`
- `PaymentSizing`: `thirty_360` (monthly rate R/12), `actual_365_360` (R x 365/360/12), `stated`
- `RateIndex`: `term_sofr_1m`, `term_sofr_3m`, `sofr_30d_avg`, `sofr_compounded`, `prime`, `other`
- `FloatingAmortBasis`: `recast_each_reset`, `fixed_at_assumed_rate`, `fixed_principal`, `table`
- `BusinessDayRule`: `none`, `following`, `modified_following`, `preceding`
- `PrepayType`: `lockout`, `yield_maintenance`, `defeasance`, `fixed_pct` (step-down penalties are consecutive `fixed_pct` rows), `open`, `other`
- `DrawPurpose`: `ti_lc`, `capex`, `earnout`, `interest_reserve`, `other`
- `DrawStatus`: `funded`, `scheduled`, `conditional`
- `ReserveKind`: `tax`, `insurance`, `replacement`, `ti_lc`, `capex`, `interest`, `debt_service`, `free_rent`, `seasonality`, `holdback`, `environmental`, `deferred_maintenance`, `other`
- `CovenantMetric`: `dscr_noi`, `dscr_ncf`, `debt_yield_noi`, `debt_yield_ncf`, `ltv`, `occupancy`, `other`
- `CovenantPurpose`: `financial_covenant`, `cash_sweep_trigger`, `cash_trap_trigger`, `lockbox_trigger`, `extension_test`, `funding_test`, `release_test`
- `CovenantConsequence`: `default`, `cash_sweep`, `cash_trap`, `paydown`, `none`
- `IncomeBasis`: `t12`, `t6_annualized`, `t3_annualized`, `underwritten`, `other`
- `DebtServiceBasis`: `actual`, `assumed_constant`, `stressed_rate`
- `Lockbox`: `none`, `soft`, `hard`, `springing`; `CashManagement`: `none`, `in_place`, `springing`; `SweepApplication`: `hold`, `prepay`
- `Recourse`: `full`, `partial`, `non_recourse`
- `DebtStatus`: `ok`, `ok_with_warnings`, `no_terms`, `incomplete`, `matured`, `failed`
- `SourceType` gains `LOAN_TEMPLATE = "loan_template"`. Page edits use the existing `OVERRIDE`.

### 2.2 `LoanTerms` (new `avm/contracts/loan.py`)

Every scalar is `Sourced[T] | None` (`provenance.py`), so the template cell, or the user and date of a page edit travel with the value. A defaulted field uses `default_prov(note)`. Each child row (step, option, period, draw, reserve, covenant, hedge) carries one `Provenance` (for the template: `source_type=loan_template`, `file_sha256`, locator such as `Covenants!row 7`).

| Group | Fields |
|---|---|
| Identity | `loan_id`, `lender`, `note_date`, `multiple_notes: bool` |
| Balance | `original_balance`, `current_balance`, `balance_date`, `funding_date` |
| Dates | `first_payment_date`, `maturity_date`, `payment_day` (1-31), `payment_months` (1, 3, 6 or 12; default 1), `business_day_rule`, `interest_paid_at_closing: bool` |
| Rate | `rate_type`, `note_rate`, `day_count`, `rate_steps: tuple[RateStep(effective, kind: rate \| spread, value), ...]`, `default_rate` (data) |
| Floating | `index`, `spread`, `index_floor`, `all_in_floor`, `rate_cap`, `reset_months`, `lookback_days`, `current_index_rate`, `current_all_in_rate` |
| Amortization | `amort_type`, `io_months`, `io_end_date`, `amort_months`, `payment_sizing`, `stated_payment`, `floating_amort_basis`, `assumed_amort_rate`, `fixed_principal_amount`, `principal_table: tuple[PrincipalRow(due_date, principal \| None, payment \| None, balance \| None), ...]`, `recast_on_step: bool` |
| Extensions | `extensions: tuple[ExtensionOption, ...]`: `seq`, `months`, `new_maturity_date`, `fee_pct`, `notice_days`, `min_dscr`, `min_debt_yield`, `max_ltv`, `spread_step`, `cap_required`, `exercised`, `conditions_text` |
| Prepayment | `prepay: tuple[PrepayPeriod, ...]`: `seq`, `start_date`, `end_date`, `type: PrepayType`, `pct`, `ym_index`, `ym_spread`, `ym_min_pct`, `note`. Scalars: `exit_fee_pct`, `prepay_notice_days`, `partial_prepay_allowed` |
| Future funding | `future_funding: tuple[Draw, ...]`: `date`, `amount`, `purpose: DrawPurpose`, `status: DrawStatus`, `conditions_text`. Scalars: `total_commitment`, `unfunded_fee_pct` |
| Reserves and holdbacks | `reserves: tuple[Reserve, ...]`: `kind: ReserveKind`, `initial_deposit`, `monthly_deposit`, `cap`, `current_balance`, `balance_date`, `release_metric`, `release_threshold`, `release_conditions_text` |
| Covenants and cash management | `covenants: tuple[Covenant, ...]`: `purpose`, `metric`, `test: min \| max`, `threshold`, `test_frequency`, `income_basis`, `debt_service_basis`, `consequence`, `cure_text`. Scalars: `lockbox`, `cash_management`, `sweep_application` |
| Hedges (separate from `rate_cap`) | `hedge_caps: tuple[HedgeCap(strike, notional, start, expiry, index, provider), ...]` |
| Recourse | `recourse`, `guarantor`, `guaranty_text`, `carve_outs: bool` |

When each group is first used in a calculation (all are stored, shown on the Loan tab and in JSON from P1):

| Group | First used in calculations |
|---|---|
| Extensions | **P1:** an option marked `exercised` moves the base maturity. **P5:** fully extended schedule (later maturity, fee as a cash flow, spread step). **P6:** tests the conditions (DSCR, debt yield, LTV) at each extension date. |
| Prepayment | **P5:** cost to prepay at a date for `fixed_pct`, `open` and the exit fee; lockout flagged. **P6:** yield maintenance and a defeasance estimate (needs a Treasury curve), used in the refinance test. |
| Future funding | **P5:** `scheduled` draws enter the balance and interest; `conditional` draws are excluded with a warning. **P6:** LTV and debt yield on the fully funded amount. |
| Reserves and holdbacks | **P6:** monthly deposits in cash flow after debt service; holdback and earn-out release tests. Never part of the loan schedule. |
| Covenants and cash management | **P6:** each test per period; periods in sweep or trap. A sweep applied to principal (`sweep_application = prepay`) changes the schedule; reserved. |
| Hedges | **P6:** interest net of hedge. Never changes the loan's contractual rate. |
| Recourse | **P6:** rating input only. |

Per-loan store of non-template layers: `LoanTermsFile` = `{format: "avm.loan_terms.v1", loan_id, as_of, overrides: LoanTerms (page edits), sources: tuple[LoanSource(file, sha256, role), ...], conflicts: tuple[TermConflict, ...]}`, at `batches/{label}/loan_terms/{loan_id}.yaml`, beside `rent_schedule/{loan}.json`.

### 2.3 `LoanInput` (hashed) and results

```
DfPoint(date, df)
RateCurve(curve_id="sofr", curve_date, source, fetched_at, file_sha256, points: tuple[DfPoint, ...])
LoanSettings(default_day_count_fixed=thirty_360, default_day_count_floating=actual_360,
             default_payment_day=1, round_payment_cents=True, attribution="accrual_end",
             curve_max_age_days=45, extrapolation="flat", prime_proxy_spread=None,
             curve_check_tolerance_bp=10, max_rows=600)
LoanInput(loan_id, as_of, analysis_start, terms, curve: RateCurve | None, settings)
    + computed loan_input_hash
```

- `terms` is the merged `LoanTerms` (precedence in section 4).
- **`loan_input_hash` is computed over the canonical JSON with every `prov` removed** (values and units only). Otherwise re-uploading the template for one changed loan would change `file_sha256` and row locators in every loan's provenance and force every loan to rerun. Provenance is still written to the result JSON and the workbook.
- `curve` is `None` for fixed loans. For floating loans it holds the snapshot's identity (`curve_date`, `file_sha256`) and only the discount factors at the dates that loan needs (the start and end of each rate window, 3.4), not the whole 50-year daily file. `cli/batch` gets those dates from the pure helper `engine.loan.calendar.rate_windows(terms)` and looks them up in `reference/rates.py`.
- `Config.loan: LoanSettings` is an `additive_field(default_factory=LoanSettings)`, so `config_hash` is unchanged while it holds the defaults.

```
LoanPeriod(k, accrual_start, accrual_end, due_date, days, year_frac, index_rate | None, rate,
           begin_balance, interest, principal, balloon, draw, payment, end_balance,
           kind: io | pi | fixed_principal | table | final,
           rate_source: note | step | curve | proxy | flat | given)
LoanSchedule(periods, payment_amount | None, balloon, maturity_date, total_interest, total_principal,
             opening_balance, opening_date, contractual_balance_at_opening | None)
DebtByPeriod(t, debt_service, interest, principal, balloon, end_balance)        # one per Grid period
DebtAligned(frequency, hold_years, analysis_start, pre_grid: DebtByPeriod | None,
            periods, balance_at_horizon, matures_in_period | None)
DebtResult(status: DebtStatus, loan_input_hash, inputs: LoanInput | None, schedule | None,
           aligned | None, flags: tuple[ValidationFlag, ...],
           coverage: None, refinance: None, rating: None)                       # reserved, section 7
```

### 2.4 Where it plugs in

- `EngineResult.debt: DebtResult | None = additive_field(None)`. `value_loan` never sets it.
- `cli/batch.process_loan` attaches it after the engine with `model_copy`, the way it already attaches engine-rule flags and the review meta.
- This keeps `layout.build(result)`, `json_out.write` and the parity harness signatures unchanged, and leaves `EngineInput.input_hash` (and every review sign-off) untouched.
- `RunManifestLoan.loan_input_hash`, `RunManifest.loan_input_hashes` and the `LoanOutcome` field are additive.

### 2.5 Rows to add to `docs/CONTRACT_CHANGES.md` (continuing after row 48)

| # | Contract | Change |
|---|---|---|
| 49 | `avm/contracts/loan.py` (new) | `LoanTerms`, `LoanTermsFile`, `LoanInput`, `RateCurve`, `LoanSettings`, `LoanPeriod`, `LoanSchedule`, `DebtAligned`, `DebtResult` and sub-models |
| 50 | `enums.py` | The enums in 2.1; `SourceType.LOAN_TEMPLATE` |
| 51 | `EngineResult` (`results.py`) | `debt: DebtResult \| None` (`additive_field`), set by the batch after the engine |
| 52 | `RunManifestLoan`, `RunManifest` | `loan_input_hash`, `loan_input_hashes`, informational `rate_curves` (additive) |
| 53 | `ValuationRow` / `VALUATIONS_CSV_COLUMNS` | Appended columns: `debt_status, loan_rate, loan_rate_type, loan_day_count, loan_payment, loan_maturity, loan_balloon, debt_service_year1, loan_balance_end_hold, loan_input_hash` (and, reserved blank, `dscr_year1, debt_yield_year1, ltv_at_maturity`) |
| 54 | `checks.RULE_GROUPS`, `flags.RULE_CODE_PATTERN` | Group `LN` |
| 55 | `Config` (`config.py`), `Manifest` (`files.py`) | `Config.loan: LoanSettings`; `Manifest.rate_curve_date` (additive) |
| 56 | Template format | `avm.loan_terms_template.v1` (section 4.1): parsed by code, never sent to MetIQ |
| 60 | Store migration 13 | Tables `loan_terms` and `loan_schedule` for the monitor Loan tab |

For `docs/PLAN.md`, add a dated addendum ("loan terms and schedule") with a section B.15 for the formulas below, C.2 entries for the new batch files, D.3 for the `V-LN` rules, the recorded exception "our own loan-terms template is parsed by code", and the open questions of section 8 in the H.2 format.

## 3. Calculation design (`avm/engine/loan/`)

Pure: `float` throughout, no rounding except where stated (PLAN B.1). Rounding, where applied, is `avm.contracts.excel_round`.

### 3.1 Period construction

- Due dates are `D_j = add_months(first_payment_date, j x p)`, always computed from the first date so the day-of-month anchor survives month-end clamping (`contracts.periods.add_months`). `p` = `payment_months`.
- Interest is paid in arrears. Accrual boundaries are the unadjusted due dates: period `j` accrues over `[D_{j-1}, D_j)` and is paid on `D_j`.
- The first accrual starts at `funding_date`. If `interest_paid_at_closing` is true it starts at `D_0 - p months` (the stub was settled at closing).
- The last accrual ends at `maturity_date`. If maturity is not a due date, the last row is a stub.
- Business-day rules move the pay date only; accrual periods are not adjusted in the MVP. The rule is stored and shown, and V-LN-14 fires if the terms say accruals follow adjusted dates. This avoids a holiday calendar; an arithmetic US holiday table is a P5 item if wanted.
- The forecast contains every period with `D_j > balance_date` (`balance_date` defaults to `as_of`).
- The opening balance is `current_balance` when given; otherwise the contractual roll-forward from origination, with V-LN-03.
- When both exist, the roll-forward is computed as a check and reported as `contractual_balance_at_opening` (V-LN-06 on a gap).
- A loan with `maturity_date <= as_of` gets status `matured`: one row with the balance due, and a warning.
- An extension option marked `exercised` replaces `maturity_date` with its `new_maturity_date`.

### 3.2 Accrual factor `yf(d1, d2)` (start inclusive, end exclusive)

| Day count | Formula |
|---|---|
| 30/360 (ISDA Bond Basis) | Regular full period: exactly `p/12`. Stub: `D1' = min(D1, 30)`; `D2' = 30 if (D2 = 31 and D1' = 30) else D2`; `days = 360(Y2-Y1) + 30(M2-M1) + (D2'-D1')`; `yf = days/360`. |
| Actual/360 | `(d2 - d1).days / 360` |
| Actual/365 (Fixed) | `(d2 - d1).days / 365` |
| Actual/Actual (ISDA) | Sum over each calendar year touched: days in that year / (366 if leap else 365) |

- Regular 30/360 periods use `p/12` directly because the notes say "twelve 30-day months". It also avoids the month-end non-additivity of the date formula (Jan 31 -> Feb 28 -> Mar 31 gives 28 + 33 days).
- Interest: `I_j = B_{j-1} x R_j x yf_j`.

### 3.3 Payment sizing and principal

- Level payment, `n` remaining amortization periods, balance `B_s` at amortization start, sizing rate `R_s`:
  - `thirty_360`: `r = R_s x p/12`
  - `actual_365_360`: `r = R_s x (365/360) x p/12`
  - `PMT = B_s x r / (1 - (1+r)^-n)`; if `r = 0`, `PMT = B_s / n`
  - `stated`: `PMT = stated_payment`. The computed value is still produced for V-LN-07.
- `PMT` is rounded to cents (`excel_round(PMT, 2)`) when `round_payment_cents` is on. Interest and principal are not rounded.
- **The Actual/360 quirk.** With `payment_sizing = thirty_360` and `day_count = actual_360`, `PMT` comes from the 30/360 annuity but `I_j` uses actual days. Principal `PMT - I_j` is then smaller in most months, the balloon is higher, and a "fully amortizing" loan leaves a residual (V-LN-24).
- Per row:
  - IO: `principal = 0`, `payment = I_j`
  - Level payment: `principal = max(0, PMT - I_j)`, `payment = max(PMT, I_j)`. No negative amortization; V-LN-23 fires when `I_j > PMT`.
  - Fixed principal: `principal = min(A, B_{j-1})`
  - Table: `principal` from the row, or `payment - I_j`, or `B_{j-1} - balance`, whichever the table gives
  - Final row: `balloon = B_{j-1} - principal`, `payment = I_j + principal + balloon`, `end_balance = 0`
- If a loan pays off before maturity, the row where `principal >= B_{j-1}` becomes final.
- Partial IO: rows with `j <= io_months` (or `D_j <= io_end_date`) are IO. `PMT` is sized at the first amortizing row on the then balance, over `amort_months / p` periods.
- Mid-life start: `n = amort_months/p - (amortizing periods already elapsed)`. `PMT` comes from the original terms when known, otherwise from the current balance and remaining `n`.
- Rate steps: `R_j` is the latest step with `effective <= accrual_start`. `PMT` is re-sized on the remaining `n` at each step when `recast_on_step` (default true).
- Future funding (P5): a `scheduled` draw is added on its date; `end = begin - principal - balloon + draw`.

### 3.4 Floating rate (P3)

The curve is a set of SOFR discount factors `DF(d)` (Eris end-of-day file, 4.5). Forward rates are computed from them; the file's own `ForwardRate` and `SpotRate` columns are not used.

```
fwd(a, b) = (DF(a) / DF(b) - 1) x 360 / (b - a).days          simple Actual/360 forward over [a, b)

det_j   = accrual_start_j - lookback_days                     (calendar days)
idx_j   = current_index_rate                                  if det_j <= curve_date and it is given
        = fwd(det_j, add_months(det_j, 1))                    term_sofr_1m
        = fwd(det_j, add_months(det_j, 3))                    term_sofr_3m
        = fwd(accrual_start_j - lookback, accrual_end_j - lookback)   sofr_compounded (in arrears)
        = fwd(det_j - 30 days, det_j)                         sofr_30d_avg
idx'_j  = max(idx_j, index_floor)                             if index_floor
R_j     = idx'_j + spread_j
R_j     = max(R_j, all_in_floor)                              if all_in_floor
R_j     = min(R_j, rate_cap)                                  if rate_cap (a cap written into the loan)
```

- The 1-month forward is the user's formula: `(DF(t) / DF(t+1M) - 1) x 360 / days`.
- A forward from the SOFR discount curve stands in for Term SOFR of the same tenor. The difference is small and is stated on the Loan tab; `rate_source = curve`.
- A date with no row in the snapshot (if any) takes the discount factor interpolated log-linearly between the neighbouring rows.
- A window that starts before `curve_date` uses `current_index_rate` when given; otherwise the window is moved to start at `curve_date`, with V-LN-10.
- The rate is held between resets when `reset_months > p`.
- With daily discount factors the lookback is modeled in calendar days. Business-day lookback conventions are approximated that way and the approximation is stated on the Loan tab.
- The file runs about 50 years, so extrapolation should not arise. If a window ends past the last row, the last available forward is held flat (V-LN-10, `rate_source = flat`).
- Proxies, each with V-LN-10 and `rate_source = proxy`:
  - `prime`: the 1-month forward plus `prime_proxy_spread`; when that is `None`, `current_index_rate - current 1-month forward`, held constant
  - `other`: `current_all_in_rate` held flat
- Hedge caps do not change `R_j`; they are data. The memo line "interest net of hedge" (`min(idx, strike) + spread` while the hedge is live) belongs to P6.
- Floating amortization follows `floating_amort_basis`:
  - `recast_each_reset`: re-size `PMT` at each reset at `R_j` over the remaining `n`
  - `fixed_at_assumed_rate`: the principal schedule of a level-payment loan at `assumed_amort_rate` is fixed up front; `payment = that principal + I_j`
  - `fixed_principal`, `table`: as in 3.3
- Unread default for an amortizing floater: `fixed_at_assumed_rate` at the initial all-in rate, with a warning.

### 3.5 Alignment to the DCF grid (`align(schedule, grid) -> DebtAligned`)

- The grid is `Grid.build(settings.frequency, settings.hold_years + dcf.hold_extension_years, analysis_start)`, the same call `Layout` makes.
- A loan row belongs to the grid period that contains its last accrual day (`accrual_end - 1 day`).
  - A payment due 1 December 2027 for November 2027 therefore sits with November's NOI.
  - A balloon due on the day the hold ends lands in the final hold period, not the next one.
- Rows whose last accrual day falls before `analysis_start` go to `pre_grid`; their principal reduces the balance period 1 opens with.
- `end_balance_t` is the balance after the last row attributed to `t`. Periods after maturity are zero.
- `balance_at_horizon` is reported when maturity lies beyond the `K` periods.

## 4. Inputs

Precedence per field:

1. an edit made on the page (override, with user and date)
2. **the upload template**
3. defaults

The template always wins over defaults. A lower-ranked value that differs is recorded in `conflicts` and raises V-LN-08; it is never used.

### 4.1 Upload template `loan_terms_template.xlsx` (P1; parsed by code, never sent to MetIQ)

One workbook holds any number of loans. On every data sheet: row 1 = column code (exact, machine-read), row 2 = description (label, unit, required or optional; ignored by the parser), data from row 3. Rates and percentages are decimals (0.0575). Dates are Excel dates or ISO text (`2031-12-01`). Amounts are plain numbers in USD. Yes/no cells take `yes` or `no`. Enum cells have dropdowns fed from the `Lists` sheet.

| Sheet | Purpose |
|---|---|
| `Read me` | A1 = `avm.loan_terms_template`; B1 = version (`v1`); instructions; one filled example per sheet. Only A1 and B1 are parsed. |
| `Loans` | One row per loan (scalars) |
| `Rate steps`, `Amortization`, `Extensions`, `Prepayment`, `Funding`, `Reserves`, `Covenants`, `Hedges` | One row per item; first column `loan_id` |
| `Lists` | Enum values for the dropdowns; written by code, not parsed |

**`Loans` sheet** (R = required, C = conditionally required, blank = optional)

| Column | Req | Example |
|---|---|---|
| `loan_id` | R | `100234` |
| `lender` | | `Example Life Co` |
| `note_date` | | `2021-11-10` |
| `original_balance` | C (one of the two balances) | `25000000` |
| `current_balance` | C | `24310550.12` |
| `balance_date` | | `2026-10-31` |
| `funding_date` | | `2021-11-15` |
| `first_payment_date` | | `2022-01-01` |
| `maturity_date` | R | `2031-12-01` |
| `payment_day` | | `1` |
| `payment_months` | | `1` |
| `business_day_rule` | | `following` |
| `interest_paid_at_closing` | | `yes` |
| `rate_type` | R | `fixed` |
| `note_rate` | C (fixed) | `0.0575` |
| `day_count` | | `actual_360` |
| `index` | C (floating) | `term_sofr_1m` |
| `spread` | C (floating) | `0.0275` |
| `index_floor` | | `0.02` |
| `all_in_floor` | | |
| `rate_cap` | | `0.085` |
| `reset_months` | | `1` |
| `lookback_days` | | `2` |
| `current_index_rate` | | `0.0431` |
| `current_all_in_rate` | | `0.0706` |
| `amort_type` | | `level_payment` |
| `io_months` | | `24` |
| `io_end_date` | | (alternative to `io_months`) |
| `amort_months` | C (`level_payment`) | `360` |
| `payment_sizing` | | `thirty_360` |
| `stated_payment` | | `145893.21` |
| `floating_amort_basis` | | `fixed_at_assumed_rate` |
| `assumed_amort_rate` | | `0.06` |
| `fixed_principal_amount` | C (`fixed_principal`) | `25000` |
| `recast_on_step` | | `yes` |
| `default_rate` | | `0.1075` |
| `total_commitment` | | `28000000` |
| `unfunded_fee_pct` | | `0.0025` |
| `exit_fee_pct` | | `0.005` |
| `prepay_notice_days` | | `30` |
| `partial_prepay_allowed` | | `no` |
| `lockbox` | | `springing` |
| `cash_management` | | `springing` |
| `sweep_application` | | `hold` |
| `recourse` | | `non_recourse` |
| `guarantor` | | `Example Guarantor LLC` |
| `carve_outs` | | `yes` |
| `multiple_notes` | | `no` |
| `notes` | | free text |

**Child sheets** (every row needs `loan_id`; required columns in bold)

| Sheet | Columns | Example row |
|---|---|---|
| `Rate steps` | **`effective_date`**, **`kind`** (`rate` or `spread`), **`value`** | `100234, 2027-01-01, rate, 0.06` |
| `Amortization` | **`due_date`**, then exactly one of `principal`, `payment`, `balance` (the same one for every row of a loan) | `100234, 2027-02-01, 31250, , ` |
| `Extensions` | **`seq`**, **`months`** or **`new_maturity_date`**, `fee_pct`, `notice_days`, `min_dscr`, `min_debt_yield`, `max_ltv`, `spread_step`, `cap_required`, `exercised`, `conditions_text` | `100234, 1, 12, , 0.0025, 60, 1.25, 0.08, 0.65, 0.0025, yes, no, no event of default` |
| `Prepayment` | **`seq`**, **`start_date`**, **`end_date`**, **`type`**, `pct`, `ym_index`, `ym_spread`, `ym_min_pct`, `note` | `100234, 1, 2021-11-15, 2023-12-31, lockout, , , , , ` / `100234, 2, 2024-01-01, 2031-08-31, yield_maintenance, , treasury, 0.005, 0.01, ` / `100234, 3, 2031-09-01, 2031-12-01, open, , , , , ` |
| `Funding` | **`date`**, **`amount`**, **`purpose`**, **`status`**, `conditions_text` | `100234, 2027-06-01, 1500000, ti_lc, scheduled, ` |
| `Reserves` | **`kind`**, `initial_deposit`, `monthly_deposit`, `cap`, `current_balance`, `balance_date`, `release_metric`, `release_threshold`, `release_conditions_text` | `100234, replacement, 0, 4167, 150000, 87507, 2026-10-31, , , ` |
| `Covenants` | **`purpose`**, **`metric`**, **`test`**, **`threshold`**, `test_frequency`, `income_basis`, `debt_service_basis`, `consequence`, `cure_text` | `100234, cash_sweep_trigger, dscr_ncf, min, 1.15, quarterly, t12, actual, cash_sweep, two quarters at 1.20` |
| `Hedges` | **`strike`**, **`notional`**, **`expiry`**, `start`, `index`, `provider` | `100234, 0.045, 25000000, 2027-12-01, 2024-12-01, term_sofr_1m, Example Bank` |

**Parser (`avm/ingest/loan_template.py`, openpyxl, no model call)**

- `template_bytes()` writes the blank template from the contract (column codes, descriptions, dropdowns, `Read me`), so the columns cannot drift from `LoanTerms`.
- `parse_template(data) -> TemplateRead` returns per-loan `LoanTerms`, per-loan errors and file-level errors.
- **Recognition.** A file is the template only if `Read me!A1` equals the marker (a check on our own cell). A marked file is never classified by or sent to MetIQ: `web/folder_batch.py` and `ingest/collateral.py` set it aside before classification.
- **Versioning.** `Read me!B1` selects a parser from a registry (`v1` today). Older versions stay readable (V-LN-16 notes an old version). An unknown version rejects the file: "template version vN is not supported; download the current template".
- **Reading cells.** `data_only=True`; a formula cell with no stored value is an error. Size limits of `ingest/readers` apply (`WorkbookLimitError`). Excel-typed cells are normalised as `assumptions_xlsx._norm` does (ids stored as numbers become text, datetimes become dates).
- **File-level errors** (file rejected): missing sheet; missing or unknown column code; duplicate column.
- **Cell-level errors** (that loan's template terms are rejected; other loans import). Each message names the cell, the value and the fix:
  - `Loans!N7 (note_rate): 5.75 is above 0.25; enter 5.75% as 0.0575`
  - `Covenants!C12 (metric): "DSCR" is not one of dscr_noi, dscr_ncf, ...`
  - `Loans!H9 (maturity_date): "12/2031" is not a date; use an Excel date or 2031-12-01`
- Checks: type, enum membership, range; duplicate `loan_id`; a child row whose `loan_id` is not on `Loans`; required and conditionally required cells; mixed columns in `Amortization`; `seq` gaps; overlapping prepayment periods.
- Nothing is guessed: a rate is never rescaled and a date text is never interpreted. No regular expressions.
- **Blank optional cells** take the defaults of 4.4 with V-LN-03.
- **In a batch**, a rejected loan gets `debt.status = incomplete` and V-LN-15 (listing the cells). Its valuation runs normally; the batch never waits.
- **On the web**, upload defaults to `dry_run` and returns per-loan errors, defaults applied and changes against the terms on file (as the assumptions upload does).

**Storage and hashing**

- The uploaded bytes are kept as `batches/{label}/loan_terms.xlsx`, with sha256 in the document store (`store/doc_index.py`). A folder batch also accepts a marked workbook inside a property folder.
- The batch parses the file at run time (deterministic, no model call).
- `loan_input_hash` excludes provenance (2.3), so a re-upload changes the hash only of loans whose values changed; `_check_carried_inputs` names exactly those.

**Routes and CLI**

- `GET /api/loan-terms/template.xlsx`
- `POST /api/batches/{label}/loan-terms/upload` (`dry_run`)
- `avm loan-terms template`, `avm loan-terms import BATCH FILE`

### 4.2 Page entry (P2)

- The Value a Loan page (`web/static/valuate.html`, `valuate.js`) gets a "Loan terms" section between Documents and Value: template upload, a form of the scalar terms, and the child tables.
- `GET` and `PUT /api/loans/{loan_id}/loan-terms?batch=` read the merged terms and write the override layer of `loan_terms/{loan_id}.yaml` (`source_type=override`, `reviewed_by`, `reviewed_at`).
- `POST /api/loans/{loan_id}/loan-schedule/preview` runs the pure calculator and returns the schedule without valuing.
- The form shows where each value came from (template cell, default) and marks defaults. A later template upload lists the overrides it conflicts with in its preview.

### 4.3 Loan documents (removed)

MetIQ reads no loan documents (user, 2026-11-25). P4 is cancelled: no classification, no term extraction,
no document precedence layer, no prepare block for loan terms. Loan terms come only from the page (override)
and the upload template, with defaults (section 4.4).

### 4.4 Defaults (unattended; each raises V-LN-03 and is marked on the Loan tab)

| Missing | Default |
|---|---|
| `day_count` | Fixed: 30/360. Floating: Actual/360. |
| `payment_sizing` | `thirty_360`, or `stated` when a payment amount is given |
| `payment_day`, `payment_months` | 1st, monthly |
| `first_payment_date` | First `payment_day` at least one month after `funding_date` |
| `amort_type` | `level_payment` when `amort_months` is given, else `interest_only` |
| `reset_months`, `lookback_days` | 1, 0 |
| `current_balance` | Contractual roll-forward |
| `floating_amort_basis` | `fixed_at_assumed_rate` at the initial all-in rate |
| Curve | Latest Eris snapshot on file with `curve_date <= as_of`. If none, `current_all_in_rate` held flat. |

No schedule is built (status `incomplete`, V-LN-02) only when a balance, a rate (or index plus spread with some rate source) or a maturity date cannot be established. The valuation is unaffected.

### 4.5 Forward curve (P3)

**Source (user decision, 2026-11-24): Eris Futures free daily SOFR discount factors.**

- URL: `https://files.erisfutures.com/ftp/Eris_YYYYMMDD_EOD_DiscountFactors_SOFR.csv`
- Columns: `Date, DiscountFactor, SpotRate (Actual360 Continuous), ForwardRate, ValueDate, MaturityDate`; daily rows for about 50 years.
- Only `Date` and `DiscountFactor` are used. This is a fixed-format reference data file (like the NCREIF series), not a loan document, so code reads it by its exact header.

**Snapshots**

- Stored unchanged at `avm_data/reference/rates/sofr/Eris_YYYYMMDD_EOD_DiscountFactors_SOFR.csv`, with a sidecar `Eris_YYYYMMDD.meta.json` (`source`, `url`, `fetched_at`, `sha256`, `curve_date`, row count, first and last date). Immutable once written: a second fetch of the same date with a different sha is refused.
- Validation at fetch or import: exact header; dates ascending; discount factors in (0, 1] and non-increasing within a small tolerance; first row at or near the curve date. A file that fails is not stored.

**Commands (offline; the batch and the engine never fetch)**

- `avm rates fetch [--date YYYY-MM-DD]`: downloads one day's file (default: the latest business day on or before today), validates it and stores it with its sha. No loan or user data is sent; it is a plain GET of a public file.
- `avm rates import FILE`: the same validation and storage for a file obtained another way.
- `avm rates check [--date]`: optional cross-check against Chatham's 1-Month Term SOFR forward curve (the endpoint the `sofr-forward-curve` skill uses). For each Chatham monthly point it compares the Eris 1-month forward at that date and warns where they differ by more than 10 bp (`LoanSettings.curve_check_tolerance_bp`). The result is written to the sidecar (`chatham_check: {checked_at, max_diff_bp, points_over}`); the Chatham curve itself is not stored. A snapshot whose check failed raises V-LN-10 on the floating loans that use it; it is still used.

**Pinning and reproducibility**

- `Manifest.rate_curve_date` (additive, optional) selects a snapshot; otherwise the latest with `curve_date <= as_of`.
- Each floating `LoanInput` embeds the snapshot's `curve_date` and `file_sha256` and the discount factors that loan uses, so the curve is inside `loan_input_hash` and the result JSON, and a result can be recomputed from its own JSON.
- The informational `RunManifest.rate_curves` records the snapshot used. It is not part of `_vintages`, so a new snapshot makes only floating loans stale.
- `store/doc_index.py` indexes the snapshots as reference files.

## 5. Outputs

### 5.1 Workbook (P2)

Tabs are added only when a schedule exists, so other workbooks are unchanged.

- **`Loan` tab**
  - Terms as input cells (`in.loan.*`) with provenance notes through the existing `annotate` walk; defaults marked.
  - Data-only blocks for extensions, prepayment, future funding, reserves, covenants, hedges and recourse.
  - Summary formulas: payment, balloon, total interest, maturity.
  - Aligned block, one column per grid period:
    - debt service: `SUMPRODUCT((attr>=start)*(attr<=end)*payment)`; interest and principal the same way
    - end balance: `opening - SUMPRODUCT((attr<=end)*(principal+balloon)) + draws`
  - A reserved, empty Coverage block.
- **`LoanSchedule` tab**, one row per loan period, live formulas:
  - due date: `EDATE(first, k x p)`
  - accrual dates, days, year fraction: from `YEAR`, `MONTH`, `DAY`, `DATE` and serial differences (3.2)
  - index rate: `(DF_start / DF_end - 1) * 360 / days`, with the two discount factors as input cells carrying provenance (snapshot file, sha, row date), so the forward is a live formula and the rate formula stays `MIN(cap, MAX(floor, MAX(idx, idxfloor) + spread))`
  - interest: `begin x rate x yf`
  - payment: the annuity written with `POWER`, wrapped in `ROUND(..., 2)`
  - principal: `MAX(0, PMT - I)`; balloon; end balance
- Named ranges: `Loan_Payment`, `Loan_Balloon`, `Loan_DebtService`, `Loan_EndBalance`.
- New Checks rows feed `Checks_AllPass`: final balance is 0; principal plus balloon equals opening balance plus draws; aligned debt service equals the row sum inside the horizon.
- `reporting/formula.py` gains `DAY` and `DATE`; `reporting/notes.py` gets a note per new row.

**Parity cases to add** to `tests/reporting/test_workbook_parity.py` (`parity.headlines` extended with the loan named ranges):

1. Fixed, 30/360, level payment, 10/30 balloon
2. Fixed, Actual/360 accrual with 30/360 sizing
3. Full IO, Actual/360
4. Partial IO (24 months), then amortizing
5. Actual/365F and Actual/Actual across a leap February
6. Funding on the 31st with month-end due dates and a first-period stub
7. Stated payment
8. Mid-life anchor on a reported balance, with pre-grid rows
9. Maturity inside the hold, and maturity beyond the horizon
10. Quarterly grid
11. Hold extension year (`_rollover_year_11` style)
12. Floating with an index floor and a loan cap both binding in some periods
13. Floating `recast_each_reset`
14. Rate step with recast
15. Explicit principal table
16. Fixed principal
17. Future funding draw (P5)
18. A loan without terms: workbook identical to today's golden

### 5.2 Web (P2)

- The result block on the Value a Loan page shows the terms used, payment, balloon and an annual debt table, with the full schedule expandable.
- The monitor loan page gets a Loan tab (`web/static/monitor_tabs.js`), fed by `avm/monitor/detail.py` from store tables `loan_terms` and `loan_schedule`.

### 5.3 Batch (P1)

- `bridge/{loan_id}.json` gains the `debt` block.
- New `output/loan_schedules.csv`, long form: `loan_id, k, due_date, accrual_start, accrual_end, days, rate, index_rate, begin_balance, interest, principal, balloon, payment, end_balance, grid_period`.
- `valuations.csv` gains the appended columns of row 53; `validation.csv` carries the `V-LN` flags; `errors.log` uses stage `loan`.
- `process_loan` runs the loan stage in its own `try` after the engine, so a schedule exception gives `debt.status = failed` plus an error record and the valuation is still written.
- `reporting/valuations_xlsx.py` and `store/registry.py` get the new columns.
- **Partial reruns.** `_check_carried_inputs` compares `(input_hash, loan_input_hash)`. The validate path (`staging is None`) builds `LoanInput` and returns its hash. `_previous_outcomes` carries `loan_input_hash` and the loan's rows of `loan_schedules.csv`. Nothing is added to `_vintages`.

## 6. Validation rules and tests

### 6.1 Rules (`avm/validation/rules_loan.py`, group `LN`, stages `loan_input` and `loan`)

All are WARN. None changes the valuation status, confidence or review gate.

| Code | Rule |
|---|---|
| V-LN-01 | A template row exists for the loan but no terms were assembled |
| V-LN-02 | A required term is missing (balance, rate or index plus spread, maturity); schedule not built |
| V-LN-03 | Terms set by default (lists each) |
| V-LN-04 | Date order: funding < first payment <= maturity; IO end <= maturity; steps inside the term |
| V-LN-05 | Out of range: rate 0-25%, spread -1% to 15%, amortization 12-480 months, IO <= term, balance > 0, floor <= cap |
| V-LN-06 | Reported balance differs from the contractual roll-forward by more than 0.5% |
| V-LN-07 | Stated payment differs from the computed payment by more than max($1, 0.1%) |
| V-LN-08 | Sources disagree on a field (override vs template) |
| V-LN-09 | Terms disagree with `loans.csv` `current_balance` or `maturity_date` |
| V-LN-10 | Curve: no snapshot on file, older than `curve_max_age_days`, index proxied, a window moved or extrapolated, or the snapshot's Chatham cross-check differed by more than 10 bp |
| V-LN-11 | Hedge cap expires before maturity, or its notional is below the balance |
| V-LN-12 | Principal table inconsistent (dates off the payment calendar; balances not reconciling) |
| V-LN-14 | A feature is present but not modeled (PIK, negative amortization, adjusted accruals, several notes, crossed collateral, deferral) |
| V-LN-15 | Template cell errors for the loan (lists the cells); template terms not used |
| V-LN-16 | Template is an older supported version |
| V-LN-17 | A `conditional` draw is excluded, or a draw is `funded` with a future date |
| V-LN-20 | Row identities: `end = begin - principal - balloon + draw`; `payment = interest + principal + balloon` |
| V-LN-21 | Balance negative anywhere, or not zero after maturity |
| V-LN-22 | Sum of principal plus balloon != opening balance plus draws |
| V-LN-23 | Interest exceeded the level payment in some period |
| V-LN-24 | A loan described as fully amortizing leaves a balloon above 0.5% of the opening balance |
| V-LN-25 | Loan matured, or matures within 12 months of `as_of` |
| V-LN-26 | Aligned debt service does not tie to the schedule rows inside the horizon |

### 6.2 Tests (no MetIQ calls)

**`tests/engine/loan/test_daycount.py`**: each convention over a leap February, a 31st, Dec-Jan for Actual/Actual; the ISDA 30/360 stub rules.

**`tests/engine/loan/test_schedule.py`**, hand-checked on $1,000,000 at 6.00%, 360-month amortization:

| Case | Expected |
|---|---|
| Unrounded payment | 5,995.5053 (5,995.51 at cents) |
| Month 1, 30/360 | Interest 5,000.00, principal 995.51 |
| 30/360 balance after 120 payments, unrounded payment | 836,857.25 |
| Same, payment at cents | 836,856.47 |
| Actual/360 accrual, 30/360 sizing, funding 2026-01-01: month 1 interest | 5,166.67 |
| Same: balance after 120 payments, unrounded | 847,872.44 (about 11,015 above 30/360) |
| Same: residual after 360 payments | 56,714.53 |
| Actual/365F balance after 120 payments | 837,172.44 |
| 24 months IO, then 96 amortizing payments on a 360-month schedule | 877,723.54 |

- Full IO: payment is `B x R x days/360` each month and the balloon is `B`.
- Also: zero rate, stated payment, mid-life anchor, rate step with recast, table, fixed principal, early payoff, exercised extension.

**`tests/engine/loan/test_floating.py`**: the 1-month forward from two discount factors by hand (`DF(t) = 0.99, DF(t+31d) = 0.9858` gives `(0.99/0.9858 - 1) x 360/31`); 3-month, compounded-in-arrears and 30-day-average windows; floor binding, cap binding, index floor vs all-in floor; reset held three months; lookback in days; log-linear interpolation of a missing date; the Prime proxy; discount factors built from a flat rate reproduce the fixed-rate schedule.

**`tests/reference/test_rates.py`**: parsing a small fixture in the Eris layout; header, ordering and range validation; sha and sidecar; refusal to overwrite a snapshot; pinning by `rate_curve_date` and by `as_of`; the Chatham check from a saved fixture (no network in tests).

**`tests/engine/loan/test_properties.py`** (seeded loop over random terms, no new dependency):

- balance never negative and non-increasing without draws
- sum of principal plus balloon equals the opening balance (plus draws)
- payment equals interest plus principal plus balloon
- 30/360 fully amortizing balance is zero at the end within a cent
- Actual/360 total interest is at least the 30/360 figure
- IO interest is linear in the rate
- sum of aligned periods equals the sum of rows
- the schedule is identical for annual and quarterly grids

**`tests/engine/loan/test_align.py`**: pre-grid rows; balloon on the day the hold ends; maturity past the horizon; hold extension.

**`tests/ingest/test_loan_template.py`**:

- download, fill, parse round-trip (every sheet, every column)
- every error message with its cell reference
- an unchanged re-upload gives identical `loan_input_hash` for every loan; a one-loan edit changes one hash
- version handling (old supported, unknown rejected)
- Excel-typed cells (dates as datetimes, ids as numbers, percent-formatted cells)
- one loan's errors do not block other loans
- a marked file is never passed to the provider

**Other suites**

- `tests/contracts/test_loan_models.py`: additive fields, hash stability, provenance excluded from the hash, round-trip.
- `tests/ingest/test_loan_terms.py`: precedence (override, template, default), defaults, conflicts.
- `tests/cli/test_batch.py`: partial rerun after a template re-upload; a new curve snapshot makes floating loans stale and leaves fixed loans carried; a schedule failure that leaves the valuation intact; no network call in a batch.
- `tests/validation/test_rules_loan.py`: one triggering and one clean case per rule.
- `tests/web/...`: template download and upload (`dry_run`), PUT/GET round-trip, preview.
- `tests/test_import_boundaries.py` covers `avm/engine/loan/` unchanged; `tests/validation/test_no_provider_in_batch_path.py` still passes.

## 7. Hooks for the DCF match-up and risk rating (reserved, not built)

- `DebtResult.coverage: CoverageResult | None`: per grid period `noi`, `cash_flow`, `debt_service`, `dscr_noi`, `dscr_ncf`, `debt_yield` (NOI / end balance), `value`, `ltv`, `reserve_deposits`, `in_sweep`, and `covenant_tests: tuple[(covenant, period, observed, pass)]`.
  - NOI and cash flow come from `EngineResult.schedule.lines["noi"]` and `["cash_flow"]`, on the same grid `align` used.
  - Value per period can come from the exported `engine.run.dcf_at`, or forward NOI over the exit cap.
- `DebtResult.refinance: RefiTest | None`: balloon at maturity or horizon; takeout proceeds as the minimum of the LTV, DSCR and debt-yield constraints at a refinance rate; the gap; prepayment cost at the test date; the same test at the fully extended maturity with extension conditions.
- `DebtResult.rating: RiskRating | None`: grade, drivers, version.
- `LoanTerms.covenants`, `extensions`, `prepay`, `reserves`, `future_funding`, `hedge_caps` and `recourse` are captured from P1 through the template, so P6 needs no new input work.
- `LoanSettings.attribution` and `DebtAligned.pre_grid` settle period matching now.
- Reserved signature: `coverage(result: EngineResult, debt: DebtResult) -> CoverageResult` in `avm/engine/loan/coverage.py`.
- The Coverage block on the `Loan` tab and the `valuations.csv` columns `dscr_year1`, `debt_yield_year1`, `ltv_at_maturity` are named now and left blank.

## 8. Open questions (recommended default in bold)

1. Where do page overrides live: **per batch (`batches/{label}/loan_terms/{loan_id}.yaml`)**, or per property across batches?
2. Schedule anchor: **start from the reported current balance, warn when the contractual roll-forward differs**, or always roll from origination?
3. Should a page edit outrank the template? **Yes, as an override; a later template upload lists the overrides it conflicts with in the preview.** (The template always outranks documents.)
4. Which grid period a payment belongs to: **the period containing its last accrual day**, or the due date?
5. Day count when blank: **30/360 for fixed, Actual/360 for floating**. Needs the user's view on what the portfolio's lenders actually use.
6. Rounding: **payment to the cent, interest and principal unrounded**. Alternatives: everything at cents (matches servicer statements) or nothing rounded (strict PLAN B.1).
7. Curve source: decided by the user: Eris Futures daily SOFR discount factors, Chatham as an optional cross-check (warn above 10 bp). Still open: Eris publishes the file "as is" with no licence grant; confirm that storing it internally and printing in workbooks the handful of discount factors each loan uses is acceptable. **Yes, with the source named.**
8. Term SOFR is taken as the forward from the SOFR discount curve for the same tenor (no term-basis adjustment): **accept, stated on the Loan tab**. Prime: **1-month forward plus a constant spread, with a warning**.
9. Which snapshot a batch uses when none is pinned: **the latest with `curve_date <= as_of`**; warn when it is older than 45 days.
10. Extension options: **base case to the current maturity (or an exercised option's); fully extended case in P5; condition tests in P6**.
11. Loan documents by AI: **resolved 2026-11-25 by the user: MetIQ reads no loan documents; P4 cancelled.**
12. One template for the whole batch, or one per loan? **Either; same format, keyed by `loan_id`.**
13. A template cell error: **reject that loan's template terms only (others import), warn V-LN-15**, or reject the whole file?
14. Loans with several notes or several properties: **one schedule per `loan_id`; A/B notes and crossed loans warned as not modeled (V-LN-14)**.
15. Should a missing schedule ever lower valuation confidence or trigger review? **No.**
16. Negative amortization and PIK: **not modeled; interest treated as paid current, with a warning**.
17. Re-classification cost for `classify_document.v4`: **moot; P4 cancelled (2026-11-25).**
18. Business-day adjustment of accrual periods: **not in the MVP; pay date only**.

## 9. Files

**Create**

- `avm/contracts/loan.py`
- `avm/engine/loan/__init__.py`, `daycount.py`, `calendar.py`, `rates.py`, `schedule.py`, `align.py`, `run.py` (and, reserved, `coverage.py`)
- `avm/ingest/loan_template.py` (template writer and parser)
- `avm/ingest/loan_terms.py` (merge and precedence, defaults, `LoanInput` assembly)
- `avm/reference/rates.py` (Eris snapshot parsing and validation, sidecar, pinning, discount-factor lookup and interpolation, Chatham check)
- `avm/validation/rules_loan.py`
- `avm/reporting/loan_csv.py`
- The tests listed in 6.2, with fixtures under `tests/golden/_shared/` (a filled template, a small file in the Eris layout, a saved Chatham reply) and replay fixtures under `tests/ai/`

**Modify**

- Contracts: `avm/contracts/enums.py`, `__init__.py`; `results.py` (`EngineResult.debt`, `ValuationRow`, `RunManifestLoan`, `RunManifest`); `config.py` (`Config.loan`); `files.py` (`Manifest.rate_curve_date`); `checks.py`, `flags.py` (group `LN`)
- `avm/cli/batch.py` (`locate_files`, the loan stage in `process_loan`, `LoanOutcome`, `_check_carried_inputs`, `_previous_outcomes`, `run_manifest`, the CSV writer)
- `avm/cli/main.py` (`loan-terms template`, `loan-terms import`, `rates fetch`, `rates import`, `rates check`)
- `avm/validation/registry.py`, `runner.py` (stages, `run_loan`)
- Reporting: `avm/reporting/formula.py` (`DAY`, `DATE`); `layout.py` (conditional tabs, Checks rows); `notes.py`, `json_out.py`, `portfolio_csv.py`, `valuations_xlsx.py`; `tests/reporting/parity.py`
- Web and store: `avm/web/app.py`; `static/valuate.html`, `valuate.js`, `monitor_loan.html`, `monitor_tabs.js`; `avm/web/folder_batch.py` (set marked templates aside); `avm/monitor/detail.py`; `avm/store/migrations.py` (migration 13), `registry.py`, `doc_index.py` (`loan_terms.xlsx`, `loan_terms/`)
- Docs: `docs/CONTRACT_CHANGES.md` (rows 49-61), `docs/PLAN.md` (addendum, B.15, C.2, D.3, H.2)

## P5 addendum (built; interpretations and gaps)

**Built**

- Future draws (3.3): scheduled draws after the balance date enter the balance, interest from the next row, and the level or recast payment is re-sized on the row after a draw. Parity case 25.
- Payment frequencies: quarterly, semi-annual and annual on their own calendar. Parity cases 26 and 27 (semi-annual and annual, amortizing). IO with a quarterly grid is in the combinations tests and parity case 22.
- Rate steps: fixed rate steps with recast are tested (`test_p5_engine.py`, parity case 14). Floating spread steps are in the P3 tests.
- Extended schedule: `DebtResult.extended_schedule` runs to the last extension maturity, charging each fee as `LoanPeriod.fee` on the first payment date on or after its extension date, and adding each spread step to a floater from that date. Several exercised options chain from the maturity before them.
- Prepayment cost: `avm/engine/loan/prepay.py`, a pure function. The Loan tab shows the cost at each anniversary of funding. Parity case 28.
- V-LN-16 and V-LN-17 are implemented. V-LN-11 has tests.
- Web preview of a floater uses the loan batch pin when the batch has a manifest, otherwise the latest snapshot.

**Interpretations (choose differently and change the code)**

- Draw placement: a draw dated in an accrual goes on the row whose `accrual_start < date <= accrual_end`, so interest starts with the next row.
- Re-sizing: level and recast payments are re-sized on the row after a draw. Fixed-principal, table and assumed modes are not re-sized; the draw is repaid by the balloon.
- Base case: exercised extension options apply their fee and spread step, not only the maturity move. Two exercised options chain. This changes the base output of any loan with an exercised option.
- Extension spread step: an increment on the spread from the extension date. On a fixed loan it is not modelled (V-LN-14).
- Extension fee base: the balance on the row where the extension starts.
- Prepayment: the balance is the begin balance of the row covering the date (zero on or after maturity). The exit fee applies to the balance with any premium. Yield maintenance and defeasance are `not_computed`.

**Not built**

- The fully extended schedule has no workbook tab. It exists in the result (`DebtResult.extended_schedule`) and is tested in the engine, but it has no parity case.
- A rate step on a floater and a spread step on a fixed loan remain unmodelled (V-LN-14, the same as P3). The plan does not define their meaning.
- V-LN-16 cannot fire yet: only template `v1` exists. The test passes a version table in.
- Prepayment premiums for yield maintenance and defeasance need a Treasury curve (P6).

**Hash and rerun effects**

- A floater with extension options has a different `loan_input_hash`, because its curve is trimmed to the extended maturity.
- The engine changes in this phase change the output of existing loans without changing their input hash, for the exercised-option case only. Partial reruns therefore need a full run when the engine version changes.
