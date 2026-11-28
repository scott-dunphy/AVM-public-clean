"""Table extractions for the prepare step: operating statements and rent rolls, plus the ``tie_out`` block.

Used by ``avm prepare-loan`` (``avm.ingest.collateral``) through ``avm.ai.provider``.

* ``operating_statement``: the model lists every printed line with the engine
  line code it maps to, the amounts per period, a verbatim quote and the page.
  A workbook comes as one page per sheet (``Sheet: <name>`` then one
  ``R{n}: a | b | c`` line per row); several tabs can give several periods, so
  a line has an amount only in the periods its tab gives (``""`` elsewhere).
  ``properties``: every property the document covers (optional in a reply).
* ``rent_roll``: MetIQ reads every rent roll (no code parse).  A spreadsheet's
  page text is the sheet with one ``R{n}:`` line per source row; the model
  returns one entry per unit/suite with the source row number.
* ``tie_out``: every extraction prompt asks the model to recompute totals from
  what it extracted and compare them with the document's own totals.  The
  block is recorded, never trusted: the caller recomputes each check in code.

Wire schemas follow the same rules as ``avm.ai.schemas``: every key required,
no unions, ``""`` / ``"unknown"`` sentinels for absent values.
"""

from __future__ import annotations

import math

from datetime import date
from typing import Any

from avm.contracts import LineCode
from avm.contracts.text import alnum_only
from avm.contracts.prepare import (
    ScheduleCharge,
    ScheduleProposal,
    ScheduleReadLeaseEnd,
    MlaAssignment,
    MlaEntry,
    MlaMatch,
    MlaProfile,
    MlaProposal,
    MlaProposalV2,
    MlaTerm,
    PageTally,
    RentRollEntry,
    RentRollProposal,
    StatedFigure,
    StatementLine,
    StatementPeriod,
    StatementProposal,
    TieOutCheck,
)
from avm.ai.errors import ProposalRejected
from avm.contracts.base import Contract

MAX_QUOTE = 300
MAX_LINES = 1500
MAX_PERIODS = 72
"""Statement caps (2026-11-21: a workbook with several tabs, e.g. three years of monthly T-12 tabs plus a budget tab,
gives many periods and repeats its lines per tab)."""
MAX_PROPERTIES = 50
MAX_RR_ROWS = 2000
TABLE_DOC_TYPES = ("operating_statement", "rent_roll", "rent_roll_summary", "rent_roll_mix")
"""``rent_roll_summary``: only the floor-plan / unit-mix summary rows of a rent roll's last pages (same schema and
row check as ``rent_roll``)."""

PACKAGE_ONLY_CODES = (LineCode.FRANCHISE_FEE, LineCode.INCENTIVE_FEE)
"""Hotel fee lines a loan package may use (2026-11-27); not offered to MetIQ, so its prompts and schemas are unchanged."""

STATEMENT_CODES: tuple[str, ...] = tuple(c.value for c in LineCode
                                         if c not in (LineCode.OCCUPANCY, LineCode.DSCR, *PACKAGE_ONLY_CODES)) + (
    "memo",
)
"""Line codes the model may assign; ``memo`` = a printed line that is not an engine line (gross potential revenue
subtotal, net rental income, "of which recoverable", ...).  It is kept for tie-outs and never written as a row."""

STATEMENT_TIE_CHECKS = ("egi", "total_opex", "noi")
PERIOD_BASIS = ("actual", "budget", "pro_forma", "variance", "unknown")
APPRAISAL_TIE_CHECKS = ("noi_from_egi_less_expenses", "value_from_noi_over_cap")
RENT_ROLL_TIE_CHECKS = (
    "unit_count", "total_sf", "occupied_count", "occupancy_pct", "inplace_rent_monthly", "inplace_rent_annual",
    "market_rent_monthly", "loss_to_lease", "vacancy_at_market", "total_charges_monthly",
)  # fmt: skip
RENT_ROLL_STATED = RENT_ROLL_TIE_CHECKS + ("gross_potential_rent_annual", "loss_to_lease_annual", "vacancy_at_market_annual",
                                           "non_revenue_count", "other_units_count")
RR_STATUS = ("occupied", "vacant", "non_revenue")
RR_TEXT_FIELDS = ("suite_id", "tenant_name", "unit_type", "recovery_type")
RR_NUM_FIELDS = (
    "area_sf", "rent_monthly", "rent_annual", "rent_psf_year", "market_rent_monthly", "market_rent_psf_year",
    "renewal_prob", "unit_count", "occupied_units", "non_revenue_units", "other_charges_monthly",
    "vacant_market_rent_monthly",
)  # fmt: skip
RR_DATE_FIELDS = ("lease_start", "lease_exp")
RR_OPTIONAL_FIELDS = ("non_revenue_units", "other_charges_monthly", "vacant_market_rent_monthly")
SPACE_TYPES = ("office", "retail", "storage", "warehouse", "flex", "inline", "anchor", "junior_anchor", "pad",
               "food_court", "kiosk", "outparcel", "wholesale", "colo", "powered_shell", "other")
"""Leased space types MetIQ gives each suite (extract_rent_roll.v6, 2026-11-21: no code maps the printed type)."""
RECOVERY_STRUCTURES = ("net", "base_year", "gross", "none")
"""How a suite's lease recovers expenses, MetIQ's call (v6): net (NNN, pro rata), base_year (expense stop, modified
gross), gross (full service), none."""
RR_ENUM_FIELDS = ("space_type", "recovery_structure")
RR_RECOVERY_FIELDS = ("base_year", "pro_rata_share", "expense_stop_psf_year", "recoveries_monthly")
"""Leased suites' recovery terms as the roll prints them (extract_rent_roll.v7, 2026-11-23, user: build recoveries
tenant by tenant): base year, pro rata share, expense stop $/SF/yr, and the monthly recovery charges billed
(MetIQ adds up the charge codes that are expense recoveries; no code reads the charge codes)."""
RR_TERM_FIELDS = ("lease_term_months", "escalation_pct")
RR_SIGNED_FIELDS = ("escalation_pct", "expense_stop_psf_year", "recoveries_monthly")
"""Rent-roll figures read with their sign (``parse_signed_amount``): a decrease or a credit is kept, then blanked."""
"""extract_rent_roll.v8, 2026-11-24.  ``lease_term_months``: a lease printed as a commencement date and a term with
no expiration date; MetIQ gives the printed term in months and the prepare step adds it to ``lease_start``
(arithmetic on the read).  ``escalation_pct``: a printed annual rent escalation as a decimal (H4); the suite's
in-place escalation, the rest of its cohort keeping the library rate."""
MAX_LEASE_TERM_MONTHS = 1200.0
MAX_ESCALATION_PCT = 0.10

