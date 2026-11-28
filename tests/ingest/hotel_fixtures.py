"""A synthetic hotel loan package (no real property): keys, room-night occupancy, ADR and room revenue for one
statement year, the departments and expenses as statement lines, each fee on its own line, the FF&E reserve as a
capital line.  Used by the hotel assembly, package and batch tests."""

from __future__ import annotations

import copy
from typing import Any

from avm.ingest.package import PACKAGE_FORMAT

LOAN = "hotel_001"
KEYS, OCC, ADR = 185, 0.781, 180.0
START, END, DAYS = "2025-10-01", "2026-09-30", 365
ROOMS_SOLD = round(KEYS * DAYS * OCC)
ROOM_REVENUE = round(ROOMS_SOLD * ADR, 2)
FNB, PARKING = 2_400_000.0, 310_000.0
EGI = ROOM_REVENUE + FNB + PARKING
MGMT_FEE = round(0.03 * EGI, 2)
FRANCHISE_FEE = round(0.05 * ROOM_REVENUE, 2)
INCENTIVE_FEE = 150_000.0
FFE = round(0.04 * EGI, 2)
OPEX = {"payroll": 3_900_000.0, "utilities": 520_000.0, "marketing": 610_000.0, "repairs_maintenance": 480_000.0,
        "general_admin": 700_000.0, "real_estate_taxes": 640_000.0, "insurance": 210_000.0,
        "management_fee": MGMT_FEE, "franchise_fee": FRANCHISE_FEE, "incentive_fee": INCENTIVE_FEE}
TOTAL_OPEX = round(sum(OPEX.values()), 2)
NOI = round(EGI - TOTAL_OPEX, 2)

HOTEL_LIBRARY_FIELDS = (("discount_rate", "", 0.105, "rate"), ("going_in_cap_rate", "", 0.085, "rate"),
                        ("exit_cap_rate", "", 0.09, "rate"), ("selling_cost_pct", "", 0.025, "rate"),
                        ("general_vacancy_pct", "", 0.0, "rate"), ("credit_loss_pct", "", 0.0, "rate"),
                        ("stabilized_occupancy", "", 0.76, "share"), ("opex_growth", "1", 0.03, "rate"),
                        ("tax_growth", "1", 0.02, "rate"), ("mgmt_fee_pct", "", 0.03, "rate"),
                        ("reserve_rate", "", 900.0, "usd_unit"), ("market_rent_growth", "1", 0.03, "rate"),
                        ("rate_growth", "1", 0.03, "rate"), ("stab_months", "", 12.0, "months"))


def hotel_library_rows(skip: tuple[str, ...] = ()) -> str:
    """Synthetic hotel rows for the test assumptions library (``tests/golden/_shared/assumptions.csv`` layout)."""
    return "".join(f"hotel,,,,,,{f},{y},,{v},,{u},golden synthetic library (not market data),2026-06-30,3,\n"
                   for f, y, v, u in HOTEL_LIBRARY_FIELDS if f not in skip)


def _row(code: str, section: str, amount: float, label: str | None = None) -> dict[str, Any]:
    return {"period_start": START, "period_end": END, "period_type": "actual", "line_code": code,
            "line_label": label or code, "section": section, "amount": amount}


def operations() -> list[dict[str, Any]]:
    rows = [_row("base_rent", "revenue", ROOM_REVENUE, "Rooms revenue"),
            _row("other_income", "revenue", FNB, "Food and beverage"), _row("parking", "revenue", PARKING, "Parking"),
            _row("egi", "subtotal", EGI, "Total revenue")]
    rows += [_row(code, "opex", amt) for code, amt in OPEX.items()]
    rows += [_row("total_opex", "subtotal", TOTAL_OPEX), _row("noi", "subtotal", NOI),
             _row("reserves", "capital", FFE, "FF&E reserve")]
    return rows


def hotel_section() -> dict[str, Any]:
    def fig(v: float, quote: str) -> dict[str, Any]:
        return {"value": v, "page": 3, "quote": quote}

    return {"keys": fig(KEYS, "185 guest rooms"), "source_file": "operating_statement.pdf", "source_date": END,
            "periods": [{"period_start": START, "period_end": END, "occupancy": fig(OCC, "Occupancy 78.1%"),
                         "rooms_sold": fig(ROOMS_SOLD, "Rooms sold"), "adr": fig(ADR, "ADR $180.00"),
                         "room_revenue": fig(ROOM_REVENUE, "Rooms revenue"),
                         "management_fee": fig(MGMT_FEE, "Base management fee"),
                         "franchise_fee": fig(FRANCHISE_FEE, "Franchise fees"),
                         "incentive_fee": fig(INCENTIVE_FEE, "Incentive management fee"),
                         "ffe_reserve": fig(FFE, "FF&E reserve")}]}


def hotel_package(**upd: Any) -> dict[str, Any]:
    pkg = {"format": PACKAGE_FORMAT, "loan_id": LOAN, "as_of": "2026-09-30",
           "documents": [{"file_name": "operating_statement.pdf", "kind": "operating_statement"}],
           "property": {"loan_id": LOAN, "property_name": "Synthetic hotel", "address": "1 Test Way", "city": "Testville",
                        "state": "GA", "zip": "30301", "property_type": "hotel"},
           "operations": operations(), "hotel": hotel_section()}
    pkg = copy.deepcopy(pkg)
    pkg.update(upd)
    return pkg
