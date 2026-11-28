"""Appraisal market rent, grown to the analysis start by the uploaded rent growth index (plan 3, P3; unit kernels P4).

Toggle on (``market_rent.from_appraisal`` in Config, or the batch's ``market_rent_from_appraisal``): for each unit type,
the appraisal's market rent (the MLA read, else the reviewed extract's ``market_rent``) is grown from its date of value
to the analysis start by ``avm.reference.rent_index.growth_factor`` (type x CBSA, quarterly growth).  The result beats
the library row for that unit type.  Every reason a figure is not used is a warning (V-IN-51..53); nothing blocks.

Two reads feed this module and neither is run here: ``appraisal_mla.json`` (the MLA read, as on disk) and the
extract.  An appraisal with no MLA file falls back with a warning (plan 3.1).  No network, no model call.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from avm.contracts import MarketRentBasis
from avm.contracts.inputs import BasisFlag, MarketRentStep
from avm.contracts.config import MarketRentSettings
from avm.contracts.periods import add_months
from avm.reference import rent_index as ri

PER_SF_YEAR = "usd_psf_year"
PER_SF_MONTH = "usd_psf_month"
PER_UNIT_MONTH = "usd_unit_month"
PER_UNIT_YEAR = "usd_unit_year"
RESIDENTIAL = "residential"
NON_LEASED_SPACE_TYPES = frozenset({"", "property", RESIDENTIAL})
"""MLA ``space_type`` values that are not a leased space type (plan 3.2)."""
MLA_SAME_TYPE_TOLERANCE = 0.10
"""Several MLA columns map to one space type and carry no area: the warning names the spread when they are further apart
than this share (the simple average is used either way, 2026-11-26)."""

PROPERTY_AVERAGE_KEY = "__property__"
"""The key of the property-wide appraisal market rent in ``mla_market_rents`` (no space type is named this): the
whole-property figure the MLA read prints, else the average of the leased space types."""
NARROWER_SCOPES = frozenset({"suite", "tenant", "floor", "size_band", "retail_role"})
"""MLA profile scopes narrower than a space type (``avm.contracts.prepare.MlaScope``)."""
PROPERTY_SPACE_TYPE = "property"
"""MetIQ's ``space_type`` for a whole-property assumption (``mla.to_entries``: a profile of scope ``property``)."""
FLAG_NOT_USED = "V-IN-51"
FLAG_SERIES = "V-IN-52"
FLAG_FACTOR = "V-IN-53"


@dataclass(frozen=True)
class AppraisalRent:
    """One appraisal market rent: the figure in the unit the engine reads (annual per SF for a leased type, monthly per
    unit for a unit kernel), with where it came from."""

    value: float
    unit: str
    label: str
    locator: str | None
    raw_text: str | None
    how: str
    """How it was formed (``"MLA column"``, ``"area-weighted average of 2 columns"``, ...)."""
    average: bool = False
    """An appraisal average (several columns, or the property-wide average): grown by the LIBRARY market rent growth,
    not the rent index (user rule, 2026-11-26)."""


@dataclass(frozen=True)
class IndexedRents:
    """Result for one loan: the used figures by unit type, and the V-IN-51..53 messages."""

    values: dict[str, tuple[float, str, MarketRentBasis]] = field(default_factory=dict)
    """unit type -> (market rent in the engine's unit, unit, basis)."""
    flags: tuple[BasisFlag, ...] = ()
    """(rule code, unit type, message, source file) per unit type or series; all warnings."""


def _num(text: Any) -> float | None:
    if isinstance(text, bool) or text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return None


def _page(e: Mapping[str, Any]) -> str | None:
    p = e.get("page")
    return f"page {p}" if p not in (None, "") else None


def _to_engine_unit(value: float, unit: str, *, unit_kernel: bool) -> tuple[float, str] | None:
    """Convert a printed MLA figure to the engine's unit, or ``None`` when the unit does not fit the quantity."""
    if unit_kernel:
        if unit == PER_UNIT_MONTH:
            return value, PER_UNIT_MONTH
        if unit == PER_UNIT_YEAR:
            return value / 12.0, PER_UNIT_MONTH
        return None
    if unit == PER_SF_YEAR:
        return value, PER_SF_YEAR
    if unit == PER_SF_MONTH:
        return value * 12.0, PER_SF_YEAR
    return None


