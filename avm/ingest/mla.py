"""Appraisal market leasing assumptions (MLA), v2: reading the stored file, the average mode, and the overlay of a
profile's printed terms on a unit type (plan 2026-11-26, MLA v2).

Pure functions over ``avm.contracts.prepare.MlaProposalV2``.  No model call, no network, no regex on document text.

* ``load_mla`` reads ``origination/appraisal_mla.json``: a v2 file (``profiles`` present) as stored, or a v1 file
  (``entries``) adapted in memory (never rewritten).  The gating is the one ``avm.cli.batch._appraisal_mla`` applies: the
  read must be of this appraisal (same PDF sha256, or the extract's sha when there is no PDF) and must have succeeded.
* ``average_rents`` is the ``mla_mode: average`` figure: one appraisal market rent per space type (property-wide when a
  space type has none), area-weighted when every profile of the set prints an area, otherwise simple.  Same unit only.
* ``resolve_source`` is the per-suite fallback order (plan, MATCH + FALLBACK).
* ``overlay_profile`` lays a profile's printed terms over a library unit type, converting the printed units.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from avm.contracts.enums import SourceType
from avm.contracts.inputs import Sourced, UnitTypeAssumptions
from avm.contracts.prepare import MlaAssignment, MlaMatch, MlaProfile, MlaProposalV2, MlaTerm
from avm.contracts.provenance import Provenance
from avm.ingest.readers import file_sha256

V2_KEYS = ("found", "note", "profiles", "terms", "assignments", "ai_run_id")
"""The v2 payload keys; the file's header (appraisal_sha256, source_file, read...) is read by ``load_mla`` itself."""
RESIDENTIAL = "residential"
NON_LEASED = frozenset({"", "property", RESIDENTIAL})
"""Space types that carry no leased market rent (a whole-property or residential assumption)."""
PER_SF_YEAR = "usd_psf_year"
PER_SF_MONTH = "usd_psf_month"
PROFILE_BASES = ("dcf_input", "legacy")
"""Profiles the averages and the sole-profile join draw on first: the software's DCF inputs (or a v1 read)."""


@dataclass(frozen=True)
class AverageRent:
    """One appraisal average market rent ($/SF/yr at the appraisal date)."""

    value: float
    space_type: str
    profile_ids: tuple[str, ...]
    how: str


# -- reading ---------------------------------------------------------------------------------------------------------


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None


def adapt_v1(doc: Mapping[str, Any]) -> MlaProposalV2:
    """A v1 read (flat ``entries``) as a v2 proposal, in memory.  Each distinct (space type label, space type) is one
    profile ``v1:n``, basis ``legacy``.  No assignments: v1 never carried them."""
    key_to_pid: dict[tuple[str, str], str] = {}
    profiles: list[MlaProfile] = []
    terms: list[MlaTerm] = []
    for e in doc.get("entries") or ():
        if not isinstance(e, dict):
            continue
        label = str(e.get("space_type_label") or "").strip()
        st = str(e.get("space_type") or "")
        k = (label, st)
        if k not in key_to_pid:
            pid = f"v1:{len(key_to_pid) + 1}"
            key_to_pid[k] = pid
            if not label and st in NON_LEASED and st != RESIDENTIAL:
                scope, space = "property", ""
            elif st == RESIDENTIAL:
                scope, space = "unit_type", ""
            else:
                scope, space = "space_type", st
            profiles.append(MlaProfile(profile_id=pid, label=label or "property", scope=scope, space_type=space,
                                       basis="legacy", page=e.get("page") if isinstance(e.get("page"), int) else None,
                                       quote=str(e.get("quote") or "")))
        terms.append(MlaTerm(profile_id=key_to_pid[k], name=str(e.get("name") or ""), value=_num(e.get("value")),
                             text=str(e.get("text") or ""), unit=str(e.get("unit") or "text"),
                             page=int(e.get("page") or 0), quote=str(e.get("quote") or "")))
    return MlaProposalV2(found=bool(doc.get("found")), note=str(doc.get("note") or ""), profiles=tuple(profiles),
                         terms=tuple(terms), ai_run_id=doc.get("ai_run_id"))


