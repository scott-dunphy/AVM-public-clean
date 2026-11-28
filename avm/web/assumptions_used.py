"""What a single-loan valuation used (2026-11-24, user): the property type and subtype, the CBSA code and name, the
run settings, and every assumption with its value, unit and source.  Read from the ``EngineResult``; nothing is
recomputed."""

from __future__ import annotations

from typing import Any

from avm.contracts import EngineResult, GrowthSchedule, PropertyType, Sourced, SourceType
from avm.reporting.rent_source import is_memo_derived


def _row(field: str, s: Sourced, unit_type: str | None = None, year: int | None = None) -> dict[str, Any]:
    p = s.prov
    return {"field": field, "unit_type": unit_type, "year": year, "value": s.value, "unit": s.unit,
            "source": p.source_type.value, "level": p.resolution_level, "locator": p.locator or p.source_file}


def _walk(name: str, v: Any, unit_type: str | None, out: list[dict[str, Any]]) -> None:
    if v is None:
        return
    if isinstance(v, Sourced):
        out.append(_row(name, v, unit_type))
    elif isinstance(v, GrowthSchedule):
        for y, s in enumerate(v.rates, 1):
            out.append(_row(name, s, unit_type, y))


def assumption_rows(res: EngineResult) -> list[dict[str, Any]]:
    """Every assumption the run used: scalars, growth schedules by year, leasing terms by unit type, extras."""
    a = res.inputs.assumptions
    out: list[dict[str, Any]] = []
    for name in type(a).model_fields:
        if name in ("unit_types", "unit_market_rent", "extra", "resolved"):
            continue
        _walk(name, getattr(a, name), None, out)
    mf = res.inputs.property.property_type == PropertyType.MULTIFAMILY
    for u, uta in a.unit_types.items():
        for name in type(uta).model_fields:
            if name == "unit_type":
                continue
            v = getattr(uta, name)
            if mf and name == "market_rent" and isinstance(v, Sourced) and v.prov.source_type is SourceType.OVERRIDE:
                # multifamily market rent has no override layer (user, 2026-11-25): shown as not used, no figure
                out.append({"field": "market_rent (override not used: multifamily uses rent roll or library)", "unit_type": u,
                            "year": None, "value": None, "unit": v.unit, "source": SourceType.OVERRIDE.value, "level": None,
                            "locator": v.prov.locator or v.prov.source_file})
                continue
            _walk(name, v, u, out)
    for u, s in a.unit_market_rent.items():
        if a.unit_types.get(u) is None or a.unit_types[u].market_rent is None:
            out.append(_row("market_rent", s, u))
    for name, s in a.extra.items():
        out.append(_row(name, s, None))
    # indexed appraisal market rent (plan 3.10, P3): the source, the appraisal figure, its date and the growth factor
    for u, b in a.market_rent_basis.items():
        mr = a.unit_types.get(u).market_rent if a.unit_types.get(u) is not None else None
        memo = mr is not None and is_memo_derived(mr.prov.derived_from)  # the FTM, not the appraisal (2026-11-27)
        out.append({"field": "market_rent source: " + ("final transaction memo" if memo else "appraisal")
                    + " grown by the rent index", "unit_type": u, "year": None,
                    "value": b.base_value, "unit": b.base_unit, "source": "appraisal_indexed", "level": None,
                    "locator": " ".join(x for x in (b.mla_label, b.locator) if x),
                    "note": f"date of value {b.base_date.isoformat()}; growth factor {b.growth_factor:.6f} to "
                            f"{b.growth_to.isoformat()}; {b.cut}"})
    # the market rent each unit type was valued at, and where it came from (plan P1, 2026-11-25); the unit mix is what
    # the engine reads, so it can differ from unit_types / unit_market_rent (a roll figure or an override)
    for u in res.inputs.unit_mix:
        if u.market_source is not None:
            out.append({"field": "market_rent used (unit mix)", "unit_type": u.unit_type, "year": None, "value": u.market_monthly,
                        "unit": "usd_unit_month", "source": u.market_source.value, "level": None, "locator": u.market_note})

    return out


def market_rent_label(value: bool | None) -> str:
    """The indexed appraisal market rent setting as shown: ``on``, ``off``, or ``config default`` when no batch or run
    sets it (2026-11-25 review)."""
    return "config default" if value is None else ("on" if value else "off")