def mla_market_rents(entries: Sequence[Mapping[str, Any]], *, unit_kernel: bool, quantity_basis: str = "sf"
                     ) -> tuple[dict[str, AppraisalRent], list[tuple[str, str]]]:
    """The MLA read's ``market_rent`` figures by key, with the reasons any were not used.

    Leased kernels key on MetIQ's ``space_type`` (the join the structures already use, ``assemble.py``).  Unit kernels
    key on the label, normalised like the rent roll's unit types (``collateral._unit_type_key``), and only for
    ``residential`` entries.  No code reads a printed label to classify a space type.

    A ``market_rent`` of space type ``property`` (the whole property) is stored under ``PROPERTY_AVERAGE_KEY`` when it
    is one positive figure; it wins over the computed average of the leased types.  A blank space type is skipped.
    A range is never one figure: a term with no number, or several different whole-property figures, is a warning
    keyed on ``PROPERTY_AVERAGE_KEY`` and is not used.
    """
    from avm.ingest.collateral import _unit_type_key

    areas: dict[tuple[str, str], float] = {}
    rents: dict[str, list[Mapping[str, Any]]] = {}
    warns: list[tuple[str, str]] = []
    prop_rents: list[Mapping[str, Any]] = []
    for e in entries:
        st = e.get("space_type") or ""
        label = e.get("space_type_label") or st
        if unit_kernel and st != RESIDENTIAL:
            continue
        if not unit_kernel and st == PROPERTY_SPACE_TYPE:
            # a whole-property market rent (2026-11-27): kept for the property-wide key; its other terms (general
            # vacancy ...) are not rents.  Keyed on MetIQ's space type only, never on the printed label.
            if e.get("name") == "market_rent":
                prop_rents.append(e)
            continue
        if not unit_kernel and st in NON_LEASED_SPACE_TYPES:
            continue
        key = _unit_type_key(label) if unit_kernel else st
        if e.get("name") == "area_sf":
            a = _num(e.get("value"))
            if a is not None and a > 0:
                areas[(key, label)] = a
        elif e.get("name") == "market_rent":
            rents.setdefault(key, []).append(e)

    # a space type with a rent stated for the space type itself: the rents of its narrower scopes (a suite, tenant,
    # floor, size band or retail role) belong to their own suites and stay out of the space type's figure (2026-11-27)
    if not unit_kernel:
        for key, group in list(rents.items()):
            if any(e.get("scope") == "space_type" for e in group):
                rents[key] = [e for e in group if e.get("scope") not in NARROWER_SCOPES]
                narrow = {e.get("space_type_label") or key for e in group if e.get("scope") in NARROWER_SCOPES}
                areas = {k: a for k, a in areas.items() if not (k[0] == key and k[1] in narrow)}
    out: dict[str, AppraisalRent] = {}
    wanted_units = (PER_UNIT_MONTH, PER_UNIT_YEAR) if unit_kernel else (PER_SF_YEAR, PER_SF_MONTH)
    if not unit_kernel and quantity_basis != "sf":
        wanted_units = ()  # a data center priced per kW: no printed MLA unit fits (plan 3.2)
    for key, group in rents.items():
        conv: list[tuple[float, str, str, Mapping[str, Any]]] = []
        for e in group:
            label = e.get("space_type_label") or e.get("space_type") or ""
            v = _num(e.get("value"))
            unit = e.get("unit") or ""
            if unit not in wanted_units or v is None or v <= 0:
                warns.append((key, f"appraisal market rent for {label or key} not used: "
                                   f"{'unit ' + repr(unit) if unit not in wanted_units else 'no positive figure'} "
                                   f"(printed {e.get('value')!r})"))
                continue
            c = _to_engine_unit(v, unit, unit_kernel=unit_kernel)
            if c is None:
                warns.append((key, f"appraisal market rent for {label or key} not used: unit {unit!r} does not fit"))
                continue
            conv.append((c[0], c[1], label, e))
        if not conv:
            continue
        if len(conv) == 1:
            val, unit_out, label, e = conv[0]
            out[key] = AppraisalRent(val, unit_out, label, _page(e), e.get("quote"), "MLA column")
            continue
        labels = [c[2] for c in conv]
        weights = [areas.get((key, lb)) for lb in labels]
        if all(w is not None for w in weights):
            tot = sum(weights)  # type: ignore[arg-type]
            val = sum(c[0] * w for c, w in zip(conv, weights)) / tot  # type: ignore[operator]
            how = f"area-weighted average of {len(conv)} columns"
        else:
            # 2026-11-26 (user): the appraisal average for the space type, never dropped as ambiguous
            vals = [c[0] for c in conv]
            val = sum(vals) / len(vals)
            how = f"simple average of {len(conv)} columns (no areas printed)"
            lo, hi = min(vals), max(vals)
            spread = f"; figures range {lo:,.2f} to {hi:,.2f}" if hi > 0 and (hi - lo) / hi > MLA_SAME_TYPE_TOLERANCE \
                else ""
            warns.append((key, f"appraisal average used for {key}: {len(conv)} appraisal market rent columns, no areas "
                               f"printed: simple average{spread}"))
        first = conv[0][3]
        out[key] = AppraisalRent(val, conv[0][1], " / ".join(labels), _page(first), first.get("quote"), how,
                                 average=True)
    # the property-wide average of the leased figures (every space type with one; area-weighted when all have areas)
    if not unit_kernel and out:
        keys = [k for k in out if k != PROPERTY_AVERAGE_KEY]
        if keys:
            w = {k: sum(a for (kk, _lb), a in areas.items() if kk == k) for k in keys}
            if all(w[k] > 0 for k in keys):
                val = sum(out[k].value * w[k] for k in keys) / sum(w[k] for k in keys)
                how = f"area-weighted property average of {len(keys)} space types"
            else:
                val = sum(out[k].value for k in keys) / len(keys)
                how = f"simple property average of {len(keys)} space types"
            out[PROPERTY_AVERAGE_KEY] = AppraisalRent(val, PER_SF_YEAR, "property average", None, None, how,
                                                      average=True)
    # the whole-property market rent as printed (2026-11-27, user): one figure wins over the computed average.  A range
    # is never turned into one figure: several different figures are named and none is used.
    if prop_rents:
        printed: list[tuple[float, Mapping[str, Any]]] = []
        left_out: list[str] = []
        for e in prop_rents:
            v = _num(e.get("value"))
            unit = e.get("unit") or ""
            c = _to_engine_unit(v, unit, unit_kernel=False) if unit in wanted_units and v is not None and v > 0 else None
            if c is None:
                left_out.append(f"{'unit ' + repr(unit) if unit not in wanted_units else 'no single positive figure'} "
                                f"(printed {e.get('value') if e.get('value') is not None else e.get('text')!r})")
                continue
            printed.append((c[0], e))
        figures = sorted({v for v, _e in printed})
        if len(figures) == 1:
            val, e = printed[0]
            out[PROPERTY_AVERAGE_KEY] = AppraisalRent(val, PER_SF_YEAR, e.get("space_type_label") or "property",
                                                      _page(e), e.get("quote"),
                                                      "whole-property market rent as printed", average=True)
            warns.extend((PROPERTY_AVERAGE_KEY, f"a whole-property market rent entry is left out: {why}; the single "
                          f"printed figure {val:,.2f} is the one used") for why in left_out)
        else:
            warns.extend((PROPERTY_AVERAGE_KEY, f"whole-property market rent not used: {why}; the next source applies")
                         for why in left_out)
            if figures:
                warns.append((PROPERTY_AVERAGE_KEY, f"whole-property market rent not used: {len(figures)} different "
                              f"figures printed ({figures[0]:,.2f} to {figures[-1]:,.2f}); a range is not one figure; "
                              "the next source applies"))
    return out, warns


