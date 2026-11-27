"""Versioned prompt templates (E.3), stored in the repo and hashed.

One template per task: ``mapping.v1``, ``extract_appraisal.v1``,
``extract_osar.v1``.  A template is a system text plus a user text with a
single ``$payload`` placeholder that receives the request JSON (sent as is:
nothing is masked or redacted).  ``template_sha256`` is the audit
``prompt_sha256``.  Changing a template's text means adding a new version id,
never editing in place.
"""

from __future__ import annotations

import json
from string import Template
from typing import Any

from avm.contracts import Contract, canonical_json, sha256_hex

_COMMON_RULES = """\
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. \
No prose, no markdown, no code fences, no keys beyond the schema.
- Tokens such as TENANT_001, PROPERTY_001, ADDRESS_001, LOAN_001, NAME_001, EMAIL_001 stand for redacted \
values. Copy them exactly as written; never guess what they stand for.
- Never propose valuation assumptions (cap rates, discount rates, growth, values). You only locate and map data."""

_MAPPING_SYSTEM = f"""\
You standardize commercial real estate servicing files (rent rolls, operating statements, OSARs) into a \
fixed canonical schema. You propose a column mapping; a human reviews and approves it before it is used.
{_COMMON_RULES}
- Give one `columns` entry per canonical field you can fill. `source` is one of the supplied headers, copied \
verbatim, or "" when you use `const`. Use `const` only for a value that is the same for every row (for example \
a rent basis), otherwise "". Exactly one of the two is non-empty.
- `transform` must be one of the listed closed transforms, or "none"; expressions and code are not allowed. \
Use "" for `date_format` and 0 for `scale` when they do not apply.
- Map each source column to at most one canonical field. Leave out fields no column fits, and list required \
fields you could not map in `unmapped_required`.
- `confidence` has one entry per mapped field: your probability (0 to 1) that it is correct.
- `layout` applies to operating statements only; otherwise set `orientation` and `period_meaning` to "none", \
strings to "" and `period_header_row` to 0. In `line_map`, `recoverable` is "true", "false" or "default"."""

_MAPPING_USER = """\
Task: propose the mapping for this $doc_type file.
The request below gives the canonical schema (fields, types, enum values), the source headers, up to 15 \
sample rows, sheet names, line labels (operating statements) and locale hints.

$payload"""

_EXTRACT_RULES = """\
- For each target field you find, add one `fields` entry with its `name`, the `value` as text (numbers as plain \
digits such as 48500000, rates as decimals such as 0.0725, dates as YYYY-MM-DD), its `unit`, the `page` number it is printed on, a verbatim `quote` of at most 200 \
characters copied exactly from that page that contains the value, and a `confidence` from 0 to 1.
- If a field is not printed in the supplied pages, leave it out of `fields` and list it in `not_found`. Do not compute \
or infer values that are not printed."""

_APPRAISAL_SYSTEM = f"""\
You locate fields in the text of a commercial real estate appraisal report. A human reviews every value \
against the page before it is used.
{_COMMON_RULES}
{_EXTRACT_RULES}"""

_OSAR_SYSTEM = f"""\
You locate operating statement lines in the text of an operating statement analysis report (OSAR) PDF. \
A human reviews every value against the page before it is used.
{_COMMON_RULES}
{_EXTRACT_RULES}"""

_TIE_OUT_RULES = """\
- Tie-out: after extracting, recompute the totals from the components you extracted and compare each with the \
document's own stated figure. Report every check in `tie_out`: `stated` (the document's figure; set \
`stated_in_document` false and `stated` 0 when the document prints none), `recomputed` (your sum from the \
components), `difference` (stated minus recomputed), `ties` (true when they agree within rounding) and a `note`.
- Whenever a check does not tie, re-read the source pages before answering: look for a missed, duplicated or \
misread line. If it still does not tie, keep the values as printed, set `ties` false and say in `note` what does \
not add up. Never change a printed value to make a check tie."""

_APPRAISAL_TIE_SYSTEM = f"""\
{_APPRAISAL_SYSTEM}
{_TIE_OUT_RULES}
- Checks: `noi_from_egi_less_expenses`: NOI = effective gross income - operating expenses. \
`value_from_noi_over_cap`: concluded value = income / going-in cap rate; say in `note` which income basis the \
appraisal capitalizes (for example NOI, or net cash flow after reserves) and use that figure for `recomputed`."""

_STATEMENT_SYSTEM = f"""\
You transcribe an operating statement (income and expense statement, T-12, OSAR) into canonical line codes. \
A program checks every line against the page.
{_COMMON_RULES}
- Return every printed period column in `periods` in the order printed: `label` as printed, `end_date` \
YYYY-MM-DD only when the label or page states it (otherwise ""), `months` the period length when stated or \
evident (12 for a fiscal or calendar year), otherwise 0. A fiscal year whose label or page states its months \
(for example "FY2026 (Jul-Jun)" or "fiscal year ended June 30, 2026") ends on the last day of its end month: \
give that `end_date`. A year-to-date column ends on the last day of its last month.
- `scale`: "1000" when the page says amounts are in thousands (for example "in thousands", "$000s", "(000)"), \
"1000000" for millions, otherwise "1". `scale_quote`: the verbatim words that say so, or "". Copy amounts as \
printed; the program applies the scale.
- Return every printed line in `lines`, in page order, including subtotals and totals. `quote` is the verbatim \
line as printed on the page (at most 300 characters) and must contain every amount; `amounts` has one entry \
per period, as printed digits (parentheses allowed), "" when blank. Amounts are magnitudes: the line code says \
whether it is a deduction.
- `line_code`: one of the listed codes. Revenue deductions (physical vacancy, credit loss, bad debt, \
concessions) use vacancy_loss, credit_loss or concessions; loss to lease has no code of its own: use concessions \
and say so. Gross potential rent (rent at market or scheduled rent, before vacancy and loss to lease) is \
base_rent. Use egi, total_opex, noi, ncf for those totals; reserves for replacement reserves. Use memo only for \
printed subtotals of other lines (a potential gross revenue line that adds rent and other income, net rental \
income after deductions, "of which" lines). An \
expense with no exact code goes to the nearest code (for example turnover or contract services -> \
repairs_maintenance, landscaping -> repairs_maintenance, bad debt -> credit_loss); say so in `mapping_note`, \
otherwise "".
- `recoverable`: "true" / "false" only when the statement marks the line as recovered from tenants under the \
leases; a utility billing program (RUBS) flag is not a lease recovery. Otherwise "unknown".
{_TIE_OUT_RULES}
- Checks, for every period: `egi` = revenue lines less vacancy, credit loss and concessions; `total_opex` = sum \
of the expense lines; `noi` = EGI - total operating expenses. Put the period label in `period`."""

_RENT_ROLL_SYSTEM = f"""\
You transcribe a rent roll into one entry per unit or suite. A program checks every entry against its source row.
{_COMMON_RULES}
- The page text has one line per spreadsheet row, starting `R<number>:`. `row_no` is that number. Give one \
`rows` entry per unit or suite row; leave out headers, blank rows, subtotal and total rows and notes.
- `status`: vacant when the row is marked vacant, available, model, down, office, employee or non-revenue, or \
has no tenant; otherwise occupied. Copy text and numbers as printed in that row (digits only for numbers, \
YYYY-MM-DD for dates; a date printed as an Excel serial number such as 45170 is converted to YYYY-MM-DD); "" \
when the row has no such value. A lease end written as text (MTM, month-to-month, holdover) goes in \
`lease_exp` as written. Monthly and annual rents go to the matching fields; a rent per square foot per year to \
`rent_psf_year`.
- A unit-mix or summary row stands for several units of one type: give `unit_count` (total units of the type) \
and `occupied_units` (occupied or leased units) as printed, with the type's rents; `status` occupied when any \
unit of the type is occupied; `suite_id` is the unit type as printed. For a row that is a single unit or suite, \
"" for both.
- `stated`: the rent roll's own totals or summary figures (totals row, summary block, annualized tie-out lines), \
each with the page and a verbatim quote.
{_TIE_OUT_RULES}
- Checks (recompute from the rows you returned): unit_count, total_sf, occupied_count, occupancy_pct, \
inplace_rent_monthly, inplace_rent_annual, market_rent_monthly, loss_to_lease (market minus in-place on \
occupied units, monthly), vacancy_at_market (market rent of vacant units, monthly). Compare each with the \
document's stated figure when it prints one."""

_TABLE_USER = """\
Task: transcribe this $doc_type document.
The request below gives the page texts.

$payload"""

_EXTRACT_USER = """\
Task: locate the target fields in this $doc_type document.
The request below gives the target schema (field, kind, unit) and the page texts with any extracted tables.

$payload"""


_CLASSIFY_SYSTEM = """\
You sort commercial real estate loan documents. You are given a file name, its sheet names (spreadsheets) and the \
text of its first two pages (a spreadsheet page is one sheet: `Sheet: <name>` then one `R<row>: cell | cell` line per \
row). Say which kind of document it is and which dates it shows.
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. \
No prose, no markdown, no code fences, no keys beyond the schema.
- `doc_type`:
  - "appraisal": an appraisal or valuation report of the property.
  - "operating_statement": income and expenses of the property by period (operating statement, T-12, income \
statement, P&L, budget-vs-actual, OSAR).
  - "rent_roll": the property's tenants, units or spaces and their rents or occupancy: a rent roll, tenant schedule, \
customer or contract schedule (data centers), unit mix or occupancy report (self storage), census (seniors housing), \
lease abstract list.
  - "other": anything else (loan documents, insurance, site plans, photos, letters).
  Judge by the content; use the file name only when the pages do not settle it.
- `reason`: at most one sentence, quoting the words that decided it.
- `as_of_date`: the date the document is as of, as YYYY-MM-DD: a rent roll's "as of" / report date, an appraisal's \
effective date of value, a statement's last period end. "" when not printed. `as_of_quote`: the words it is read from, \
or "".
- `periods` (operating statements only, otherwise []): one entry per period column, in the order printed. `label` is \
the column header copied exactly. `end_date` is the last day of that period as YYYY-MM-DD ("Q3 2026" -> \
"2026-09-30", "Sep 2026" -> "2026-09-30", "FYE 3/31/2026" -> "2026-03-31", "YTD Jun 2026" -> "2026-06-30"); for a \
trailing-12 or total column use the last day of the latest period it covers when the other columns show it; "" when \
the date cannot be told. `months` is the number of months the column covers (a quarter is 3, a T-12 or year 12, \
"YTD Jun" 6), 0 when it cannot be told. Budget, variance and per-unit columns are listed too.
- Never compute values; only read what is printed."""

_CLASSIFY_USER = """\
Task: classify this document.

$payload"""


