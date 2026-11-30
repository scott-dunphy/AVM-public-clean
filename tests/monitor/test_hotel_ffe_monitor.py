"""Hotel operating statement FF&E reserve deduction in Loan Monitor (USALI EBITDA less Replacement Reserve = Hotel NOI)."""

from __future__ import annotations

import pytest

from avm.monitor.detail import statements
from avm.monitor.metrics import apply_hotel_ffe, loan_assessment
from avm.store.db import Database
from avm.store.history import record_history


def _hotel_history(*, include_ffe: bool = True, already_net: bool = False) -> dict:
    # Two T-12 years: 2024 EBITDA $2.5M / FF&E $400k -> Hotel NOI $2.1M; 2025 EBITDA $2.6M / FF&E $420k -> Hotel NOI $2.18M
    def period(year: int, egi: float, opex: float, ffe: float) -> dict:
        ebitda = egi - opex
        noi = (ebitda - ffe) if (already_net and include_ffe) else ebitda
        lines = [
            {"line_code": "base_rent", "line_label": "Rooms revenue", "section": "revenue", "amount": egi},
            {"line_code": "egi", "line_label": "Total operating revenue", "section": "summary", "amount": egi},
            {"line_code": "other_opex", "line_label": "Departmental & undistributed", "section": "opex", "amount": opex},
            {"line_code": "total_opex", "line_label": "Total expenses", "section": "summary", "amount": opex},
            {"line_code": "noi", "line_label": "NOI", "section": "summary", "amount": noi},
        ]
        if include_ffe:
            lines.append({"line_code": "reserves", "line_label": "FF&E reserve (4%)", "section": "capital", "amount": ffe})
        return {
            "file_sha256": "h" * 64, "file_name": "hotel_os.xlsx", "col": year, "label": str(year),
            "period_start": f"{year}-01-01", "period_end": f"{year}-12-31", "months": 12, "basis": "actual",
            "egi": egi, "opex": opex, "noi": noi, "lines": lines,
        }

    return {
        "property_type": "hotel",
        "rent_rolls": [{
            "snapshot": {
                "file_sha256": "r" * 64, "file_name": "hotel_pkg.json", "as_of_date": "2025-12-31",
                "unit_count": 150, "occupied_units": 117, "occupancy": 0.78, "inplace_rent_annual": 7_500_000.0,
                "row_count": 0,
            },
            "tenants": [],
        }],
        "statement_periods": [
            period(2024, 10_000_000.0, 7_500_000.0, 400_000.0),
            period(2025, 10_500_000.0, 7_900_000.0, 420_000.0),
        ],
        "appraisal": None,
    }


def test_hotel_monitor_backs_out_ffe_from_ebitda_without_double_counting(tmp_path):
    db = Database(tmp_path / "hotel.sqlite")
    record_history(db, "HTL-1", _hotel_history(include_ffe=True, already_net=False))

    a = loan_assessment(db, "HTL-1")
    assert a["property_type"] == "hotel"
    assert a["hotel_ffe_backed_out"] is True and a["hotel_ffe_missing"] is False
    # True Hotel NOI = EBITDA - FF&E: 2024 = 2.1M, 2025 = 2.18M
    assert [p["noi"] for p in a["trailing_12"]] == [2_100_000.0, 2_180_000.0]
    assert [p["ebitda"] for p in a["trailing_12"]] == [2_500_000.0, 2_600_000.0]
    assert [p["ffe_reserve"] for p in a["trailing_12"]] == [400_000.0, 420_000.0]
    assert a["latest"]["noi_t12"] == 2_180_000.0

    s = statements(db, "HTL-1", units=150)
    assert s["is_hotel"] is True and s["hotel_ffe_missing"] is False
    last_r = s["ratios"][-1]
    assert last_r["ebitda"] == 2_600_000.0
    assert last_r["ffe_reserve"] == 420_000.0
    assert last_r["noi"] == 2_180_000.0
    assert last_r["ffe_pct_egi"] == pytest.approx(420_000.0 / 10_500_000.0)

    # USALI line order: total_opex -> ebitda -> reserves -> noi
    codes = [r["line_code"] for r in s["line_history"]]
    assert codes.index("total_opex") < codes.index("ebitda") < codes.index("reserves") < codes.index("noi")
    noi_row = next(r for r in s["line_history"] if r["line_code"] == "noi")
    assert noi_row["latest"] == 2_180_000.0


def test_hotel_statement_already_printed_after_ffe_is_not_double_deducted(tmp_path):
    db = Database(tmp_path / "hotel_net.sqlite")
    record_history(db, "HTL-2", _hotel_history(include_ffe=True, already_net=True))

    a = loan_assessment(db, "HTL-2")
    assert [p["noi"] for p in a["trailing_12"]] == [2_100_000.0, 2_180_000.0]
    assert [p["ebitda"] for p in a["trailing_12"]] == [2_500_000.0, 2_600_000.0]
    assert [p["ffe_reserve"] for p in a["trailing_12"]] == [400_000.0, 420_000.0]


def test_hotel_statement_without_ffe_line_flags_missing_ffe(tmp_path):
    db = Database(tmp_path / "hotel_noffe.sqlite")
    record_history(db, "HTL-3", _hotel_history(include_ffe=False))

    a = loan_assessment(db, "HTL-3")
    assert a["hotel_ffe_backed_out"] is False and a["hotel_ffe_missing"] is True
    assert a["latest"]["noi_t12"] == 2_600_000.0

    s = statements(db, "HTL-3", units=150)
    assert s["is_hotel"] is True and s["hotel_ffe_missing"] is True


def test_non_hotel_does_not_deduct_reserves_from_monitor_noi(tmp_path):
    db = Database(tmp_path / "office.sqlite")
    h = _hotel_history(include_ffe=True, already_net=False)
    h["property_type"] = "office"
    record_history(db, "OFF-1", h)

    a = loan_assessment(db, "OFF-1")
    assert a["latest"]["noi_t12"] == 2_600_000.0
    s = statements(db, "OFF-1", size_sf=100_000)
    assert s["is_hotel"] is False and s["hotel_ffe_missing"] is False
    assert s["ratios"][-1]["noi"] == 2_600_000.0
