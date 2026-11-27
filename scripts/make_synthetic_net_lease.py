"""Synthetic test documents for a small multi-tenant industrial net-lease loan (loan monitor dashboard testing).

Writes 9 files: an origination appraisal summary (2023), three operating statements (annual 2022-2024 with a 2025
budget, monthly 2025, monthly 2026 year to date through September) and five rent rolls (2023-12-31 to 2026-09-30).

Every figure comes from one tenant schedule, so the rent rolls tie to the statements. The story the history tells:

* 2023-2024 stable, 89% leased (suite 170 vacant).
* 2024: Sample HVAC Supply renews early at a higher rent (an extension and a rent change between rolls).
* April 2025: Example Logistics Co (12,000 SF, the largest tenant) leaves; occupancy falls to 70%.
* 2025: insurance up 40% and taxes reassessed up 12%; the landlord carries the vacant share of NNN costs.
* October 2025: Fictional Print Works' lease ends; month to month, then leaves end of June 2026.
* March 2026: Test Brewing Supply leases the long-vacant suite 170 (a new tenant).
* At 2026-09-30: 67% leased; Demo Cold Storage (10,000 SF) expires 2027-08-31, Placeholder Auto Parts 2026-12-31.

So the monitor should flag NOI down year over year and against the appraisal, occupancy down, departures, opex up,
and lease rollover in the next 12 months.

    .venv/bin/python scripts/make_synthetic_net_lease.py OUT_DIR
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import openpyxl
from fpdf import FPDF
from openpyxl.styles import Font

BANNER = "SYNTHETIC TEST DOCUMENT - NOT FOR USE. No real property, borrower, or market data."
PROPERTY = "Test Flex Industrial Center B"
ADDRESS = "400 Example Commerce Drive, Testville, XX 00000 (fictional)"
OWNER = "Example Industrial Owner LLC (fictional)"
PREFIX = "synthetic_net_lease_B"
NRA = 64_000

# recoverable NNN costs per SF of NRA a year, by calendar year
TAX_PSF = {2022: 1.40, 2023: 1.40, 2024: 1.44, 2025: 1.61, 2026: 1.61}
INS_PSF = {2022: 0.42, 2023: 0.45, 2024: 0.47, 2025: 0.66, 2026: 0.70}
CAM_PSF = {2022: 0.85, 2023: 0.88, 2024: 0.90, 2025: 0.93, 2026: 0.96}
# landlord, not recoverable
MGMT_RATE = 0.03  # of base rent + recoveries
REPAIRS_YEAR = {2022: 9_000, 2023: 10_000, 2024: 11_000, 2025: 18_000, 2026: 14_000}  # roof / structural
GA_YEAR = {2022: 4_800, 2023: 5_000, 2024: 5_200, 2025: 6_000, 2026: 6_000}
LEASING_YEAR = {2025: 0, 2026: 28_000}  # commission for suite 170, booked March 2026


@dataclass(frozen=True)
class Lease:
    suite: str
    tenant: str
    sf: int
    start: date
    end: date
    psf: float  # starting base rent per SF a year; 3% on each anniversary
    moved_out: date | None = None  # last day in occupancy (holdover / month to month ends here)


LEASES = [
    Lease("100", "Example Logistics Co", 12_000, date(2019, 5, 1), date(2025, 4, 30), 8.25),
    Lease("110", "Test Packaging LLC", 8_000, date(2021, 6, 1), date(2028, 5, 31), 9.50),
    # Sample HVAC: original lease, then an early renewal signed and effective 2024-07-01 at a new rent
    Lease("120", "Sample HVAC Supply", 6_000, date(2020, 3, 1), date(2024, 6, 30), 9.75),
    Lease("120", "Sample HVAC Supply", 6_000, date(2024, 7, 1), date(2029, 6, 30), 11.75),
    Lease("130", "Demo Cold Storage Inc", 10_000, date(2017, 9, 1), date(2027, 8, 31), 7.50),
    Lease("140", "Placeholder Auto Parts", 7_000, date(2022, 1, 1), date(2026, 12, 31), 10.00),
    Lease("150", "Fictional Print Works", 9_000, date(2020, 11, 1), date(2025, 10, 31), 8.75,
          moved_out=date(2026, 6, 30)),
    Lease("160", "Mock Electrical Co", 5_000, date(2023, 4, 1), date(2028, 3, 31), 11.00),
    Lease("170", "Test Brewing Supply", 7_000, date(2026, 3, 1), date(2031, 2, 28), 11.75),
]
SUITES = sorted({(x.suite, x.sf) for x in LEASES})


def month_end(y: int, m: int) -> date:
    return date.fromordinal(date(y + (m == 12), m % 12 + 1, 1).toordinal() - 1)


def lease_on(suite: str, d: date) -> Lease | None:
    for x in LEASES:
        if x.suite == suite and x.start <= d <= (x.moved_out or x.end):
            return x
    return None


def annual_rent(x: Lease, d: date) -> float:
    years = (d.year - x.start.year) - ((d.month, d.day) < (x.start.month, x.start.day))
    return round(x.psf * (1.03 ** max(years, 0)), 2) * x.sf


def month(y: int, m: int) -> dict[str, float]:
    """One month of the property's operations (cash basis, no bad debt)."""
    d = month_end(y, m)
    rent = sum(annual_rent(x, d) for s, _ in SUITES if (x := lease_on(s, d))) / 12
    occ_sf = sum(sf for s, sf in SUITES if lease_on(s, d))
    share = occ_sf / NRA
    tax, ins, cam = (NRA * t[y] / 12 for t in (TAX_PSF, INS_PSF, CAM_PSF))
    rec = (tax + ins + cam) * share
    egi = rent + rec
    lines = {
        "Base Rent": rent,
        "Expense Reimbursements - Taxes": tax * share,
        "Expense Reimbursements - Insurance": ins * share,
        "Expense Reimbursements - CAM": cam * share,
        "Real Estate Taxes": tax,
        "Property Insurance": ins,
        "Common Area Maintenance": cam,
        "Management Fee": MGMT_RATE * egi,
        "Repairs - Roof & Structural": REPAIRS_YEAR[y] / 12,
        "General & Administrative": GA_YEAR[y] / 12,
        "Leasing Commissions": LEASING_YEAR.get(y, 0) if (y, m) == (2026, 3) else 0.0,
    }
    return {k: round(v, 2) for k, v in lines.items()}