_CLASSIFY_SYSTEM_V2 = """\
You sort commercial real estate loan documents. You are given a file name, its sheet names (spreadsheets) and the \
text of its first two pages (a spreadsheet page is one sheet: `Sheet: <name>` then one `R<row>: cell | cell` line per \
row; a file whose text could not be read comes with no pages). Say which kind of document it is, what kind of \
property it is about, and which dates it shows.
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. \
No prose, no markdown, no code fences, no keys beyond the schema.
- `doc_type`:
  - "appraisal": an appraisal or valuation report of the property.
  - "operating_statement": income and expenses of the property by period (operating statement, T-12, income \
statement, P&L, budget-vs-actual, OSAR).
  - "rent_roll": the property's tenants, units or spaces and their rents or occupancy: a rent roll, tenant schedule, \
customer or contract schedule (data centers), unit mix or occupancy report (self storage), census (seniors housing), \
lease abstract list.
  - "other": anything else (loan documents, insurance, site plans, photos, letters).
  Judge by the content; use the file name only when the pages do not settle it.
- `reason`: at most one sentence, quoting the words that decided it.
- `as_of_date`: the date the document is as of, as YYYY-MM-DD: a rent roll's "as of" / report date, an appraisal's \
effective date of value, a statement's last period end. When the pages print none, a full date written in the file \
name; else "". `as_of_quote`: the words it is read from (or the file name), or "".
- `property_type`: what the property is, from what the pages say about its use, not from single words: "office", \
"multifamily" (apartments), "self_storage", "seniors" (independent / assisted living, memory care), "industrial" \
(warehouse, distribution, logistics, cold storage, flex, manufacturing), "retail" (shopping center, strip, single \
tenant net lease store), "mall" (enclosed regional mall), "data_center", "other" (anything else, such as laboratory / \
R&D, hotel, mixed use with no main use). "" when these pages do not show it.
- `property_subtype`: one of the listed subtypes when the pages state it (student housing, single family rental, \
manufactured housing; CBD, suburban or medical office); a multifamily property with none of those is \
"Residential: Apartment"; otherwise "".
- `periods` (operating statements only, otherwise []): one entry per period column, in the order printed. `label` is \
the column header copied exactly. `end_date` is the last day of that period as YYYY-MM-DD ("Q3 2026" -> \
"2026-09-30", "Sep 2026" -> "2026-09-30", "FYE 3/31/2026" -> "2026-03-31", "YTD Jun 2026" -> "2026-06-30", "2025 \
Actual" -> the end of the 2025 fiscal year, from the fiscal year end the pages show, else "2025-12-31"); for a \
trailing-12 or total column use the last day of the latest period it covers when the other columns show it; "" when \
the date cannot be told. `months` is the number of months the column covers (a quarter is 3, a T-12 or year 12, \
"YTD Jun" with a calendar fiscal year 6), 0 when it cannot be told. `basis`: "actual" for actual results, "budget" \
(budget, forecast, plan, projection), "pro_forma" (pro forma, annualized, run rate), "variance" (variance, %, per \
unit or per SF columns), "unknown" when the header does not say. Budget, variance and per-unit columns are listed too.
- Never compute values; only read what is printed."""


# v3 (2026-11-23, user: "These are the possible subtypes in our assumptions. We must infer the subtype also from the
# appraisal"): the assumptions library's subtypes by property type, inferred from what the pages say about the use
_CLASSIFY_SUBTYPE_V3 = """\
- `property_subtype`: the subtype of the `property_type`, inferred from what the pages say about the property's \
use, design and tenancy (an appraisal states it in its title, letter of transmittal or property description); "" \
when the pages do not let you tell, or the type has no subtypes (mall, data_center, other):
  - office: "General" (multi-tenant or single-tenant office, CBD or suburban), "Life Science (Off)" (laboratory, \
R&D or life science buildings leased as office), "Medical Office" (medical office building, outpatient clinics).
  - industrial: "Warehouse" (warehouse, distribution, logistics, bulk, cold storage), "Flex" (flex, light industrial \
with a large office share, R&D flex, service center), "Specialized" (manufacturing, heavy industrial, truck \
terminal, outdoor storage, other special-purpose industrial).
  - retail: "Strip" (strip, neighborhood, community or power center, grocery-anchored center), "Street" (street, \
urban or high-street retail, single-tenant stores on a street front).
  - multifamily: "Apartment" (conventional apartments, garden, mid-rise, high-rise), "Student" (student housing, \
leased by the bed near a campus), "Manufactured Housing" (manufactured housing or mobile home community).
  - self_storage: "Self Storage". seniors: "Seniors Housing".
"""
_CLASSIFY_SYSTEM_V3 = _CLASSIFY_SYSTEM_V2.replace("""\
- `property_subtype`: one of the listed subtypes when the pages state it (student housing, single family rental, \
manufactured housing; CBD, suburban or medical office); a multifamily property with none of those is \
"Residential: Apartment"; otherwise "".
""", _CLASSIFY_SUBTYPE_V3)

_CLASSIFY_SYSTEM_V4 = _CLASSIFY_SYSTEM_V3.replace(
    '  - "appraisal": an appraisal or valuation report of the property.\n',
    '  - "appraisal": an appraisal or valuation report of the property.\n'
    '  - "final_transaction_memo": the final transaction memo (FTM) for the property: the acquisition or financing memo '
    'that sets out the final underwriting, usually with the market rents by space or unit type.\n',
)
_CLASSIFY_SYSTEM_V4 = _CLASSIFY_SYSTEM_V4.replace(
    '"seniors" (independent / assisted living, memory care), "industrial" (warehouse',
    '"seniors" (independent / assisted living, memory care), "hotel" (a hotel or motel with rooms sold by the night: '
    'keys, occupancy, ADR, rooms revenue; a going concern), "industrial" (warehouse',
)
_CLASSIFY_SYSTEM_V4 = _CLASSIFY_SYSTEM_V4.replace(
    'R&D, hotel, mixed use with no main use).', 'R&D, mixed use with no main use).'
)


_RENT_ROLL_V6_RULES = """
- `space_type` (leased space; "" for apartments, storage units and seniors units): what the suite is used as, \
judged from the roll (type column, tenant, size, notes), one of: "office", "retail", "storage", "warehouse" \
(warehouse, distribution, cold storage), "flex", "inline" (shop space in a shopping center or mall), "anchor" \
(department store or major tenant), "junior_anchor", "pad", "food_court", "kiosk", "outparcel", "wholesale" (data \
center hall or suite leased whole), "colo" (colocation cabinets / cages), "powered_shell", "other" (laboratory, \
R&D, anything else). "" for a vacant suite only when nothing says what it is.
- `recovery_structure`: how the lease recovers operating expenses, from what the roll prints for it: "net" (NNN, \
triple net, pro rata share, expense reimbursement), "base_year" (base year, expense stop, modified gross), "gross" \
(full service gross, no recoveries), "none"; "" when the roll does not say. `recovery_type` stays the text as \
printed."""


class PromptTemplate(Contract):
    """A versioned prompt template."""

    template_id: str
    task: str
    system: str
    user: str

    @property
    def sha256(self) -> str:
        return template_sha256(self)

    def render(self, payload: dict[str, Any], doc_type: str) -> tuple[str, str]:
        """``(system, user)`` texts with the payload JSON substituted."""
        body = json.dumps(payload, indent=1, sort_keys=True, ensure_ascii=False)
        return self.system, Template(self.user).substitute(payload=body, doc_type=doc_type)


_FLOOR_PLAN_SYSTEM = f"""\
You read the floor-plan (unit-mix) summary at the end of an apartment, self-storage or seniors rent roll. A program \
checks every entry against its source row.
{_COMMON_RULES}
- The page text has one line per row, starting `R<number>:`. `row_no` is that number.
- Give one `rows` entry per row of the floor-plan / unit-mix summary table (one per unit type or floor plan) and \
nothing else: leave out individual unit rows, headers, blank rows and the total row. When these pages hold no such \
summary table, return `rows` as an empty list.
- For each summary row: `suite_id` and `unit_type` = the floor plan or unit type as printed; `unit_count` = units of \
the type; `occupied_units` = occupied or leased units (units less vacant when only vacant units are printed); \
`area_sf` = the average or per-unit size as printed; `rent_monthly` = the average in-place (actual / current) rent; \
`market_rent_monthly` = the average market (or street) rent; `status` occupied when any unit of the type is \
occupied, else vacant. Digits only for numbers; "" when the row has no such value. Other fields "".
- `stated`: the summary's own totals (total row: units as `unit_count`, occupied units as `occupied_count`, \
occupancy), each with the page and a verbatim quote.
{_TIE_OUT_RULES}
- Checks (recompute from the rows you returned): unit_count and occupied_count, compared with the summary's \
total row when it prints one."""

_ROWS_V1 = "- The page text has one line per spreadsheet row, starting `R<number>:`. `row_no` is that number."
_ROWS_V1_FP = "- The page text has one line per row, starting `R<number>:`. `row_no` is that number."
_ROWS_V2 = ("- A spreadsheet comes as one line per row, starting `R<number>:`; `row_no` is that number. An attached PDF: "
            "`row_no` is the row's position in the document, counting from 1, page by page, top to bottom.")
_ONCE_PER_UNIT = ("\n- Each unit or suite once: a unit listed again in a later section (future residents, applicants, "
                  "notices, move-ins, move-outs) is the same unit, not another row; use the current-lease row.")
_FILE_NOTE = ("When a PDF is attached, read the document from the PDF (every page); `pages` in the request then only "
              "lists its page numbers. Otherwise the request gives the page texts.")
_TABLE_USER_V2 = "Task: transcribe this $doc_type document.\n" + _FILE_NOTE + "\n\n$payload"
_TEXT_TASK_USER = "Task: $doc_type. Work from the request below only (text; no file is attached).\n\n$payload"
_EXTRACT_USER_V2 = ("Task: locate the target fields in this $doc_type document.\nThe request below gives the target schema "
                    "(field, kind, unit). " + _FILE_NOTE + "\n\n$payload")

# ---------------------------------------------------------------- v3 (2026-11-20): MetIQ reads the file itself
# Written as whole texts (no chained replaces): status rule first, rent defined, a self-check before answering, and
# the claims about who checks the values made true (no program re-checks the read; extracts are often approved
# automatically).

_COMMON_RULES_V3 = """\
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. \
No prose, no markdown, no code fences, no keys beyond the schema.
- Page text may hold tokens such as TENANT_001, PROPERTY_001, LOAN_001 that stand for redacted values: copy them \
exactly as written and never guess what they stand for. A PDF holds no such tokens.
- Never propose valuation assumptions (cap rates, discount rates, growth, values). You only read and map data.
- Your read is used as returned: nothing re-checks it against the document before the valuation runs, so read \
every page, copy figures exactly as printed and never fill a gap with a guess."""

