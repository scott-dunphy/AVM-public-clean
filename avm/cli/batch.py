"""Batch orchestration (PLAN A.3, WP9): ``batches/{label}`` in, ``batches/{label}/output`` out.

Per loan (isolated; an exception or a failed rule never stops the batch):

a. locate files (``manifest.paths`` globs, else the C.1 layout);
b. standardize each tabular file (approved mapping, else header aliases, else
   status ``NEEDS_MAPPING``); no provider is ever called;
c. property.yaml, reviewed appraisal extract, overrides;
d. assumptions from the **store** library at one pinned revision, NCREIF
   series, ``build_engine_input`` + input rules (any loan-level fail:
   ``FAILED_INPUT``);
e. ``engine.run.value_loan`` and the engine rules;
f. bridge JSON and workbook, a ``valuations.csv`` row and the loan's flags.

Then ``valuations.csv``, ``validation.csv``, ``errors.log`` and
``run_manifest.json`` are written into ``output.tmp/`` and swapped onto
``output/`` in one rename (``reporting.atomic.swap_dir``), and the run is
registered in the store with every output file's key and sha256.  A failed
registration puts the previous ``output/`` back.  A partial run (``--loans``)
keeps the other loans' files and rows from ``output/`` unchanged, and is refused
whenever that would not be safe; see ``run_batch``.
One run per batch label at a time (``batch_lock``).

Library source: ``AssumptionRepo.pinned(revision)`` (default the latest
revision when the batch starts). ``assumptions.csv`` only seeds an empty
store. The revision and the sha256 of its C.8 export are written to
``run_manifest.json`` under ``reference_vintages`` (``assumptions_revision``,
``assumptions_sha256``; CONTRACT_CHANGES P1).

The batch's own work runs under ``avm.ai.guard.no_model_calls_on_this_thread()`` (2026-11-25 review: a process-wide
guard would also stop MetIQ calls of other threads, e.g. the web app's); worker processes get ``AVM_NO_MODEL_CALLS=1``.
"""

from __future__ import annotations

import contextlib
import csv
import functools
import glob
import hashlib
import io
import json
import os
import shutil
import tempfile
import traceback
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml

from avm import __version__ as CODE_VERSION
from avm.contracts.checks import is_loan_id
from avm.contracts.loan import DebtResult
from avm.contracts import (
    VALIDATION_CSV_COLUMNS,
    Config,
    DocType,
    EngineInput,
    EngineResult,
    ErrorLogRecord,
    FieldCatalog,
    LoanRow,
    LoanStatus,
    Manifest,
    OsarExtract,
    ReviewGate,
    ReviewStatus,
    ReviewSignoff,
    RunManifest,
    RunManifestLoan,
    SeriousFlag,
    Severity,
    ValidationFlag,
    ValuationRow,
    quarter_of,
)
from avm.ai.guard import no_model_calls_on_this_thread
from avm.cli import benchmark_stage, loan_stage
from avm.engine.run import value_loan
from avm.engine.types import registry as type_registry
from avm.ingest import AssemblyError, NeedsMapping, StandardizedTable, build_engine_input, standardize
from avm.ingest.appraisal import ExtractLoad, find_appraisal_pdf, load_extract
from avm.ingest.readers import file_sha256, load_manifest_yaml, load_property_yaml, loans_csv_rows
from avm.contracts.inputs import BasisFlag
from avm.ingest.assemble import property_facts
from avm.ingest.rent_roll import quantity_basis, starts_later
from avm.ingest.overrides import load_overrides
from avm.ingest.mla import load_mla
from avm.reference import config as ref_config
from avm.reference import value_benchmark as vb
from avm.reference.geo import Geo
from avm.contracts import Assumptions, MarketRentBasis, Provenance, RentBasis, SourceType, Sourced, add_months
from avm.contracts.base import sha256_hex
from avm.contracts.enums import FAILED_STATUSES
from avm.contracts.files import MAX_BATCH_LABEL_CHARS, is_batch_label, tenant_key
from avm.contracts.flags import loan_status
from avm.reference.library import AssumptionLibrary, AssumptionResolutionError, resolve_with_flags

MARKET_OVER_CONTRACT = 1.05
"""No library market rent for a leased unit type: market rent = contract (in-place) rent x this (2026-11-20, test
assumption from the user). Flagged V-IN-36, which takes 0.20 off the DCF confidence."""


RENT_SCHEDULE_DIR = "rent_schedule"


def load_rent_schedule(batch_dir: Path, loan_id: str):
    """``{batch}/rent_schedule/{loan_id}.json`` (``RentSchedule``: MetIQ's schedule read or the loan package's), or
    ``None`` when there is none or it does not parse (a bad file never blocks the valuation; the schedule is then not
    used)."""
    from avm.contracts import RentSchedule

    path = batch_dir / RENT_SCHEDULE_DIR / f"{loan_id}.json"
    try:
        return RentSchedule.model_validate_json(path.read_text())
    except (OSError, ValueError):
        return None


HOTEL_DIR = "hotel"


def load_hotel(batch_dir: Path, loan_id: str):
    """``{batch}/hotel/{loan_id}.json`` (``HotelInputs``: a hotel's keys, room-night occupancy, ADR and room revenue, as
    the loan package gave them), or ``None`` when there is none (V-IN-60: the loan is not valued).  A file that is on
    file but does not read raises with its real defect (code review 2026-11-28), so the loan's error names it rather
    than asking for a package that was already uploaded.  No other property type reads it."""
    from avm.contracts import HotelInputs

    path = batch_dir / HOTEL_DIR / f"{loan_id}.json"
    if not path.exists():
        return None
    try:
        return HotelInputs.model_validate_json(path.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"hotel section {HOTEL_DIR}/{loan_id}.json does not read: {e}") from e


def _appraisal_mla(path: Path, pdf: Path | None, extract_sha: str | None = None,
                   ftm_pdf: Path | None = None) -> tuple[dict, ...]:
    """The appraisal's market leasing assumptions as MetIQ read them (``origination/appraisal_mla.json``): its
    entries when the read is of this appraisal (same PDF sha256) and succeeded; ``()`` otherwise.  Without a PDF (a
    loan package: the figures were read outside the app) the read must be of the appraisal the extract is of."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return ()
    if not isinstance(doc, dict) or not doc.get("read") or not doc.get("found"):
        return ()
    if doc.get("source_kind") == "final_transaction_memo":  # the FTM backs up the appraisal (2026-11-27)
        from avm.ingest.mla import ftm_read_current

        if not ftm_read_current(doc, ftm_pdf, extract_sha):
            return ()
    elif pdf is not None and pdf.exists():
        if doc.get("appraisal_sha256") != file_sha256(pdf):
            return ()  # another appraisal's read (code review)
    elif not extract_sha or doc.get("appraisal_sha256") != extract_sha:
        return ()  # no appraisal, or the read is not of the extract's appraisal
    if "profiles" in doc:  # v2 (2026-11-26): the profiles are the read; ``entries`` is only a backward-compatible view
        from avm.ingest.mla import parse_stored, to_entries

        p = parse_stored(doc)
        return to_entries(p) if p is not None else ()
    return tuple(e for e in doc.get("entries") or () if isinstance(e, dict))


def _mla_from_memo(path: Path) -> bool:
    """Whether the loan's MLA file was taken from the final transaction memo (``source_kind``)."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("source_kind") == "final_transaction_memo"


def _ftm_memo_date(path: Path) -> date | None:
    """The final transaction memo's date (``source_date``) of an MLA file taken from the memo, else ``None``.  The
    caller uses it only when the file's read is the loan's (``_appraisal_mla`` gave entries) and there is no appraisal."""
    try:
        doc = json.loads(path.read_text())
        if isinstance(doc, dict) and doc.get("source_kind") == "final_transaction_memo" and doc.get("source_date"):
            return date.fromisoformat(str(doc["source_date"]))
    except (OSError, ValueError):
        pass
    return None


