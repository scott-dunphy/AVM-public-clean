"""Explanatory cell comments for the valuation workbook headers and row labels.

Each note says what the field is (What), how it is calculated (Calc) and which
sheets and rows use it (Feeds).  The text follows the formulas assigned in
``avm.reporting.layout``.  ``NOTES`` is keyed by (sheet, exact label text);
``PREFIX_NOTES`` covers labels that carry a loan-specific part (a line label,
code or source) and is matched with ``str.startswith``.  ``note_for`` looks a
label up.  Plain strings only: no patterns, no parsing.
"""

from __future__ import annotations

NOTES: dict[tuple[str, str], str] = {}


def _add(sheet: str, entries: dict[str, str]) -> None:
    for text, note in entries.items():
        NOTES[(sheet, text)] = note


# ---------------------------------------------------------------- shared period header rows

_PERIOD_ROWS = {
    "Period t": "What: projection period number (1 = first period after the analysis start). "
                "Calc: 1, then previous + 1, for K periods (hold plus one forward year). "
                "Feeds: every period formula on this sheet, discounting and booking periods.",
    "Analysis year y(t)": "What: analysis year the period falls in. Calc: CEILING(t x months per period / 12). "
                          "Feeds: growth index G(t) lookups and in-place escalation steps.",
    "Start": "What: first day of the period. Calc: EDATE(analysis start, (t - 1) x m). Feeds: display only.",
    "End": "What: last day of the period. Calc: EDATE(analysis start, t x m) - 1. Feeds: display only.",
}
for _sh in ("Rollover", "Opex", "Recoveries", "CashFlow", "DCF"):
    _add(_sh, _PERIOD_ROWS)
_add("Assumptions", {k: v for k, v in _PERIOD_ROWS.items() if k in ("Period t", "Analysis year y(t)")})

# ---------------------------------------------------------------- Summary

_add("Summary", {
    "Property": "What: property name. Calc: link to Inputs Property name. Feeds: display only.",
    "Property type": "What: property type that selects the revenue model (leased cohorts or unit occupancy). "
                     "Calc: link to Inputs Property type. Feeds: display only.",
    "As-of date": "What: valuation date. Calc: link to Inputs As-of date. Feeds: display only.",
    "NRA (SF)": "What: net rentable area. Calc: link to Inputs NRA. Feeds: Summary Value per SF.",
    "Loan status": "What: engine run status for this loan (e.g. ok, partial, failed). Calc: engine output (static). "
                   "Feeds: display only.",
    "Engine version / input hash": "What: engine version and a hash of the inputs used, to tie the workbook to one run. "
                                   "Calc: engine output (static). Feeds: audit only.",
    "Approach": "What: valuation approach: dcf (discounted cash flow), cap (in-place direct cap), index "
                "(NCREIF-indexed origination value). Feeds: Value and Weight columns.",
    "Value": "What: value from each approach. Calc: link to Val_DCF (DCF), Val_Cap (InPlaceCap), Val_Index (Indexing); "
             "blank if the approach was dropped. Feeds: display only (reconciliation is on Reconciliation).",
    "Weight": "What: final reconciliation weight of each approach. Calc: link to Reconciliation Final weight. "
              "Feeds: display only.",
    "dcf": "What: discounted cash flow approach. Calc: Value = DCF value (Val_DCF); Weight = Reconciliation Final weight.",
    "cap": "What: in-place direct capitalization approach. Calc: Value = In-place cap value (Val_Cap); "
           "Weight = Reconciliation Final weight.",
    "index": "What: NCREIF-indexed origination value. Calc: Value = Indexed value V0 x A (Val_Index); "
             "Weight = Reconciliation Final weight.",
    "Reconciled value (unrounded)": "What: weighted value of the approaches. Calc: link to Val_Reconciled = "
                                    "sum of final weight x approach value. Feeds: LTV, Value per SF, Change since origination.",
    "Reported value (rounded)": "What: reconciled value rounded for reporting. Calc: link to Reconciliation Reported value "
                                "(rounding digits depend on the threshold on Inputs). Feeds: reporting.",
    "Origination value": "What: appraised value at origination (V0). Calc: link to Inputs Appraised value V0. "
                         "Feeds: Change since origination.",
    "Origination date": "What: appraisal effective date d0. Calc: link to Inputs Appraisal effective date. Feeds: display only.",
    "Change since origination": "What: percent change from origination to current value. "
                                "Calc: reconciled value / origination value - 1. Feeds: display only.",
    "Current balance": "What: current loan balance. Calc: link to Inputs Loan Current balance. Feeds: LTV.",
    "LTV = balance / reconciled value": "What: loan-to-value ratio. Calc: current balance / reconciled value (unrounded); "
                                        "blank if either is missing. Feeds: display only.",
    "Value per SF": "What: reconciled value per square foot. Calc: reconciled value (unrounded) / NRA. Feeds: display only.",
    "In-place occupancy": "What: as-of physical occupancy. Calc: link to InPlaceCap As-of occupancy. Feeds: display only.",
    "NOI in place": "What: in-place NOI (NOI_InPlace). Calc: link to InPlaceCap NOI in place. Feeds: display only.",
    "Cap rate in place": "What: cap rate applied in the direct cap approach. Calc: link to InPlaceCap Cap rate (Rate_CapInPlace). "
                         "Feeds: display only.",
    "Discount rate": "What: DCF discount rate. Calc: link to DCF Discount rate r. Feeds: display only.",
    "Exit cap rate": "What: DCF exit (terminal) cap rate. Calc: link to DCF Exit cap rate. Feeds: display only.",
    "Implied going-in cap": "What: year-1 NOI divided by the DCF value. Calc: link to DCF Implied going-in cap. "
                            "Feeds: display only.",
    "Terminal share": "What: share of the DCF value that comes from the reversion. Calc: link to DCF Terminal share. "
                      "Feeds: display only.",
    "Flags: fail": "What: number of validation flags with severity fail. Calc: count of 'fail' in the Checks Severity column. "
                   "Feeds: display only.",
    "Flags: warn": "What: number of validation flags with severity warn. Calc: count of 'warn' in the Checks Severity column. "
                   "Feeds: display only.",
    "Flags: info": "What: number of validation flags with severity info. Calc: count of 'info' in the Checks Severity column. "
                   "Feeds: display only.",
    "All checks pass": "What: TRUE when every workbook check passes. Calc: link to Checks Checks_AllPass. Feeds: display only.",
    "Review status (serious-flag gate)": "What: whether serious flags still need human sign-off. Calc: from the review gate "
                                         "(static). Feeds: display only.",
    "Serious flags (pending human sign-off)": "What: list of serious flags awaiting sign-off. Calc: from the review gate (static). "
                                              "Feeds: display only.",
})

# ---------------------------------------------------------------- Inputs