def benchmark_view(res: EngineResult | None) -> dict[str, Any] | None:
    """The NCREIF value benchmark as the page shows it (docs/VALUE_BENCHMARK_PLAN 5.4): the figures the engine step
    wrote, not recomputed here.  ``None`` when the result has no benchmark."""
    bm = res.benchmark if res is not None else None
    if bm is None:
        return None
    cut = bm.cut
    return {
        "status": bm.status, "note": bm.note, "basis": bm.basis, "quantity": bm.quantity,
        "quantity_source": bm.quantity_source, "year_built": bm.year_built,
        "year_built_source": bm.year_built_source,
        "cut": cut.description if cut else None, "level_rank": cut.level_rank if cut else None,
        "trail": [{"rank": t.rank, "level": t.geo_level, "code": t.geo_code, "what": t.property_subtype or t.property_type,
                   "age": t.age_band, "reason": t.reason, "count": t.prop_count} for t in bm.trail],
        "prop_count": bm.prop_count, "quarter": bm.quarter, "as_of_quarter": bm.as_of_quarter,
        "lag_quarters": bm.lag_quarters, "vintage": bm.vintage,
        "value": bm.value, "low": bm.low, "high": bm.high, "p25": bm.p25, "p75": bm.p75,
        "per_quantity_median": bm.per_quantity_median, "per_quantity_low": bm.per_quantity_low,
        "per_quantity_high": bm.per_quantity_high, "sigma": bm.sigma,
        "dcf_value": bm.dcf_value, "dcf_per_quantity": bm.dcf_per_quantity, "ratio": bm.ratio,
        "percentile": bm.percentile, "position": bm.position, "ratio_reconciled": bm.ratio_reconciled,
        "occupancy": bm.occupancy, "ltv_at_benchmark": bm.ltv_at_benchmark,
        "ltv_at_benchmark_low": bm.ltv_at_benchmark_low,
    }


def valuation_basis(res: EngineResult | None, geo: Any = None, market_rent: str | None = None) -> dict[str, Any] | None:
    """Property facts, run settings and assumptions of one valuation; ``None`` when the engine did not run.

    ``market_rent`` is the effective indexed appraisal market rent setting of the run: ``on``, ``off`` or
    ``config default (on|off)`` (2026-11-25 review; the caller knows the run, the batch and the Config)."""
    if res is None:
        return None
    inp, p, st = res.inputs, res.inputs.property, res.inputs.settings
    cb = geo.cbsa(p.cbsa_code) if geo is not None and p.cbsa_code else None
    d = res.dcf
    ext = d.hold_extension_years if d is not None else 0
    held = st.hold_years + ext  # years actually held
    forward = st.terminal_noi_basis.value == "forward"
    return {
        "property": {
            "property_name": p.property_name, "property_type": p.property_type.value, "subtype": p.subtype,
            "cbsa_code": p.cbsa_code, "cbsa_name": cb.title if cb is not None else None, "state": p.state,
            "quality_score": p.quality_score, "nra_sf": p.nra_sf, "unit_count": p.unit_count,
            "year_built": p.year_built,
        },
        "settings": {
            "analysis_start": inp.analysis_start.isoformat(), "frequency": st.frequency.value,
            "hold_years": st.hold_years, "hold_extension_years": ext, "hold_extension_noi_drop": st.hold_extension_noi_drop,
            "discount_timing": st.discount_timing.value, "terminal_noi_basis": st.terminal_noi_basis.value,
            # the analysis year whose NOI is capitalized at exit: the year after the hold (forward) or its last year
            "terminal_noi_year": (held + 1 if forward else held) if d is not None else None,
            "terminal_noi": d.noi_terminal if d is not None else None,
            "exit_cap_rate": d.exit_cap if d is not None else None,
            "recoveries": "trailing-12 ratio" if st.recoveries_t12_ratio else "modeled",
            "market_rent_from_appraisal": market_rent,
        },
        "assumptions": assumption_rows(res),
        "benchmark": benchmark_view(res),
    }


__all__ = ["assumption_rows", "benchmark_view", "market_rent_label", "valuation_basis"]