def leasing_terms_for(env: "BatchEnv", mla_doc, assumptions: Assumptions, rr_rows, ex_d0: date | None,
                      as_of: date, rent_on: bool, mode: str | None = None, *, loan_id: str = "",
                      property_type: str = "", cbsa: str | None = None, mla_sha: str | None = None,
                      rent_roll_sha: str | None = None, suite_status_out: dict[str, str] | None = None,
                      scoped_rents: bool = False, library_growth_only: bool = False):
    """The appraisal leasing profiles for one loan and the suite -> profile match (plan 2026-11-26; MLA v2).

    ``mla_doc``: the loan's ``MlaProposalV2`` (``avm.ingest.mla.load_mla``) or ``None``.  ``mode``: ``by_suite`` (each suite
    takes its matched profile, MetIQ's match file first) or ``average`` (one average profile per space type); default the
    config's.  Returns ``(profiles, info, suite_profiles, warnings)``: empty when the toggle is off or the loan has no
    MLA read, so nothing changes.  Unmatched suites take their space type's average (user rule); with no space-type
    profile they stay on the library.  Warnings (V-IN-55 unmatched, V-IN-56 inferred match, V-IN-57 terms recorded but
    not modelled) are ``(code, message)`` pairs; warn only.

    Matched-profile rents grow by the rent index when one is on file, else the library market rent growth; averages
    always grow by the library market rent growth (user rule, 2026-11-26).

    ``scoped_rents`` (2026-11-27, user: market rents are stated at any scope; the batch passes it for an appraisal's
    MLA and a memo's alike): with the leasing
    terms toggle off and the market rent toggle on (``rent_on``), the suites a profile of a narrower scope (suite, tenant,
    floor, size band, retail role) is tied to still take that profile's market rent, and nothing else of it.  Suites
    matched only by their space type, and unmatched suites, are left to the unit type's market rent (the space type's
    figure, else the whole-property figure, else the library).  ``library_growth_only``: the base date is the memo's
    (no appraisal), so every rent grows by the library market rent growth.

    A profile of a narrower scope whose ``space_type`` is not one of the property's unit types takes the unit type of
    the suites matched to it when they share one (a join on suite ids; no label is read).
    """
    from avm.contracts.inputs import LeasingProfileInfo
    from avm.contracts.periods import analysis_start_for
    from avm.contracts.prepare import MlaProposalV2
    from avm.ingest import mla as M
    from avm.reference import rent_index as ri
    from avm.reference.library import growth_factor

    terms_on = leasing_terms_on(env)
    rent_only = not terms_on and rent_on and scoped_rents
    if mla_doc is None or not (terms_on or rent_only):
        return {}, {}, {}, (), {}
    mode = mode or mla_mode_of(env)
    if rent_only and ex_d0 is None:  # no date of value and no memo date: nothing to grow the rents from
        return {}, {}, {}, (("V-IN-59", "market rents by suite, tenant, floor, size band or retail role not used: no "
                                        "date of value and no memo date; the unit type's market rent applies"),), {}
    if rent_only:  # the market rents only, by suite: no other term of a profile is read
        mode = "by_suite"
        mla_doc = mla_doc.model_copy(update={"terms": tuple(t for t in mla_doc.terms if t.name == "market_rent")})
    avg = M.collapse_to_average(mla_doc)
    rows = list(rr_rows)
    suites = [(r.suite_id, r.tenant_name, r.unit_type) for r in rows]
    warns: list[tuple[str, str]] = []
    status: dict[str, str] = {}
    if mode == "by_suite":
        file_rows, file_note = M.load_match_file(env.batch_dir / "standardized" / loan_id / "mla_match.json",
                                                 [sid for sid, _t, _u in suites], appraisal_sha256=mla_sha,
                                                 rent_roll_sha256=rent_roll_sha)
        if file_note is not None:
            warns.append(("V-IN-55", file_note))
        matches = {m.suite_id: m for m in (file_rows or [])}
        for m in M.match_suites(mla_doc, suites):
            matches.setdefault(m.suite_id, m)
        suite_profile = {sid: m.profile_id for sid, m in matches.items()
                         if m.profile_id and m.status != "none" and m.profile_id in {p.profile_id for p in mla_doc.profiles}}
        status = {sid: matches[sid].status for sid in suite_profile}
        suite_status = dict(status)  # each suite's own match status (the RentRoll "Match basis" column)
        matched_before = set(suite_profile)
        avg_types = {p.space_type for p in avg.profiles}
        if rent_only:  # a suite matched by its space type alone keeps the unit type's market rent
            suite_profile = {sid: pid for sid, pid in suite_profile.items() if status[sid] != "space_type"}
            status = {sid: status[sid] for sid in suite_profile}
            suite_status = dict(status)
            matched_before = set(suite_profile)
        for sid, _t, ut in suites:
            if not rent_only and sid not in suite_profile and ut in avg_types:
                suite_profile[sid] = f"avg:{ut}"
                status[sid] = "space_type_average"
                suite_status[sid] = "none"  # no profile matched: the space type's average
        # a narrower-scope profile with no usable space type: the unit type its matched suites share (2026-11-27)
        ut_by_suite = {sid: ut for sid, _t, ut in suites}
        typed: list = []
        for p in mla_doc.profiles:
            if p.scope not in ("property", "unit_type") and p.space_type not in assumptions.unit_types:
                uts = {ut_by_suite.get(sid) for sid, pid in suite_profile.items() if pid == p.profile_id}
                if len(uts) == 1 and next(iter(uts)) in assumptions.unit_types:
                    p = p.model_copy(update={"space_type": next(iter(uts))})
            typed.append(p)
        mla_doc = mla_doc.model_copy(update={"profiles": tuple(typed)})
        prop = MlaProposalV2(found=mla_doc.found, profiles=(*mla_doc.profiles, *avg.profiles),
                             terms=(*mla_doc.terms, *avg.terms), assignments=mla_doc.assignments)
    else:
        prop = avg
        leased = {p.space_type for p in prop.profiles}
        suite_profile = {sid: f"avg:{ut}" for sid, _t, ut in suites if ut in leased}
        status = {sid: "space_type_average" for sid in suite_profile}
        suite_status = {sid: "average" for sid in suite_profile}
        matched_before = set(suite_profile)  # average mode: every suite takes its average, no suite-level match
    unmatched = [sid for sid, _t, _u in suites if sid not in matched_before] if mode == "by_suite" and not rent_only \
        else []
    avg_types = {p.space_type for p in avg.profiles}
    no_avg = [sid for sid, _t, u in suites if sid in unmatched and u not in avg_types]
    if unmatched:
        warns.append(("V-IN-55", f"suites not matched to an appraisal profile: {', '.join(unmatched)}; the appraisal "
                                 f"average for their space type used"
                                 + (f" (no average for {', '.join(no_avg)}: library)" if no_avg else "")))
    inferred = sorted(sid for sid, st in status.items() if st == "inferred")
    if inferred:
        warns.append(("V-IN-56", f"suites matched to an appraisal profile by inference: {', '.join(inferred)}"))

    a0 = analysis_start_for(as_of)
    rent: dict[str, float] = {}
    g_lib = t_g = 1.0
    if ex_d0 is not None and ex_d0 <= a0:
        g_lib = growth_factor(assumptions.market_rent_growth, ex_d0, a0)
        t_g = growth_factor(assumptions.leasing_cost_growth, ex_d0, a0)
    rent_g: dict[str, float] = {}
    bases: dict[str, MarketRentBasis] = {}
    if rent_on:
        for prof in prop.profiles:
            tm = {t.name: t for t in prop.terms if t.profile_id == prof.profile_id and t.from_year is None}
            r = M._rent_psf_year(tm.get("market_rent"))
            if r is not None:
                rent[prof.profile_id] = r
                rent_g[prof.profile_id] = g_lib
                series, cut, vintage, gi_used = "library market_rent_growth", "library market rent growth", None, None
                if not prof.profile_id.startswith("avg:") and env.rent_index is not None and ex_d0 is not None \
                        and ex_d0 <= a0 and not library_growth_only:  # a matched profile's rent: the rent index when on file (user rule)
                    gi = ri.growth_factor(env.rent_index, property_type, cbsa, ex_d0, a0,
                                          max_extension_quarters=env.cfg.market_rent.max_extension_quarters,
                                          factor_band=tuple(env.cfg.market_rent.factor_band))
                    if gi.factor is not None:
                        rent_g[prof.profile_id] = gi.factor
                        series, cut, gi_used = gi.source or ri.UPLOAD_SOURCE, gi.cut or "", gi
                        vintage = env.rent_index.meta.vintage
                if ex_d0 is not None:  # the basis of the profile's market rent (workbook ``mrb.lp.{id}.*``)
                    bases[f"lp:{prof.profile_id}"] = MarketRentBasis(
                        base_value=r, base_unit="usd_psf_year", base_date=ex_d0, growth_to=a0,
                        growth_factor=round(rent_g[prof.profile_id], 6), series_source=series, cut=cut,
                        last_quarter=gi_used.last_quarter if gi_used is not None else None,
                        extension_months=round(gi_used.extension_months, 2) if gi_used is not None else 0.0,
                        extension_rate=gi_used.extension_rate if gi_used is not None else None,
                        locator=f"page {prof.page}" if prof.page else None, raw_text=prof.quote or None,
                        mla_label=prof.label, property_type=property_type,
                        rent_index_vintage=vintage,
                        unadjusted_reason=("date of value after the analysis start; not grown"
                                           if ex_d0 > a0 else None))
    if rent_only:  # a profile with no usable market rent gives nothing: the unit type's market rent stays
        suite_profile = {sid: pid for sid, pid in suite_profile.items() if pid in rent}
    elif rent_on:
        # a matched suite whose profile has no usable market rent (a text rent left out, or none printed) takes its
        # space type's appraisal average, not the library row (2026-11-27, user: the average is the first fallback)
        ut_of = {sid: ut for sid, _t, ut in suites}
        no_rent: list[str] = []
        for sid, pid in list(suite_profile.items()):
            if pid.startswith("avg:") or pid in rent:
                continue
            avg_pid = f"avg:{ut_of.get(sid)}"
            if avg_pid in rent:
                suite_profile[sid] = avg_pid
                status[sid] = "space_type_average"
                no_rent.append(sid)
        if no_rent:
            warns.append(("V-IN-59", f"suites whose matched appraisal profile has no usable market rent: {', '.join(no_rent)}; "
                                     "the appraisal average for their space type used"))
    lc_skipped: list[str] = []
    profiles = M.build_leasing_profiles(prop, assumptions.unit_types, source_file=None, rent_psf_by_profile=rent,
                                        rent_growth=g_lib, ti_growth=t_g, rent_growth_by_profile=rent_g,
                                        skipped=lc_skipped)
    used = {pid for pid in suite_profile.values() if pid in profiles}
    info = {}
    for prof in prop.profiles:
        if prof.profile_id not in profiles or prof.profile_id not in used:
            continue
        ms = sorted({status[k] for k, v in suite_profile.items() if v == prof.profile_id})
        info[prof.profile_id] = LeasingProfileInfo(
            label=prof.label, base_unit_type=prof.space_type, scope=prof.scope, space_type=prof.space_type,
            basis=prof.basis, matched_suites=tuple(sorted(k for k, v in suite_profile.items() if v == prof.profile_id)),
            match_status=",".join(ms), page=prof.page,
            source="space_type_average" if prof.profile_id.startswith("avg:") else "profile")
    profiles = {k: v for k, v in profiles.items() if k in used}
    info = {k: v for k, v in info.items() if k in used}
    suite_profile = {k: v for k, v in suite_profile.items() if v in profiles}
    if suite_status_out is not None:  # filled in place: the return shape is unchanged
        suite_status_out.update({k: suite_status[k] for k in suite_profile if k in suite_status})
    # V-IN-57: terms printed but not modelled, and at-expiry outcomes the engine does not model (profiles used only)
    recorded = sorted({t.name for t in prop.terms if t.profile_id in profiles and t.name not in M.MODELLED_TERMS})
    expiry = sorted({a.at_expiry for a in mla_doc.assignments if a.at_expiry in ("option", "reabsorb", "none")})
    lc_skipped = [s for s in lc_skipped if s.split(" ", 1)[0] in profiles]
    if (recorded or expiry or lc_skipped) and not rent_only:
        msg = "appraisal terms recorded, not modelled: " + (", ".join(recorded) or "none")
        if expiry:
            msg += f"; at-expiry outcomes not modelled: {', '.join(expiry)}"
        if lc_skipped:
            msg += f"; stepped commissions not used: {'; '.join(lc_skipped)}"
        warns.append(("V-IN-57", msg))
    return profiles, info, suite_profile, tuple(warns), {k: v for k, v in bases.items()
                                                       if k[3:] in profiles}


def leasing_terms_on(env: "BatchEnv") -> bool:
    """The appraisal leasing terms toggle of this batch or run: the manifest's value, else the Config default (2026-11-26).
    Not a ``_vintages`` key: flipping it reruns only the loans whose inputs change."""
    manifest = getattr(env, "manifest", None)
    v = getattr(manifest, "leasing_terms_from_appraisal", None)
    return env.cfg.mla.leasing_terms_from_appraisal if v is None else bool(v)


def mla_mode_of(env: "BatchEnv") -> str:
    """The appraisal leasing mode of this batch or run: the manifest's, else the Config default (2026-11-26)."""
    manifest = getattr(env, "manifest", None)
    v = getattr(manifest, "mla_mode", None)
    return env.cfg.mla.mla_mode if v is None else v


def _rent_roll_sha(files: dict) -> str | None:
    """sha256 of the rent roll file the batch is valuing (the match file must name it), ``None`` when there is none."""
    p = files.get("rent_roll")
    return file_sha256(p) if p is not None and Path(p).exists() else None


def ncreif_subtype(py) -> str | None:
    """The property's NCREIF NPI subtype from its library subtype (``NCREIF_SUBTYPE``), ``None`` when it has none."""
    from avm.contracts import NCREIF_SUBTYPE, PropertyType

    if not getattr(py, "subtype", None):
        return None
    return NCREIF_SUBTYPE.get((PropertyType(py.property_type), py.subtype))


APPRAISAL_MARKET_RENT_MAX_YEARS = 3
"""An appraisal market rent older than this at as-of is not grown forward (2026-11-23, user): in-place evidence wins."""


def market_rent_indexed_on(env: "BatchEnv") -> bool:
    """The indexed appraisal market rent toggle for this batch: the manifest's value, else the Config default (plan 3.7).
    Not in the engine's Settings and not a ``_vintages`` key, so flipping it reruns only the loans it changes."""
    v = env.manifest.market_rent_from_appraisal
    return env.cfg.market_rent.from_appraisal if v is None else bool(v)


def resolve_benchmark(env: "BatchEnv") -> "BatchEnv":
    """``env`` with the batch's NCREIF value vintage resolved once (docs/VALUE_BENCHMARK_PLAN 4.1, review 2026-11-25).
    Nothing is read when the benchmark is switched off; a file that cannot be used is kept as ``benchmark_note``."""
    v, note = benchmark_stage.resolve_vintage(env.root, enabled=env.cfg.value_benchmark.enabled)
    return replace(env, benchmark=v, benchmark_note=note)


def resolve_rent_index(env: "BatchEnv") -> "BatchEnv":
    """``env`` with the batch's rent growth index resolved (once per batch, 2026-11-25 review): the pinned vintage, or the
    latest when none is pinned.  Only when the toggle is on; a pinned label that is not on file, or a file that cannot be
    read, is kept as ``rent_index_error`` and named on each loan's unit types (V-IN-51)."""
    if not market_rent_indexed_on(env):
        return env
    from avm.reference import rent_index as ri

    try:
        return replace(env, rent_index=ri.load_vintage(env.root, env.manifest.rent_index_vintage))
    except ri.RentIndexError as e:
        return replace(env, rent_index_error=str(e))


def _extract_reviewed(extract) -> Any:
    """The appraisal extract when it is reviewed and is of the PDF on file: the test ``assemble.py`` applies (V-APP-01),
    used for the indexed and the gap-fill appraisal market rent alike (2026-11-25 review).  ``None`` otherwise."""
    ex = getattr(extract, "extract", None)
    if ex is None or ex.status is not ReviewStatus.REVIEWED:
        return None
    pdf_sha = getattr(extract, "pdf_sha256", None)
    if pdf_sha is not None and pdf_sha.lower() != ex.appraisal_sha256.lower():
        return None  # an extract of another appraisal (the PDF was replaced)
    return ex


def indexed_market_rents_for(env: "BatchEnv", extract, appraisal_mla, assumptions: Assumptions, units, py,
                             cbsa: str | None, as_of: date, unit_kernel: bool, quantity_basis: str,
                             origin_dir: Path | None = None, memo_date: date | None = None):
    """The indexed appraisal market rent for one loan (plan P3-P4).  Reads only what is on disk: no model call, no
    network.  Every reason a figure is not used is a V-IN-51 warning and the caller falls back (plan 3.1, 3.9).

    The rent index vintage is the batch's (``env.rent_index``, resolved once by ``resolve_rent_index``).  Unit types are
    matched to the MLA read and the extract on one key: the exact unit type for a leased type, the normalised label for
    a unit kernel (2026-11-25 review).  ``origin_dir`` (the loan's ``origination`` folder) names the documents the
    warnings point at.  ``memo_date``: the final transaction memo's date, the base date of an appraisal average when
    the loan has no appraisal extract (2026-11-27, user); with neither date the average is not used.
    """
    from avm.contracts.periods import analysis_start_for
    from avm.ingest.collateral import _unit_type_key
    from avm.reference.library import growth_factor
    from avm.ingest.market_rent import (FLAG_NOT_USED, PROPERTY_AVERAGE_KEY, extract_market_rents, indexed_market_rents,
                                        mla_market_rents)
    from avm.reference import rent_index as ri

    ex = extract.extract if extract is not None else None
    mla_rents, mla_warns = mla_market_rents(appraisal_mla, unit_kernel=unit_kernel, quantity_basis=quantity_basis)
    ext_rents = (extract_market_rents(ex.market_rent, unit_kernel=unit_kernel, quantity_basis=quantity_basis)
                 if ex is not None else {})

    def key_of(u: str) -> str:
        return _unit_type_key(u) if unit_kernel else u

    by_unit = {u: mla_rents.get(key_of(u)) or ext_rents.get(key_of(u)) for u in units}
    if not unit_kernel and mla_rents.get(PROPERTY_AVERAGE_KEY) is not None:  # no space-type figure: property average
        for u in units:
            if by_unit.get(u) is None and mla_rents.get(PROPERTY_AVERAGE_KEY) is not None:
                by_unit[u] = mla_rents[PROPERTY_AVERAGE_KEY]
    no_own = [u for u in units if mla_rents.get(key_of(u)) is None and ext_rents.get(key_of(u)) is None]
    by_unit = {u: r for u, r in by_unit.items() if r is not None}
    unit_of_key = {key_of(u): u for u in units}
    mla_src = env.rel(origin_dir / "appraisal_mla.json") if origin_dir is not None else None
    ex_src = env.rel(origin_dir / "appraisal_extract.json") if origin_dir is not None else None
    vintage = env.rent_index
    index_src = (env.rel(ri.vintage_dir(env.root) / f"{vintage.meta.vintage}.csv")
                 if vintage is not None and origin_dir is not None else None)
    flags: list = []
    reported: set[str] = set()
    for key, msg in mla_warns:  # the MLA read's own reason for a unit type's figure (V-IN-51)
        if key == PROPERTY_AVERAGE_KEY:  # the whole-property figure: named on each unit type it would have covered
            for u in no_own:
                flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: {msg}", mla_src))
                if u not in by_unit:
                    reported.add(u)
        elif key in unit_of_key:
            reported.add(unit_of_key[key])
            flags.append(BasisFlag(FLAG_NOT_USED, unit_of_key[key], msg, mla_src))
    ex_d0 = ex.effective_date.value if ex is not None and ex.effective_date is not None else None
    memo_base = ex is None and memo_date is not None
    if memo_base:
        ex_d0 = memo_date
    res = indexed_market_rents(
        units=list(units), rents_by_unit=by_unit, mla_file_present=bool(appraisal_mla),
        extract_reviewed=_extract_reviewed(extract) is not None, has_extract=ex is not None,
        d0=ex_d0, as_of=as_of, analysis_start=analysis_start_for(as_of), property_type=py.property_type.value,
        cbsa_code=cbsa, vintage=vintage,
        library_growth=(lambda d0, end: growth_factor(assumptions.market_rent_growth, d0, end)),
        extension_rate=assumptions.market_rent_growth.rate(1) if assumptions.market_rent_growth is not None else None,
        settings=env.cfg.market_rent, unit_kernel=unit_kernel, vintage_error=env.rent_index_error,
        reported_units=reported, extract_source=ex_src, mla_source=mla_src, index_source=index_src,
        memo_base=memo_base)
    return replace(res, flags=tuple(flags) + res.flags)


