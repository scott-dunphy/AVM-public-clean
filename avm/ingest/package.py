"""Loan package: the document data of one loan as a single JSON file (2026-11-21, user: "create a skill for claude
chat to be able to produce the JSON input file from source documents. then add a feature to upload the json
instead of documents").

A package holds what MetIQ's reads produce from the source documents: the property facts, the rent roll rows, the
operating statement lines by period, and the appraisal figures (each with its page and quote).  It is made outside
the app (the Claude chat skill ``skills/avm-loan-package``) and uploaded in place of the documents.  Importing it
writes the same canonical files the prepare step writes, so the valuation that follows is the ordinary one: the
assumption library, NCREIF and the engine are the app's, never the package's.

Format id ``avm.loan_package.v1``; the JSON Schema is ``loan_package_schema()`` (``avm package-schema``).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from pydantic import Field, field_validator, model_validator

from avm.contracts import (
    PROPERTY_SUBTYPES,
    RentSchedule,
    library_subtype,
    AppraisalExtract,
    HotelInputs,
    NoiBasis,
    OperationsRow,
    PropertyType,
    PropertyYaml,
    RentRollRow,
)
from avm.contracts.base import Contract
from avm.contracts.text import is_lower_hex
from avm.contracts.files import Manifest
from avm.contracts.periods import period_length_months

PACKAGE_FORMAT = "avm.loan_package.v1"
MAX_PACKAGE_BYTES = 5_000_000
PACKAGE_APPROVER = "package-upload"
HOTEL_DIR = "hotel"
"""``batches/{batch}/hotel/{loan_id}.json``: a hotel's inputs (``avm.contracts.HotelInputs``), as the package gave them."""


class Figure(Contract):
    """One printed figure: its value, the page it is on and the words as printed."""

    value: float
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class DateFigure(Contract):
    value: date
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class TextFigure(Contract):
    value: str = Field(min_length=1, max_length=200)
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class MarketRentFigure(Contract):
    """Appraisal market rent for one unit type, in the unit the appraisal states it."""

    unit_type: str = Field(min_length=1, max_length=60)
    value: float = Field(gt=0)
    unit: Literal["usd_psf_year", "usd_psf_month", "usd_unit_month", "usd_kw_month"]
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class YearFigure(Contract):
    value: int = Field(ge=1900, le=2200)
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


MarketLeasingScope = Literal["property", "space_type", "retail_role", "floor", "size_band", "suite", "tenant", "unit_type"]
MarketLeasingAtExpiry = Literal["market", "renew", "vacate", "option", "reabsorb", "none"]


class MarketLeasingTerm(Contract):
    """One term a leasing profile states (MLA v2, 2026-11-26).  ``name`` is one of the term names of the appraisal read
    (``extract_appraisal_mla.v4``: market_rent, renewal_probability, downtime_months, term_new_months, ti_new, lc_new,
    absorption_months, months_to_lease_start, general_vacancy_pct, exit_cap_rate ...).  ``value``: the figure as a
    number (rates as decimals, dollars per SF as dollars, months as months); ``text`` when it is not one number.
    ``from_year`` / ``to_year``: a stepped term's lease years, inclusive; leave both out for the whole term."""

    name: str = Field(min_length=1, max_length=60)
    value: float | None = None
    text: str = Field(default="", max_length=200)
    unit: str = Field(default="text", min_length=1, max_length=20)
    from_year: int | None = Field(default=None, ge=1)
    to_year: int | None = Field(default=None, ge=1)
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class MarketLeasingFigure(Contract):
    """The appraisal's market leasing assumptions for one leasing profile (2026-11-23, Frisco review; MLA v2 2026-11-26).

    The original row (``unit_type`` and ``recovery_structure``, no ``profile_id``) stays valid and is read as a profile
    of its own.  A v2 row names its ``profile_id`` (a column or category of the appraisal's leasing table, or a narrative
    conclusion), its ``scope`` and its ``terms``.  ``recovery_structure``: net, base_year or gross, the recovery of new
    leases the profile states (optional on a v2 row).  ``floors``, ``size_min_sf`` / ``size_max_sf`` and ``area_sf``
    describe the space the profile covers; ``basis`` ``dcf_input`` for a column of the DCF leasing table, ``conclusion``
    for a narrative conclusion."""

    unit_type: str = Field(default="", max_length=60)
    recovery_structure: Literal["net", "base_year", "gross"] | None = None
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)
    profile_id: str = Field(default="", max_length=40)
    label: str = Field(default="", max_length=120)
    scope: MarketLeasingScope | None = None
    space_type: str = Field(default="", max_length=40)
    floors: str = Field(default="", max_length=200)
    size_min_sf: float | None = Field(default=None, gt=0)
    size_max_sf: float | None = Field(default=None, gt=0)
    area_sf: float | None = Field(default=None, gt=0)
    basis: Literal["dcf_input", "conclusion"] = "dcf_input"
    terms: tuple[MarketLeasingTerm, ...] = ()

    @model_validator(mode="after")
    def _row_is_named(self) -> "MarketLeasingFigure":
        if not self.profile_id:
            if not self.unit_type or self.recovery_structure is None:
                raise ValueError("a market leasing row needs unit_type and recovery_structure (or a profile_id)")
        elif not (self.label or self.unit_type):
            raise ValueError(f"market leasing profile {self.profile_id!r} needs a label")
        if self.size_min_sf and self.size_max_sf and self.size_min_sf > self.size_max_sf:
            raise ValueError(f"market leasing profile {self.profile_id!r}: size_min_sf above size_max_sf")
        return self