MLA_FIELDS = (
    "market_rent", "market_rent_growth", "rent_escalation", "renewal_probability", "renewal_rent_adjustment",
    "term_new_months", "term_renewal_months", "downtime_months", "free_rent_new_months", "free_rent_renewal_months",
    "ti_new", "ti_renewal", "lc_new", "lc_renewal", "recovery_type", "recovery_structure", "area_sf",
    "general_vacancy_pct",
    "credit_loss_pct", "expense_growth", "tax_growth", "mgmt_fee_pct", "reserves", "holding_period_years",
)  # fmt: skip
"""Market leasing assumptions MetIQ reads from an appraisal (``extract_appraisal_mla.v1``).  Per space type: market
rent through recovery type and area; property-wide (``space_type`` "property"): vacancy through holding period."""
MLA_UNITS = ("usd_psf_year", "usd_psf_month", "usd_unit_month", "usd_unit_year", "usd_year", "usd_month", "usd_psf",
             "usd", "rate", "months", "years", "sf", "text")
"""``rate`` = a decimal share (65% -> 0.65); ``text`` = a term that is not one number (kept in ``MlaEntry.text``)."""
MLA_RECOVERY_STRUCTURES = ("net", "base_year", "gross")
"""``recovery_structure`` entries (extract_appraisal_mla.v3): MetIQ's class of the space type's printed recovery type."""
MLA_SPACE_TYPES = SPACE_TYPES + ("residential", "property")
"""MetIQ's space type for an MLA column: a leased space type, ``residential`` (an apartment / seniors / storage unit
type) or ``property`` (an assumption for the whole property)."""
MAX_MLA_ENTRIES = 600
SCHEDULE_BASES = ("psf_year", "psf_month", "total_year", "total_month")
"""Units of a printed schedule charge (``RentBasis`` values): $/SF/yr, $/SF/mo, $/yr, $/mo."""
SCHEDULE_STATUS = ("explicit", "ambiguous")
MAX_SCHEDULE_CHARGES = 3000


# ---------------------------------------------------------------- wire schemas


def _s(values=None) -> dict[str, Any]:
    return {"type": "string", "enum": list(dict.fromkeys(values))} if values else {"type": "string"}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _arr(items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "array", "items": items}


def tie_out_schema(checks: tuple[str, ...]) -> dict[str, Any]:
    return _arr(_obj({
        "check": _s(checks), "period": _s(), "stated_in_document": {"type": "boolean"}, "stated": {"type": "number"},
        "recomputed": {"type": "number"}, "difference": {"type": "number"}, "ties": {"type": "boolean"}, "note": _s(),
    }))


def _pages_enum(pages: list[int]) -> dict[str, Any]:
    return {"type": "integer", "enum": pages} if pages else {"type": "integer"}


def statement_response_schema(pages: list[int]) -> dict[str, Any]:
    return _obj({
        "periods": _arr(_obj({"label": _s(), "end_date": _s(), "months": {"type": "integer"},
                              "basis": _s(PERIOD_BASIS), "header_quote": _s()})),
        "column_order": _s(("oldest_first", "newest_first", "unknown")), "column_order_quote": _s(),
        "scale": _s(("1", "1000", "1000000")), "scale_quote": _s(),
        "lines": _arr(_obj({
            "label": _s(), "line_code": _s(STATEMENT_CODES), "page": _pages_enum(pages), "quote": _s(),
            "amounts": _arr({"type": "string"}), "recoverable": _s(("true", "false", "unknown")), "mapping_note": _s(),
        })),
        "tie_out": tie_out_schema(STATEMENT_TIE_CHECKS),
        "properties": _arr(_s()),
    })


def mla_response_schema(pages: list[int]) -> dict[str, Any]:
    """``appraisal_mla``: one entry per printed assumption and space type (no unions, every key required)."""
    return _obj({
        "found": {"type": "boolean"},
        "note": _s(),
        "assumptions": _arr(_obj({
            "space_type_label": _s(), "space_type": _s(MLA_SPACE_TYPES), "name": _s(MLA_FIELDS), "value": _s(),
            "unit": _s(MLA_UNITS), "page": _pages_enum(pages), "quote": _s(),
        })),
    })


def schedule_response_schema(pages: list[int], suites: list[str]) -> dict[str, Any]:
    """``rent_schedule``: each printed dated charge for the supplied suites (``suites`` = the rent-roll suite ids the
    request lists; an enum so MetIQ matches the schedule to them), and later lease ends."""
    sid = _s(suites) if suites else _s()
    return _obj({
        "found": {"type": "boolean"},
        "note": _s(),
        "charges": _arr(_obj({
            "suite_ids": _arr(sid), "kind": _s(("rent", "recovery")), "code": _s(), "start": _s(), "end": _s(),
            "amount": _s(),
            "basis": _s(SCHEDULE_BASES), "status": _s(SCHEDULE_STATUS), "page": _pages_enum(pages), "quote": _s(),
            "note": _s(),
        })),
        "lease_through": _arr(_obj({
            "suite_ids": _arr(sid), "through": _s(), "status": _s(SCHEDULE_STATUS), "page": _pages_enum(pages),
            "quote": _s(), "note": _s(),
        })),
    })


def rent_roll_response_schema(pages: list[int], tallies: bool = False, leased: bool = False) -> dict[str, Any]:
    """``tallies``: the unit-mix read also returns what each page lists (its own count, summed by the program)."""
    row = {"row_no": {"type": "integer"}, "status": _s(RR_STATUS)}
    row.update({k: _s() for k in RR_TEXT_FIELDS + RR_NUM_FIELDS + RR_DATE_FIELDS})
    if leased:
        row.update({"space_type": _s(("", *SPACE_TYPES)), "recovery_structure": _s(("", *RECOVERY_STRUCTURES))})
        row.update({k: _s() for k in RR_RECOVERY_FIELDS + RR_TERM_FIELDS})
    props: dict[str, Any] = {
        "rows": _arr(_obj(row)),
        "stated": _arr(_obj({"figure": _s(RENT_ROLL_STATED), "value": _s(), "page": _pages_enum(pages), "quote": _s()})),
        "tie_out": tie_out_schema(RENT_ROLL_TIE_CHECKS),
    }
    if tallies:
        props["page_tallies"] = _arr(_obj({"page": _pages_enum(pages), "units": _s(), "occupied": _s(),
                                           "rent_monthly": _s()}))
    return _obj(props)


# ---------------------------------------------------------------- validation