def with_indexed_market_rents(a: Assumptions, res, source_file: str | None, *, from_memo: bool = False) -> Assumptions:
    """The leased unit types' market rent replaced by the indexed appraisal figure, with its basis (plan 3.6-3.7).
    The library row must exist for the type (as the legacy gap fill requires); otherwise the type is left alone."""
    from avm.contracts import Sourced
    from avm.contracts.enums import MarketRentSource

    uts = dict(a.unit_types)
    basis = dict(a.market_rent_basis)
    for u, (value, unit, b) in res.values.items():
        uta = uts.get(u)
        if uta is None:
            continue
        src_word = "final transaction memo" if from_memo else "appraisal"  # the UI reads derived_from (rent_source.py)
        prov = Provenance(source_type=SourceType.DERIVED, source_file=source_file, locator=b.locator,
                          raw_text=b.raw_text, resolution_level=MarketRentSource.APPRAISAL_INDEXED.value,
                          derived_from=(("final_transaction_memo.market_rent" if from_memo else "appraisal.market_rent"),
                                        "rent_index"),
                          note=f"{src_word} market rent {b.base_value:,.2f} {b.base_unit} ({b.base_date.isoformat()}) x "
                               f"{b.growth_factor:.6f} to {b.growth_to.isoformat()}; {b.cut}")
        uts[u] = uta.model_copy(update={"market_rent": Sourced[float](value=value, unit=unit, prov=prov)})
        basis[u] = b
    if not res.values:
        return a
    return a.model_copy(update={"unit_types": uts, "market_rent_basis": basis})


def market_rent_from_appraisal(a: Assumptions, extract, as_of: date, quantity_basis: str = "sf") -> Assumptions:
    """Fill each unit type's missing market rent with the appraisal's market rent for that unit type, grown by
    ``market_rent_growth`` from the appraisal's effective date to as-of (C.8 precedence: library, then the grown
    appraisal value, then in-place rents; V-IN-35).  Skipped when the appraisal is older than
    ``APPRAISAL_MARKET_RENT_MAX_YEARS`` or its unit does not match the property's quantity (per SF / per kW)."""
    from avm.contracts import MarketRentSource
    from avm.reference.library import _annualize, growth_factor

    if extract is None or not getattr(extract, "market_rent", None) or extract.effective_date is None:
        return a
    d0 = extract.effective_date.value
    if add_months(d0, 12 * APPRAISAL_MARKET_RENT_MAX_YEARS) < as_of:
        return a
    want = {"kw": ("usd_kw_year",)}.get(quantity_basis, ("usd_psf_year",))
    by_type = {e.unit_type: e for e in extract.market_rent}
    uts = dict(a.unit_types)
    changed = False
    for u, uta in uts.items():
        e = by_type.get(u)
        if uta.market_rent is not None or e is None:
            continue
        base = _annualize(e.rent)
        if base.unit not in want or base.value <= 0:
            continue
        g = growth_factor(a.market_rent_growth, d0, as_of)
        prov = Provenance(source_type=SourceType.DERIVED, source_file=e.rent.prov.source_file,
                          locator=e.rent.prov.locator, raw_text=e.rent.prov.raw_text,
                          resolution_level=MarketRentSource.APPRAISAL_GROWN.value,
                          derived_from=("appraisal.market_rent", "assumptions.market_rent_growth"),
                          note=f"appraisal market rent ${base.value:,.2f} ({d0.isoformat()}) grown x{g:.4f} to {as_of.isoformat()}")
        uts[u] = uta.model_copy(update={"market_rent": Sourced[float](value=round(base.value * g, 4), unit=base.unit,
                                                                       prov=prov)})
        changed = True
    return a.model_copy(update={"unit_types": uts}) if changed else a


def market_rent_from_contract(a: Assumptions, rows, rr_file: str | None, quantity_basis: str = "sf",
                              as_of: date | None = None) -> Assumptions:
    """Fill each leased unit type's missing market rent with its weighted contract rent x 1.05: $/SF/yr weighted by
    area, or for a data center priced per kW (``quantity_basis`` "kw") $/kW/yr weighted by ``capacity_kw``.

    Uses that unit type's leased suites, else every leased suite on the rent roll. Unit kernels are untouched.
    """
    kw = quantity_basis == "kw"
    per_year = {RentBasis.PSF_YEAR: 1.0, RentBasis.PSF_MONTH: 12.0}
    total_per_year = {RentBasis.TOTAL_YEAR: 1.0, RentBasis.TOTAL_MONTH: 12.0}  # whole-suite rent: / quantity

    def tenant(r) -> str:
        return tenant_key(r.tenant_name)  # "" for an unnamed suite: never pooled

    def occupied(r) -> bool:
        return " ".join((r.tenant_name or "").split()).casefold() not in ("", "vacant")

    # a tenant whose rent for several suites or floors is on one suite (the others at zero; 2026-11-23, user): its
    # zero-rent suites count at no rent, so the weighted rent is the tenant's rent over all its space.  Only suites
    # of a unit type the tenant pays rent on (code review: rent on retail must not drag the office type to 0)
    paid_types: dict[str, set] = {}
    for r in rows:
        if occupied(r) and r.rent_psf and tenant(r) and not (as_of is not None and starts_later(r, as_of)):
            paid_types.setdefault(tenant(r), set()).add(r.unit_type)

    def later(r) -> bool:  # a lease not started at as-of (2026-11-23): vacant today, so never pooled at no rent
        return as_of is not None and starts_later(r, as_of)

    def leased_suite(r) -> bool:
        if later(r):
            return bool(r.rent_psf)  # its signed rent is market evidence; without one it is left out
        return occupied(r) and (bool(r.rent_psf) or r.unit_type in paid_types.get(tenant(r), ()))

    if kw:  # every suite's annual rent / its kW
        leased = [(r.unit_type, (r.normalized_annual_rent() if r.rent_psf else 0.0) / r.capacity_kw, r.capacity_kw)
                  for r in rows if leased_suite(r) and (r.capacity_kw or 0) > 0]
    else:
        def psf_year(r) -> float:
            if not r.rent_psf:
                return 0.0
            if r.rent_basis in per_year:
                return r.rent_psf * per_year[r.rent_basis]
            return r.rent_psf * total_per_year[r.rent_basis] / r.area_sf

        leased = [(r.unit_type, psf_year(r), r.area_sf) for r in rows
                  if (r.rent_basis in per_year or r.rent_basis in total_per_year) and leased_suite(r)]
    per, unit, field = ("kW", "usd_kw_year", "rent_roll.capacity_kw") if kw else ("SF", "usd_psf_year", "rent_roll.rent_psf")

    def avg(xs):
        q = sum(x[2] for x in xs)
        return sum(x[1] * x[2] for x in xs) / q if q > 0 else None

    uts = dict(a.unit_types)
    changed = False
    for u, uta in uts.items():
        if uta.market_rent is not None:
            continue
        own = [x for x in leased if x[0] == u]
        rent = avg(own) if own else avg(leased)
        if rent is None:
            continue
        basis = f"{u} suites" if own else "all leased suites"
        prov = Provenance(source_type=SourceType.DERIVED, source_file=rr_file, resolution_level="in_place",
                          derived_from=(field,),
                          note=f"no library market rent: weighted contract rent of {basis} "
                               f"${rent:,.2f}/{per}/yr x {MARKET_OVER_CONTRACT}")
        uts[u] = uta.model_copy(update={"market_rent": Sourced[float](value=round(rent * MARKET_OVER_CONTRACT, 4),
                                                                       unit=unit, prov=prov)})
        changed = True
    return a.model_copy(update={"unit_types": uts}) if changed else a
from avm.reference.ncreif import SERIES_RELPATH, NcreifStore, resolve_series
from avm.reporting import json_out, portfolio_csv, workbook
from avm.reporting.atomic import discard_dir, recover_dir, restore_dir, swap_dir, write_text
from avm.store.assumptions import AssumptionRepo, PinnedLibrary, load_catalog
from avm.store.db import Database
from avm.store.doc_index import RunFile, run_file
from avm.store.documents import LocalFolder
from avm.store.registry import RegistryRepo, RunFiles, run_key
from avm.validation import has_fail, run_engine
from avm.validation.review_gate import review_status, serious_flags, signoff_applies

TABULAR_EXT = (".csv", ".xlsx", ".xlsm")
SEED_EDITOR = "avm run-batch (seed from assumptions.csv)"


class BatchError(RuntimeError):
    """A batch-level failure (exit code 2): the batch could not run or its outputs could not be written."""


try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

LOCK_NAME = ".run.lock"


def check_label(label: str) -> str:
    """A batch label is a folder name under ``batches/`` (S11); the one rule is ``contracts.files.is_batch_label``."""
    if not is_batch_label(label):
        raise BatchError(f"batch label {label!r} is not allowed: use 1-{MAX_BATCH_LABEL_CHARS} letters, digits, '_' or "
                         "'-', starting with a letter or digit (no dots, no path separators)")
    return label


def _escapes(pattern: str) -> bool:
    """True for a manifest glob that is absolute or has a ``..`` part (it could leave the batch folder)."""
    parts = pattern.replace("\\", "/").split("/")
    return pattern.startswith(("/", "\\")) or ":" in pattern[:3] or ".." in parts or not pattern.strip()


# ---------------------------------------------------------------- setup


@dataclass(frozen=True)
class BatchSource:
    """A batch's settings and property list given by the app (a folder batch) instead of ``manifest.yaml`` and
    ``loans.csv`` (2026-11-22, user: "i dont want a manifest ... suppress loans.csv").  ``vintages`` are extra
    entries recorded in ``run_manifest.json`` (``source_folder``)."""

    manifest: Manifest
    loans: tuple[LoanRow, ...]
    vintages: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BatchEnv:
    """Everything a loan needs; picklable so worker processes can rebuild their resources."""

    root: Path
    label: str
    manifest: Manifest
    cfg: Config
    catalog: FieldCatalog
    library: PinnedLibrary
    run_at: datetime
    as_of: date | None = None
    """Per-run valuation date (UI / ``--as-of``); overrides loans.csv and the manifest for every loan."""
    source: BatchSource | None = None
    """Settings and properties from the app (folder batch); ``None``: ``manifest.yaml`` and ``loans.csv``."""
    rent_index: Any = None
    """The rent growth index vintage this batch uses, resolved once in ``_prepare`` (toggle on; 2026-11-25 review): every
    loan and every worker process reads this one, and the run manifest records it.  ``None``: none on file."""
    rent_index_error: str | None = None
    """Why the pinned vintage could not be read (not on file, unreadable, changed on disk); named per loan, never raised."""
    benchmark: Any = None
    """The NCREIF value vintage this batch reads, resolved once in ``_prepare`` (``resolve_benchmark``); None when the
    benchmark is off or none is on file. Every loan and worker process reads this one."""
    benchmark_note: str | None = None
    """Why the value vintage could not be used (named per loan as V-EN-22); never raised."""

    @property
    def run_as_of(self) -> date:
        """The batch as_of this run uses: the per-run date, else the manifest's."""
        return self.as_of or self.manifest.as_of

    def with_as_of(self, rows: Sequence[LoanRow]) -> list[LoanRow]:
        """``rows`` with the per-run as_of applied (unchanged without one)."""
        if self.as_of is None:
            return list(rows)
        return [r.model_copy(update={"as_of": self.as_of}) for r in rows]

    @property
    def batch_dir(self) -> Path:
        return self.root / "batches" / self.label

    def rel(self, p: Path) -> str:
        """Document key of ``p`` (POSIX path relative to the data root)."""
        try:
            return p.resolve().relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return p.as_posix()


@dataclass
class Resources:
    """Loaded once per process: assumption library, NCREIF store, geography."""

    library: AssumptionLibrary
    ncreif: NcreifStore | None
    geo: Geo | None
    benchmark: "vb.Vintage | None" = None
    """NCREIF value vintage (read only, never fetched); None when none is on file (docs/VALUE_BENCHMARK_PLAN.md 4.1)."""
    benchmark_note: str | None = None

    @classmethod
    def build(cls, env: BatchEnv) -> "Resources":
        lib = AssumptionLibrary(env.library.rows, env.catalog)
        ref = env.root / "reference"
        ncreif_path = ref / SERIES_RELPATH
        ncreif = NcreifStore.load(ncreif_path) if ncreif_path.exists() else None
        geo_dir = ref / "geo"
        geo = Geo.load(geo_dir) if (geo_dir / "zip_cbsa.csv").exists() else None
        return cls(lib, ncreif, geo, env.benchmark, env.benchmark_note)


def load_config(root: Path) -> Config:
    p = ref_config.default_path(root)
    return ref_config.load(p) if p.exists() else Config()


def load_manifest(root: Path, label: str) -> Manifest:
    p = root / "batches" / label / "manifest.yaml"
    if not p.exists():
        raise BatchError(f"{p} not found")
    try:
        man = load_manifest_yaml(p)
    except (yaml.YAMLError, ValueError) as e:
        raise BatchError(f"{p}: {e}") from e
    for key, pattern in man.paths.items():
        if _escapes(pattern):
            raise BatchError(f"{p}: paths.{key} must be a relative pattern inside the batch folder, not {pattern!r}")
    return man


