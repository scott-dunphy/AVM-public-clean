"""What one valuation used, read from its bridge JSON (the loan dashboard's Valuations tab).

Read only, no AI, nothing recomputed.  The bridge JSON does not validate as ``EngineResult`` (the NCREIF series is
redacted), so it is read as a dict: the same shapes ``avm.web.assumptions_used`` walks on the model, one key at a time.
Every figure is the one the engine wrote; each assumption keeps its source and the library level it resolved at, so a
CBSA-level figure shows as ``type+cbsa`` and anything else shows the level it came from.
"""

from __future__ import annotations

from typing import Any

from avm.reporting.rent_source import is_memo_derived

# assumption groups walked on their own (they are handled below, not as scalars)
_GROUPS = frozenset({"unit_types", "unit_market_rent", "extra", "resolved", "market_rent_basis"})


def _is_sourced(v: Any) -> bool:
    return isinstance(v, dict) and "value" in v and "unit" in v and isinstance(v.get("prov"), dict)


def _row(field: str, s: dict[str, Any], unit_type: str | None = None, year: int | None = None) -> dict[str, Any]:
    p = s.get("prov") or {}
    return {"field": field, "unit_type": unit_type, "year": year, "value": s.get("value"), "unit": s.get("unit"),
            "source": p.get("source_type"), "level": p.get("resolution_level"),
            "locator": p.get("locator") or p.get("source_file"), "as_of": p.get("as_of")}


def _walk(name: str, v: Any, unit_type: str | None, out: list[dict[str, Any]]) -> None:
    if _is_sourced(v):
        out.append(_row(name, v, unit_type))
    elif isinstance(v, dict) and isinstance(v.get("rates"), list):  # a growth path: one row a year
        for y, s in enumerate(v["rates"], 1):
            if _is_sourced(s):
                out.append(_row(name, s, unit_type, y))