def to_entries(p: MlaProposalV2) -> tuple[dict[str, Any], ...]:
    """The v1 entry view of a v2 read, for the market rent and recovery structure readers (``market_rent.mla_market_rents``,
    ``assemble.appraisal_market_structures``).  Whole-term terms and the profile areas only; stepped terms are read by
    the leasing profiles, not here.  Where a space type has DCF-input profiles, only those are used (the same rule as
    ``average_rents``).  A unit-type profile is ``residential``; a whole-property profile is ``property``.  Each entry
    carries its profile's ``scope`` (MetIQ's, never derived from a label)."""
    # a whole-property profile is a kind of its own: a blank-typed DCF-input profile of another scope never displaces a
    # whole-property conclusion (2026-11-27)
    dcf_types = {(prof.scope == "property", prof.space_type) for prof in p.profiles if prof.basis == "dcf_input"}
    keep = {prof.profile_id: prof for prof in p.profiles
            if prof.basis == "dcf_input" or (prof.scope == "property", prof.space_type) not in dcf_types}
    out: list[dict[str, Any]] = []
    for prof in keep.values():
        st = "residential" if prof.scope == "unit_type" else ("property" if prof.scope == "property" else prof.space_type)
        base = {"space_type_label": prof.label, "space_type": st, "scope": prof.scope}
        if prof.area_sf:
            out.append({**base, "name": "area_sf", "value": prof.area_sf, "text": "", "unit": "sf",
                        "page": prof.page or 0, "quote": prof.quote})
    for t in p.terms:
        if t.from_year is not None or t.profile_id not in keep:
            continue
        prof = keep[t.profile_id]
        st = "residential" if prof.scope == "unit_type" else ("property" if prof.scope == "property" else prof.space_type)
        out.append({"space_type_label": prof.label, "space_type": st, "scope": prof.scope, "name": t.name, "value": t.value,
                    "text": t.text, "unit": t.unit, "page": t.page, "quote": t.quote})
    return tuple(out)


def parse_stored(doc: Mapping[str, Any]) -> MlaProposalV2 | None:
    """The proposal in a stored MLA document (v2 or v1 shape), or ``None`` when it does not validate."""
    try:
        if "profiles" in doc or doc.get("schema") == "avm.appraisal_mla.v2":
            return MlaProposalV2.model_validate({k: doc[k] for k in V2_KEYS if k in doc})
        return adapt_v1(doc)
    except (ValidationError, TypeError, ValueError):
        return None


def ftm_read_current(doc: dict, ftm_pdf: Path | None, extract_sha: str | None) -> bool:
    """Whether an MLA file taken from the final transaction memo belongs to the loan now (2026-11-27): a read of the
    FTM PDF must match that PDF's sha256; a read from a loan package (``source_file`` ``loan package``) must match the
    loan's appraisal extract (the package carries no PDF)."""
    if doc.get("source_file") == "loan package":  # no appraisal extract on file: the package's FTM read is the one
        return extract_sha is None or doc.get("appraisal_sha256") == extract_sha
    return ftm_pdf is not None and ftm_pdf.exists() and doc.get("appraisal_sha256") == file_sha256(ftm_pdf)