def load_loans(root: Path, label: str) -> list[LoanRow]:
    p = root / "batches" / label / "loans.csv"
    if not p.exists():
        raise BatchError(f"{p} not found")
    out: list[LoanRow] = []
    for n, raw in enumerate(loans_csv_rows(p), start=2):
        if all((v or "").strip() == "" for v in raw.values()):
            continue
        try:
            loan = LoanRow.model_validate({k: v for k, v in raw.items() if k})
        except ValueError as e:
            raise BatchError(f"{p} row {n}: {e}") from e
        out.append(loan)
    ids = [r.loan_id for r in out]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise BatchError(f"{p}: duplicate loan_id {dup}")
    return out


def batch_loans(root: Path, label: str, source: BatchSource | None) -> list[LoanRow]:
    """The batch's properties: from the app (folder batch) or from ``loans.csv``."""
    return list(source.loans) if source is not None else load_loans(root, label)


def select_loans(rows: Sequence[LoanRow], only: Sequence[str] | None) -> list[LoanRow]:
    included = [r for r in rows if r.include]
    if not only:
        return included
    known = {r.loan_id for r in rows}
    unknown = [x for x in only if x not in known]
    if unknown:
        raise BatchError(f"--loans: not in loans.csv: {', '.join(unknown)}")
    wanted = set(only)
    return [r for r in rows if r.loan_id in wanted]


def open_db(root: Path, db_path: Path | str | None = None) -> Database:
    from avm.store.config import db_path as default_db_path

    return Database(default_db_path(db_path, root))


def pin_library(db: Database, root: Path, revision: int | None) -> tuple[PinnedLibrary, FieldCatalog, bool]:
    """The store library at ``revision`` (default latest). Seeds an empty store from ``assumptions.csv``.

    Returns ``(pinned, catalog, seeded)``. Raises ``BatchError`` when the
    revision does not exist or there is nothing to read.
    """
    store = LocalFolder(root)
    try:
        catalog = load_catalog(store)
    except FileNotFoundError as e:
        raise BatchError(f"reference/assumptions/field_catalog.yaml not found under {root}") from e
    repo = AssumptionRepo(db, catalog)
    seeded = False
    if repo.latest_revision() is None:
        if revision is not None:
            raise BatchError(f"library revision {revision} requested but the store library is empty")
        try:
            repo.import_csv(store, editor=SEED_EDITOR, note="first batch run: seed the store library")
        except FileNotFoundError as e:
            raise BatchError("the store library is empty and reference/assumptions/assumptions.csv is missing") from e
        except ValueError as e:  # LibraryEditError: a row the store refuses
            raise BatchError(f"seeding the store library from assumptions.csv failed: {e}") from e
        seeded = True
    try:
        return repo.pinned(revision), catalog, seeded
    except LookupError as e:
        raise BatchError(str(e)) from e


# ---------------------------------------------------------------- per loan


@dataclass
class LoanOutcome:
    loan_id: str
    status: LoanStatus
    row: ValuationRow
    flags: tuple[ValidationFlag, ...] = ()
    input_hash: str | None = None
    errors: tuple[ErrorLogRecord, ...] = ()
    result: EngineResult | None = None
    files: tuple[str, ...] = ()  # staging-relative paths written for this loan
    engine_input_sha256: str | None = None  # sha256 of engine_input/{loan_id}.json as written
    review_status: ReviewGate | None = None  # serious-flag gate; None when the loan was not valued
    serious_flags: tuple[SeriousFlag, ...] = ()
    review_signoff: ReviewSignoff | None = None  # the sign-off that made a loan with serious flags FINAL
    engine_input_redacted: bool = False  # NCREIF series removed from the engine input file (H.1)
    mla_mode_crosscheck: dict[str, Any] | None = None  # the other MLA mode's value (2026-11-26); None when not run
    debt: DebtResult | None = None  # loan schedule (docs/LOAN_SCHEDULE_PLAN.md 2.4); None when the batch has no loan terms
    loan_input_hash: str | None = None  # loan_input_hash (plan 2.3); a partial run compares it with the recorded one
    schedule_rows: tuple[dict[str, Any], ...] = ()  # rows of output/loan_schedules.csv for this loan
    carried: bool = False  # kept from the previous output by a partial run (not valued in this run)
    legacy_input_hash: str | None = None  # EngineInput.legacy_input_hash: a sign-off given under it still applies

    @property
    def failed(self) -> bool:
        return self.status in FAILED_STATUSES


def _find(folder: Path, loan_id: str, exts: Sequence[str]) -> Path | None:
    for ext in exts:
        p = folder / f"{loan_id}{ext}"
        if p.is_file():
            return p
    return None


def locate_files(env: BatchEnv, loan_id: str) -> dict[str, Path]:
    """Input files of a loan: ``manifest.paths`` globs (``{loan_id}`` substituted) win over the C.1 layout."""
    b = env.batch_dir
    out: dict[str, Path] = {}
    for key, pattern in (env.manifest.paths or {}).items():
        hits = sorted(glob.glob(str(b / pattern.format(loan_id=loan_id))))
        if hits:
            out[key] = Path(hits[0])
    defaults = {
        "rent_roll": _find(b / "rent_roll", loan_id, TABULAR_EXT),
        "operations": _find(b / "operations", loan_id, TABULAR_EXT),
        "osar": _find(b / "osar", loan_id, (*TABULAR_EXT, ".pdf")),
        "overrides": _find(b / "overrides", loan_id, (".yaml", ".yml")),
    }
    for k, v in defaults.items():
        if k not in out and v is not None:
            out[k] = v
    base = b.resolve()
    for k, v in out.items():
        if not v.resolve().is_relative_to(base):  # a symlink that leaves the batch folder (S11)
            raise ValueError(f"{k} input {v} resolves outside the batch folder {b}")
    return out


def _with_loan(flags: Iterable[ValidationFlag], loan_id: str) -> tuple[ValidationFlag, ...]:
    return tuple(f if f.loan_id else f.model_copy(update={"loan_id": loan_id}) for f in flags)


def _error(env: BatchEnv, loan_id: str, stage: str, exc: BaseException) -> ErrorLogRecord:
    return ErrorLogRecord(ts=env.run_at, loan_id=loan_id, stage=stage, exception=type(exc).__name__,
                          message=str(exc), traceback="".join(traceback.format_exception(exc)))