_add("Inputs", {
    "Item": "What: name of the input. Values in blue are inputs; formulas are black.",
    "Value": "What: the value the model uses for this item. Blue = input (orange = analyst override), black = formula.",
    "Unit": "What: unit of the value (usd, sf, share, months, date ...).",
    "Source type": "What: where the value came from (document, library, override, default ...).",
    "Source file": "What: the document the value was read from.",
    "Locator": "What: page / sheet / cell in the source file where the value was found.",
    "AI": "What: 'AI' when the value was extracted by MetIQ from the documents.",
    "Reviewed by": "What: reviewer who confirmed the extracted value.",
    "Loan id": "What: loan identifier. Calc: input. Feeds: titles only.",
    "Property name": "What: property name. Calc: from the documents. Feeds: Summary Property.",
    "Address": "What: street address, city, state, zip. Calc: from the documents. Feeds: display only.",
    "CBSA": "What: metro area code. Calc: from the documents. Feeds: engine choice of NCREIF cut and library values.",
    "Property type": "What: property type. Calc: from the documents. Feeds: model choice (leased cohorts vs unit occupancy), "
                     "Summary Property type.",
    "Subtype": "What: property subtype. Calc: from the documents. Feeds: library value selection in the engine.",
    "Quality score (1-5)": "What: property quality score used to position library values between low and high. "
                           "Calc: input. Feeds: Assumptions Positioned values (5 = favorable end, 3 = base, 1 = unfavorable).",
    "NRA": "What: net rentable area in SF. Calc: from the documents. Feeds: Model quantity (leased types), "
           "Summary NRA and Value per SF, vacant lease-up area on Rollover.",
    "Unit count": "What: number of units. Calc: from the documents. Feeds: Model quantity for unit types when no unit mix.",
    "Critical load (informational; data center runs on the SF basis)": "What: data center critical IT load in kW. "
        "Calc: from the documents. Feeds: informational only; data center revenue runs on SF.",
    "Anchor-owned SF (excluded from NRA)": "What: area owned by anchors and not part of the collateral. Calc: from the documents. "
                                           "Feeds: informational; already excluded from NRA.",
    "Year built": "What: year built. Calc: from the documents. Feeds: informational.",
    "Fiscal year end month": "What: month the borrower's fiscal year ends. Calc: from the documents. Feeds: base-period dating.",
    "Model quantity (occupancy denominator)": "What: quantity that occupancy is measured against (SF for leased types, units for "
        "unit types). Calc: NRA, or total units of the unit mix. Feeds: CashFlow Occupancy, InPlaceCap occupancy, "
        "Recoveries rolled-generation share A/qty, Bridge quantity.",
    "Reserve quantity": "What: quantity reserves are charged on (units for multifamily/seniors, else NRA SF). Calc: input. "
                        "Feeds: CashFlow Reserves, InPlaceCap reserves deducted.",
    "As-of date": "What: valuation date. Calc: input. Feeds: Analysis start, rent roll timing, Indexing weights, Summary.",
    "Analysis start": "What: first day of the projection. Calc: EOMONTH(as-of date, 0) + 1 (first of the next month). "
                      "Feeds: every period Start/End date, months to expiry on RentRoll, capital item timing.",
    "Frequency": "What: projection period length (monthly / quarterly / annual). Calc: setting. Feeds: Months per period m.",
    "Months per period m": "What: months in one projection period. Calc: IF(frequency = quarterly, 3, 12). "
                           "Feeds: Delta, N, K, analysis year, occupied months and every period formula.",
    "Period length in years (Delta)": "What: length of one period in years. Calc: m / 12. "
        "Feeds: Opex lines, other income, reserves, recoveries stop, DCF discount exponent.",
    "Hold years (setting)": "What: holding period set for the run. Calc: setting. Feeds: Hold years, the hold extension check, the BEYOND bucket cutoff (set hold + 2 years).",
    "Hold extension on (run setting)": "What: 1 when the hold may be extended a year for a rollover in the year after it. "
                                       "Calc: setting (config hold_extension_noi_drop not null). Feeds: the hold extension check.",
    "Hold extension: forward-year NOI drop limit": "What: how far the year after the set hold may fall below its last year "
                                                   "before the hold is extended. Calc: setting (default 30%). Feeds: the hold extension check.",
    "Hold extended by (engine decision)": "What: years added to the set hold (0 or 1): 1 when the year after the set hold had NOI "
                                          "more than the limit below the set hold's last year (warning V-EN-20). Calc: engine; the "
                                          "check 'Hold extension = forward-year NOI drop test' recomputes it from this workbook. "
                                          "Feeds: Hold years. Columns are laid out for the extended hold.",
    "Hold years": "What: DCF holding period in years. Calc: setting + extension. Feeds: Hold periods N.",
    "Hold periods N": "What: number of periods in the hold. Calc: hold years x 12 / m. "
                      "Feeds: DCF discount factor cutoff, terminal NOI window, PV of reversion.",
    "Projected periods K": "What: number of projected periods (hold plus one forward year for terminal NOI). "
                           "Calc: N + 12 / m. Feeds: width of every period row.",
    "Discount timing": "What: end- or mid-period discounting. Calc: setting. Feeds: Mid-period flag.",
    "Mid-period flag": "What: 1 when cash flows are discounted at mid-period. Calc: IF(timing = mid, 1, 0). "
                       "Feeds: DCF Discount exponent.",
    "Terminal NOI basis": "What: whether the exit cap is applied to the forward year or the final hold year NOI. "
                          "Calc: setting. Feeds: Final-year terminal flag.",
    "Final-year terminal flag": "What: 1 when terminal NOI is the final hold year. Calc: IF(basis = final_year, 1, 0). "
                                "Feeds: DCF Terminal NOI.",
    "Cap NOI net of reserves": "What: 1 when NOI is reduced by reserves before capitalizing. Calc: setting. "
                               "Feeds: DCF Terminal NOI, InPlaceCap reserves deducted.",
    "Index basis": "What: NCREIF index basis requested (e.g. appreciation of market value). Calc: setting. "
                   "Feeds: Indexing (engine).",
    "Embed NCREIF series": "What: whether the quarterly NCREIF series is written into Indexing as live formulas. "
                           "Calc: setting. Feeds: Indexing layout.",
    "Rounding threshold": "What: value at which the reported value switches rounding precision. Calc: setting. "
                          "Feeds: Reconciliation Reported value (rounded).",
    "Rounding digits at or above threshold": "What: Excel ROUND digits for values at or above the threshold (negative = to "
                                             "thousands etc.). Calc: setting. Feeds: Reconciliation Reported value.",
    "Rounding digits below threshold": "What: Excel ROUND digits for values below the threshold. Calc: setting. "
                                       "Feeds: Reconciliation Reported value.",
    "Never-rolls expiry stand-in (BEYOND)": "What: very large month count used as the expiry of leases that never roll inside "
                                            "the horizon. Calc: constant. Feeds: Rollover Expiry x_g for BEYOND cohorts.",
    "MTM term when the library has none (months)": "What: assumed remaining term for month-to-month leases when no library "
                                                   "value exists. Calc: constant. Feeds: RentRoll Months to expiry for MTM suites.",
    "Base period start": "What: start of the operating statement period used as the base. Calc: from the documents. "
                         "Feeds: base-period dating.",
    "Base period end": "What: end of the base operating statement period. Calc: from the documents. "
                       "Feeds: restatement gap months.",
    "Source": "What: document the base period comes from (operating statement, OSAR, appraisal ...). Calc: from the documents.",
    "Period type": "What: kind of base period (T-12, fiscal year, annualized ...). Calc: from the documents.",
    "Fiscal year": "What: fiscal year label of the base period. Calc: from the documents.",
    "Base-period occupancy (physical)": "What: physical occupancy during the base period. Calc: from the documents. "
        "Feeds: Opex variable-share scaling (occ_t / occ_base), gross-up base occupancy, unit-type starting occupancy fallback.",
    "Base-period NOI (T-12)": "What: NOI from the base operating statement. Calc: from the documents. "
                              "Feeds: InPlaceCap NOI T-12 cross-check.",
    "Base-period EGI": "What: effective gross income from the base statement. Calc: from the documents. Feeds: informational.",
    "Base-period total opex": "What: total expenses from the base statement. Calc: from the documents. Feeds: informational.",
    "Recovery structure": "What: how tenants reimburse expenses (net, base_year, gross, other_income). Calc: from the documents. "
                          "Feeds: Recoveries formulas, InPlaceCap recoveries.",
    "Calibration source": "What: where recovery efficiency was calibrated from (operating statement, OSAR, total-expense ratio, "
                          "override, library). Calc: input. Feeds: Recoveries Efficiency used.",
    "Recovery efficiency (as calibrated)": "What: share of recoverable opex actually reimbursed per occupied unit, as supplied. "
                                           "Calc: input. Feeds: Recoveries Efficiency used when history cannot be calibrated.",
    "Market recovery efficiency (rolled space)": "What: recovery efficiency for leases signed after rollover. Calc: input; "
                                                 "blank = same as in place. Feeds: Recoveries Market efficiency.",
    "Reimbursements (history)": "What: tenant reimbursements in the base statement. Calc: from the documents. "
                                "Feeds: Recoveries eff calibration.",
    "Recoverable opex (history; recovery pool, grossed up when G > 0)": "What: recoverable expense pool in the base statement. "
        "Calc: from the documents. Feeds: Recoveries eff calibration.",
    "Occupancy (history, physical)": "What: occupancy during the recovery history period. Calc: from the documents. "
                                     "Feeds: Recoveries eff calibration.",
    "Efficiency clamp maximum": "What: upper limit on calibrated recovery efficiency. Calc: constant 110%. "
                                "Feeds: Recoveries eff = Reimb / (RecOpex x occ).",
    "Calibrated base-year stop Stop_0 (blank = RecOpex_base x (1 - eff))": "What: annual expense stop of in-place base-year leases. "
        "Calc: from the documents; blank uses RecOpex_base x (1 - eff). Feeds: Recoveries Stop_0.",
    "Pass-through share b (blank = 1)": "What: share of expenses above the stop that tenants pay. Calc: from the documents; "
                                        "blank = 100%. Feeds: Recoveries b (base-year recoveries).",
    "Gross-up occupancy G (appraisal convention; 0 = none)": "What: occupancy to which variable expenses are grossed up for "
        "recoveries. Calc: input; 0 = no gross-up. Feeds: Opex gross-up factor and v', Recoveries RecOpex_t.",
    "Base occupancy used for gross-up = IF(base occupancy > 0, base occupancy, 1)": "What: base occupancy for gross-up math. "
        "Calc: base-period occupancy if > 0, else 100%. Feeds: Opex gross-up factor at base occupancy.",
    "RUBS efficiency": "What: share of utility expense billed back to residents (RUBS). Calc: input. "
                       "Feeds: Recoveries RUBS, CashFlow other income utility_reimbursement.",
    "Power pass-through": "What: 1 when tenants reimburse power (data center). Calc: input. "
                          "Feeds: Opex power line excluded from the recoverable pool, Recoveries power block.",
    "Power efficiency": "What: share of power cost reimbursed. Calc: input (blank = 100%). Feeds: Recoveries Power reimbursement.",
    "Power markup": "What: markup charged on reimbursed power. Calc: input. Feeds: Recoveries Power reimbursement.",
    "Cap-deduction window (months from analysis start)": "What: capital items due within this many months are deducted from "
        "the direct cap value. Calc: constant. Feeds: InPlaceCap Capital deduction.",
    "Description": "What: capital item description. Calc: from the documents.",
    "Amount": "What: nominal cost of the capital item. Calc: from the documents. "
              "Feeds: CashFlow Scheduled capital items, InPlaceCap Capital deduction.",
    "Date": "What: date the capital item is spent. Calc: from the documents. Feeds: Months from start x.",
    "Months from start x": "What: months from analysis start to the item date (negative if before). "
                           "Calc: months between analysis start and the date. Feeds: Period per(x), InPlaceCap Capital deduction.",
    "Period per(x)": "What: projection period the capital item is booked in. Calc: 0 if past the horizon, 1 if before the start, "
                     "else MIN(K, INT(x / m) + 1). Feeds: CashFlow Scheduled capital items.",
    "Appraised value V0": "What: origination appraised value. Calc: from the reviewed appraisal. "
                          "Feeds: Indexing V0, Bridge V0 and cap rate at origination, Summary.",
    "Appraisal effective date d0": "What: appraisal effective date. Calc: from the appraisal. "
                                   "Feeds: Indexing first-quarter weight, Years from origination, Summary.",
    "Appraisal NOI": "What: NOI in the origination appraisal. Calc: from the appraisal. "
                     "Feeds: Bridge State 0 cap (NOI / V0) and implied other income / opex.",
    "NOI basis": "What: whether the appraisal NOI is in-place, stabilized, year-1 etc. Calc: from the appraisal. "
                 "Feeds: informational.",
    "Appraisal cap rate": "What: cap rate in the appraisal. Calc: from the appraisal. Feeds: informational "
                          "(the Bridge uses NOI / V0 instead).",
    "Appraised occupancy": "What: occupancy at origination. Calc: from the appraisal. Feeds: Bridge State 0 occ and rev_occ.",
    "Quantity at origination": "What: SF or units at origination. Calc: from the appraisal. Feeds: Bridge State 0 quantity "
                               "and rev_occ.",
    "Rent + recoveries net of vacancy/credit": "What: appraisal rent plus recoveries after vacancy and credit loss. "
        "Calc: from the appraisal. Feeds: Bridge State 0 rev_occ (per occupied unit).",
    "Base rent": "What: appraisal base rent. Calc: from the appraisal. Feeds: informational.",
    "Recoveries": "What: appraisal expense recoveries. Calc: from the appraisal. Feeds: informational.",
    "Other income": "What: appraisal other income. Calc: from the appraisal. Feeds: Bridge State 0 other "
                    "(if missing, implied from NOI).",
    "EGI": "What: appraisal effective gross income. Calc: from the appraisal. Feeds: informational.",
    "Vacancy": "What: appraisal vacancy allowance. Calc: from the appraisal. Feeds: informational.",
    "Total opex": "What: appraisal total operating expenses. Calc: from the appraisal. Feeds: Bridge State 0 opex "
                  "(if missing, implied from NOI).",
    "Appraisal discount rate": "What: discount rate used by the appraiser. Calc: from the appraisal. Feeds: informational.",
    "Appraisal exit cap": "What: terminal cap rate used by the appraiser. Calc: from the appraisal. Feeds: informational.",
    "Years from origination to as-of": "What: time since the appraisal. Calc: (as-of date - d0) / 365.25. "
                                       "Feeds: informational (engine indexing convention).",
    "Servicer": "What: loan servicer. Calc: from the documents.",
    "Current balance": "What: current unpaid loan balance. Calc: from the documents. Feeds: Summary Current balance and LTV.",
    "Maturity date": "What: loan maturity date. Calc: from the documents. Feeds: informational.",
    "Origination loan amount": "What: original loan amount. Calc: from the documents. Feeds: informational.",
})

# ---------------------------------------------------------------- Assumptions