def extract_market_rents(rents: Iterable[Any], *, unit_kernel: bool, quantity_basis: str = "sf"
                         ) -> dict[str, AppraisalRent]:
    """The reviewed extract's ``market_rent`` entries (loan packages, reviewer entries; plan 3.1), keyed by the model's
    unit type, in the engine's unit.  Leased types key on the exact unit type; unit kernels key on the normalised label
    (``collateral._unit_type_key``), the same key the MLA read uses (2026-11-25 review)."""
    from avm.ingest.collateral import _unit_type_key

    out: dict[str, AppraisalRent] = {}
    for e in rents:
        s = e.rent
        if s is None or s.value is None or s.value <= 0:
            continue
        if unit_kernel:
            if s.unit == PER_UNIT_MONTH:
                val, unit = s.value, PER_UNIT_MONTH
            elif s.unit == PER_UNIT_YEAR:
                val, unit = s.value / 12.0, PER_UNIT_MONTH
            else:
                continue
        else:
            if quantity_basis != "sf":
                continue
            if s.unit == PER_SF_YEAR:
                val, unit = s.value, PER_SF_YEAR
            elif s.unit == PER_SF_MONTH:
                val, unit = s.value * 12.0, PER_SF_YEAR
            else:
                continue
        prov = s.prov
        key = _unit_type_key(e.unit_type) if unit_kernel else e.unit_type
        out[key] = AppraisalRent(val, unit, e.unit_type, prov.locator if prov is not None else None,
                                 prov.raw_text if prov is not None else None, "reviewed extract")
    return out


