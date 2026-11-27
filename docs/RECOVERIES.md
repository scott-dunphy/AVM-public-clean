# How the AVM works out expense recoveries without leases

Status: method note for `avm/calibration/recovery.py`, 2026-11-19. Audience: analysts and reviewers. No code knowledge needed.

## 1. The problem

Tenants usually pay back some or all of the building's operating expenses: taxes, insurance, utilities, repairs and cleaning. These payments are called recoveries. How much each tenant pays depends on its lease. We usually do not have the leases. We have:

- the original appraisal: its year-1 recoveries and expenses, and sometimes a stated expense stop or base year;
- quarterly and annual operating statements: recoveries, each expense line and occupancy;
- the current rent roll: area, rent and lease dates, but no recovery terms.

The calibration reads the history, works out which recovery structure the building behaves like, and measures it. It then checks the result against the appraisal. The engine uses the result to project recoveries forward.

## 2. The three structures, and how one picture separates them

For every statement period the calibration computes two numbers, both annualised:

- **Expense per SF (x)**: recoverable expenses divided by the building's total rentable area.
- **Recovery per leased SF (y)**: recoveries divided by the leased area (occupancy × building area).

It then plots y against x across the quarters and fits a straight line, **y = b·x + a**.

| Structure | What tenants pay | What the line looks like |
|---|---|---|
| **Net (NNN)** | Their share of every dollar of expense | Passes through zero: `a = 0`. The slope is the recovery efficiency `e` (1.0 means full recovery). |
| **Base-year stop** | Only expenses above the level of their base year (the "stop") | Shifted down: `a` is negative. The slope `b` is the share of leased area paying pass-throughs. The blended stop is `S_eff = −a / b` dollars per SF. |
| **Gross** | Nothing | Flat at zero. |

**Example.** Expenses are $12.00/SF and the blended stop is $10.00/SF. Base-year tenants pay $2.00/SF. If expenses rise 10% to $13.20/SF, they pay $3.20/SF, which is 60% more. A net tenant would pay only 10% more. The calibration uses this difference to tell the two structures apart.

The calibration takes the history as the primary source, every time. The appraisal is used for comparison only, and as a fallback when the history cannot answer the question.

## 3. What goes into "recoverable expenses"

- **Included**: taxes, insurance, utilities, repairs and maintenance, payroll, janitorial and other operating lines. A line the statement marks as not recoverable is left out.
- **Never included**: capital spending, TI, leasing commissions, marketing (leasing), bad debt and G&A. Power is also excluded; data centres handle it separately.
- **Management fee**: left out unless the appraisal states that tenants reimburse it. In that case it is included and an info note is recorded.
- **Admin fee on recoveries**: some landlords charge a fee on top of what tenants reimburse, for example 15% of CAM. If the statement shows it as its own line (labels such as "Admin Fee"), it is subtracted. If the appraisal says it is built into the recoveries line, the line is divided by (1 + fee rate). Either way it is removed before fitting, so it does not inflate the efficiency or the stop. It is then added back as a separate amount in the projection.
- **Gross-up**: some leases charge variable expenses as if the building were, say, 95% occupied. If the appraisal states this convention, the calibration restates each period's variable expenses to that occupancy before fitting. The variable share means the share of the line that would vary at full occupancy. Taxes and insurance are treated as fixed unless stated otherwise. Note that the engine's own B.5 recovery formula has no gross-up in v1 (plan H.3).

## 4. Step by step

1. **Collect periods.** Actual statements are used first. OSAR normalized years are used only if there are no actuals, and this is flagged.
2. **Clean the history.** Nothing is filled in or interpolated. A period that cannot be used is excluded and the reason is recorded:
   - a **missing quarter** (code V-IN-21);
   - an **annual that does not tie to its four quarters** (the annual is dropped and the quarters are kept; code V-IN-20);
   - a **negative recovery line**, which is usually a prior-year true-up credit;
   - a period with **no occupancy** or no recoverable expenses;
   - an annual that overlaps quarters already counted. An annual that ties to its quarters is marked "redundant" so it is not double counted.