class MarketLeasingAssignment(Contract):
    """A rent-roll suite or a tenant the appraisal ties to a leasing profile (its per-tenant "assumption about subsequent
    terms", 2026-11-26).  ``suite_ids``: the rent-roll suite ids it covers (each becomes a row of the match file, status
    named_suite); a tenant with no suite id is kept in the v2 file only.  ``at_expiry``: what the appraisal assumes at
    lease expiry (market, renew, vacate, option, reabsorb, none)."""

    profile_id: str = Field(min_length=1, max_length=40)
    suite_ids: tuple[str, ...] = ()
    tenant: str = Field(default="", max_length=200)
    area_sf: float | None = Field(default=None, gt=0)
    floor: str = Field(default="", max_length=40)
    vacant: bool = False
    at_expiry: MarketLeasingAtExpiry | None = None
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class PackageFtm(Contract):
    """The final transaction memo (FTM, 2026-11-27): its market leasing assumptions, the back-up for the appraisal's
    when the package has no appraisal or none of its leasing rows.  Same rows as the appraisal's (``market_leasing``,
    ``mla_assignments``); its market rents are the underwriter's."""

    file_name: str = Field(default="", max_length=200)
    memo_date: DateFigure | None = None
    """The memo's own date as printed (2026-11-27, user): the base date its market rents are grown from when the
    package has no appraisal (no date of value).  Without it such a package's whole-property rent is not used."""
    market_leasing: tuple[MarketLeasingFigure, ...] = ()
    mla_assignments: tuple[MarketLeasingAssignment, ...] = ()

    @model_validator(mode="after")
    def _profiles_consistent(self) -> "PackageFtm":
        ids = [m.profile_id for m in self.market_leasing if m.profile_id]
        if len(set(ids)) != len(ids):
            raise ValueError("final_transaction_memo.market_leasing: a profile_id is given twice")
        for a in self.mla_assignments:
            if a.profile_id not in ids:
                raise ValueError(f"final_transaction_memo.mla_assignments: profile_id {a.profile_id!r} is not a "
                                 "market_leasing profile")
        return self


class PackageAppraisal(Contract):
    """Appraisal figures (rates as decimals: 6.25% -> 0.0625; dollars as plain numbers)."""

    file_name: str = Field(default="", max_length=200)
    effective_date: DateFigure
    appraiser: TextFigure
    value_as_is: Figure
    value_as_stabilized: Figure | None = None
    cap_rate: Figure
    discount_rate: Figure | None = None
    exit_cap_rate: Figure | None = None
    noi: Figure
    noi_basis: NoiBasis
    egi: Figure | None = None
    base_rent: Figure | None = None
    recoveries: Figure | None = None
    other_income: Figure | None = None
    vacancy_pct: Figure
    total_opex: Figure | None = None
    recoverable_opex: Figure | None = None
    occupancy: Figure
    nra_sf: Figure | None = None
    """The building's square feet as the appraisal prints them.  Required, except for a hotel whose appraisal prints
    none (2026-11-27): never the number of rooms."""
    market_rent: tuple[MarketRentFigure, ...] = ()
    # recovery evidence (2026-11-23; optional, format v1 unchanged)
    expense_stop_psf: Figure | None = None
    """A stated blended expense stop, $ per building SF per year."""
    base_year: YearFigure | None = None
    """A stated base (recovery) year."""
    gross_up_occupancy: Figure | None = None
    """Variable expenses grossed up to this occupancy for recoveries (95% = 0.95)."""
    market_leasing: tuple[MarketLeasingFigure, ...] = ()
    mla_assignments: tuple[MarketLeasingAssignment, ...] = ()
    """The suites and tenants tied to the leasing profiles (MLA v2); the profiles are ``market_leasing`` rows."""

    @model_validator(mode="after")
    def _profiles_consistent(self) -> "PackageAppraisal":
        ids = [m.profile_id for m in self.market_leasing if m.profile_id]
        if len(set(ids)) != len(ids):
            raise ValueError("market_leasing: a profile_id is given twice")
        for a in self.mla_assignments:
            if a.profile_id not in ids:
                raise ValueError(f"mla_assignments: profile_id {a.profile_id!r} is not a market_leasing profile")
        return self


class PackageDocument(Contract):
    """A source document the package was made from.  ``sha256``: SHA-256 of the file's bytes, as 64 hex characters
    (2026-11-21, user: "update the skill so it logs each document hash in the json"); the appraisal's ties the
    extract to its PDF, and a later package reuses the reads of documents whose hash is unchanged."""

    file_name: str = Field(min_length=1, max_length=200)
    kind: Literal["appraisal", "final_transaction_memo", "operating_statement", "rent_roll", "other"]
    sha256: str | None = Field(default=None, description="SHA-256 of the file's bytes: 64 hex characters")

    @field_validator("sha256", mode="before")
    @classmethod
    def _hex(cls, v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str) or not is_lower_hex(v.strip().lower(), 64):
            raise ValueError("sha256 must be 64 hex characters (the SHA-256 of the file's bytes)")
        return v.strip().lower()