def _extract_gate(*, has_extract: bool, extract_reviewed: bool, d0: date | None, as_of: date,
                  settings: MarketRentSettings, extract_source: str | None) -> tuple[str, str | None] | None:
    """Why the appraisal extract cannot feed a figure: ``(reason, source)``, or ``None`` when it can."""
    if not has_extract or d0 is None:
        return "no appraisal extract on file", extract_source
    if not extract_reviewed:
        return "the appraisal extract is not reviewed (an unreviewed extract feeds nothing)", extract_source
    if add_months(d0, 12 * settings.max_appraisal_age_years) < as_of:
        return (f"the appraisal is older than {settings.max_appraisal_age_years} years "
                f"(date of value {d0.isoformat()})"), extract_source
    return None


def indexed_market_rents(*, units: Sequence[str], rents_by_unit: Mapping[str, AppraisalRent],
                         mla_file_present: bool, extract_reviewed: bool, has_extract: bool,
                         d0: date | None, as_of: date, analysis_start: date, property_type: str,
                         cbsa_code: str | None, vintage: ri.RentIndexVintage | None,
                         extension_rate: float | None, settings: MarketRentSettings,
                         unit_kernel: bool, vintage_error: str | None = None,
                         reported_units: Collection[str] = (), extract_source: str | None = None,
                         mla_source: str | None = None, index_source: str | None = None,
                         library_growth: Callable[[date, date], float] | None = None,
                         memo_base: bool = False) -> IndexedRents:
    """The appraisal figure, grown to ``analysis_start`` for each unit type that has one (plan 3.3-3.6).

    A unit type with no appraisal figure gets a V-IN-51 naming why (no column or label match), when the loan has an MLA
    read; a loan with no MLA read gets no message at all (the toggle is irrelevant to it), unless ``reported_units``
    already carries the MLA read's own warning.  A unit type with a figure is
    used only when every condition holds; otherwise it gets a V-IN-51 warning naming the reason and the next source
    applies.  A date of value after the analysis start is never grown: the figure is used unadjusted (factor 1.0) with a
    V-IN-51 warning (2026-11-25 review).  V-IN-52 names an extension past the series; V-IN-53 names a factor outside the
    band or an appraisal older than the warning age (the figure is still used).  ``vintage_error`` is a pinned vintage
    that is not on file (named, never raised).  Each message is tagged with its unit type (``BasisFlag.unit``), so the
    assembler can drop the messages about a unit whose market rent is the rent roll's (plan 3.9).

    ``memo_base`` (2026-11-27, user): the loan has no appraisal and ``d0`` is the final transaction memo's date.  An
    appraisal average (the memo's whole-property market rent among them) is then grown from that date by the library
    market rent growth; the appraisal extract's gates do not apply to it, the age gate does.  With no memo date
    (``d0`` None) the average is not used, as before.  A space type's own figure is grown the same way then (there is
    no appraisal extract for the rent index path to rest on).
    """
    flags: list[BasisFlag] = []
    values: dict[str, tuple[float, str, MarketRentBasis]] = {}
    if library_growth is not None:  # appraisal averages grow by the LIBRARY market rent growth (user rule 2026-11-26)
        # with the memo's date as the base (no appraisal) every figure is grown as an average is (2026-11-27)
        memo_dated = memo_base and d0 is not None
        avg_units = [u for u in units if u in rents_by_unit and (rents_by_unit[u].average or memo_dated)]
        if avg_units:
            base_unit = PER_UNIT_MONTH if unit_kernel else PER_SF_YEAR
            # the same extract gates as a figure grown by the index (2026-11-26 review): an unreviewed, missing or
            # too-old extract gives V-IN-51 with its reason, and the library rent applies
            if memo_base and d0 is not None:
                gate = ((f"the final transaction memo is older than {settings.max_appraisal_age_years} years "
                         f"(memo date {d0.isoformat()})", mla_source)
                        if add_months(d0, 12 * settings.max_appraisal_age_years) < as_of else None)
            else:
                gate = _extract_gate(has_extract=has_extract, extract_reviewed=extract_reviewed, d0=d0, as_of=as_of,
                                     settings=settings, extract_source=extract_source)
            based = "; base date: the final transaction memo's date" if memo_base and d0 is not None else ""
            for u in avg_units:
                r = rents_by_unit[u]
                if d0 is None:  # no date of value: the average cannot be grown (the reason it has always had)
                    flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal average not used: no date of value",
                                           extract_source))
                    continue
                if gate is not None:
                    flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal average not used: {gate[0]}; the next "
                                                             "source applies", gate[1]))
                    continue
                assert d0 is not None
                g = 1.0 if d0 > analysis_start else library_growth(d0, analysis_start)
                values[u] = (r.value * g, base_unit, MarketRentBasis(
                    base_value=r.value, base_unit=base_unit, base_date=d0, growth_to=analysis_start,
                    growth_factor=round(g, 6), series_source="library market_rent_growth", cut="library market rent growth",
                    locator=r.locator, raw_text=r.raw_text, mla_label=r.label, property_type=property_type,
                    unadjusted_reason=("date of value after the analysis start; not grown" if d0 > analysis_start
                                       else None)))
                flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal average used ({r.how}); grown x{g:.6f} by the "
                                                         f"library market rent growth{based}", mla_source))
            rest = [u for u in units if u not in avg_units]
            if rest:
                sub = indexed_market_rents(
                    units=rest, rents_by_unit=rents_by_unit, mla_file_present=mla_file_present,
                    extract_reviewed=extract_reviewed, has_extract=has_extract, d0=d0, as_of=as_of,
                    analysis_start=analysis_start, property_type=property_type, cbsa_code=cbsa_code, vintage=vintage,
                    extension_rate=extension_rate, settings=settings, unit_kernel=unit_kernel,
                    vintage_error=vintage_error, reported_units=reported_units, extract_source=extract_source,
                    mla_source=mla_source, index_source=index_source)
                values.update(sub.values)
                flags.extend(sub.flags)
            return IndexedRents(values, tuple(flags))
    for u in units:
        # no MLA read on this loan's appraisal: the toggle does not touch the loan (no message, input hash unchanged;
        # 2026-11-25 narrowing).  Only a loan with an MLA read names the unit types that have no figure in it.
        if u in rents_by_unit or u in reported_units or not mla_file_present:
            continue
        flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal market rent not used: no MLA column or extract figure "
                                                 "matches this unit type; the next source applies", mla_source))
    candidates = [u for u in units if u in rents_by_unit]
    if not candidates:
        return IndexedRents({}, tuple(flags))
    units = candidates
    reason: str | None = None
    where: str | None = None
    if vintage_error is not None:
        reason, where = f"rent growth index not used: {vintage_error}", index_source
    elif (gate := _extract_gate(has_extract=has_extract, extract_reviewed=extract_reviewed, d0=d0, as_of=as_of,
                                settings=settings, extract_source=extract_source)) is not None:
        reason, where = gate
    elif vintage is None:
        reason, where = "no rent growth index on file", index_source
    if reason is not None:
        for u in units:
            flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal market rent not used: {reason}; the next source "
                                                     "applies", where))
        return IndexedRents({}, tuple(flags))
    assert d0 is not None
    base_unit = PER_UNIT_MONTH if unit_kernel else PER_SF_YEAR
    if d0 > analysis_start:  # the appraisal is dated after the analysis start: nothing to grow, so nothing is grown
        for u in units:
            r = rents_by_unit[u]
            flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal market rent used unadjusted: date of value after "
                                                     f"analysis start; not grown ({d0.isoformat()} is after "
                                                     f"{analysis_start.isoformat()})", extract_source))
            basis = MarketRentBasis(
                base_value=r.value, base_unit=base_unit, base_date=d0, growth_to=analysis_start, growth_factor=1.0,
                series_source="none", cut="date of value after the analysis start; not grown", last_quarter=None,
                extension_months=0.0, extension_rate=None, locator=r.locator, raw_text=r.raw_text, mla_label=r.label,
                property_type=property_type, unadjusted_reason=f"date of value {d0.isoformat()} is after the analysis "
                                                                 f"start {analysis_start.isoformat()}; not grown")
            values[u] = (r.value, base_unit, basis)
        return IndexedRents(values, tuple(flags))
    for u in units:
        r = rents_by_unit[u]
        g = ri.growth_factor(vintage, property_type, cbsa_code, d0, analysis_start, extension_rate=extension_rate,
                             max_extension_quarters=settings.max_extension_quarters,
                             factor_band=tuple(settings.factor_band))
        if g.factor is None or g.factor_exact is None:
            why = "; ".join(g.warnings) or "no rent growth series covers this property type and CBSA"
            flags.append(BasisFlag(FLAG_NOT_USED, u, f"{u}: appraisal market rent not used: {why}; the next source "
                                                     "applies", index_source))
            continue
        if (as_of - d0).days > 365 * settings.warn_appraisal_age_years:
            flags.append(BasisFlag(FLAG_FACTOR, u, f"{u}: the appraisal's date of value {d0.isoformat()} is more than "
                                                   f"{settings.warn_appraisal_age_years} years before the as-of date: "
                                                   "used anyway", extract_source))
        if g.extended_quarters > 0 or g.extension_months > 0:
            flags.append(BasisFlag(FLAG_SERIES, u, f"{u}: {g.cut} ends {ri._q(g.series_last_quarter)} before the analysis "
                                                   f"start {analysis_start.isoformat()}: {g.extension_months:.1f} months "
                                                   f"extended at {(g.extension_rate or 0.0):.2%} a year", index_source))
        lo, hi = settings.factor_band
        if not lo <= g.factor <= hi:
            flags.append(BasisFlag(FLAG_FACTOR, u, f"{u}: growth factor {g.factor:.6f} is outside the band {lo:.2f} to "
                                                   f"{hi:.2f}: used anyway", index_source))
        basis = MarketRentBasis(
            base_value=r.value, base_unit=base_unit, base_date=d0, growth_to=analysis_start, growth_factor=g.factor,
            series_source=g.source or ri.UPLOAD_SOURCE, cut=g.cut or "", last_quarter=g.last_quarter,
            extension_months=round(g.extension_months, 2), extension_rate=g.extension_rate, locator=r.locator,
            raw_text=r.raw_text, mla_label=r.label, property_type=property_type,
            rent_index_vintage=vintage.meta.vintage if vintage is not None else None,
            rent_index_level=g.level, rent_index_geo=g.geo_code,
            steps=tuple(MarketRentStep(quarter=s.quarter, kind=s.kind, rate=s.rate, start=s.start, end_excl=s.end_excl,
                                       days_in_window=s.days, period_days=s.period_days) for s in g.steps))
        values[u] = (r.value * g.factor, base_unit, basis)
    return IndexedRents(values, tuple(flags))


def indexed_source_note(basis: MarketRentBasis) -> str:
    """One line for the unit mix note and the workbook (plan 3.10)."""
    return (f"appraisal {basis.base_value:,.2f} {basis.base_unit} dated {basis.base_date.isoformat()}, grown x"
            f"{basis.growth_factor:.6f} to {basis.growth_to.isoformat()} ({basis.cut})")


__all__ = [
    "AppraisalRent", "BasisFlag", "FLAG_FACTOR", "FLAG_NOT_USED", "FLAG_SERIES", "IndexedRents", "extract_market_rents",
    "indexed_market_rents", "indexed_source_note", "mla_market_rents",
]