3. **Align recovery years.** Recoveries are reconciled by recovery year, which is usually the calendar year, even when the statements run on a fiscal year. With quarterly statements, the quarters are regrouped into recovery years. Annual-only statements on a different fiscal year cannot be realigned. They are not prorated; instead they are flagged `REC-YEAR-MISALIGNED`.
4. **Measure efficiency (e).** e = recoveries ÷ (recoverable expenses × occupancy) over the latest four consecutive clean quarters. If there are none, the latest clean annual is used. This is always reported, whatever the structure.
5. **Fit the line.** This needs at least 6 clean periods. Leave-outs:
   - periods with zero recoveries, which sit at or below the stop;
   - the base year of any lease on the rent roll that started during the history (at least 5% of leased area). In its base year that tenant pays almost nothing, which bends the line.
6. **Decide the structure.**
   - Recoveries are under 2% of the expense pool → **gross**. This is an info note, not an error.
   - The intercept is indistinguishable from zero → **net**. The efficiency comes from the line through the origin.
   - The intercept is clearly negative and the stop's standard error is under 25% of the stop → **base-year stop identified**.
   - Otherwise the stop is **unidentified**. If the appraisal states a stop (or a base year that the history covers), that stop is used with a warning. If not, no stop is invented: the result is efficiency only, with a warning.
7. **Check for drift and caps** (section 5).
8. **Cross-check the appraisal** (section 6).

**When the statement does not break out recoverable expenses.** Some statements give one lump-sum expense line, or mark no line recoverable. The history fit above then has no pool to work with, and an efficiency from the OSAR or the appraisal would be applied to a pool of zero. Instead ingest uses the statement's own trailing year (PLAN B.5, source 1b, `total_expense_ratio`):

- **Pool**: every expense line except the management fee (and data-centre power), i.e. total expenses excluding the fee. The fee stays out so recoveries never feed the fee they are part of.
- **Ratio**: e = recoveries ÷ (total expenses excluding the fee × trailing occupancy). Recoveries scale with projected occupancy, as for any efficiency.
- **Structure**: the loan keeps its stated structure. A base-year loan uses the implied stop = pool × (1 − e), which resets at each rollover as in section 7; a net loan uses the net formula. No stop is fitted on this pool, no gross-up is applied (a stated gross-up is warned about), and the history fit is not used.
- **Lump sums and the fee**: a single expense line with no management-fee line is taken to include the fee. The fee (library rate × statement EGI) is split out first, so it is not counted twice. A statement that gives only a total-expense subtotal is read as one lump-sum line. Both are flagged V-IN-45.
- **Occupancy 0** on a statement is treated as missing (rent-roll occupancy is used) and flagged V-IN-45; it is never divided by.

**Zero efficiency.** On any source, a base-year loan whose efficiency is 0 (no recoveries, or a negative recovery line floored at 0) and that has no fitted stop recovers nothing in any period: the pass-through share is set to 0. Without this the implied stop would equal the pool and tenants would recover cost growth on a building that recovered nothing.

## 5. Flags and what they mean

