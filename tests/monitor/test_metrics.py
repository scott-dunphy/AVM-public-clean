"""Loan monitoring metrics, flags and the 1-10 rating (2026-11-22, user)."""

from __future__ import annotations

from datetime import date

import pytest

from avm.monitor.metrics import assess, departures, lease_rollover, same_months_last_year, trailing_12, monthly

TODAY = date(2026, 11, 22)


def _m(end: str, noi: float, egi: float | None = None, opex: float | None = None, *, months: int = 1,
       basis: str = "actual", recorded: str = "2026-01-01", label: str = "") -> dict:
    egi = egi if egi is not None else noi * 2
    return {"period_end": end, "months": months, "basis": basis, "noi": noi, "egi": egi,
            "opex": opex if opex is not None else egi - noi, "recorded_at": recorded, "label": label,
            "file_name": "s.xlsx"}


def _months(year: int, noi: float, n: int = 12) -> list[dict]:
    ends = ["01-31", "02-28", "03-31", "04-30", "05-31", "06-30", "07-31", "08-31", "09-30", "10-31", "11-30", "12-31"]
    return [_m(f"{year}-{e}", noi) for e in ends[:n]]


def test_trailing_12_from_monthly_and_full_year_columns():
    periods = _months(2025, 100) + [_m("2025-12-31", 1300, months=12, label="FY")] + _months(2026, 90, 3)
    t = trailing_12(periods)
    assert t[0]["period_end"] == "2025-12-31" and t[0]["noi"] == 1300  # the printed full year wins
    assert t[-1]["period_end"] == "2026-03-31" and t[-1]["noi"] == 9 * 100 + 3 * 90


def test_budget_ytd_and_pro_forma_are_never_used():
    periods = [_m("2025-12-31", 1000, months=12), _m("2026-12-31", 5000, months=12, basis="budget"),
               _m("2026-09-30", 700, months=9), _m("2026-12-31", 4000, months=12, basis="pro_forma")]
    assert [p["noi"] for p in trailing_12(periods)] == [1000]


def test_same_period_from_two_files_counts_once():
    periods = [_m("2025-01-31", 100, recorded="2026-01-01"), _m("2025-01-31", 120, recorded="2026-02-01")]
    assert [m["noi"] for m in monthly(periods)] == [120]


def test_noi_drop_year_over_year_is_flagged_and_rated():
    periods = [_m("2024-12-31", 1000, 2000, months=12), _m("2025-12-31", 750, 1900, months=12)]
    a = assess("L", periods, [], {}, None, today=date(2026, 2, 1))
    f = {x["metric"]: x for x in a["flags"]}
    assert f["noi_yoy"]["severity"] == "high" and f["noi_yoy"]["value"] == pytest.approx(-0.25)
    assert 4 <= a["rating"] <= 10 and a["band"] in ("moderate", "high")


def test_same_months_fallback():
    months = monthly(_months(2025, 100) + _months(2026, 80, 9))
    now, then, span = same_months_last_year(months)
    assert now["noi"] == 720 and then["noi"] == 900 and "9 months" in span


def test_occupancy_and_rent_change_between_rent_rolls():
    snaps = [{"as_of_date": "2025-09-30", "occupancy": 0.92, "inplace_rent_annual": 1_000_000, "occupied_sf": 92000,
              "file_sha256": "a"},
             {"as_of_date": "2026-09-30", "occupancy": 0.78, "inplace_rent_annual": 880_000, "occupied_sf": 78000,
              "file_sha256": "b"}]
    a = assess("L", [], snaps, {}, None, today=TODAY)
    f = {x["metric"]: x["severity"] for x in a["flags"]}
    assert f["occupancy_change"] == "high" and f["rent_change"] == "high" and f["occupancy_level"] == "medium"
    assert a["rating"] >= 5


