"""Code review fixes, 2026-11-28: hotel snapshot rent, hotel library warnings, a hotel file that does not read."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from avm.cli.batch import load_hotel
from avm.ingest.hotel import library_warnings
from avm.ingest.package import _hotel_trailing_room_revenue


def _p(start, end, rev):
    return SimpleNamespace(period_start=start, period_end=end, room_revenue=SimpleNamespace(value=rev))


def test_twelve_months_of_periods_are_summed_as_the_year():
    months = [_p(date(2025, m, 1), date(2025 + (m == 12), (m % 12) + 1, 1).replace(day=1) - __import__("datetime").timedelta(days=1), 100.0)
              for m in range(1, 13)]
    assert _hotel_trailing_room_revenue(months) == pytest.approx(1200.0)


def test_one_month_is_never_stored_as_a_year():
    assert _hotel_trailing_room_revenue([_p(date(2025, 11, 1), date(2025, 11, 30), 1_200_000.0)]) is None


def test_a_full_year_and_its_quarter_are_not_both_counted():
    year = _p(date(2025, 1, 1), date(2025, 12, 31), 4000.0)
    q4 = _p(date(2025, 10, 1), date(2025, 12, 31), 1000.0)
    assert _hotel_trailing_room_revenue([year, q4]) in (4000.0, None)  # never 5000: the overlap is not added


def _assumptions(*fields):
    return SimpleNamespace(resolved=[SimpleNamespace(field=f, overridden=False, resolution_level="house") for f in fields])


def test_a_replaced_reserve_rate_is_not_flagged_as_a_house_value():
    a = _assumptions("reserve_rate", "discount_rate")
    assert "reserve_rate" in library_warnings(a)[0][2]
    w = library_warnings(a, frozenset({"reserve_rate"}))
    assert len(w) == 1 and "reserve_rate" not in w[0][2] and "discount_rate" in w[0][2]
    assert library_warnings(_assumptions("reserve_rate"), frozenset({"reserve_rate"})) == []


def test_a_hotel_file_that_does_not_read_names_its_defect(tmp_path):
    assert load_hotel(tmp_path, "L1") is None  # none on file: V-IN-60 asks for a package
    d = tmp_path / "hotel"
    d.mkdir()
    (d / "L1.json").write_text("{not json")
    with pytest.raises(ValueError, match="does not read"):
        load_hotel(tmp_path, "L1")