| Code | Severity | Meaning | What to do |
|---|---|---|---|
| `REC-NO-RECOVERY` | info | No recovery income: a gross or no-recovery building. | Nothing, unless the leases say otherwise. |
| `REC-STOP-UNIDENTIFIED` | warn | The history cannot pin down the stop: expenses barely moved, there are too few quarters, or the estimate is too noisy. No stop was invented. | Get the stated stop from the appraisal or a lease abstract. |
| `REC-STOP-FROM-APPRAISAL` (V-IN-24) | warn | The history could not identify the stop, so the appraisal's stop is used. | Confirm the appraisal stop is still current. |
| `REC-STOP-DRIFT` | warn | The effective stop moved during the history because leases rolled and their base years reset. The latest level is used, and projected stops reset at each rollover. | Expected for multi-tenant office. Check the rent roll's lease starts. |
| `REC-CAP-PROBABLE` | warn | Recoveries grew more slowly than expenses in high-growth years, which suggests leases cap expense growth. No stop is fitted. | Review leases for controllable-expense caps. Treat the projection's upside as limited. |
| `REC-CAP-OR-DRIFT` | warn | Recoveries dropped a level, but there are no lease starts on the rent roll to say whether a lease rolled (drift) or a cap bound. | Add lease start dates to the rent roll. |
| `REC-APPRAISAL-VARIANCE` | warn | The calibrated recovery ratio or stop differs from the appraisal by more than the tolerance: 15% relative on the ratio (`appraisal_eff_tolerance_rel`) and 15% on the stop (`appraisal_stop_tolerance_rel`). Both can be set in config. The history is still used. | Look for a change in lease mix, expense level or recovery terms since origination. |
| `REC-PERIOD-EXCLUDED`, `REC-MISSING-QUARTER` (V-IN-21), `REC-ANNUAL-NOT-TIED` (V-IN-20) | warn | A period was dropped. The reason is listed in `periods_excluded`. | Fix the source statement if the gap matters. |
| `REC-ADMIN-FEE-SEPARATED` | info | An admin fee was taken out before fitting. | — |
| `REC-ADMIN-FEE-RATE-MISMATCH` | warn | The fee shown on the statement implies a different rate from the appraisal's. | Check which rate applies. |
| `REC-MGMT-FEE-RECOVERABLE` | info | The management fee was included in the pool because the appraisal says it is recoverable. | — |
| `REC-INSUFFICIENT-HISTORY` | warn | Fewer than 6 clean periods: efficiency only, no regression. | — |
| `REC-YEAR-MISALIGNED` | warn | Annual statements straddle recovery years and cannot be realigned without quarters. | Request quarterly statements. |
| `REC-EFF-OUT-OF-BAND` (V-IN-24) | warn | Efficiency is outside the plan band: [0.30, 1.05] for net, [0, 0.60] for base-year. | Check the reimbursement line and the recoverable flags. |
| `REC-CENSORED` | info | Zero-recovery periods were left out of the fit. | — |
| `REC-STRUCTURE-DISAGREES` (V-IN-25 when from the rent roll) | info/warn | The history implies a different structure from `property.yaml` or the rent roll. The history wins. | Check which is right. |
| `REC-OSAR-FALLBACK` | warn | No actual statements were available, so OSAR normalized periods were used. | — |
| Total-expense ratio (V-IN-24) | warn | The statement does not break out recoverable expenses; the ratio is recoveries ÷ (total expenses excluding the fee × occupancy). Base-year loans also get a note with the implied stop. | Get a recoverable breakout from the servicer. |
| Zero efficiency (V-IN-24) | warn | A base-year loan with efficiency 0: pass-through share set to 0, recoveries 0 in every period. | Check the recovery line (a true-up credit can make it negative). |
| Recoverable pool is 0 (V-IN-24) | warn | A net or base-year loan has nothing in its recoverable pool, so recoveries are 0. | Check the recoverable flags and the expense lines. |
| Statement repaired (V-IN-45) | warn | A total-expense-only statement was read as one line, a fee was split out of a lump sum, or a statement occupancy of 0 was treated as missing. | Confirm the lump sum includes the management fee. |
| `REC-BASE-YEAR-IN-FIT` | warn | A lease started during the history, but its base-year periods had to stay in the fit (otherwise too few periods would be left). The stop may be biased by about 1% and its standard error understated. | Treat the stop's range as wider than shown. |

**Telling a cap from a lease rollover.** Both make recoveries drop to a lower level, so the calibration looks at timing:

- A drop near a **lease start on the rent roll** is treated as a stop reset (drift).
- A drop in a **year when expenses grew 6% or more**, with no lease start nearby, is treated as a cap.
- A drop that matches neither is reported as `REC-CAP-OR-DRIFT`.
- A drop at a lease start counts as a reset only if it is both material (at least $0.15/SF and 3% of recoveries) and statistically significant.
- On a building with no stop (net), drops in level are kept as diagnostics but are never flagged as drift.

## 6. Appraisal cross-check

The appraisal's year-1 ratio is recoveries ÷ (recoverable expenses × (1 − vacancy)). Any admin fee is removed using the same rule as for the statements.

For a base-year building the efficiency depends on the expense level. The calibrated line is therefore evaluated **at the appraisal's expense per SF** before comparing, so like is compared with like. A stated stop is compared with S_eff directly. A stated base year is turned into a stop using the history's expense for that year.

The record reports the variance either way. A warning is raised only outside the tolerance.

