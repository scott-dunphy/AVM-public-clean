"""Cell comments for ``prepared_inputs.xlsx`` (2026-11-21, user: "in all the excel outputs can we add comments to
the different headers for calculations explaining what the field is and what the calculation does and what it
feeds").  Keyed by (sheet, header or figure label) exactly as ``collateral_workbook`` writes them."""

from __future__ import annotations

_RR = "Rent roll"
_SRC = "Rent roll source"
_OPS = "Operations"
_TTM = "TTM build"
_APP = "Appraisal extract"
_TIE = "Tie-out"

PREP_NOTES: dict[tuple[str, str], str] = {
    # ---- Rent roll (prepared rows, written to batches/<b>/rent_roll/<loan>.csv)
    (_RR, "suite_id"): "What: the suite or unit id as printed on the rent roll. Calc: from the document (MetIQ). "
                       "Feeds: one cohort per row in the valuation (RentRoll and Rollover tabs).",
    (_RR, "tenant_name"): "What: tenant as printed; VACANT for an empty suite. Calc: from the document. Feeds: "
                          "occupied vs vacant (occupancy, in-place rent, lease-up).",
    (_RR, "area_sf"): "What: the suite's rentable square feet. Calc: from the document. Feeds: occupancy (occupied "
                      "area / NRA), rent per SF, and the NRA itself when the roll lists more area than property.yaml.",
    (_RR, "rent_psf"): "What: the contract rent in the unit named by rent_basis. Calc: from the document; the "
                       "engine annualizes it (psf_year x area, total_month x 12). Feeds: in-place contract rent "
                       "(InPlaceCap) and year-1 rent in the cash flow.",
    (_RR, "rent_basis"): "What: the unit rent_psf is quoted in (psf_year, psf_month, total_month, total_year, "
                         "unit_month). Calc: from the document. Feeds: annualizing rent_psf.",
    (_RR, "lease_start"): "What: lease commencement. Calc: from the document. Feeds: rent steps and free-rent "
                          "timing; a start after the as-of date is signed-not-commenced (V-IN-09).",
    (_RR, "lease_exp"): "What: lease expiration. Calc: from the document. Feeds: rollover timing in the cash flow "
                        "(renewal vs downtime, TI and leasing commissions); expired with tenant in place = MTM.",
    (_RR, "unit_type"): "What: the space type (office, retail, storage, ...). Calc: MetIQ's read of the roll. "
                        "Feeds: which market rent, downtime, TI and leasing assumptions the suite uses.",
    (_RR, "unit_count"): "What: units the row stands for (unit-mix rows). Calc: from the document. Feeds: unit "
                         "count and occupancy for apartments, storage and seniors.",
    (_RR, "occupied_units"): "What: occupied units of the row. Calc: from the document. Feeds: physical occupancy "
                             "for unit-based types.",
    (_RR, "market_rent"): "What: market rent printed on the roll (if any). Calc: from the document. Feeds: market "
                          "rent for the suite when the library has none.",
    (_RR, "capacity_kw"): "What: contracted power in kW (data centers). Calc: from the document. Feeds: a kW-priced "
                          "data center's quantity.",
    (_RR, "recovery_type"): "What: how the lease recovers expenses (gross, base_year, nnn, ...). Calc: MetIQ's read. "
                            "Feeds: recoveries per suite (Recoveries tab).",
    (_RR, "escalation_pct"): "What: annual rent step. Calc: from the document; blank = library default (V-IN-14). "
                             "Feeds: contract rent growth until expiry.",
    (_RR, "free_rent_months"): "What: free months remaining. Calc: from the document. Feeds: rent abatement in the "
                               "first months of the cash flow.",
    (_RR, "renewal_prob"): "What: chance the tenant renews. Calc: from the document; blank = library default. "
                           "Feeds: rollover blend of renewal and new-lease terms.",
    # ---- Rent roll source (parsed rows + figures)
    (_SRC, "row_no"): "What: the row's position in the source document. Calc: from the read. Feeds: traceability.",
    (_SRC, "status"): "What: occupied / vacant / non-revenue as read. Calc: MetIQ. Feeds: occupied_units and the "
                      "in-place rent sums below.",
    (_SRC, "inplace_monthly"): "What: monthly contract rent of an occupied row. Calc: stated monthly rent, else "
                               "annual / 12; 0 when vacant. Feeds: inplace_rent_monthly, loss_to_lease.",
    (_SRC, "inplace_annual"): "What: annual contract rent of an occupied row. Calc: stated annual rent, else monthly "
                              "x 12. Feeds: inplace_rent_annual and the rent roll vs statement tie-out.",
    (_SRC, "market_monthly"): "What: market rent per unit per month, if the roll prints it. Calc: from the document. "
                              "Feeds: market_rent_monthly, loss_to_lease, vacancy_at_market.",
    (_SRC, "loss_to_lease_monthly"): "What: market minus contract rent of an occupied row. Calc: =IF(occupied and "
                                     "market given, market_monthly - inplace_monthly, 0). Feeds: loss_to_lease.",
    (_SRC, "units"): "What: units the row stands for (1 for a suite). Calc: from the read. Feeds: unit_count and "
                     "the units-weighted sums.",
    (_SRC, "occupied_units"): "What: occupied units of the row. Calc: from the read. Feeds: occupied_count, "
                              "occupancy_pct and every in-place sum (SUMPRODUCT weights).",
    (_SRC, "vacant_market_total"): "What: market rent of the row's vacant units. Calc: market_monthly x (units - "
                                   "occupied_units), or the roll's own figure. Feeds: vacancy_at_market.",
    (_SRC, "other_charges_monthly"): "What: other recurring charges (parking, pet, storage fees) on the row. Calc: "
                                     "from the document. Feeds: total_charges_monthly only (not base rent).",
    (_SRC, "unit_count"): "What: units on the roll. Calc: SUM(units) plus non-revenue and other units the roll "
                          "counts. Feeds: occupancy_pct and the stated-vs-recomputed tie-out.",
    (_SRC, "total_sf"): "What: total area on the roll. Calc: SUMPRODUCT(area_sf, units). Feeds: tie-out of the roll's "
                        "printed total and the NRA the valuation uses when larger than property.yaml's.",
    (_SRC, "occupied_count"): "What: occupied units. Calc: SUM(occupied_units). Feeds: occupancy_pct.",
    (_SRC, "occupancy_pct"): "What: physical occupancy by units. Calc: occupied_count / unit_count. Feeds: the "
                             "tie-out against the roll's printed occupancy (an SF-based print can differ).",
    (_SRC, "inplace_rent_monthly"): "What: monthly contract rent of occupied rows. Calc: SUMPRODUCT(inplace_monthly, "
                                    "occupied_units). Feeds: tie-out of the roll's total.",
    (_SRC, "inplace_rent_annual"): "What: annual contract rent of occupied rows. Calc: SUMPRODUCT(inplace_annual, "
                                   "occupied_units). Feeds: rent roll vs statement base-rent tie-out.",
    (_SRC, "market_rent_monthly"): "What: monthly market rent of all units. Calc: SUMPRODUCT(market_monthly, units). "
                                   "Feeds: gross_potential_rent_annual.",
    (_SRC, "loss_to_lease"): "What: monthly market minus contract rent on occupied rows. Calc: SUMPRODUCT("
                             "loss_to_lease_monthly, occupied_units). Feeds: loss_to_lease_annual.",
    (_SRC, "vacancy_at_market"): "What: monthly market rent of vacant units. Calc: SUM(vacant_market_total). Feeds: "
                                 "vacancy_at_market_annual.",
    (_SRC, "total_charges_monthly"): "What: contract rent plus other charges of occupied rows. Calc: in-place rent + "
                                     "SUMPRODUCT(other_charges_monthly, occupied_units). Feeds: tie-out of a roll "
                                     "whose total includes charges.",
    (_SRC, "non_revenue_count"): "What: models, offices and down units the roll lists. Calc: from the read. Feeds: "
                                 "unit_count (counted, but no rent).",
    (_SRC, "other_units_count"): "What: non-primary units left out (e.g. commercial units in an apartment roll). "
                                 "Calc: from the read. Feeds: unit_count tie-out only.",
    (_SRC, "gross_potential_rent_annual"): "What: annual rent at market for every unit. Calc: market_rent_monthly x "
                                           "12. Feeds: rent roll vs statement GPR tie-out.",
    (_SRC, "loss_to_lease_annual"): "What: annual loss to lease. Calc: loss_to_lease x 12. Feeds: rent roll vs "
                                    "statement tie-out.",
    (_SRC, "vacancy_at_market_annual"): "What: annual market rent of vacant units. Calc: vacancy_at_market x 12. "
                                        "Feeds: rent roll vs statement vacancy tie-out.",
    # ---- Operations (written to batches/<b>/operations/<loan>.csv)
    (_OPS, "period_start"): "What: first day of the base period. Calc: the trailing-12-month window (TTM build). "
                            "Feeds: base-period dating of every line.",
    (_OPS, "period_end"): "What: last day of the base period. Calc: TTM build. Feeds: growth from the base period "
                          "to the analysis start.",
    (_OPS, "period_type"): "What: actual / budget / pro forma. Calc: MetIQ's read of the column. Feeds: only actual "
                           "periods are used for the base year.",
    (_OPS, "line_code"): "What: the canonical account (base_rent, other_income, real_estate_taxes, ...). Calc: "
                         "MetIQ codes each printed line; rent for any leased space is base_rent. Feeds: Opex, "
                         "Recoveries and other income in the cash flow; below-NOI codes are left out.",
    (_OPS, "line_label"): "What: the printed line label(s) combined into this code. Calc: from the document. Feeds: "
                          "traceability only.",
    (_OPS, "section"): "What: revenue / opex / subtotal / below NOI. Calc: from the line code. Feeds: egi_factor and "
                       "the recomputed totals.",
    (_OPS, "amount"): "What: the base-period dollars for the line. Calc: TTM build SUMPRODUCT of the statement "
                      "columns. Feeds: base-year opex lines (Opex tab), other income (CashFlow), recovery "
                      "calibration and T-12 NOI (InPlaceCap check).",
    (_OPS, "recoverable"): "What: whether the statement marks the line as recovered from tenants. Calc: MetIQ. "
                           "Feeds: recoverable opex pool (Recoveries tab).",
    (_OPS, "occupancy_pct"): "What: occupancy the statement reports for the period. Calc: from the document. Feeds: "
                             "recovery calibration (statement occupancy vs rent roll).",
    (_OPS, "egi_factor"): "What: sign of the line in EGI. Calc: +1 revenue, -1 vacancy/credit loss/concessions, 0 "
                          "subtotals and opex. Feeds: the recomputed egi below.",
    (_OPS, "egi"): "What: effective gross income recomputed from the lines. Calc: SUMPRODUCT(amount, egi_factor). "
                   "Feeds: V-IN-20 tie to the printed EGI.",
    (_OPS, "total_opex"): "What: operating expenses recomputed. Calc: SUMIFS(amount, section=opex, code<>total_opex). "
                          "Feeds: V-IN-20 tie to the printed total.",
    (_OPS, "noi"): "What: NOI recomputed. Calc: egi - total_opex lines. Feeds: V-IN-20 tie to the printed NOI and "
                   "the T-12 NOI the valuation compares with in-place NOI (V-EN-06).",
    # ---- TTM build
    (_TTM, "Line code"): "What: canonical account. Calc: MetIQ's coding of each statement line. Feeds: Operations.",
    (_TTM, "Label"): "What: the printed label. Calc: from the statements. Feeds: traceability.",
    (_TTM, "coefficient"): "What: weight of each statement column in the trailing 12 months. Calc: chain = 1 each; "
                           "ytd_swap = YTD + prior year - prior YTD; blended / annualized scale partial years. "
                           "Feeds: Trailing 12 months.",
    (_TTM, "Trailing 12 months"): "What: the line's 12-month base-period amount. Calc: SUMPRODUCT(coefficients, "
                                  "columns). Feeds: Operations amount.",
    # ---- Appraisal extract
    (_APP, "Field"): "What: appraisal field (value, cap rate, NOI, date, ...). Feeds: index approach (value x NCREIF "
                     "change since the effective date) and the value bridge.",
    (_APP, "Value"): "What: the figure MetIQ read. Calc: from the appraisal pages. Feeds: Indexing and Bridge tabs. "
                     "A required field missing keeps the extract a draft, which drops index and bridge (V-APP-01).",
    (_APP, "Source locator"): "What: page the figure was read from. Feeds: review.",
    (_APP, "Quote / placeholder text"): "What: the words on the page, or why a placeholder was used. Feeds: review.",
    # ---- Tie-out
    (_TIE, "Stated"): "What: the figure the document prints. Calc: from the document. Feeds: Difference.",
    (_TIE, "Recomputed"): "What: the same figure recomputed from the rows (a live formula where possible). Feeds: "
                          "Difference.",
    (_TIE, "Difference"): "What: stated minus recomputed. Calc: =Stated-Recomputed. Feeds: Ties.",
    (_TIE, "Tolerance"): "What: allowed relative gap. Calc: per check (0 = exact to the dollar). Feeds: Ties.",
    (_TIE, "Ties"): "What: whether the figure ties. Calc: |Difference| <= Tolerance x |base| (+$0.50). Feeds: a "
                    "warning on the Warnings sheet when FALSE.",
}


def prep_note(sheet: str, text: object) -> str | None:
    return PREP_NOTES.get((sheet, text)) if isinstance(text, str) else None


__all__ = ["PREP_NOTES", "prep_note"]