_ROWS_V3 = """\
- Spreadsheet text: each line starts `R<number>:` and `row_no` is that number exactly as written (it does not \
start at 1 and is never your own count). An attached PDF: `row_no` is the row's position in the document, \
counting from 1, page by page, top to bottom.
- Some lines may repeat the sheet's first rows as context for the columns; a unit there is still transcribed \
with its own `R<number>`."""

_TIE_OUT_RULES_V3 = """\
- Tie-out: after reading, recompute the totals from the entries you return and compare each with the figure the \
document itself prints. Report every check in `tie_out`: `stated` (the printed figure; set `stated_in_document` \
false and `stated` 0 when the document prints none), `recomputed` (your figure from your entries), `difference` \
(stated minus recomputed), `ties` (true when they agree within rounding) and a `note`. `stated` always comes from \
the page, never from your own sum.
- Whenever a check does not tie, go back to the pages before answering: look for a missed, duplicated or misread \
entry and correct it. If it still does not tie, keep the values as printed, set `ties` false and say in `note` \
what does not add up. Never change a printed value to make a check tie."""

_APPRAISAL_SYSTEM_V3 = f"""\
You locate fields in a commercial real estate appraisal report. Each value you return feeds a loan valuation and \
is cited to its page.
{_COMMON_RULES_V3}
- For each target field you find, add one `fields` entry with its `name`, the `value` as text (numbers as plain \
digits such as 48500000, rates as decimals such as 0.0725, dates as YYYY-MM-DD), its `unit`, the `page` number it \
is printed on, a verbatim `quote` of at most 200 characters copied exactly from that page that contains the value, \
and a `confidence` from 0 to 1.
- If a field is not printed in the document, leave it out of `fields` and list it in `not_found`. Do not compute \
or infer values that are not printed.
- Several figures can match a field (as-is and as-stabilized values, going-in and terminal cap rates, the income \
approach and the reconciled value): take the one the field asks for, and say which in the quote.
{_TIE_OUT_RULES_V3}
- Checks: `noi_from_egi_less_expenses`: NOI = effective gross income - operating expenses. \
`value_from_noi_over_cap`: concluded value = income / going-in cap rate; say in `note` which income basis the \
appraisal capitalizes (for example NOI, or net cash flow after reserves) and use that figure for `recomputed`."""

_OSAR_SYSTEM_V3 = f"""\
You locate operating statement lines in an operating statement analysis report (OSAR). Each value you return \
feeds a loan valuation and is cited to its page.
{_COMMON_RULES_V3}
- For each target field you find, add one `fields` entry with its `name`, the `value` as text (numbers as plain \
digits such as 48500000, rates as decimals such as 0.0725, dates as YYYY-MM-DD), its `unit`, the `page` number it \
is printed on, a verbatim `quote` of at most 200 characters copied exactly from that page that contains the value, \
and a `confidence` from 0 to 1.
- If a field is not printed in the document, leave it out of `fields` and list it in `not_found`. Do not compute \
or infer values that are not printed."""

_STATEMENT_SYSTEM_V3 = _STATEMENT_SYSTEM.replace(" \\\nA program checks every line against the page.", "") \
    .replace(" A program checks every line against the page.", "").replace(_COMMON_RULES, _COMMON_RULES_V3) \
    .replace(_TIE_OUT_RULES, _TIE_OUT_RULES_V3) + """
- Before answering, check: every page with statement lines is represented; each period's amounts sit under the \
right column (a blank cell stays ""); subtotal and total lines carry their own codes (egi, total_opex, noi, ncf, \
memo) and are not also counted as components."""

_RENT_ROLL_SYSTEM_V3 = f"""\
You transcribe a rent roll into one entry per unit or suite.
{_COMMON_RULES_V3}
{_ROWS_V3}
- `status` first, from the row's own tenant or status cell: vacant when it reads vacant, available, model, down, \
admin, office, employee, non-revenue or is empty; occupied when a tenant or resident holds the unit, including \
one on notice to vacate (still paying). A vacancy word decides even when the row shows an area, a market rent or \
an old lease date. A vacant row's `rent_monthly`, `rent_annual` and `rent_psf_year` are "" (its market rent stays).
- Each unit or suite once. A unit listed again in a later section (future residents, applicants, notices, \
move-ins, move-outs) or repeated row for row is the same unit: keep the current-lease row only. In an apartment \
roll a unit's detail can run over several lines (charge codes, other occupants, a second tenant name): that is \
one unit. Leave out headers, blank rows, subtotal and total rows and notes.
- In-place rent (`rent_monthly` / `rent_annual` / `rent_psf_year`, whichever the roll prints) is the unit's \
contract rent: the rent charge (often coded rent, RNT, rnt or base rent) or the actual / lease rent column. It \
leaves out deposits, balances, past-due amounts and other charges (pet, parking, storage, utilities, fees, \
concessions) unless the roll prints only one total for the unit. `market_rent_monthly` is the market, street or \
scheduled rent column.
- Copy text and numbers as printed in that row (digits only for numbers, YYYY-MM-DD for dates; a date printed as \
an Excel serial number such as 45170 is converted to YYYY-MM-DD); "" when the row has no such value. A lease end \
written as text (MTM, month-to-month, holdover) goes in `lease_exp` as written.
- A unit-mix or summary row stands for several units of one type: give `unit_count` (total units of the type) \
and `occupied_units` (occupied or leased units) as printed, with the type's rents; `status` occupied when any \
unit of the type is occupied; `suite_id` is the unit type as printed. For a row that is a single unit or suite, \
"" for both.
- `stated`: the rent roll's own totals or summary figures (totals row, summary block, annualized tie-out lines), \
each with the page and a verbatim quote. Give `unit_count`, `occupied_count`, `total_sf` and the rent totals \
whenever the roll prints them.
- Before answering, check every row you return: an occupied row with no rent and no lease, or a vacant row with \
a current lease and rent, is a misread status: look again. Every page with unit rows is represented and no unit \
id appears twice.
{_TIE_OUT_RULES_V3}
- Checks (recompute from the rows you returned): unit_count, total_sf, occupied_count, occupancy_pct, \
inplace_rent_monthly, inplace_rent_annual, market_rent_monthly, loss_to_lease (market minus in-place on \
occupied units, monthly), vacancy_at_market (market rent of vacant units, monthly). Compare each with the \
document's stated figure when it prints one."""

_FLOOR_PLAN_SYSTEM_V3 = _FLOOR_PLAN_SYSTEM.replace(" A program \\\nchecks every entry against its source row.", "") \
    .replace(" A program checks every entry against its source row.", "") \
    .replace(_COMMON_RULES, _COMMON_RULES_V3).replace(_ROWS_V1_FP, _ROWS_V3) \
    .replace(_TIE_OUT_RULES, _TIE_OUT_RULES_V3)

_UNIT_MIX_SYSTEM = f"""\
You read a whole apartment, self-storage or seniors rent roll and return only its unit mix: one entry per unit type \
(floor plan), never one per unit. The valuation needs the mix, not the unit list.
{_COMMON_RULES_V3}
- Group the units by the unit type or floor plan printed for each unit (for example 1x1, 2BR/2BA, A1); when the \
roll prints no type, group by bedrooms and baths, or by unit size when only that is printed. Every group has a \
name: units with no type, bedroom count or size printed go in one group named "Unspecified". One `rows` entry per \
group, `row_no` 1, 2, 3... in the order you give them.
- Count every unit once: a unit listed again in a later section (future residents, applicants, notices, move-ins, \
move-outs) or over several lines (charge codes, other occupants) is one unit. Leave out headers, subtotals, totals \
and notes.
- A unit is vacant when its tenant or status cell reads vacant, available, model, down, admin, office, employee, \
management, super, do not rent, non-revenue or is empty; occupied when a tenant or resident holds it, including \
one on notice to vacate.
- For each group give TOTALS, never averages (the program divides): `suite_id` and `unit_type` = the type as printed \
(or "Unspecified"); `unit_count` = its units; `occupied_units` = its occupied units; `area_sf` = the total square \
feet of all its units ("" when the roll prints none); `rent_monthly` = the total monthly in-place rent of its \
occupied units, where in-place rent is the unit's contract rent (the rent \
charge, often coded rent or RNT, or the actual / lease rent column; not deposits, balances, past-due amounts or \
other charges such as pet, parking, storage, utilities or fees unless the roll prints only one total); \
`market_rent_monthly` = the total monthly market (street, scheduled) rent of all its units; `status` occupied when any \
unit is occupied, else vacant. Digits only, rents to the cent. Other fields "".
- `stated`: the roll's own printed totals (units as `unit_count`, occupied units as `occupied_count`, total square \
feet as `total_sf`, total in-place and market rent, occupancy), each with the page and a verbatim quote. A total \
for one building or section is not the roll's total.
{_TIE_OUT_RULES_V3}
- Checks (recompute from your groups): unit_count = sum of units; occupied_count = sum of occupied units; \
total_sf = sum of square feet; inplace_rent_monthly = sum of in-place rent; market_rent_monthly = sum of market rent. Compare each with the roll's printed total. If the roll counts staff or management units as \
occupied, say so in `note` rather than changing your count."""


# ---------------------------------------------------------------- v4 (2026-11-20, Fable review)
# Non-revenue units, rent vs all charges, statement column basis and order, a numeric tie tolerance. Derived texts
# go through _sub, which refuses a replacement that matches nothing (a wording change upstream fails loudly).


def _sub(text: str, old: str, new: str) -> str:
    if old not in text:
        raise AssertionError(f"prompt build: {old[:60]!r} not found")
    return text.replace(old, new)


_TIE_OUT_RULES_V4 = _sub(_TIE_OUT_RULES_V3, "`ties` (true when they agree within rounding)",
                         "`ties` (true when they agree within rounding: counts exactly, money within $2 or 0.5%, "
                         "whichever is larger)")

_NON_REVENUE_RULE = """\
- Non-revenue units are held off the market and earn no rent: management or manager's unit, super, staff or \
employee unit, office, leasing office, guest suite, do not rent / do not use. They are neither occupied nor \
vacant. Model and down units are vacant (they can be leased)."""

_APARTMENTS_ONLY = """\
- Apartment, self-storage and seniors rolls: only the property's own living units count (apartments; for self \
storage, the storage units). Leave out entirely parking spaces, garages, carports, storage lockers, commercial, \
retail or office units and other spaces that are not living units, even when the roll lists them as units: no row, \
no group, no rent. When the roll's printed unit total includes them, give how many in `stated` as \
`other_units_count`. Printed totals are still quoted as printed."""

_RENT_RULE_V4 = """\
- In-place rent (`rent_monthly` / `rent_annual` / `rent_psf_year`, whichever the roll prints) is the unit's \
contract rent only: the rent charge or charges (often coded rent, RNT, apt rent, base rent, rent subsidy, \
month-to-month premium) or the actual / lease rent column. Other recurring charges (parking, garage, pet, storage, \
utilities, renter's insurance, fees) go in `other_charges_monthly` as a monthly total for the unit. Deposits, \
balances and past-due amounts are neither. `market_rent_monthly` is the market, street or scheduled rent column."""