## 7. Projecting forward

- **Net**: recoveries = e × projected recoverable expense × projected occupancy.
- **Base-year**: each in-place lease keeps its stop until it expires.
  - A lease that started during the history gets that year's expense as its stop.
  - The remaining leases share a stop set so that the area-weighted average equals S_eff.
  - When a lease expires, the next lease's base year is the year it starts, so its stop resets to that year's expense. It pays nothing in its first year and more after that. This repeats every renewal term (5 years by default).
  - Recoveries scale with the projected occupancy.
  - The stop is held constant only when asked (`hold_stop_constant`).
- **Gross**: zero.
- **Admin fee**: added on top at the stated rate and reported separately.

## 8. How accurate is it?

The method was tested on synthetic buildings generated tenant by tenant from a known lease structure. The errors below are medians over 40 seeded runs per cell:

- net (NNN): absolute error in e;
- base-year: relative error in the stop.

Quarterly expense noise was 3% and expense growth 3% a year.

| Structure | Recovery noise | 8 quarters | 12 quarters | 20 quarters |
|---|---|---|---|---|
| Net: e error | 0.5% | 0.001 | 0.001 | 0.001 |
| Net: e error | 5% | 0.016 | 0.016 | 0.016 |
| One base-year cohort: stop error (share identified) | 0.5% | 0.3% (100%) | 0.2% (100%) | 0.2% (100%) |
| One base-year cohort: stop error (share identified) | 5% | 1.7% (82%) | 2.0% (100%) | 1.1% (100%) |
| Staggered cohorts with rollovers: stop error (share identified) | 0.5% | 0.5% (100%) | 0.9% (100%) | 0.1% (100%) |
| Staggered cohorts with rollovers: stop error (share identified) | 5% | 0.7% (100%) | 1.0% (100%) | 0.7% (100%) |

**90th percentile.** The 90th-percentile stop error is at most 1.6% at low noise. At 5% noise it rises to 6–9%.

**Standard errors.**
- For a single cohort, the truth lay within two standard errors in 85–97% of runs. This is close to the 95% expected, so the standard errors are honest.
- For staggered cohorts with five years of history, the figure was 88–97%.
- With 12 quarters or fewer it fell to 7–85%, because the latest stop segment is a new lease's base year and those periods cannot be left out. Every such run carries the `REC-BASE-YEAR-IN-FIT` warning.

**False alarms on net buildings.** A cap was flagged on net buildings in 0–5% of runs. Drift is never flagged when no stop is found.

**Flat expenses.** With no expense growth and flat quarterly expenses, the stop was never identified, which is the intended result. With 2% quarterly expense noise it was identified in 47% of runs, and with 5% or more in all runs.

To regenerate these numbers, run `.venv/bin/python -m tests.recovery.sweep`.

## 9. Limits

- **A stop needs moving expenses.** The stop is only identified if expense per SF varies across quarters (coefficient of variation of at least about 1%, and the stop's standard error under 25%). Flat expenses always give "unidentified".
- **Billing on estimates.** Many landlords bill monthly estimates based on last year and book a true-up the following spring. The quarterly recoveries then lag the expenses, and the calibration does not try to undo this.
  - In tests with 5 years of history, a stop was identified in about half the runs. The median error was 1.7% and the worst runs were about 10%.
  - The standard error widened accordingly: the truth stayed within 2.5 standard errors.
  - Fitting on recovery-year totals would need about 6 or more full years.
- **Caps and stop resets look alike in totals.** Telling them apart depends on lease start dates in the rent roll. Without them the result is flagged as ambiguous.
- **b is one blended number.** The calibration does not know which tenants are net, base-year or gross. When a lease rolls, the projection assumes the area rolling has the building's average pass-through share. Mixed buildings with very different tenants will be less accurate after rollovers.
- **In-place stops of older leases** (those that started before the history) are not observable one by one. They share one blended stop.
- **Other limits.**
  - Caps are flagged but not modelled forward.
  - The admin fee is assumed to apply to the whole recoverable pool.
  - Monthly statements must be aggregated to quarters upstream.
- **Unit property types** (multifamily, storage, seniors) use utility-reimbursement (RUBS) calibration, which is outside this module.