REVENUE = ["Base Rent", "Expense Reimbursements - Taxes", "Expense Reimbursements - Insurance",
           "Expense Reimbursements - CAM"]
EXPENSES = ["Real Estate Taxes", "Property Insurance", "Common Area Maintenance", "Management Fee",
            "Repairs - Roof & Structural", "General & Administrative", "Leasing Commissions"]


def total(months: list[tuple[int, int]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for y, m in months:
        for k, v in month(y, m).items():
            out[k] = out.get(k, 0.0) + v
    return out


def statement_rows(cols: list[tuple[str, dict[str, float]]]) -> list[list]:
    """Line rows for a statement: revenue, total revenue, expenses, total expenses, NOI."""
    rows: list[list] = [["", *[c for c, _ in cols]], ["REVENUE"]]
    for k in REVENUE:
        rows.append([k, *[round(d.get(k, 0)) for _, d in cols]])
    rows.append(["Total Revenue", *[round(sum(d.get(k, 0) for k in REVENUE)) for _, d in cols]])
    rows.append(["OPERATING EXPENSES"])
    for k in EXPENSES:
        if any(d.get(k) for _, d in cols):
            rows.append([k, *[round(d.get(k, 0)) for _, d in cols]])
    rows.append(["Total Operating Expenses", *[round(sum(d.get(k, 0) for k in EXPENSES)) for _, d in cols]])
    rows.append(["Net Operating Income", *[round(sum(d.get(k, 0) for k in REVENUE) - sum(d.get(k, 0) for k in EXPENSES))
                                           for _, d in cols]])
    return rows


def year_months(y: int, upto: int = 12) -> list[tuple[int, int]]:
    return [(y, m) for m in range(1, upto + 1)]


# ---------------------------------------------------------------- writers

def xlsx(path: Path, title: str, sub: list[str], rows: list[list], widths: tuple[int, int] = (38, 14)) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Statement" if "Statement" in title else "Rent Roll"
    ws.append([BANNER])
    ws.append([title])
    for s in sub:
        ws.append([s])
    ws.append([])
    first = ws.max_row + 1
    for r in rows:
        ws.append(r)
    ws["A1"].font = Font(bold=True, color="C00000")
    ws["A2"].font = Font(bold=True, size=13)
    for c in ws[first]:
        c.font = Font(bold=True)
    for r in ws.iter_rows(min_row=first + 1):
        label = str(r[0].value or "")
        if label.isupper() or label.startswith(("Total", "Net Operating")):
            r[0].font = Font(bold=True)
        for c in r[1:]:
            if isinstance(c.value, (int, float)):
                c.number_format = "#,##0;(#,##0)" if abs(c.value) >= 100 or c.value == 0 else "#,##0.00"
    ws.column_dimensions["A"].width = widths[0]
    for i in range(2, ws.max_column + 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = widths[1]
    wb.save(path)


class Pdf(FPDF):
    def __init__(self, landscape: bool = False):
        super().__init__(orientation="L" if landscape else "P", unit="pt", format="Letter")
        self.set_auto_page_break(True, 36)
        self.set_margins(30, 30, 30)

    def head(self, lines: list[str]) -> None:
        self.add_page()
        self.set_font("Helvetica", "B", 9)
        self.set_text_color(192, 0, 0)
        self.cell(0, 12, BANNER, new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 18, lines[0], new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 9)
        for t in lines[1:]:
            self.cell(0, 12, t, new_x="LMARGIN", new_y="NEXT")
        self.ln(6)

    def grid(self, rows: list[list], first_w: float = 150, size: float = 7.0) -> None:
        n = max(len(r) for r in rows) - 1
        w = (self.w - 60 - first_w) / max(n, 1)
        for i, r in enumerate(rows):
            label = str(r[0])
            bold = i == 0 or label.isupper() or label.startswith(("Total", "Net Operating"))
            self.set_font("Helvetica", "B" if bold else "", size)
            self.cell(first_w, size + 5, label[:44])
            for c in r[1:]:
                txt = c if isinstance(c, str) else (f"({abs(c):,.0f})" if c < 0 else f"{c:,.0f}")
                self.cell(w, size + 5, txt, align="R")
            self.ln()

    def para(self, text: str, size: float = 9) -> None:
        self.set_font("Helvetica", "", size)
        self.multi_cell(0, size + 4, text, new_x="LMARGIN", new_y="NEXT")
        self.ln(3)


def rent_roll_rows(d: date) -> list[list]:
    head = ["Suite", "Tenant", "Status", "Area (SF)", "Lease Start", "Lease Expiration", "Annual Base Rent",
            "Rent $/SF/Yr", "Monthly Rent", "Lease Type", "Notes"]
    rows: list[list] = [head]
    for s, sf in SUITES:
        x = lease_on(s, d)
        if x is None:
            rows.append([s, "VACANT", "Vacant", sf, "", "", 0, 0, 0, "", ""])
            continue
        rent = annual_rent(x, d)
        note = ""
        if d > x.end:
            note = "Month to month (holdover) since lease expiration"
        elif x.suite == "120" and x.start == date(2024, 7, 1):
            note = "Renewal effective 2024-07-01"
        rows.append([s, x.tenant, "Holdover" if d > x.end else "Occupied", sf, x.start.isoformat(),
                     x.end.isoformat(), round(rent), round(rent / sf, 2), round(rent / 12), "NNN", note])
    occ = sum(r[3] for r in rows[1:] if r[2] != "Vacant")
    rows.append(["TOTAL", "", f"{occ / NRA:.1%} leased", NRA, "", "", round(sum(r[6] for r in rows[1:])), "",
                 round(sum(r[8] for r in rows[1:])), "", ""])
    return rows


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    written = []

    # 1. annual statements 2022-2024 actual, 2025 budget (budget made before Example Logistics gave notice)
    budget = total(year_months(2024))
    budget = {k: v * (1.03 if k in REVENUE else 1.04) for k, v in budget.items()}
    cols = [("FY2022 Actual", total(year_months(2022))), ("FY2023 Actual", total(year_months(2023))),
            ("FY2024 Actual", total(year_months(2024))), ("FY2025 Budget", budget)]
    p = out / f"{PREFIX}_operating_statements_2022-2024_annual.xlsx"
    xlsx(p, f"{PROPERTY} - Operating Statement", [ADDRESS, f"Owner: {OWNER}",
         "Fiscal years ending December 31. Cash basis. All leases NNN; tenants reimburse taxes, insurance and CAM "
         "pro rata."], statement_rows(cols))
    written.append(p)

    # 2. 2025 monthly
    cols = [(month_end(2025, m).strftime("%b-%y"), month(2025, m)) for m in range(1, 13)]
    cols.append(("Total 2025", total(year_months(2025))))
    p = out / f"{PREFIX}_operating_statement_2025_monthly.xlsx"
    xlsx(p, f"{PROPERTY} - Operating Statement, 12 Months Ended December 31, 2025", [ADDRESS, f"Owner: {OWNER}",
         "Monthly actuals, cash basis."], statement_rows(cols), widths=(36, 11))
    written.append(p)

    # 3. 2026 YTD monthly through September (PDF, landscape)
    cols = [(month_end(2026, m).strftime("%b %Y"), month(2026, m)) for m in range(1, 10)]
    cols.append(("YTD Sep 2026", total(year_months(2026, 9))))
    pdf = Pdf(landscape=True)
    pdf.head([f"{PROPERTY}", "Operating Statement - Year to Date, Nine Months Ended September 30, 2026",
              ADDRESS, "Monthly actuals, cash basis. Amounts in US dollars."])
    pdf.grid(statement_rows(cols), first_w=165, size=6.6)
    pdf.ln(8)
    pdf.para("Notes: Suite 170 leased to Test Brewing Supply from March 1, 2026; leasing commission paid in March. "
             "Fictional Print Works (suite 150) vacated June 30, 2026 after holding over month to month.", 8)
    p = out / f"{PREFIX}_operating_statement_2026_ytd_sep.pdf"
    pdf.output(str(p))
    written.append(p)

    # 4. rent rolls (xlsx, the 2025-06-30 one as PDF)
    for d in (date(2023, 12, 31), date(2024, 12, 31), date(2025, 6, 30), date(2025, 12, 31), date(2026, 9, 30)):
        rows = rent_roll_rows(d)
        title = f"{PROPERTY} - Rent Roll as of {d:%B %-d, %Y}"
        if d == date(2025, 6, 30):
            pdf = Pdf(landscape=True)
            pdf.head([title, ADDRESS, f"Net rentable area: {NRA:,} SF. All leases NNN."])
            pdf.set_font("Helvetica", "B", 7)
            widths = [34, 112, 52, 50, 60, 66, 70, 52, 58, 40, 138]
            for r_i, r in enumerate(rows):
                pdf.set_font("Helvetica", "B" if r_i in (0, len(rows) - 1) else "", 7)
                for w, c in zip(widths, r):
                    txt = f"{c:,.2f}" if isinstance(c, float) else (f"{c:,}" if isinstance(c, int) else str(c))
                    pdf.cell(w, 12, txt, align="R" if isinstance(c, (int, float)) else "L")
                pdf.ln()
            p = out / f"{PREFIX}_rent_roll_{d.isoformat()}.pdf"
            pdf.output(str(p))
        else:
            p = out / f"{PREFIX}_rent_roll_{d.isoformat()}.xlsx"
            xlsx(p, title, [ADDRESS, f"Net rentable area: {NRA:,} SF. All leases NNN."], rows, widths=(10, 14))
        written.append(p)

    # 5. origination appraisal summary (2023), stabilised at the then-current 89% leased
    t23 = total(year_months(2023))
    noi23 = sum(t23[k] for k in REVENUE) - sum(t23[k] for k in EXPENSES)
    value = round(noi23 / 0.0625, -5)
    pdf = Pdf()
    pdf.head(["Appraisal Report - Summary", PROPERTY, ADDRESS, "Date of value: June 30, 2023. Interest appraised: "
              "fee simple, as is.", "Appraiser: [PLACEHOLDER - no sign-off given]"])
    pdf.para(f"Property: single-storey multi-tenant flex industrial building, {NRA:,} SF net rentable area on 5.0 "
             "acres, built 1998, 24 ft clear height, 8 suites from 5,000 to 12,000 SF. Eight dock-high doors. "
             "All leases are triple net (NNN); tenants reimburse taxes, insurance and common area maintenance pro rata.")
    pdf.para(f"Occupancy at the date of value: 89.1% (57,000 SF leased to 7 tenants; suite 170, 7,000 SF, vacant). "
             "Largest tenant: Example Logistics Co, 12,000 SF, lease to April 30, 2025.")
    pdf.grid([["Income capitalization", "As is"],
              ["Potential gross income", round(sum(t23[k] for k in REVENUE) / 0.891)],
              ["Vacancy and collection loss", -round(sum(t23[k] for k in REVENUE) / 0.891 - sum(t23[k] for k in REVENUE))],
              ["Effective gross income", round(sum(t23[k] for k in REVENUE))],
              ["Total Operating Expenses", -round(sum(t23[k] for k in EXPENSES))],
              ["Net Operating Income", round(noi23)],
              ["Capitalization rate", "6.25%"],
              ["Discount rate (10-year DCF)", "7.75%"],
              ["Terminal capitalization rate", "6.75%"],
              ["Market rent, $/SF/yr NNN", "10.50"],
              ["MARKET VALUE, AS IS", f"${value:,.0f}"]], first_w=250, size=9)
    p = out / f"{PREFIX}_appraisal_2023.pdf"
    pdf.output(str(p))
    written.append(p)

    for p in written:
        print(p)
    print("\nTrailing figures (for checking what MetIQ reads):")
    for label, ms in (("FY2023", year_months(2023)), ("FY2024", year_months(2024)), ("FY2025", year_months(2025)),
                      ("YTD Sep 2025", year_months(2025, 9)), ("YTD Sep 2026", year_months(2026, 9))):
        t = total(ms)
        egi, opex = sum(t[k] for k in REVENUE), sum(t[k] for k in EXPENSES)
        print(f"  {label:13s} revenue {egi:>12,.0f}  opex {opex:>10,.0f}  NOI {egi - opex:>12,.0f}")
    for d in (date(2023, 12, 31), date(2024, 12, 31), date(2025, 6, 30), date(2025, 12, 31), date(2026, 9, 30)):
        occ = sum(sf for s, sf in SUITES if lease_on(s, d))
        print(f"  rent roll {d}: {occ:,} SF leased ({occ / NRA:.1%})")
    print(f"  appraisal value {value:,.0f} (NOI {noi23:,.0f} at 6.25%)")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("synthetic_net_lease_B"))