_STATED_RENT_V4 = """\
- Printed rent totals: `inplace_rent_monthly` only for a rent-only total (for example the rent line of a charge-code \
summary, "Base Rent", "APT RENT"; when rent is split over several rent codes, their printed amounts added, with \
all of them in `quote`). A total of all charges ("Total Charges", "Lease Charges", "Total Billed") is \
`total_charges_monthly`. `non_revenue_count` when the roll prints its non-revenue units. A total for one building \
or section is not the roll's total."""

_RENT_ROLL_SYSTEM_V4 = _sub(_sub(_sub(_sub(_sub(
    _RENT_ROLL_SYSTEM_V3,
    """- `status` first, from the row's own tenant or status cell: vacant when it reads vacant, available, model, down, \\
admin, office, employee, non-revenue or is empty; occupied when a tenant or resident holds the unit, including \\
one on notice to vacate (still paying).""".replace("\\\n", ""),
    """- `status` first, from the row's own tenant or status cell: non_revenue for a non-revenue unit (below); vacant \\
when it reads vacant, available, model, down or is empty; occupied when a tenant or resident holds the unit, \\
including one on notice to vacate (still paying).""".replace("\\\n", "") + "\n" + _NON_REVENUE_RULE),
    """A vacant row's `rent_monthly`, `rent_annual` and `rent_psf_year` are "" (its market rent stays).""",
    """A vacant or non_revenue row's rents are "" (a vacant row's market rent stays)."""),
    _RENT_RULE_V3 := _RENT_ROLL_SYSTEM_V3[_RENT_ROLL_SYSTEM_V3.index("- In-place rent"):
                                          _RENT_ROLL_SYSTEM_V3.index("- Copy text and numbers")].rstrip("\n"),
    _RENT_RULE_V4),
    _RENT_ROLL_SYSTEM_V3[_RENT_ROLL_SYSTEM_V3.index("- `stated`:"):
                         _RENT_ROLL_SYSTEM_V3.index("- Before answering")].rstrip("\n"),
    """- `stated`: the rent roll's own totals or summary figures (totals row, summary block, annualized tie-out lines), \\
each with the page and a verbatim quote. Give `unit_count`, `occupied_count`, `total_sf` and the rent totals \\
whenever the roll prints them.""".replace("\\\n", "") + "\n" + _STATED_RENT_V4),
    _TIE_OUT_RULES_V3, _TIE_OUT_RULES_V4) + "\n" + _APARTMENTS_ONLY + """
- Also check total_charges_monthly = in-place rent plus other charges of occupied units, when the roll prints an \
all-charges total. If the roll counts its non-revenue units as occupied, say so in `note`; never move them."""

_UNIT_MIX_SYSTEM_V3 = f"""\
You read a whole apartment, self-storage or seniors rent roll and return only its unit mix: one entry per unit type \
(floor plan), never one per unit. The valuation needs the mix, not the unit list.
{_COMMON_RULES_V3}
- Group the units by the unit type or floor plan printed for each unit (for example 1x1, 2BR/2BA, A1); when the \
roll prints no type, group by bedrooms and baths, or by unit size when only that is printed. Every group has a \
name: units with no type, bedroom count or size printed go in one group named "Unspecified". One `rows` entry per \
group, `row_no` 1, 2, 3... in the order you give them.
- Count every unit once: a unit listed again in a later section (future residents, applicants, notices, move-ins, \
move-outs) or over several lines (charge codes, other occupants) is one unit. Leave out headers, subtotals, totals \
and notes.
- Each unit is occupied (a tenant or resident holds it, including one on notice to vacate), vacant (vacant, \
available, model, down, or no tenant) or non-revenue.
{_APARTMENTS_ONLY}
{_NON_REVENUE_RULE}
{_RENT_RULE_V4}
- For each group give TOTALS, never averages (the program divides): `suite_id` and `unit_type` = the type as printed \
(or "Unspecified"); `unit_count` = all its units, non-revenue included; `occupied_units` = its occupied units; \
`non_revenue_units` = its non-revenue units; `area_sf` = the total square feet of all its units ("" when the roll \
prints none); `rent_monthly` = the total monthly in-place rent of its occupied units; `other_charges_monthly` = the \
total monthly other charges of its occupied units; `market_rent_monthly` = the total monthly market rent of all its \
units; `vacant_market_rent_monthly` = the total monthly market rent of its vacant units (not non-revenue); `status` \
occupied when any unit is occupied, else vacant. Digits only, money to the cent. Other fields "".
- `stated`: the roll's own printed totals (units as `unit_count`, occupied units as `occupied_count`, total square \
feet as `total_sf`, market rent, vacancy at market, occupancy), each with the page and a verbatim quote.
{_STATED_RENT_V4}
- `page_tallies`: one entry for every page that lists units, counted from that page alone (not from your groups): \
`page`, `units` = the living units whose row starts on that page (each unit once, the same units your groups \
count, non-revenue included), `occupied` = how many of them are occupied, `rent_monthly` = their total monthly \
in-place rent ("" when the roll prints none). The program adds the pages up and compares them with your groups, so a \
unit missed or counted twice shows.
{_TIE_OUT_RULES_V4}
- Checks (recompute from your groups): unit_count = sum of units; occupied_count = sum of occupied units; \
total_sf = sum of square feet; inplace_rent_monthly = sum of in-place rent; market_rent_monthly = sum of market \
rent; vacancy_at_market = sum of vacant market rent; total_charges_monthly = in-place rent plus other charges. \
Compare each with the roll's printed total. If the roll counts its non-revenue units as occupied, say so in \
`note`; never move them."""

_FLOOR_PLAN_SYSTEM_V4 = _sub(_sub(
    _FLOOR_PLAN_SYSTEM_V3,
    "`market_rent_monthly` = the average market (or street) rent;",
    "`market_rent_monthly` = the average market (or street) rent; `non_revenue_units` = units of the type the "
    "summary shows as non-revenue (management, staff, model held off the market), \"\" when it shows none; "
    "`occupied_units` never includes them;"),
    _TIE_OUT_RULES_V3, _TIE_OUT_RULES_V4) + "\n" + _APARTMENTS_ONLY

_STATEMENT_SYSTEM_V4 = _sub(_STATEMENT_SYSTEM_V3, _TIE_OUT_RULES_V3, _TIE_OUT_RULES_V4) + """
- Each period's `basis` from its column header: actual (actual, T-12, trailing, YTD actual, audited), budget, \
pro_forma (pro forma, projected, forecast, underwritten, stabilized), variance (variance, change, % of budget), \
unknown when the header does not say; `header_quote` = the header words as printed.
- `column_order`: when the period labels are not dates (Year 1, Year 2...), oldest_first or newest_first only \
when the document shows the order (dates elsewhere on the page, "most recent", fiscal years in the title), with \
the words in `column_order_quote`; otherwise unknown. Dated labels: unknown."""

_APPRAISAL_SYSTEM_V4 = _sub(_APPRAISAL_SYSTEM_V3, _TIE_OUT_RULES_V3, _TIE_OUT_RULES_V4)

_SIGN_RULE_V5 = ('per period, as printed digits (parentheses allowed), "" when blank. Amounts are magnitudes: the line '
                 'code says whether it is a deduction.')
_SIGN_RULE_V6 = ('per period, as printed, "" when blank. Keep the printed sign: an amount printed as a negative, for '
                 'example (1,200), -1,200, 1,200- or 1,200 CR (a refund, credit or reversal inside an income or '
                 'expense category), is given with its parentheses, minus sign or CR exactly as printed; every other '
                 'amount as printed digits. A statement that prints a whole section negative as its layout (every '
                 'expense in parentheses, added to revenue to reach NOI) does not make those lines credits: give them '
                 'as positive digits and keep a negative only for a line whose sign is opposite to the rest of its '
                 'section. Vacancy, credit loss and concessions are deductions whichever way they are printed: the '
                 'line code says so.')
_CHECKS_V5 = ("`egi` = revenue lines less vacancy, credit loss and concessions; `total_opex` = sum of the expense "
              "lines;")
_CHECKS_V6 = ("`egi` = revenue lines (a negative revenue line counts as negative) less vacancy, credit loss and "
              "concessions; `total_opex` = sum of the expense lines (a credit counts as negative);")

_TOKEN_RULE_V1 = """\
- Tokens such as TENANT_001, PROPERTY_001, ADDRESS_001, LOAN_001, NAME_001, EMAIL_001 stand for redacted \
values. Copy them exactly as written; never guess what they stand for.
"""
_TOKEN_RULE_V3 = """\
- Page text may hold tokens such as TENANT_001, PROPERTY_001, LOAN_001 that stand for redacted values: copy them \
exactly as written and never guess what they stand for. A PDF holds no such tokens.
"""


def _unmasked(system: str) -> str:
    """``system`` without the token rule (2026-11-20: nothing sent to MetIQ is masked, so there are no tokens)."""
    out = system.replace(_TOKEN_RULE_V1, "").replace(_TOKEN_RULE_V3, "")
    if out == system:
        raise ValueError("no token rule to drop")
    return out


_STATEMENT_SYSTEM_V6 = _sub(_sub(_unmasked(_STATEMENT_SYSTEM_V4), _SIGN_RULE_V5, _SIGN_RULE_V6), _CHECKS_V5, _CHECKS_V6)

# 2026-11-21 (user: "make sure we can handle excels with multiple tabs and multiple operating statements in it"):
# a workbook is one page per tab, its text a `Sheet:` line then `R<n>: a | b | c` rows; tabs can give different
# periods or statements. Otherwise the v6 text.
_WORKBOOK_RULES_V7 = """\
- Spreadsheet workbooks: each sheet (tab) is one page, in workbook order; its text starts `Sheet: <tab name>` \
(followed by `(hidden)` for a hidden tab), then one line per spreadsheet row, `R<number>: cell | cell | ...`, with \
empty cells kept so every value stays in its column: use the column header rows to tell which period each amount \
belongs to. `page` is that sheet's page number. On such a page `quote` is the row line as shown, starting \
`R<number>:`, cut at 300 characters when longer.
- A workbook can hold several statements: a tab per year (the tab name often gives the period: FY2024, T12 Mar-25, \
Budget 2026), a monthly T-12 tab with a total column, revenue and expenses on separate tabs, a summary tab beside \
detail tabs. List every period once in `periods`, each with its own `label`, `end_date`, `months` and `basis`; when \
only the tab name gives the period, use it as the label and quote it in `header_quote`. A line belongs to its tab: \
a line printed on several tabs is a separate `lines` entry for each tab, with amounts only in the periods that tab \
gives and "" in every other period.
- Never count the same months twice: when two tabs show the same period (a year tab and a T-12 tab's total, a \
summary tab and a detail tab), take that period from one tab only, the one with the line detail, and leave the \
other tab's lines for it out. Never add one period's amounts from two tabs into one figure. Revenue and expense \
sections on separate tabs are one statement: one period, the lines from both tabs.
- Budget, forecast and pro forma tabs give periods with basis budget or pro_forma, never actual. Tabs that are not \
an income and expense statement (cover, notes, rent roll, assumptions, charts, loan or debt schedules) give no \
lines. A hidden tab is often a working or old copy: use it only for a period no visible tab gives.
- `properties`: the name of each property the document gives a statement for, as printed (one entry for a single \
property; [] when no name is printed). When the tabs hold separate statements for more than one property, list \
them all and transcribe a printed combined (consolidated) statement if there is one, otherwise only the first \
property's tabs; say which in the `mapping_note` of its first line."""