_add("Assumptions", {
    "Field": "What: assumption name.",
    "Unit type": "What: unit type the leasing parameter applies to (blank = whole property).",
    "Value used": "What: value the model uses. Blue = input from the library or documents, orange = analyst override.",
    "Unit": "What: unit of the value (rate, share, months, usd per SF ...).",
    "Source type": "What: where the value came from (library, document, override, default).",
    "Resolution level": "What: how specific the library match was (e.g. CBSA + subtype, national).",
    "Locator": "What: library row or document location of the value.",
    "discount_rate": "What: DCF discount rate (Rate_Discount). Calc: library / input. "
                     "Feeds: DCF Discount rate r and discount factors, Sensitivity DCF grid rows.",
    "going_in_cap_rate": "What: cap rate for the in-place direct cap. Calc: library / input. "
                         "Feeds: InPlaceCap Cap rate (library source), exit cap when given as a spread.",
    "exit_cap_rate": "What: terminal cap rate (Rate_ExitCap). Calc: library / input. "
                     "Feeds: DCF Exit cap rate and Gross reversion, Sensitivity DCF grid columns.",
    "exit_cap_spread": "What: exit cap expressed as a spread over the going-in cap. Calc: library / input. "
                       "Feeds: exit_cap = going_in_cap_rate + exit_cap_spread.",
    "exit_cap = going_in_cap_rate + exit_cap_spread": "What: exit cap rate when given as a spread. Calc: going-in cap + spread. "
                                                      "Feeds: DCF Exit cap rate, Sensitivity.",
    "selling_cost_pct": "What: cost of sale at reversion. Calc: library / input. Feeds: DCF Selling cost and Net reversion.",
    "general_vacancy_pct": "What: minimum total vacancy allowance as a share of revenue. Calc: library / input. "
                           "Feeds: CashFlow General vacancy = MAX(0, gv x Basis - turnover vacancy).",
    "credit_loss_pct": "What: credit loss as a share of collectible revenue. Calc: library / input. "
                       "Feeds: CashFlow Credit loss, InPlaceCap Credit loss.",
    "stabilized_occupancy": "What: long-run occupancy. Calc: library / input. Feeds: Rollover lease-up area of vacant space "
                            "(leased types) or the occupancy ramp target (unit types).",
    "mgmt_fee_pct": "What: management fee as a share of EGI, used when the statement has no fee line. Calc: library / input. "
                    "Feeds: Opex management fee rate phi.",
    "mgmt_fee_floor_pct": "What: minimum management fee rate. Calc: library / input. Feeds: Opex phi = MAX(statement rate, floor).",
    "reserve_rate": "What: capital reserve per unit of reserve quantity per year. Calc: library / input. "
                    "Feeds: CashFlow Reserves, InPlaceCap reserves deducted.",
    "market_recovery_efficiency": "What: library recovery efficiency for rolled space. Calc: library. "
                                  "Feeds: engine recovery inputs (Inputs Market recovery efficiency).",
    "variable_share_default": "What: default share of an expense that varies with occupancy. Calc: library. "
                              "Feeds: Opex Variable share of lines without their own share.",
    "sales_psf": "What: tenant sales per SF (malls). Calc: from the documents. Feeds: occupancy-cost check only.",
    "occupancy_cost_ceiling": "What: maximum (rent + recoveries) / sales before a warning (malls). Calc: library. "
                              "Feeds: occupancy-cost check only.",
    "other_income_per_unit": "What: other income per unit per month when the statement has none (multifamily). "
                             "Calc: library. Feeds: CashFlow other income fees line.",
    "market_rent": "What: market rent by unit type ($/SF/yr), or, as a growth schedule row, market rent growth. "
                   "Calc: library / input. Feeds: Rollover Market rent MR_u, start rents, downtime and structural vacancy, LC; "
                   "growth row feeds G_mkt.",
    "renewal_probability": "What: chance an expiring tenant renews. Calc: library / input (suite override wins for in-place "
                           "leases). Feeds: Rollover Renewal p and all blends.",
    "downtime_months": "What: vacant months before a new tenant starts. Calc: library / input. "
                       "Feeds: Rollover Downtime d and Blended downtime d_b = (1 - p) x d.",
    "term_new_months": "What: lease term for new tenants. Calc: library / input. Feeds: Rollover Blended term T_b.",
    "term_renewal_months": "What: lease term for renewals. Calc: library / input. Feeds: Rollover Blended term T_b.",
    "ti_new": "What: tenant improvements per SF for new leases. Calc: library / input. Feeds: Rollover Blended TI ti_b.",
    "ti_renewal": "What: tenant improvements per SF for renewals. Calc: library / input. Feeds: Rollover Blended TI ti_b.",
    "lc_new": "What: leasing commission (share of lease rent) for new leases. Calc: library / input. Feeds: Rollover LC blend.",
    "lc_renewal": "What: leasing commission for renewals. Calc: library / input. Feeds: Rollover LC blend.",
    "free_rent_new_months": "What: free-rent months for new leases. Calc: library / input. Feeds: Rollover Blended free rent.",
    "free_rent_renewal_months": "What: free-rent months for renewals. Calc: library / input. Feeds: Rollover Blended free rent.",
    "renewal_rent_adjustment": "What: renewal rent relative to market (e.g. -5%). Calc: library / input. "
                               "Feeds: Rollover Rent blend and LC blend.",
    "in_place_escalation_pct": "What: annual rent bump of in-place leases. Calc: library / input (suite override wins). "
                               "Feeds: Rollover In-place escalation g_ip.",
    "lease_escalation_pct": "What: annual rent bump of new and renewal leases. Calc: library / input. "
                            "Feeds: Rollover New-lease escalation g_new and avg_esc.",
    "vacant_lease_up_months": "What: months to lease up currently vacant space. Calc: library / input. "
                              "Feeds: Rollover Blended downtime of the first vacant generation = lease-up / 2.",
    "mtm_term_months": "What: assumed remaining term of month-to-month leases. Calc: library / input. "
                       "Feeds: RentRoll Months to expiry for MTM suites.",
    "ltl_burnoff_months": "What: months for loss to lease to burn off. Calc: library / input. "
                          "Feeds: Rollover Loss to lease by unit type.",
    "stab_months": "What: months to reach stabilized occupancy. Calc: library / input. Feeds: Rollover Occupancy occ_t ramp.",
    "concession_pct": "What: concessions as a share of rent after vacancy (multifamily). Calc: library / input. "
                      "Feeds: Rollover Concessions.",
    "turnover_rate": "What: share of occupied units turning over per year. Calc: library / input. "
                     "Feeds: Rollover Turn cost, CashFlow community fees.",
    "turn_cost_per_unit": "What: make-ready cost per turned unit. Calc: library / input. Feeds: Rollover Turn cost (CashFlow TI).",
    "moveout_monthly": "What: monthly move-out rate (self storage). Calc: library / input. Feeds: Rollover Churn per period.",
    "ecri_annual": "What: annual existing-customer rent increase (self storage). Calc: library / input. "
                   "Feeds: Rollover in-place rate rows.",
    "move_in_discount": "What: discount off street rate for new move-ins. Calc: library / input. "
                        "Feeds: Rollover in-place rate rows.",
    "anc_pct": "What: ancillary income as a share of base rent (self storage). Calc: library / input. "
               "Feeds: CashFlow Other income: ancillary.",
    "care_pct": "What: care income as a share of base rent (seniors). Calc: library / input. Feeds: CashFlow Other income: care.",
    "fee_per_move_in": "What: community fee charged per move-in (seniors). Calc: library / input. "
                       "Feeds: CashFlow Other income: community_fees.",
    "Schedule": "What: growth series (market_rent, opex, tax, insurance, utilities, leasing_cost, rate, other_income).",
    "Row": "What: rate g_y = growth rate for analysis year y; G by year = cumulative index; G(t) = index by period.",
    "rate g_y": "What: growth rate for each analysis year. Calc: library / input; years past the schedule hold the last rate. "
                "Feeds: G by year.",
    "G by year": "What: cumulative growth index by analysis year. Calc: year 1 = 1; G_y = G_(y-1) x (1 + g_y). Feeds: G(t).",
    "G(t)": "What: growth index for each period. Calc: INDEX(G by year, analysis year y(t)). "
            "Feeds: Opex lines, other income, reserves, market rent (Rollover), leasing costs, power cost.",
    "rate g_y (falls back to opex)": "What: this series has no schedule of its own and uses the opex growth rates. "
                                     "Calc: link to the opex rate row. Feeds: G by year.",
    "rate g_y (falls back to market_rent)": "What: this series has no schedule of its own and uses market rent growth. "
                                            "Calc: link to the market_rent rate row. Feeds: G by year.",
    "opex": "What: general expense growth series. Feeds: Opex lines keyed opex, CashFlow Reserves, unit turn cost.",
    "tax": "What: real estate tax growth series. Feeds: Opex lines keyed tax.",
    "insurance": "What: insurance growth series. Feeds: Opex lines keyed insurance.",
    "utilities": "What: utilities growth series. Feeds: Opex lines keyed utilities, Recoveries power cost.",
    "leasing_cost": "What: TI / leasing cost growth series. Feeds: Rollover G_lc at per(s_g) and TI_g.",
    "rate": "What: care-rate growth series (seniors). Feeds: Rollover Monthly rate by care level.",
    "other_income": "What: other income growth series. Feeds: Opex other income lines and CashFlow other income.",
    "Year": "What: analysis year the library value applies to (growth schedules).",
    "Low": "What: library low value.",
    "Base": "What: library base (central) value.",
    "High": "What: library high value.",
    "Quality": "What: property quality score used to position the value (1-5).",
    "Direction": "What: whether higher or lower values are favorable for the property.",
    "Positioned": "What: value after quality positioning. Calc: score 3 = base, 5 = favorable end, 1 = unfavorable end, "
                  "linear in between: s = (Q - 3) / 2. Feeds: Value used above (unless overridden).",
    "As of": "What: date of the library data.",
    "Source": "What: library or publication the value came from.",
    "Source quality": "What: quality grade of the library source.",
    "Overridden": "What: 'yes' when an analyst override replaced the library value.",
    "market_rent_growth": "What: library market rent growth rate. Calc: positioned library value. Feeds: market_rent growth row.",
    "opex_growth": "What: library expense growth rate. Calc: positioned library value. Feeds: opex growth row.",
    "tax_growth": "What: library tax growth rate. Calc: positioned library value. Feeds: tax growth row.",
})

# ---------------------------------------------------------------- RentRoll

_add("RentRoll", {
    "Suite": "What: suite identifier from the rent roll.",
    "Tenant": "What: tenant name, or VACANT. Calc: from the rent roll. Feeds: Annual rent (0 if vacant), Bucket.",
    "Unit type": "What: space type (office, retail, anchor ...) that selects the leasing assumptions. Calc: from the rent roll. "
                 "Feeds: Cohort grouping.",
    "Area SF": "What: suite area. Calc: from the rent roll. Feeds: Annual rent (per-SF bases), cohort Area A_c, "
               "area-weighted cohort averages.",
    "Rent": "What: contract rent in the stated basis. Calc: from the rent roll. Feeds: Annual rent.",
    "Rent basis": "What: how Rent is quoted ($/SF/yr, $/SF/mo, total/yr, total/mo, $/unit/mo, $/kW/mo). "
                  "Calc: from the rent roll. Feeds: Annual rent multiplier.",
    "Occupied units": "What: occupied units for per-unit rent. Calc: from the rent roll. Feeds: Annual rent ($/unit/mo basis).",
    "Capacity kW": "What: contracted power capacity (data center). Calc: from the rent roll. Feeds: Annual rent ($/kW basis).",
    "Lease start": "What: lease commencement. Calc: from the rent roll. Feeds: MTM test (start after expiry).",
    "Lease exp": "What: lease expiration. Calc: from the rent roll. Feeds: Whole months n, Months to expiry, Bucket.",
    "Annual rent": "What: annualized contract rent. Calc: 0 if VACANT, else Rent x (area, 12 x area, 1, 12, 12 x units or "
                   "12 x kW by basis). Feeds: cohort Annual rent R_c, InPlaceCap contract rent.",
    "Whole months n": "What: whole months from analysis start to the day after expiry. Calc: month difference, less 1 if the "
                      "anchor date passes that day. Feeds: Anchor date, Next anchor, Months to expiry.",
    "Anchor date": "What: analysis start + n months. Calc: EDATE(analysis start, n). Feeds: Months to expiry (fraction).",
    "Next anchor": "What: analysis start + n + 1 months. Calc: EDATE(analysis start, n + 1). Feeds: Months to expiry (fraction).",
    "Months to expiry": "What: fractional months from analysis start to expiry. Calc: n + (expiry + 1 - anchor) / "
                        "(next anchor - anchor); MTM leases use the MTM term. Feeds: Bucket, cohort x_c.",
    "Bucket": "What: rollover group. Calc: VACANT, MTM, BEYOND (past the set hold + 2 years, so a one-year hold extension still rolls the capitalized year) or expiry year CEILING(months / 12). "
              "Feeds: cohort membership.",
    "Cohort": "What: cohort the suite belongs to (unit type | bucket). Calc: engine grouping. Feeds: cohort table.",
    "Locator": "What: location of the suite in the rent roll document.",
    "Renewal prob": "What: suite-specific renewal probability, if stated. Calc: from the documents. "
                    "Feeds: cohort Renewal prob override (area-weighted).",
    "Escalation": "What: suite-specific annual rent bump, if stated. Calc: from the documents. "
                  "Feeds: cohort Escalation override (area-weighted).",
    "Free rent (months)": "What: remaining free-rent months on the suite. Calc: from the documents. "
                          "Feeds: cohort Free rent remaining.",
    "Quantity unit": "What: unit the cohort area is measured in (sf, units, kw).",
    "Area A_c": "What: total area of the cohort. Calc: SUMPRODUCT of suite area for suites with this unit type and bucket. "
                "Feeds: Rollover Area A_c, InPlaceCap occupancy, vacant lease-up, power SF ratio.",
    "Annual rent R_c": "What: total in-place annual rent of the cohort. Calc: sum of suite Annual rent in the cohort. "
                       "Feeds: Rollover in-place rent and start rent, InPlaceCap contract rent.",
    "Months to expiry x_c": "What: area-weighted months to expiry of the cohort. Calc: SUMPRODUCT(months x area) / area "
                            "(vacant / MTM: input). Feeds: Rollover Expiry x_g of generation 0 and prior expiry of generation 1.",
    "Renewal prob override": "What: area-weighted suite renewal probability (blank = use library). "
                             "Feeds: Rollover Renewal p of generations 0-1.",
    "Escalation override": "What: area-weighted suite escalation (blank = use library). Feeds: Rollover In-place escalation g_ip.",
    "Free rent remaining (months)": "What: area-weighted remaining free rent. Feeds: Rollover Free rent of in-place leases.",
    "Suites": "What: suites in this cohort.",
    "Suite area not in any cohort (must be 0; a suite moved to a new expiry year needs a re-run)": "What: area check. "
        "Calc: total suite area - total cohort area. Feeds: Checks Every suite is in a cohort.",
    "Units n": "What: number of units of this type. Calc: from the rent roll / unit mix. Feeds: GPR, revenue, occupancy, turn cost.",
    "Occupied o": "What: occupied units of this type. Calc: from the rent roll. Feeds: starting occupancy, InPlaceCap contract rent.",
    "In-place $/unit/mo": "What: average in-place rent per unit per month. Calc: from the rent roll. "
                          "Feeds: loss to lease, in-place rates, InPlaceCap contract rent.",
    "Market $/unit/mo": "What: market (street) rent per unit per month. Calc: multifamily: the rent roll's market rent when "
                        "printed, else library, else in-place; self storage and seniors: override, library, then the roll. "
                        "Feeds: Rollover GPR, loss to lease, street rates.",
    "Market rent source": "What: where the market rent came from (override, appraisal_indexed, appraisal_grown, appraisal, "
                          "library, rent_roll_market, in_place). Calc: "
                          "from the unit mix build (multifamily; blank for other unit kernels). Feeds: display only.",
    "Source note": "What: one line on the market rent's source: the roll's date and how many units carried the figure. "
                   "Feeds: display only.",
    "SF per unit": "What: average unit size. Calc: from the rent roll. Feeds: informational.",
    "Total / occupancy": "What: total units, total occupied and starting occupancy. Calc: sums; occupancy = occupied / units. "
                         "Feeds: Rollover occupancy ramp start, InPlaceCap occupancy, turn cost and fees.",
})

# ---------------------------------------------------------------- Rollover (leased kernel)