def load_mla(path: Path, pdf: Path | None = None, extract_sha: str | None = None,
             ftm_pdf: Path | None = None) -> MlaProposalV2 | None:
    """The appraisal's MLA as read, or ``None`` when there is none for this appraisal (missing, failed, another
    appraisal's read, or not validating).  A read taken from the final transaction memo (``source_kind``, 2026-11-27)
    is checked against ``ftm_pdf``."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not doc.get("read") or not doc.get("found"):
        return None
    if doc.get("source_kind") == "final_transaction_memo":
        if not ftm_read_current(doc, ftm_pdf, extract_sha):
            return None
    elif pdf is not None and pdf.exists():
        if doc.get("appraisal_sha256") != file_sha256(pdf):
            return None
    elif not extract_sha or doc.get("appraisal_sha256") != extract_sha:
        return None
    return parse_stored(doc)


# -- terms and units -------------------------------------------------------------------------------------------------


def _term_map(p: MlaProposalV2) -> dict[str, dict[str, MlaTerm]]:
    """profile id -> term name -> the whole-term row (``from_year`` None).  Stepped rows are read separately."""
    out: dict[str, dict[str, MlaTerm]] = {}
    for t in p.terms:
        if t.from_year is None:
            out.setdefault(t.profile_id, {})[t.name] = t
    return out


def _rent_psf_year(t: MlaTerm | None) -> float | None:
    """A printed market rent as $/SF/yr (monthly x 12), or ``None`` when it is not a positive per-SF figure."""
    if t is None or t.value is None or t.value <= 0:
        return None
    if t.unit == PER_SF_YEAR:
        return t.value
    if t.unit == PER_SF_MONTH:
        return t.value * 12.0
    return None


def _months(t: MlaTerm) -> float | None:
    """A printed duration in months (years x 12)."""
    if t.value is None:
        return None
    if t.unit == "years":
        return t.value * 12.0
    if t.unit == "months":
        return t.value
    return None


def _leased(profile: MlaProfile) -> bool:
    return profile.scope != "unit_type" and profile.space_type not in NON_LEASED


# -- average mode ----------------------------------------------------------------------------------------------------


def average_rents(p: MlaProposalV2) -> dict[str, AverageRent]:
    """The ``mla_mode: average`` market rents by space type, plus ``"property"`` for all leased profiles together.

    Within a space type the DCF-input profiles are used when any exist (else all of them).  Area-weighted when every
    profile in the set prints an area; otherwise a simple average.  Figures in another unit than $/SF/yr are converted
    where the unit is monthly; anything else is not used.
    """
    terms = _term_map(p)
    rows: list[tuple[MlaProfile, float]] = []
    for prof in p.profiles:
        if not _leased(prof):
            continue
        r = _rent_psf_year(terms.get(prof.profile_id, {}).get("market_rent"))
        if r is not None:
            rows.append((prof, r))
    out: dict[str, AverageRent] = {}
    for st in sorted({prof.space_type for prof, _ in rows}):
        group = [(prof, r) for prof, r in rows if prof.space_type == st]
        if any(prof.basis in PROFILE_BASES for prof, _ in group):
            group = [(prof, r) for prof, r in group if prof.basis in PROFILE_BASES]
        out[st] = _average(group, st)
    if rows:
        group = list(rows)
        out["property"] = _average(group, "property")
    return out


def _average(group: list[tuple[MlaProfile, float]], key: str) -> AverageRent:
    areas = [prof.area_sf for prof, _ in group]
    ids = tuple(prof.profile_id for prof, _ in group)
    if len(group) > 1 and all(a is not None and a > 0 for a in areas):
        tot = sum(areas)  # type: ignore[arg-type]
        val = sum(r * a for (_, r), a in zip(group, areas)) / tot  # type: ignore[operator]
        how = f"area-weighted average of {len(group)} profiles"
    else:
        val = sum(r for _, r in group) / len(group)
        how = f"simple average of {len(group)} profiles"
    return AverageRent(value=val, space_type=key, profile_ids=ids, how=how)


def grown_average(avg: AverageRent, growth_factor: float) -> float:
    """The average grown by the library market rent growth factor (user rule, 2026-11-26)."""
    return avg.value * growth_factor


# -- per-suite fallback ----------------------------------------------------------------------------------------------


def resolve_source(match: MlaMatch | None, suite_space_type: str, p: MlaProposalV2 | None,
                   averages: Mapping[str, AverageRent]) -> tuple[str, str]:
    """Where one suite's leasing terms come from, before per-field overrides and the rent roll's own fields:

    ``("profile", id)`` the matched profile; ``("profile", id)`` the sole leased profile of the suite's space type;
    ``("space_type_average", st)``; ``("property_average", "property")``; ``("library", "")``.  Never raises.
    """
    if p is None:
        return ("library", "")
    if match is not None and match.profile_id and match.status != "none":
        if any(prof.profile_id == match.profile_id for prof in p.profiles):
            return ("profile", match.profile_id)
    same = [prof for prof in p.profiles if _leased(prof) and prof.space_type == suite_space_type]
    if len(same) == 1:
        return ("profile", same[0].profile_id)
    if suite_space_type in averages:
        return ("space_type_average", suite_space_type)
    if "property" in averages:
        return ("property_average", "property")
    return ("library", "")


# -- overlay ---------------------------------------------------------------------------------------------------------


def _sourced(value: float, unit: str, t: MlaTerm | None, source_file: str | None, note: str) -> Sourced[float]:
    prov = Provenance(source_type=SourceType.APPRAISAL, source_file=source_file,
                      locator=(f"page {t.page}" if t is not None and t.page else None),
                      raw_text=(t.quote if t is not None else None), resolution_level="appraisal_mla_profile",
                      note=note)
    return Sourced[float](value=round(value, 6), unit=unit, prov=prov)


def overlay_profile(base: UnitTypeAssumptions, terms: Mapping[str, MlaTerm], *, source_file: str | None,
                    rent_psf_year: float | None = None, rent_growth: float = 1.0, ti_growth: float = 1.0,
                    stepped_lc: Mapping[str, float] | None = None) -> UnitTypeAssumptions:
    """``base`` (the library row for the cohort's unit type) with the profile's printed terms laid over it.

    Conversions (plan, ENGINE / Conversions): years -> months; ``renewal_rent_adjustment`` = renewal rent / new rent
    - 1; ``downtime_months`` = the new-lease months vacant; vacant absorption ``absorption_months`` N -> lease-up N;
    ``months_to_lease_start`` M -> lease-up 2M (the engine takes half, ``rollover.py``); TI grown by ``ti_growth`` from
    the date of value to the analysis start; a $/SF leasing commission (``lc_*``) is converted to a rate over the
    profile's term rent; ``rent_escalation`` -> ``lease_escalation_pct``.  ``stepped_lc`` is the one effective rate
    per LC field already collapsed by the caller (the stepped years weighted by escalated rent).  Printed terms that
    the engine does not model (vacant TI/LC, general vacancy timing, growth paths, exit) are not read here (V-IN-57).
    ``rent_psf_year`` is the profile's market rent in $/SF/yr at the appraisal date, grown by ``rent_growth``.
    """
    upd: dict[str, Sourced[float]] = {}
    t = terms

    def put(field: str, term_name: str, value: float | None, unit: str, note: str) -> None:
        if value is not None:
            upd[field] = _sourced(value, unit, t.get(term_name), source_file, note)

    if rent_psf_year is not None:
        put("market_rent", "market_rent", rent_psf_year * rent_growth, "usd_psf_year",
            f"appraisal profile market rent ${rent_psf_year:,.2f} grown x{rent_growth:.4f}")
    rn = t.get("renewal_probability")
    if rn is not None and rn.value is not None:
        put("renewal_probability", "renewal_probability", rn.value, "rate", "appraisal profile renewal probability")
    for field, name in (("term_new_months", "term_new_months"), ("term_renewal_months", "term_renewal_months")):
        if name in t and _months(t[name]) is not None:
            put(field, name, _months(t[name]), "months", f"appraisal profile {name} (years x 12 where printed in years)")
    if "downtime_months" in t and _months(t["downtime_months"]) is not None:
        put("downtime_months", "downtime_months", _months(t["downtime_months"]), "months",
            "appraisal profile months vacant (new leases)")
    for field in ("free_rent_new_months", "free_rent_renewal_months"):
        if field in t and _months(t[field]) is not None:
            put(field, field, _months(t[field]), "months", f"appraisal profile {field}")
    for field in ("ti_new", "ti_renewal"):
        if field in t and t[field].value is not None:
            put(field, field, t[field].value * ti_growth, "usd_psf",
                f"appraisal profile {field} ${t[field].value:,.2f}/SF grown x{ti_growth:.4f} to the analysis start")
    for field in ("lc_new", "lc_renewal"):
        if stepped_lc and field in stepped_lc:
            put(field, field, stepped_lc[field], "rate", f"appraisal profile {field} (stepped years collapsed)")
        elif field in t and t[field].value is not None:
            if t[field].unit.startswith("usd_psf"):
                continue  # a $/SF commission needs the term rent: the caller converts it (see ``lc_rate_from_psf``)
            put(field, field, t[field].value, "rate", f"appraisal profile {field}")
    if rent_psf_year is not None and "market_rent_renewal" in t:
        rr = _rent_psf_year(t["market_rent_renewal"])
        if rr is not None and rent_psf_year > 0:
            put("renewal_rent_adjustment", "market_rent_renewal", rr / rent_psf_year - 1.0, "rate",
                "appraisal renewal rent over new rent, less one")
    if "absorption_months" in t and t["absorption_months"].value is not None:
        put("vacant_lease_up_months", "absorption_months", t["absorption_months"].value, "months",
            "appraisal vacant absorption over N months")
    elif "months_to_lease_start" in t and t["months_to_lease_start"].value is not None:
        put("vacant_lease_up_months", "months_to_lease_start", 2.0 * t["months_to_lease_start"].value, "months",
            "appraisal months to lease start (doubled: the engine takes half, rollover.py)")
    if "rent_escalation" in t and t["rent_escalation"].value is not None:
        put("lease_escalation_pct", "rent_escalation", t["rent_escalation"].value, "rate",
            "appraisal annual rent escalation")
    return base.model_copy(update=upd) if upd else base


def lc_rate_from_psf(commission_psf: float, rent_psf_year: float, term_years: float) -> float:
    """A $/SF commission as a share of the term's rent (the engine's ``lc_*`` is a share of term rent)."""
    if rent_psf_year <= 0 or term_years <= 0:
        raise ValueError("rent and term must be positive")
    return commission_psf / (rent_psf_year * term_years)


def stepped_lc_rate(steps: Iterable[tuple[float, int, int]], term_years: float, escalation: float) -> float:
    """One effective LC rate from stepped years ``(rate, from_year, to_year)``: each year's rate weighted by its escalated
    rent (``(1 + escalation) ** (year - 1)``), over the term.  Years not covered by a step carry no commission."""
    num = 0.0
    den = 0.0
    for rate, lo, hi in steps:
        for y in range(lo, hi + 1):
            if y > term_years:
                break
            w = (1.0 + escalation) ** (y - 1)
            num += rate * w
            den += w
    if den <= 0:
        raise ValueError("no stepped year inside the term")
    return num / den


__all__ = [
    "AverageRent",
    "adapt_v1",
    "average_rents",
    "build_leasing_profiles",
    "collapse_to_average",
    "load_match_file",
    "to_entries",
    "match_suites",
    "MODELLED_TERMS",
    "grown_average",
    "load_mla",
    "lc_rate_from_psf",
    "overlay_profile",
    "parse_stored",
    "resolve_source",
    "stepped_lc_rate",
]


# -- matching, the average mode and the profile set ------------------------------------------------------------------


def match_suites(p: MlaProposalV2, suites: Iterable[tuple[str, str | None, str | None]]) -> list[MlaMatch]:
    """One match per rent-roll suite ``(suite_id, tenant_name, unit_type)``.  Code classifies nothing (user rule,
    2026-11-26): the only joins are EXACT equality of the suite id, and EXACT equality of the space type enum.  Labels,
    tenant names and case are never normalised or fuzzy-matched; a printed name such as "202 and 205" or a tenant name
    is resolved by MetIQ's match step (the ``avm.mla_match.v1`` file, see ``load_match_file``), not here.

    ``named_suite`` when an assignment carries this exact suite id; ``space_type`` when the suite's unit type is
    exactly the space type of one leased profile; otherwise ``none`` (the mode's average applies).
    """
    by_suite: dict[str, MlaAssignment] = {}
    for a in p.assignments:
        if a.suite and a.suite not in by_suite:
            by_suite[a.suite] = a
    leased = [prof for prof in p.profiles if _leased(prof)]
    out: list[MlaMatch] = []
    for suite_id, _tenant, unit_type in suites:
        a = by_suite.get(suite_id)
        if a is not None:
            out.append(MlaMatch(suite_id=suite_id, profile_id=a.profile_id, status="named_suite",
                                note=f"appraisal names suite {a.suite}", at_expiry=a.at_expiry))
            continue
        same = [prof for prof in leased if unit_type is not None and prof.space_type == unit_type]
        if len(same) == 1:
            out.append(MlaMatch(suite_id=suite_id, profile_id=same[0].profile_id, status="space_type",
                                note=f"sole leasing profile of space type {same[0].space_type}"))
        else:
            out.append(MlaMatch(suite_id=suite_id, profile_id="", status="none",
                                note=("no profile for this space type" if not same else
                                      f"{len(same)} profiles for space type; no suite id names one")))
    return out


def load_match_file(path: Path, suite_ids: Iterable[str], *, appraisal_sha256: str | None = None,
                    rent_roll_sha256: str | None = None) -> tuple[list[MlaMatch] | None, str | None]:
    """MetIQ's match rows (``avm.mla_match.v1``: ``{"schema", "appraisal_sha256", "rent_roll_sha256", "rows": [...]}``)
    as ``(rows, None)``, or ``(None, reason)`` when the file is ignored:

    * missing or not a valid match file: ``(None, None)``, nothing to say;
    * its ``appraisal_sha256`` is not the MLA in use (or it has none): ignored, with a reason (the caller warns);
    * its ``rent_roll_sha256`` is not the current rent roll (or it has none): ignored, with a reason; the code join
      still applies.

    Rows for suites not in ``suite_ids`` are dropped; a suite with no row is left to ``match_suites``.  The rows are used as
    they are (no code reclassifies them).
    """
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return None, None
    if not isinstance(doc, dict) or doc.get("schema") != "avm.mla_match.v1" or not isinstance(doc.get("rows"), list):
        return None, None
    if appraisal_sha256 is not None and doc.get("appraisal_sha256") != appraisal_sha256:
        return None, (f"MLA match file ignored: it is for appraisal {doc.get('appraisal_sha256') or 'none'}, not the "
                      f"appraisal in use; suites matched in code")
    if rent_roll_sha256 is not None and doc.get("rent_roll_sha256") != rent_roll_sha256:
        return None, ("MLA match file ignored: it is for a different rent roll than the current one; suites matched "
                      "in code")
    want = set(suite_ids)
    out: list[MlaMatch] = []
    try:
        for r in doc["rows"]:
            if isinstance(r, dict) and r.get("suite_id") in want:
                out.append(MlaMatch.model_validate({k: r[k] for k in r if k in MlaMatch.model_fields}))
    except ValidationError:
        return None, "MLA match file ignored: rows do not validate; suites matched in code"
    return out, None


def collapse_to_average(p: MlaProposalV2) -> MlaProposalV2:
    """The ``mla_mode: average`` proposal: one profile ``avg:{space type}`` per leased space type, its whole-term numeric
    terms averaged over the space type's profiles (area-weighted when every profile prints an area, else simple;
    only terms printed in one unit).  Stepped terms are not averaged (V-IN-57 territory).  No assignments."""
    terms = _term_map(p)
    groups: dict[str, list[MlaProfile]] = {}
    for prof in p.profiles:
        if _leased(prof):
            groups.setdefault(prof.space_type, []).append(prof)
    profiles: list[MlaProfile] = []
    out_terms: list[MlaTerm] = []
    for st, members in sorted(groups.items()):
        # the DCF-input (or v1) profiles only when the space type has any: a narrative conclusion never averages in
        if any(m.basis in PROFILE_BASES for m in members):
            members = [m for m in members if m.basis in PROFILE_BASES]
        pid = f"avg:{st}"
        areas = [m.area_sf for m in members]
        weighted = len(members) > 1 and all(a is not None and a > 0 for a in areas)
        profiles.append(MlaProfile(profile_id=pid, label=f"average of {len(members)} profiles", scope="space_type",
                                   space_type=st, basis="dcf_input"))
        names = sorted({n for m in members for n in terms.get(m.profile_id, {})})
        for name in names:
            rows = [(m, terms[m.profile_id][name]) for m in members if name in terms.get(m.profile_id, {})]
            units = {t.unit for _, t in rows}
            vals = [(m, t) for m, t in rows if t.value is not None]
            if len(units) != 1 or not vals:
                continue
            if weighted and len(vals) == len(members):
                w = [m.area_sf for m, _ in vals]
                val = sum(t.value * x for (_, t), x in zip(vals, w)) / sum(w)  # type: ignore[operator]
            else:
                val = sum(t.value for _, t in vals) / len(vals)  # type: ignore[misc]
            first = vals[0][1]
            out_terms.append(MlaTerm(profile_id=pid, name=name, value=val, unit=first.unit, page=first.page,
                                     quote=f"average of {len(vals)} profiles"))
    return MlaProposalV2(found=p.found, note=p.note, profiles=tuple(profiles), terms=tuple(out_terms),
                         ai_run_id=p.ai_run_id)


MODELLED_TERMS = frozenset({
    "market_rent", "market_rent_renewal", "renewal_probability", "term_new_months", "term_renewal_months",
    "downtime_months", "free_rent_new_months", "free_rent_renewal_months", "ti_new", "ti_renewal", "lc_new", "lc_renewal",
    "absorption_months", "months_to_lease_start", "rent_escalation",
})
"""Terms the engine reads from a profile (``overlay_profile``).  Every other printed term is recorded and shown, and
named by V-IN-57."""


def build_leasing_profiles(p: MlaProposalV2, base: Mapping[str, UnitTypeAssumptions], *, source_file: str | None,
                           rent_psf_by_profile: Mapping[str, float] | None = None, rent_growth: float = 1.0,
                           ti_growth: float = 1.0,
                           rent_growth_by_profile: Mapping[str, float] | None = None,
                           skipped: list[str] | None = None) -> dict[str, UnitTypeAssumptions]:
    """Each leased profile as a leasing parameter set: the base unit type's library row (``base[space type]``) with the
    profile's terms laid over it (``overlay_profile``).  A profile whose space type has no library row is left out
    (its suites keep the library).  ``rent_psf_by_profile`` = the profile's market rent (only when the rent toggle is
    on); ``None`` leaves the library rent.  $/SF leasing commissions are converted to a rate over the term rent here.

    A stepped commission that cannot be used (a $/SF step with no rent or term, or no step inside the term) is left out:
    that field keeps the library, and a line naming it is appended to ``skipped`` (V-IN-57, the caller's warning).
    """
    terms = _term_map(p)
    stepped: dict[str, list[MlaTerm]] = {}
    for t in p.terms:
        if t.from_year is not None and t.name in ("lc_new", "lc_renewal"):
            stepped.setdefault(t.profile_id, []).append(t)
    out: dict[str, UnitTypeAssumptions] = {}
    for prof in p.profiles:
        if not _leased(prof) or prof.space_type not in base:
            continue
        tm = terms.get(prof.profile_id, {})
        rent = (rent_psf_by_profile or {}).get(prof.profile_id)
        term_new = _months(tm["term_new_months"]) if "term_new_months" in tm else None
        term_years = (term_new / 12.0) if term_new else None
        esc = tm["rent_escalation"].value if "rent_escalation" in tm and tm["rent_escalation"].value is not None else 0.0
        lc_rates: dict[str, float] = {}
        for field in ("lc_new", "lc_renewal"):
            rows = [t for t in stepped.get(prof.profile_id, []) if t.name == field]
            if rows and term_years:
                steps: list[tuple[float, int, int]] = []
                for t in rows:
                    if t.value is None:
                        continue
                    if t.unit.startswith("usd_psf"):  # a $/SF step is converted to a rate, as a whole-term one is
                        if not rent or rent <= 0:
                            if skipped is not None:
                                skipped.append(f"{prof.profile_id} {field} (lease years {t.from_year}-{t.to_year}, "
                                               f"{t.unit}): no market rent to convert the $/SF step; the library applies")
                            continue
                        rate = lc_rate_from_psf(t.value, rent, term_years)
                    else:
                        rate = t.value
                    steps.append((rate, t.from_year or 1, t.to_year or int(term_years)))
                if steps:
                    try:
                        lc_rates[field] = stepped_lc_rate(steps, term_years, esc)
                    except ValueError as e:  # no stepped year inside the term: the field keeps the library
                        if skipped is not None:
                            skipped.append(f"{prof.profile_id} {field} ({e}); the library applies")
                    continue
            t = tm.get(field)
            if t is not None and t.value is not None and t.unit.startswith("usd_psf") and rent and term_years:
                lc_rates[field] = lc_rate_from_psf(t.value, rent, term_years)
        out[prof.profile_id] = overlay_profile(
            base[prof.space_type], tm, source_file=source_file,
            rent_psf_year=rent, rent_growth=(rent_growth_by_profile or {}).get(prof.profile_id, rent_growth),
            ti_growth=ti_growth, stepped_lc=lc_rates or None)
    return out
