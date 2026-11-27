"""Prepare-step proposal models (``avm prepare-loan``): operating statement and rent roll transcriptions and the
model-reported ``tie_out`` checks.

Pure data contracts.  ``avm.ai.documents`` builds and validates them from model output; ``avm.ingest.collateral``
reads them without importing ``avm.ai`` (the ingest layer never imports the AI layer at runtime).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import model_validator

from avm.contracts.base import Contract, additive_field


class TieOutCheck(Contract):
    """One model-reported tie-out: the document's figure, the model's recomputation and whether they tie."""

    check: str
    period: str = ""
    stated: float | None = None
    recomputed: float | None = None
    difference: float | None = None
    ties: bool
    note: str = ""


class StatementPeriod(Contract):
    label: str
    end_date: date | None = None
    months: int | None = None
    # 2026-11-20: what the column holds, as MetIQ reads its header; only actual results are used for the TTM
    basis: Literal["actual", "budget", "pro_forma", "variance", "unknown"] = "unknown"
    header_quote: str = ""


class StatementLine(Contract):
    label: str
    line_code: str
    page: int
    quote: str
    amounts: tuple[float | None, ...]
    recoverable: bool | None = None
    mapping_note: str = ""


class StatementProposal(Contract):
    periods: tuple[StatementPeriod, ...]
    lines: tuple[StatementLine, ...]
    tie_out: tuple[TieOutCheck, ...] = ()
    ai_run_id: str | None = None
    scale: float = 1.0  # 1000 when the statement prints amounts in thousands, 1e6 in millions
    scale_quote: str = ""
    dropped: dict[str, str] = {}  # lines the page check removed: {line: reason}
    # undated columns (Year 1, Year 2...): which way they run, as the document shows it
    column_order: Literal["oldest_first", "newest_first", "unknown"] = "unknown"
    column_order_quote: str = ""
    # 2026-11-21: every property the statement document covers, as printed; more than one (a portfolio workbook with
    # a tab per property) is a warning, never merged silently
    properties: tuple[str, ...] = ()


class RentRollEntry(Contract):
    row_no: int
    # non_revenue (2026-11-20): management, super, staff, office, do-not-rent units: set aside from the rentable mix
    status: Literal["occupied", "vacant", "non_revenue"]
    suite_id: str
    tenant_name: str = ""
    unit_type: str = ""
    recovery_type: str = ""
    # MetIQ's classification of a leased suite (extract_rent_roll.v6, 2026-11-21): engine space type and recovery
    # structure; "" = not stated (the type default applies).  No code maps the printed text.
    space_type: str = ""
    recovery_structure: str = ""
    area_sf: float | None = None
    rent_monthly: float | None = None
    rent_annual: float | None = None
    rent_psf_year: float | None = None
    market_rent_monthly: float | None = None
    market_rent_psf_year: float | None = None
    renewal_prob: float | None = None
    lease_start: date | None = None
    lease_exp: date | None = None
    unit_count: float | None = None  # unit-mix rows: units of this type (one row stands for many units)
    occupied_units: float | None = None
    non_revenue_units: float | None = None  # unit-mix rows: units of the type held off the market (in unit_count)
    other_charges_monthly: float | None = None  # non-rent charges (parking, pet, fees): per unit, or per occupied unit
    vacant_market_rent_monthly: float | None = None  # unit-mix rows: total market rent of the type's vacant units
    # leased suites' recovery terms as printed (extract_rent_roll.v7, 2026-11-23): tenant-by-tenant recoveries
    base_year: float | None = None
    pro_rata_share: float | None = None  # a share (0.045 for 4.5%)
    expense_stop_psf_year: float | None = None
    recoveries_monthly: float | None = None  # recovery charges billed per month (MetIQ adds up the recovery codes)
    # a lease printed as a start and a term, no expiration date (extract_rent_roll.v8, 2026-11-24): the printed term
    lease_term_months: float | None = additive_field(default=None, gt=0)
    # a printed annual rent escalation as a decimal (extract_rent_roll.v8, 2026-11-24, H4): the suite's in-place g_ip
    escalation_pct: float | None = additive_field(default=None, ge=0)
    # term cells MetIQ filled that did not read or were out of range ({"escalation_pct": "3"}): left blank on the row,
    # the default applies, and the prepare step says so (RR-TERM-UNREAD; code review 2026-11-24)
    unread_terms: dict[str, str] = additive_field(default_factory=dict)


class StatedFigure(Contract):
    figure: str
    value: float
    page: int
    quote: str


class PageTally(Contract):
    """Unit-mix read (2026-11-20, Fable review): what one page of the roll lists, counted from that page alone."""
    page: int
    units: float
    occupied: float
    rent_monthly: float | None = None


class RentRollProposal(Contract):
    rows: tuple[RentRollEntry, ...]
    page_tallies: tuple[PageTally, ...] = ()
    stated: tuple[StatedFigure, ...] = ()
    tie_out: tuple[TieOutCheck, ...] = ()
    ai_run_id: str | None = None
    dropped: dict[str, str] = {}  # rows the source-row check removed: {"R7": reason}


class MlaEntry(Contract):
    """One market leasing assumption as the appraisal prints it (``appraisal_mla`` read).

    ``space_type_label`` is the space type or unit type as printed ("" = the whole property, e.g. general vacancy);
    ``space_type`` is MetIQ's classification of it.  ``value`` is the number as printed (rates as decimals); ``text``
    holds a printed term that is not one number (a recovery type such as "NNN", an escalation such as "$0.50/SF/yr").
    """

    space_type_label: str = ""
    space_type: str = ""
    name: str
    value: float | None = None
    text: str = ""
    unit: str
    page: int
    quote: str


class MlaProposal(Contract):
    """The appraisal's market leasing assumptions (MLA), read by MetIQ, v1 shape (flat entries).  Read through
    ``avm.ingest.mla.load_mla``, which adapts it in memory to ``MlaProposalV2``; never rewritten."""

    found: bool
    note: str = ""
    entries: tuple[MlaEntry, ...] = ()
    ai_run_id: str | None = None

    @model_validator(mode="after")
    def _each_once(self) -> "MlaProposal":
        """Each (space type, assumption) once, labels compared trimmed (also for a read given in the stored shape;
        the history table keys on the pair)."""
        seen: set[tuple[str, str]] = set()
        for e in self.entries:
            k = (e.space_type_label.strip(), e.name)
            if k in seen:
                raise ValueError(f"{e.name} for {k[0] or 'the property'!r} given twice")
            seen.add(k)
        if self.entries and not self.found:
            raise ValueError("found is false but assumptions were given")
        return self


MlaScope = Literal["property", "space_type", "retail_role", "floor", "size_band", "suite", "tenant", "unit_type"]
MlaBasis = Literal["dcf_input", "conclusion", "legacy"]
MlaAtExpiry = Literal["market", "renew", "vacate", "option", "reabsorb", "none"]
MlaMatchStatus = Literal[
    "named_suite", "named_tenant", "floor", "size_band", "space_type", "retail_role", "inferred", "none"
]


class MlaProfile(Contract):
    """One leasing profile of the appraisal (``appraisal_mla.v2``): one column or category of the MLA tables, or one
    narrative conclusion.  ``profile_id`` is MetIQ-issued (``"P1"``...; chunk-prefixed when read in parts).
    ``label`` is as printed.  ``basis``: ``dcf_input`` = the software input table the DCF was run on; ``conclusion`` =
    a narrative rent or leasing conclusion; ``legacy`` = a v1 entry adapted in memory."""

    profile_id: str
    label: str
    scope: MlaScope
    space_type: str = ""
    basis: MlaBasis = "dcf_input"
    floors: tuple[str, ...] = ()
    size_min_sf: float | None = None
    size_max_sf: float | None = None
    area_sf: float | None = None
    page: int | None = None
    quote: str = ""


class MlaTerm(Contract):
    """One printed term of a profile.  ``from_year`` / ``to_year`` bound a stepped term (lease years, inclusive);
    both ``None`` = the whole term.  Unique per ``(profile_id, name, from_year)``."""

    profile_id: str
    name: str
    value: float | None = None
    text: str = ""
    unit: str
    from_year: int | None = None
    to_year: int | None = None
    page: int
    quote: str


class MlaAssignment(Contract):
    """A rent-roll suite or tenant the appraisal ties to a profile (its per-tenant "assumption about subsequent
    terms"), as the appraisal states it.  ``at_expiry``: what the appraisal assumes at lease expiry."""

    profile_id: str
    suite: str = ""
    tenant: str = ""
    area_sf: float | None = None
    floor: str = ""
    vacant: bool = False
    at_expiry: MlaAtExpiry | None = None
    page: int
    quote: str


class MlaProposalV2(Contract):
    """The appraisal's market leasing assumptions, ``avm.appraisal_mla.v2``: profiles, their terms and the tenant /
    suite assignments.  Replaces ``MlaProposal`` for new reads; v1 files are adapted in memory."""

    found: bool
    note: str = ""
    profiles: tuple[MlaProfile, ...] = ()
    terms: tuple[MlaTerm, ...] = ()
    assignments: tuple[MlaAssignment, ...] = ()
    ai_run_id: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "MlaProposalV2":
        ids = [p.profile_id for p in self.profiles]
        if len(set(ids)) != len(ids):
            raise ValueError("profile_id given twice")
        known = set(ids)
        seen: set[tuple[str, str, int | None]] = set()
        for t in self.terms:
            if t.profile_id not in known:
                raise ValueError(f"term {t.name!r} names unknown profile {t.profile_id!r}")
            k = (t.profile_id, t.name, t.from_year)
            if k in seen:
                raise ValueError(f"{t.name} for {t.profile_id} given twice (from year {t.from_year})")
            seen.add(k)
        for a in self.assignments:
            if a.profile_id not in known:
                raise ValueError(f"assignment names unknown profile {a.profile_id!r}")
        if (self.profiles or self.terms or self.assignments) and not self.found:
            raise ValueError("found is false but profiles were given")
        return self


class MlaMatch(Contract):
    """One row of the match file (``avm.mla_match.v1``): the profile a rent-roll suite is matched to.  ``profile_id``
    is ``""`` when no profile matches (status ``none``).  Spanning suites take the majority-area profile, status
    ``inferred``."""

    suite_id: str
    profile_id: str = ""
    status: MlaMatchStatus
    note: str = ""
    at_expiry: MlaAtExpiry | None = None
    """The matched assignment's ``at_expiry`` (2026-11-26), ``None`` when the appraisal states none."""


class ScheduleCharge(Contract):
    """One dated charge of a printed rent or recovery schedule as MetIQ reads it from the rent roll (``rent_schedule``
    read, 2026-11-23).  ``suite_ids``: the rent-roll suites it is for (one, or several when one charge is printed for
    them together; code splits a total by area).  ``amount`` in ``basis`` units as printed; ``end`` the printed end of
    the step when the roll prints one (else ``None``)."""

    suite_ids: tuple[str, ...]
    kind: Literal["rent", "recovery"]
    code: str = ""
    start: date
    end: date | None = None
    amount: float
    basis: Literal["psf_year", "psf_month", "total_year", "total_month"]
    status: Literal["explicit", "ambiguous"] = "explicit"
    page: int
    quote: str
    note: str = ""


class ScheduleReadLeaseEnd(Contract):
    """A later lease end the schedule shows for suites (an extension or a signed successor lease)."""

    suite_ids: tuple[str, ...]
    through: date
    status: Literal["explicit", "ambiguous"] = "explicit"
    page: int
    quote: str
    note: str = ""


class ScheduleProposal(Contract):
    """The rent roll's printed rent and recovery schedules, read by MetIQ (2026-11-23, user: "Build the code and logic
    and prompts for rent schedules")."""

    found: bool
    note: str = ""
    charges: tuple[ScheduleCharge, ...] = ()
    lease_through: tuple[ScheduleReadLeaseEnd, ...] = ()
    ai_run_id: str | None = None

    @model_validator(mode="after")
    def _found(self) -> "ScheduleProposal":
        if (self.charges or self.lease_through) and not self.found:
            raise ValueError("found is false but schedule charges were given")
        return self


__all__ = ["MlaEntry", "MlaProposal", "ScheduleCharge", "ScheduleProposal", "ScheduleReadLeaseEnd", "PageTally", "RentRollEntry", "RentRollProposal", "StatedFigure", "StatementLine",
           "StatementPeriod", "StatementProposal", "TieOutCheck"]
