"""Builders for WP3 tests: origination, NCREIF series, in-place results."""

from __future__ import annotations

from datetime import date

from avm.contracts import (
    CapSource,
    GeoLevel,
    IndexSeries,
    InPlaceResult,
    NcreifCut,
    NoiBasis,
    Origination,
    Sourced,
    default_prov,
    quarter_add,
)
from tests.conftest import GOLDEN_DIR, SHARED_DIR, read_csv, read_json

AS_OF = date(2026, 9, 30)


def sv(x, unit: str = "usd") -> Sourced:
    return Sourced(value=x, unit=unit, prov=default_prov("test"))


def make_orig(
    value: float = 10_000_000.0,
    d0: date = date(2024, 8, 15),
    noi: float = 650_000.0,
    occupancy: float = 0.9,
    quantity: float = 50_000.0,
    rr: float | None = 1_100_000.0,
    other: float | None = 50_000.0,
    opex: float | None = 500_000.0,
    noi_basis: NoiBasis = NoiBasis.IN_PLACE,
) -> Origination:
    return Origination(
        value=sv(value),
        date=d0,
        noi=sv(noi),
        noi_basis=noi_basis,
        cap_rate=sv(noi / value if value else 0.065, "rate"),
        occupancy=sv(occupancy, "share"),
        quantity=quantity,
        rent_and_recoveries_net=None if rr is None else sv(rr),
        other_income=None if other is None else sv(other),
        total_opex=None if opex is None else sv(opex),
    )


def make_series(
    q_first: int,
    n: int,
    cap: list[float] | float = 0.002,
    pc: list[float] | float | None = None,
    inc: list[float] | float = 0.0125,
    cap_rate: list[float] | float = 0.065,
    last_published: int | None = None,
    description: str = "test cut",
    mvi: list[float] | float | None = None,
) -> IndexSeries:
    def col(x):
        return tuple(x) if isinstance(x, list) else (x,) * n

    quarters = tuple(quarter_add(q_first, i) for i in range(n))
    capital = col(cap)
    return IndexSeries(
        vintage="2026Q3",
        cut=NcreifCut(property_type="Office", geo_level=GeoLevel.NATIONAL, geo_code="US", level_rank=5, description=description),
        quarters=quarters,
        income_return=col(inc),
        capital_return=capital,
        price_change=col(pc) if pc is not None else tuple(c + 0.0015 for c in capital),
        cap_rate=col(cap_rate),
        prop_count=(25,) * n,
        last_published=quarters[-1] if last_published is None else last_published,
        mvi=col(mvi) if mvi is not None else None,
    )


def make_in_place(
    rev: float = 1_300_000.0,
    cl: float = 13_000.0,
    fee: float = 40_000.0,
    fixed: float = 520_000.0,
    other: float = 60_000.0,
    occupancy: float = 0.85,
    quantity: float = 50_000.0,
    noi: float | None = None,
) -> InPlaceResult:
    noi_ip = rev - cl - fee - fixed if noi is None else noi
    return InPlaceResult(
        rev_components={"contract_rent": rev - other, "other_income_base": other},
        rev_in_place=rev,
        credit_loss=cl,
        management_fee=fee,
        fixed_opex=fixed,
        noi_in_place=noi_ip,
        cap_rate=0.065,
        cap_source=CapSource.LIBRARY,
        value=noi_ip / 0.065 if noi_ip > 0 else None,
        occupancy=occupancy,
        quantity=quantity,
        other_income_base=other,
    )


# ---------------------------------------------------------------- golden loans

# Cuts and T-12 NOIs used by tests/golden/_tools/hand_calc.py for each golden.
GOLDEN_CUTS: dict[str, tuple[str, str, str, str, float]] = {
    "office_001": ("Office", "", "cbsa", "99901", 768440.0),
    "multifamily_001": ("Residential", "Residential: Apartment", "national", "US", 1184850.0),
    "storage_001": ("Self Storage", "", "national", "US", 300600.0),
    "seniors_001": ("Seniors Housing", "", "national", "US", 1952500.0),
    "datacenter_002": ("Other", "Other: Data Center", "national", "US", 4228000.0),
    "mall_001": ("Retail", "Retail: Mall", "national", "US", 2900400.0),
}


def golden_series(loan: str) -> IndexSeries:
    pt, st, gl, gc, _ = GOLDEN_CUTS[loan]
    rows = sorted(
        (
            r
            for r in read_csv(SHARED_DIR / "ncreif_series.csv")
            if r["property_type"] == pt and r["property_subtype"] == st and r["geo_level"] == gl and r["geo_code"] == gc
        ),
        key=lambda r: int(r["yyyyq"]),
    )

    def f(k):
        return tuple(float(r[k]) for r in rows)

    return IndexSeries(
        vintage=rows[0]["vintage"],
        cut=NcreifCut(
            property_type=pt, property_subtype=st or None, geo_level=gl, geo_code=gc, level_rank=0, description=f"{pt} {st} {gl} {gc}"
        ),
        quarters=tuple(int(r["yyyyq"]) for r in rows),
        income_return=f("income_return"),
        capital_return=f("capital_return"),
        price_change=f("price_change"),
        cap_rate=f("cap_rate"),
        prop_count=tuple(int(r["prop_count"]) for r in rows),
        last_published=max(int(r["yyyyq"]) for r in rows),
    )


def golden_origination(loan: str) -> Origination:
    ex = read_json(GOLDEN_DIR / loan / "appraisal_extract.json")

    def v(k):
        x = ex.get(k)
        return x["value"] if isinstance(x, dict) else x

    egi, other = v("egi"), v("other_income")
    rr = None if egi is None else egi - (other or 0.0)
    return Origination(
        value=sv(float(v("value_as_is"))),
        date=date.fromisoformat(v("effective_date")),
        noi=sv(float(v("noi"))),
        noi_basis=NoiBasis(v("noi_basis")),
        cap_rate=sv(float(v("cap_rate")), "rate"),
        occupancy=sv(float(v("occupancy")), "share"),
        quantity=float(v("nra_sf")),
        rent_and_recoveries_net=None if rr is None else sv(float(rr)),
        other_income=None if other is None else sv(float(other)),
        total_opex=None if v("total_opex") is None else sv(float(v("total_opex"))),
    )