_add("Rollover", {
    "Cohort": "What: cohort (unit type | bucket) the generation belongs to.",
    "Unit type": "What: space type; selects the leasing assumptions.",
    "Bucket": "What: expiry year, MTM, BEYOND or VACANT.",
    "Generation": "What: lease generation: 0 = in-place lease, 1 = first lease after it expires (or first lease-up of vacant "
                  "space), 2 = the next one, and so on.",
    "In-place flag": "What: 1 for the in-place lease. Calc: IF(generation = 0, 1, 0). Feeds: CashFlow In-place occupancy.",
    "Rolled flag": "What: 1 for leases signed after rollover. Calc: 1 - in-place flag. Feeds: CashFlow Rolled occupancy.",
    "Area A_c": "What: area of this generation. Calc: cohort area; vacant lease-up = MIN(MAX(0, stabilized occupancy x NRA - "
                "leased area), vacant area) pro rata. Feeds: rent, TI, LC, occupancy, recoveries.",
    "Renewal p": "What: renewal probability. Calc: suite override else library; 0 for the first lease-up of vacant space. "
                 "Feeds: every blended column.",
    "Downtime d": "What: vacant months on a new lease. Calc: library downtime_months. Feeds: Blended downtime d_b.",
    "Blended downtime d_b": "What: expected vacant months between leases. Calc: (1 - p) x d; first vacant lease-up = lease-up "
                            "months / 2. Feeds: Start s_g, Turnover vacancy.",
    "Blended term T_b": "What: expected lease term. Calc: p x renewal term + (1 - p) x new term. Feeds: Expiry x_g, LC_g, avg_esc.",
    "Blended free rent fr_b": "What: expected free-rent months. Calc: p x renewal free rent + (1 - p) x new free rent. "
                              "Feeds: Free rent block.",
    "Blended TI ti_b": "What: expected TI per SF. Calc: p x ti_renewal + (1 - p) x ti_new. Feeds: TI_g.",
    "Rent blend": "What: expected start rent relative to market. Calc: p x (1 + renewal rent adjustment) + (1 - p). "
                  "Feeds: Start rent S_g.",
    "LC blend": "What: expected leasing commission rate. Calc: p x (1 + renewal adj.) x lc_renewal + (1 - p) x lc_new. "
                "Feeds: LC_g.",
    "Prior expiry x_(g-1)": "What: month the previous lease ends. Calc: cohort months to expiry (generation 1; 0 if vacant), "
                            "else previous generation's expiry. Feeds: Start s_g, per(x_(g-1)), downtime window.",
    "Start s_g": "What: month this lease starts. Calc: prior expiry + blended downtime (0 for in-place). "
                 "Feeds: Expiry, Booked period, occupied months, rent steps.",
    "Expiry x_g": "What: month this lease ends. Calc: start + blended term (in-place: cohort months to expiry; BEYOND stand-in). "
                  "Feeds: Occupied months, next generation's prior expiry.",
    "per(x_(g-1))": "What: period in which the prior lease expires. Calc: MIN(K, INT(x_(g-1) / m) + 1). Feeds: G_mkt lookup.",
    "G_mkt at per(x_(g-1))": "What: market rent growth index when the space rolls. Calc: INDEX(market_rent G(t), per(x_(g-1))). "
                             "Feeds: Start rent S_g, LC_g.",
    "Market rent MR_u": "What: market rent ($/SF/yr) for the unit type. Calc: library market_rent. "
                        "Feeds: start rent, LC, turnover and structural vacancy.",
    "Start rent S_g": "What: starting rent per SF per year. Calc: MR x G_mkt x Rent blend (in-place: cohort rent / area). "
                      "Feeds: Rent and Free rent blocks.",
    "Booked period per(s_g)": "What: period the lease starts (TI and LC are booked here). Calc: MIN(K, INT(s_g / m) + 1). "
                              "Feeds: TI booked, LC booked, Base-year stop.",
    "G_lc at per(s_g)": "What: leasing cost growth index at lease start. Calc: INDEX(leasing_cost G(t), booked period). "
                        "Feeds: TI_g.",
    "avg_esc": "What: average escalation factor over the term for LC. Calc: IF(g_new > 0, ((1 + g_new)^(T_b/12) - 1) / "
               "(g_new x T_b/12), 1). Feeds: LC_g.",
    "TI_g": "What: tenant improvement dollars for this lease. Calc: area x ti_b x G_lc. Feeds: TI booked -> CashFlow Tenant "
            "improvements.",
    "LC_g": "What: leasing commission dollars. Calc: area x MR x G_mkt x (T_b / 12) x avg_esc x LC blend. "
            "Feeds: LC booked -> CashFlow Leasing commissions.",
    "In-place escalation g_ip": "What: annual bump of the in-place lease. Calc: cohort escalation override else library. "
                                "Feeds: in-place Rent and Free rent.",
    "New-lease escalation g_new": "What: annual bump of rolled leases. Calc: library lease_escalation_pct. Feeds: Rent, avg_esc.",
    "Base-year stop": "What: expense stop of a rolled base-year lease. Calc: INDEX(Recoveries RecOpex_t, booked period). "
                      "Feeds: Recoveries rolled generations.",
    "In occupancy group (1 = yes; one SF group, data center included)": "What: 1 when the generation counts in occupancy. "
        "Calc: 1. Feeds: CashFlow Occupancy rows.",
    "Occupied months": "What: months of the period the lease is in force. Calc: overlap of [s_g, x_g) with the period. "
                       "Feeds: Rent, CashFlow Occupancy, Recoveries rolled generations.",
    "Rent": "What: contract rent earned in the period. Calc: in-place: R_c / 12 x (1 + g_ip)^(y - 1) x occupied months; rolled: "
            "area x S_g / 12 x (1 + g_new)^annual steps x occupied months. Feeds: CashFlow Base rent.",
    "Free rent": "What: free rent given in the period. Calc: monthly rent x months of the free-rent window in the period. "
                 "Feeds: CashFlow Free rent.",
    "Turnover vacancy (downtime at market)": "What: rent lost while space is between leases. Calc: area x MR x G_mkt(t) / 12 x "
        "months of [x_(g-1), s_g) in the period. Feeds: CashFlow Turnover vacancy.",
    "TI booked": "What: TI spent in the period. Calc: TI_g in the booked period, else 0. Feeds: CashFlow Tenant improvements.",
    "LC booked": "What: leasing commissions paid in the period. Calc: LC_g in the booked period, else 0. "
                 "Feeds: CashFlow Leasing commissions.",
    "Structural vacancy (vacant space never leased, at market)": "What: rent lost on vacant space above stabilized occupancy. "
        "Calc: (vacant area - lease-up area) x MR x G_mkt(t) / 12 x m. Feeds: CashFlow Turnover vacancy.",
    "structural area": "What: vacant area never leased. Calc: vacant cohort area - generation-1 lease-up area. "
                       "Feeds: Structural vacancy.",
    # unit kernel (multifamily / self storage / seniors)
    "Period midpoint (months)": "What: months from analysis start to the middle of the period. Calc: (t - 0.5) x m. "
                                "Feeds: occupancy ramp, loss-to-lease burn-off.",
    "Occupancy occ_t": "What: physical occupancy by period. Calc: occ_0 + (stabilized - occ_0) x MIN(1, midpoint / stab_months). "
                       "Feeds: Vacancy, CashFlow Occupancy, Opex variable lines, turn cost.",
    "GPR": "What: gross potential rent at market. Calc: sum by unit type of units x market rent x 12 x Delta x G(market_rent). "
           "Feeds: CashFlow Gross potential rent, Vacancy, Concessions.",
    "Loss to lease": "What: gap between market and in-place rents, burning off over time. Calc: sum by unit type of units x "
                     "(market - in-place) x 12 x Delta x G x MAX(0, 1 - midpoint / burn-off). Feeds: CashFlow Loss to lease.",
    "Vacancy": "What: rent lost to vacant units. Calc: (1 - occ_t) x (GPR - loss to lease). Feeds: CashFlow Vacancy, Base rent.",
    "Concessions": "What: rent concessions. Calc: concession_pct x (GPR - loss to lease - vacancy). Feeds: CashFlow Concessions.",
    "Base rent": "What: rent collected from occupied units. Calc: multifamily GPR - loss to lease - vacancy; storage / seniors: "
                 "sum of units x occupancy x rate x 12 x Delta. Feeds: CashFlow Base rent.",
    "Turn cost (capital, in TI)": "What: make-ready cost of turned units. Calc: turn cost per unit x units x occ_t x turnover "
                                  "rate x Delta x G(opex). Feeds: CashFlow TI / turn cost.",
    "Churn per period = 1 - (1 - moveout)^m": "What: share of tenants moving out per period (self storage). "
        "Calc: 1 - (1 - monthly moveout)^m. Feeds: in-place rate rows.",
    "Vacancy at street": "What: rent lost on vacant units at street rate. Calc: sum of units x (1 - occ_t) x street rate x 12 x "
                         "Delta. Feeds: CashFlow Vacancy.",
    "Vacancy at rate": "What: rent lost on vacant units at the care-level rate. Calc: sum of units x (1 - occ) x rate x 12 x "
                       "Delta. Feeds: CashFlow Vacancy.",
})

# ---------------------------------------------------------------- Opex

_OPEX_LINE = ("What: projected expense line. Calc: Base (year-1 level) x Delta x G(growth key, t) x [(1 - v') + v' x occ_t / "
              "occ_base]. Feeds: CashFlow line of the same name, Total opex, recoverable pool if in pool.")
_add("Opex", {
    "Line": "What: expense line from the base operating statement.",
    "Code": "What: standardized expense code.",
    "Statement $": "What: annual amount in the base statement, unrestated. Calc: link to Inputs. "
                   "Feeds: Base (year-1 level), base-period pools.",
    "Gap months": "What: months from the base period to the projection start. Calc: link to Inputs restatement gap. "
                  "Feeds: Base (year-1 level).",
    "Growth key": "What: growth series applied to this line (tax, insurance, utilities, opex ...). Feeds: Year-1 rate, G(t).",
    "Year-1 rate": "What: year-1 growth rate of the line's series. Calc: link to Assumptions rate g_y year 1. "
                   "Feeds: Base (year-1 level).",
    "Base (year-1 level)": "What: annual amount restated to the start of the projection. Calc: Statement $ x (1 + year-1 rate)^"
                           "(gap months / 12). Feeds: period values of the line, Recoveries power base.",
    "In recoverable pool": "What: 1 when tenants reimburse this expense. Calc: input (power excluded when it has its own "
                           "pass-through). Feeds: Recoverable pool RecOpex_t, base-period recovery pool.",
    "Variable share": "What: share of the expense that varies with occupancy. Calc: input / library default. "
                      "Feeds: Variable share used v'.",
    "% of EGI": "What: fee lines: statement fee as a share of EGI; the phi row shows the rate used. Calc: input. "
                "Feeds: management fee rate phi.",
    "Gross-up share v": "What: share of the line grossed up for recoveries. Calc: input. "
                        "Feeds: Gross-up factor, v', Recoveries RecOpex_t.",
    "Gross-up factor at base occupancy": "What: gross-up of the base-period amount. Calc: ((1 - v) + v x MAX(G, occ_base)) / "
                                         "((1 - v) + v x occ_base). Feeds: base-period recovery pool (RecOpex_base).",
    "Variable share used v'": "What: variable share applied in the projection. Calc: if gross-up G > 0 and v > 0: "
                              "v x occ_base / ((1 - v) + v x occ_base), else Variable share. Feeds: period values.",
    "Real Estate Taxes": _OPEX_LINE,
    "Insurance": _OPEX_LINE,
    "Utilities": _OPEX_LINE,
    "Repairs & Maintenance": _OPEX_LINE,
    "General & Administrative": _OPEX_LINE,
    "Power": _OPEX_LINE + " Data center power pass-through: also x the SF ratio on Recoveries.",
    "Management Fee": "What: management fee line in the statement. Calc: input statement $ and % of EGI. "
                      "Feeds: management fee rate phi (first fee line).",
    "Management fee = phi x EGI_t": "What: projected management fee. Calc: phi x CashFlow EGI. "
                                    "Feeds: CashFlow Management fee, Total opex.",
    "Recoverable pool RecOpex_t": "What: expenses tenants reimburse, by period. Calc: SUMPRODUCT(in pool flags, line values). "
                                  "Feeds: CashFlow memo recoverable opex, Recoveries RecOpex_t.",
    "Total opex": "What: total operating expenses. Calc: sum of fixed lines + management fee. "
                  "Feeds: CashFlow Total opex and NOI.",
    "Base-period recoverable opex (statement, unrestated)": "What: base-period recoverable expenses. "
        "Calc: SUMPRODUCT(in pool, Statement $). Feeds: informational.",
    "Base-period recovery pool = SUM in-pool statement x gross-up factor at base occupancy": "What: base recovery pool. "
        "Calc: SUMPRODUCT(in pool, Statement $, gross-up factor). Feeds: Recoveries RecOpex_base, Stop_0, InPlaceCap recoveries.",
    "Base-period fixed opex (statement, unrestated)": "What: total base-period expenses excluding the fee. "
        "Calc: sum of fixed-line Statement $. Feeds: InPlaceCap Fixed base opex.",
    "Parking Income": "What: other income line. Calc: Base (year-1 level) = statement x (1 + year-1 rate)^(gap / 12); "
                      "period value = base x Delta x G(key, t). Feeds: CashFlow Other income line.",
})