_STATEMENT_SYSTEM_V7 = _STATEMENT_SYSTEM_V6 + "\n" + _WORKBOOK_RULES_V7
_STATEMENT_SYSTEM_V8 = _STATEMENT_SYSTEM_V7 + """
- `admin_fee_reimbursement`: an administrative, overhead or management fee (or markup) billed to tenants on \
top of their expense recoveries, when the statement prints it as its own line. A line that combines it with \
other recoveries (for example "CAM and admin fee") stays `expense_reimbursement`."""
# v9 (2026-11-21, user: "fix problems 1 and 2 for the whole app"): rent for a leased space the rent roll lists
# (storage room, basement, small suite) was coded other_income and so counted twice: once as rent-roll contract
# rent and again as statement other income
_STATEMENT_SYSTEM_V9 = _STATEMENT_SYSTEM_V8 + """
- Rent for any leased space is `base_rent`, whatever the space is (office, retail, warehouse, storage room, \
basement, lower level, kiosk) and even when the statement prints it on its own line ("Storage Rent", "Basement \
Rent"): the rent roll lists those spaces and the valuation takes their rent from it. `other_income` is only \
income with no leased space of its own: antenna, rooftop or telecom licenses, signage, vending, late fees, \
after-hours HVAC, other tenant charges and fees. Parking stays `parking`. Keep lines with different codes \
separate."""

# v10 (2026-11-21, code review): v9 made every storage or garage line base_rent, but an apartment, self-storage or
# seniors rent roll lists units, not storage lockers or garages, so that income left NOI.  The base_rent rule is now
# for commercial space leased to a tenant; unit-property amenity income stays other_income / parking.
_STATEMENT_SYSTEM_V10 = _STATEMENT_SYSTEM_V8 + """
- Rent for commercial space leased to a tenant is `base_rent`, whatever the space is (office, retail, warehouse, \
storage room, basement, lower level, kiosk) and even when the statement prints it on its own line ("Storage Rent", \
"Basement Rent"): the rent roll lists those suites and the valuation takes their rent from it. At an apartment, \
self-storage or seniors housing property, the units' rent is `base_rent`, but income from storage lockers, garages, \
carports, pets, laundry and similar amenities is `other_income` (parking: `parking`): the rent roll lists units, not \
those spaces. `other_income` is otherwise only income with no leased space of its own: antenna, rooftop or telecom \
licenses, signage, vending, late fees, after-hours HVAC, other tenant charges and fees. Parking stays `parking`. \
Keep lines with different codes separate."""

# v11 (2026-11-22, code review): under v10 the commercial-space rule also held at an apartment, self-storage or seniors
# property, so ground-floor retail or office rent there became base_rent; those properties are valued on the unit mix,
# which has no commercial units, so that rent left NOI.  At those properties commercial rent is now other_income.
# Sent only for those property types (TEMPLATE_FOR_TASK["operating_statement_units"]): leased types keep v10, whose
# text is the same for them, so their stored reads stay valid.
_STATEMENT_SYSTEM_V11 = _STATEMENT_SYSTEM_V8 + """
- Rent for commercial space leased to a tenant is `base_rent`, whatever the space is (office, retail, warehouse, \
storage room, basement, lower level, kiosk) and even when the statement prints it on its own line ("Storage Rent", \
"Basement Rent"): the rent roll lists those suites and the valuation takes their rent from it.
- At an apartment, self-storage or seniors housing property only the units' rent is `base_rent`: rent from \
commercial space there (ground-floor retail, office, a restaurant, any non-residential tenant) is `other_income`, \
and so is income from storage lockers, garages, carports, pets, laundry and similar amenities (parking: \
`parking`). The rent roll and unit mix list the units only, so any other income must stay outside `base_rent`.
- `other_income` is otherwise only income with no leased space of its own: antenna, rooftop or telecom licenses, \
signage, vending, late fees, after-hours HVAC, other tenant charges and fees. Parking stays `parking`. Keep lines \
with different codes separate."""

# v12 (2026-11-23, Frisco review): tax recoveries printed as their own line get their own code, so taxes recovered in
# full are calibrated apart from operating expenses on base-year stops.  Leased property types only (units keep v11).
_STATEMENT_SYSTEM_V12 = _STATEMENT_SYSTEM_V10 + """
- `tax_reimbursement`: tenants' real estate tax recoveries when the statement prints them as their own line (real \
estate tax recovery, tax reimbursement, RET escalation). A line that combines taxes with other recoveries (CAM and \
tax recoveries, operating expense and tax escalations) stays `expense_reimbursement`."""


_RENT_ROLL_SYSTEM_V6 = _unmasked(_RENT_ROLL_SYSTEM_V4) + _RENT_ROLL_V6_RULES

# v7 (2026-11-23, user: "build recoveries individually by tenant (not by suite but tenant)"): each leased suite's
# recovery terms as the roll prints them
_RENT_ROLL_V7_RULES = """
- Recovery terms of a leased suite, only as the roll prints them ("" when it does not; "" for apartments, storage and seniors units): `base_year` = the lease's expense base year as a four-digit year; `pro_rata_share` = the tenant's printed share of the building (percent share, "% Share", "Pro Rata") as a decimal (4.52% = 0.0452); `expense_stop_psf_year` = a printed expense stop in $ per SF per year; `recoveries_monthly` = the monthly total of the suite's charges that reimburse operating expenses (CAM, common area, operating expense, real estate tax, insurance, utilities or electric recoveries, escalations, admin fees on them): the charge codes or columns that are expense recoveries added up, never base rent, parking, storage, deposits or balances. When the roll prints annual amounts, divide by 12. When one tenant's charges are printed on one of its suites, give them on that suite."""
_RENT_ROLL_SYSTEM_V7 = _RENT_ROLL_SYSTEM_V6 + _RENT_ROLL_V7_RULES

# v8 (2026-11-24, docs/RENT_ROLL_EDGE_CASES.md H1, H7, H9): a lease printed as a commencement date and a term (no
# expiration date) gives the term, and the program adds it to the start; month-year and year-only dates; space that
# is not part of the property is left out; a suite number repeated under another building is its own suite
_RENT_ROLL_V8_RULES = """
- Lease dates. A date printed as a month and year only ("Jul-34", "07/2034", "April-30" in a column of month-year \
dates) is the last day of that month for `lease_exp` and the first day of that month for `lease_start`; a year \
alone ("2013") is December 31 of that year for `lease_exp` and January 1 for `lease_start`. A date cell that holds \
words and no date (a start "at close of escrow", "upon delivery", "TBD") is "".
- `lease_term_months`: only when the roll prints no expiration date for an occupied suite's lease but prints its \
term (a "Term" or "Lease Term" column or note: "10 Years", "120 months", "5 yrs"): the printed term in months, \
digits only (10 years = 120), and `lease_exp` "". Never work out the expiration date yourself: the program adds \
the term to `lease_start`. The original term only: never add option or renewal periods. A remaining term ("Remaining Term", "Term \
Remaining", "WALT") is not the lease term: "". "" when the roll prints an \
expiration date, when it prints no term, and for a vacant suite. A term is never written in `lease_exp`.
- Space that is not part of the property is left out entirely, no row: a store or anchor the roll, a footnote or \
the site plan marks as not owned, not a part ("NAP"), not part of the collateral, a shadow anchor, or owned by the \
tenant or others and paying no rent to this property. A tenant that owns its building but leases the land from this \
property (a ground lease or pad that pays rent here) is a row.
- When the roll lists several buildings and the same suite or unit number appears under more than one building, \
they are different suites: keep every one, and write `suite_id` as the building's printed id, a hyphen and the \
number (building "F480", unit "2D": "F480-2D") so no id repeats.
- `escalation_pct`: only when the roll prints an occupied suite's yearly rent increase as a percent (an \
"Escalation", "Increase" or "Bumps" column or note: "3.00% 1/1/2027", "2.0% annual", "3% annually"): that yearly \
percent as a decimal (3.00% = 0.03). "" when the increase is not every year ("10% Every 5 Years", "10% Year 6"), \
is CPI or market with no percent, is printed only as dollar steps, or the roll prints none; "" for a vacant suite \
and for apartments, storage and seniors units. A note that gives one percent for every lease ("All leases \
escalate 3% annually") applies to each occupied suite. Never work it out from the rent steps yourself."""
_RENT_ROLL_SYSTEM_V8 = _RENT_ROLL_SYSTEM_V7 + _RENT_ROLL_V8_RULES


