"""Hotel assembly (2026-11-27, user decision "option 2"): the ``hotel_keys`` unit row and the hotel checks from the
loan package's hotel section (``avm.contracts.HotelInputs``).

A hotel is never assembled from a rent roll: no suites, no cohorts, no tenants, no rent-roll unit mix.  Its one unit
row comes from the hotel period with the statement base period's dates, or from the hotel periods that add up to it
(twelve months, four quarters: sums of the printed sold room nights and room revenue, never an average of rates):

```
units            = keys                                  (the section's key count; never a square footage)
occupancy_rate   = printed room-night occupancy, else rooms sold / rooms available (keys x days when not printed)
in_place_monthly = ADR x 365 / 12                        ADR as printed, else room revenue / rooms sold
```
Nothing else is derived, and a figure that is not there is missing (V-IN-60, the loan is not valued): no ADR, occupancy
or square footage is ever made up.  The checks:

* V-IN-60 (fail) a required input is missing;
* V-IN-61 (fail) the inputs disagree with each other (square feet equal to the keys, occupancy against sold room
  nights, ADR against room revenue per sold room night, ...);
* V-IN-62 (fail) room revenue does not reconcile: keys x days x occupancy x ADR against the section's room revenue,
  and the section's room revenue against the statement's ``base_rent`` line (the statement's rooms revenue; coded by
  the package, never read from a label here);
* V-IN-63 (review) management, franchise and incentive fees are not each on their own, or the fee is not the
  statement's;
* V-IN-64 (review) the FF&E reserve is the library's rate, not the hotel's own;
* V-IN-65 (review) the assumptions library has no hotel rows for a rate the value rests on.

Room revenue is counted once: the unit row is the rooms revenue, and the statement's ``base_rent`` line is never an
other-income line (``avm.ingest.operations.NOT_OTHER_INCOME``).  The FF&E reserve is deducted once: the statement's
reserve line is a capital line, never an expense, NOI is before reserves, and the model's own reserve line (the
section's reserve per key when given, else the library rate) is the only deduction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from avm.contracts import (
    Assumptions,
    BasePeriodSource,
    HotelFigure,
    HotelInputs,
    HotelPeriod,
    LineCode,
    PropertyYaml,
    Provenance,
    Section,
    SourceType,
    UnitTypeRow,
)
from avm.contracts.periods import period_length_months
from avm.ingest.operations import BaseSelection, statement_fee_rate

HOTEL_UNIT_TYPE = "hotel_keys"
DAYS_PER_YEAR = 365.0
OCC_TOL = 0.005
"""Printed occupancy against rooms sold / rooms available: more than half a point apart is a disagreement."""
RATIO_TOL = 0.01
"""Printed ADR against room revenue / rooms sold, rooms available against keys x days, a fee against its line: 1%."""
RATE_FIELDS = ("discount_rate", "going_in_cap_rate", "exit_cap_rate", "rate_growth", "stabilized_occupancy",
               "opex_growth", "reserve_rate")
"""The assumptions a hotel value rests on: V-IN-65 names the ones the library gives no hotel row for."""
CAPITAL_LINE_CODES = frozenset({LineCode.LC, LineCode.TI, LineCode.CAPEX, LineCode.RESERVES})

Warning = tuple[str, str, str, float | None, float | None]
"""(rule code, severity, message, observed, threshold): as ``InputContext.recovery_warnings``."""


@dataclass
class HotelBuild:
    """What the hotel section gives the assembly.  ``row`` is None when a required input is missing (``missing``)."""

    row: UnitTypeRow | None = None
    keys: int | None = None
    occupancy: float | None = None
    adr: float | None = None
    days: int | None = None
    reserve_per_key: float | None = None
    reserve_prov: Provenance | None = None
    missing: list[str] = field(default_factory=list)
    warnings: list[Warning] = field(default_factory=list)
    facts: dict[str, float] = field(default_factory=dict)
    """``implied_room_revenue`` (keys x days x occupancy x ADR), ``room_revenue`` (the section's),
    ``statement_room_revenue`` (the statement's ``base_rent``): what V-IN-62 compares."""


def _val(fig: Any) -> float | None:
    return float(fig.value) if fig is not None else None


def _apart(a: float, b: float, tol: float) -> bool:
    return abs(a - b) > tol * max(abs(a), abs(b), 1e-9)


def base_period_of(hotel: HotelInputs, start: date, end: date) -> HotelPeriod | None:
    """The hotel period with exactly the statement base period's dates (a hotel period describes one statement column)."""
    return next((p for p in hotel.periods if p.period_start == start and p.period_end == end), None)


def tiled_period(hotel: HotelInputs, start: date, end: date) -> HotelPeriod | None:
    """The hotel periods that cover ``start`` .. ``end`` end to end with no gap or overlap (twelve months, four
    quarters), added up: sold room nights, available room nights, room revenue, fees and reserve are sums of the
    printed figures; occupancy and ADR then follow from the sums.  ``None`` when the periods do not tile the base
    period, or one of them gives no sold room nights or room revenue (an occupancy or ADR cannot be averaged without
    them, and none is estimated)."""
    from datetime import timedelta

    chain: list[HotelPeriod] = []
    cursor = start
    while cursor <= end:
        nxt = [p for p in hotel.periods if p.period_start == cursor and p.period_end <= end]
        if not nxt:
            return None
        step = max(nxt, key=lambda p: p.period_end)
        chain.append(step)
        cursor = step.period_end + timedelta(days=1)
    if len(chain) < 2 or any(p.rooms_sold is None or p.room_revenue is None for p in chain):
        return None

    def total(name: str) -> HotelFigure | None:
        figs = [getattr(p, name) for p in chain]
        if any(f is None for f in figs):
            return None
        return HotelFigure(value=sum(f.value for f in figs), quote=f"sum of {len(figs)} periods")

    return HotelPeriod(period_start=start, period_end=end, **{k: total(k) for k in (
        "rooms_sold", "rooms_available", "room_revenue", "management_fee", "franchise_fee", "incentive_fee",
        "ffe_reserve")})


def statement_room_revenue(sel: BaseSelection) -> float | None:
    """The statement's rooms revenue: its ``base_rent`` lines (the package codes rooms revenue ``base_rent``)."""
    vals = [ln.amount for ln in sel.lines if ln.code is LineCode.BASE_RENT and ln.section is Section.REVENUE]
    return sum(vals) if vals else None


def build_hotel(hotel: HotelInputs | None, sel: BaseSelection, property_yaml: PropertyYaml, *,
                source_file: str | None = None) -> HotelBuild:
    """The hotel unit row for the statement base period ``sel`` and every hotel check that needs no assumption."""
    out = HotelBuild()
    if hotel is None:
        out.missing.append("no hotel section on file (keys, room-night occupancy or sold room nights, ADR and room "
                           "revenue by statement period): upload a loan package with the hotel section")
        return out
    keys_v = _val(hotel.keys)
    if keys_v is None:
        out.missing.append("hotel keys (room count) not given")
    elif keys_v < 1 or abs(keys_v - round(keys_v)) > 1e-9:
        out.warnings.append(("V-IN-61", "fail", f"hotel keys {keys_v:g} is not a whole number of rooms", keys_v, None))
        keys_v = None
    keys = int(round(keys_v)) if keys_v is not None else None
    out.keys = keys
    if keys is not None:
        nra, units = property_yaml.nra_sf, property_yaml.unit_count
        if nra is not None and abs(nra - keys) < 0.5:
            out.warnings.append(("V-IN-61", "fail", f"property square feet {nra:,.0f} equals the hotel's {keys:,} keys: a "
                                 "room count is not a square footage (leave nra_sf out when the square footage is "
                                 "unknown)", nra, float(keys)))
        if units is not None and units != keys:
            out.warnings.append(("V-IN-61", "fail", f"property unit count {units:,} differs from the hotel's {keys:,} "
                                 "keys", float(units), float(keys)))
    if sel.source is BasePeriodSource.APPRAISAL:
        out.missing.append("no operating statement base period (the appraisal's figures are not a hotel statement): room "
                           "revenue cannot be reconciled")
        return out
    per = base_period_of(hotel, sel.start, sel.end) or tiled_period(hotel, sel.start, sel.end)
    if per is None:
        have = ", ".join(f"{p.period_start}..{p.period_end}" for p in hotel.periods) or "none"
        out.missing.append(f"no hotel period for the statement base period {sel.start}..{sel.end}, and none that add "
                           f"up to it with sold room nights and room revenue (hotel periods: {have})")
        return out
    days = (per.period_end - per.period_start).days + 1
    out.days = days
    sold, avail_p = _val(per.rooms_sold), _val(per.rooms_available)
    occ_p, adr_p, rev = _val(per.occupancy), _val(per.adr), _val(per.room_revenue)
    label = f"{per.period_start}..{per.period_end}"

    # ---- occupancy: printed, else sold room nights over available room nights
    avail = avail_p if avail_p is not None else (float(keys * days) if keys is not None else None)
    if avail_p is not None and keys is not None and _apart(avail_p, keys * days, RATIO_TOL):
        out.warnings.append(("V-IN-61", "fail", f"{label}: rooms available {avail_p:,.0f} is not {keys:,} keys x {days} "
                             f"days ({keys * days:,.0f})", avail_p, float(keys * days)))
    occ_c = sold / avail if sold is not None and avail else None
    occ = occ_p if occ_p is not None else occ_c
    if occ is None:
        out.missing.append(f"{label}: neither room-night occupancy nor sold room nights given")
    elif not 0 < occ <= 1:
        out.warnings.append(("V-IN-61", "fail", f"{label}: room-night occupancy {occ:.4f} is outside 0 to 1 (a decimal: "
                             "78.1% is 0.781)", occ, 1.0))
        occ = None
    elif occ_p is not None and occ_c is not None and abs(occ_p - occ_c) > OCC_TOL:
        out.warnings.append(("V-IN-61", "fail", f"{label}: printed occupancy {occ_p:.2%} but rooms sold {sold:,.0f} over "
                             f"rooms available {avail:,.0f} is {occ_c:.2%}", occ_p, occ_c))
    # ---- ADR: printed, else room revenue over sold room nights
    adr_c = rev / sold if rev is not None and sold else None
    adr = adr_p if adr_p is not None else adr_c
    if adr is None:
        out.missing.append(f"{label}: no ADR, and no room revenue with sold room nights to take it from")
    elif adr <= 0:
        out.warnings.append(("V-IN-61", "fail", f"{label}: ADR {adr:,.2f} is not positive", adr, 0.0))
        adr = None
    elif adr_p is not None and adr_c is not None and _apart(adr_p, adr_c, RATIO_TOL):
        out.warnings.append(("V-IN-61", "fail", f"{label}: printed ADR {adr_p:,.2f} but room revenue {rev:,.0f} over rooms "
                             f"sold {sold:,.0f} is {adr_c:,.2f}", adr_p, adr_c))
    # ---- room revenue: the section's and the statement's
    if rev is None:
        out.missing.append(f"{label}: room revenue not given")
    stmt_rev = statement_room_revenue(sel)
    if stmt_rev is None:
        out.missing.append(f"{label}: the operating statement has no rooms revenue line (line_code base_rent)")
    if rev is not None:
        out.facts["room_revenue"] = rev
    if stmt_rev is not None:
        out.facts["statement_room_revenue"] = stmt_rev
    out.occupancy, out.adr = occ, adr
    if keys is None or occ is None or adr is None or out.missing:
        return out
    out.facts["implied_room_revenue"] = keys * days * occ * adr
    monthly = adr * DAYS_PER_YEAR / 12.0
    src = hotel.source_file or source_file or "loan package"
    out.row = UnitTypeRow(unit_type=HOTEL_UNIT_TYPE, units=keys, occupied=min(keys, round(keys * occ)),
                          in_place_monthly=monthly, market_monthly=monthly, sf_per_unit=0.0, occupancy_rate=occ,
                          market_note=f"hotel section, {label}: {keys:,} keys, occupancy {occ:.2%}, ADR {adr:,.2f} ({src})")

    # ---- FF&E reserve: the hotel's own, per key per year
    ffe = _val(per.ffe_reserve)
    months = period_length_months(per.period_start, per.period_end)
    if ffe is not None and ffe >= 0 and months > 0:
        out.reserve_per_key = ffe * 12.0 / months / keys
        out.reserve_prov = Provenance(
            source_type=SourceType.OPERATIONS, source_file=source_file, file_sha256=hotel.file_sha256,
            locator=f"page {per.ffe_reserve.page}" if per.ffe_reserve.page else None,
            raw_text=per.ffe_reserve.quote or None,
            note=f"hotel FF&E reserve {ffe:,.0f} for {label} over {keys:,} keys")
    # ---- fees: each on its own
    out.warnings.extend(_fee_warnings(per, sel, label))
    return out


def _fee_warnings(per: HotelPeriod, sel: BaseSelection, label: str) -> list[Warning]:
    """V-IN-63: the management fee is the statement's own line and rate; franchise and incentive fees are lines of their
    own (``franchise_fee``, ``incentive_fee``), never inside the management fee or made up from a library rate."""
    out: list[Warning] = []

    def line(code: LineCode) -> float | None:
        vals = [ln.amount for ln in sel.lines if ln.code is code and ln.section is Section.OPEX]
        return sum(vals) if vals else None

    def warn(msg: str, obs: float | None = None, thr: float | None = None) -> None:
        out.append(("V-IN-63", "warn", f"{label}: {msg}", obs, thr))

    fee_lines = [ln for ln in sel.lines if ln.code is LineCode.MANAGEMENT_FEE]
    stmt_fee = line(LineCode.MANAGEMENT_FEE)
    if any("split out of the lump sum" in ln.label for ln in fee_lines):
        warn("the statement prints one lump-sum expense and no management fee: the fee was split out at the library "
             "rate, so a hotel's fees are not shown on their own")
    elif stmt_fee is None:
        warn("the statement has no management fee line: the library's fee rate is used")
    elif statement_fee_rate(sel) is None:
        warn(f"the statement's management fee {stmt_fee:,.0f} is not a usable share of revenue (outside 0.5% to 10%): "
             "the library's fee rate is used; franchise or incentive fees may be inside this line", stmt_fee)
    m, f, i = _val(per.management_fee), _val(per.franchise_fee), _val(per.incentive_fee)
    others = (f or 0.0) + (i or 0.0)
    if stmt_fee is not None and m is not None and _apart(stmt_fee, m, RATIO_TOL):
        if others and not _apart(stmt_fee, m + others, RATIO_TOL):
            warn(f"the statement's management fee line {stmt_fee:,.0f} is the management, franchise and incentive fees "
                 f"added together ({m:,.0f} + {others:,.0f}): give each fee its own line", stmt_fee, m)
        else:
            warn(f"the statement's management fee line {stmt_fee:,.0f} is not the hotel section's management fee "
                 f"{m:,.0f}", stmt_fee, m)
    for name, code, v in (("franchise", LineCode.FRANCHISE_FEE, f), ("incentive", LineCode.INCENTIVE_FEE, i)):
        got = line(code)
        if v and got is None:
            warn(f"the hotel section gives a {name} fee of {v:,.0f} but the statement has no {code.value} line: the "
                 "fee is inside another expense line", v)
        elif v is not None and got is not None and _apart(got, v, RATIO_TOL):
            warn(f"the statement's {code.value} line {got:,.0f} is not the hotel section's {name} fee {v:,.0f}", got, v)
    return out


def library_warnings(assumptions: Assumptions, skip: frozenset[str] = frozenset()) -> list[Warning]:
    """V-IN-65: the fields in ``RATE_FIELDS`` the library resolves from a house-wide row (no hotel row).  ``skip``: the
    fields the hotel section replaces or that get their own warning (the house value is not what the loan runs on)."""
    house = sorted({r.field for r in assumptions.resolved
                    if r.field in RATE_FIELDS and r.field not in skip and not r.overridden
                    and r.resolution_level.startswith("house")})
    if not house:
        return []
    return [("V-IN-65", "warn", f"no hotel row in the assumptions library for {', '.join(house)}: the house-wide (all "
             "property types) values are used; add hotel rows", float(len(house)), None)]


def stabilized_from_library(assumptions: Assumptions) -> bool:
    """True when the stabilized occupancy is a hotel row of the library or an override: then the occupancy path runs to
    it.  A house-wide row is no hotel occupancy, so the path is held at the historical room-night occupancy."""
    rows = [r for r in assumptions.resolved if r.field == "stabilized_occupancy"]
    return not rows or any(r.overridden or not r.resolution_level.startswith("house") for r in rows)


def hotel_assumptions(assumptions: Assumptions, hb: HotelBuild, *,
                      overridden: frozenset[str] = frozenset()) -> tuple[Assumptions, list[Warning]]:
    """The assumptions a hotel runs on: the reserve per key from the section's FF&E reserve (V-IN-64 when the library
    rate stands), and the stabilized occupancy held at the historical room-night figure when the library has no hotel
    row for it.

    ``overridden``: the ``Assumptions`` fields the loan's overrides file sets (applied after this step).  The loan does
    not run on the library's value for them, so they are not flagged, and an overridden stabilized occupancy is not
    held at the historical figure."""
    upd: dict[str, Any] = {}
    # code review 2026-11-28: a house-wide reserve rate the section's FF&E reserve replaces is not flagged, and the
    # stabilized occupancy held at the historical figure gets its own single warning below
    skip = set(overridden)
    if hb.reserve_per_key is not None and hb.reserve_prov is not None:
        skip.add("reserve_rate")
    if hb.occupancy is not None and not stabilized_from_library(assumptions):
        skip.add("stabilized_occupancy")
    warns: list[Warning] = list(library_warnings(assumptions, frozenset(skip)))
    lib_rate = assumptions.reserve_rate.value
    if hb.reserve_per_key is not None and hb.reserve_prov is not None:
        upd["reserve_rate"] = assumptions.reserve_rate.model_copy(update={
            "value": hb.reserve_per_key, "unit": "usd_unit", "prov": hb.reserve_prov})
    elif "reserve_rate" not in overridden:
        warns.append(("V-IN-64", "warn", f"the hotel section gives no FF&E reserve for the base period: the library "
                      f"reserve rate {lib_rate:,.2f} per key per year is used", lib_rate, None))
    if (hb.occupancy is not None and "stabilized_occupancy" not in overridden
            and not stabilized_from_library(assumptions)):
        so = assumptions.stabilized_occupancy
        upd["stabilized_occupancy"] = so.model_copy(update={"value": hb.occupancy, "prov": Provenance(
            source_type=SourceType.DERIVED, derived_from=("hotel.occupancy",),
            note=f"no hotel stabilized occupancy in the library (house-wide {so.value:.2%} not used): held at the "
                 f"historical room-night occupancy")})
        warns.append(("V-IN-65", "warn", f"no hotel stabilized occupancy in the library: occupancy is held at the "
                      f"historical room-night figure {hb.occupancy:.2%} (the house-wide {so.value:.2%} is not used)",
                      hb.occupancy, so.value))
    return (assumptions.model_copy(update=upd) if upd else assumptions), warns


__all__ = ["HOTEL_UNIT_TYPE", "HotelBuild", "base_period_of", "build_hotel", "hotel_assumptions", "library_warnings",
           "stabilized_from_library", "statement_room_revenue", "tiled_period"]