def process_loan(env: BatchEnv, res: Resources, loan: LoanRow, staging: Path | None) -> LoanOutcome:
    """Run stages a-f for one loan. Never raises: failures become a status, flags and an errors.log record.

    ``staging``: output folder for the bridge files (``None`` = validate only, nothing written).
    """
    lid = loan.loan_id
    man = env.manifest
    as_of = loan.as_of or man.as_of
    ident: dict[str, Any] = {"property_name": loan.property_name, "property_type": loan.property_type.value,
                             "current_balance": loan.current_balance}
    flags: tuple[ValidationFlag, ...] = ()
    inp_hash: str | None = None  # set once the engine input is assembled
    inp_file: tuple[str, ...] = ()  # engine_input/{lid}.json once written
    inp_sha: str | None = None
    redacted = False
    stage = "locate"

    def failed(status: LoanStatus, fl: Iterable[ValidationFlag] = (), err: ErrorLogRecord | None = None,
               input_hash: str | None = None) -> LoanOutcome:
        fl = _with_loan(fl, lid)
        row = portfolio_csv.failed_row(lid, status, as_of=as_of, flags=fl, input_hash=input_hash, **ident)
        return LoanOutcome(lid, status, row, fl, input_hash, (err,) if err else (), files=inp_file,
                           engine_input_sha256=inp_sha, engine_input_redacted=bool(inp_file) and redacted,
                           loan_input_hash=_loan_hash(env, lid, as_of))

    try:
        files = locate_files(env, lid)
        # b. standardize canonical files (no provider; any other file is NEEDS_MAPPING: it goes to MetIQ via prepare)
        stage = "standardize"
        tables: dict[DocType, StandardizedTable | NeedsMapping] = {}
        osar_pdf: Path | None = None
        for dt in (DocType.RENT_ROLL, DocType.OPERATIONS, DocType.OSAR):
            f = files.get(dt.value)
            if f is None:
                continue
            if dt is DocType.OSAR and f.suffix.lower() == ".pdf":
                osar_pdf = f
                continue
            tables[dt] = standardize(f, dt, source_file=env.rel(f), loan_id=lid)
        # a hotel has no rent roll (2026-11-27): a rent roll file beside it (an earlier import as another type) is
        # never a reason to stop, and its rows are never used (assembly warns, V-IN-61)
        from avm.contracts import PropertyType

        is_hotel = loan.property_type is PropertyType.HOTEL
        try:
            is_hotel = load_property_yaml(env.root / "properties" / lid / "property.yaml").property_type is PropertyType.HOTEL
        except Exception:  # noqa: BLE001 - a missing or bad property.yaml is reported at the property stage below
            pass
        if is_hotel and isinstance(tables.get(DocType.RENT_ROLL), NeedsMapping):
            del tables[DocType.RENT_ROLL]
        needs = [t for t in tables.values() if isinstance(t, NeedsMapping)]
        if needs:
            return failed(LoanStatus.NEEDS_MAPPING, [fl for t in tables.values() for fl in t.flags])

        # c. property.yaml, appraisal extract, overrides
        stage = "property"
        pdir = env.root / "properties" / lid
        py_path = pdir / "property.yaml"
        if not py_path.exists():
            return failed(LoanStatus.FAILED_INPUT, [ValidationFlag(
                rule_code="V-IN-04", severity=Severity.FAIL, message="property.yaml missing", loan_id=lid,
                source_file=env.rel(py_path))])
        py = load_property_yaml(py_path)
        ident["property_type"] = py.property_type.value
        ident["property_name"] = py.property_name or loan.property_name
        orig = pdir / "origination"
        pdf = find_appraisal_pdf(orig)
        ex_path = orig / "appraisal_extract.json"
        extract: ExtractLoad = load_extract(ex_path, pdf, loan_id=lid, source_file=env.rel(ex_path))
        osar_extract = None
        if osar_pdf is not None:
            ox = env.batch_dir / "standardized" / lid / "osar_extract.json"
            if ox.exists():
                osar_extract = OsarExtract.model_validate_json(ox.read_text())
        ex_obj = extract.extract if extract is not None else None
        ftm_pdf = orig / "ftm" / "final_transaction_memo.pdf"  # the FTM's copy, when its MLAs back up the appraisal's
        appraisal_mla = _appraisal_mla(ex_path.parent / "appraisal_mla.json", pdf,
                                       ex_obj.appraisal_sha256 if ex_obj is not None else None, ftm_pdf=ftm_pdf)
        from_memo = bool(appraisal_mla) and _mla_from_memo(ex_path.parent / "appraisal_mla.json")
        memo_date = _ftm_memo_date(ex_path.parent / "appraisal_mla.json") if from_memo else None
        mla_v2 = load_mla(ex_path.parent / "appraisal_mla.json", pdf,
                          ex_obj.appraisal_sha256 if ex_obj is not None else None, ftm_pdf=ftm_pdf)
        rent_schedule = load_rent_schedule(env.batch_dir, lid)
        hotel_in = load_hotel(env.batch_dir, lid) if py.property_type is PropertyType.HOTEL else None
        ov_path = files.get("overrides")
        overrides = load_overrides(ov_path, as_of, loan_id=lid, source_file=env.rel(ov_path)) if ov_path else None

        # d. reference: library (store revision), NCREIF; assemble + input rules
        stage = "reference"
        module = type_registry.get(py.property_type)
        cbsa = py.cbsa_code or (res.geo.cbsa_for_zip(py.zip) if res.geo is not None else None)
        ident["cbsa_code"] = cbsa
        rr = None if py.property_type is PropertyType.HOTEL else tables.get(DocType.RENT_ROLL)
        uts = sorted({r.unit_type for r in rr.rows if getattr(r, "unit_type", None)}) if isinstance(rr, StandardizedTable) else []
        try:
            basis = quantity_basis(rr.rows, py.critical_kw, py.property_type) if isinstance(rr, StandardizedTable) \
                else "sf"
            lib = resolve_with_flags(property_facts(py, cbsa), module, as_of, library=res.library, unit_types=uts or None,
                                     assumptions_as_of=man.assumptions_as_of, quantity_basis=basis)
        except AssumptionResolutionError as e:
            return failed(LoanStatus.FAILED_INPUT, e.flags)
        # indexed appraisal market rent (plan P3-P4; toggle off: nothing here runs and no input changes)
        mr_on = market_rent_indexed_on(env)
        mr_flags: tuple[tuple[str, str], ...] = ()
        unit_indexed: dict[str, tuple[float, Any]] = {}
        if isinstance(rr, StandardizedTable) and getattr(module, "kernel", None) != "unit":
            rr_path = files.get("rent_roll")
            ex_rev = _extract_reviewed(extract)
            if mr_on:
                ir = indexed_market_rents_for(env, extract, appraisal_mla, lib.assumptions, list(lib.assumptions.unit_types),
                                              py, cbsa, as_of, False, basis, origin_dir=orig, memo_date=memo_date)
                mr_flags = ir.flags
                lib = type(lib)(assumptions=with_indexed_market_rents(lib.assumptions, ir, env.rel(ex_path),
                                                                 from_memo=from_memo),
                                flags=lib.flags)
            lib = type(lib)(assumptions=market_rent_from_appraisal(lib.assumptions, ex_rev, as_of, basis),
                            flags=lib.flags)
            lib = type(lib)(assumptions=market_rent_from_contract(lib.assumptions, rr.rows,
                                                                  env.rel(rr_path) if rr_path else None, basis,
                                                                  as_of),
                            flags=lib.flags)
        series = None
        ex_obj = extract.extract
        if ex_obj is not None and res.ncreif is not None:
            sr = resolve_series(module, cbsa, quarter_of(ex_obj.effective_date.value), quarter_of(as_of),
                                man.ncreif_vintage, env.cfg, store=res.ncreif, geo=res.geo,
                                subtype=ncreif_subtype(py) or module.ncreif_subtype, loan_id=lid)
            series = sr.series
        if mr_on and getattr(module, "kernel", None) == "unit":
            ir = indexed_market_rents_for(env, extract, appraisal_mla, lib.assumptions, uts, py, cbsa, as_of, True, "sf",
                                          origin_dir=orig, memo_date=memo_date)
            mr_flags = ir.flags
            unit_indexed = {u: (v, b) for u, (v, _unit, b) in ir.values.items()}
        stage = "assemble"
        lp_suite_status: dict[str, str] = {}
        # the base date of the MLA rents: the appraisal's date of value, else the memo's date (2026-11-27, user)
        lp_d0 = ex_obj.effective_date.value if ex_obj is not None and ex_obj.effective_date is not None else memo_date
        lp_memo = dict(scoped_rents=True, library_growth_only=ex_obj is None and memo_date is not None)
        lp_profiles, lp_info, lp_suites, lp_warns, lp_bases = leasing_terms_for(
            env, mla_v2, lib.assumptions, rr.rows if isinstance(rr, StandardizedTable) else (), lp_d0, as_of, mr_on,
            loan_id=lid,
            property_type=py.property_type.value, cbsa=cbsa, mla_sha=ex_obj.appraisal_sha256 if ex_obj else None,
            rent_roll_sha=_rent_roll_sha(files), suite_status_out=lp_suite_status, **lp_memo)
        assumptions_in = lib.assumptions.model_copy(update={
            "leasing_profiles": lp_profiles, "leasing_profile_info": lp_info, "suite_match_status": lp_suite_status,
            "market_rent_basis": {**lib.assumptions.market_rent_basis, **lp_bases}}) if lp_profiles else lib.assumptions
        try:
            inp, flags_l = build_engine_input(
                loan, tables, py, extract, assumptions_in, series, overrides, env.cfg, as_of=as_of, manifest=man,
                catalog=env.catalog, cbsa_code=cbsa, osar_extract=osar_extract, property_source=env.rel(py_path),
                appraisal_mla=appraisal_mla, rent_schedule=rent_schedule,
                market_indexed=unit_indexed or None, market_basis_flags=mr_flags,
                leasing_profiles=lp_profiles or None, leasing_suite_profiles=lp_suites or None, hotel=hotel_in)
        except AssemblyError as e:
            return failed(LoanStatus.FAILED_INPUT, e.flags)
        flags = _with_loan(flags_l, lid)
        inp_hash = inp.input_hash
        if staging is not None:  # C.9: the engine can be re-run from this file alone
            inp_sha = write_engine_input(inp, staging / ENGINE_INPUT_DIR / f"{lid}.json")
            inp_file = (f"{ENGINE_INPUT_DIR}/{lid}.json",)
            redacted = engine_input_redacted(inp)
        if has_fail(list(flags)):
            return failed(LoanStatus.FAILED_INPUT, flags, input_hash=inp.input_hash)
        if staging is None:  # validate-batch: stages a-d only
            row = portfolio_csv.failed_row(lid, LoanStatus.FAILED_INPUT, as_of=as_of, flags=flags, **ident) \
                .model_copy(update={"status": loan_status(flags)})
            return LoanOutcome(lid, row.status, row, flags, inp.input_hash,
                               loan_input_hash=_loan_hash(env, lid, as_of))

        # e. engine + engine rules
        stage = "engine"
        result = value_loan(inp)
        mla_cross = None
        cross_flags: list = []
        if lp_profiles and leasing_terms_on(env):  # the other MLA mode, valued as a cross-check (plan 2026-11-26); V-IN-58 when it differs
            main_mode = mla_mode_of(env)
            other = "average" if main_mode == "by_suite" else "by_suite"
            try:  # a failed cross-check never fails the loan: the main valuation stands, V-IN-58 says why (WARN)
                ex_d = lp_d0
                op, oi, os_, _ow, ob = leasing_terms_for(env, mla_v2, lib.assumptions,
                                                     rr.rows if isinstance(rr, StandardizedTable) else (), ex_d, as_of, mr_on,
                                                     mode=other, loan_id=lid, property_type=py.property_type.value,
                                                     cbsa=cbsa, mla_sha=ex_obj.appraisal_sha256 if ex_obj else None,
                                                     rent_roll_sha=_rent_roll_sha(files), **lp_memo)
                ai_o = lib.assumptions.model_copy(update={
                    "leasing_profiles": op, "leasing_profile_info": oi,
                    "market_rent_basis": {**lib.assumptions.market_rent_basis, **ob}}) if op else lib.assumptions
                inp_o, _fl = build_engine_input(
                    loan, tables, py, extract, ai_o, series, overrides, env.cfg, as_of=as_of, manifest=man,
                    catalog=env.catalog, cbsa_code=cbsa, osar_extract=osar_extract, property_source=env.rel(py_path),
                    appraisal_mla=appraisal_mla, rent_schedule=rent_schedule,
                    market_indexed=unit_indexed or None, market_basis_flags=mr_flags,
                    leasing_profiles=op or None, leasing_suite_profiles=os_ or None, hotel=hotel_in)
                v_main = portfolio_csv.valuation_row(result).value_reconciled
                v_other = portfolio_csv.valuation_row(value_loan(inp_o, sensitivities=False)).value_reconciled
                if v_main and v_other is not None:
                    diff = (v_other - v_main) / v_main
                    mla_cross = {"mode": other, "value_reconciled": v_other, "main_mode": main_mode,
                                 "main_value_reconciled": v_main, "diff_pct": round(diff, 6)}
                    if abs(diff) > env.cfg.mla.mla_mode_crosscheck_warn_pct:
                        cross_flags.append(ValidationFlag(
                            rule_code="V-IN-58", severity=Severity.WARN,
                            message=(f"appraisal leasing by {main_mode} gives {v_main:,.0f}; by {other} gives "
                                     f"{v_other:,.0f} ({diff:+.1%}), beyond {env.cfg.mla.mla_mode_crosscheck_warn_pct:.0%}"),
                            loan_id=lid, source_file=None))
            except Exception as e:  # noqa: BLE001 - any failure of the cross-check only leaves it out
                mla_cross = None
                cross_flags.append(ValidationFlag(
                    rule_code="V-IN-58", severity=Severity.WARN,
                    message=f"cross-check under {other} not computed: {e or type(e).__name__}",
                    loan_id=lid, source_file=None))
        cross_flags += [ValidationFlag(rule_code=code, severity=Severity.WARN, message=msg, loan_id=lid,
                                       source_file=None) for code, msg in lp_warns]
        extra = run_engine(result, env.cfg)
        if cross_flags:
            extra = [*(extra or []), *cross_flags]
        if extra:
            fl = tuple(result.flags) + _with_loan(extra, lid)
            result = result.model_copy(update={"flags": fl, "meta": result.meta.model_copy(update={"status": loan_status(fl)})})
        # serious-flag review gate (avm.validation.review_gate): valued either way, NEEDS_REVIEW = pending sign-off
        serious = tuple(serious_flags(result.flags, extract.extract))
        signoff = read_signoff(pdir / REVIEW_SIGNOFF_NAME) if serious else None
        signoff = signoff if signoff_applies(signoff, lid, inp.input_hash, inp.legacy_input_hash()) else None  # stale: not signed off
        gate = review_status(serious, signoff is not None)
        result = result.model_copy(update={"meta": result.meta.model_copy(update={
            "review_status": gate, "serious_flags": serious, "review_signoff": signoff})})

        # e2. loan schedule (plan 5.3): its own try, so a failure never changes the valuation above
        grid = None
        loan_errs: tuple[ErrorLogRecord, ...] = ()
        try:
            grid = loan_stage.grid_for(man.frequency, man.hold_years, result.dcf.hold_extension_years, as_of) \
                if result.dcf is not None else None
            ls = loan_stage.run(env.batch_dir, lid, as_of=as_of, cfg=env.cfg, result=result, grid=grid, loan_row=loan,
                                source_file=env.rel(env.batch_dir / loan_stage.TEMPLATE_NAME), rates=_rates(env))
        except Exception as e:  # noqa: BLE001 - the loan stage never fails the valuation (plan 5.3)
            loan_errs = (_error(env, lid, "loan", e),)
            grid = None
            # the failed loan still records its loan_input_hash (2026-11-25 review), as the failure paths above do
            ls = loan_stage.LoanStage(debt=loan_stage.failed(lid, None), loan_input_hash=_loan_hash(env, lid, as_of))
        debt = ls.debt
        if debt is not None:
            result = result.model_copy(update={"debt": debt})

        # e3. value benchmark (docs/VALUE_BENCHMARK_PLAN 4.1): its own try; V-EN-21/22 go to validation.csv only
        bm_flags: tuple[ValidationFlag, ...] = ()
        try:
            bs = benchmark_stage.run(result, vintage=res.benchmark, vintage_note=res.benchmark_note, cfg=env.cfg,
                                     cbsa=cbsa, geo=res.geo, ncreif_type=module.ncreif_type,
                                     ncreif_subtype=ncreif_subtype(py) or module.ncreif_subtype, as_of=as_of,
                                     balance=loan.current_balance, loan_id=lid)
            bm_flags = bs.flags
            if bs.benchmark is not None:
                result = result.model_copy(update={"benchmark": benchmark_stage.for_output(bs.benchmark)})
        except Exception as e:  # noqa: BLE001 - the benchmark never changes the valuation (plan 4.1)
            loan_errs = (*loan_errs, _error(env, lid, "benchmark", e))

        # f. outputs
        stage = "write"
        bridge = staging / "bridge"
        json_out.write(result, bridge / f"{lid}.json", run_at=env.run_at)
        workbook.write(result, bridge / f"{lid}.xlsx", mla_crosscheck=mla_cross)
        wb_key = f"batches/{env.label}/output/bridge/{lid}.xlsx"
        row = portfolio_csv.valuation_row(result, workbook_path=wb_key)
        row = loan_stage.with_debt(row, debt, grid, ls.loan_input_hash)
        row = row.model_copy(update=benchmark_stage.row_columns(result.benchmark))
        if mla_cross is not None:  # the other MLA mode (2026-11-26); blank columns when the cross-check is off
            row = row.model_copy(update={"value_mla_crosscheck": mla_cross["value_reconciled"],
                                         "mla_crosscheck_diff_pct": mla_cross["diff_pct"]})
        # V-LN and V-EN-21/22 flags go to validation.csv only: they never enter result.flags, so no status, confidence or gate changes
        return LoanOutcome(lid, result.meta.status, row, _with_loan((*result.flags, *ls.flags, *bm_flags), lid), inp.input_hash,
                           loan_errs, result, (f"bridge/{lid}.json", f"bridge/{lid}.xlsx", *inp_file), inp_sha, gate,
                           serious, signoff, redacted, debt=debt, loan_input_hash=ls.loan_input_hash,
                           schedule_rows=loan_stage.schedule_rows(lid, debt, grid),
                           legacy_input_hash=inp.legacy_input_hash(), mla_mode_crosscheck=mla_cross)
    except Exception as e:  # noqa: BLE001 - per-loan isolation (A.3): record and continue
        status = LoanStatus.FAILED_ENGINE if stage in ("engine", "write") else LoanStatus.FAILED_INPUT
        if staging is not None:
            for name in (f"bridge/{lid}.json", f"bridge/{lid}.xlsx"):
                (staging / name).unlink(missing_ok=True)
        late = stage in ("engine", "write")
        return failed(status, flags if late else (), _error(env, lid, stage, e), input_hash=inp_hash if late else None)


# ---------------------------------------------------------------- worker processes

_WORKER: tuple[BatchEnv, Resources] | None = None


def _init_worker(env: BatchEnv) -> None:
    global _WORKER
    os.environ["AVM_NO_MODEL_CALLS"] = "1"
    _WORKER = (env, Resources.build(env))


def _work(args: tuple[LoanRow, str | None]) -> LoanOutcome:
    loan, staging = args
    assert _WORKER is not None
    env, res = _WORKER
    out = process_loan(env, res, loan, Path(staging) if staging else None)
    out.result = None  # not needed by the parent; keeps the pickle small
    return out


def _worker_failure(env: BatchEnv, loan: LoanRow, exc: BaseException, staging: Path | None) -> LoanOutcome:
    """The outcome of a loan whose worker process died or returned nothing: FAILED_ENGINE at stage ``worker``.  Its
    partial bridge files and its staged engine input are removed, so the run never reports them (2026-11-25 review)."""
    lid = loan.loan_id
    as_of = loan.as_of or env.manifest.as_of
    if staging is not None:
        for name in (f"bridge/{lid}.json", f"bridge/{lid}.xlsx", f"{ENGINE_INPUT_DIR}/{lid}.json"):
            (staging / name).unlink(missing_ok=True)
    row = portfolio_csv.failed_row(lid, LoanStatus.FAILED_ENGINE, as_of=as_of, property_name=loan.property_name,
                                   property_type=loan.property_type.value, current_balance=loan.current_balance)
    return LoanOutcome(lid, LoanStatus.FAILED_ENGINE, row, (), None, (_error(env, lid, "worker", exc),),
                       loan_input_hash=_loan_hash(env, lid, as_of))