class LoanPackage(Contract):
    """``avm.loan_package.v1``: one loan's document data."""

    format: Literal["avm.loan_package.v1"]
    loan_id: str
    as_of: date
    rent_roll_date: date | None = None
    """The rent roll's date (plan P1, 2026-11-25): written to ``loans.csv`` ``rent_roll_date``, so V-IN-13 runs and the
    roll's market rent has an effective date.  Optional: a package without it imports as before."""
    prepared_by: str = Field(default="claude-chat", min_length=1, max_length=80)
    documents: tuple[PackageDocument, ...] = ()
    property: PropertyYaml
    rent_roll: tuple[RentRollRow, ...] = ()
    """The rent roll's rows: at least one, except for a hotel, which has none (its rooms are in ``hotel``)."""
    hotel: HotelInputs | None = None
    """A hotel's keys, room-night occupancy, ADR and room revenue by statement period (2026-11-27): required when
    ``property.property_type`` is ``hotel`` and given for no other type.  See ``avm.contracts.HotelInputs``."""
    operations: tuple[OperationsRow, ...] = Field(min_length=1)
    appraisal: PackageAppraisal | None = None
    final_transaction_memo: PackageFtm | None = None
    """The final transaction memo's market leasing assumptions: used when the appraisal has none (2026-11-27)."""
    rent_schedule: RentSchedule | None = None
    """The rent roll's printed rent and recovery schedules (future steps), per suite: ``steps`` and ``lease_through``
    (see ``avm.contracts.ScheduleStep``)."""
    notes: tuple[str, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _subtype(cls, data: Any) -> Any:
        """``property.subtype`` is one of the assumptions library's subtypes of the property type (2026-11-23); a
        former NCREIF-style label is translated (``avm.contracts.LEGACY_SUBTYPES``)."""
        if isinstance(data, dict) and isinstance(data.get("property"), dict) and data["property"].get("subtype"):
            prop = data["property"]
            data = {**data, "property": {**prop, "subtype": library_subtype(prop.get("property_type"),
                                                                            prop["subtype"])}}
        return data

    @model_validator(mode="after")
    def _same_loan(self) -> "LoanPackage":
        # a different property.loan_id is not refused (2026-11-27, user): the import names it and writes under one id
        return self

    @model_validator(mode="after")
    def _hotel_or_rent_roll(self) -> "LoanPackage":
        """A hotel is rooms sold by the night, not leased space (2026-11-27): it gives ``hotel`` and no rent roll rows;
        every other type gives rent roll rows and no ``hotel``."""
        if self.property.property_type is PropertyType.HOTEL:
            if self.hotel is None:
                raise ValueError("hotel: a hotel package needs the hotel section (keys, occupancy or sold room nights, "
                                 "ADR and room revenue by period)")
            if self.rent_roll:
                raise ValueError("rent_roll: a hotel package has no rent roll rows (no tenant or placeholder rows); "
                                 "its rooms are in the hotel section")
        else:
            if self.hotel is not None:
                raise ValueError(f"hotel: only a hotel package has a hotel section (property_type is "
                                 f"{self.property.property_type.value!r})")
            if not self.rent_roll:
                raise ValueError("rent_roll: at least one row is required")
            if self.appraisal is not None and self.appraisal.nra_sf is None:
                raise ValueError("appraisal.nra_sf is required (only a hotel's appraisal may leave it out)")
        return self


def loan_package_schema() -> dict[str, Any]:
    """JSON Schema of a loan package (what the chat skill must produce); ``x-property-subtypes``: the assumptions
    library's subtypes by property type (``property.subtype``)."""
    s = LoanPackage.model_json_schema()
    s["x-property-subtypes"] = {t.value: list(v) for t, v in PROPERTY_SUBTYPES.items()}
    return s


class PackageError(ValueError):
    """The upload is not a valid loan package (message is safe to show)."""


def parse_package(data: bytes | str) -> LoanPackage:
    raw = data.encode() if isinstance(data, str) else data
    if len(raw) > MAX_PACKAGE_BYTES:
        raise PackageError(f"package is larger than {MAX_PACKAGE_BYTES:,} bytes")
    try:
        obj = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise PackageError(f"not JSON: {e}") from None
    if not isinstance(obj, dict) or obj.get("format") != PACKAGE_FORMAT:
        raise PackageError(f'not a loan package: "format" must be "{PACKAGE_FORMAT}"')
    try:
        return LoanPackage.model_validate(obj)
    except ValueError as e:
        lines = [ln for ln in str(e).splitlines() if ln.strip()][:12]
        raise PackageError("loan package does not validate:\n" + "\n".join(lines)) from None


# ---------------------------------------------------------------- import

_UNITS = {"effective_date": "date", "appraiser": "text", "nra_sf": "sf", "expense_stop_psf": "usd_psf_year",
          "base_year": "year"}
_RATES = {"cap_rate", "discount_rate", "exit_cap_rate", "vacancy_pct", "occupancy", "gross_up_occupancy"}


def _sourced(fig: Figure | DateFigure | TextFigure | MarketRentFigure | YearFigure, unit: str, source_file: str,
             file_sha: str | None) -> dict[str, Any]:
    v = fig.value.isoformat() if isinstance(fig.value, date) else fig.value
    return {"value": v, "unit": unit, "prov": {
        "source_type": "appraisal", "source_file": source_file, "file_sha256": file_sha,
        "locator": f"page {fig.page}" if fig.page else None, "raw_text": fig.quote or None,
        "extracted_by": "manual", "ai_extracted": False}}


def _from_package(obj: Any) -> bool:
    """True when a stored extract carries a value sourced from a loan package (``source_file`` ``package:...``)."""
    if isinstance(obj, dict):
        return any(_from_package(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_from_package(v) for v in obj)
    return isinstance(obj, str) and obj.startswith("package:")


def appraisal_extract(pkg: LoanPackage, package_sha: str) -> dict[str, Any] | None:
    """C.4 draft extract from the package's appraisal figures (status draft; approved on import)."""
    a = pkg.appraisal
    if a is None:
        return None
    doc = next((d for d in pkg.documents if d.kind == "appraisal"), None)
    file_sha = doc.sha256 if doc and doc.sha256 else None
    src = f"package:{a.file_name or (doc.file_name if doc else 'appraisal')}"
    out: dict[str, Any] = {"status": "draft", "appraisal_sha256": file_sha or package_sha, "noi_basis": a.noi_basis.value}
    for name in PackageAppraisal.model_fields:
        if name in ("file_name", "noi_basis", "market_rent", "market_leasing", "mla_assignments"):
            continue
        fig = getattr(a, name)
        if fig is None:
            continue
        unit = _UNITS.get(name) or ("rate" if name in _RATES else "usd")
        out[name] = _sourced(fig, unit, src, file_sha)
    out["market_rent"] = [{"unit_type": m.unit_type, "rent": _sourced(m, m.unit, src, file_sha)} for m in a.market_rent]
    return out



def _hotel_trailing_room_revenue(periods) -> float | None:
    """Room revenue of the 12 months ending at the latest hotel period (code review 2026-11-28): the sum of periods
    that tile the year exactly, with no overlap and no gap.  None when the periods on file do not cover the full 12
    months: a month or a quarter is never stored as a year's rent (the monitor reads this figure as annual)."""
    from datetime import date, timedelta

    dated = [p for p in periods if p.room_revenue is not None]
    if not dated:
        return None
    end = max(p.period_end for p in dated)
    try:
        start = date(end.year - 1, end.month, end.day) + timedelta(days=1)
    except ValueError:  # 29 February
        start = date(end.year - 1, end.month, 28) + timedelta(days=1)
    picked: list = []
    for p in sorted(dated, key=lambda p: (p.period_end, p.period_start), reverse=True):
        if p.period_start < start or p.period_end > end:
            continue
        if any(p.period_start <= q.period_end and q.period_start <= p.period_end for q in picked):
            continue
        picked.append(p)
    covered = sum((p.period_end - p.period_start).days + 1 for p in picked)
    if covered != (end - start).days + 1:
        return None
    return round(sum(p.room_revenue.value for p in picked), 2)

def appraisal_mla(pkg: LoanPackage, appraisal_sha: str) -> dict[str, Any] | None:
    """``origination/appraisal_mla.json`` (``avm.appraisal_mla.v2``) from the package's market leasing rows and their
    assignments (the app's own read writes the same file from the PDF); None without any.  An original row (unit type
    and recovery structure) is a profile of its own (``v1:n`` ids, as a stored v1 read); a v2 row keeps its
    ``profile_id``, scope, space and terms (lease-year steps included); each assignment's suite ids are one assignment
    per suite.  No model call."""
    from avm.contracts.prepare import MlaAssignment, MlaProfile, MlaProposalV2, MlaTerm
    from avm.ingest.collateral import mla_legacy_entries
    from avm.ingest.mla import adapt_v1

    a = pkg.appraisal
    if a is None or not (a.market_leasing or a.mla_assignments):
        # no appraisal leasing: the final transaction memo's rows back them up (2026-11-27)
        f = pkg.final_transaction_memo
        if f is None or not (f.market_leasing or f.mla_assignments):
            return None
        return _mla_doc_from_rows(f, appraisal_sha, source_kind="final_transaction_memo")
    return _mla_doc_from_rows(a, appraisal_sha, source_kind="appraisal")


def _mla_doc_from_rows(a: Any, appraisal_sha: str, *, source_kind: str) -> dict[str, Any]:
    """``avm.appraisal_mla.v2`` from a section's leasing rows (the appraisal's or the FTM's)."""
    from avm.contracts.prepare import MlaAssignment, MlaProfile, MlaProposalV2, MlaTerm
    from avm.ingest.collateral import mla_legacy_entries
    from avm.ingest.mla import adapt_v1

    # one original row per unit type, the last one (as the old appraisal_market_structures): two rows of one unit type
    # would give the same (profile, recovery_structure, from year) twice, which MlaProposalV2 refuses
    by_unit: dict[str, Any] = {}
    for m in a.market_leasing:
        if not m.profile_id:
            by_unit[m.unit_type] = m
    originals = list(by_unit.values())
    v1 = adapt_v1({"found": True, "note": "", "entries": [
        {"space_type_label": m.unit_type, "space_type": m.unit_type, "name": "recovery_structure", "value": None,
         "text": m.recovery_structure, "unit": "text", "page": m.page, "quote": m.quote} for m in originals]})
    profiles: list[MlaProfile] = list(v1.profiles)
    terms: list[MlaTerm] = list(v1.terms)
    for m in (x for x in a.market_leasing if x.profile_id):
        profiles.append(MlaProfile(
            profile_id=m.profile_id, label=m.label or m.unit_type, scope=m.scope or ("unit_type" if m.unit_type else "space_type"),
            space_type=m.space_type, basis=m.basis, floors=tuple(x.strip() for x in m.floors.split(",") if x.strip()),
            size_min_sf=m.size_min_sf, size_max_sf=m.size_max_sf, area_sf=m.area_sf, page=m.page, quote=m.quote))
        # a row-level recovery structure is one term, unless the row already prints one (the same key would repeat)
        term_gives_recovery = any(t.name == "recovery_structure" and t.from_year is None for t in m.terms)
        if m.recovery_structure is not None and not term_gives_recovery:
            terms.append(MlaTerm(profile_id=m.profile_id, name="recovery_structure", value=None,
                                 text=m.recovery_structure, unit="text", page=m.page or 0, quote=m.quote))
        for t in m.terms:
            terms.append(MlaTerm(profile_id=m.profile_id, name=t.name, value=t.value, text=t.text, unit=t.unit,
                                 from_year=t.from_year, to_year=t.to_year, page=t.page or m.page or 0,
                                 quote=t.quote or m.quote))
    assignments: list[MlaAssignment] = []
    for x in a.mla_assignments:
        base = dict(profile_id=x.profile_id, tenant=x.tenant, area_sf=x.area_sf, floor=x.floor, vacant=x.vacant,
                    at_expiry=None if x.at_expiry in (None, "none") else x.at_expiry, page=x.page or 0, quote=x.quote)
        for sid in x.suite_ids or ("",):
            assignments.append(MlaAssignment(suite=sid, **base))
    prop = MlaProposalV2(found=True, note="from the loan package", profiles=tuple(profiles), terms=tuple(terms),
                         assignments=tuple(assignments))
    v2 = prop.model_dump(mode="json")
    memo_date = getattr(a, "memo_date", None) if source_kind == "final_transaction_memo" else None
    return {"format": "avm.appraisal_mla.v2", "appraisal_sha256": appraisal_sha, "source_file": "loan package",
            "source_kind": source_kind,
            **({"source_date": memo_date.value.isoformat()} if memo_date is not None else {}),
            "ai_run_id": None, "read": True, "found": True, "note": "from the loan package",
            "profiles": v2["profiles"], "terms": v2["terms"], "assignments": v2["assignments"],
            "entries": mla_legacy_entries(v2)}


def package_match_rows(pkg: LoanPackage) -> list[dict[str, Any]]:
    """The match file's rows from the package's assignments (2026-11-26): each suite id an assignment names is matched
    to its profile, status ``named_suite``; the first assignment for a suite wins.  No model call; the suites the
    package names none for are matched by the batch (the space-type join or MetIQ's match read)."""
    a = pkg.appraisal
    if a is None:
        return []
    rows: dict[str, dict[str, Any]] = {}
    for x in a.mla_assignments:
        for sid in x.suite_ids:
            rows.setdefault(sid, {"suite_id": sid, "profile_id": x.profile_id, "status": "named_suite",
                                  "note": "named by the loan package"})
    return list(rows.values())


def capital_out_of_opex(rows: list[OperationsRow], *, noi_before_capital: bool = False
                        ) -> tuple[list[OperationsRow], list[str]]:
    """Per statement period: capital lines (leasing commissions, TI, capex, reserves) that the printed total operating
    expenses includes come out of it and go back into NOI, the rule prepare applies to documents
    (``avm.ingest.collateral._capital_out_of_opex``): only when the printed total ties to the expense lines plus the
    capital lines and not to the expense lines alone.  The package keeps the figures as printed; this is the app's
    reading of them.

    ``noi_before_capital`` (a hotel, 2026-11-27): a capital line (the FF&E reserve) coded as an expense is a capital
    line, and an NOI printed after the capital lines (EGI less expenses less the reserve) is restated before them.  NOI
    is then always before the reserve, so the reserve is deducted once, by the model's own reserve line."""
    from avm.contracts import LineCode, Section
    from avm.ingest.collateral import CAPITAL_CODES, STATEMENT_TOL, _ties
    from avm.validation.ops_checks import NON_SUMMED, group_periods

    notes: list[str] = []
    if noi_before_capital:
        moved = [r for r in rows if r.line_code in CAPITAL_CODES and r.section is Section.OPEX]
        if moved:
            rows = [r.model_copy(update={"section": Section.CAPITAL}) if r in moved else r for r in rows]
            notes.append(f"{len(moved)} capital line(s) (reserves, capital expenditure) coded as expenses are capital "
                         "lines: never an operating expense")
    out = list(rows)
    for (start, end, _), idx in group_periods(rows).items():
        rs = [rows[i] for i in idx]
        cap = sum(r.amount for r in rs if r.line_code in CAPITAL_CODES)
        tot = next((i for i in idx if rows[i].line_code is LineCode.TOTAL_OPEX), None)
        if not cap or tot is None:
            continue
        opex = sum(r.amount for r in rs if r.section is Section.OPEX and r.line_code not in NON_SUMMED)
        printed = rows[tot].amount
        if noi_before_capital and (_ties(printed, opex, STATEMENT_TOL) or not _ties(printed, opex + cap, STATEMENT_TOL)):
            # the total is the expenses alone: is the printed NOI after the capital lines?
            noi_i = next((i for i in idx if rows[i].line_code is LineCode.NOI), None)
            egi_i = next((i for i in idx if rows[i].line_code is LineCode.EGI), None)
            if noi_i is not None and egi_i is not None:
                before = rows[egi_i].amount - printed
                if _ties(rows[noi_i].amount, before - abs(cap), STATEMENT_TOL) and not _ties(rows[noi_i].amount, before,
                                                                                             STATEMENT_TOL):
                    out[noi_i] = rows[noi_i].model_copy(update={"amount": round(before, 2)})
                    notes.append(f"{start}..{end}: NOI printed after the capital lines ({abs(cap):,.0f}): NOI "
                                 f"{rows[noi_i].amount:,.0f} -> {before:,.0f} (NOI is before reserves; the reserve is "
                                 "deducted once, below NOI)")
            continue
        if _ties(printed, opex, STATEMENT_TOL) or not _ties(printed, opex + cap, STATEMENT_TOL):
            continue
        out[tot] = rows[tot].model_copy(update={"amount": round(printed - cap, 2)})
        msg = f"{start}..{end}: capital lines ({cap:,.0f}) printed inside total operating expenses: total opex " \
              f"{printed:,.0f} -> {printed - cap:,.0f}"
        noi = next((i for i in idx if rows[i].line_code is LineCode.NOI), None)
        if noi is not None:
            out[noi] = rows[noi].model_copy(update={"amount": round(rows[noi].amount + abs(cap), 2)})
            msg += f", NOI {rows[noi].amount:,.0f} -> {rows[noi].amount + abs(cap):,.0f}"
        notes.append(msg + " (capital items are not operating expenses)")
    return out, notes


def _history_key(loan_id: str, what: str) -> str:
    """The synthetic ``file_sha256`` a package's history rows are keyed by (no file's bytes): stable across re-imports, so
    a re-import replaces its rows, and never equal to a document's sha256."""
    return hashlib.sha256(f"package:{loan_id}:{what}".encode()).hexdigest()


def _package_doc_name(pkg: LoanPackage, kind: str) -> str:
    """The history's file name: ``loan package``, plus the document's name when exactly one document of that kind."""
    docs = [d for d in pkg.documents if d.kind == kind]
    return f"loan package: {docs[0].file_name}" if len(docs) == 1 else "loan package"


def package_history(pkg: LoanPackage, ops: list[OperationsRow], ex: dict[str, Any] | None,
                    sched: RentSchedule | None) -> dict[str, Any]:
    """The history tables' figures for one package (``avm.store.history.record_history`` takes it as prepare's
    ``PrepareResult.history``): the rent roll as a snapshot and, for leased types, its tenants; each dated statement
    column of ``ops`` (already net of capital items: ``capital_out_of_opex``); the appraisal's headline figures
    (``ex``, the extract ``appraisal_extract`` builds); and the rent schedule, for leased types only.  The appraisal's
    market leasing is not recorded.  Keys: see ``_history_key``."""
    from avm.contracts.enums import UNIT_KERNEL_TYPES
    from avm.ingest.collateral import appraisal_history, period_totals
    from avm.validation.ops_checks import group_periods

    loan = pkg.loan_id
    unit_mode = pkg.property.property_type in UNIT_KERNEL_TYPES
    as_of_date = (pkg.rent_roll_date or pkg.as_of).isoformat()
    roll_sha = _history_key(loan, f"rent_roll:{as_of_date}")
    roll_file = _package_doc_name(pkg, "rent_roll")
    rr = list(pkg.rent_roll)

    def units(r: RentRollRow) -> tuple[float, float]:  # a unit-mix row stands for its units (as collateral._units)
        if r.unit_count:
            occ = r.occupied_units if r.occupied_units is not None else (0 if r.is_vacant else r.unit_count)
            return float(r.unit_count), float(min(occ, r.unit_count))
        return 1.0, 0.0 if r.is_vacant else 1.0

    total_sf = occupied_sf = n_units = occ_units = 0.0
    for r in rr:
        u, o = units(r)
        sf = r.area_sf * u if r.unit_count else r.area_sf
        total_sf += sf
        occupied_sf += sf * (o / u if u else 0.0)
        n_units += u
        occ_units += o
    if unit_mode:
        occupancy = occ_units / n_units if n_units else None
    else:
        denom = max(pkg.property.nra_sf or 0.0, total_sf)
        occupancy = min(1.0, occupied_sf / denom) if denom else None
    hotel_snap: dict[str, Any] = {}
    if pkg.hotel is not None:  # a hotel has no roll: its keys and the latest period's room-night occupancy and revenue
        h = pkg.hotel
        keys = int(h.keys.value) if h.keys is not None and h.keys.value >= 1 else None
        last = max(h.periods, key=lambda p: p.period_end, default=None)
        occ = last.occupancy.value if last is not None and last.occupancy is not None else None
        if occ is None and last is not None and last.rooms_sold is not None and keys:
            avail = last.rooms_available.value if last.rooms_available is not None else \
                keys * ((last.period_end - last.period_start).days + 1)
            occ = last.rooms_sold.value / avail if avail else None
        occ = occ if occ is not None and 0 <= occ <= 1 else None
        hotel_snap = {"unit_count": keys, "occupied_units": round(keys * occ) if keys and occ is not None else None,
                      "occupancy": round(occ, 6) if occ is not None else None,
                      "inplace_rent_annual": _hotel_trailing_room_revenue(h.periods)}
        roll_file = f"loan package: {h.source_file}" if h.source_file else "loan package"
    snapshot = {"file_sha256": roll_sha, "file_name": roll_file, "as_of_date": as_of_date,
                "nra_sf": pkg.property.nra_sf, "total_sf": round(total_sf, 2), "occupied_sf": round(occupied_sf, 2),
                "unit_count": int(n_units) if unit_mode else None,
                "occupied_units": int(occ_units) if unit_mode else None,
                "occupancy": round(occupancy, 6) if occupancy is not None else None,
                "inplace_rent_annual": round(sum(r.normalized_annual_rent() for r in rr), 2), "row_count": len(rr),
                **hotel_snap}
    tenants: list[dict[str, Any]] = []
    if not unit_mode:
        for i, r in enumerate(rr, start=1):
            vacant = r.is_vacant
            annual = 0.0 if vacant else r.normalized_annual_rent()
            psf = None if vacant or not r.area_sf else annual / r.area_sf
            rec = r.recovery_type.value if r.recovery_type else None
            tenants.append({"row_no": i, "suite_id": r.suite_id, "tenant_name": None if vacant else r.tenant_name,
                            "status": "vacant" if vacant else "occupied", "space_type": r.unit_type or None,
                            "area_sf": r.area_sf, "lease_start": r.lease_start.isoformat() if r.lease_start else None,
                            "lease_exp": r.lease_exp.isoformat() if r.lease_exp else None,
                            "rent_annual": round(annual, 2),
                            "rent_psf_year": round(psf, 4) if psf is not None else None,
                            "recovery_structure": rec, "recovery_type": rec,
                            "market_rent_psf_year": r.market_rent})

    ops_sha = _history_key(loan, "operations")
    ops_file = _package_doc_name(pkg, "operating_statement")
    periods: list[dict[str, Any]] = []
    for k, ((start, end, ptype), idx) in enumerate(group_periods(ops).items()):
        months = round(period_length_months(start, end))
        if not 1 <= months <= 12:
            continue
        rows = [ops[i] for i in idx]
        egi, tot, noi, noi_stated = period_totals(rows)
        periods.append({"file_sha256": ops_sha, "file_name": ops_file, "col": k,
                        "label": f"{start.isoformat()}..{end.isoformat()}", "period_start": start.isoformat(),
                        "period_end": end.isoformat(), "months": months, "basis": ptype.value,
                        "egi": round(egi, 2), "opex": round(tot, 2), "noi": round(noi, 2), "noi_stated": noi_stated,
                        "lines": [{"line_code": r.line_code.value, "line_label": r.line_label,
                                   "section": r.section.value, "amount": r.amount} for r in rows]})

    appraisal = appraisal_history(ex, _package_doc_name(pkg, "appraisal") if pkg.appraisal else None) if ex else None

    rent_schedule = None
    if not unit_mode:  # leased types: always a schedule record, so a re-import without one clears the old steps
        ids = {r.suite_id for r in rr}
        srows = [] if sched is None else [
            *({"suite_id": x.suite_id, "kind": x.kind, "code": x.code, "start": x.start.isoformat(),
               "amount": x.amount, "basis": x.basis.value, "status": x.status, "page": x.page, "quote": x.quote,
               "note": x.note} for x in sched.steps if x.suite_id in ids),
            *({"suite_id": x.suite_id, "kind": "lease_through", "code": None, "start": x.through.isoformat(),
               "amount": None, "basis": "", "status": x.status, "page": None, "quote": x.quote, "note": x.note}
              for x in sched.lease_through if x.suite_id in ids)]
        rent_schedule = {"file_sha256": roll_sha, "file_name": roll_file, "rows": srows}
    return {"rent_rolls": [{"snapshot": snapshot, "tenants": tenants}], "statement_periods": periods,
            "appraisal": appraisal, "rent_schedule": rent_schedule, "property_type": pkg.property.property_type.value}


def package_history_of(raw: bytes) -> dict[str, Any]:
    """The history of a stored package (its bytes, as ``import_package`` wrote them to ``loan_package.json``): the same
    figures and keys as the import's own (``record_package_history`` uses it to record an earlier import)."""
    pkg = parse_package(raw)
    ops, _ = capital_out_of_opex(list(pkg.operations), noi_before_capital=pkg.hotel is not None)
    ex = appraisal_extract(pkg, hashlib.sha256(raw).hexdigest())
    return package_history(pkg, ops, ex, pkg.rent_schedule)


@dataclass
class ImportResult:
    loan_id: str
    batch: str
    written: list[dict[str, str]]
    warnings: list[str] = field(default_factory=list)
    report_path: str = ""
    history: dict[str, Any] = field(default_factory=dict)
    """The history tables' figures (``package_history``); recorded by ``avm.cli.offline.import_loan_package``."""


def import_package(root: Path | str, batch: str, data: bytes | str, *,
                   approve_extract: Callable[..., Any] | None = None, today: date | None = None,
                   servicer: str = "package", batch_files: bool = True,
                   source_file: dict[str, Any] | None = None, loan_id: str | None = None) -> ImportResult:
    """Write a loan package as the prepare step's canonical files (rent roll, operations, property.yaml, appraisal
    extract, loans.csv row, manifest when new) and a ``prepare/{loan}/report.json`` naming the package as the source.

    The package replaces the loan's inputs that prepare (or an earlier import) wrote, property.yaml included: the
    uploader states the property facts.  A file edited by hand is never overwritten.  ``batch_files=False`` (a folder batch, whose
    settings live in the app) writes no ``manifest.yaml`` and no ``loans.csv`` row; ``source_file`` (the package file
    as found: its path and sha256) is recorded in the report.  Raises ``PackageError``
    (invalid package), ``avm.ingest.collateral.PrepareError`` (bad ids) or ``PrepareRefused`` (hand-edited files).
    """
    from avm.ingest.collateral import (
        OPS_HEADER,
        RR_HEADER,
        Plan,
        _check_ids,
        _csv_bytes,
        atomic_write,
        merged_loans_csv,
        recorded_shas,
    )

    root = Path(root).resolve()
    raw = data.encode() if isinstance(data, str) else data
    pkg = parse_package(raw)
    # the loan the upload is for (the app's loan id, or the package's own when none is given).  The package's loan ids
    # are not refused when they differ (2026-11-27, user): the files are written under the loan id used and each
    # difference is a warning.  The package file itself is kept as uploaded.
    notes: list[str] = []
    if loan_id is not None and loan_id != pkg.loan_id:
        notes.append(f"the package is for loan {pkg.loan_id!r}; it is imported as loan {loan_id!r}")
        pkg = pkg.model_copy(update={"loan_id": loan_id})
    loan_id = pkg.loan_id
    if pkg.property.loan_id != loan_id:
        notes.append(f"the package's property loan id {pkg.property.loan_id!r} is imported as {loan_id!r}")
        pkg = pkg.model_copy(update={"property": pkg.property.model_copy(update={"loan_id": loan_id})})
    _check_ids(batch, loan_id)
    today = today or date.today()
    sha = hashlib.sha256(raw).hexdigest()
    plan = Plan(root)
    warnings: list[str] = list(notes)
    rep_dir = f"batches/{batch}/prepare/{loan_id}"

    pkg_rel = f"{rep_dir}/loan_package.json"
    plan.add(pkg_rel, raw, guarded=False)
    is_hotel = pkg.hotel is not None
    rr_bytes = _csv_bytes(RR_HEADER, [r.model_dump(mode="json") for r in pkg.rent_roll])
    sched = pkg.rent_schedule or RentSchedule()
    if is_hotel:
        # a hotel has no rent roll and no rent schedule (2026-11-27): its rooms are the hotel file.  A rent roll an
        # earlier import of this loan wrote (as another property type) stays on disk and is not used for a hotel.
        plan.add(f"batches/{batch}/{HOTEL_DIR}/{loan_id}.json",
                 (pkg.hotel.model_copy(update={"file_sha256": sha}).model_dump_json(indent=1) + "\n").encode())
        if pkg.rent_schedule is not None:
            warnings.append("rent_schedule is not used for a hotel (no leases)")
        if (root / "batches" / batch / "rent_roll" / f"{loan_id}.csv").exists():
            warnings.append("a rent roll from an earlier import of this loan is on file: it is not used for a hotel")
    else:
        plan.add(f"batches/{batch}/rent_roll/{loan_id}.csv", rr_bytes)
        ids = {r.suite_id for r in pkg.rent_roll}
        unknown = sorted({x.suite_id for x in (*sched.steps, *sched.lease_through)} - ids)
        if unknown:
            warnings.append(f"rent_schedule names suites not on the rent roll: {', '.join(unknown)} (ignored)")
        plan.add(f"batches/{batch}/rent_schedule/{loan_id}.json",
                 (sched.model_copy(update={"source_file": "loan package", "file_sha256": sha}).model_dump_json(indent=1)
                  + "\n").encode())
    ops, capital_notes = capital_out_of_opex(list(pkg.operations), noi_before_capital=is_hotel)
    plan.add(f"batches/{batch}/operations/{loan_id}.csv",
             _csv_bytes(OPS_HEADER, [r.model_dump(mode="json") for r in ops]))
    py = pkg.property.model_dump(mode="json", exclude_none=True)
    py_text = (f"# property.yaml from loan package {sha[:12]} ({pkg.prepared_by}, imported {today.isoformat()})\n"
               + yaml.safe_dump(py, sort_keys=False, allow_unicode=True))
    plan.add(f"properties/{loan_id}/property.yaml", py_text.encode())
    ex = appraisal_extract(pkg, sha)
    ex_rel = f"properties/{loan_id}/origination/appraisal_extract.json"
    if ex is not None:
        plan.add(ex_rel, (json.dumps(ex, indent=2, sort_keys=True) + "\n").encode())
        mla = appraisal_mla(pkg, ex["appraisal_sha256"])
        mla_rel = f"properties/{loan_id}/origination/appraisal_mla.json"
        if mla is None:
            # an earlier package's market leasing must not outlive this one (review); the app's own read of the PDF
            # stays: the same sha is the same appraisal
            try:
                old = json.loads((root / mla_rel).read_text())
            except (OSError, ValueError):
                old = None
            if isinstance(old, dict) and old.get("source_file") == "loan package":
                mla = {**old, "format": "avm.appraisal_mla.v2", "found": False, "profiles": [], "terms": [],
                       "assignments": [], "note": "the loan package gives none"}
        if mla is not None:
            plan.add(mla_rel, (json.dumps(mla, indent=2) + "\n").encode())
        # the match file (avm.mla_match.v1) from the package's suite ids; written on every import with an appraisal, so
        # an earlier package's match never stands next to this one (rows empty = the batch matches by space type)
        plan.add(f"batches/{batch}/standardized/{loan_id}/mla_match.json",
                 (json.dumps({"schema": "avm.mla_match.v1", "appraisal_sha256": ex["appraisal_sha256"],
                              "rent_roll_sha256": hashlib.sha256(rr_bytes).hexdigest(), "source": "loan package", "ai_run_id": None,
                              "note": "matched by the loan package's suite ids", "rows": package_match_rows(pkg)},
                             indent=1) + "\n").encode())
        pdf = root / "properties" / loan_id / "origination" / "appraisal.pdf"
        if pdf.exists() and hashlib.sha256(pdf.read_bytes()).hexdigest() != ex["appraisal_sha256"]:
            warnings.append("properties/{0}/origination/appraisal.pdf is not the package's appraisal: the extract's "
                            "sha does not match it, so the index approach and bridge are dropped (V-APP-01). "
                            "Remove the PDF or give documents[].sha256 for the appraisal.".format(loan_id))
    else:
        ftm_mla = appraisal_mla(pkg, sha) if pkg.final_transaction_memo is not None else None
        if ftm_mla is not None:  # no appraisal, but the FTM's market leasing back them up (2026-11-27)
            plan.add(f"properties/{loan_id}/origination/appraisal_mla.json",
                     (json.dumps(ftm_mla, indent=2) + "\n").encode())
            warnings.append("package has no appraisal: the final transaction memo's market leasing assumptions are used")
        # an earlier import's appraisal extract must not outlive this package (as the MLA above): a reviewed extract
        # the package wrote is kept as a draft, so V-APP-01 drops the index approach and bridge on the next batch
        try:
            old_ex = json.loads((root / ex_rel).read_text())
        except (OSError, ValueError):
            old_ex = None
        if isinstance(old_ex, dict) and old_ex.get("status") == "reviewed" and _from_package(old_ex):
            plan.add(ex_rel, (json.dumps({**old_ex, "status": "draft"}, indent=2, sort_keys=True) + "\n").encode())
            warnings.append("package has no appraisal: an appraisal extract from an earlier package import is kept as a "
                            "draft, so no index approach or bridge (V-APP-01)")
        else:
            warnings.append("package has no appraisal: no index approach or bridge (V-APP-01)")

    bdir = root / "batches" / batch
    rec_files, rec_rows = recorded_shas(root, loan_id)
    row_text = None
    if batch_files and not (bdir / "manifest.yaml").exists():
        man_text = (f"# Batch created by avm import-package ({today.isoformat()}).\n"
                    f"as_of_label: {batch}\nas_of: {pkg.as_of.isoformat()}\nfrequency: annual\nhold_years: 10\n"
                    "discount_timing: end\nncreif_vintage: 2026Q3\nai:\n  enabled: false\n")
        Manifest.model_validate(yaml.safe_load(man_text))
        plan.add(f"batches/{batch}/manifest.yaml", man_text.encode())
    if batch_files:
        row = {"loan_id": loan_id, "property_name": pkg.property.property_name,
               "property_type": pkg.property.property_type.value, "servicer": servicer, "as_of": pkg.as_of.isoformat(),
               "current_balance": "", "maturity_date": "", "include": "true",
               "rent_roll_date": pkg.rent_roll_date.isoformat() if pkg.rent_roll_date else ""}
        loans_bytes, row_text = merged_loans_csv(bdir / "loans.csv", row, rec_rows)
        plan.add(f"batches/{batch}/loans.csv", loans_bytes, guarded=False)

    report: dict[str, Any] = {
        "loan_id": loan_id, "batch": batch, "as_of": pkg.as_of.isoformat(),
        "prepared_at": datetime.now(UTC).isoformat(),
        "source": {"kind": "loan_package", "format": PACKAGE_FORMAT, "sha256": sha, "prepared_by": pkg.prepared_by,
                   "documents": [d.model_dump(mode="json") for d in pkg.documents], "notes": list(pkg.notes),
                   **({"file": source_file} if source_file else {})},
        "read": [{"file": d.file_name, "sha256": d.sha256, "kind": d.kind, "reason": "loan package", "used": True}
                 for d in pkg.documents],
        "warnings": [{"code": "PKG", "message": w, "file": pkg_rel} for w in warnings],
        "placeholders": [], "mappings": [], "notes": [f"inputs imported from loan package {sha[:12]}", *capital_notes],
        "ai_runs": {}, "checks": [], "loans_csv_row": row_text, "appraisal_approval": None,
    }
    try:
        history = package_history(pkg, ops, ex, pkg.rent_schedule)
    except Exception as e:  # noqa: BLE001 - the files are the import; the history is a warning, never a failed import
        history = {}
        warnings.append(f"HISTORY-NOT-RECORDED: the package's history figures could not be built "
                        f"({type(e).__name__}: {str(e)[:200]}); the prepared inputs are unaffected")
    written = plan.check(rec_files)  # files written by prepare or an earlier import are replaced; a hand edit refuses
    plan.commit()
    if ex is not None and approve_extract is not None:
        try:
            approve_extract(root, loan_id, PACKAGE_APPROVER, today=today)
            report["appraisal_approval"] = {"reviewed_by": PACKAGE_APPROVER, "reviewed_at": today.isoformat(),
                                            "note": "figures as stated in the uploaded package"}
            final = hashlib.sha256((root / ex_rel).read_bytes()).hexdigest()
            for w in written:  # the approved file is ours too: a later import may replace it
                if w["path"] == ex_rel:
                    w["sha256"] = final
        except Exception as e:  # noqa: BLE001 - recorded; the files stay written
            warnings.append(f"appraisal extract not approved ({type(e).__name__}: {e}); it stays a draft")
            report["warnings"] = [{"code": "PKG", "message": w, "file": pkg_rel} for w in warnings]
    report["written"] = written
    rep_rel = f"{rep_dir}/report.json"
    atomic_write(root / rep_rel, (json.dumps(report, indent=2, default=str) + "\n").encode())
    return ImportResult(loan_id, batch, written, warnings, rep_rel, history)


__all__ = [
    "HOTEL_DIR",
    "PACKAGE_FORMAT",
    "ImportResult",
    "LoanPackage",
    "PackageError",
    "import_package",
    "loan_package_schema",
    "package_history",
    "package_history_of",
    "parse_package",
]