# ---------------------------------------------------------------- Recoveries

_add("Recoveries", {
    "Reimbursements (history)": "What: base-statement tenant reimbursements. Calc: link to Inputs. Feeds: eff calibration.",
    "Recoverable opex (history)": "What: base-statement recoverable expense pool. Calc: link to Inputs. Feeds: eff calibration.",
    "Occupancy (history)": "What: occupancy during the history period. Calc: link to Inputs. Feeds: eff calibration.",
    "eff = Reimb / (RecOpex x occ), clamped [0, cap]": "What: calibrated recovery efficiency. Calc: MIN(cap, MAX(0, "
        "reimbursements / (recoverable opex x occupancy))). Feeds: Efficiency used.",
    "Efficiency used": "What: in-place recovery efficiency. Calc: calibrated eff when history exists and the source is a "
                       "statement, else Inputs Recovery efficiency. Feeds: Stop_0, net recoveries, InPlaceCap recoveries.",
    "Market efficiency (rolled space)": "What: efficiency for rolled leases. Calc: Inputs market efficiency, blank = Efficiency "
                                        "used. Feeds: net Recoveries for rolled occupancy.",
    "Base-period recovery pool RecOpex_base (grossed up when G > 0)": "What: base recovery pool. Calc: link to Opex base-period "
        "recovery pool. Feeds: Stop_0, InPlaceCap recoveries.",
    "Stop_0 = calibrated stop if given, else RecOpex_base x (1 - eff)": "What: annual expense stop of in-place base-year leases. "
        "Calc: Inputs stop, else RecOpex_base x (1 - eff). Feeds: In place recoveries, InPlaceCap recoveries.",
    "Pass-through share b (in place and rolled generations; 1 if not calibrated)": "What: share of excess expenses passed through. "
        "Calc: Inputs b, blank = 1. Feeds: base-year recoveries, InPlaceCap recoveries.",
    "Occupancy used for gross-up o_t = IF(occ_t > 0, occ_t, 1)": "What: period occupancy for gross-up. Calc: CashFlow Occupancy, "
        "or 1 if 0. Feeds: gross-up reference and RecOpex_t.",
    "Gross-up reference occupancy MAX(G, o_t) (G = 0: no gross-up)": "What: occupancy expenses are grossed up to. "
        "Calc: MAX(gross-up occupancy G, o_t). Feeds: RecOpex_t.",
    "RecOpex_t = SUMPRODUCT(in pool, Opex_t, ((1 - v) + v x MAX(G, o_t)) / ((1 - v) + v x o_t))": "What: recoverable expenses "
        "grossed up by period. Calc: as the label. Feeds: recoveries rows, Rollover Base-year stop.",
    "Occupancy, in-place leases": "What: occupancy from in-place leases. Calc: link to CashFlow In-place occupancy. "
                                  "Feeds: in-place recoveries.",
    "Occupancy, rolled leases": "What: occupancy from rolled leases. Calc: link to CashFlow Rolled occupancy. "
                                "Feeds: net recoveries for rolled space.",
    "Recoveries = RecOpex x (occ_ip x eff + occ_roll x eff_mkt)": "What: net-lease recoveries. Calc: as the label. "
        "Feeds: CashFlow Recoveries.",
    "In place: b x MAX(0, RecOpex - Stop_0 x Delta) x occ_ip": "What: base-year recoveries from in-place leases. "
        "Calc: as the label. Feeds: Recoveries total.",
    "Rolled generations: b x MAX(0, RecOpex_t - Stop_g) x A/qty x occupied months / m": "What: base-year recoveries from "
        "each rolled lease, whose stop resets to RecOpex in its start period. Calc: as the label. Feeds: Recoveries total.",
    "Recoveries total": "What: total base-year recoveries. Calc: in place + sum of rolled generations. "
                        "Feeds: CashFlow Recoveries.",
    "RUBS = utilities opex x occ x eff_util": "What: utility bill-back to residents. Calc: as the label. "
        "Feeds: CashFlow Other income: utility_reimbursement.",
    "Power base (year-1 level)": "What: power expense at the projection start. Calc: link to Opex power Base (year-1 level). "
                                 "Feeds: Power cost.",
    "Leased SF in place (cohorts not VACANT)": "What: leased area today. Calc: sum of non-vacant cohort areas on RentRoll. "
                                               "Feeds: Base leased SF.",
    "Base leased SF = leased SF in place, else NRA SF (nothing leased)": "What: base for the power SF ratio. Calc: as the label. "
        "Feeds: SF ratio.",
    "SF ratio = SF_leased_t / base leased SF = occ_t x NRA SF / base leased SF": "What: change in leased SF vs today. "
        "Calc: as the label. Feeds: Power cost, Opex power line.",
    "Power reimbursement = cost x eff_power x (1 + markup)": "What: power billed to tenants. Calc: as the label. "
        "Feeds: CashFlow Power reimbursement.",
    "Proxy basis: total expenses the ratio was fitted on - RecOpex_base (must be 0)": "What: consistency check of the "
        "total-expense ratio tier. Calc: history pool - RecOpex_base. Feeds: Checks.",
    "eff = r / occ, clamped [0, cap] (= Reimb / (total expenses x occ); 0 if occ <= 0)": "What: calibrated efficiency on the "
        "total-expense ratio tier. Calc: as the label. Feeds: Efficiency used.",
    "Total-expense ratio r = Reimb / total expenses excl. fee (recoverable opex not broken out; 0 if total expenses <= 0)":
        "What: reimbursements as a share of all non-fee expenses. Calc: as the label. Feeds: eff.",
    "Total-expense ratio r = Reimb / total expenses excl. fee (run setting: recoveries at the trailing-12 ratio; 0 if "
    "total expenses <= 0)": "What: reimbursements as a share of all non-fee expenses, on the run setting that takes the "
        "recoveries at the trailing-12 ratio. Calc: as the label. Feeds: eff.",
})

# ---------------------------------------------------------------- CashFlow

_CF_OPEX = "What: projected expense line. Calc: link to the Opex row of the same name. Feeds: Total opex, NOI."
_add("CashFlow", {
    "Potential rent": "What: rent if no space were vacant between leases. Calc: base rent + turnover vacancy. "
                      "Feeds: general vacancy and credit loss Basis.",
    "Turnover vacancy": "What: rent lost while space is between leases plus vacant space never leased. Calc: sum of Rollover "
                        "Turnover vacancy + Structural vacancy. Feeds: Potential rent, General vacancy, Credit loss.",
    "Base rent": "What: contract rent earned. Calc: sum of Rollover Rent rows (unit types: Rollover Base rent). "
                 "Feeds: EGI, Potential rent.",
    "Free rent": "What: free rent given. Calc: sum of Rollover Free rent rows. Feeds: EGI (subtracted).",
    "Recoveries": "What: expense reimbursements from tenants. Calc: link to Recoveries total. Feeds: EGI, vacancy Basis.",
    "Power reimbursement": "What: power billed to data center tenants. Calc: link to Recoveries Power reimbursement. "
                           "Feeds: EGI, vacancy Basis.",
    "General vacancy = MAX(0, gv x Basis - turnover vacancy)": "What: extra vacancy so total vacancy is at least gv. "
        "Calc: Basis = potential rent + recoveries + other income + power reimbursement. Feeds: EGI.",
    "Credit loss = cl x (Basis - turnover vacancy)": "What: uncollectible rent. Calc: as the label. Feeds: EGI.",
    "Effective gross income": "What: EGI. Calc: base rent - free rent + recoveries + power reimbursement + other income - "
                              "general vacancy - credit loss. Feeds: NOI, Opex management fee, Checks EGI identity.",
    "Real Estate Taxes": _CF_OPEX,
    "Insurance": _CF_OPEX,
    "Utilities": _CF_OPEX,
    "Repairs & Maintenance": _CF_OPEX,
    "General & Administrative": _CF_OPEX,
    "Power": _CF_OPEX,
    "Management fee": "What: management fee. Calc: link to Opex Management fee = phi x EGI. Feeds: Total opex.",
    "Total opex": "What: total operating expenses. Calc: link to Opex Total opex (lines + fee). Feeds: NOI.",
    "memo: recoverable opex": "What: reimbursable expense pool (memo only). Calc: link to Opex Recoverable pool. "
                              "Feeds: nothing on this sheet.",
    "Net operating income": "What: NOI (CF_NOI). Calc: EGI - total opex. Feeds: Cash flow, DCF NOI and Terminal NOI, "
                            "implied going-in cap.",
    "Tenant improvements": "What: TI spent. Calc: sum of Rollover TI booked. Feeds: Cash flow.",
    "Leasing commissions": "What: leasing commissions paid. Calc: sum of Rollover LC booked (unit types: 0). Feeds: Cash flow.",
    "Reserves = rate x quantity x Delta x G(opex)": "What: capital reserves. Calc: reserve_rate x reserve quantity x Delta x "
        "G(opex, t). Feeds: Cash flow, DCF Reserves and terminal NOI (if net of reserves).",
    "Scheduled capital items": "What: dated capital items. Calc: sum of Inputs capital amounts whose Period per(x) = t. "
                               "Feeds: Cash flow.",
    "Cash flow": "What: cash flow before debt (CF_CashFlow). Calc: NOI - TI - LC - reserves - capital items. "
                 "Feeds: DCF Cash flow and Present value, Sensitivity DCF grid.",
    "Occupancy": "What: physical occupancy. Calc: SUMPRODUCT(group, area, occupied months) / (m x model quantity); unit types: "
                 "Rollover occ_t. Feeds: Opex variable lines, Recoveries gross-up, power SF ratio, RUBS.",
    "In-place occupancy": "What: occupancy from in-place leases (generation 0). Calc: as Occupancy for generation 0 only. "
                          "Feeds: Recoveries in-place.",
    "Rolled occupancy": "What: occupancy from rolled leases. Calc: as Occupancy for generations >= 1 (unit types: 0). "
                        "Feeds: Recoveries rolled.",
    "Gross potential rent": "What: market rent on all units. Calc: link to Rollover GPR. Feeds: display (Base rent is net of it).",
    "Loss to lease": "What: in-place rent below market. Calc: link to Rollover Loss to lease. Feeds: display.",
    "Vacancy": "What: rent lost to vacant units. Calc: link to Rollover Vacancy. Feeds: Potential rent, General vacancy, "
               "Credit loss.",
    "Concessions": "What: rent concessions. Calc: link to Rollover Concessions (0 for storage / seniors). Feeds: EGI "
                   "(subtracted).",
    "TI / turn cost": "What: unit turn cost. Calc: link to Rollover Turn cost (0 for storage / seniors). Feeds: Cash flow.",
    "CF_NOI": "What: named range for NOI by period. Not produced for this loan.",
    "CF_CashFlow": "What: named range for cash flow by period. Not produced for this loan.",
})

# ---------------------------------------------------------------- DCF

_add("DCF", {
    "Discount exponent (years)": "What: years from analysis start to the cash flow. Calc: (t - 0.5) x Delta if mid-period, "
                                 "else t x Delta. Feeds: Discount factor, Sensitivity DCF grid.",
    "NOI": "What: NOI by period. Calc: link to CashFlow Net operating income. Feeds: Terminal NOI, Implied going-in cap.",
    "Reserves": "What: reserves by period. Calc: link to CashFlow Reserves. Feeds: Terminal NOI (if net of reserves).",
    "Cash flow": "What: cash flow by period. Calc: link to CashFlow Cash flow. Feeds: Present value.",
    "Discount factor": "What: present value factor. Calc: (1 + r)^-exponent for t <= N, else 0. Feeds: Present value.",
    "Present value": "What: discounted cash flow. Calc: cash flow x discount factor. Feeds: PV of cash flows.",
    "Discount rate r": "What: discount rate. Calc: link to Assumptions discount_rate. Feeds: discount factors, PV of reversion.",
    "Exit cap rate": "What: terminal cap rate. Calc: link to Assumptions exit cap. Feeds: Gross reversion.",
    "Selling cost": "What: cost of sale at reversion. Calc: link to Assumptions selling_cost_pct. Feeds: Net reversion.",
    "Terminal NOI (forward or final year; net of reserves if configured)": "What: NOI capitalized at exit (NOI_Terminal). "
        "Calc: sum of NOI in the year after the hold (or the last hold year), less reserves if configured. "
        "Feeds: Gross reversion, Sensitivity.",
    "Gross reversion = NOI_term / exit cap": "What: sale price at the end of the hold. Calc: as the label. Feeds: Net reversion.",
    "Net reversion = gross x (1 - selling cost)": "What: sale proceeds after costs. Calc: as the label. Feeds: PV of reversion.",
    "PV of reversion (from end of hold)": "What: present value of the sale. Calc: net reversion x (1 + r)^-(N x Delta). "
                                          "Feeds: DCF value, Terminal share.",
    "PV of cash flows": "What: present value of hold-period cash flows. Calc: sum of Present value. Feeds: DCF value.",
    "DCF value": "What: DCF approach value (Val_DCF). Calc: PV of cash flows + PV of reversion. "
                 "Feeds: Reconciliation dcf, Summary, Checks.",
    "Terminal share": "What: share of value from the sale. Calc: PV of reversion / DCF value. Feeds: Summary.",
    "Implied going-in cap = year-1 NOI / value": "What: first-year NOI yield on the DCF value. Calc: sum of NOI in the first "
        "12 months / DCF value. Feeds: Summary.",
    "Val_DCF": "What: named range for the DCF value. Not produced for this loan.",
    "NOI_Terminal": "What: named range for terminal NOI. Not produced for this loan.",
})