def test_rollover_and_departures_from_tenants():
    prior = [{"tenant_name": "Acme LLC", "status": "occupied", "rent_annual": 300, "lease_exp": "2026-06-30"},
             {"tenant_name": "Beta Inc", "status": "occupied", "rent_annual": 700, "lease_exp": "2030-01-31"}]
    latest = [{"tenant_name": "Beta  inc", "status": "occupied", "rent_annual": 700, "lease_exp": "2027-03-31"},
              {"tenant_name": None, "status": "vacant", "rent_annual": 0}]
    d = departures(prior, latest)
    assert [t["tenant_name"] for t in d["tenants"]] == ["Acme LLC"] and d["share"] == pytest.approx(0.3)
    r = lease_rollover(latest, "2026-09-30")
    assert r["share_12m"] == pytest.approx(1.0) and r["horizon_12m"] == "2027-09-30"


def test_nothing_comparable_is_not_rated():
    a = assess("L", [], [{"as_of_date": "2026-09-30", "occupancy": 0.95, "file_sha256": "a"}], {}, None, today=TODAY)
    assert a["rating"] is None and a["band"] == "not rated"


def test_stable_loan_rates_low():
    periods = _months(2025, 100) + _months(2026, 101, 9)
    snaps = [{"as_of_date": "2025-09-30", "occupancy": 0.95, "inplace_rent_annual": 1000, "file_sha256": "a"},
             {"as_of_date": "2026-09-30", "occupancy": 0.95, "inplace_rent_annual": 1020, "file_sha256": "b"}]
    a = assess("L", periods, snaps, {}, {"noi": 1150, "occupancy": 0.95, "date_of_value": "2024-01-01"}, today=TODAY)
    assert a["rating"] == 1 and a["flags"] == []


def test_two_rolls_with_the_same_date_are_one_roll():
    """A corrected roll re-uploaded for the same date is never compared with itself (2026-11-22, code review)."""
    snaps = [{"as_of_date": "2026-09-30", "occupancy": 0.90, "inplace_rent_annual": 1000, "file_sha256": "a",
              "recorded_at": "2026-10-01"},
             {"as_of_date": "2026-09-30", "occupancy": 0.88, "inplace_rent_annual": 990, "file_sha256": "b",
              "recorded_at": "2026-10-05"}]
    a = assess("L", [], snaps, {}, None, today=TODAY)
    assert a["rating"] is None and [r["occupancy"] for r in a["rent_rolls"]] == [0.88]


def test_rollover_by_square_footage():
    """2026-11-22, user: lease rollover by SF as well as by rent.  SF counts every occupied lease with an area, a
    free-rent lease included; leases with no date fall in "no date"."""
    rows = [{"tenant_name": "A", "status": "occupied", "rent_annual": 100_000, "area_sf": 4000, "lease_exp": "2027-03-31"},
            {"tenant_name": "B", "status": "occupied", "rent_annual": 300_000, "area_sf": 4000, "lease_exp": "2028-06-30"},
            {"tenant_name": "C", "status": "occupied", "rent_annual": 0, "area_sf": 2000, "lease_exp": "2027-01-31"},
            {"tenant_name": "D", "status": "occupied", "rent_annual": 50_000, "area_sf": None, "lease_exp": "2027-02-28"},
            {"tenant_name": None, "status": "vacant", "rent_annual": 0, "area_sf": 5000}]
    r = lease_rollover(rows, "2026-09-30")
    assert r["total_sf"] == 10000 and r["sf_12m"] == 6000 and r["sf_share_12m"] == pytest.approx(0.6)
    assert r["sf_24m"] == 10000 and r["sf_share_24m"] == pytest.approx(1.0)
    assert r["share_12m"] == pytest.approx(150_000 / 450_000)  # rent unchanged: C has no rent, D no area
    by = {y["year"]: y for y in r["by_year"]}
    assert by["2027"]["sf"] == 6000 and by["2027"]["rent"] == 150_000 and by["2028"]["sf_share"] == pytest.approx(0.4)
    assert lease_rollover([], "2026-09-30")["sf_share_12m"] is None