def _keys(data: Any, allowed: tuple[str, ...], what: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProposalRejected(f"{what} is not an object")
    extra = sorted(set(data) - set(allowed))
    missing = [k for k in allowed if k not in data]
    if extra or missing:
        raise ProposalRejected(f"{what}: unexpected keys {extra} / missing keys {missing}")
    return data


def _list(v: Any, what: str, cap: int) -> list:
    if not isinstance(v, list):
        raise ProposalRejected(f"{what} is not a list")
    if len(v) > cap:
        raise ProposalRejected(f"{what}: more than {cap} entries")
    return v


def _str(v: Any, what: str, cap: int = 500) -> str:
    if not isinstance(v, str):
        raise ProposalRejected(f"{what} is not a string")
    if len(v) > cap:
        raise ProposalRejected(f"{what}: longer than {cap} chars")
    return v


def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
        raise ProposalRejected(f"{what} is not a finite number")
    return float(v)


_CREDIT_SUFFIXES = ("credit.", "credit", "cr.", "cr")
"""A trailing CR / credit marks a credit (matched without a regular expression, 2026-11-21)."""
DEDUCTION_LINE_CODES = frozenset({LineCode.VACANCY_LOSS.value, LineCode.CREDIT_LOSS.value, LineCode.CONCESSIONS.value})
"""Revenue deductions: stored as positive magnitudes whatever sign they were printed with (consumers subtract them).
Equal to ``avm.validation.ops_checks.DEDUCTION_CODES`` (pinned by a test)."""


def parse_signed_amount(text: str, what: str) -> float | None:
    """A printed amount with its printed sign (2026-11-21, user: "Store negatives as negatives").

    ``""`` / ``"-"`` -> None; ``"$1,200"`` -> 1200.0; ``"(1,200)"``, ``"-1,200"``, ``"1,200-"``, ``"1,200 CR"``,
    ``"($1,200)"`` -> -1200.0."""
    t = _str(text, what, 40).strip().replace(",", "").replace("$", "").strip()  # inner spaces kept: "1 2" is no number
    if t in ("", "-"):
        return None
    neg = False
    low = t.casefold()
    suf = next((x for x in _CREDIT_SUFFIXES if low.endswith(x) and len(t) > len(x)), None)
    if suf is not None:
        t, neg = t[:-len(suf)].rstrip(), True
    if len(t) > 2 and t.startswith("(") and t.endswith(")"):
        t, neg = t[1:-1].strip(), not neg
    if len(t) > 1 and t.endswith("-") and t[0] not in "+-":
        t, neg = t[:-1].rstrip(), not neg
    if "(" in t or ")" in t:
        raise ProposalRejected(f"{what}: {text!r} is not a number")
    try:
        v = float(t)
    except ValueError:
        raise ProposalRejected(f"{what}: {text!r} is not a number") from None
    if not math.isfinite(v):
        raise ProposalRejected(f"{what}: non-finite")
    return -v if neg else v


def deduction_magnitudes(line_code: str, amounts: tuple[float | None, ...]) -> tuple[float | None, ...]:
    """A deduction line's amounts as positive magnitudes (printed ``(5,000)`` or ``5,000`` -> 5000); any other line's
    amounts unchanged."""
    if line_code not in DEDUCTION_LINE_CODES:
        return amounts
    return tuple(None if a is None else abs(a) for a in amounts)


def parse_amount(text: str, what: str) -> float | None:
    """``""`` -> None; ``"(1,200)"`` / ``"-1200"`` / ``"$1,200"`` -> magnitude 1200.0.  Rent-roll figures, counts and
    stated totals; operating-statement amounts keep their sign (``parse_signed_amount``)."""
    t = _str(text, what, 40).strip().replace(",", "").replace("$", "").replace("(", "").replace(")", "")
    if t in ("", "-"):
        return None
    try:
        v = float(t)
    except ValueError:
        raise ProposalRejected(f"{what}: {text!r} is not a number") from None
    if not math.isfinite(v):
        raise ProposalRejected(f"{what}: non-finite")
    return abs(v)


def _date(text: str, what: str) -> date | None:
    t = _str(text, what, 20).strip()
    if not t:
        return None
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise ProposalRejected(f"{what}: {text!r} is not an ISO date") from None


def _enum(v: Any, allowed: tuple[str, ...], what: str) -> str:
    s = _str(v, what, 60)
    by = {a.casefold(): a for a in allowed}
    if s.casefold() not in by:
        raise ProposalRejected(f"{what}: {s!r} not allowed")
    return by[s.casefold()]


def validate_mla(data: Any, page_nos: set[int]) -> MlaProposal:
    """An ``appraisal_mla`` reply as returned: the top level checked strictly (a malformed reply is rejected), then
    each assumption on its own.  An assumption that is bad (unknown name or enum, page not supplied, no quote, no
    value, a repeat) is left out and named in ``note``; a long note is clipped, never rejected (batches run
    unattended: one bad entry never loses a chunk of the appraisal).  Nothing is compared with anything (the
    appraisal is taken as stated)."""
    data = _keys(data, ("found", "note", "assumptions"), "response")
    if not isinstance(data["found"], bool):
        raise ProposalRejected("found must be a boolean")
    dropped: list[str] = []
    entries: list[MlaEntry] = []
    seen: set[tuple[str, str]] = set()
    for i, a in enumerate(_list(data["assumptions"], "assumptions", MAX_MLA_ENTRIES)):
        w = f"assumptions[{i}]"
        try:
            entry = _mla_entry(a, w, page_nos)
        except ProposalRejected as e:
            dropped.append(str(e))
            continue
        key = (entry.space_type_label, entry.name)
        if key in seen:
            dropped.append(f"{w}: {entry.name} for {entry.space_type_label or 'the property'!r} given twice")
            continue
        seen.add(key)
        entries.append(entry)
    found = data["found"]
    if entries and not found:
        dropped.append("found was false but assumptions were given: read as found")
        found = True
    note = data["note"] if isinstance(data["note"], str) else ""
    if dropped:
        note = "; ".join(["left out: " + "; ".join(dropped)] + ([note.strip()] if note.strip() else []))
    return MlaProposal(found=found, note=note[:500].strip(), entries=tuple(entries))


def _mla_entry(a: Any, w: str, page_nos: set[int]) -> MlaEntry:
    """One ``assumptions`` item; raises ``ProposalRejected`` for the caller to drop it."""
    a = _keys(a, ("space_type_label", "space_type", "name", "value", "unit", "page", "quote"), w)
    label = _str(a["space_type_label"], f"{w}.space_type_label", 120).strip()
    name = _enum(a["name"], MLA_FIELDS, f"{w}.name")
    if isinstance(a["page"], bool) or not isinstance(a["page"], int) or a["page"] not in page_nos:
        raise ProposalRejected(f"{w}.page {a['page']!r} is not a supplied page")
    quote = _str(a["quote"], f"{w}.quote", MAX_QUOTE).strip()
    if not quote:
        raise ProposalRejected(f"{w}: empty quote")
    unit = _enum(a["unit"], MLA_UNITS, f"{w}.unit")
    raw = _str(a["value"], f"{w}.value", 200).strip()
    if name == "recovery_structure":  # MetIQ's classification of the printed recovery type (v3)
        if raw not in MLA_RECOVERY_STRUCTURES:
            raise ProposalRejected(f"{w}: recovery_structure {raw!r} is not a class")
        unit = "text"
    if not raw:
        raise ProposalRejected(f"{w}: empty value (leave an assumption that is not printed out)")
    value = None
    if unit != "text":
        try:
            value = parse_signed_amount(raw, f"{w}.value")
        except ProposalRejected:
            unit = "text"  # one figure written with words or signs ("65%", "N/A") is kept as printed, not fatal
        else:
            if value is None:
                raise ProposalRejected(f"{w}: {name} printed as '-' (not applicable)")
    return MlaEntry(space_type_label=label, space_type=_enum(a["space_type"], MLA_SPACE_TYPES, f"{w}.space_type"),
                    name=name, value=value, text=raw if unit == "text" else "", unit=unit, page=a["page"], quote=quote)


def validate_schedule(data: Any, page_nos: set[int], suites: set[str] | None = None) -> ScheduleProposal:
    """A ``rent_schedule`` reply: every key present, enums, dates and pages checked, amounts parsed.  A charge that
    names no supplied suite, has no date or no amount is left out and said in ``note`` (batches run unattended: a
    bad entry never rejects the whole read); a malformed reply is rejected.  ``suites`` ``None``: any suite id (a
    document JSON made outside the app; the valuation matches them to the rent roll)."""
    data = _keys(data, ("found", "note", "charges", "lease_through"), "response")
    if not isinstance(data["found"], bool):
        raise ProposalRejected("found must be a boolean")
    dropped: list[str] = []

    def ids(v: Any, what: str) -> tuple[str, ...]:
        got = tuple(x for x in dict.fromkeys(_str(x, what, 80).strip() for x in _list(v, what, 500)) if x)
        if suites is not None and any(x not in suites for x in got):
            return ()  # a suite not on the roll: the charge's split would be wrong, so the charge is left out
        return got

    def page(v: Any, what: str) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v not in page_nos:
            raise ProposalRejected(f"{what} {v!r} is not a supplied page")
        return v

    charges: list[ScheduleCharge] = []
    for i, c in enumerate(_list(data["charges"], "charges", MAX_SCHEDULE_CHARGES)):
        w = f"charges[{i}]"
        c = _keys(c, ("suite_ids", "kind", "code", "start", "end", "amount", "basis", "status", "page", "quote", "note"),
                  w)
        sids = ids(c["suite_ids"], f"{w}.suite_ids")
        try:
            start, end = _date(c["start"], f"{w}.start"), _date(c["end"], f"{w}.end")
            amount = parse_signed_amount(c["amount"], f"{w}.amount")
        except ProposalRejected as e:
            dropped.append(str(e))
            continue
        if not sids or start is None or amount is None or amount < 0:
            dropped.append(f"{w}: no rent-roll suite, start date or amount")
            continue
        charges.append(ScheduleCharge(
            suite_ids=sids, kind=_enum(c["kind"], ("rent", "recovery"), f"{w}.kind"),
            code=_str(c["code"], f"{w}.code", 40).strip(), start=start, end=end,
            amount=amount, basis=_enum(c["basis"], SCHEDULE_BASES, f"{w}.basis"),
            status=_enum(c["status"], SCHEDULE_STATUS, f"{w}.status"), page=page(c["page"], f"{w}.page"),
            quote=_str(c["quote"], f"{w}.quote", MAX_QUOTE).strip(), note=_str(c["note"], f"{w}.note", 500).strip()))
    ends: list[ScheduleReadLeaseEnd] = []
    for i, e in enumerate(_list(data["lease_through"], "lease_through", 500)):
        w = f"lease_through[{i}]"
        e = _keys(e, ("suite_ids", "through", "status", "page", "quote", "note"), w)
        sids = ids(e["suite_ids"], f"{w}.suite_ids")
        try:
            through = _date(e["through"], f"{w}.through")
        except ProposalRejected as x:
            dropped.append(str(x))
            continue
        if not sids or through is None:
            dropped.append(f"{w}: no rent-roll suite or date")
            continue
        ends.append(ScheduleReadLeaseEnd(
            suite_ids=sids, through=through, status=_enum(e["status"], SCHEDULE_STATUS, f"{w}.status"),
            page=page(e["page"], f"{w}.page"), quote=_str(e["quote"], f"{w}.quote", MAX_QUOTE).strip(),
            note=_str(e["note"], f"{w}.note", 500).strip()))
    note = _str(data["note"], "note", 1000).strip()
    if dropped:
        note = (note + "; " if note else "") + f"{len(dropped)} entries left out ({'; '.join(dropped[:5])})"
    found = data["found"] and bool(charges or ends)
    return ScheduleProposal(found=found, note=note, charges=tuple(charges), lease_through=tuple(ends))


def validate_tie_out(data: Any, checks: tuple[str, ...]) -> tuple[TieOutCheck, ...]:
    out = []
    for i, t in enumerate(_list(data, "tie_out", 200)):
        t = _keys(t, ("check", "period", "stated_in_document", "stated", "recomputed", "difference", "ties", "note"),
                  f"tie_out[{i}]")
        if not isinstance(t["ties"], bool) or not isinstance(t["stated_in_document"], bool):
            raise ProposalRejected(f"tie_out[{i}]: ties / stated_in_document must be booleans")
        out.append(TieOutCheck(
            check=_enum(t["check"], checks, f"tie_out[{i}].check"), period=_str(t["period"], "period", 60),
            stated=_num(t["stated"], "stated") if t["stated_in_document"] else None,
            recomputed=_num(t["recomputed"], "recomputed"), difference=_num(t["difference"], "difference"),
            ties=t["ties"], note=_str(t["note"], "note", 1000)))
    return tuple(out)


def validate_statement(data: dict[str, Any], page_nos: set[int]) -> StatementProposal:
    # optional: column order added 2026-11-20, properties 2026-11-21 (earlier replies and fakes still validate)
    data = {"column_order": "unknown", "column_order_quote": "", "properties": [], **data}
    _keys(data, ("periods", "lines", "tie_out", "scale", "scale_quote", "column_order", "column_order_quote",
                 "properties"), "response")
    scale = float(_enum(data["scale"], ("1", "1000", "1000000"), "scale"))
    periods = []
    for i, p in enumerate(_list(data["periods"], "periods", MAX_PERIODS)):
        if isinstance(p, dict):
            p = {"basis": "unknown", "header_quote": "", **p}
        p = _keys(p, ("label", "end_date", "months", "basis", "header_quote"), f"periods[{i}]")
        m = p["months"]
        if isinstance(m, bool) or not isinstance(m, int) or not 0 <= m <= 24:
            raise ProposalRejected(f"periods[{i}].months must be an integer 0-24")
        periods.append(StatementPeriod(label=_str(p["label"], "label", 60), end_date=_date(p["end_date"], "end_date"),
                                       months=m or None, basis=_enum(p["basis"], PERIOD_BASIS, "basis"),
                                       header_quote=_str(p["header_quote"], "header_quote", 100_000)[:MAX_QUOTE]))
    if not periods:
        raise ProposalRejected("no period columns")
    lines = []
    for i, ln in enumerate(_list(data["lines"], "lines", MAX_LINES)):
        ln = _keys(ln, ("label", "line_code", "page", "quote", "amounts", "recoverable", "mapping_note"), f"lines[{i}]")
        page = ln["page"]
        if isinstance(page, bool) or not isinstance(page, int) or page not in page_nos:
            raise ProposalRejected(f"lines[{i}].page {page!r} is not a supplied page")
        code = _enum(ln["line_code"], STATEMENT_CODES, "line_code")
        # amounts keep their printed sign (a credit inside a category is negative); deductions stay magnitudes
        amounts = tuple(parse_signed_amount(a, f"lines[{i}].amounts") for a in _list(ln["amounts"], "amounts", MAX_PERIODS))
        amounts = deduction_magnitudes(code, amounts)
        if len(amounts) != len(periods):
            raise ProposalRejected(f"lines[{i}]: {len(amounts)} amounts for {len(periods)} periods")
        # a workbook row (R<n>: a | b | ... over many period columns) can run past MAX_QUOTE: cut, never rejected
        quote = _str(ln["quote"], "quote", 100_000)[:MAX_QUOTE]
        if not quote.strip():
            raise ProposalRejected(f"lines[{i}]: empty quote")
        rec = _enum(ln["recoverable"], ("true", "false", "unknown"), "recoverable")
        lines.append(StatementLine(label=_str(ln["label"], "label", 200), line_code=code,
                                   page=page, quote=quote, amounts=amounts,
                                   recoverable=None if rec == "unknown" else rec == "true",
                                   mapping_note=_str(ln["mapping_note"], "mapping_note", 500)))
    return StatementProposal(periods=tuple(periods), lines=tuple(lines),
                             tie_out=validate_tie_out(data["tie_out"], STATEMENT_TIE_CHECKS), scale=scale,
                             scale_quote=_str(data["scale_quote"], "scale_quote", MAX_QUOTE),
                             column_order=_enum(data["column_order"], ("oldest_first", "newest_first", "unknown"),
                                                "column_order"),
                             column_order_quote=_str(data["column_order_quote"], "column_order_quote", MAX_QUOTE),
                             properties=tuple(dict.fromkeys(
                                 s for s in (_str(x, f"properties[{i}]", 200).strip()
                                             for i, x in enumerate(_list(data["properties"], "properties",
                                                                         MAX_PROPERTIES))) if s)))


_NO_DATE_WORDS = frozenset({"mtm", "m2m", "monthtomonth", "holdover", "expired", "na"})


def no_date_text(text: str) -> bool:
    """A lease date printed as month-to-month, holdover, expired, n/a or dashes: no date (plain string code)."""
    t = str(text or "").strip()
    return (bool(t) and set(t) <= {"-"}) or alnum_only(t) in _NO_DATE_WORDS




def validate_rent_roll(data: dict[str, Any], page_nos: set[int]) -> RentRollProposal:
    data = {"page_tallies": [], **data} if isinstance(data, dict) else data  # optional: only the unit-mix read gives it
    _keys(data, ("rows", "stated", "tie_out", "page_tallies"), "response")
    tallies = []
    for i, t in enumerate(_list(data.get("page_tallies", []), "page_tallies", 2000)):
        t = _keys(t, ("page", "units", "occupied", "rent_monthly"), f"page_tallies[{i}]")
        if isinstance(t["page"], bool) or not isinstance(t["page"], int) or t["page"] not in page_nos:
            raise ProposalRejected(f"page_tallies[{i}].page {t['page']!r} is not a supplied page")
        u, o = parse_amount(t["units"], "units"), parse_amount(t["occupied"], "occupied")
        if u is None or o is None:
            raise ProposalRejected(f"page_tallies[{i}]: units and occupied are required")
        tallies.append(PageTally(page=t["page"], units=u, occupied=o,
                                 rent_monthly=parse_amount(t["rent_monthly"], "rent_monthly")))
    rows = []
    fields = ("row_no", "status") + RR_TEXT_FIELDS + RR_NUM_FIELDS + RR_DATE_FIELDS + RR_ENUM_FIELDS + RR_RECOVERY_FIELDS + RR_TERM_FIELDS
    for i, r in enumerate(_list(data["rows"], "rows", MAX_RR_ROWS)):
        if isinstance(r, dict):  # fields added 2026-11-20 / -21 / -23: optional, so earlier replies and fakes still validate
            r = {**{k: "" for k in RR_OPTIONAL_FIELDS + RR_ENUM_FIELDS + RR_RECOVERY_FIELDS + RR_TERM_FIELDS}, **r}
        r = _keys(r, fields, f"rows[{i}]")
        if isinstance(r["row_no"], bool) or not isinstance(r["row_no"], int) or r["row_no"] < 1:
            raise ProposalRejected(f"rows[{i}].row_no must be a positive integer")
        vals: dict[str, Any] = {"row_no": r["row_no"], "status": _enum(r["status"], RR_STATUS, "status")}
        for k in RR_TEXT_FIELDS:
            vals[k] = _str(r[k], k, 120).strip()
        for k, allowed in (("space_type", SPACE_TYPES), ("recovery_structure", RECOVERY_STRUCTURES)):
            v = _str(r[k], k, 40).strip()
            if v and v not in allowed:
                raise ProposalRejected(f"rows[{i}].{k} {v!r} not one of {allowed}")
            vals[k] = v
        for k in RR_NUM_FIELDS:
            vals[k] = parse_amount(r[k], f"rows[{i}].{k}")
        unread: dict[str, str] = {}  # term cells MetIQ filled that do not read: blank on the row, said in a warning
        for k in RR_RECOVERY_FIELDS + RR_TERM_FIELDS:  # optional terms: a cell that does not read is left blank on
            try:                                       # that row, never a rejected rent roll (code review 2026-11-23)
                # the escalation and the recovery figures keep their sign: a printed decrease is never read as an
                # increase, and a printed credit ("(1,200)") is never read as a charge (code review)
                vals[k] = (parse_signed_amount if k in RR_SIGNED_FIELDS else parse_amount)(r[k], f"rows[{i}].{k}")
            except ProposalRejected:
                vals[k] = None
                if k in RR_TERM_FIELDS:
                    unread[k] = str(r[k])[:40]
        by = vals["base_year"]
        if by is not None and not (by == int(by) and 1900 <= by <= 2200):
            vals["base_year"] = None  # "19", "FY19": not a calendar year, so no base year on this row
        sh = vals["pro_rata_share"]
        if sh is not None and not 0 <= sh <= 1:
            vals["pro_rata_share"] = None
        term = vals["lease_term_months"]
        if term is not None and not 0 < term <= MAX_LEASE_TERM_MONTHS:
            vals["lease_term_months"] = None  # 0, or longer than 100 years: not a lease term
            unread["lease_term_months"] = str(r["lease_term_months"])[:40]
        esc = vals["escalation_pct"]
        if esc is not None and not 0 <= esc <= MAX_ESCALATION_PCT:
            vals["escalation_pct"] = None  # a decrease, or above 10% a year (a percent not given as a decimal, a
            unread["escalation_pct"] = str(r["escalation_pct"])[:40]  # multi-year bump): the library rate applies
        for k in ("expense_stop_psf_year", "recoveries_monthly"):
            if vals[k] is not None and vals[k] < 0:  # a credit is not a recovery figure: blank, said in a warning
                vals[k] = None
                unread[k] = str(r[k])[:40]
        for k in RR_DATE_FIELDS:
            t = _str(r[k], f"rows[{i}].{k}", 40).strip()
            # month-to-month / holdover (or any other text without a digit: "M/M", "TBD", "MO-MO") written in a
            # date cell: no date (the engine treats a blank expiry as MTM).  Text with digits must be an ISO date.
            # A date cell with digits that does not convert (MetIQ wrote "12/31/2030") is blank on this row and said
            # in a warning (RR-DATE-UNREAD), not a rejected rent roll: an unattended batch never stops on one cell
            if no_date_text(t) or not any(c.isdigit() for c in t):
                vals[k] = None
            else:
                try:
                    vals[k] = _date(t, f"rows[{i}].{k}")
                except ProposalRejected:
                    vals[k] = None
                    unread[k] = t[:40]
        if unread:
            vals["unread_terms"] = unread
        if not vals["suite_id"] and vals["unit_type"]:
            vals["suite_id"] = vals["unit_type"]  # a unit-mix row has no unit number: its type names it
        if not vals["suite_id"]:
            raise ProposalRejected(f"rows[{i}]: empty suite_id")
        rows.append(RentRollEntry(**vals))
    stated = []
    for i, s in enumerate(_list(data["stated"], "stated", 50)):
        s = _keys(s, ("figure", "value", "page", "quote"), f"stated[{i}]")
        value = s["value"]
        if s["figure"] == "occupancy_pct" and isinstance(value, str) and value.strip().endswith("%"):
            # "97.7%": the occupancy consumer reads a percent or a fraction
            value = value.strip()[:-1]
        v = parse_amount(value, f"stated[{i}].value")
        if v is None:
            continue
        if s["page"] not in page_nos:
            raise ProposalRejected(f"stated[{i}].page not supplied")
        stated.append(StatedFigure(figure=_enum(s["figure"], RENT_ROLL_STATED, "figure"), value=v, page=s["page"],
                                   quote=_str(s["quote"], "quote", MAX_QUOTE)))
    return RentRollProposal(rows=tuple(rows), stated=tuple(stated), page_tallies=tuple(tallies),
                            tie_out=validate_tie_out(data["tie_out"], RENT_ROLL_TIE_CHECKS))



# ---------------------------------------------------------------- MLA v4 (profiles, terms, assignments)
#
# 2026-11-26 (MLA v2 plan): the appraisal's leasing assumptions as profiles (one per MLA column or category, or one
# narrative conclusion), the terms each profile states (by lease year when stepped) and the rent-roll tenants or
# suites the appraisal ties to a profile.  Every number is a string as printed (parsed here with its sign); "absent"
# is "" for a string and 0 for a year.  A bad entry is left out and named in ``note``; a malformed reply is rejected.

MLA_V4_TERM_NAMES = MLA_FIELDS + (
    "market_rent_renewal", "expense_stop_psf", "base_year", "absorption_months", "months_to_lease_start",
    "ti_vacant", "lc_vacant", "free_rent_vacant_months", "stabilized_occupancy", "exit_cap_rate", "discount_rate",
    "selling_cost_pct", "dollar_basis_date",
)
"""``terms`` names (v4): the v1-v3 assumption names plus the leasing terms a profile states beyond them."""
MLA_RENT_TERM_NAMES = frozenset({"market_rent", "market_rent_renewal"})
"""Rent terms the app prices a suite with: stored as one number with a numeric unit, or left out (never text)."""
MLA_V4_BASES = ("dcf_input", "conclusion")
"""``profiles.basis``: the software input table the DCF was run on, or a narrative rent / leasing conclusion."""
MLA_V4_SCOPES = ("property", "space_type", "retail_role", "floor", "size_band", "suite", "tenant", "unit_type")
MLA_V4_AT_EXPIRY = ("market", "renew", "vacate", "option", "reabsorb", "none")
MLA_LOCATE_ROLES = ("mla_table", "rent_conclusion", "dcf_assumptions", "argus_rent_roll")
"""``locate_appraisal_mla.v1``: the pages that carry the MLA tables, the rent conclusions, the DCF assumptions and
the per-tenant rent roll of an appraisal."""
MLA_MATCH_STATUSES = ("named_suite", "named_tenant", "floor", "size_band", "space_type", "retail_role", "inferred", "none")
MAX_MLA_PROFILES = 200
MAX_MLA_TERMS = 4000
MAX_MLA_ASSIGNMENTS = 3000


class MlaLocatePage(Contract):
    page: int
    role: str
    quote: str


class MlaLocateProposal(Contract):
    """``locate_appraisal_mla.v1`` reply: the pages a v4 read is cut to (text only; nothing is read from them)."""

    found: bool
    note: str = ""
    pages: tuple[MlaLocatePage, ...] = ()
    ai_run_id: str | None = None


class MlaMatchProposal(Contract):
    """``match_mla_profiles.v1`` reply: the profile each rent-roll suite is matched to (text only)."""

    note: str = ""
    rows: tuple[MlaMatch, ...] = ()
    ai_run_id: str | None = None


def mla_v4_response_schema(pages: list[int]) -> dict[str, Any]:
    """``appraisal_mla`` v4: profiles, terms and assignments.  Every key required; "absent" is "" / 0."""
    return _obj({
        "found": {"type": "boolean"},
        "note": _s(),
        "profiles": _arr(_obj({
            "profile_id": _s(), "label": _s(), "scope": _s(MLA_V4_SCOPES), "space_type": _s(MLA_SPACE_TYPES + ("",)),
            "basis": _s(MLA_V4_BASES), "floors": _s(), "size_min_sf": _s(), "size_max_sf": _s(), "area_sf": _s(),
            "page": _pages_enum(pages), "quote": _s(),
        })),
        "terms": _arr(_obj({
            "profile_id": _s(), "name": _s(MLA_V4_TERM_NAMES), "value": _s(), "unit": _s(MLA_UNITS),
            "from_year": {"type": "integer"}, "to_year": {"type": "integer"}, "page": _pages_enum(pages),
            "quote": _s(),
        })),
        "assignments": _arr(_obj({
            "profile_id": _s(), "suite": _s(), "tenant": _s(), "area_sf": _s(), "floor": _s(),
            "vacant": {"type": "boolean"}, "at_expiry": _s(MLA_V4_AT_EXPIRY), "page": _pages_enum(pages),
            "quote": _s(),
        })),
    })


def locate_response_schema(pages: list[int]) -> dict[str, Any]:
    return _obj({
        "found": {"type": "boolean"},
        "note": _s(),
        "pages": _arr(_obj({"page": _pages_enum(pages), "role": _s(MLA_LOCATE_ROLES), "quote": _s()})),
    })


def match_response_schema(suites: list[str], profiles: list[str]) -> dict[str, Any]:
    """``match_mla_profiles.v1``: one row per rent-roll suite; ``profile_id`` "" when no profile matches."""
    return _obj({
        "note": _s(),
        "matches": _arr(_obj({
            "suite_id": _s(suites) if suites else _s(), "profile_id": _s(profiles + [""]),
            "status": _s(MLA_MATCH_STATUSES), "note": _s(),
        })),
    })


def _num_text(v: str, what: str) -> float | None:
    """A printed figure (signed); None for "", "-" and "0" (the absent sentinel of a size or area)."""
    n = parse_signed_amount(v, what)
    return None if not n else n


def _v4_profile(p: Any, w: str, page_nos: set[int]) -> MlaProfile:
    p = _keys(p, ("profile_id", "label", "scope", "space_type", "basis", "floors", "size_min_sf", "size_max_sf",
                  "area_sf", "page", "quote"), w)
    pid = _str(p["profile_id"], f"{w}.profile_id", 40).strip()
    if not pid:
        raise ProposalRejected(f"{w}: empty profile_id")
    # a profile is kept whatever its page and quote (a whole-property profile prints neither): a bad page is None
    page = p["page"] if not isinstance(p["page"], bool) and isinstance(p["page"], int) and p["page"] in page_nos else None
    quote = _str(p["quote"], f"{w}.quote", MAX_QUOTE).strip()
    floors = tuple(x.strip() for x in _str(p["floors"], f"{w}.floors", 200).split(",") if x.strip())
    return MlaProfile(
        profile_id=pid, label=_str(p["label"], f"{w}.label", 120).strip() or pid,
        scope=_enum(p["scope"], MLA_V4_SCOPES, f"{w}.scope"),
        space_type=_enum(p["space_type"], MLA_SPACE_TYPES + ("",), f"{w}.space_type") if p["space_type"] else "",
        basis=_enum(p["basis"], MLA_V4_BASES, f"{w}.basis"), floors=floors,
        size_min_sf=_num_text(p["size_min_sf"], f"{w}.size_min_sf"),
        size_max_sf=_num_text(p["size_max_sf"], f"{w}.size_max_sf"),
        area_sf=_num_text(p["area_sf"], f"{w}.area_sf"), page=page, quote=quote)


def _v4_term(t: Any, w: str, page_nos: set[int]) -> MlaTerm:
    t = _keys(t, ("profile_id", "name", "value", "unit", "from_year", "to_year", "page", "quote"), w)
    pid = _str(t["profile_id"], f"{w}.profile_id", 40).strip()
    name = _enum(t["name"], MLA_V4_TERM_NAMES, f"{w}.name")
    if isinstance(t["page"], bool) or not isinstance(t["page"], int) or t["page"] not in page_nos:
        raise ProposalRejected(f"{w}.page {t['page']!r} is not a supplied page")
    quote = _str(t["quote"], f"{w}.quote", MAX_QUOTE).strip()
    if not quote:
        raise ProposalRejected(f"{w}: empty quote")
    unit = _enum(t["unit"], MLA_UNITS, f"{w}.unit")
    raw = _str(t["value"], f"{w}.value", 200).strip()
    if not raw:
        raise ProposalRejected(f"{w}: empty value (leave out a term that is not printed)")
    if unit == "text" and name in MLA_RENT_TERM_NAMES:
        raise ProposalRejected(f"{w}: {name} printed as text ({raw!r}); left out, the rent is not stored as text")
    if unit == "text":
        value = None
    else:
        try:
            value = parse_signed_amount(raw, f"{w}.value")
        except ProposalRejected:
            if name in MLA_RENT_TERM_NAMES:  # a rent is a number or nothing (the app rejects a text rent)
                raise ProposalRejected(f"{w}: {name} {raw!r} is not one number with a unit; left out") from None
            unit, value = "text", None  # kept as printed, not fatal
        else:
            if value is None:
                raise ProposalRejected(f"{w}: {name} printed as '-' (not applicable)")
    fy, ty = t["from_year"], t["to_year"]
    for k, v in (("from_year", fy), ("to_year", ty)):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            raise ProposalRejected(f"{w}.{k} {v!r} is not a lease year (0 = the whole term)")
    if fy and ty and ty < fy:
        raise ProposalRejected(f"{w}: to_year {ty} before from_year {fy}")
    return MlaTerm(profile_id=pid, name=name, value=value, text=raw if value is None else "", unit=unit,
                   from_year=fy or None, to_year=ty or None, page=t["page"], quote=quote)


def _v4_assignment(a: Any, w: str, page_nos: set[int]) -> MlaAssignment:
    a = _keys(a, ("profile_id", "suite", "tenant", "area_sf", "floor", "vacant", "at_expiry", "page", "quote"), w)
    pid = _str(a["profile_id"], f"{w}.profile_id", 40).strip()
    if isinstance(a["page"], bool) or not isinstance(a["page"], int) or a["page"] not in page_nos:
        raise ProposalRejected(f"{w}.page {a['page']!r} is not a supplied page")
    quote = _str(a["quote"], f"{w}.quote", MAX_QUOTE).strip()
    if not quote:
        raise ProposalRejected(f"{w}: empty quote")
    if not isinstance(a["vacant"], bool):
        raise ProposalRejected(f"{w}.vacant must be a boolean")
    suite = _str(a["suite"], f"{w}.suite", 80).strip()
    tenant = _str(a["tenant"], f"{w}.tenant", 200).strip()
    if not suite and not tenant:
        raise ProposalRejected(f"{w}: names neither a suite nor a tenant")
    expiry = _enum(a["at_expiry"], MLA_V4_AT_EXPIRY, f"{w}.at_expiry")
    return MlaAssignment(profile_id=pid, suite=suite, tenant=tenant,
                         area_sf=_num_text(a["area_sf"], f"{w}.area_sf"),
                         floor=_str(a["floor"], f"{w}.floor", 40).strip(), vacant=a["vacant"],
                         at_expiry=None if expiry == "none" else expiry, page=a["page"], quote=quote)


def validate_mla_v4(data: Any, page_nos: set[int]) -> MlaProposalV2:
    """An ``appraisal_mla`` v4 reply: the top level checked strictly; each profile, term and assignment on its own.
    A bad entry (no quote, a page not supplied, a repeat, an unknown profile, a figure printed as "-") is left out
    and named in ``note``; a long note is clipped.  Nothing is compared with anything (the appraisal is taken as
    stated)."""
    data = _keys(data, ("found", "note", "profiles", "terms", "assignments"), "response")
    if not isinstance(data["found"], bool):
        raise ProposalRejected("found must be a boolean")
    dropped: list[str] = []
    profiles: list[MlaProfile] = []
    ids: set[str] = set()
    for i, p in enumerate(_list(data["profiles"], "profiles", MAX_MLA_PROFILES)):
        try:
            prof = _v4_profile(p, f"profiles[{i}]", page_nos)
        except ProposalRejected as e:
            dropped.append(str(e))
            continue
        if prof.profile_id in ids:
            dropped.append(f"profiles[{i}]: profile_id {prof.profile_id!r} given twice")
            continue
        ids.add(prof.profile_id)
        profiles.append(prof)
    terms: list[MlaTerm] = []
    seen: set[tuple[str, str, int | None]] = set()
    for i, t in enumerate(_list(data["terms"], "terms", MAX_MLA_TERMS)):
        try:
            term = _v4_term(t, f"terms[{i}]", page_nos)
        except ProposalRejected as e:
            dropped.append(str(e))
            continue
        k = (term.profile_id, term.name, term.from_year)
        if term.profile_id not in ids:
            dropped.append(f"terms[{i}]: {term.name} names no profile {term.profile_id!r}")
        elif k in seen:
            dropped.append(f"terms[{i}]: {term.name} for {term.profile_id} given twice")
        else:
            seen.add(k)
            terms.append(term)
    assignments: list[MlaAssignment] = []
    for i, a in enumerate(_list(data["assignments"], "assignments", MAX_MLA_ASSIGNMENTS)):
        try:
            asg = _v4_assignment(a, f"assignments[{i}]", page_nos)
        except ProposalRejected as e:
            dropped.append(str(e))
            continue
        if asg.profile_id not in ids:
            dropped.append(f"assignments[{i}]: names no profile {asg.profile_id!r}")
            continue
        assignments.append(asg)
    found = data["found"]
    if (profiles or terms or assignments) and not found:
        dropped.append("found was false but profiles were given: read as found")
        found = True
    note = data["note"] if isinstance(data["note"], str) else ""
    if dropped:
        note = "; ".join(["left out: " + "; ".join(dropped)] + ([note.strip()] if note.strip() else []))
    return MlaProposalV2(found=found, note=note[:500].strip(), profiles=tuple(profiles), terms=tuple(terms),
                         assignments=tuple(assignments))


def validate_locate(data: Any, page_nos: set[int]) -> MlaLocateProposal:
    """A ``locate_appraisal_mla`` reply: the pages by role.  A page or role that is bad is left out, never rejected."""
    data = _keys(data, ("found", "note", "pages"), "response")
    if not isinstance(data["found"], bool):
        raise ProposalRejected("found must be a boolean")
    out: list[MlaLocatePage] = []
    for i, p in enumerate(_list(data["pages"], "pages", 500)):
        try:
            p = _keys(p, ("page", "role", "quote"), f"pages[{i}]")
            if isinstance(p["page"], bool) or not isinstance(p["page"], int) or p["page"] not in page_nos:
                continue
            role = _enum(p["role"], MLA_LOCATE_ROLES, f"pages[{i}].role")
        except ProposalRejected:
            continue
        out.append(MlaLocatePage(page=p["page"], role=role, quote=_str(p["quote"], "quote", MAX_QUOTE).strip()))
    return MlaLocateProposal(found=data["found"], note=_str(data["note"], "note", 500)[:500].strip(),
                             pages=tuple(out))


def validate_match(data: Any, suite_ids: set[str], profile_ids: set[str]) -> MlaMatchProposal:
    """A ``match_mla_profiles`` reply.  A row naming no supplied suite is left out; a profile that is not one of the
    supplied ones makes that row ``none`` with a note (never a rejected reply)."""
    data = _keys(data, ("note", "matches"), "response")
    rows: list[MlaMatch] = []
    seen: set[str] = set()
    for i, r in enumerate(_list(data["matches"], "matches", 3000)):
        try:
            r = _keys(r, ("suite_id", "profile_id", "status", "note"), f"matches[{i}]")
            sid = _str(r["suite_id"], "suite_id", 80).strip()
            status = _enum(r["status"], MLA_MATCH_STATUSES, f"matches[{i}].status")
        except ProposalRejected:
            continue
        if sid not in suite_ids or sid in seen:
            continue
        seen.add(sid)
        pid = _str(r["profile_id"], "profile_id", 40).strip()
        note = _str(r["note"], "note", 300).strip()
        if pid and pid not in profile_ids:
            pid, status, note = "", "none", (note + "; " if note else "") + "named no supplied profile"
        if not pid and status != "none":
            status = "none"
        rows.append(MlaMatch(suite_id=sid, profile_id=pid, status=status, note=note))
    return MlaMatchProposal(note=_str(data["note"], "note", 500)[:500].strip(), rows=tuple(rows))


__all__ = [
    "APPRAISAL_TIE_CHECKS",
    "MLA_FIELDS",
    "MLA_RECOVERY_STRUCTURES",
    "MLA_SPACE_TYPES",
    "MLA_UNITS",
    "MlaProposal",
    "ScheduleProposal",
    "schedule_response_schema",
    "validate_schedule",
    "mla_response_schema",
    "validate_mla",
    "DEDUCTION_LINE_CODES",
    "RENT_ROLL_STATED",
    "RENT_ROLL_TIE_CHECKS",
    "STATEMENT_CODES",
    "STATEMENT_TIE_CHECKS",
    "TABLE_DOC_TYPES",
    "RentRollEntry",
    "RentRollProposal",
    "StatedFigure",
    "StatementLine",
    "StatementPeriod",
    "StatementProposal",
    "TieOutCheck",
    "deduction_magnitudes",
    "parse_amount",
    "parse_signed_amount",
    "rent_roll_response_schema",
    "statement_response_schema",
    "tie_out_schema",
    "validate_rent_roll",
    "validate_statement",
    "validate_tie_out",
]