# ---------------------------------------------------------------- InPlaceCap

_add("InPlaceCap", {
    "As-of occupancy = MIN(1, occupied area / quantity)": "What: occupancy today. Calc: MIN(1, leased cohort area / MAX(NRA, "
        "total rent-roll area)). Feeds: recoveries in place, Bridge State 1 occ and rev_occ, Summary.",
    "As-of occupancy (occupied units / units)": "What: occupancy today. Calc: RentRoll occupied units / units. "
        "Feeds: Bridge State 1, Summary.",
    "As-of occupancy": "What: occupancy today. Calc: Inputs base-period occupancy. Feeds: Bridge State 1, Summary.",
    "Revenue: contract_rent": "What: in-place annual contract rent. Calc: sum of RentRoll cohort Annual rent (unit types: "
                              "occupied x in-place rent x 12). Feeds: Rev_ip.",
    "Revenue: other_income_base": "What: base-period other income. Calc: sum of Inputs other income statement amounts. "
                                  "Feeds: Rev_ip, Other income (base period).",
    "Revenue: recoveries": "What: in-place recoveries. Calc: base-year: b x MAX(0, RecOpex_base - Stop_0) x occupancy; net: "
                           "RecOpex_base x occupancy x eff; else 0. Feeds: Rev_ip.",
    "Other income (base period)": "What: other income in place. Calc: link to Revenue: other_income_base. "
                                  "Feeds: Bridge State 1 other and rev_occ.",
    "Rev_ip": "What: in-place revenue. Calc: sum of the Revenue rows. Feeds: Credit loss, Management fee, NOI in place.",
    "Credit loss = cl x Rev_ip": "What: in-place credit loss. Calc: as the label. Feeds: Management fee, NOI in place.",
    "Management fee = phi x (Rev_ip - CL)": "What: in-place management fee. Calc: Opex phi x (revenue - credit loss). "
                                            "Feeds: NOI in place, Bridge State 1 opex.",
    "Fixed base opex (statement)": "What: base-period expenses excluding the fee. Calc: link to Opex base-period fixed opex. "
                                   "Feeds: NOI in place, Bridge State 1 opex.",
    "NOI in place": "What: in-place NOI (NOI_InPlace). Calc: Rev_ip - credit loss - fixed opex - fee. "
                    "Feeds: cap value, Bridge, Sensitivity cap grid, Summary, Checks.",
    "Reserves deducted for cap = reserve rate x reserve quantity (if configured)": "What: reserves taken off before "
        "capitalizing. Calc: as the label when Cap NOI net of reserves = 1, else 0. Feeds: NOI used for cap.",
    "NOI capitalized: latest trailing 12 months (Inputs), else NOI in place": "What: the NOI the direct cap divides "
        "by the cap rate: the most recent trailing-12 NOI as the statement gives it (inferred from partial periods when no "
        "12-month period is that recent); NOI in place only when there is no operating statement. Calc: link to Inputs "
        "Direct cap NOI. Feeds: NOI used for cap, cap value.",
    "NOI used for cap (less reserves if configured)": "What: NOI capitalized. Calc: NOI capitalized - reserves deducted. "
                                                      "Feeds: NOI / cap.",
    "NOI T-12 (cross-check)": "What: trailing 12-month NOI from the statement. Calc: link to Inputs base-period NOI. "
                              "Feeds: NOI in place vs T-12.",
    "NOI in place vs T-12": "What: difference between modeled and reported NOI. Calc: (NOI in place - T-12) / |T-12|. "
                            "Feeds: review only.",
    "Capital deduction (scheduled items in [0, window) months)": "What: near-term capital taken off the cap value. "
        "Calc: sum of capital items with 0 <= months from start < window. Feeds: NOI / cap - deduction.",
    "NOI / cap - deduction (0 if cap <= 0)": "What: raw cap value. Calc: NOI used for cap / cap rate - capital deduction. "
                                             "Feeds: Direct cap value.",
    "Direct cap value (blank = dropped: NOI <= 0 or value <= 0 after deduction)": "What: direct cap approach value "
        "(Val_Cap). Calc: raw value if NOI > 0 and value > 0, else blank. Feeds: Reconciliation cap, Summary, Checks.",
    "Val_Cap": "What: named range for the cap value. Not produced for this loan.",
    "NOI_InPlace": "What: named range for in-place NOI. Not produced for this loan.",
    "Rate_CapInPlace": "What: named range for the in-place cap rate. Not produced for this loan.",
})

# ---------------------------------------------------------------- Indexing

_add("Indexing", {
    "Origination value V0": "What: appraised value at origination. Calc: link to Inputs Appraised value V0. "
                            "Feeds: Indexed value.",
    "Appraisal date d0": "What: appraisal effective date. Calc: link to Inputs. Feeds: first-quarter Weight.",
    "NCREIF cut": "What: NCREIF subindex used (property type / region / CBSA). Calc: engine selection.",
    "Basis / lag quarters": "What: index basis and how many quarters the series lags the as-of date. Calc: engine.",
    "Property count (min over quarters used)": "What: fewest properties in the NCREIF cut across the quarters used. "
                                               "Calc: from the series. Feeds: review only.",
    "Quarter": "What: NCREIF quarter in the indexing window.",
    "Start": "What: first day of the quarter. Feeds: Weight (days in the quarter).",
    "End": "What: last day of the quarter. Feeds: Weight (days in the quarter, first-quarter share after d0).",
    "a_q": "What: quarterly appreciation return. Calc: NCREIF series. Feeds: (1+a)^w.",
    "Income return": "What: quarterly income return. Calc: NCREIF series. Feeds: (1+inc)^w.",
    "Price change": "What: quarterly price change. Calc: NCREIF series. Feeds: informational.",
    "Cap rate": "What: NCREIF cap rate for the quarter. Calc: NCREIF series. Feeds: informational.",
    "Weight": "What: fraction of the quarter in the window. Calc: first: (quarter end - d0) / days; last: (as-of - quarter start "
              "+ 1) / days (1 with a lag); others 1. Feeds: (1+a)^w, (1+inc)^w.",
    "(1+a)^w": "What: appreciation factor for the quarter. Calc: (1 + a_q)^weight. Feeds: Cumulative A.",
    "Cumulative A": "What: running appreciation factor. Calc: previous x (1+a)^w. Feeds: Appreciation factor A.",
    "(1+inc)^w": "What: income factor for the quarter. Calc: (1 + income return)^weight. Feeds: Cumulative I+1.",
    "Cumulative I+1": "What: running income factor. Calc: previous x (1+inc)^w. Feeds: Cumulative income return I.",
    "Appreciation factor A": "What: total appreciation since origination (Idx_A). Calc: last Cumulative A. "
                             "Feeds: Indexed value, Bridge two-step mode, Checks.",
    "Cumulative income return I": "What: total income return since origination. Calc: last Cumulative I+1 - 1. "
                                  "Feeds: informational.",
    "Indexed value V0 x A (market value change only)": "What: index approach value (Val_Index). Calc: V0 x A. "
        "Feeds: Reconciliation index, Summary, Checks.",
    "Idx_A": "What: named range for the appreciation factor. Not produced for this loan.",
    "Val_Index": "What: named range for the index value. Not produced for this loan.",
})

# ---------------------------------------------------------------- Reconciliation

_add("Reconciliation", {
    "Approach": "What: valuation approach (dcf, cap, index).",
    "Value (blank = dropped: value <= 0 or absent)": "What: approach value. Calc: DCF value / In-place cap value / Indexed value; "
        "blank if <= 0. Feeds: Effective confidence, Reconciled value.",
    "Base weight": "What: starting weight of the approach. Calc: input (configuration). Feeds: Final weight.",
    "Confidence": "What: confidence in the approach, 0-1. Calc: MIN(1, MAX(0, pre-engine confidence)). "
                  "Feeds: Effective confidence.",
    "Effective confidence": "What: confidence after dropping missing approaches. Calc: 0 if value blank, else Confidence. "
                            "Feeds: Final weight.",
    "Final weight": "What: weight used. Calc: base weight x effective confidence / SUMPRODUCT(base weights, effective "
                    "confidences). Feeds: Reconciled value, Summary Weight, Sum of weights.",
    "Value if weighted": "What: value of approaches with weight > 0. Calc: value if final weight > 0, else blank. "
                         "Feeds: Dispersion.",
    "dcf": "What: discounted cash flow approach. Calc: Value = DCF value.",
    "cap": "What: in-place direct capitalization approach. Calc: Value = In-place cap value.",
    "index": "What: NCREIF-indexed origination value. Calc: Value = Indexed value.",
    "Reconciled value V = sum w_k V_k": "What: reconciled value (Val_Reconciled). Calc: SUMPRODUCT(final weights, values). "
        "Feeds: Reported value, Bridge V, Summary, Checks.",
    "Dispersion = (max - min of weighted values) / V": "What: spread of the approaches used. Calc: as the label. "
                                                       "Feeds: review only.",
    "Reported value (rounded, H.2 #13)": "What: value rounded for reporting. Calc: ROUND(V, digits at or above) if |V| >= "
        "threshold, else ROUND(V, digits below). Feeds: Summary, Checks.",
    "Sum of weights": "What: total of final weights. Calc: SUM(final weights). Feeds: Checks Weights sum to 1.",
    "Flag code": "What: validation flag that reduced confidence.",
    "Deduction": "What: confidence taken off the approach by this flag (engine; listed for reference).",
    "Val_Reconciled": "What: named range for the reconciled value. Not produced for this loan.",
})

# ---------------------------------------------------------------- Bridge

_add("Bridge", {
    "Argument": "What: driver of the value formula V = (occ x quantity x rev_occ + other - opex) / cap.",
    "State 0 (origination)": "What: driver at origination, from the reviewed appraisal.",
    "State 1 (current)": "What: driver today, from InPlaceCap and the reconciled value.",
    "occ": "What: occupancy. Calc: State 0 = appraised occupancy; State 1 = InPlaceCap As-of occupancy. Feeds: steps 1-5.",
    "rev_occ": "What: rent and recoveries net of vacancy and credit, per occupied unit. Calc: State 0 = appraisal rent + "
               "recoveries net / (occ x qty); State 1 = (Rev_ip - CL - other income) / (occ x qty). Feeds: steps 2-5.",
    "other": "What: other income. Calc: State 0 = appraisal other income (or NOI + opex - rent net); State 1 = InPlaceCap "
             "other income. Feeds: steps 3-5.",
    "opex": "What: operating expenses. Calc: State 0 = appraisal total opex (or rent net + other - NOI); State 1 = fixed base "
            "opex + management fee. Feeds: steps 4-5.",
    "cap": "What: implied cap rate. Calc: State 0 = appraisal NOI / V0; State 1 = NOI in place / reconciled value. "
           "Feeds: steps 1-5.",
    "quantity": "What: SF or units. Calc: State 0 = quantity at origination; State 1 = model quantity. Feeds: steps 1-5.",
    "NCREIF cap-rate change dcap (q0 -> q1)": "What: market cap-rate change between origination and today. "
                                              "Calc: NCREIF series (engine). Feeds: Market cap-rate movement step.",
    "V0": "What: origination value. Calc: link to Inputs Appraised value V0. Feeds: steps, Bridge_Check.",
    "V (reconciled, unrounded)": "What: current value. Calc: link to Reconciliation V. Feeds: closure step, Bridge_Check.",
    "#": "What: step number (fixed order).",
    "Step": "What: driver changed in this step (sequential substitution of State 1 for State 0).",
    "Amount": "What: value change from this step. Calc: value formula after the step - before; the last step is the residual "
              "V - V0 - earlier steps. Feeds: Rounded, Cumulative.",
    "Rounded": "What: step amount rounded to dollars; the last step closes to round(V) - round(V0). Feeds: Bridge_Check.",
    "Cumulative": "What: running total of step amounts. Calc: previous cumulative + amount.",
    "Occupancy": "What: value change from occupancy. Calc: F(occ1, rev0, q0, other0, opex0, cap0) - V0.",
    "Rent and recoveries per occupied unit": "What: value change from rent and recoveries per occupied unit (and quantity). "
                                             "Calc: F with rev1, q1 - previous.",
    "Other income": "What: value change from other income. Calc: F with other1 - previous.",
    "Operating expenses": "What: value change from expenses. Calc: F with opex1 - previous.",
    "Market cap-rate movement": "What: value change from the NCREIF cap-rate move. Calc: F with cap0 + dcap - previous.",
    "Property-specific yield and reconciliation (closure)": "What: remaining change (property yield vs market and "
        "reconciliation). Calc: V - V0 - sum of steps 1-5.",
    "Bridge_Check = sum(rounded) - (round(V) - round(V0))": "What: proof the rounded steps add up. Calc: as the label; must be 0. "
        "Feeds: Checks Bridge check = 0.",
    "Bridge_Check (no bridge: 0)": "What: bridge check when no bridge is produced. Calc: 0. Feeds: Checks.",
})