# 2026-11-22 (user: "we should pull marekt rent and other MLAs into a structured format in the system as well. we
# will consider later if and how we want to use that informaton in the engine"): the appraisal's market leasing
# assumptions, a read of its own (recorded, never fed to the valuation)
_APPRAISAL_MLA_SYSTEM = """\
You read the market leasing assumptions (MLA) of a commercial real estate appraisal report: the leasing terms the \
appraiser applies to space as it rolls over and to vacant space. They are usually one table (often headed "Market \
Leasing Assumptions", "Leasing Assumptions" or "MLA", with one column per space type such as office, retail or \
warehouse) in the income approach or discounted cash flow section, sometimes stated in the text instead. For an \
apartment, self-storage or seniors property they are the market rent by unit type and the property's assumptions.
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. No prose, \
no markdown, no code fences, no keys beyond the schema.
- You record what the appraiser states. Never compute, infer or propose an assumption the report does not print, \
and never check or correct the appraiser's figures.
- Read every page. `found` is true when the report states any of these assumptions; when it states none, `found` \
is false, `assumptions` is empty and `note` says so.
- Give one `assumptions` entry per assumption and space type: `space_type_label` = the space type or unit type \
exactly as the report names it (the column heading), or "" for an assumption that applies to the whole property; \
`space_type` = your classification of that label (`property` for a whole-property assumption, `residential` for an \
apartment, self-storage or seniors unit type); `name` = which assumption; `value` = the figure as printed, as text; \
`unit`; `page` = the page it is printed on; `quote` = a verbatim quote of at most 200 characters from that page \
holding the figure (for a table, the row label and the figure).
- Assumptions (`name`): `market_rent` (the market rent of the space type; give `unit` as printed: per SF per year, \
per SF per month, per unit per month); `market_rent_growth`; `rent_escalation` (the bumps in new leases); \
`renewal_probability`; `renewal_rent_adjustment` (renewal rent against market, e.g. 95% of market as 0.95 or a \
discount); `term_new_months` and `term_renewal_months` (lease terms, in months: 5 years = 60); `downtime_months` \
(months vacant before a new lease starts); `free_rent_new_months` and `free_rent_renewal_months`; `ti_new` and \
`ti_renewal` (tenant improvements, usually $ per SF); `lc_new` and `lc_renewal` (leasing commissions, usually a share \
of lease rent as a rate); `recovery_type` (the reimbursement method, e.g. NNN, base year, modified gross); `area_sf` \
(the space type's square feet when the table prints it). For the whole property: `general_vacancy_pct`, \
`credit_loss_pct`, `expense_growth`, `tax_growth`, `mgmt_fee_pct`, `reserves` and `holding_period_years`.
- Numbers as plain digits with their sign (-0.02); rates and shares as decimals with `unit` "rate" (65% = 0.65, 6% \
= 0.06); months with `unit` "months". When a term is not one number (a renewal probability that differs by year, \
an escalation such as "$0.50/SF annually", a recovery type), give it as printed with `unit` "text".
- When new and renewal terms are printed as a blend weighted by the renewal probability, give the new and renewal \
figures when the report prints them, otherwise only what is printed (say in `note`).
- Leave out an assumption the report does not state; never give one twice for the same space type. When the \
report states assumptions for several scenarios or dates, take the ones of the concluded as-is value and say so in \
`note`."""

# v2 (2026-11-22, code review): `value` was "the figure as printed, as text", against the later rule of plain digits
_APPRAISAL_MLA_SYSTEM_V2 = _sub(_APPRAISAL_MLA_SYSTEM, "`value` = the figure as printed, as text;",
                                "`value` = the figure as text, written as the number rule below says;")

# v3 (2026-11-23, user: "not every property uses a base stop structure"): MetIQ classifies each space type's printed
# recovery type, so rolled space follows the appraisal's market structure (no code reads the printed text)
_APPRAISAL_MLA_V3_RULES = """
- For each space type with a `recovery_type`, also give `recovery_structure` (`unit` "text"): your classification of \
how a new market lease of that space recovers operating expenses, from what the report prints: "net" (NNN, triple \
net, net, absolute net, plus CAM / plus expenses: the tenant pays its share of all recoverable expenses); \
"base_year" (full service gross or modified gross with a base year or expense stop, industrial gross with a stop, \
plus electric over a base year: the tenant pays its share of increases above a base or stop; an office full service \
gross lease is this unless the report says tenants pay no increases); "gross" (the tenant pays no operating expenses \
and no increases). Leave it out when the printed recovery type does not say."""
_APPRAISAL_MLA_SYSTEM_V3 = _APPRAISAL_MLA_SYSTEM_V2 + _APPRAISAL_MLA_V3_RULES


# ---------------------------------------------------------------- MLA v4 (2026-11-26, MLA v2 plan)
# v4 reads the appraisal's leasing assumptions as PROFILES (one per MLA column or category, or one narrative
# conclusion), the TERMS each profile states (by lease year when stepped) and the tenants or suites the appraisal
# ties to a profile.  The recorded numbers are never checked against each other; the valuation uses them as stated.

_APPRAISAL_MLA_V4_SYSTEM = """\
You read the market leasing assumptions (MLA) of a commercial real estate appraisal report: the leasing terms the \
appraiser applies to space as it rolls over and to vacant space. They are usually one table (often headed "Market \
Leasing Assumptions", "Leasing Assumptions" or "MLA", with one column or category per space type or tenant group, \
in the income approach or the discounted cash flow section, often as Argus "Market Leasing Assumption Results"), \
sometimes stated in the text instead, and the report's rent roll may say, per tenant, which category it assumes at \
lease expiry. For an apartment, self-storage or seniors property they are the market rent by unit type and the \
property's assumptions.
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. No prose, \
no markdown, no code fences, no keys beyond the schema.
- You record what the appraiser states. Never compute, infer or propose an assumption the report does not print, \
never check or correct the appraiser's figures, and never add a figure from another page to a profile.
- `found` is true when the report states any of these assumptions; when it states none, `found` is false, the three \
lists are empty and `note` says so.
- `profiles`: one entry per MLA category or column, and one per narrative rent or leasing conclusion that gives its own \
terms. `profile_id` = "P1", "P2", ... in the order printed. `label` = the category or column heading exactly as \
printed (for the narrative conclusion, the space it is for). `scope`: `space_type` (a column by space type, office, \
retail, warehouse), `retail_role` (anchor, junior anchor, inline, pad), `floor` (a floor or floors), `size_band` (a \
size range), `suite` (one named suite), `tenant` (one named tenant), `unit_type` (an apartment or storage unit type), \
or `property` (applies to the whole property). `space_type` = your classification of the profile (office, retail, \
industrial, residential, ... or "" when it is not one); `basis`: `dcf_input` when the profile is a column of the \
software input or DCF leasing table (Argus "Market Leasing Assumption Results" and its "New" and "Renewal" rows), \
`conclusion` when it is a narrative conclusion. `floors` = the floors it covers, comma separated, "" when none; \
`size_min_sf` / `size_max_sf` = a size band in square feet as printed, "" when none; `area_sf` = the square feet the \
profile covers when printed, "" when not. `page` = the \
page it is printed on; `quote` = a verbatim quote of at most 200 characters from that page holding the profile.
- `terms`: one entry per printed term of a profile. `profile_id` = the profile it belongs to. `name` = which term \
(list below). `value` = the figure as printed, as text: digits with their sign, a rate as a decimal (65% = 0.65, 6% = \
0.06), a dollar amount without $ or commas (28.75), a month count in months (5 years = 60 months). `unit`: \
usd_psf_year, usd_psf_month, usd_unit_month, usd_unit_year, usd_year, usd_month, usd_psf, usd, rate, months, years, sf, \
or text (only a term that is not one number and is not a rent or dollar figure, such as a recovery type; then `value` is the text as printed). \
A rent or dollar term is always one number with a numeric unit, never text: split the printed figure from its basis. \
"$12.50/SF/yr", "$12.50 psf" and "$12.50/SF NNN" give 12.50 and usd_psf_year; "$1.05/SF/mo" gives 1.05 and usd_psf_month; \
"$1,250/unit/mo" or "$1,250 per month" for an apartment or storage unit gives 1250 and usd_unit_month (usd_unit_year for a \
year). A figure with no period printed takes the unit of its profile's type (per SF per year for a leased space type, per unit per month for an apartment or storage unit), and `note` says the \
period was not printed. A rent printed as a range ("$10 to $12/SF") is not one number: give the figure the report concludes \
when it states one; otherwise leave the term out and name the range in `note`. Never give a rent a unit of text. \
`from_year` and `to_year`: when the term is stepped by lease year (years 1-5 at one rate, years 6-10 at another), the \
lease years inclusive, e.g. 1 and 5; 0 and 0 when the term applies to the whole lease. Give one entry per step. \
`page` and `quote` as for profiles.
- Term names: `market_rent` (the market rent of the profile, one number with its numeric unit, as above); `market_rent_renewal` (renewal rent \
when printed apart from new); `market_rent_growth`; `rent_escalation` (the bumps in new leases); `renewal_probability` \
(0.70 for 70%); `renewal_rent_adjustment` (renewal rent against market, e.g. 0.95); `term_new_months` and \
`term_renewal_months`; `downtime_months` (months vacant before a new lease starts, from a "New" row, not a Result or \
Rounded row); `free_rent_new_months` and `free_rent_renewal_months`; `ti_new` and `ti_renewal` (tenant improvements, \
usually $ per SF); `lc_new` and `lc_renewal` (leasing commissions, from a "New" or "Renewal" row; never the "Result" or "Rounded" row, \
which is a blend the software computes). Give the commission as printed: a rate of lease rent (6% = 0.06, unit rate), or dollars \
per SF (unit usd_psf, e.g. $5.00/SF) when the report prints it that way; `recovery_type` (the reimbursement \
method, e.g. NNN, base year, modified gross; the printed text, unit text); `recovery_structure` (your classification, \
"net", "base_year" or "gross", only when the printed recovery type says it); `area_sf`; `expense_stop_psf` (a stop per \
SF when printed); `base_year` (the base year when printed, as text); `absorption_months` (vacant space absorbed evenly \
over this many months, e.g. 5,168 SF over 12 months: 12); `months_to_lease_start` (vacant space that starts leasing \
after this many months, a speculative start: 6); `ti_vacant` and `lc_vacant` (the tenant improvements and leasing \
commissions on vacant space, when printed apart from the new-lease figures); `free_rent_vacant_months`; \
`stabilized_occupancy` (a lease-up to a stated occupancy, as a rate); and for the whole property (profile scope \
`property`): `general_vacancy_pct`, `credit_loss_pct`, `expense_growth`, `tax_growth`, `mgmt_fee_pct`, `reserves`, \
`holding_period_years`, `exit_cap_rate`, `discount_rate`, `selling_cost_pct` and `dollar_basis_date` (the date the \
dollar figures are stated in, as text). Leave out a term the report does not state; never give one twice for the same \
profile and lease year.
- When a term is printed for each year, give one entry per year group that the report prints, not one per year: \
years 1 to 5 and years 6 to 10 are two entries. When a term is printed once for the whole lease, use 0 and 0.
- `assignments`: one entry per tenant or suite the report ties to a profile, usually in the per-tenant rent roll under \
"assumption about subsequent terms" or "at expiry", or in a suite list next to a category. `profile_id` = the profile \
it is tied to. `suite` = the suite as printed ("" when none), `tenant` = the tenant name as printed ("" when none), \
`area_sf` = its square feet as printed ("" when none), `floor` = its floor ("" when none), `vacant` true for a vacant \
suite. `at_expiry`: what the report assumes at expiry: `market` (re-leased at market), `renew`, `vacate`, `option`, \
`reabsorb`, or `none` when the report does not say. `page` and `quote` for the row or sentence.
- Vacant space: when the report prints absorption or lease-up for vacant space, give `absorption_months` (absorbed \
evenly over N months) or `months_to_lease_start` (a start after M months), whichever the report states; when it states \
both, give both. Give `ti_vacant`, `lc_vacant` and `free_rent_vacant_months` when printed.
- Appraisal-wide assumptions (general vacancy, growth paths, exit cap rate, discount rate, stabilized occupancy, hold) \
are `property`-scope terms, recorded as stated; a growth path printed by year is one term per year group.
- Numbers: plain digits with their sign (-0.02); "" for a figure that is not printed. Never write a figure in words."""