def run_loans(env: BatchEnv, loans: Sequence[LoanRow], staging: Path | None, *, workers: int = 1,
              fail_fast: bool = False, on_loan: Callable[[LoanOutcome], None] | None = None) -> list[LoanOutcome]:
    """Process loans in ``loans`` order (results are always returned in that order).

    With ``workers > 1`` a worker process that dies does not end the batch: the loans still unreturned after the pool
    are each run alone in a fresh single-worker pool (``_run_alone``), so only the loan that kills its own worker is a
    FAILED_ENGINE outcome (``_worker_failure``); the others are kept.  When nothing at all came back from the pool, the
    worker's start-up is run in this process and its real error is raised (a systemic failure, not one loan).
    """
    if workers <= 1 or len(loans) <= 1:
        out: list[LoanOutcome] = []
        res = Resources.build(env)
        for loan in loans:
            o = process_loan(env, res, loan, staging)
            out.append(o)
            if on_loan:
                on_loan(o)
            if fail_fast and o.failed:
                break
        return out

    done: dict[int, LoanOutcome] = {}
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker, initargs=(env,)) as ex:
        futs = {i: ex.submit(_work, (loans[i], str(staging) if staging else None)) for i in range(len(loans))}
        for i in range(len(loans)):
            try:
                o = futs[i].result()
            except BrokenProcessPool:  # a worker died: the pool is gone; the loans it had not returned run again alone
                continue
            except Exception as e:  # noqa: BLE001 - one loan's failure to come back is that loan's outcome
                o = _worker_failure(env, loans[i], e, staging)
            done[i] = o
            if on_loan:
                on_loan(o)
            if fail_fast and o.failed:
                for f in futs.values():
                    f.cancel()
                return [done[k] for k in sorted(done)]
    lost = [i for i in range(len(loans)) if i not in done]
    if lost and not done:
        # nothing at all came back from the pool: a systemic failure (a worker cannot start), not one loan.  The worker's
        # own start-up is run here so its real error is raised (BrokenProcessPool does not carry it) (2026-11-25 review)
        Resources.build(env)
    alone: dict[int, LoanOutcome | BaseException] = {}
    for i in lost:  # each unreturned loan runs in a fresh single-worker pool: only the one that kills its worker fails
        alone[i] = _run_alone(env, loans[i], staging)
        if fail_fast and (isinstance(alone[i], BaseException) or alone[i].failed):
            break
    if lost and not done and alone and all(isinstance(r, BaseException) for r in alone.values()):
        # every loan run alone killed its own worker too: that is systemic, so the error is raised, not written per loan
        raise list(alone.values())[-1]
    for i, r in alone.items():  # outcomes are written only once the systemic case is ruled out
        o = _worker_failure(env, loans[i], r, staging) if isinstance(r, BaseException) else r
        done[i] = o
        if on_loan:
            on_loan(o)
    return [done[i] for i in sorted(done)]


def _run_alone(env: BatchEnv, loan: LoanRow, staging: Path | None) -> LoanOutcome | BaseException:
    """One loan in a fresh single-worker pool: its outcome, or the error its own worker died with (the caller decides;
    see ``run_loans``).  The other loans are not affected (2026-11-25 review)."""
    with ProcessPoolExecutor(max_workers=1, initializer=_init_worker, initargs=(env,)) as ex:
        try:
            return ex.submit(_work, (loan, str(staging) if staging else None)).result()
        except Exception as e:  # noqa: BLE001 - this loan's own worker failure is reported by the caller
            return e


# ---------------------------------------------------------------- batch outputs


def validation_csv_text(outcomes: Iterable[LoanOutcome]) -> str:
    rows = [r for o in outcomes for r in portfolio_csv.validation_rows(o.flags, o.loan_id)]
    return _csv(VALIDATION_CSV_COLUMNS, rows)