# ---------------------------------------------------------------- Sensitivity

_add("Sensitivity", {
    "offset": "What: change from the base exit cap (top row) and base discount rate (left column). Calc: input. "
              "Feeds: grid rates.",
    "exit cap ->": "What: exit cap rate per column. Calc: exit cap + offset. Feeds: DCF grid.",
    "NOI change ->": "What: percent change in the NOI capitalized per column. Calc: input. Feeds: cap grid.",
    "Driver": "What: assumption moved in this tornado case.",
    "Case": "What: low or high setting of the driver.",
    "V_dcf": "What: DCF value with the driver moved. Calc: full engine re-run (static).",
    "V": "What: reconciled value with the driver moved. Calc: full engine re-run (static).",
    "Delta V_dcf": "What: change in DCF value vs base. Calc: engine (static).",
    "Delta V": "What: change in reconciled value vs base. Calc: engine (static).",
    "DCF value: discount rate (rows) x exit cap (columns), cash flows held": "What: DCF value grid. Calc: hold-period cash "
        "flows discounted at each rate + terminal NOI / exit cap x (1 - selling cost) discounted from end of hold.",
    "In-place cap value: cap rate (rows) x NOI change (columns)": "What: cap value grid. Calc: (NOI capitalized x (1 + change) - "
        "reserves) / cap - capital deduction; blank if NOI, cap or value <= 0.",
})

# ---------------------------------------------------------------- Checks

_add("Checks", {
    "Check": "What: identity or comparison being tested.",
    "Workbook": "What: value computed in this workbook (for identities: total absolute difference over all periods).",
    "Engine (constant)": "What: value the engine produced, stored as a constant.",
    "Difference": "What: workbook - engine (identities: the workbook value).",
    "Tolerance": "What: largest difference that still passes.",
    "Pass": "What: TRUE when |difference| <= tolerance. Feeds: Checks_AllPass.",
    "Checks_AllPass": "What: TRUE when every check passes. Calc: AND of the Pass column. Feeds: Summary All checks pass.",
    "EGI identity (B.3)": "What: EGI = base rent - free rent + recoveries + other income + power - general vacancy - credit "
                          "loss. Calc: sum of |difference| over periods.",
    "Potential rent = base rent + turnover vacancy": "What: identity check on CashFlow. Calc: sum of |difference| over periods.",
    "Total opex = lines + fee": "What: identity check on CashFlow. Calc: sum of |difference| over periods.",
    "NOI = EGI - total opex": "What: identity check on CashFlow. Calc: sum of |difference| over periods.",
    "Cash flow = NOI - TI - LC - reserves - capital": "What: identity check on CashFlow. Calc: sum of |difference| over periods.",
    "DCF value = PV cash flows + PV reversion": "What: identity check on DCF. Calc: |difference|.",
    "Hold extension = forward-year NOI drop test": "What: the engine's hold extension matches this workbook's NOI. Calc: "
        "|test - Hold extended by|, test = on x forward basis x (last set-hold-year NOI > 0 and the next year's NOI < (1 - limit) x it).",
    "Weights sum to 1": "What: reconciliation weights total 100%. Calc: |Sum of weights - 1|.",
    "Bridge check = 0": "What: bridge steps add up. Calc: |Bridge_Check|.",
    "Every suite is in a cohort": "What: no rent-roll area is left out of the cohorts. Calc: |RentRoll unassigned area|.",
    "Total-expense ratio: fitted pool = RecOpex_base": "What: recovery pool matches the one the ratio was fitted on. "
        "Calc: |Recoveries proxy basis|.",
    "Rule": "What: validation rule code.",
    "Severity": "What: fail, warn or info. Feeds: Summary flag counts.",
    "Message": "What: description of the issue.",
    "Field": "What: input field the flag is about.",
    "Observed": "What: value that triggered the flag.",
    "Threshold": "What: limit the observed value was compared with.",
    "Approach": "What: valuation approach the flag affects (confidence deduction), if any.",
    "Source file": "What: document the flagged value came from.",
    "Locator": "What: location in the source document.",
})

# ---------------------------------------------------------------- Provenance

_add("Provenance", {
    "Field": "What: path of the input value in the engine input.",
    "Value": "What: value used.",
    "Source type": "What: where the value came from (document, library, override, default).",
    "File": "What: source document.",
    "Locator": "What: page / sheet / cell in the source document.",
    "SHA-256": "What: hash of the source file, to prove which version was read.",
    "Extracted by": "What: how the value was extracted (MetIQ, analyst, library ...).",
    "AI extracted": "What: yes when MetIQ extracted the value.",
    "Resolution level": "What: how specific the library match was.",
    "Unit": "What: unit of the value.",
    "Mapping id": "What: id of the label-to-field mapping applied to the extracted value.",
    "Mapping version": "What: version of that mapping.",
    "AI run": "What: id of the MetIQ run that extracted the value.",
    "Reviewed by": "What: reviewer who confirmed the value.",
    "Reviewed at": "What: when the value was reviewed.",
    "Note": "What: reviewer or extraction note.",
    "Raw text": "What: text as it appears in the source document.",
})

# ---------------------------------------------------------------- prefix notes (labels with a loan-specific part)

PREFIX_NOTES: list[tuple[str, str, str]] = [
    ("Inputs", "Recoveries (run setting)", "What: how recoveries are projected. modeled: the recovery structure and "
                                           "calibration from the documents; trailing-12 ratio: recoveries / operating "
                                           "expenses excluding the fee of the trailing 12 months on every expense line. "
                                           "Calc: run setting. Feeds: Recoveries."),
    ("Inputs", "Direct cap NOI: ", "What: the trailing-12 NOI the direct cap capitalizes, and where it comes from (the "
                                   "latest statement period, stated or inferred). Calc: from the documents. Feeds: "
                                   "InPlaceCap NOI capitalized."),
    ("Inputs", "Opex: ", "What: annual expense line from the base statement, unrestated. Calc: from the documents. "
                         "Feeds: Opex Statement $ and Base (year-1 level), base-period pools."),
    ("Inputs", "Other income: ", "What: annual other income line from the base statement. Calc: from the documents. "
                                 "Feeds: Opex other income lines, CashFlow other income, InPlaceCap other_income_base."),
    ("Inputs", "  restatement gap months (", "What: months between the base period and the projection start. Calc: input. "
                                             "Feeds: Opex Base (year-1 level) = statement x (1 + g)^(gap / 12)."),
    ("Assumptions", "rate g_y (falls back to ", "What: this series has no schedule of its own and uses another series' rates. "
                                                "Calc: link to that series' rate row. Feeds: G by year."),
    ("Assumptions", "renewal_probability (anchor_renewal_probability", "What: anchor renewal probability (retail / mall). "
        "Calc: library extra. Feeds: Rollover Renewal p for the anchor unit type."),
    ("Opex", "Management fee rate phi", "What: management fee as a share of EGI. Calc: first fee line % of EGI, else "
                                        "mgmt_fee_pct (and not below the floor if given). Feeds: Opex management fee, "
                                        "InPlaceCap management fee."),
    ("Recoveries", "Power cost = base x Delta x G(", "What: projected power cost for reimbursement. Calc: power base x Delta x "
                                                     "growth index x SF ratio. Feeds: Power reimbursement."),
    ("Recoveries", "Recoveries (", "What: recoveries for a structure with none modeled here. Calc: 0. "
                                   "Feeds: CashFlow Recoveries."),
    ("CashFlow", "Other income: ", "What: other income line. Calc: statement lines: base (year-1 level) x Delta x G(key, t); "
                                   "unit types: ancillary / care = % of base rent, community fees = fee x units x occ x "
                                   "turnover x Delta, RUBS from Recoveries. Feeds: EGI, vacancy Basis."),
    ("InPlaceCap", "Cap rate (source: ", "What: cap rate for the in-place direct cap (Rate_CapInPlace). Calc: library "
                                         "going_in_cap_rate, or the stated source. Feeds: NOI / cap, Sensitivity cap grid, "
                                         "Summary."),
    ("InPlaceCap", "Revenue: ", "What: component of in-place revenue. Calc: engine value (static) for components without a "
                                "formula. Feeds: Rev_ip."),
    ("Checks", "Workbook vs engine: ", "What: workbook formula result compared with the engine value. "
                                       "Calc: workbook - engine within tolerance. Feeds: Checks_AllPass."),
    ("Summary", "Flags: ", "What: count of validation flags with this severity. Calc: count in Checks Severity column."),
    ("Indexing", "Skipped incomplete NCREIF cut", "What: a more specific NCREIF cut was skipped because it is missing quarters."),
    ("Indexing", "Configured basis", "What: configured index basis not in the series; the basis above is used instead."),
]


# ---------------------------------------------------------------- appraisal MLA profiles (leasing_terms_from_appraisal)

_add("RentRoll", {
    "MLA profile": "What: the appraisal leasing profile this suite's leasing terms come from (blank: the unit type's "
                   "library terms). Calc: the MLA match (MetIQ, suite to profile). Feeds: the cohort split (|m:{profile}) "
                   "and the profile's lp.* terms on Assumptions.",
    "Match basis": "What: how the profile was matched to the suite (named suite, tenant, floor, size band, space type, "
                   "inferred, or the space-type average). Calc: this suite's own match status (MetIQ's match read, or the "
                   "exact suite-id / space-type join); \"Average mode\" when the loan is valued in average mode. "
                   "Feeds: display and the review of the cohort split.",
})
_add("Rollover", {
    "MLA profile": "What: the appraisal leasing profile whose parameters this generation uses (blank: library). "
                   "Calc: the cohort's profile; every generation of a profiled cohort uses it. Feeds: Renewal p, downtime, "
                   "term, free rent, TI, LC, market rent and escalation of this row.",
})
PREFIX_NOTES.extend([
    ("Assumptions", "Profile ", "What: an appraisal MLA leasing profile (its label, base unit type, scope, match basis, "
                                "suites and printed page). Calc: the appraisal read (MetIQ), with the terms laid over the "
                                "base unit type's library row. Feeds: the lp.* leasing terms below and the cohorts it matches."),
    ("Summary", "Reconciled value by the other MLA mode", "What: the reconciled value with the other appraisal MLA mode "
                                                           "(by suite or average), from a second engine run. Calc: static, not a "
                                                           "formula. Feeds: the cross-check only; it does not enter the value."),
    ("Summary", "Difference vs this run's MLA mode", "What: other mode's value less this run's, over this run's. Calc: static. "
                                                     "Feeds: the warning when it exceeds the configured percentage (V-IN-58)."),
])


def note_for(sheet: str, text: str) -> str | None:
    """The note for a label on ``sheet``: exact match, else the first prefix match, else None."""
    if not isinstance(text, str):
        return None
    hit = NOTES.get((sheet, text))
    if hit is not None:
        return hit
    for sh, prefix, note in PREFIX_NOTES:
        if sh == sheet and text.startswith(prefix):
            return note
    return None


__all__ = ["NOTES", "PREFIX_NOTES", "note_for"]


# ---------------------------------------------------------------- loan tabs (plan 5.1; built only with a schedule)

