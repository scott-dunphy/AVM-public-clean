"""Synthetic test documents for three more properties, laid out for a folder batch (one subfolder per property).

    .venv/bin/python scripts/make_synthetic_portfolio.py [OUT_DIR]

Every figure comes from one schedule per property (tenants or units), so rent rolls tie to the statements. Value
the batch at 2026-09-30. Each property tells a different story and uses different document formats:

C  Test Suburban Office Park C (office, 42,000 RSF, full-service gross with base-year expense stops)
   * Lease-up: 68% leased at 2023-12, 91% at 2026-09, but heavy free rent, so NOI lags occupancy.
   * Demo Software (7,000 SF) leaves 2025-03-31; Fictional Health Partners takes it 2026-05-01 with 8 months free.
   * Example Insurance Agency renews 2026-07-01 at a higher rent with 2 months free.
   * TI and leasing commissions printed BELOW NOI, then Net Cash Flow.
   * Statements: annual 2023-2025 (xlsx), 2026 monthly YTD Sep (xlsx). Rent rolls: 2024-12 and 2025-12 PDF,
     2026-09 xlsx. Appraisal 2024-03-31 with an as-is and an as-stabilized value.

D  Test Neighborhood Retail Center D (grocery-anchored strip, 58,000 SF, NNN)
   * Grocery anchor (32,000 SF) goes dark 2026-04-30 but keeps paying rent.
   * Co-tenancy: Demo Pharmacy Express and Fictional Fitness pay 50% rent from 2026-07-01.
   * Test Pizza Kitchen stops paying May 2025, out 2025-08-31 (bad debt); Example Coffee Co takes it 2025-11-01.
   * Percentage rent from the anchor booked each February, falling to nothing.
   * Leasing commissions printed INSIDE operating expenses (a capital item) and, on the annual PDF, every expense
     printed negative in parentheses; parking lot resurfacing below NOI.
   * Statements: annual 2023-2025 (PDF), trailing 12 months Oct 2025 - Sep 2026 (xlsx). Rent rolls xlsx.
     Appraisal 2024-06-30.

E  Test Garden Apartments E (multifamily, 48 units, three floor plans)
   * Value-add: from April 2025 most units are renovated at turnover (down 3 months, +$175-225 rent premium).
   * One month free on new leases signed Jul 2025 - Mar 2026; loss to lease, vacancy, bad debt lines.
   * Renovation capex and replacement reserves below NOI.
   * Rent rolls are unit by unit with the floor plan summary on the LAST page (PDF) or at the bottom (xlsx).
   * Statements: annual 2023-2025 (xlsx), 2026 monthly YTD Sep (PDF). Rent rolls: 2024-12 xlsx, 2025-12 and
     2026-09 PDF. Appraisal 2023-09-30.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from make_synthetic_net_lease import BANNER, Pdf, month_end, xlsx

AS_OF = date(2026, 9, 30)


# ---------------------------------------------------------------- shared


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def year_months(y: int, upto: int = 12) -> list[tuple[int, int]]:
    return [(y, m) for m in range(1, upto + 1)]


def trailing(y: int, m: int) -> list[tuple[int, int]]:
    out = []
    for _ in range(12):
        out.append((y, m))
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return out[::-1]


@dataclass(frozen=True)
class Lease:
    suite: str
    tenant: str
    sf: int
    start: date
    end: date
    psf: float  # starting annual base rent per SF
    bump: float = 0.03  # on each anniversary
    base_year: int | None = None  # office expense stop
    free: int = 0  # months of free rent from the start
    ti_psf: float = 0.0
    lc_rate: float = 0.0  # share of the term's base rent
    moved_out: date | None = None
    half_rent_from: date | None = None  # retail co-tenancy relief
    note: str = ""


def lease_on(leases: list[Lease], suite: str, d: date) -> Lease | None:
    for x in leases:
        if x.suite == suite and x.start <= d <= (x.moved_out or x.end):
            return x
    return None


def annual_rent(x: Lease, d: date) -> float:
    years = (d.year - x.start.year) - ((d.month, d.day) < (x.start.month, x.start.day))
    r = round(x.psf * ((1 + x.bump) ** max(years, 0)), 2) * x.sf
    if x.half_rent_from and d >= x.half_rent_from:
        r *= 0.5
    return r


def in_free(x: Lease, d: date) -> bool:
    return x.free > 0 and x.start <= d < add_months(x.start, x.free)


def term_rent(x: Lease) -> float:
    years = (x.end - x.start).days / 365.25
    return sum(x.psf * (1 + x.bump) ** i for i in range(int(round(years)))) * x.sf


def total(month_fn, months: list[tuple[int, int]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for y, m in months:
        for k, v in month_fn(y, m).items():
            out[k] = out.get(k, 0.0) + v
    return out


def stmt_rows(cols: list[tuple[str, dict[str, float]]], revenue: list, expenses: list[str], below: list[str],
              *, revenue_total: str = "Total Revenue", negative_expenses: bool = False) -> list[list]:
    """revenue: ``(key, +1)`` income, ``(key, -1)`` a deduction (printed negative), ``("SUB", label)`` a running
    subtotal.  Expenses printed positive, or negative in parentheses; below-NOI lines then Net Cash Flow."""
    sign = -1 if negative_expenses else 1
    rows: list[list] = [["", *[c for c, _ in cols]], ["REVENUE"]]

    def rev(d: dict[str, float]) -> float:
        return sum(s * d.get(k, 0) for k, s in revenue if k != "SUB")

    for k, s in revenue:
        if k == "SUB":
            upto = revenue[: revenue.index((k, s))]
            rows.append([s, *[round(sum(t * d.get(kk, 0) for kk, t in upto if kk != "SUB")) for _, d in cols]])
        elif any(d.get(k) for _, d in cols):
            rows.append([k, *[round(s * d.get(k, 0)) for _, d in cols]])
    rows.append([revenue_total, *[round(rev(d)) for _, d in cols]])
    rows.append(["OPERATING EXPENSES"])
    for k in expenses:
        if any(d.get(k) for _, d in cols):
            rows.append([k, *[round(sign * d.get(k, 0)) for _, d in cols]])
    rows.append(["Total Operating Expenses", *[round(sign * sum(d.get(k, 0) for k in expenses)) for _, d in cols]])
    noi = [rev(d) - sum(d.get(k, 0) for k in expenses) for _, d in cols]
    rows.append(["Net Operating Income", *[round(v) for v in noi]])
    if below and any(d.get(k) for _, d in cols for k in below):
        rows.append(["CAPITAL ITEMS"])
        for k in below:
            if any(d.get(k) for _, d in cols):
                rows.append([k, *[round(sign * d.get(k, 0)) for _, d in cols]])
        rows.append(["Net Cash Flow", *[round(n - sum(d.get(k, 0) for k in below)) for n, (_, d) in zip(noi, cols)]])
    return rows


def pdf_table(pdf: Pdf, rows: list[list], widths: list[int], *, bold_rows: tuple[int, ...] = (0,), size: float = 7) -> None:
    for i, r in enumerate(rows):
        pdf.set_font("Helvetica", "B" if i in bold_rows or i == len(rows) - 1 and r[0] == "TOTAL" else "", size)
        for w, c in zip(widths, r):
            txt = f"{c:,.2f}" if isinstance(c, float) else (f"{c:,}" if isinstance(c, int) else str(c))
            pdf.cell(w, size + 5, txt[: int(w / 3.4)], align="R" if isinstance(c, (int, float)) else "L")
        pdf.ln()


def summary(name: str, month_fn, revenue: list, expenses: list[str], occ_fn, roll_dates) -> None:
    print(f"\n{name}")
    for label, ms in (("FY2023", year_months(2023)), ("FY2024", year_months(2024)), ("FY2025", year_months(2025)),
                      ("TTM Sep 2026", trailing(2026, 9))):
        t = total(month_fn, ms)
        r = sum(s * t.get(k, 0) for k, s in revenue if k != "SUB")
        o = sum(t.get(k, 0) for k in expenses)
        print(f"  {label:13s} revenue {r:>12,.0f}  opex {o:>11,.0f}  NOI {r - o:>12,.0f}")
    for d in roll_dates:
        print(f"  rent roll {d}: {occ_fn(d)}")


# ---------------------------------------------------------------- C: suburban office

C_NAME = "Test Suburban Office Park C"
C_ADDR = "2200 Sample Parkway, Testville, XX 00000 (fictional)"
C_NRA = 42_000
C_SUITES = [("101", 4_500), ("110", 3_200), ("120", 5_800), ("201", 7_000), ("210", 3_500), ("220", 4_000),
            ("301", 6_000), ("310", 4_200), ("320", 3_800)]
C_LEASES = [
    Lease("101", "Sample Dental Group", 4_500, date(2019, 1, 1), date(2028, 12, 31), 27.00, base_year=2019),
    Lease("110", "Example Insurance Agency", 3_200, date(2021, 7, 1), date(2026, 6, 30), 26.50, base_year=2021),
    Lease("110", "Example Insurance Agency", 3_200, date(2026, 7, 1), date(2031, 6, 30), 29.00, base_year=2026,
          free=2, ti_psf=15.0, lc_rate=0.03, note="Renewal effective 2026-07-01"),
    Lease("120", "Test Engineering PLLC", 5_800, date(2025, 2, 1), date(2032, 1, 31), 28.50, base_year=2025,
          free=6, ti_psf=45.0, lc_rate=0.06),
    Lease("201", "Demo Software Inc", 7_000, date(2018, 4, 1), date(2025, 3, 31), 25.00, base_year=2018),
    Lease("201", "Fictional Health Partners", 7_000, date(2026, 5, 1), date(2036, 4, 30), 30.00, base_year=2026,
          free=8, ti_psf=60.0, lc_rate=0.06),
    Lease("210", "Mock Accounting LLP", 3_500, date(2022, 1, 1), date(2027, 12, 31), 27.50, base_year=2022),
    Lease("220", "Placeholder Staffing Co", 4_000, date(2024, 9, 1), date(2029, 8, 31), 28.00, base_year=2024,
          free=4, ti_psf=40.0, lc_rate=0.06),
    Lease("301", "Example Wealth Advisors", 6_000, date(2020, 10, 1), date(2030, 9, 30), 29.50, base_year=2020),
    Lease("310", "Test Title Company", 4_200, date(2017, 6, 1), date(2027, 5, 31), 26.00, base_year=2017),
]
C_STOP = {2017: 8.40, 2018: 8.60, 2019: 8.85, 2020: 9.00, 2021: 9.10, 2022: 9.40, 2023: 9.80, 2024: 10.15,
          2025: 10.50, 2026: 10.85}  # operating expenses per RSF, the base-year stop basis
C_TAX = {2023: 3.10, 2024: 3.20, 2025: 3.30, 2026: 3.40}
C_INS = {2023: 0.55, 2024: 0.60, 2025: 0.70, 2026: 0.72}
C_UTIL = {2023: 2.10, 2024: 2.15, 2025: 2.20, 2026: 2.30}  # at full occupancy; 40% fixed
C_JAN = {2023: 1.20, 2024: 1.24, 2025: 1.28, 2026: 1.32}  # occupied space only
C_RM = {2023: 1.40, 2024: 1.45, 2025: 1.50, 2026: 1.55}
C_PAY = {2023: 0.90, 2024: 0.93, 2025: 0.96, 2026: 1.00}
C_GA = {2023: 18_000, 2024: 18_500, 2025: 19_000, 2026: 19_500}
C_PARK = {2023: 1_500, 2024: 1_550, 2025: 1_600, 2026: 1_700}  # reserved parking, per month
C_REVENUE = [("Base Rental Revenue", 1), ("Free Rent", -1), ("Operating Expense Recoveries", 1),
             ("Parking Income", 1)]
C_EXPENSES = ["Real Estate Taxes", "Insurance", "Utilities", "Janitorial", "Repairs & Maintenance", "Payroll - Engineering",
              "Management Fee", "General & Administrative"]
C_BELOW = ["Tenant Improvements", "Leasing Commissions"]


def c_month(y: int, m: int) -> dict[str, float]:
    d = month_end(y, m)
    rent = free = rec = ti = lc = 0.0
    occ_sf = 0
    for s, _ in C_SUITES:
        x = lease_on(C_LEASES, s, d)
        if x is None:
            continue
        occ_sf += x.sf
        r = annual_rent(x, d) / 12
        rent += r
        if in_free(x, d):
            free += r
        rec += max(0.0, C_STOP[y] - C_STOP[x.base_year]) * x.sf / 12
    for x in C_LEASES:
        if (x.start.year, x.start.month) == (y, m):
            ti += x.ti_psf * x.sf
            lc += x.lc_rate * term_rent(x)
    occ = occ_sf / C_NRA
    egi = rent - free + rec + C_PARK[y]
    lines = {
        "Base Rental Revenue": rent, "Free Rent": free, "Operating Expense Recoveries": rec, "Parking Income": C_PARK[y],
        "Real Estate Taxes": C_NRA * C_TAX[y] / 12, "Insurance": C_NRA * C_INS[y] / 12,
        "Utilities": C_NRA * C_UTIL[y] * (0.4 + 0.6 * occ) / 12, "Janitorial": C_NRA * C_JAN[y] * occ / 12,
        "Repairs & Maintenance": C_NRA * C_RM[y] / 12, "Payroll - Engineering": C_NRA * C_PAY[y] / 12,
        "Management Fee": 0.035 * egi, "General & Administrative": C_GA[y] / 12,
        "Tenant Improvements": ti, "Leasing Commissions": lc,
    }
    return {k: round(v, 2) for k, v in lines.items()}


def c_roll(d: date) -> list[list]:
    rows: list[list] = [["Suite", "Tenant", "RSF", "Lease Start", "Lease Expiration", "Annual Rent", "Rent $/RSF",
                         "Base Year", "Free Rent Through", "Notes"]]
    for s, sf in C_SUITES:
        x = lease_on(C_LEASES, s, d)
        if x is None:
            rows.append([s, "VACANT", sf, "", "", 0, 0.0, "", "", ""])
            continue
        r = annual_rent(x, d)
        free_to = (add_months(x.start, x.free) - timedelta(days=1)).isoformat() if x.free else ""
        rows.append([s, x.tenant, sf, x.start.isoformat(), x.end.isoformat(), round(r), round(r / sf, 2),
                     str(x.base_year), free_to, x.note])
    occ = sum(r[2] for r in rows[1:] if r[1] != "VACANT")
    rows.append(["TOTAL", f"{occ / C_NRA:.1%} leased", C_NRA, "", "", round(sum(r[5] for r in rows[1:])), "", "", "", ""])
    return rows


def write_c(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    w: list[Path] = []
    sub = [C_ADDR, "Owner: Example Office Owner LLC (fictional)", "Calendar years. Accrual basis. Leases are full-service "
           "gross with tenants paying their share of operating expenses above a base year."]
    p = out / "C_operating_statements_2023-2025.xlsx"
    xlsx(p, f"{C_NAME} - Operating Statement", sub,
         stmt_rows([(f"FY{y}", total(c_month, year_months(y))) for y in (2023, 2024, 2025)], C_REVENUE, C_EXPENSES, C_BELOW))
    w.append(p)
    cols = [(month_end(2026, m).strftime("%b-%y"), c_month(2026, m)) for m in range(1, 10)]
    cols.append(("YTD Sep-26", total(c_month, year_months(2026, 9))))
    p = out / "C_operating_statement_2026_YTD_Sep.xlsx"
    xlsx(p, f"{C_NAME} - Operating Statement, Nine Months Ended September 30, 2026", sub, stmt_rows(
        cols, C_REVENUE, C_EXPENSES, C_BELOW), widths=(34, 11))
    w.append(p)
    widths = [30, 120, 44, 56, 62, 58, 46, 40, 66, 150]
    for d in (date(2024, 12, 31), date(2025, 12, 31)):
        pdf = Pdf(landscape=True)
        pdf.head([f"{C_NAME} - Rent Roll as of {d:%B %-d, %Y}", C_ADDR, f"Rentable area {C_NRA:,} RSF. Full-service "
                  "gross with base-year expense stops."])
        pdf_table(pdf, c_roll(d), widths)
        p = out / f"C_rent_roll_{d:%Y-%m-%d}.pdf"
        pdf.output(str(p))
        w.append(p)
    p = out / "C_rent_roll_2026-09-30.xlsx"
    xlsx(p, f"{C_NAME} - Rent Roll as of September 30, 2026", [C_ADDR, f"Rentable area {C_NRA:,} RSF."],
         c_roll(AS_OF), widths=(10, 16))
    w.append(p)
    t = total(c_month, trailing(2024, 3))
    noi = sum(s * t[k] for k, s in C_REVENUE) - sum(t[k] for k in C_EXPENSES)
    stab_noi = 0.91 * C_NRA * 28.0 + 12 * C_PARK[2024] - sum(t[k] for k in C_EXPENSES) * 1.08
    as_is, stab = round(noi / 0.0775 + 0, -5), round(stab_noi / 0.0750, -5)
    pdf = Pdf()
    pdf.head(["Appraisal Report - Summary", C_NAME, C_ADDR, "Date of value: March 31, 2024. Interest appraised: "
              "leased fee.", "Appraiser: [PLACEHOLDER - no sign-off given]"])
    pdf.para(f"Three-storey suburban office building, {C_NRA:,} RSF on 3.2 acres, built 2001, renovated lobby 2019, "
             "parking ratio 4.0 per 1,000 RSF. Nine suites. Leases are full-service gross with base-year stops.")
    pdf.para("Occupancy at the date of value: 67.6% (28,400 RSF leased). The market is recovering; the appraiser "
             "expects lease-up to 91% within 30 months with free rent of 4 to 8 months and TI of $40-60/RSF.")
    pdf.grid([["Income capitalization", "As is", "As stabilized"],
              ["Effective gross income", round(sum(s * t[k] for k, s in C_REVENUE)), round(stab_noi + sum(t[k] for k in C_EXPENSES) * 1.08)],
              ["Total Operating Expenses", -round(sum(t[k] for k in C_EXPENSES)), -round(sum(t[k] for k in C_EXPENSES) * 1.08)],
              ["Net Operating Income", round(noi), round(stab_noi)],
              ["Capitalization rate", "7.75%", "7.50%"],
              ["Discount rate (10-year DCF)", "9.00%", "9.00%"],
              ["Terminal capitalization rate", "8.00%", "8.00%"],
              ["Market rent, $/RSF/yr full service", "28.00", "28.00"],
              ["MARKET VALUE", f"${as_is:,.0f}", f"${stab:,.0f}"],
              ["Date of value", "March 31, 2024", "September 30, 2026"]], first_w=210, size=9)
    p = out / "C_appraisal_2024.pdf"
    pdf.output(str(p))
    w.append(p)
    summary(C_NAME, c_month, C_REVENUE, C_EXPENSES,
            lambda d: f"{(o := sum(sf for s, sf in C_SUITES if lease_on(C_LEASES, s, d))):,} RSF leased ({o / C_NRA:.1%})",
            (date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31), AS_OF))
    print(f"  appraisal as is {as_is:,.0f}, as stabilized {stab:,.0f}")
    return w


# ---------------------------------------------------------------- D: grocery-anchored retail

D_NAME = "Test Neighborhood Retail Center D"
D_ADDR = "85 Example Market Street, Testville, XX 00000 (fictional)"
D_NRA = 58_000
D_ANCHOR = "A0"
D_SUITES = [("A0", 32_000), ("A1", 1_200), ("A2", 1_800), ("A3", 2_400), ("A4", 1_500), ("A5", 3_000), ("A6", 2_100),
            ("A7", 1_600), ("A8", 2_400), ("A9", 4_000), ("A10", 6_000)]
D_LEASES = [
    Lease("A0", "Example Fresh Market", 32_000, date(2008, 3, 1), date(2028, 2, 29), 9.50, bump=0.0,
          note="Anchor. Closed store 2026-04-30; dark, rent paying"),
    Lease("A1", "Sample Nail Studio", 1_200, date(2021, 5, 1), date(2026, 4, 30), 24.00),
    Lease("A1", "Sample Nail Studio", 1_200, date(2026, 5, 1), date(2031, 4, 30), 26.50, note="Renewal"),
    Lease("A2", "Test Pizza Kitchen", 1_800, date(2020, 2, 1), date(2030, 1, 31), 22.00, moved_out=date(2025, 8, 31),
          note="In default from May 2025"),
    Lease("A2", "Example Coffee Co", 1_800, date(2025, 11, 1), date(2035, 10, 31), 25.00, free=3, ti_psf=35.0,
          lc_rate=0.06),
    Lease("A3", "Demo Pharmacy Express", 2_400, date(2018, 9, 1), date(2028, 8, 31), 21.00,
          half_rent_from=date(2026, 7, 1), note="Co-tenancy: 50% rent from 2026-07-01 while the anchor is dark"),
    Lease("A4", "Mock Mobile Wireless", 1_500, date(2022, 3, 1), date(2027, 2, 28), 26.00),
    Lease("A5", "Fictional Fitness", 3_000, date(2019, 6, 1), date(2029, 5, 31), 17.50,
          half_rent_from=date(2026, 7, 1), note="Co-tenancy: 50% rent from 2026-07-01 while the anchor is dark"),
    Lease("A6", "Placeholder Cleaners", 2_100, date(2016, 4, 1), date(2026, 3, 31), 19.00, moved_out=date(2026, 3, 31)),
    Lease("A8", "Test Dental Care", 2_400, date(2023, 1, 1), date(2032, 12, 31), 23.00),
    Lease("A9", "Sample Pet Supply", 4_000, date(2017, 11, 1), date(2027, 10, 31), 16.00),
    Lease("A10", "Demo Discount Store", 6_000, date(2015, 8, 1), date(2030, 7, 31), 12.50),
]
D_TAX = {2023: 2.40, 2024: 2.48, 2025: 2.55, 2026: 2.62}
D_INS = {2023: 0.38, 2024: 0.42, 2025: 0.50, 2026: 0.54}
D_CAM = {2023: 1.65, 2024: 1.70, 2025: 1.78, 2026: 1.84}
D_PCT = {2023: 38_000, 2024: 41_000, 2025: 22_000, 2026: 0}  # anchor percentage rent, booked each February
D_DEFAULT = [(2025, 5), (2025, 6), (2025, 7), (2025, 8)]  # Test Pizza Kitchen billed but not paid
D_REVENUE = [("Minimum Rent", 1), ("Percentage Rent", 1), ("Real Estate Tax Recoveries", 1), ("Insurance Recoveries", 1),
             ("CAM Recoveries", 1), ("CAM Administrative Fee", 1), ("Free Rent", -1), ("Bad Debt", -1)]
D_EXPENSES = ["Real Estate Taxes", "Insurance", "Common Area Maintenance", "Common Area Utilities", "Repairs & Maintenance",
              "Management Fee", "General & Administrative", "Leasing Commissions"]
D_BELOW = ["Parking Lot Resurfacing"]


def d_month(y: int, m: int) -> dict[str, float]:
    d = month_end(y, m)
    rent = free = 0.0
    occ_sf = shop_sf = 0
    bad = 0.0
    lc = 0.0
    for s, _ in D_SUITES:
        x = lease_on(D_LEASES, s, d)
        if x is None:
            continue
        occ_sf += x.sf
        shop_sf += 0 if s == D_ANCHOR else x.sf
        r = annual_rent(x, d) / 12
        rent += r
        if in_free(x, d):
            free += r
        if x.tenant == "Test Pizza Kitchen" and (y, m) in D_DEFAULT:
            bad += r * 1.0
    for x in D_LEASES:
        if (x.start.year, x.start.month) == (y, m):
            lc += x.lc_rate * term_rent(x)
    share = occ_sf / D_NRA
    tax, ins, cam = (D_NRA * t[y] / 12 for t in (D_TAX, D_INS, D_CAM))
    admin = 0.15 * cam * shop_sf / D_NRA
    if (y, m) in D_DEFAULT:
        bad += (tax + ins + cam) * 1_800 / D_NRA
    pct = D_PCT[y - 1] if m == 2 and y - 1 in D_PCT else 0.0
    egi = rent + pct + (tax + ins + cam) * share + admin - free - bad
    lines = {
        "Minimum Rent": rent, "Percentage Rent": pct, "Real Estate Tax Recoveries": tax * share,
        "Insurance Recoveries": ins * share, "CAM Recoveries": cam * share, "CAM Administrative Fee": admin,
        "Free Rent": free, "Bad Debt": bad,
        "Real Estate Taxes": tax, "Insurance": ins, "Common Area Maintenance": cam,
        "Common Area Utilities": D_NRA * 0.35 / 12, "Repairs & Maintenance": 21_000 / 12 * (1.04 ** (y - 2023)),
        "Management Fee": 0.04 * egi, "General & Administrative": 14_000 / 12, "Leasing Commissions": lc,
        "Parking Lot Resurfacing": 85_000.0 if (y, m) == (2025, 8) else 0.0,
    }
    return {k: round(v, 2) for k, v in lines.items()}


def d_roll(d: date) -> list[list]:
    rows: list[list] = [["Unit", "Tenant", "Status", "SF", "Lease Start", "Lease Expiration", "Annual Minimum Rent",
                         "Rent $/SF", "Recovery Type", "Notes"]]
    for s, sf in D_SUITES:
        x = lease_on(D_LEASES, s, d)
        if x is None:
            rows.append([s, "VACANT", "Vacant", sf, "", "", 0, 0.0, "", ""])
            continue
        r = annual_rent(x, d)
        status = "Occupied"
        if s == D_ANCHOR and d > date(2026, 4, 30):
            status = "Dark - rent paying"
        elif x.tenant == "Test Pizza Kitchen" and d >= date(2025, 5, 1):
            status = "Occupied - in default"
        note = x.note if (s == D_ANCHOR and d > date(2026, 4, 30)) or s != D_ANCHOR else "Anchor"
        if (x.half_rent_from and d < x.half_rent_from) or (x.tenant == "Test Pizza Kitchen" and d < date(2025, 5, 1)):
            note = ""
        if x.free and in_free(x, d):
            note = f"Free rent through {add_months(x.start, x.free) - timedelta(days=1)}"
        rows.append([s, x.tenant, status, sf, x.start.isoformat(), x.end.isoformat(), round(r), round(r / sf, 2), "NNN",
                     note])
    occ = sum(r[3] for r in rows[1:] if r[2] != "Vacant")
    rows.append(["TOTAL", "", f"{occ / D_NRA:.1%} leased", D_NRA, "", "", round(sum(r[6] for r in rows[1:])), "", "", ""])
    return rows


def write_d(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    w: list[Path] = []
    pdf = Pdf(landscape=True)
    pdf.head([D_NAME, "Statement of Operations - Years Ended December 31, 2023, 2024 and 2025", D_ADDR,
              "Accrual basis. Expenses and deductions shown in parentheses. All leases NNN."])
    pdf.grid(stmt_rows([(f"{y}", total(d_month, year_months(y))) for y in (2023, 2024, 2025)], D_REVENUE, D_EXPENSES,
                       D_BELOW, revenue_total="Total Income", negative_expenses=True), first_w=200, size=8)
    pdf.ln(8)
    pdf.para("Notes: Test Pizza Kitchen (unit A2) stopped paying in May 2025 and left August 31, 2025; billed rent and "
             "recoveries May-August written off as bad debt. Unit A2 re-let to Example Coffee Co from November 1, 2025 "
             "(leasing commission paid November 2025). Parking lot resurfaced August 2025.", 8)
    p = out / "D_statement_of_operations_2023-2025.pdf"
    pdf.output(str(p))
    w.append(p)
    ms = trailing(2026, 9)
    cols = [(month_end(y, m).strftime("%b-%y"), d_month(y, m)) for y, m in ms]
    cols.append(("T-12 Total", total(d_month, ms)))
    p = out / "D_T12_Oct2025-Sep2026.xlsx"
    xlsx(p, f"{D_NAME} - Trailing Twelve Month Operating Statement", [D_ADDR, "October 2025 through September 2026. "
         "Accrual basis."], stmt_rows(cols, D_REVENUE, D_EXPENSES, D_BELOW, revenue_total="Total Income"), widths=(32, 11))
    w.append(p)
    for d in (date(2024, 12, 31), date(2025, 12, 31), AS_OF):
        p = out / f"D_rent_roll_{d:%Y-%m-%d}.xlsx"
        xlsx(p, f"{D_NAME} - Rent Roll as of {d:%B %-d, %Y}", [D_ADDR, f"Gross leasable area {D_NRA:,} SF."], d_roll(d),
             widths=(8, 22))
        w.append(p)
    t = total(d_month, year_months(2023)) | {}
    t24 = total(d_month, trailing(2024, 6))
    noi = sum(s * t24[k] for k, s in D_REVENUE) - sum(t24[k] for k in D_EXPENSES)
    value = round(noi / 0.07, -5)
    pdf = Pdf()
    pdf.head(["Appraisal Report - Summary", D_NAME, D_ADDR, "Date of value: June 30, 2024. Interest appraised: leased "
              "fee, as is.", "Appraiser: [PLACEHOLDER - no sign-off given]"])
    pdf.para(f"Grocery-anchored neighborhood shopping center, {D_NRA:,} SF GLA on 6.8 acres, built 1999. Anchored by "
             "Example Fresh Market (32,000 SF, lease to February 2028, no renewal options exercised). Ten shop units. "
             "All leases NNN. Two shop tenants have co-tenancy clauses tied to the anchor operating.")
    pdf.para("Occupancy at the date of value: 97.2%. Anchor sales have softened; percentage rent is declining.")
    pdf.grid([["Income capitalization", "As is"],
              ["Effective gross income", round(sum(s * t24[k] for k, s in D_REVENUE))],
              ["Total Operating Expenses", -round(sum(t24[k] for k in D_EXPENSES))],
              ["Net Operating Income", round(noi)],
              ["Capitalization rate", "7.00%"],
              ["Discount rate (10-year DCF)", "8.25%"],
              ["Terminal capitalization rate", "7.50%"],
              ["Market rent, shop space $/SF/yr NNN", "24.00"],
              ["MARKET VALUE, AS IS", f"${value:,.0f}"]], first_w=250, size=9)
    p = out / "D_appraisal_2024.pdf"
    pdf.output(str(p))
    w.append(p)
    del t
    summary(D_NAME, d_month, D_REVENUE, D_EXPENSES,
            lambda d: f"{(o := sum(sf for s, sf in D_SUITES if lease_on(D_LEASES, s, d))):,} SF leased ({o / D_NRA:.1%})",
            (date(2024, 12, 31), date(2025, 12, 31), AS_OF))
    print(f"  appraisal value {value:,.0f} (NOI {noi:,.0f} at 7.00%)")
    return w


# ---------------------------------------------------------------- E: garden multifamily

E_NAME = "Test Garden Apartments E"
E_ADDR = "17 Sample Meadow Lane, Testville, XX 00000 (fictional)"
E_PLANS = {"A1": ("1 BR / 1 BA", 650, 1_150, 175), "B1": ("2 BR / 2 BA", 925, 1_450, 200),
           "C1": ("3 BR / 2 BA", 1_150, 1_725, 225)}  # description, SF, 2023 market rent, renovated premium
E_MKT = {2021: 0.93, 2022: 0.97, 2023: 1.00, 2024: 1.03, 2025: 1.045, 2026: 1.07}
E_LAYOUT = ["A1", "A1", "B1", "B1", "B1", "C1", "A1", "A1", "B1", "B1", "B1", "C1"]  # each floor, units x01-x12
E_UNITS = [(f"{fl}{i + 1:02d}", plan) for fl in (1, 2, 3, 4) for i, plan in enumerate(E_LAYOUT)]
E_RENO_START = date(2025, 4, 1)
E_RENO_COST = 12_000.0


def e_market(plan: str, d: date, renovated: bool) -> float:
    return round(E_PLANS[plan][2] * E_MKT[d.year] + (E_PLANS[plan][3] if renovated else 0))


@dataclass(frozen=True)
class UnitLease:
    start: date
    end: date
    rent: float
    renovated: bool
    concession: float
    resident: str


def e_schedule(idx: int, unit: str, plan: str) -> tuple[list[UnitLease], list[date], list[date]]:
    """Leases, move-out months and renovation starts for one unit, 2021 to 2026 (deterministic)."""
    leases: list[UnitLease] = []
    moveouts: list[date] = []
    renos: list[date] = []
    s = date(2021, (idx * 5) % 12 + 1, 1)
    rent = round(e_market(plan, s, False) * 0.97)
    renov, new, n, resident = False, False, 0, 1
    while s < date(2027, 1, 1):
        e = add_months(s, 12) - timedelta(days=1)
        conc = rent if new and date(2025, 7, 1) <= s <= date(2026, 3, 31) else 0.0
        leases.append(UnitLease(s, e, rent, renov, conc, f"Test Resident {unit}-{resident}"))
        n += 1
        nxt = e + timedelta(days=1)
        if (idx * 7 + n * 3) % 10 < 5:  # renews
            s, new = nxt, False
            rent = round(min(rent * 1.035, e_market(plan, s if s.year <= 2026 else date(2026, 1, 1), renov)))
            continue
        moveouts.append(e)
        reno_now = not renov and idx % 5 != 0 and nxt >= E_RENO_START
        if reno_now:
            renos.append(nxt)
        s = add_months(nxt, 3 if reno_now else 1)
        renov = renov or reno_now
        rent = e_market(plan, s if s.year <= 2026 else date(2026, 1, 1), renov)
        new, resident = True, resident + 1
    return leases, moveouts, renos


E_SCHED = {u: e_schedule(i, u, p) for i, (u, p) in enumerate(E_UNITS)}


def e_unit(unit: str, d: date) -> tuple[str, UnitLease | None, bool]:
    """Status at a month end: occupied (with its lease), down (renovation) or vacant; and whether renovated."""
    leases, _, renos = E_SCHED[unit]
    for x in leases:
        if x.start <= d <= x.end:
            return "Occupied", x, x.renovated
    for r in renos:
        if r <= d < add_months(r, 3):
            return "Down - renovation", None, True
    renovated = any(r <= d for r in renos)
    return "Vacant", None, renovated


E_REVENUE = [("Gross Potential Rent", 1), ("Loss to Lease", -1), ("Vacancy Loss", -1), ("Concessions", -1),
             ("Bad Debt", -1), ("SUB", "Net Rental Income"), ("Utility Reimbursements", 1), ("Other Income", 1)]
E_EXPENSES = ["Real Estate Taxes", "Insurance", "Utilities", "Repairs & Maintenance", "Turnover / Make Ready", "Payroll",
              "Management Fee", "Marketing", "General & Administrative"]
E_BELOW = ["Unit Renovations", "Replacement Reserves"]


def e_month(y: int, m: int) -> dict[str, float]:
    d = month_end(y, m)
    gpr = ltl = vac = conc = rent = 0.0
    occ = moves = renos = 0
    for unit, plan in E_UNITS:
        status, x, renovated = e_unit(unit, d)
        mkt = e_market(plan, d, renovated)
        gpr += mkt
        if x is None:
            vac += mkt
            continue
        occ += 1
        ltl += mkt - x.rent
        rent += x.rent
        if (x.start.year, x.start.month) == (y, m):
            conc += x.concession
        _, mo, rs = E_SCHED[unit]
    for unit, _ in E_UNITS:
        _, mo, rs = E_SCHED[unit]
        moves += sum(1 for z in mo if (z.year, z.month) == (y, m))
        renos += sum(1 for z in rs if (z.year, z.month) == (y, m))
    bad = 0.006 * rent
    n = len(E_UNITS)
    g = 1.035 ** (y - 2023)
    egi = gpr - ltl - vac - conc - bad + 55 * occ + 18 * occ
    lines = {
        "Gross Potential Rent": gpr, "Loss to Lease": ltl, "Vacancy Loss": vac, "Concessions": conc, "Bad Debt": bad,
        "Utility Reimbursements": 55 * occ, "Other Income": 18 * occ,
        "Real Estate Taxes": 68_000 / 12 * (1.06 if y >= 2026 else 1.0) * g, "Insurance": 26_000 / 12 * (1.25 if y >= 2025 else 1.0) * g,
        "Utilities": 110 * n * g, "Repairs & Maintenance": 42_000 / 12 * g, "Turnover / Make Ready": 650 * moves,
        "Payroll": 96_000 / 12 * g, "Management Fee": 0.04 * egi, "Marketing": 6_000 / 12 * (1.8 if y == 2025 else 1.0),
        "General & Administrative": 15_000 / 12 * g,
        "Unit Renovations": E_RENO_COST * renos, "Replacement Reserves": 300 * n / 12,
    }
    return {k: round(v, 2) for k, v in lines.items()}


def e_roll(d: date) -> tuple[list[list], list[list]]:
    rows: list[list] = [["Unit", "Floor Plan", "SF", "Status", "Resident", "Lease Start", "Lease End", "Market Rent",
                         "Lease Rent", "Notes"]]
    by: dict[str, dict] = {p: {"units": 0, "occ": 0, "vac": 0, "down": 0, "mkt": 0.0, "rent": 0.0} for p in E_PLANS}
    for unit, plan in E_UNITS:
        status, x, renovated = e_unit(unit, d)
        mkt = e_market(plan, d, renovated)
        b = by[plan]
        b["units"] += 1
        b["mkt"] += mkt
        note = "Renovated" if renovated else ""
        if x is None:
            b["down" if status.startswith("Down") else "vac"] += 1
            rows.append([unit, plan, E_PLANS[plan][1], status, "VACANT", "", "", mkt, 0, note])
            continue
        b["occ"] += 1
        b["rent"] += x.rent
        if x.concession and x.start <= d < add_months(x.start, 1):
            note = (note + "; " if note else "") + "1 month free"
        rows.append([unit, plan, E_PLANS[plan][1], status, x.resident, x.start.isoformat(), x.end.isoformat(), mkt,
                     round(x.rent), note])
    summ: list[list] = [["Floor Plan", "Description", "Units", "SF", "Total SF", "Occupied", "Vacant", "Down",
                         "% Occupied", "Avg Market Rent", "Avg Lease Rent"]]
    for p, b in by.items():
        summ.append([p, E_PLANS[p][0], b["units"], E_PLANS[p][1], b["units"] * E_PLANS[p][1], b["occ"], b["vac"],
                     b["down"], f"{b['occ'] / b['units']:.1%}", round(b["mkt"] / b["units"]),
                     round(b["rent"] / b["occ"]) if b["occ"] else 0])
    tu = sum(b["units"] for b in by.values())
    to = sum(b["occ"] for b in by.values())
    summ.append(["TOTAL", "", tu, "", sum(r[4] for r in summ[1:]), to, sum(b["vac"] for b in by.values()),
                 sum(b["down"] for b in by.values()), f"{to / tu:.1%}", round(sum(b["mkt"] for b in by.values()) / tu),
                 round(sum(b["rent"] for b in by.values()) / to)])
    return rows, summ


def write_e(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    w: list[Path] = []
    p = out / "E_operating_statements_2023-2025.xlsx"
    xlsx(p, f"{E_NAME} - Annual Operating Statements", [E_ADDR, "Calendar years. Accrual basis. 48 units."],
         stmt_rows([(f"{y} Actual", total(e_month, year_months(y))) for y in (2023, 2024, 2025)], E_REVENUE, E_EXPENSES,
                   E_BELOW))
    w.append(p)
    cols = [(month_end(2026, m).strftime("%b %Y"), e_month(2026, m)) for m in range(1, 10)]
    cols.append(("YTD Sep 2026", total(e_month, year_months(2026, 9))))
    pdf = Pdf(landscape=True)
    pdf.head([E_NAME, "Operating Statement - Nine Months Ended September 30, 2026", E_ADDR,
              "Monthly actuals, accrual basis."])
    pdf.grid(stmt_rows(cols, E_REVENUE, E_EXPENSES, E_BELOW), first_w=150, size=6.6)
    p = out / "E_operating_statement_2026_YTD_Sep.pdf"
    pdf.output(str(p))
    w.append(p)
    for d in (date(2024, 12, 31), date(2025, 12, 31), AS_OF):
        rows, summ = e_roll(d)
        title = f"{E_NAME} - Rent Roll as of {d:%B %-d, %Y}"
        if d.year == 2024:
            p = out / f"E_rent_roll_{d:%Y-%m-%d}.xlsx"
            xlsx(p, title, [E_ADDR, "Unit-level rent roll; floor plan summary at the bottom."],
                 rows + [[], ["FLOOR PLAN SUMMARY"]] + summ, widths=(10, 12))
        else:
            pdf = Pdf(landscape=True)
            pdf.head([title, E_ADDR, "Unit-level rent roll. Floor plan summary on the last page."])
            pdf_table(pdf, rows, [36, 50, 36, 92, 112, 62, 62, 56, 56, 110], size=7)
            pdf.add_page()
            pdf.set_font("Helvetica", "B", 11)
            pdf.cell(0, 16, f"Floor Plan Summary as of {d:%B %-d, %Y}", new_x="LMARGIN", new_y="NEXT")
            pdf_table(pdf, summ, [56, 80, 40, 40, 56, 52, 48, 44, 60, 80, 80], size=8)
            p = out / f"E_rent_roll_{d:%Y-%m-%d}.pdf"
            pdf.output(str(p))
        w.append(p)
    t = total(e_month, trailing(2023, 9))
    egi = sum(s * t[k] for k, s in E_REVENUE if k != "SUB")
    opex = sum(t[k] for k in E_EXPENSES)
    value = round((egi - opex) / 0.055, -5)
    _, summ = e_roll(date(2023, 9, 30))
    pdf = Pdf()
    pdf.head(["Appraisal Report - Summary", E_NAME, E_ADDR, "Date of value: September 30, 2023. Interest appraised: "
              "fee simple, as is.", "Appraiser: [PLACEHOLDER - no sign-off given]"])
    pdf.para("Garden-style apartment community, 48 units in one four-storey walk-up building on 2.9 acres, built 1988. "
             "16 one-bedroom (650 SF), 24 two-bedroom (925 SF) and 8 three-bedroom (1,150 SF) units; 41,800 SF net "
             "rentable. Classic interiors; the owner plans to renovate units at turnover from 2025.")
    pdf.para(f"Occupancy at the date of value: {summ[-1][8]}.")
    pdf.grid([["Income capitalization (trailing 12 months)", "As is"],
              ["Effective gross income", round(egi)],
              ["Total Operating Expenses", -round(opex)],
              ["Net Operating Income", round(egi - opex)],
              ["Capitalization rate", "5.50%"],
              ["Discount rate (10-year DCF)", "7.25%"],
              ["Terminal capitalization rate", "6.00%"],
              ["Market rent, average per unit per month", f"{round(sum(e_market(p, date(2023, 9, 30), False) for _, p in E_UNITS) / 48):,}"],
              ["MARKET VALUE, AS IS", f"${value:,.0f}"]], first_w=250, size=9)
    p = out / "E_appraisal_2023.pdf"
    pdf.output(str(p))
    w.append(p)
    summary(E_NAME, e_month, E_REVENUE, E_EXPENSES,
            lambda d: f"{e_roll(d)[1][-1][5]} of 48 units occupied ({e_roll(d)[1][-1][8]}), "
                      f"{e_roll(d)[1][-1][7]} down", (date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31), AS_OF))
    print(f"  appraisal value {value:,.0f} (NOI {egi - opex:,.0f} at 5.50%)")
    return w


def main(out: Path) -> None:
    written = write_c(out / C_NAME) + write_d(out / D_NAME) + write_e(out / E_NAME)
    print()
    for p in written:
        print(p)
    print(f"\n{BANNER}\nFolder for the batch: {out}  (value at {AS_OF})")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("test_folders/Synthetic Portfolio 2026-09"))