_APPRAISAL_MLA_V4_RULES = """
- When new and renewal rows are printed, give both (term_new_months and term_renewal_months, ti_new and ti_renewal, \
lc_new and lc_renewal), not a blend. When the report prints only one figure for a profile, give that figure with the \
term it belongs to and say in `note` that it is not split by new and renewal.
- When the report gives two scenarios or dates, take those of the concluded as-is value and say so in `note`."""

_APPRAISAL_MLA_V4_SYSTEM_FULL = _APPRAISAL_MLA_V4_SYSTEM + _APPRAISAL_MLA_V4_RULES
# 2026-11-27 (user): the final transaction memo (FTM) backs up the appraisal when the appraisal is missing or its MLAs
# cannot be read. The FTM states the underwriter's market rents (usually by space or unit type), not the appraiser's:
# the same profiles, terms and assignments, read the same way, from a document that is not an appraisal.
_FTM_MLA_V1_SYSTEM = (
    "This document is a final transaction memo (FTM), not an appraisal: the underwriting memo that sets out the "
    "final assumptions for the transaction. Where it states market rents or leasing assumptions by space type, unit "
    "type or tenant, record them as profiles and terms exactly as printed, and cite the page. Its market rents are "
    "the underwriter's; say so in the note of each profile where the memo does not name a source.\n\n"
    + _APPRAISAL_MLA_V4_SYSTEM_FULL
)

_LOCATE_MLA_SYSTEM = """\
You find the pages of a commercial real estate appraisal report that carry its market leasing assumptions. You read \
the page texts given with the request (text only; the file is not sent).
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. No prose, \
no markdown, no code fences, no keys beyond the schema.
- Give one `pages` entry for each page that carries one of these, with `role`:
  - `mla_table`: the market leasing assumptions table itself (one column or category per space type or tenant group, \
with new and renewal rows, downtime, tenant improvements, leasing commissions, lease terms, often headed "Market \
Leasing Assumptions", "Leasing Assumptions", "MLA" or "Market Leasing Assumption Results").
  - `rent_conclusion`: the narrative market rent or leasing conclusions (rent by suite or space type, free rent, tenant \
improvements or commissions given in the text).
  - `dcf_assumptions`: the discounted cash flow or income approach assumptions (general vacancy, growth, exit cap rate, \
discount rate, holding period, expense growth).
  - `argus_rent_roll`: the appraiser's per-tenant rent roll that names an assumption about subsequent terms or at \
expiry for each tenant.
- A page may carry more than one role: give one entry per role. `page` = the page number as given with the request. \
`quote` = a verbatim quote of at most 200 characters from that page showing the role (the table heading or the line).
- `found` is true when any of these roles is on the pages given; `note` says what you found or that nothing carries \
one. Leave out a page that does not carry one of these roles."""

_MATCH_MLA_SYSTEM = """\
You match each rent-roll suite to one of the market leasing assumption profiles of an appraisal. You are given the \
profiles (each with its label, scope and the floors, size band or area it covers), the appraisal's tenant and suite \
assignments, and the rent-roll suites (suite id, tenant, area, space type, floor, vacant). Text only.
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. No prose, \
no markdown, no code fences, no keys beyond the schema.
- One `matches` row for each rent-roll suite: `suite_id` = the suite as given; `profile_id` = the profile it belongs to, \
or "" when none does; `status` = how it was matched: `named_suite` (an assignment names the suite), `named_tenant` (an \
assignment names the tenant), `floor` (a floor-scope profile covers its floor), `size_band` (its area is in the \
profile's size band), `space_type` (the profile is the only one for its space type), `retail_role` (a retail role \
profile, such as anchor or inline, fits the suite), `inferred` (you chose the profile the suite's area mostly falls in, \
when it spans profiles), or `none` (no profile fits; `profile_id` ""). `note` = a few words on why, when it is not \
plainly one of the above.
- Use only the profile ids and suite ids given. A suite that is vacant takes the profile for its space type when one \
is given; say so in `note`.
- Never invent a profile. `note` (top level) says how many suites were matched by which status."""


# 2026-11-23 (user: "Build the code and logic and prompts for rent schedules"): the rent roll's printed future rent and
# recovery charges, a read of its own (the rent-roll read is not changed: its stored reads stay valid)
_RENT_SCHEDULE_SYSTEM = """\
You read the printed rent and recovery schedules of a commercial real estate rent roll: the dated charges a lease \
bills from given dates, often printed under each tenant as a "rent schedule", "future rent", "rent steps", \
"charge schedule" or "rent escalations" block, with charge codes (base rent, OBR, RNT; CAM, RET, tax, insurance) and \
a date each amount starts. The request lists the rent roll's suites as already read (suite id, tenant, area, current \
monthly rent, lease dates).
Rules:
- Reply with exactly one JSON object that is valid against the JSON Schema supplied with this request. No prose, \
no markdown, no code fences, no keys beyond the schema.
- You record what the rent roll prints. Never compute, extend, escalate or infer a charge the roll does not print. \
Read every page.
- `found` is true when the roll prints any dated future charge (a step after the current one) or a lease end later \
than the expiry column; otherwise false, with empty lists and a `note` saying so. A roll that prints only the \
current monthly charges has no schedule.
- One `charges` entry per printed dated amount: `suite_ids` = the suite ids from the request the charge is for (as \
the request writes them; several when one amount is printed for suites together, for example a tenant's lease \
covering two suites); `kind` "rent" for base rent (any base or minimum rent code) or "recovery" for an expense \
recovery charge (CAM, real estate tax, insurance, operating expense estimate); leave out every other charge \
(parking, storage, signage, utilities metered, late fees). `code` = the charge code or label as printed ("RNT", \
"OBR", "CAM", "RET"; "" when none is printed): each code is its own series of steps. `start` = the date the amount \
starts (YYYY-MM-DD); `end` \
= the date it ends when printed, else ""; `amount` = the printed dollar amount, plain digits ("84552.88"); `basis` \
how that amount is stated: "total_month" (dollars per month), "total_year" (dollars per year), "psf_year" or \
"psf_month" only when the roll prints the charge itself as a rate per square foot and no dollar amount. When the roll \
prints both a dollar amount and a per-square-foot figure, give the dollar amount: a printed per-square-foot column \
may divide by a different area than the suite's.
- Include the charge in force on the rent roll date (the current step) and every later dated step, for rent and for \
recoveries. Each code and date once per suite group; a charge printed again on a later page is not a new charge.
- When a schedule runs past the lease expiry the roll prints for those suites (an extension, a renewal or a signed \
successor lease shown in the schedule), give a `lease_through` entry: `through` = the last day the schedule shows \
the lease running (the printed end of its last step; when the last step has no end, the day before that step's \
anniversary), with the quote.
- `status` "explicit" when the roll says what the charge is, which suites it is for, and its dates; "ambiguous" \
when any of these is a guess (an unlabeled code, an amount that could be monthly or annual, a block that could \
belong to either of two suites, a date that could start or end a step), with the other reading in `note`. An \
ambiguous schedule is not used, so do not guess to avoid it.
- `page` = the page the charge is printed on; `quote` = a verbatim quote of at most 200 characters from that page \
holding the code, date and amount.
- Before answering, check: every amount is a printed dollar amount for the suites named; no charge was made up from \
an escalation rate; dates are in YYYY-MM-DD."""

# v2 (2026-11-24, docs/RENT_ROLL_EDGE_CASES.md H5): renewal and extension options printed after the contracted steps
# ("Option 1 $57.08 (4/1/33)", "Years 26-30 ... 51-55") are not charges and never extend the lease; lease-year
# tables with no dates are left out rather than dated by arithmetic
_RENT_SCHEDULE_V2_RULES = """
- Option periods are not part of the lease. Rent printed for a renewal, extension or purchase option the tenant \
has not exercised ("Option 1", "1st Option", "Renewal Option", "Option Rent", "Extension Term", option periods in a \
table of lease years) is never a `charges` entry and never moves `lease_through`: the lease ends at the end of its \
current term. Leave those rows out and say in `note` that the roll prints option rents. Only when the roll says an \
option has been exercised is its rent a charge. When you cannot tell whether a row is a contracted step or an \
option, give it with `status` "ambiguous".
- A step the roll states by lease year and not by date ("Years 6-10 $82,500", "Year 3: $14.50") has no printed \
start date: never work one out from the commencement date. Leave it out and say so in `note`.
- A step can go down as well as up: give every dated amount as printed."""
_RENT_SCHEDULE_SYSTEM_V2 = _RENT_SCHEDULE_SYSTEM + _RENT_SCHEDULE_V2_RULES