_add("Loan", {
    "Opening balance": "What: funded balance at the start of the schedule. Calc: input from the terms (schedule opening). "
                       "Feeds: the level payment, the first begin balance, the aligned end balance.",
    "First payment date": "What: first due date. Calc: input from the terms. Feeds: due dates, EDATE(first, (k-1) x m).",
    "Note rate": "What: fixed note rate. Calc: input from the terms. Feeds: interest on every row.",
    "Day count": "What: accrual convention (thirty_360, actual_360, actual_365f, actual_actual). Feeds: year fraction on "
                 "LoanSchedule.",
    "Months per period": "What: months between payments. Calc: input. Feeds: due dates, sizing rate, aligned grid check.",
    "Amortization periods": "What: periods in the amortization term. Calc: amortization months / months per period. "
                            "Feeds: the level payment.",
    "Interest-only through period": "What: last period of the leading interest-only run (0 when none). Feeds: the IO "
                                    "flag on LoanSchedule.",
    "Interest only throughout": "What: 1 when the whole loan is interest-only. Feeds: the IO flag and payment blank.",
    "Payment sizing": "What: how the level payment is sized (thirty_360, actual_365_360, stated). Feeds: periodic rate.",
    "Round payment to cents": "What: 1 when the payment is rounded to cents (ROUND 2). Feeds: the level payment.",
    "Stated payment": "What: payment written in the loan documents when sizing is stated. Feeds: the level payment.",
    "Periodic rate for sizing": "What: rate per payment period used to size the payment. "
                                "Calc: note rate x (365/360 when sized actual) x months / 12. Feeds: the level payment.",
    "Level payment": "What: level payment of the amortizing rows. Calc: B r / (1 - (1 + r)^-n), ROUND 2 when rounded; "
                     "blank for interest-only. Feeds: principal on every amortizing row, Loan payment.",
    "Loan payment": "What: the level payment, named Loan_Payment. Feeds: the Loan_Payment named range and the headline.",
    "Balloon at maturity": "What: principal still due at maturity, named Loan_Balloon. Calc: sum of the balloon column.",
    "Total interest": "What: interest over the schedule. Calc: sum of the interest column.",
    "Maturity date": "What: due date of the last row. Calc: due date of the final row.",
    "End balance after last period": "What: balance after the final row, named Loan_EndBalance. Must be zero: "
                                     "a Checks row tests it.",
    "Analysis start": "What: first day of the DCF grid. Calc: input (analysis start of the valuation).",
    "Grid months per period": "What: months per DCF grid period. Calc: input from the frequency.",
    "Horizon end (grid)": "What: end of the DCF grid. Calc: EDATE(analysis start, K x months per period).",
    "Period start": "What: first day of the grid period. Calc: EDATE(analysis start, (t - 1) x m). Feeds: aligned block.",
    "Period end": "What: first day after the grid period. Calc: EDATE(analysis start, t x m). Feeds: aligned block.",
    "Debt service": "What: loan payments attributed to the grid period. Calc: SUMPRODUCT of payments whose attribution "
                    "date (accrual end - 1) is in the period. Feeds: the Loan debt service total and the Checks row.",
    "Interest": "What: interest attributed to the grid period. Calc: as Debt service. Feeds: display.",
    "Principal": "What: principal attributed to the grid period. Calc: as Debt service. Feeds: the end balance.",
    "End balance": "What: balance at the end of the grid period. Calc: opening - SUMPRODUCT of principal plus balloon "
                   "attributed up to the period end.",
    "Loan debt service": "What: total loan payments inside the grid, named Loan_DebtService. Calc: sum of the aligned "
                         "debt service.",
    "Reserved: coverage": "What: placeholder for coverage (plan section 7). Not calculated yet.",
})

_add("LoanSchedule", {
    "Period k": "What: loan period number. Feeds: every row formula.",
    "Due date": "What: due date. Calc: EDATE(first payment date, (k - 1) x months per period). Feeds: accrual, "
                "maturity.",
    "Accrual start": "What: first day of the interest accrual. Calc: opening date (row 1) or the previous due date.",
    "Accrual end": "What: last day of the accrual (the due date, on the unadjusted calendar).",
    "Days": "What: actual days in the accrual. Calc: accrual end - accrual start (serial difference).",
    "Full period": "What: 1 when the accrual is one whole payment period (30/360 then uses months / 12). "
                   "Calc: accrual start equals EDATE(accrual end, -months).",
    "Days 30/360": "What: days on the 30/360 (US) basis. Calc: DAY, MONTH and YEAR of both dates with the 31st rules.",
    "Year fraction": "What: year fraction of the accrual for the day count. Feeds: interest.",
    "Rate": "What: note rate of the row. Feeds: interest.",
    "Begin balance": "What: balance at the start of the row. Calc: opening balance (row 1) or the previous end balance.",
    "IO period": "What: 1 when the row is interest-only. Feeds: principal.",
    "Interest": "What: interest of the row. Calc: begin balance x rate x year fraction. Feeds: payment, aligned block.",
    "Principal": "What: principal of the row. Calc: 0 when interest-only, else MIN(begin, MAX(0, payment - interest)).",
    "Balloon": "What: balance due at maturity on the final row. Calc: begin - principal on the final row, else 0.",
    "Payment": "What: cash paid on the row. Calc: interest + principal + balloon. Feeds: debt service.",
    "End balance": "What: balance after the row. Calc: begin - principal - balloon. Feeds: next row's begin balance.",
    "Attribution date": "What: date that places the row in a DCF grid period. Calc: accrual end - 1.",
})

_add("Loan", {
    "First accrual start": "What: accrual start of the first schedule row (the funding date, or the previous due date "
                           "when the balance is mid-period). Calc: input from the calendar. Feeds: LoanSchedule row 1.",
    "Effective maturity": "What: contractual maturity after any exercised extension. Calc: input from the terms. Feeds: "
                          "the last due date (capped here) and the maturity summary.",
    "Accrual index of first row": "What: payment period number of the first schedule row on the due-date calendar. "
                                  "Calc: input from the calendar. Feeds: due dates and grid dates.",
    "Periods elapsed before first row": "What: amortizing periods before the first row, which sets the remaining term "
                                        "for the payment. Calc: input from the calendar and the interest-only periods.",
    "Interest-only through period": "What: last period on the calendar that is interest-only. Calc: input from the "
                                    "terms. Feeds: the IO flag on LoanSchedule.",
    "Amortization": "What: principal pattern (level_payment, interest_only, fixed_principal, table). Feeds: principal.",
    "Original balance": "What: original balance; sizes the payment of a loan already amortizing. Feeds: the first payment.",
    "Original balance given": "What: 1 when an original balance is on the terms. Feeds: the first payment rule.",
    "Recast on rate step": "What: 1 when the payment is re-sized on a rate change. Feeds: LoanSchedule level payment.",
    "Fixed principal per period": "What: principal per period of a fixed-principal loan. Feeds: principal.",
    "First step": "What: effective date of the first rate step (far future when none). Feeds: stepped flag.",
    "Payment for the first amortizing period": "What: payment of the first amortizing row. Calc: sum of the first-row "
                                               "flags times the payment column. Feeds: Loan payment.",
    "Principal table (engine order: principal, then payment, then balance)": "What: explicit principal table, one line "
        "per due date. Feeds: principal on the matching row.",
})

_add("LoanSchedule", {
    "Accrual index": "What: payment period number on the due-date calendar. Calc: first accrual index + k - 1.",
    "Grid due": "What: unadjusted due date of the period. Calc: EDATE(first payment date, (index - 1) x months).",
    "Previous grid": "What: unadjusted due date of the period before. Feeds: the full-period flag.",
    "Periods elapsed": "What: amortizing periods before this row. Feeds: the remaining term for the payment.",
    "Stepped": "What: 1 when a rate step is effective at the accrual start. Feeds: the first-payment rule.",
    "Level payment": "What: the payment in force on the row. Calc: sized on the first amortizing row, then carried; "
                     "re-sized on a rate change when recast is on.",
    "First amortizing": "What: 1 on the first row that amortizes. Feeds: Loan payment.",
})

_add("Loan", {
    "Index": "What: the floating index (term SOFR 1m or 3m, SOFR compounded or 30-day average, Prime proxy, or the "
             "all-in proxy). Feeds: the index rate on LoanSchedule.",
    "Index floor": "What: floor on the index before the spread (none when shown as -999). Calc: a floor of the index, "
                   "not of the all-in rate (plan 3.4). Feeds: the rate on each row.",
    "All-in floor": "What: floor on the rate after the spread (none when shown as -999). Feeds: the rate on each row.",
    "Rate cap": "What: loan rate cap after the spread (none when shown as 999). A cap written into the loan; a hedge "
                "does not change the rate. Feeds: the rate on each row.",
    "Spread (base)": "What: spread before any spread step. For Prime: the Prime proxy spread (given, or current Prime "
                     "less the 1-month forward at the curve date). Feeds: the spread on each row.",
    "Reset periods": "What: how many schedule periods one reset covers (reset months over the payment months, at least "
                     "one). Feeds: the reset flag on LoanSchedule.",
    "Lookback days": "What: days the rate window is read back from the accrual start. Feeds: the index on each reset.",
    "Assumed amortization rate": "What: rate that fixes the principal of an assumed-rate floater (the first amortizing "
                                 "row's rate when not given). Feeds: the principal schedule.",
    "Assumed-rate level payment (principal basis)": "What: level payment at the assumed rate on the opening balance over "
        "the periods left at the first amortizing row. Calc: principal of period i = (this payment - rate x opening "
        "balance) x (1 + rate)^i. Feeds: principal on assumed-rate floaters.",
})

_add("LoanSchedule", {
    "Index rate": "What: index value from the curve for the reset this row holds from. An input with its source "
                  "(the curve), not a formula: the curve is not on the sheet. Feeds: the rate.",
    "Spread": "What: spread for the row: the latest spread step effective on or before the accrual start, else the base "
              "spread. Feeds: the rate.",
    "Reset": "What: 1 on a row that starts a new rate reset. Calc: the period number less one, modulo the reset periods, "
             "is zero. Feeds: re-sizing of the payment on a recast floater.",
    "Amortizing count": "What: number of amortizing rows up to this one. The first amortizing row is where it reads 1. "
                        "Feeds: the first-payment flag and the assumed-rate principal.",
})



# ---------------------------------------------------------------- value benchmark block (Reconciliation tab)

_add("Reconciliation", {
    "Quantity (NRA in SF, or unit count)": "What: the property's square feet (per-SF cells) or units (per-unit cells) the "
        "benchmark is multiplied by. Calc: input, from property.yaml (nra_sf or unit_count). Feeds: every benchmark "
        "dollar figure and the DCF per quantity.",
    "Mean value per quantity (cell)": "What: NCREIF equal-weighted mean of value per SF or unit in the cell. Calc: input "
        "(NCREIF vintage). Feeds: plain moments only (mu and raw sigma).",
    "Standard deviation per quantity (cell)": "What: NCREIF standard deviation of value per SF or unit in the cell. "
        "Calc: input (NCREIF vintage). Feeds: raw sigma (plain moments).",
    "sigma used = MIN(MAX(raw sigma, floor), cap)": "What: spread of the lognormal range, kept between the floor and the "
        "cap so a thin or tight cell does not give a falsely narrow range. Calc: MIN(MAX(raw, floor), cap). Feeds: every "
        "percentile and the DCF percentile.",
    "P10 per quantity": "What: 10th percentile of value per SF or unit. Calc: EXP(mu + z10 x sigma). Feeds: Low (P10) in "
        "dollars and the V-EN-21 test.",
    "P50 (median) per quantity = EXP(mu)": "What: median value per SF or unit of the cell. Calc: EXP(mu). Feeds: "
        "Benchmark value (median) in dollars and the ratio.",
    "P90 per quantity": "What: 90th percentile of value per SF or unit. Calc: EXP(mu + z90 x sigma). Feeds: High (P90) in "
        "dollars and the V-EN-21 test.",
    "Benchmark value (median) in dollars": "What: NCREIF median value of the property. Calc: P50 per quantity x quantity. "
        "Feeds: the ratio and the reconciled ratio. Not part of the reconciled value.",
    "DCF / benchmark median (ratio)": "What: DCF value over the benchmark median. Calc: DCF value / Benchmark value. Feeds: "
        "the Summary line and the Checks line (workbook against engine).",
    "DCF percentile in the cell = NORM.S.DIST((LN(DCF per quantity) - mu) / sigma); 0 when DCF per quantity is not positive":
        "What: where the DCF value sits in the "
        "NCREIF distribution of the cell (0 to 1). Calc: NORM.S.DIST((LN(DCF per quantity) - mu) / sigma, TRUE). Feeds: "
        "the Summary line and the page.",
    "Position against P10 to P90": "What: below, inside or above the P10 to P90 range. Calc: IF(DCF < P10 dollars, "
        "below, IF(DCF > P90 dollars, above, inside)). Feeds: V-EN-21.",
    "V-EN-21 result (warn when outside P10 to P90)": "What: the cross-check result. Calc: pass when inside, warn "
        "otherwise. Feeds: the flags output and the page only; status, confidence and the review gate do not change.",
})