def assumption_rows(a: dict[str, Any], inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Every assumption the run used: scalars, growth paths by year, leasing terms by unit type, extras, and the market
    rent each unit mix line was valued at."""
    out: list[dict[str, Any]] = []
    for name, v in a.items():
        if name not in _GROUPS and v is not None:
            _walk(name, v, None, out)
    for u, uta in (a.get("unit_types") or {}).items():
        for name, v in (uta or {}).items():
            if name != "unit_type":
                _walk(name, v, u, out)
    for name, s in (a.get("extra") or {}).items():
        _walk(name, s, None, out)
    for u, b in (a.get("market_rent_basis") or {}).items():
        if isinstance(b, dict) and b.get("base_value") is not None:
            utd = ((a.get("unit_types") or {}).get(u) or {}).get("market_rent") or {}
            memo = is_memo_derived(((utd.get("prov") or {}).get("derived_from")) or ())  # FTM, not appraisal (2026-11-27)
            out.append({"field": "market_rent source: " + ("final transaction memo" if memo else "appraisal")
                        + " grown by the rent index", "unit_type": u, "year": None,
                        "value": b.get("base_value"), "unit": b.get("base_unit"), "source": "appraisal_indexed",
                        "level": None, "locator": " ".join(x for x in (b.get("mla_label"), b.get("locator")) if x),
                        "as_of": b.get("base_date"),
                        "note": f"growth factor {b.get('growth_factor')} to {b.get('growth_to')}; {b.get('cut')}"})
    for u in inp.get("unit_mix") or []:  # the market rent each unit type was valued at (the unit mix is what the engine read)
        if isinstance(u, dict) and u.get("market_monthly") is not None:
            out.append({"field": "market_rent used (unit mix)", "unit_type": u.get("unit_type"), "year": None,
                        "value": u.get("market_monthly"), "unit": "usd_unit_month", "source": u.get("market_source") or "unit mix (no source printed)",
                        "level": None, "locator": u.get("market_note"), "as_of": None})
    return out


def _cbsa_name(geo: Any, code: str | None) -> str | None:
    if geo is None or not code:
        return None
    try:
        cb = geo.cbsa(code)
    except Exception:  # noqa: BLE001  display only: a missing CBSA table leaves the name blank
        return None
    return getattr(cb, "title", None) if cb is not None else None


def basis_from_bridge(j: dict[str, Any], geo: Any = None) -> dict[str, Any]:
    """The property, CBSA, settings, each approach's value and key assumptions, market rents and every assumption of
    one valuation.  ``geo`` names the CBSA (``avm.reference.geo``); without it the code alone is shown."""
    meta = j.get("meta") or {}
    inp = j.get("inputs") or {}
    prop = inp.get("property") or {}
    st = inp.get("settings") or {}
    a = inp.get("assumptions") or {}
    dcf = j.get("dcf") or {}
    ip = j.get("in_place") or {}
    idx = j.get("indexing") or {}
    rec = j.get("reconciliation") or {}
    by = {x.get("approach"): x for x in rec.get("approaches") or [] if isinstance(x, dict)}

    def weighted(name: str) -> dict[str, Any]:
        x = by.get(name) or {}
        return {"value": x.get("value"), "low": x.get("low"), "high": x.get("high"), "weight": x.get("weight")}

    cut = idx.get("cut") if isinstance(idx.get("cut"), dict) else {}
    rows = assumption_rows(a, inp)
    cap_net = bool(st.get("cap_noi_net_of_reserves"))
    res_rate = ((a.get("reserve_rate") or {}).get("value")) if isinstance(a.get("reserve_rate"), dict) else None
    qty = ip.get("quantity")
    res_annual = (res_rate * qty) if (cap_net and res_rate is not None and qty) else None
    cap_noi_base = ip.get("noi_capitalized") if ip.get("noi_capitalized") is not None else ip.get("noi_in_place")
    cap_noi_used = (cap_noi_base - res_annual) if (cap_noi_base is not None and res_annual is not None) else cap_noi_base
    return {
        "meta": {"as_of": meta.get("as_of"), "run_at": meta.get("run_at"), "status": meta.get("status"),
                 "review_status": meta.get("review_status")},
        "value": rec.get("value_rounded") or rec.get("value"),
        "property": {"property_type": prop.get("property_type"), "subtype": prop.get("subtype"),
                     "state": prop.get("state"), "quality_score": prop.get("quality_score"),
                     "nra_sf": prop.get("nra_sf"), "unit_count": prop.get("unit_count"),
                     "year_built": prop.get("year_built")},
        "cbsa": {"code": prop.get("cbsa_code"), "name": _cbsa_name(geo, prop.get("cbsa_code"))},
        "settings": {"hold_years": st.get("hold_years"), "discount_timing": st.get("discount_timing"),
                     "terminal_noi_basis": st.get("terminal_noi_basis"), "frequency": st.get("frequency"),
                     "cap_noi_net_of_reserves": cap_net},
        "approaches": {
            "dcf": {**weighted("dcf"), "discount_rate": dcf.get("discount_rate"), "exit_cap_rate": dcf.get("exit_cap"),
                    "terminal_noi": dcf.get("noi_terminal"), "terminal_share": dcf.get("terminal_share"),
                    "implied_going_in_cap": dcf.get("implied_going_in_cap"), "timing": dcf.get("timing")},
            "cap": {**weighted("cap"), "cap_rate": ip.get("cap_rate"), "cap_source": ip.get("cap_source"),
                    "noi_in_place": cap_noi_used, "cap_deduct": ip.get("cap_deduct"),
                    "noi_t12": ip.get("noi_t12"), "reserves_deducted": res_annual, "occupancy": ip.get("occupancy")},
            "index": {**weighted("index"), "appraisal_value": idx.get("v0"), "date_of_value": idx.get("d0"),
                      "value_market": idx.get("value_market"), "cut": cut.get("description"),
                      "basis": idx.get("basis"), "lag_quarters": idx.get("lag_quarters"),
                      "quarters": idx.get("quarters")},
        },
        "market_rents": [r for r in rows if r["field"] in ("market_rent", "market_rent used (unit mix)")
                         or r["field"].startswith("market_rent source")],
        "assumptions": rows,
    }


__all__ = ["assumption_rows", "basis_from_bridge"]