TEMPLATES: dict[str, PromptTemplate] = {
    t.template_id: t
    for t in (
        PromptTemplate(template_id="mapping.v1", task="mapping", system=_MAPPING_SYSTEM, user=_MAPPING_USER),
        PromptTemplate(template_id="extract_appraisal.v1", task="extract_appraisal", system=_APPRAISAL_SYSTEM,
                       user=_EXTRACT_USER),
        PromptTemplate(template_id="extract_osar.v1", task="extract_osar", system=_OSAR_SYSTEM, user=_EXTRACT_USER),
        PromptTemplate(template_id="extract_appraisal.v2", task="extract_appraisal", system=_APPRAISAL_TIE_SYSTEM,
                       user=_EXTRACT_USER),
        PromptTemplate(template_id="extract_statement.v1", task="extract_statement", system=_STATEMENT_SYSTEM,
                       user=_TABLE_USER),
        PromptTemplate(template_id="extract_rent_roll.v1", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM,
                       user=_TABLE_USER),
        PromptTemplate(template_id="extract_floor_plan.v1", task="extract_floor_plan", system=_FLOOR_PLAN_SYSTEM,
                       user=_TABLE_USER),
        # v2 (2026-11-20): the document file itself is attached (PDF); spreadsheets still come as row text
        PromptTemplate(template_id="extract_appraisal.v3", task="extract_appraisal", system=_APPRAISAL_TIE_SYSTEM,
                       user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_osar.v2", task="extract_osar", system=_OSAR_SYSTEM, user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_statement.v2", task="extract_statement",
                       system=_STATEMENT_SYSTEM.replace(" A program checks every line against the page.", ""),
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_rent_roll.v2", task="extract_rent_roll",
                       system=_RENT_ROLL_SYSTEM.replace(" A program checks every entry against its source row.", "")
                       .replace(_ROWS_V1, _ROWS_V2 + _ONCE_PER_UNIT), user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_floor_plan.v2", task="extract_floor_plan",
                       system=_FLOOR_PLAN_SYSTEM.replace(" A program checks every entry against its source row.", "")
                       .replace(_ROWS_V1_FP, _ROWS_V2), user=_TABLE_USER_V2),
        # v3 (2026-11-20): status first, rent defined, self-check before answering, true claims about checking
        PromptTemplate(template_id="extract_appraisal.v4", task="extract_appraisal", system=_APPRAISAL_SYSTEM_V3,
                       user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_osar.v3", task="extract_osar", system=_OSAR_SYSTEM_V3, user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_statement.v3", task="extract_statement", system=_STATEMENT_SYSTEM_V3,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_rent_roll.v3", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM_V3,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_floor_plan.v3", task="extract_floor_plan", system=_FLOOR_PLAN_SYSTEM_V3,
                       user=_TABLE_USER_V2),
        # 2026-11-20: unit-mix types need only the mix; with no printed summary MetIQ builds it from the whole roll
        PromptTemplate(template_id="extract_unit_mix.v2", task="extract_floor_plan", system=_UNIT_MIX_SYSTEM,
                       user=_TABLE_USER_V2),
        # v4 (2026-11-20): non-revenue units, rent vs all charges, statement basis and column order, tie tolerance
        PromptTemplate(template_id="extract_appraisal.v5", task="extract_appraisal", system=_APPRAISAL_SYSTEM_V4,
                       user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_statement.v4", task="extract_statement", system=_STATEMENT_SYSTEM_V4,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_rent_roll.v5", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM_V4,
                       user=_TABLE_USER_V2),
        # v6 (2026-11-21, user: "move any and all classification to AI" / "We should not be using any regular
        # expressions"): each suite's space type and recovery structure are MetIQ's call, not a code alias table
        PromptTemplate(template_id="extract_rent_roll.v6", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM_V6,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_rent_roll.v7", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM_V7,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_floor_plan.v5", task="extract_floor_plan", system=_FLOOR_PLAN_SYSTEM_V4,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_unit_mix.v5", task="extract_floor_plan", system=_UNIT_MIX_SYSTEM_V3,
                       user=_TABLE_USER_V2),
        # 2026-11-20 (user: "We do not need to mask anything"): nothing sent to MetIQ is masked, so the rule about
        # TENANT_001 / PROPERTY_001 / LOAN_001 tokens is dropped; otherwise the texts of the versions they replace
        PromptTemplate(template_id="mapping.v2", task="mapping", system=_unmasked(_MAPPING_SYSTEM), user=_MAPPING_USER),
        PromptTemplate(template_id="extract_appraisal.v6", task="extract_appraisal",
                       system=_unmasked(_APPRAISAL_SYSTEM_V4), user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_appraisal.v7", task="extract_appraisal",  # no tie-out (avm extract-appraisal)
                       system=_unmasked(_APPRAISAL_SYSTEM), user=_EXTRACT_USER),
        PromptTemplate(template_id="extract_osar.v4", task="extract_osar", system=_unmasked(_OSAR_SYSTEM_V3),
                       user=_EXTRACT_USER_V2),
        PromptTemplate(template_id="extract_statement.v5", task="extract_statement",
                       system=_unmasked(_STATEMENT_SYSTEM_V4), user=_TABLE_USER_V2),
        # extract_rent_roll / extract_floor_plan / extract_unit_mix stay on v5 (2026-11-21): dropping only the token
        # sentence is not a real change, and their versions are in the rent-roll store keys (avm.ingest.collateral),
        # so a bump would force every stored rent-roll read to be paid for again
        # 2026-11-21 (user: "Store negatives as negatives"): statement amounts keep their printed sign, so a credit
        # inside a category nets against it; deductions are still deducted however printed.  Otherwise the v5 text
        PromptTemplate(template_id="extract_statement.v6", task="extract_statement", system=_STATEMENT_SYSTEM_V6,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_statement.v7", task="extract_statement", system=_STATEMENT_SYSTEM_V7,
                       user=_TABLE_USER_V2),
        # v8 (2026-11-21, user: "We should not be using any regular expressions"): a separately printed admin fee
        # in recoveries is MetIQ's line code, not a label pattern in recovery calibration
        PromptTemplate(template_id="extract_statement.v8", task="extract_statement", system=_STATEMENT_SYSTEM_V8,
                       user=_TABLE_USER_V2),
        # v9 (2026-11-21): rent for any leased space (storage, basement) is base_rent, never other_income
        PromptTemplate(template_id="extract_statement.v9", task="extract_statement", system=_STATEMENT_SYSTEM_V9,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_statement.v10", task="extract_statement", system=_STATEMENT_SYSTEM_V10,
                       user=_TABLE_USER_V2),
        # v11 (2026-11-22): apartment, self-storage and seniors statements only; commercial rent there is other_income
        PromptTemplate(template_id="extract_statement.v11", task="extract_statement", system=_STATEMENT_SYSTEM_V11,
                       user=_TABLE_USER_V2),
        # v12 (2026-11-23): leased types; tax recoveries printed on their own line are tax_reimbursement
        PromptTemplate(template_id="extract_statement.v12", task="extract_statement", system=_STATEMENT_SYSTEM_V12,
                       user=_TABLE_USER_V2),
        # 2026-11-21: document kind and dates from the first two pages (avm.ai.classify; a small model)
        PromptTemplate(template_id="classify_document.v1", task="classify_document", system=_CLASSIFY_SYSTEM,
                       user=_CLASSIFY_USER),
        # v2 (2026-11-21, user: "move any and all classification to AI"): also the property type / subtype and each
        # statement column's basis; a date in the file name when the pages print none
        PromptTemplate(template_id="classify_document.v2", task="classify_document", system=_CLASSIFY_SYSTEM_V2,
                       user=_CLASSIFY_USER),
        PromptTemplate(template_id="classify_document.v3", task="classify_document", system=_CLASSIFY_SYSTEM_V3,
                       user=_CLASSIFY_USER),
        # v4 (2026-11-27): a final transaction memo is its own kind (the back-up for the appraisal's market leasing) and
        # hotel is a property type; earlier texts are unchanged
        PromptTemplate(template_id="classify_document.v4", task="classify_document", system=_CLASSIFY_SYSTEM_V4,
                       user=_CLASSIFY_USER),
        PromptTemplate(template_id="extract_appraisal_mla.v1", task="extract_appraisal_mla",
                       system=_APPRAISAL_MLA_SYSTEM, user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_appraisal_mla.v2", task="extract_appraisal_mla",
                       system=_APPRAISAL_MLA_SYSTEM_V2, user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_appraisal_mla.v3", task="extract_appraisal_mla",
                       system=_APPRAISAL_MLA_SYSTEM_V3, user=_TABLE_USER_V2),
        # 2026-11-26 (MLA v2 plan): profiles, terms and tenant assignments; a new read, the v1-v3 reads stay valid
        PromptTemplate(template_id="extract_appraisal_mla.v4", task="extract_appraisal_mla",
                       system=_APPRAISAL_MLA_V4_SYSTEM_FULL, user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_ftm_mla.v1", task="extract_appraisal_mla",
                       system=_FTM_MLA_V1_SYSTEM, user=_TABLE_USER_V2),
        PromptTemplate(template_id="locate_appraisal_mla.v1", task="locate_appraisal_mla",
                       system=_LOCATE_MLA_SYSTEM, user=_TEXT_TASK_USER),
        PromptTemplate(template_id="match_mla_profiles.v1", task="match_mla_profiles",
                       system=_MATCH_MLA_SYSTEM, user=_TEXT_TASK_USER),
        PromptTemplate(template_id="extract_rent_schedule.v1", task="extract_rent_schedule",
                       system=_RENT_SCHEDULE_SYSTEM, user=_TABLE_USER_V2),
        # 2026-11-24 (docs/RENT_ROLL_EDGE_CASES.md): lease term instead of an expiration date, month-year dates,
        # non-collateral space left out, suite numbers repeated across buildings; options are never schedule steps
        PromptTemplate(template_id="extract_rent_roll.v8", task="extract_rent_roll", system=_RENT_ROLL_SYSTEM_V8,
                       user=_TABLE_USER_V2),
        PromptTemplate(template_id="extract_rent_schedule.v2", task="extract_rent_schedule",
                       system=_RENT_SCHEDULE_SYSTEM_V2, user=_TABLE_USER_V2),
    )
}

EXTRACT_TASKS = frozenset(t.task for t in TEMPLATES.values() if t.task != "mapping")
"""Tasks whose request carries document text (backends refuse them unless ``ai.allow_document_text``)."""

TEMPLATE_FOR_TASK = {"appraisal": "extract_appraisal.v7", "osar_pdf": "extract_osar.v4",
                     "appraisal_tieout": "extract_appraisal.v6", "operating_statement": "extract_statement.v12",
                     "operating_statement_units": "extract_statement.v11",
                     "rent_roll": "extract_rent_roll.v8", "rent_roll_summary": "extract_floor_plan.v5",
                     "rent_roll_mix": "extract_unit_mix.v5", "classify": "classify_document.v4",
                     "appraisal_mla": "extract_appraisal_mla.v3", "rent_schedule": "extract_rent_schedule.v2",
                     "appraisal_mla_v4": "extract_appraisal_mla.v4", "ftm_mla_v4": "extract_ftm_mla.v1", "appraisal_locate": "locate_appraisal_mla.v1",
                     "match_mla_profiles": "match_mla_profiles.v1"}


def template_sha256(t: PromptTemplate) -> str:
    """SHA-256 of the template's canonical JSON (id, task, system, user)."""
    return sha256_hex(canonical_json(t))


def get_template(template_id: str) -> PromptTemplate:
    try:
        return TEMPLATES[template_id]
    except KeyError:
        raise KeyError(f"unknown prompt template {template_id!r}; known: {sorted(TEMPLATES)}") from None


def build_request_body(template: PromptTemplate, payload: dict[str, Any], doc_type: str,
                       attachments: tuple[Any, ...] = ()) -> bytes:
    """The exact bytes handed to a backend.

    ``payload`` is ``{"request": ..., "response_schema": ...}``, sent as is
    (nothing is masked or redacted).  The body is canonical JSON with keys ``task``,
    ``prompt_template_id``, ``prompt_sha256``, ``system``, ``user``,
    ``response_schema``; every backend builds its call from these bytes only.
    """
    system, user = template.render(payload["request"], doc_type)
    body = {
        "task": template.task,
        "prompt_template_id": template.template_id,
        "prompt_sha256": template.sha256,
        "system": system,
        "user": user,
        "response_schema": payload["response_schema"],
    }
    if attachments:  # named by sha only: the bytes go to the backend beside the body, never into it (or the audit)
        body["attachments"] = [{"media_type": a.media_type, "sha256": a.sha256} for a in attachments]
    return canonical_json(body).encode("utf-8")


__all__ = [
    "EXTRACT_TASKS",
    "PromptTemplate",
    "TEMPLATES",
    "TEMPLATE_FOR_TASK",
    "build_request_body",
    "get_template",
    "template_sha256",
]