def _csv(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(list(header))
    for r in rows:
        w.writerow([portfolio_csv.fmt_cell(v) for v in r])
    return buf.getvalue()


def errors_log_text(outcomes: Iterable[LoanOutcome]) -> str:
    return "".join(e.model_dump_json() + "\n" for o in outcomes for e in o.errors)


def counts_of(outcomes: Iterable[LoanOutcome]) -> dict[LoanStatus, int]:
    c: dict[LoanStatus, int] = {}
    for o in outcomes:
        c[o.status] = c.get(o.status, 0) + 1
    return {s: c[s] for s in LoanStatus if s in c}


def _rates(env: BatchEnv) -> loan_stage.RateSource:
    """The forward curve source of this run: the manifest's pinned snapshot, else the latest on file (plan 4.5).
    Read from the store only; a batch never fetches."""
    return loan_stage.RateSource(env.root, pinned=env.manifest.rate_curve_date,
                                 max_age_days=env.cfg.loan.curve_max_age_days)


def _loan_hash(env: BatchEnv, lid: str, as_of: date) -> str | None:
    """The loan_input_hash the run records for ``lid``: the same value on the validate path and on every failure
    (review finding 5).  A loan without terms gets None and never reads the rate store (finding 7)."""
    if not loan_stage.has_terms(env.batch_dir, lid):
        return None
    try:
        return loan_stage.input_hash_for(env.batch_dir, lid, as_of, env.cfg, rates=_rates(env))
    except Exception:  # noqa: BLE001 - the hash is informational here; the loan's own error is recorded elsewhere
        return None


def _store_flags(outcomes: Sequence[LoanOutcome]) -> list[ValidationFlag]:
    """The flags the store keeps: the valuation's own flags only.  V-LN flags are loan-level and go to
    ``validation.csv`` (review finding 10), never to the store's flag rows."""
    return [f for o in outcomes for f in o.flags
            if not f.rule_code.startswith("V-LN-") and f.rule_code not in benchmark_stage.BENCHMARK_CODES]


def _reviewer(terms: Any) -> tuple[str | None, str | None]:
    """Who reviewed the page override of the loan's terms, and when (review finding 9): the first field with a
    reviewer on its provenance."""
    for name in type(terms).model_fields:
        v = getattr(terms, name, None)
        prov = getattr(v, "prov", None)
        if prov is not None and getattr(prov, "reviewed_by", None):
            at = getattr(prov, "reviewed_at", None)
            return prov.reviewed_by, (at.isoformat() if at is not None else None)
    return None, None


def _curves_used(outcomes: Sequence[LoanOutcome], carried_curves: dict[str, str] | None = None) -> dict[str, str]:
    """The curves the loans of this run actually used (review finding 7): read from the schedules, so a batch with no
    floating loan does not look up the rate store at all.  A kept loan with terms is taken to use the curves its
    run recorded (``carried_curves``, from the previous manifest), since a kept loan carries no schedule here."""
    used: dict[str, str] = {}

    def add(curve: str, cd: str) -> None:
        prev = used.get(curve)
        used[curve] = cd if prev is None or cd > prev else prev

    for o in outcomes:
        c = o.debt.inputs.curve if (o.debt is not None and o.debt.inputs is not None) else None
        if c is not None:
            add(c.curve, c.curve_date.isoformat())
        elif o.carried and o.loan_input_hash and carried_curves:
            for curve, cd in carried_curves.items():
                add(curve, cd)
    return used


def _previous_curves(prev: Path) -> dict[str, str]:
    """The rate curves recorded by the existing output ``prev``; {} when it cannot be read."""
    try:
        return dict(json.loads((prev / "run_manifest.json").read_text(encoding="utf-8")).get("rate_curves") or {})
    except (OSError, ValueError, AttributeError):
        return {}


def _rent_index_used(env: BatchEnv) -> dict[str, str]:
    """Informational (plan 3.6): the rent growth index the run used, when the indexed appraisal market rent is on: the
    vintage resolved once for the batch (``env.rent_index``), the same one every loan read.  Never raises.  Not a
    ``_vintages`` key: a new vintage changes only the loans whose factor changed (carried-input check)."""
    v = env.rent_index if market_rent_indexed_on(env) else None
    if v is None:
        return {}
    return {"vintage": v.meta.vintage, "sha256": v.meta.sha256, "source": v.meta.source}


def _benchmark_vintages(outcomes: Sequence[LoanOutcome]) -> tuple[str, ...]:
    """The NCREIF value vintages the loans of this output carry (valued in this run or kept by a partial run), sorted;
    () when none (review 2026-11-25: a partial run may keep loans read from an older vintage)."""
    return tuple(sorted({o.row.benchmark_vintage for o in outcomes if o.row.benchmark_vintage}))


@functools.cache
def code_fingerprint() -> str:
    """sha256 of the source of the ``avm`` package: every ``.py`` file, by its path and bytes (``__pycache__`` left out).

    ``avm.__version__`` does not change with the code, so a partial run compared it and could mix loans valued by two
    code versions unseen (2026-11-25 review).  This changes with any code edit, is deterministic, and reads the package
    once per process (a few megabytes).  Recorded as ``RunManifest.code_hash``.
    """
    import avm

    root = Path(avm.__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(root.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        h.update(p.relative_to(root).as_posix().encode("utf-8") + b"\0")
        h.update(p.read_bytes() + b"\0")
    return h.hexdigest()


def run_manifest(env: BatchEnv, outcomes: Sequence[LoanOutcome], started: datetime, finished: datetime,
                 carried_curves: dict[str, str] | None = None) -> RunManifest:
    return RunManifest(
        batch_label=env.label, started_at=started, finished_at=finished, code_version=CODE_VERSION,
        code_hash=code_fingerprint(),
        rate_curves=_curves_used(outcomes, carried_curves),
        value_benchmark=benchmark_stage.vintage_facts(env.benchmark),
        value_benchmark_vintages=_benchmark_vintages(outcomes),
        config_hash=ref_config.config_hash(env.cfg), reference_vintages=_vintages(env),
        rent_index=_rent_index_used(env),
        input_hashes={o.loan_id: o.input_hash for o in outcomes if o.input_hash},
        loans=tuple(RunManifestLoan(loan_id=o.loan_id, status=o.status, input_hash=o.input_hash,
                                    engine_input_sha256=o.engine_input_sha256,
                                    engine_input_redacted=o.engine_input_redacted, review_status=o.review_status,
                                    serious_flags=o.serious_flags, review_signoff=o.review_signoff,
                                    loan_input_hash=o.loan_input_hash,
                                    legacy_input_hash=o.legacy_input_hash) for o in outcomes),
        counts=counts_of(outcomes),
        loan_input_hashes={o.loan_id: o.loan_input_hash for o in outcomes if o.loan_input_hash},
    )


ENGINE_INPUT_DIR = "engine_input"
"""``output/engine_input/{loan_id}.json``: the assembled ``EngineInput`` (C.9) of each loan."""

RERUN_NOTE_KEY = "rerun_note"
REDACTED_RERUN_NOTE = ("NCREIF series redacted (index.embed_series = false, PLAN H.1): the index approach cannot be "
                       "re-run from this file alone; restore inputs.ncreif from reference/ncreif (load_engine_input)")


def engine_input_redacted(inp: EngineInput) -> bool:
    """True when ``inp`` carries NCREIF series that ``index.embed_series = false`` keeps out of output files (H.1)."""
    return inp.ncreif is not None and not inp.settings.index.embed_series


def write_engine_input(inp: EngineInput, path: Path) -> str:
    """Write ``inp`` as indented JSON; returns the sha256 of the bytes written.

    With ``index.embed_series = true`` (or no NCREIF series) the file is ``inp.model_dump_json(indent=2)`` and
    ``EngineInput.model_validate_json`` reads it back: the engine re-runs from it alone.  Otherwise (the
    default) the raw quarterly series are removed exactly as in the bridge JSON (``json_out``, H.1),
    ``input_hash`` is dropped (it would not match), and ``rerun_note`` says the index approach cannot be
    re-run from the file alone (``run_manifest.json`` records ``engine_input_redacted``).
    """
    if not engine_input_redacted(inp):
        text = inp.model_dump_json(indent=2) + "\n"
    else:
        doc = {RERUN_NOTE_KEY: REDACTED_RERUN_NOTE, **inp.model_dump(mode="json")}
        doc.pop("input_hash", None)
        json_out.redact_series(doc["ncreif"])
        text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    write_text(path, text)
    return sha256_hex(text)


def load_engine_input(path: Path | str, ncreif: Any = None) -> EngineInput:
    """Read ``engine_input/{loan_id}.json`` back into an ``EngineInput``.

    A redacted file needs ``ncreif`` (the ``IndexSeries`` from ``reference/ncreif``); the result's
    ``input_hash`` then equals the one recorded in ``run_manifest.json`` only if the series is the same.
    """
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.pop(RERUN_NOTE_KEY, None) is None:
        return EngineInput.model_validate(doc)
    if ncreif is None:
        raise ValueError(f"{path}: NCREIF series redacted (H.1); pass the series from reference/ncreif to re-run")
    doc["ncreif"] = ncreif.model_dump(mode="json") if hasattr(ncreif, "model_dump") else ncreif
    return EngineInput.model_validate(doc)


REVIEW_SIGNOFF_NAME = "review_signoff.json"
"""``properties/{loan_id}/review_signoff.json`` (``ReviewSignoff``), written by ``approve_review``."""


def read_signoff(path: Path) -> ReviewSignoff | None:
    """The sign-off at ``path``; ``None`` when absent or unreadable (the loan then stays ``NEEDS_REVIEW``)."""
    try:
        return ReviewSignoff.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def approve_review(root: Path | str, label: str, loan_id: str, approver: str, *,
                   today: date | None = None) -> Path:
    """``avm review-approve``: sign off a ``NEEDS_REVIEW`` loan of the latest run of ``label``.

    Writes ``properties/{loan_id}/review_signoff.json`` for the loan's recorded ``input_hash``; the next run
    with that same input is ``FINAL`` (any other input: ``NEEDS_REVIEW`` again).  A draft appraisal extract
    is signed off with ``avm extract-approve`` instead.  Raises ``BatchError`` when there is nothing to sign.
    """
    if not approver or not approver.strip():
        raise ValueError("--approver is required")
    root = Path(root).resolve()
    check_label(label)
    if not is_loan_id(loan_id):
        raise ValueError(f"invalid loan_id {loan_id!r}: letters, digits, '_' and '-' only")
    mf = root / "batches" / label / "output" / "run_manifest.json"
    if not mf.is_file():
        raise BatchError(f"{mf} not found: run the batch first")
    rm = RunManifest.model_validate_json(mf.read_text(encoding="utf-8"))
    rl = next((x for x in rm.loans if x.loan_id == loan_id), None)
    if rl is None:
        raise BatchError(f"loan {loan_id} is not in {mf}")
    if rl.review_status is not ReviewGate.NEEDS_REVIEW or rl.input_hash is None:
        raise BatchError(f"loan {loan_id} is not pending review in {mf} (review status "
                         f"{rl.review_status.value if rl.review_status else 'none'})")
    if any(f.rule_code == "V-APP-01" for f in rl.serious_flags):
        raise BatchError(f"loan {loan_id}: the appraisal extract is not reviewed (V-APP-01); "
                         f"sign it off with: avm extract-approve {loan_id} --approver NAME")
    so = ReviewSignoff(loan_id=loan_id, input_hash=rl.input_hash, approved_by=approver.strip(),
                       approved_at=today or date.today(), batch_label=label, serious_flags=rl.serious_flags)
    out = root / "properties" / loan_id / REVIEW_SIGNOFF_NAME
    write_text(out, so.model_dump_json(indent=2) + "\n")
    return out


@dataclass
class BatchReport:
    label: str
    outcomes: list[LoanOutcome]
    library_revision: int
    library_seeded: bool
    output_dir: Path
    run_id: int | None = None
    run_key: str | None = None
    run_files: list[RunFile] = field(default_factory=list)
    aborted: bool = False
    carried_failed: list[LoanOutcome] = field(default_factory=list)  # failed loans a partial run kept

    @property
    def counts(self) -> dict[LoanStatus, int]:
        return counts_of(self.outcomes)

    @property
    def any_failed(self) -> bool:
        """True when a loan of this run failed, or a partial run kept a failed loan (``--strict``)."""
        return any(o.failed for o in self.outcomes) or bool(self.carried_failed)


def run_batch(
    root: Path | str,
    label: str,
    *,
    db: Database | None = None,
    db_path: Path | str | None = None,
    library_revision: int | None = None,
    loans: Sequence[str] | None = None,
    workers: int = 1,
    fail_fast: bool = False,
    clock: Callable[[], datetime] | None = None,
    on_loan: Callable[[LoanOutcome], None] | None = None,
    as_of: date | None = None,
    source: BatchSource | None = None,
) -> BatchReport:
    """``avm run-batch``: value the batch and replace ``output/`` atomically; register the run in the store.

    A full run replaces ``output/``.  A partial run (``loans``) revalues only those loans and keeps the
    others' files and rows from the existing ``output/`` byte for byte (S1).  It never merges anything
    else: it is refused (``BatchError``, ``output/`` untouched) when

    * ``fail_fast`` is set (loans it never reached would be lost);
    * a named loan has ``include=false`` in loans.csv;
    * there is no existing output, or its loans are not the loans now included;
    * the existing output was made under another library revision, NCREIF vintage, config, code version
      or batch ``as_of`` / ``frequency`` / ``hold_years`` / ``discount_timing``;
    * a kept loan's input (recomputed through stages a-d) no longer has its recorded ``input_hash``.

    Naming every included loan is a full run.

    Only one run of a label may be in progress (``batch_lock``).  The previous ``output/`` is kept until the
    run is recorded in the store and is put back if recording fails.

    Raises ``BatchError`` for batch-level failures (``output/`` is then unchanged).
    """
    clock = clock or (lambda: datetime.now(UTC))
    started = clock()
    root = Path(root).resolve()
    check_label(label)
    batch_dir = root / "batches" / label
    if source is not None:
        batch_dir.mkdir(parents=True, exist_ok=True)  # a folder batch whose properties all failed to prepare
    if not batch_dir.is_dir():
        raise BatchError(f"{batch_dir} not found")
    if fail_fast and loans:
        raise BatchError("--fail-fast cannot be combined with --loans: the loans it never reached would be "
                         "dropped from the output; run the whole batch with --fail-fast, or --loans without it")
    with batch_lock(batch_dir, label):
        return _run_locked(root, label, db=db, db_path=db_path, library_revision=library_revision, loans=loans,
                           workers=workers, fail_fast=fail_fast, started=started, clock=clock, on_loan=on_loan,
                           as_of=as_of, source=source)


def _run_locked(root: Path, label: str, *, db: Database | None, db_path: Path | str | None,
                library_revision: int | None, loans: Sequence[str] | None, workers: int, fail_fast: bool,
                started: datetime, clock: Callable[[], datetime],
                on_loan: Callable[[LoanOutcome], None] | None, as_of: date | None = None,
                source: BatchSource | None = None) -> BatchReport:
    env, rows, db, seeded = _prepare(root, label, loans, db, db_path, library_revision, started, as_of=as_of,
                                     source=source)
    pinned = env.library
    recover_output(root, label, db=db)

    out_dir = env.batch_dir / "output"
    staging = env.batch_dir / "output.tmp"
    all_rows = env.with_as_of(batch_loans(root, label, source))  # kept loans are checked at the as_of this run uses
    included = [r.loan_id for r in all_rows if r.include]
    excluded = [lid for lid in (loans or ()) if lid not in set(included)]
    if excluded:
        raise BatchError(f"--loans: {', '.join(excluded)} has include=false in loans.csv, so it would not be in "
                         "the output; set include=true and run the whole batch, or leave it out of --loans")
    keep = set(included) - {r.loan_id for r in rows}
    carried, rerun = _previous_outcomes(env, out_dir, keep, set(included)) if keep else ({}, [])
    if rerun:  # a kept loan whose sign-off changed its gate is valued again in this run, not carried (2026-11-25 review)
        rows = [*rows, *(r for r in all_rows if r.loan_id in set(rerun))]
    if carried:
        _check_carried_inputs(env, [r for r in all_rows if r.loan_id in carried], carried, workers)

    if staging.exists():
        shutil.rmtree(staging)
    (staging / "bridge").mkdir(parents=True)
    fresh: list[LoanOutcome] = []
    old: Path | None = None
    try:
        for o in carried.values():  # bridge files of the loans this run keeps, byte for byte
            for name in o.files:
                (staging / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(out_dir / name, staging / name)
        with no_model_calls_on_this_thread():
            fresh = run_loans(env, rows, staging, workers=workers, fail_fast=fail_fast, on_loan=on_loan)
        outcomes = _in_order(included, fresh, carried)
        finished = clock()
        portfolio_csv.write([o.row for o in outcomes], staging / "valuations.csv")
        write_text(staging / "validation.csv", validation_csv_text(outcomes))
        write_text(staging / "errors.log", errors_log_text(outcomes))
        sched = [r for o in outcomes for r in o.schedule_rows]
        if sched:  # only when a batch has loan terms: other batches keep their file set (plan 5.3)
            write_text(staging / "loan_schedules.csv", loan_stage.schedule_csv_text(sched))
        rm = run_manifest(env, outcomes, started, finished,
                          carried_curves=_previous_curves(out_dir) if carried else None)
        write_text(staging / "run_manifest.json", rm.model_dump_json(indent=2) + "\n")
        # only files of loans this run reports (with --fail-fast and workers, loans still in flight
        # when the batch stopped may have written bridge files; they are not part of the run)
        keep = {"valuations.csv", "validation.csv", "errors.log", "run_manifest.json"} | {f for o in outcomes for f in o.files}
        if sched:
            keep.add("loan_schedules.csv")
        for p in list(staging.rglob("*")):
            if p.is_file() and p.relative_to(staging).as_posix() not in keep:
                p.unlink()
        staged = sorted(p for p in staging.rglob("*") if p.is_file())
        recorded = [run_file(f"batches/{label}/output/{p.relative_to(staging).as_posix()}", file_sha256(p), p.stat().st_size)
                    for p in staged]
        old = swap_dir(staging, out_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    report = BatchReport(label, fresh, pinned.revision, seeded, out_dir, run_files=recorded,
                         aborted=fail_fast and len(fresh) < len(rows),
                         carried_failed=[o for o in outcomes if o.loan_id in carried and o.failed])
    try:
        report.run_id, report.run_key = register_run(db, env, outcomes, rm, recorded)
    except Exception as e:  # noqa: BLE001 - the new output must not stay unrecorded (S8)
        if old is not None:
            restore_dir(out_dir, old)
            kept = "the previous output is back in place"
        else:
            shutil.rmtree(out_dir, ignore_errors=True)
            kept = "no output was left behind"
        raise BatchError(f"registering the run in the store failed; {kept}: {e}") from e
    discard_dir(old)
    # the loan rows go in only once the run and its output are final, in one transaction (findings 8): a failure
    # here cannot undo the output, so it is reported as a run whose loan terms were not stored
    try:
        _store_loan_rows(db, env, outcomes)
    except Exception as e:  # noqa: BLE001 - the run is recorded; say which part is missing
        raise BatchError(f"the run is recorded and its output is in place, but its loan terms were not stored: {e}") from e
    return report


def _store_loan_rows(db: Database, env: BatchEnv, outcomes: Sequence[LoanOutcome]) -> None:
    """Terms and schedule of the loans this run valued, for the monitor's Loan tab (migration 13).  A loan valued
    without terms loses the rows an earlier run left (finding 8); a kept (carried) loan keeps the rows it had."""
    from avm.store.loan_records import store_loans

    records, forgets = [], []
    for o in outcomes:
        d = o.debt
        if d is None:
            # only a loan this run valued and that has no terms loses its stored terms; a loan that failed before the
            # loan stage (its valuation did not run) keeps the terms it had (2026-11-25 review)
            if not o.carried and o.status not in FAILED_STATUSES:
                forgets.append(o.row.loan_id)
            continue
        sch = d.schedule
        records.append(dict(
            loan_id=o.row.loan_id, debt_status=d.status.value, loan_input_hash=d.loan_input_hash,
            terms=d.inputs.terms.model_dump(mode="json") if d.inputs is not None else None,
            payment=sch.payment_amount if sch is not None else None, balloon=sch.balloon if sch is not None else None,
            maturity=sch.maturity_date.isoformat() if sch is not None else None,
            reviewed_by=_reviewer(d.inputs.terms)[0] if d.inputs is not None else None,
            reviewed_at=_reviewer(d.inputs.terms)[1] if d.inputs is not None else None,
            schedule=[{"k": p.k, "due": p.due_date.isoformat(), "accrual_start": p.accrual_start.isoformat(),
                       "accrual_end": p.accrual_end.isoformat(), "days": p.days, "rate": p.rate,
                       "begin": p.begin_balance, "interest": p.interest, "principal": p.principal,
                       "balloon": p.balloon, "payment": p.payment, "end": p.end_balance}
                      for p in (sch.periods if sch is not None else ())]))
    store_loans(db, env.label, records=records, forgets=forgets)


def _in_order(order: Sequence[str], fresh: Sequence[LoanOutcome], carried: dict[str, LoanOutcome]) -> list[LoanOutcome]:
    """Outcomes in loans.csv order: this run's loans, then the loans a partial run kept."""
    by_id = dict(carried)
    by_id.update({o.loan_id: o for o in fresh})
    return [by_id[lid] for lid in order if lid in by_id]


def _previous_outcomes(env: BatchEnv, prev: Path, keep: set[str],
                       included: set[str]) -> tuple[dict[str, LoanOutcome], list[str]]:
    """The loans of the existing output ``prev`` that a partial run keeps (``keep``), as outcomes, and the loans it must
    value again instead (``rerun``: a sign-off given since the output was written changes their gate to FINAL, and the
    carried bridge and workbook would still say NEEDS_REVIEW; 2026-11-25 review).

    Read from the files of ``prev`` (rows, flags, error records, bridge files), so they are written again
    exactly as before.  Raises ``BatchError`` when ``prev`` is missing or incomplete, holds other loans than
    ``included``, or was made under another library revision, NCREIF vintage, config, code version or
    batch run settings (``_vintages``).
    """
    if not keep:
        return {}, []
    if not (prev / "run_manifest.json").is_file():
        raise BatchError(f"--loans: there is no existing output in {prev} to keep the other loans from; "
                         "run the whole batch instead")
    try:
        old = RunManifest.model_validate_json((prev / "run_manifest.json").read_text(encoding="utf-8"))
        rows = {r["loan_id"]: r for r in portfolio_csv.read(prev / "valuations.csv")}
        flag_rows = portfolio_csv.read(prev / "validation.csv")
        err_lines = (prev / "errors.log").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as e:
        raise BatchError(f"cannot keep the other loans of {prev} ({e}); run the whole batch instead") from e
    vint = _vintages(env)
    changed = [f"{k} {old.reference_vintages.get(k)!r} -> {vint.get(k)!r}"
               for k in sorted(set(vint) | set(old.reference_vintages)) if old.reference_vintages.get(k) != vint.get(k)]
    if old.config_hash != ref_config.config_hash(env.cfg):
        changed.append("config (reference/config/avm.yaml)")
    if old.code_version != CODE_VERSION:
        changed.append(f"code version {old.code_version!r} -> {CODE_VERSION!r}")
    if old.code_hash != code_fingerprint():  # the version string alone does not change with the code (review)
        changed.append("code (avm source changed since the output was written)" if old.code_hash
                       else "code (the output predates the code fingerprint)")
    if changed:
        raise BatchError(f"{prev} was made under other settings ({'; '.join(changed)}); a partial run would mix "
                         "them, so run the whole batch instead")
    had = {rl.loan_id for rl in old.loans}
    if had != included:
        diff = [f"now included but not in it: {', '.join(sorted(included - had))}" if included - had else "",
                f"in it but no longer included: {', '.join(sorted(had - included))}" if had - included else ""]
        raise BatchError(f"{prev} does not hold the loans now included in loans.csv ("
                         f"{'; '.join(d for d in diff if d)}); run the whole batch instead")
    flags: dict[str, list[ValidationFlag]] = {}
    for r in flag_rows:
        f = ValidationFlag.model_validate({k: (r.get(k) or None) for k in VALIDATION_CSV_COLUMNS})
        flags.setdefault(f.loan_id, []).append(f)
    errors: dict[str, list[ErrorLogRecord]] = {}
    for line in err_lines:
        if line.strip():
            e = ErrorLogRecord.model_validate_json(line)
            errors.setdefault(e.loan_id, []).append(e)
    kept_schedule = _previous_schedule_rows(prev, keep)
    out: dict[str, LoanOutcome] = {}
    rerun: list[str] = []
    for rl in old.loans:
        if rl.loan_id not in keep:
            continue
        # a sign-off given since the output was written counts for the kept loan (2026-11-25 review): the same test as a
        # valued loan's (the legacy hash too).  Its gate would change to FINAL, which a carried output cannot show (its
        # bridge and workbook say NEEDS_REVIEW), so the loan is valued again in this run instead of carried
        if rl.review_status is ReviewGate.NEEDS_REVIEW and rl.input_hash:
            so = read_signoff(env.root / "properties" / rl.loan_id / REVIEW_SIGNOFF_NAME)
            if signoff_applies(so, rl.loan_id, rl.input_hash, rl.legacy_input_hash):
                rerun.append(rl.loan_id)
                continue
        if rl.loan_id not in rows:
            raise BatchError(f"{prev}/valuations.csv has no row for loan {rl.loan_id}; run the whole batch instead")
        row = ValuationRow.model_validate({k: v for k, v in rows[rl.loan_id].items() if v not in (None, "")})
        files = tuple(f for f in (f"bridge/{rl.loan_id}.json", f"bridge/{rl.loan_id}.xlsx",
                                  f"{ENGINE_INPUT_DIR}/{rl.loan_id}.json") if (prev / f).is_file())
        out[rl.loan_id] = LoanOutcome(rl.loan_id, rl.status, row, tuple(flags.get(rl.loan_id, ())), rl.input_hash,
                                      tuple(errors.get(rl.loan_id, ())), None, files, rl.engine_input_sha256,
                                      rl.review_status, rl.serious_flags, rl.review_signoff, rl.engine_input_redacted,
                                      loan_input_hash=rl.loan_input_hash, schedule_rows=kept_schedule.get(rl.loan_id, ()),
                                      carried=True, legacy_input_hash=rl.legacy_input_hash)
    return out, rerun


def _previous_schedule_rows(prev: Path, keep: set[str]) -> dict[str, tuple[dict[str, Any], ...]]:
    """The rows of ``loan_schedules.csv`` of the kept loans, as the text they were written with."""
    p = prev / "loan_schedules.csv"
    if not p.is_file():
        return {}
    out: dict[str, list[dict[str, Any]]] = {}
    with p.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r.get("loan_id") in keep:
                out.setdefault(r["loan_id"], []).append(dict(r))
    return {k: tuple(v) for k, v in out.items()}


def _check_carried_inputs(env: BatchEnv, loans: Sequence[LoanRow], carried: dict[str, LoanOutcome],
                          workers: int) -> None:
    """Refuse a partial run when a kept loan's input changed since its output was written (stale carry-forward).

    Each kept loan goes through stages a-d again (``process_loan`` without staging, as ``validate-batch``)
    and its ``input_hash`` is compared with the recorded one.  A loan recorded without a hash failed before
    its input was assembled; it is refused too if its input now assembles (it was fixed since).
    """
    with no_model_calls_on_this_thread():
        now = {o.loan_id: (o.input_hash, o.loan_input_hash) for o in run_loans(env, loans, None, workers=workers)}
    stale = sorted(lid for lid, o in carried.items() if now.get(lid, (None, None)) != (o.input_hash, o.loan_input_hash))
    if stale:
        raise BatchError(_stale_message(stale, carried, now))


def _stale_message(stale: Sequence[str], carried: dict[str, LoanOutcome],
                   now: dict[str, tuple[str | None, str | None]]) -> str:
    """Name what changed for each stale kept loan (review finding 10): a loan-terms change is not a property change."""
    what = []
    for lid in stale:
        new_in, new_loan = now.get(lid, (None, None))
        parts = []
        if new_in != carried[lid].input_hash:
            parts.append("input_hash: new rent roll, operations, property, overrides or assumptions?")
        if new_loan != carried[lid].loan_input_hash:
            parts.append("loan terms: the page or template terms or the rate curve changed")
        what.append(f"{lid} ({'; '.join(parts) or 'input not found'})")
    return (f"the input of {', '.join(what)} changed since the existing output was written; "
            "add it to --loans or run the whole batch")


@contextlib.contextmanager
def batch_lock(batch_dir: Path, label: str) -> Iterator[None]:
    """Exclusive, non-blocking lock on one batch label: a second run of the same label fails at once (S8).

    The lock is held on ``batches/{label}/.run.lock`` (``flock`` on POSIX, ``msvcrt.locking`` on Windows).
    The operating system releases it when the process exits, so a crash never leaves it held.
    """
    path = batch_dir / LOCK_NAME
    busy = BatchError(f"batch {label!r} is already being run by another process (lock {path}); "
                      "wait for it to finish, then retry")
    with path.open("a+") as fh:
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:  # pragma: no cover - Windows
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise busy from e
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def recover_output(root: Path | str, label: str, *, db: Database | None = None,
                   db_path: Path | str | None = None) -> str:
    """Repair an ``output/`` swap that a crash interrupted (S8). Returns ``atomic.recover_dir``'s result.

    Call while holding ``batch_lock``.  A swapped-in output counts as committed when its run is recorded
    in the store; otherwise the previous output is restored.
    """
    root = Path(root).resolve()
    check_label(label)
    out_dir = root / "batches" / label / "output"

    def committed(target: Path) -> bool:
        mf = target / "run_manifest.json"
        if not mf.is_file():
            return False
        store = db or open_db(root, db_path)
        with store.connect() as con:
            return con.execute("SELECT 1 FROM runs WHERE run_key = ?", (run_key(label, file_sha256(mf)),)).fetchone() is not None

    return recover_dir(out_dir, committed)


def _vintages(env: BatchEnv) -> dict[str, str]:
    vint = {
        "ncreif": env.manifest.ncreif_vintage,
        "assumptions_revision": str(env.library.revision),
        "assumptions_sha256": env.library.csv_sha256,
        # batch run settings: a partial run refuses to mix outputs made under different ones
        "as_of": env.run_as_of.isoformat(),
        "frequency": env.manifest.frequency.value,
        "hold_years": str(env.manifest.hold_years),
        "discount_timing": env.manifest.discount_timing.value,
        **dict(env.source.vintages if env.source else ()),
    }
    if env.manifest.assumptions_as_of is not None:
        vint["assumptions_as_of"] = env.manifest.assumptions_as_of.isoformat()
    if env.manifest.recoveries_t12_ratio:  # run setting (2026-11-23); absent = modeled, as every earlier run
        vint["recovery_mode"] = "t12_ratio"
    x = env.cfg.hold_extension_noi_drop
    if x is not None:  # run setting (2026-11-24); absent = no hold extension, as every earlier run
        vint["hold_extension_noi_drop"] = f"{x:g}"
    return vint


def register_run(db: Database, env: BatchEnv, outcomes: Sequence[LoanOutcome], rm: RunManifest,
                 recorded: Sequence[RunFile]) -> tuple[int, str]:
    """Register the run with its recorded library revision and output files.

    ``run_key`` is ``{label}:{sha256 of run_manifest.json}``, the same key
    ``avm.store.sync`` derives from the files, so a later sync is a no-op.
    """
    by_path = {rf.path: rf for rf in recorded}
    base = f"batches/{env.label}/output"
    mf, vf, ff = by_path[f"{base}/run_manifest.json"], by_path[f"{base}/valuations.csv"], by_path[f"{base}/validation.csv"]
    key = run_key(env.label, mf.sha256)
    reg = RegistryRepo(db)
    bm = env.batch_dir / "manifest.yaml"
    from_file = env.source is None and bm.exists()
    reg.upsert_batch(env.label, as_of=env.manifest.as_of.isoformat(),
                     manifest_path=f"batches/{env.label}/manifest.yaml" if from_file else None,
                     manifest_sha256=file_sha256(bm) if from_file else None)
    run_id, _ = reg.register_run(
        env.label, key, valuations=[o.row for o in outcomes], flags=_store_flags(outcomes),
        started_at=rm.started_at.isoformat(), finished_at=rm.finished_at.isoformat() if rm.finished_at else None,
        code_version=rm.code_version, config_hash=rm.config_hash,
        counts={s.value: n for s, n in rm.counts.items()},
        library_revision=env.library.revision, library_revision_source="manifest",
        files=RunFiles(mf.path, mf.sha256, vf.path, vf.sha256, ff.path, ff.sha256),
        batch_as_of=env.manifest.as_of.isoformat(), run_files=recorded,
    )
    return run_id, key


def _prepare(root: Path | str, label: str, loans: Sequence[str] | None, db: Database | None,
             db_path: Path | str | None, revision: int | None, started: datetime, *, as_of: date | None = None,
             source: BatchSource | None = None) -> tuple[BatchEnv, list[LoanRow], Database, bool]:
    """Load the batch inputs, then open the store and pin the library. Every failure is a ``BatchError``.

    The database is opened only after the manifest and loans.csv load, so a
    wrong ``--data-root`` does not create an ``app.sqlite`` there.
    """
    root = Path(root).resolve()
    check_label(label)
    manifest = source.manifest if source is not None else load_manifest(root, label)
    rows = select_loans(batch_loans(root, label, source), loans)
    try:
        cfg = load_config(root)
    except Exception as e:  # noqa: BLE001 - malformed avm.yaml of any kind is batch-level
        raise BatchError(f"reference/config/avm.yaml: {e}") from e
    if db is None:
        try:
            db = open_db(root, db_path)
        except Exception as e:  # noqa: BLE001 - synced folder, locked or unreadable database
            raise BatchError(f"cannot open the app store: {e}") from e
    pinned, catalog, seeded = pin_library(db, root, revision)
    env = resolve_benchmark(resolve_rent_index(BatchEnv(root, label, manifest, cfg, catalog, pinned, started, as_of, source)))
    return env, env.with_as_of(rows), db, seeded


def validate_batch(root: Path | str, label: str, *, db: Database | None = None, db_path: Path | str | None = None,
                   library_revision: int | None = None, loans: Sequence[str] | None = None,
                   out: Path | None = None) -> tuple[Path, list[LoanOutcome], int]:
    """``avm validate-batch``: stages a-d; writes only ``validation.csv`` (atomically). No run is registered.

    The file goes to ``batches/{label}/validation/validation.csv`` (or ``out``),
    never into ``output/``, so a validation pass cannot alter the files a
    registered run produced. Returns ``(path, outcomes, library_revision)``.
    """
    env, rows, db, _ = _prepare(root, label, loans, db, db_path, library_revision, datetime.now(UTC))
    with no_model_calls_on_this_thread():
        outcomes = run_loans(env, rows, None)
    target = out or (env.batch_dir / "validation" / "validation.csv")
    write_text(target, validation_csv_text(outcomes))
    return target, outcomes, env.library.revision


def value_one(root: Path | str, label: str, loan_id: str, *, db: Database | None = None,
              db_path: Path | str | None = None, library_revision: int | None = None,
              out_dir: Path | None = None, as_of: date | None = None,
              source: BatchSource | None = None,
              market_rent_from_appraisal: bool | None = None,
              leasing_terms_from_appraisal: bool | None = None,
              mla_mode: str | None = None, cap_noi_source: str | None = None) -> tuple[LoanOutcome, int]:
    """``avm value-loan``: one loan through stages a-f. Bridge files go to ``out_dir`` when given.

    ``market_rent_from_appraisal``: this run's indexed appraisal market rent toggle (the Value a Loan page); ``None``
    keeps the batch's value (or the Config default). It changes this run only, never the batch's manifest."""
    env, rows, db, _ = _prepare(root, label, [loan_id], db, db_path, library_revision, datetime.now(UTC), as_of=as_of,
                                source=source)
    run_update: dict[str, Any] = {}
    if market_rent_from_appraisal is not None:
        run_update["market_rent_from_appraisal"] = market_rent_from_appraisal
    if leasing_terms_from_appraisal is not None:
        run_update["leasing_terms_from_appraisal"] = leasing_terms_from_appraisal
    if mla_mode is not None:
        run_update["mla_mode"] = mla_mode
    if cap_noi_source is not None:
        run_update["cap_noi_source"] = cap_noi_source
    if run_update:  # this run's settings only (2026-11-26): the batch's manifest is not changed
        env = replace(env, manifest=env.manifest.model_copy(update=run_update))
    if market_rent_from_appraisal is not None:
        env = resolve_rent_index(env)  # the run's toggle may turn the index on, so its vintage is read for this run
    (loan,) = rows
    pinned = env.library
    with no_model_calls_on_this_thread():
        if out_dir is None:
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "bridge").mkdir()
                o = process_loan(env, Resources.build(env), loan, Path(tmp))
        else:
            (out_dir / "bridge").mkdir(parents=True, exist_ok=True)
            o = process_loan(env, Resources.build(env), loan, out_dir)
    return o, pinned.revision


def outcome_summary(o: LoanOutcome) -> dict[str, Any]:
    r = o.row
    return {"loan_id": o.loan_id, "status": o.status.value, "value_reconciled": r.value_reconciled,
            "n_fail": r.n_fail, "n_warn": r.n_warn,
            "input_hash": o.input_hash, "errors": [e.message for e in o.errors],
            "review_status": o.review_status.value if o.review_status else None,
            "serious_flags": [f.model_dump(mode="json", exclude_none=True) for f in o.serious_flags],
            **({"mla_mode_crosscheck": o.mla_mode_crosscheck} if o.mla_mode_crosscheck else {})}


__all__ = [
    "BatchEnv",
    "approve_review",
    "load_engine_input",
    "write_engine_input",
    "BatchError",
    "BatchReport",
    "LoanOutcome",
    "Resources",
    "locate_files",
    "open_db",
    "outcome_summary",
    "pin_library",
    "process_loan",
    "register_run",
    "run_batch",
    "run_loans",
    "validate_batch",
    "value_one",
]
