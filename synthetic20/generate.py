"""Generate 20 fake loans of messy collateral documents (appraisal PDF, rent roll, operating statements) plus truth.

Every name, address line and figure is invented. Output: synthetic20/root/collateral/{loan}/ (the documents, as an
upload would leave them) and synthetic20/truth/{loan}.json (the true figures the pipeline should recover).

Run: .venv/bin/python synthetic20/generate.py
"""

from __future__ import annotations

import csv
import json
import math
import random
import sys
import shutil
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

import openpyxl
from fpdf import FPDF

HERE = Path(__file__).resolve().parent
ROOT = HERE / "root"
TRUTH = HERE / "truth"
AS_OF = date(2026, 9, 30)
GROWTH = 0.03
rnd = random.Random(20261120)

FIRST = ["Alex", "Casey", "Jordan", "Riley", "Morgan", "Taylor", "Jamie", "Avery", "Quinn", "Drew", "Reese", "Skyler",
         "Rowan", "Emerson", "Hayden", "Parker", "Sage", "Blake", "Cameron", "Dakota"]
LAST = ["Example", "Sampleton", "Placeholder", "Testwell", "Fakename", "Mockford", "Dummyer", "Specimen", "Trialson",
        "Notreal"]
BIZ = ["Sample Analytics", "Test Logistics", "Placeholder Dental", "Mock Insurance", "Example Legal", "Dummy Fitness",
       "Specimen Labs", "Trial Software", "Fictional Foods", "Pretend Pharmacy", "Imaginary Bank", "Invented Cafe",
       "Notional Realty", "Synthetic Supply", "Mockup Media", "Sample Outfitters", "Test Kitchen Co", "Faux Florist"]


def month_end(y: int, m: int) -> date:
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)


def months_back(n: int) -> list[tuple[int, int]]:
    """(year, month) for the n months ending at AS_OF, oldest first."""
    out, y, m = [], AS_OF.year, AS_OF.month
    for _ in range(n):
        out.append((y, m))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out[::-1]


# ---------------------------------------------------------------- property model

@dataclass
class Suite:
    suite: str
    tenant: str | None
    area: float
    rent_psf: float | None  # annual $/SF
    start: date | None = None
    exp: date | None = None
    recovery: str = "NNN"
    unit_type: str | None = None
    note: str = ""
    capacity_kw: float | None = None  # data center: critical kW leased


@dataclass
class UnitRow:  # unit-kernel unit (multifamily) or unit-mix row
    unit: str
    unit_type: str
    sf: float
    resident: str | None
    rent_month: float | None
    market_month: float
    start: date | None = None
    exp: date | None = None
    status: str = ""


@dataclass
class Loan:
    loan_id: str
    ptype: str
    name: str
    city: str
    state: str
    zipc: str
    year_built: int
    suites: list[Suite] = field(default_factory=list)
    units: list[UnitRow] = field(default_factory=list)
    mix: list[dict] = field(default_factory=list)  # unit-mix summary rows (storage / seniors / summary MF)
    nra: float = 0.0
    unit_count: int = 0
    lines: dict = field(default_factory=dict)  # code -> T12 (to AS_OF) amount, positive
    labels: dict = field(default_factory=dict)
    appraisal: dict = field(default_factory=dict)
    docs: list = field(default_factory=list)  # (kind, variant, kwargs)
    edge: list = field(default_factory=list)  # what this loan is meant to exercise


def fake_person() -> str:
    return f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"


def lease_dates(term_years: int, ends_after_months: int) -> tuple[date, date]:
    y, m = AS_OF.year, AS_OF.month + ends_after_months
    y += (m - 1) // 12
    m = (m - 1) % 12 + 1
    exp = month_end(y, m)
    start = month_end(exp.year - term_years, exp.month) + timedelta(days=1)
    return start, exp


def leased_suites(n: int, nra: float, base_psf: float, vacant_share: float, anchors: list[float] | None = None,
                  recovery: str = "NNN") -> list[Suite]:
    out: list[Suite] = []
    areas = list(anchors or [])
    rest = nra - sum(areas)
    k = n - len(areas)
    w = [rnd.uniform(0.5, 1.5) for _ in range(k)]
    areas += [round(rest * x / sum(w) / 50) * 50 for x in w]
    areas[-1] += nra - sum(areas)
    names = rnd.sample(BIZ, min(len(BIZ), n))
    vac_target, vac = vacant_share * nra, 0.0
    for i, a in enumerate(areas):
        sid = f"{100 + i * 10}"
        is_anchor = anchors and i < len(anchors)
        if not is_anchor and vac < vac_target and rnd.random() < 0.4:
            out.append(Suite(sid, None, a, None, recovery=""))
            vac += a
            continue
        psf = round(base_psf * (0.55 if is_anchor else rnd.uniform(0.9, 1.15)), 2)
        st, ex = lease_dates(rnd.choice([3, 5, 7, 10]), rnd.randint(-2, 96))
        out.append(Suite(sid, f"{names[i % len(names)]} {'LLC' if i % 3 else 'Inc'}", a, psf, st, ex, recovery))
    return out


def leased_lines(lo: Loan, recov_ratio: float, opex_psf: float, other_psf: float, vac_loss: float) -> None:
    rent = sum(s.area * s.rent_psf for s in lo.suites if s.tenant and s.rent_psf)
    opex_total = opex_psf * lo.nra
    split = {"real_estate_taxes": 0.34, "insurance": 0.08, "utilities": 0.18, "repairs_maintenance": 0.17,
             "general_admin": 0.05}
    lines = {"base_rent": rent, "recoveries": recov_ratio * opex_total, "other_income": other_psf * lo.nra}
    lines["vacancy_credit_loss"] = vac_loss * (lines["base_rent"] + lines["recoveries"])
    egi = lines["base_rent"] + lines["recoveries"] + lines["other_income"] - lines["vacancy_credit_loss"]
    for k, v in split.items():
        lines[k] = opex_total * v
    lines["management_fee"] = round(0.035 * egi, 0)
    lo.lines = {k: round(v, 0) for k, v in lines.items()}


def unit_lines(lo: Loan, other_per_unit: float, opex_per_unit: float, vac_loss_extra: float, kind: str) -> None:
    if lo.units:
        gpr = sum(u.market_month * 12 for u in lo.units)
        occ_rent = sum((u.rent_month or 0) * 12 for u in lo.units if u.resident)
    else:
        gpr = sum(r["units"] * r["market"] * 12 for r in lo.mix)
        occ_rent = sum(r["occupied"] * r["rent"] * 12 for r in lo.mix)
    n = lo.unit_count
    lines = {"gross_potential_rent": gpr, "vacancy_credit_loss": gpr - occ_rent + vac_loss_extra * occ_rent,
             "other_income": other_per_unit * n}
    egi = gpr - lines["vacancy_credit_loss"] + lines["other_income"]
    opex_total = opex_per_unit * n
    split = ({"real_estate_taxes": 0.28, "insurance": 0.09, "utilities": 0.16, "repairs_maintenance": 0.14,
              "payroll": 0.22, "marketing": 0.04, "general_admin": 0.07} if kind != "seniors" else
             {"real_estate_taxes": 0.08, "insurance": 0.05, "utilities": 0.07, "repairs_maintenance": 0.06,
              "payroll": 0.58, "marketing": 0.03, "general_admin": 0.13})
    for k, v in split.items():
        lines[k] = opex_total * v
    lines["management_fee"] = round((0.05 if kind == "seniors" else 0.03) * egi, 0)
    lo.lines = {k: round(v, 0) for k, v in lines.items()}


REVENUE = ["gross_potential_rent", "base_rent", "recoveries", "percentage_rent", "power_reimbursement",
           "tenant_insurance", "other_income", "concessions", "vacancy_credit_loss"]
EXPENSE = ["real_estate_taxes", "insurance", "utilities", "power", "repairs_maintenance", "payroll", "dietary",
           "marketing", "general_admin", "management_fee"]
DEDUCTIONS = {"vacancy_credit_loss", "concessions"}  # revenue lines that reduce income (stored positive)
DEFAULT_LABEL = {"gross_potential_rent": "Gross Potential Rent", "base_rent": "Base Rent",
                 "recoveries": "Expense Reimbursements", "other_income": "Other Income",
                 "percentage_rent": "Percentage Rent", "power_reimbursement": "Power Reimbursement",
                 "tenant_insurance": "Tenant Insurance Income", "concessions": "Concessions",
                 "vacancy_credit_loss": "Vacancy & Credit Loss", "real_estate_taxes": "Real Estate Taxes",
                 "insurance": "Insurance", "utilities": "Utilities", "power": "Power",
                 "repairs_maintenance": "Repairs & Maintenance", "payroll": "Payroll", "dietary": "Dietary / Food Service",
                 "marketing": "Marketing", "general_admin": "General & Administrative",
                 "management_fee": "Management Fees"}


def monthly(lo: Loan, y: int, m: int) -> dict:
    """Line amounts for one month: T12 run-rate grown/shrunk at GROWTH, utilities seasonal."""
    k = (y - AS_OF.year) * 12 + (m - AS_OF.month)  # 0 = AS_OF month
    g = (1 + GROWTH) ** ((k + 5.5) / 12)  # T12 (k=-11..0) averages to the run-rate
    out = {}
    for c, v in lo.lines.items():
        s = 1 + (0.25 * math.cos((m - 1) / 12 * 2 * math.pi) if c == "utilities" else 0)
        out[c] = v / 12 * g * s
    return out


def period_sum(lo: Loan, months: list[tuple[int, int]]) -> dict:
    tot = dict.fromkeys(lo.lines, 0.0)
    for y, m in months:
        for c, v in monthly(lo, y, m).items():
            tot[c] += v
    return tot


def totals(d: dict) -> dict:
    rev = sum(-v if c in DEDUCTIONS else v for c, v in d.items() if c in REVENUE)
    opex = sum(v for c, v in d.items() if c in EXPENSE)
    return {"egi": rev, "opex": opex, "noi": rev - opex}


def year_months(y: int, fy_end: int = 12, upto: tuple[int, int] | None = None) -> list[tuple[int, int]]:
    out = []
    y0, m0 = (y, 1) if fy_end == 12 else (y - 1, fy_end + 1)
    yy, mm = y0, m0
    for _ in range(12):
        out.append((yy, mm))
        if upto and (yy, mm) == upto:
            break
        yy, mm = (yy + 1, 1) if mm == 12 else (yy, mm + 1)
    return out


# ---------------------------------------------------------------- statement rendering (as a grid of strings)

def fmt_money(v: float | None, parens: bool = False, thousands: bool = False, dollar: bool = False) -> str:
    if v is None:
        return ""
    x = v / 1000 if thousands else v
    s = f"{abs(x):,.0f}" if not thousands else f"{abs(x):,.1f}"
    if dollar:
        s = "$" + s
    if x < 0:
        return f"({s})" if parens else f"-{s}"
    return s


def statement_grid(lo: Loan, cols: list[tuple[str, list[tuple[int, int]]]], *, parens=False, thousands=False,
                   neg_vacancy=False, egi_line=True, mgmt_line=True, extra_below=True, dollar=False,
                   lump_opex=False) -> list[list[str]]:
    lab = {**DEFAULT_LABEL, **lo.labels}
    data = [period_sum(lo, ms) for _, ms in cols]

    def fm(v: float) -> str:
        return fmt_money(v, parens, thousands, dollar)

    rows: list[list[str]] = [["", *[c for c, _ in cols]]]
    rows.append(["REVENUE", *[""] * len(cols)])
    for c in REVENUE:
        if c not in lo.lines:
            continue
        sign = -1 if (c in DEDUCTIONS and (neg_vacancy or parens)) else 1
        rows.append([lab[c], *[fm(sign * d[c]) for d in data]])
    if egi_line:
        rows.append(["Effective Gross Income", *[fm(totals(d)["egi"]) for d in data]])
    rows.append(["", *[""] * len(cols)])
    rows.append(["OPERATING EXPENSES", *[""] * len(cols)])
    if lump_opex:
        rows.append(["Operating Expenses (all-in)", *[fm(totals(d)["opex"]) for d in data]])
    else:
        for c in EXPENSE:
            if c not in lo.lines or (c == "management_fee" and not mgmt_line):
                continue
            rows.append([lab[c], *[fm(d[c]) for d in data]])
    fee_adj = 0 if mgmt_line or lump_opex else 1
    opex = [totals(d)["opex"] - fee_adj * d.get("management_fee", 0) for d in data]
    rows.append(["Total Operating Expenses", *[fm(o) for o in opex]])
    rows.append(["Net Operating Income", *[fm(totals(d)["egi"] - o) for d, o in zip(data, opex)]])
    if extra_below:
        rows.append(["", *[""] * len(cols)])
        rows.append(["Capital Expenditures", *[fm(-0.04 * totals(d)["egi"]) for d in data]])
        rows.append(["Debt Service", *[fm(-0.55 * totals(d)["noi"]) for d in data]])
        rows.append(["Cash Flow After Debt Service", *[fm(0.41 * totals(d)["noi"] - 0.04 * totals(d)["egi"])
                                                       for d in data]])
    return rows


# ---------------------------------------------------------------- writers

class Pdf(FPDF):
    def __init__(self, landscape=False):
        super().__init__(orientation="L" if landscape else "P", unit="pt", format="Letter")
        self.set_auto_page_break(True, 36)
        self.set_margins(36, 36, 36)

    def header_block(self, lines: list[str]):
        self.add_page()
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 18, lines[0], new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 9)
        for t in lines[1:]:
            self.cell(0, 12, t, new_x="LMARGIN", new_y="NEXT")
        self.ln(6)

    def grid(self, rows: list[list[str]], first_w: float = 150, size: float = 7.5):
        avail = self.w - 72 - first_w
        n = max(len(r) for r in rows) - 1
        w = avail / max(n, 1)
        self.set_font("Helvetica", "", size)
        for i, r in enumerate(rows):
            bold = i == 0 or (r[0].isupper() and r[0]) or r[0].startswith(("Total", "Net Operating", "Effective"))
            self.set_font("Helvetica", "B" if bold else "", size)
            if self.get_y() > self.h - 50:
                self.add_page()
            self.cell(first_w, size + 4, r[0][:40])
            for c in r[1:]:
                self.cell(w, size + 4, c, align="R")
            self.ln()


def write_csv(path: Path, rows: list[list]) -> None:
    with open(path, "w", newline="") as f:
        csv.writer(f).writerows(rows)


def write_xlsx(path: Path, sheets: list[tuple[str, list[list]]], merges: list[tuple[str, str]] | None = None,
               hidden: tuple[str, ...] = ()):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets:
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
        for a, b in (merges or []):
            if name == sheets[0][0]:
                ws.merge_cells(f"{a}:{b}")
        if name in hidden:
            ws.sheet_state = "hidden"
    wb.save(path)


def scaled(lo: Loan, factor: float) -> Loan:
    """The same loan with every T12 line multiplied (budgets, variances)."""
    return replace(lo, lines={k: v * factor for k, v in lo.lines.items()})


def euro_num(v) -> str:
    """1234567.5 -> '1.234.567,50' (European number format)."""
    if v is None:
        return ""
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if v < 0 else "") + s


def num_or_text(v, text_numbers: bool):
    if v is None or not text_numbers:
        return v
    return f"${v:,.2f}" if isinstance(v, float) else str(v)


# ---------------------------------------------------------------- documents

def doc_appraisal(lo: Loan, d: Path, variant: str = "standard"):
    a = lo.appraisal
    p = Pdf()
    title = "SUMMARY APPRAISAL REPORT" if variant != "narrative" else "Appraisal of Real Property"
    p.header_block([title, lo.name, f"{a['street']}, {lo.city}, {lo.state} {lo.zipc}",
                    "Prepared by Example Valuation Advisors (fictional) - FOR TESTING ONLY"])
    p.set_font("Helvetica", "", 9)
    eff = "" if a.get("no_eff_date") else f"Effective Date of Value: {a['eff'].strftime('%B %d, %Y')}"
    size = (f"Net Rentable Area: {lo.nra:,.0f} SF" if lo.nra and lo.ptype not in ("multifamily", "seniors", "self_storage")
            else f"Total Units: {lo.unit_count:,}" + (f"   Rentable SF: {lo.nra:,.0f}" if lo.nra else ""))
    facts = [f"Property Type: {a['type_text']}", size, f"Year Built: {lo.year_built}", eff,
             f"Occupancy at Inspection: {a['occ']:.1%}", ""]
    if variant == "narrative":
        facts += [f"Based on our analysis, it is our opinion that the as is market value of the fee simple interest, as of "
                  f"{a['eff'].strftime('%B %d, %Y') if not a.get('no_eff_date') else 'the date of inspection'}, is "
                  f"{a['value_words']} (${a['value']:,.0f}).", ""]
    else:
        if a.get("stabilized_value"):  # a higher prospective value printed first (the as-is value is the one to take)
            facts += [f"Prospective Market Value As Stabilized (as of {a['stabilized_date']}): "
                      f"${a['stabilized_value']:,.0f}"]
        facts += [f"As Is Market Value: ${a['value']:,.0f}", ""]
    for t in facts:
        if t:
            p.multi_cell(0, 12, t, new_x="LMARGIN", new_y="NEXT")
        else:
            p.ln(4)
    p.set_font("Helvetica", "B", 10)
    p.cell(0, 14, "Direct Capitalization - Stabilized Pro Forma", new_x="LMARGIN", new_y="NEXT")
    rows = [["Line Item", "Annual"]]
    if a.get("gpr"):
        rows.append(["Potential Gross Income", f"${a['gpr']:,.0f}"])
    if a.get("base_rent"):
        rows.append(["Base Rental Revenue", f"${a['base_rent']:,.0f}"])
    if a.get("recoveries"):
        rows.append(["Expense Reimbursements", f"${a['recoveries']:,.0f}"])
    rows.append(["Other Income", f"${a['other']:,.0f}"])
    rows.append([f"Less: Vacancy & Collection Loss ({a['vac_pct']:.1%})", f"(${a['vac_amt']:,.0f})"])
    rows.append(["Effective Gross Income", f"${a['egi']:,.0f}"])
    rows.append(["Total Operating Expenses", f"(${a['opex']:,.0f})"])
    rows.append(["Net Operating Income", f"${a['noi']:,.0f}"])
    rows.append(["Overall Capitalization Rate", f"{a['cap']:.2%}"])
    rows.append(["Indicated Value (Direct Cap)", f"${a['noi'] / a['cap']:,.0f}"])
    p.grid(rows, first_w=260, size=9)
    p.ln(6)
    if a.get("discount") is not None:
        p.set_font("Helvetica", "B", 10)
        p.cell(0, 14, "Discounted Cash Flow Analysis", new_x="LMARGIN", new_y="NEXT")
        p.grid([["Assumption", "Value"], ["Discount Rate", f"{a['discount']:.2%}"],
                ["Terminal Capitalization Rate", f"{a['exit_cap']:.2%}"], ["Holding Period", "10 years"]],
               first_w=260, size=9)
        p.ln(6)
    p.set_font("Helvetica", "B", 10)
    p.cell(0, 14, "Market Rent Conclusions", new_x="LMARGIN", new_y="NEXT")
    p.grid([["Space / Unit Type", "Market Rent"], *[[k, v] for k, v in a["market"]]], first_w=260, size=9)
    p.ln(6)
    p.set_font("Helvetica", "B", 10)
    p.cell(0, 14, "Reconciliation", new_x="LMARGIN", new_y="NEXT")
    p.set_font("Helvetica", "", 9)
    p.multi_cell(0, 12, f"Final reconciled As Is Market Value: ${a['value']:,.0f}. Exposure time 6-9 months.", new_x="LMARGIN", new_y="NEXT")
    p.output(str(d / a.get("file", f"{lo.loan_id}_appraisal_report.pdf")))


def rr_leased_rows(lo: Loan, *, rent_col: str, date_fmt: str, vacant_word: str, text_numbers=False, serial=False,
                   mtm_text=False) -> tuple[list[str], list[list]]:
    hdr = {"annual": ["Suite", "Tenant Name", "Rentable SF", "Annual Base Rent", "Rent PSF", "Lease Start",
                      "Lease Expiration", "Recovery Type"],
           "monthly": ["Unit", "Tenant", "SF", "Monthly Rent", "Lease Commencement", "Lease End", "Reimbursement"],
           "psf": ["Space", "Lessee", "Area (SF)", "Rent $/SF/Yr", "Start Date", "Expiration", "Recovery"]}[rent_col]
    rows = []
    for s in lo.suites:
        def dt(x: date | None):
            if x is None:
                return None
            if serial:
                return (x - date(1899, 12, 30)).days
            return x.strftime(date_fmt) if date_fmt else x
        exp = dt(s.exp)
        if mtm_text and s.exp and s.exp < AS_OF:
            exp = "MTM"
        tenant = s.tenant or vacant_word
        ann = s.area * s.rent_psf if s.rent_psf and s.tenant else None
        if rent_col == "annual":
            rows.append([s.suite, tenant, num_or_text(s.area, text_numbers), num_or_text(ann, text_numbers),
                         s.rent_psf if s.tenant else None, dt(s.start) if s.tenant else None, exp if s.tenant else None,
                         s.recovery or None])
        elif rent_col == "monthly":
            rows.append([s.suite, tenant, s.area, round(ann / 12, 2) if ann else None, dt(s.start) if s.tenant else None,
                         exp if s.tenant else None, s.recovery or None])
        else:
            rows.append([s.suite, tenant, s.area, s.rent_psf if s.tenant else None, dt(s.start) if s.tenant else None,
                         exp if s.tenant else None, s.recovery or None])
    return hdr, rows


def floor_plan_rows(lo: Loan) -> list[list]:
    """Floor-plan summary of a unit rent roll: header, one row per unit type, total."""
    out = [["Floor Plan", "Units", "Occupied", "Vacant", "Avg SF", "Avg Market Rent", "Avg Actual Rent"]]
    types: dict[str, list] = {}
    for u in lo.units:
        types.setdefault(u.unit_type, []).append(u)
    for t, us in types.items():
        occ = [u for u in us if u.resident]
        out.append([t, len(us), len(occ), len(us) - len(occ), round(sum(u.sf for u in us) / len(us)),
                    round(sum(u.market_month for u in us) / len(us)),
                    round(sum(u.rent_month for u in occ) / len(occ)) if occ else 0])
    occ_all = [u for u in lo.units if u.resident]
    out.append(["Total", len(lo.units), len(occ_all), len(lo.units) - len(occ_all),
                round(sum(u.sf for u in lo.units) / len(lo.units)),
                round(sum(u.market_month for u in lo.units) / len(lo.units)),
                round(sum(u.rent_month for u in occ_all) / len(occ_all)) if occ_all else 0])
    return out


def doc_rent_roll(lo: Loan, d: Path, variant: str, **kw):
    fname = kw.get("file", f"{lo.loan_id}_rent_roll.xlsx")
    if lo.units:  # multifamily unit level
        hdr = ["Unit", "Unit Type", "SF", "Resident", "Market Rent", "Current Rent", "Move-In", "Lease Expiration", "Status"]
        rows = [[u.unit, u.unit_type, u.sf, u.resident or u.status or "VACANT", u.market_month, u.rent_month,
                 u.start, u.exp, u.status or ("Occupied" if u.resident else "Vacant")] for u in lo.units]
        if kw.get("concession"):  # a recurring monthly concession column (negative), not part of contract rent
            hdr = hdr[:6] + ["Recurring Concession"] + hdr[6:]
            occ_i = 0
            for r, u in zip(rows, lo.units):
                c = None
                if u.resident:
                    occ_i += 1
                    c = -kw["concession"] if occ_i % 6 == 0 else None
                r.insert(6, c)
        if kw.get("roommates"):  # co-residents listed on their own row under the same unit number, no rent
            out, left = [], kw["roommates"]
            for r, u in zip(rows, lo.units):
                out.append(r)
                if u.resident and left:
                    left -= 1
                    extra = [u.unit, u.unit_type, None, fake_person(), None, 0] + [None] * (len(r) - 7) + ["Co-Resident"]
                    out.append(extra)
            rows = out
        pre = [[f"{lo.name} - Rent Roll"], [f"As of {AS_OF.strftime('%m/%d/%Y')}"], []]
        post = []
        if variant == "mf_summary":
            gpr = sum(u.market_month for u in lo.units) * 12
            post = [[], ["Summary"], ["Gross Potential Rent", None, None, None, gpr],
                    ["Loss to Lease", None, None, None, round(sum(u.market_month - (u.rent_month or u.market_month)
                                                               for u in lo.units if u.resident) * 12, 0)],
                    ["Physical Vacancy", None, None, None, round(sum(u.market_month for u in lo.units if not u.resident) * 12, 0)]]
        if variant in ("mf_floorplan", "mf_floorplan_pdf"):
            fp = floor_plan_rows(lo)
            if variant == "mf_floorplan":
                write_xlsx(d / fname, [("Rent Roll", pre + [hdr] + rows + [[], ["Floor Plan Summary"]] + fp)])
                return
            # PDF: unit pages, then the floor-plan table split over the last two pages (header + half, rest + total)
            pdf = Pdf(landscape=True)
            pdf.header_block([f"{lo.name}", "RENT ROLL - UNIT DETAIL", f"As of {AS_OF.strftime('%B %d, %Y')}"])
            pdf.grid([hdr] + [[x.strftime("%m/%d/%Y") if isinstance(x, date) else ("" if x is None else str(x))
                               for x in r] for r in rows], first_w=50, size=7)
            half = 1 + (len(fp) - 2) // 2
            pdf.header_block([f"{lo.name}", "FLOOR PLAN SUMMARY", "(continued on next page)"])
            pdf.grid([[str(x) for x in r] for r in fp[:half]], first_w=90, size=8)
            pdf.header_block([f"{lo.name}", "FLOOR PLAN SUMMARY (continued)"])
            pdf.grid([[str(x) for x in r] for r in [fp[0]] + fp[half:]], first_w=90, size=8)
            pdf.output(str(d / fname))
            return
        if fname.endswith(".csv"):
            dated = [[x.strftime("%m/%d/%Y") if isinstance(x, date) else x for x in r] for r in rows]
            write_csv(d / fname, [hdr, *dated])
        else:
            write_xlsx(d / fname, [("Rent Roll", pre + [hdr] + rows + post)])
        return
    if lo.mix:  # unit-mix summary (storage / seniors / summary multifamily)
        hdr = kw.get("mix_header", ["Unit Type", "Total Units", "Occupied Units", "Avg SF", "Street Rate", "In-Place Rent"])
        rows = [[r["type"], r["units"], r["occupied"], r.get("sf"), r["market"], r["rent"]] for r in lo.mix]
        tot = ["Total", sum(r["units"] for r in lo.mix), sum(r["occupied"] for r in lo.mix), None, None, None]
        body = [[f"{lo.name}"], ["Unit Mix / Rent Roll Summary"], [f"Report date: {AS_OF.isoformat()}"], [], hdr, *rows, tot]
        if fname.endswith(".pdf"):
            p = Pdf()
            p.header_block([lo.name, "UNIT MIX / OCCUPANCY REPORT", f"As of {AS_OF.strftime('%B %d, %Y')}"])
            p.grid([[("" if x is None else str(x)) for x in r] for r in [hdr, *rows, tot]], first_w=150, size=8.5)
            p.output(str(d / fname))
            return
        if fname.endswith(".csv"):
            write_csv(d / fname, body)
        else:
            write_xlsx(d / fname, [("Unit Mix", body)])
        return
    if kw.get("dc"):  # data center: priced per kW per month, SF secondary, power billed separately
        hdr = ["Customer", "Hall / Cage", "Critical kW", "MRC $/kW/mo", "Monthly Recurring Charge", "Raised Floor SF",
               "Contract Start", "Contract End", "Power"]
        rows = []
        for s in lo.suites:
            if s.tenant:
                mrc = s.area * s.rent_psf / 12
                rows.append([s.tenant, s.suite, s.capacity_kw, round(mrc / s.capacity_kw, 2), round(mrc, 2), s.area,
                             s.start, s.exp, "Metered pass-through"])
            else:
                rows.append(["-- AVAILABLE --", s.suite, s.capacity_kw, None, None, s.area, None, None, None])
        rows.append(["TOTAL", None, sum(s.capacity_kw or 0 for s in lo.suites), None,
                     round(sum(s.area * s.rent_psf / 12 for s in lo.suites if s.tenant), 2), lo.nra, None, None, None])
        write_xlsx(d / fname, [("Customer Schedule", [[lo.name], ["Customer Contract Schedule"],
                                                      [f"As of {AS_OF.strftime('%m/%d/%Y')}"], [], hdr, *rows])])
        return
    hdr, rows = rr_leased_rows(lo, rent_col=kw.get("rent_col", "annual"), date_fmt=kw.get("date_fmt", ""),
                               vacant_word=kw.get("vacant_word", "VACANT"), text_numbers=kw.get("text_numbers", False),
                               serial=kw.get("serial", False), mtm_text=kw.get("mtm_text", False))
    if kw.get("type_col"):
        hdr = hdr + ["Space Type"]
        for r, s in zip(rows, lo.suites):
            r.append((s.unit_type or "inline").replace("_", " ").title())
    if kw.get("duplicate"):
        rows.insert(3, list(rows[2]))
    if kw.get("hook"):  # loan-specific doc-only rows (rows the truth leaves out)
        hdr, rows = kw["hook"](hdr, rows, lo)
    if kw.get("euro"):  # semicolon CSV, European numbers and day-first dates
        def eu(x):
            if isinstance(x, (int, float)):
                return euro_num(x)
            if isinstance(x, date):
                return x.strftime("%d.%m.%Y")
            return "" if x is None else x
        with open(d / fname, "w", newline="") as f:
            csv.writer(f, delimiter=";").writerows([hdr, *[[eu(x) for x in r] for r in rows]])
        return
    if variant == "pdf":
        p = Pdf(landscape=True)
        p.header_block([f"{lo.name}", "RENT ROLL", f"As of {AS_OF.strftime('%B %d, %Y')}"])
        p.grid([hdr] + [[str(x) if x is not None else "" for x in r] for r in rows]
               + [["Total", "", f"{sum(s.area for s in lo.suites):,.0f}"]], first_w=60, size=8)
        p.output(str(d / fname))
        return
    if fname.endswith(".csv"):
        write_csv(d / fname, [hdr, *rows])
        return
    body: list[list] = []
    merges = None
    if variant == "preamble":
        body = [[f"{lo.name}"], ["Tenant Rent Roll"], [f"Report Date: {AS_OF.strftime('%m/%d/%Y')}", None, None, "Prepared by: Sample PM (fictional)"], []]
    if variant == "merged":
        body = [[f"{lo.name} Rent Roll", None, None, None, None, None, None, None], ["Lease Information"], []]
        merges = [("A1", "H1")]
    body += [hdr, *rows]
    if kw.get("totals", True):
        body.append(["Total", None, sum(s.area for s in lo.suites), None, None, None, None, None])
    if kw.get("tabs"):  # a summary tab first, the roll second, an expiration schedule third
        leased = [s for s in lo.suites if s.tenant]
        summary = [[lo.name], ["Portfolio Summary"], [],
                   ["Total RSF", lo.nra], ["Leased RSF", sum(s.area for s in leased)],
                   ["% Leased", round(sum(s.area for s in leased) / lo.nra, 4)], ["Tenants", len({s.tenant for s in leased})],
                   ["WALT (yrs)", round(sum(s.area * (s.exp - AS_OF).days / 365.25 for s in leased if s.exp)
                                        / sum(s.area for s in leased), 1)]]
        years: dict[int, list[float]] = {}
        for s in leased:
            y = s.exp.year if s.exp else 0
            years.setdefault(y, [0.0, 0.0])
            years[y][0] += s.area
            years[y][1] += s.area * s.rent_psf
        exp_rows = [["Year", "Expiring SF", "Expiring Annual Rent"], *[[y or "MTM", a, round(r)] for y, (a, r) in sorted(years.items())]]
        write_xlsx(d / fname, [("Summary", summary), ("Rent Roll", body), ("Lease Expirations", exp_rows)])
        return
    write_xlsx(d / fname, [("RentRoll", body)], merges)


def doc_statement(lo: Loan, d: Path, variant: str, **kw):
    """variant: annual3 | monthly | quarterly | t12 | ytd | fiscal | undated ; fmt from file extension."""
    fname = kw["file"]
    if variant == "annual3":
        cols = [(f"{y} Actual", year_months(y)) for y in kw.get("years", (2023, 2024, 2025))]
    elif variant == "monthly":  # 12 calendar months of one year (or up to `upto`), plus a total column
        ms = year_months(kw["year"], upto=kw.get("upto"))
        cols = [(date(y, m, 1).strftime("%b-%y"), [(y, m)]) for y, m in ms]
        cols.append(("Total" if len(ms) == 12 else "YTD Total", ms))
    elif variant == "t12":
        ms = months_back(12)
        cols = [(date(y, m, 1).strftime("%b %Y"), [(y, m)]) for y, m in ms] + [("T-12 Total", ms)]
    elif variant == "quarterly":
        ms = months_back(12)
        cols = [(f"Q{(ms[i][1] - 1) // 3 + 1} {ms[i][0]}", ms[i:i + 3]) for i in range(0, 12, 3)] + [("Trailing 12", ms)]
    elif variant == "ytd":
        ms = year_months(AS_OF.year, upto=(AS_OF.year, kw.get("upto_month", AS_OF.month)))
        cols = [(f"YTD {date(*ms[-1], 1).strftime('%b')} {AS_OF.year}", ms)]
        if kw.get("with_prior"):
            cols.insert(0, (f"FY {AS_OF.year - 1}", year_months(AS_OF.year - 1)))
    elif variant == "fiscal":
        cols = [(f"FY{y} (Jul-Jun)", year_months(y, fy_end=6)) for y in (2025, 2026)]
    elif variant == "undated":
        cols = [(f"Year {i + 1}", year_months(y)) for i, y in enumerate((2023, 2024, 2025))]
    elif variant == "custom":
        cols = kw["cols"]
    elif variant == "tabs":  # one workbook, one statement per tab (+ an optional hidden budget tab)
        sheets = []
        for name, cs in kw["sheet_cols"]:
            g = statement_grid(lo, cs, neg_vacancy=kw.get("neg_vacancy", False))
            sheets.append((name, [[lo.name], [f"Operating Statement - {name}"], []]
                           + [[_to_num(c) if i else c for i, c in enumerate(r)] for r in g]))
        hidden = ()
        if kw.get("hidden_budget"):
            name, cs, factor = kw["hidden_budget"]
            g = statement_grid(scaled(lo, factor), cs)
            sheets.append((name, [[lo.name], [name], []] + [[_to_num(c) if i else c for i, c in enumerate(r)] for r in g]))
            hidden = (name,)
        write_xlsx(d / fname, sheets, hidden=hidden)
        return
    else:
        raise ValueError(variant)
    if kw.get("reverse"):  # newest column first (total column leads)
        cols = cols[::-1]
    opts = dict(parens=kw.get("parens", False), thousands=kw.get("thousands", False),
                neg_vacancy=kw.get("neg_vacancy", False), egi_line=kw.get("egi_line", True),
                mgmt_line=kw.get("mgmt_line", True), extra_below=kw.get("extra_below", True),
                dollar=kw.get("dollar", False), lump_opex=kw.get("lump_opex", False))
    grid = statement_grid(lo, cols, **opts)
    if kw.get("budget"):
        grid[0].append("2026 Budget")
        for r in grid[1:]:
            r.append("")
    for label, factor in kw.get("extra_cols", ()):  # filled budget / variance columns next to the actuals
        ref = cols[0] if kw.get("reverse") else cols[-1]
        g = statement_grid(scaled(lo, factor), [(label, ref[1])], **opts)
        for r, x in zip(grid, g):
            r.append(x[1])
    if kw.get("notes"):
        grid[0].append("Notes")
        for r in grid[1:]:
            r.append(kw["notes"].get(r[0], ""))
    if kw.get("transpose"):  # periods down the rows, line items across the columns
        grid = [list(r) for r in zip(*grid)]
    title = [lo.name, kw.get("title", "Operating Statement"),
             ("(in thousands of dollars)" if kw.get("thousands") else "Accrual basis - unaudited")]
    if fname.endswith(".pdf"):
        p = Pdf(landscape=len(grid[0]) > 6)
        p.header_block(title)
        p.grid(grid, first_w=150 if len(grid[0]) > 6 else 220, size=6.5 if len(grid[0]) > 8 else 8.5)
        p.output(str(d / fname))
    else:
        rows = [[t] for t in title] + [[]] + [[_to_num(c) if i else c for i, c in enumerate(r)] for r in grid]
        sheets = [("Income Statement", rows)]
        if kw.get("cover_sheet"):
            sheets.insert(0, ("Cover", [["Property"], [lo.name], ["See next tab for the income statement"]]))
        write_xlsx(d / fname, sheets)


def _to_num(c: str):
    """Statement cells: numbers as numbers in xlsx, except text cells kept as text (parens stay text: messy)."""
    if c in ("", None):
        return None
    t = c.replace(",", "").replace("$", "")
    try:
        return float(t)
    except ValueError:
        return c


# ---------------------------------------------------------------- the 20 loans

CITIES = {
    "S01": ("Columbus", "OH", "43215"), "S02": ("Dallas", "TX", "75201"), "S03": ("Denver", "CO", "80202"),
    "S04": ("Atlanta", "GA", "30303"), "S05": ("Phoenix", "AZ", "85004"), "S06": ("Charlotte", "NC", "28202"),
    "S07": ("Nashville", "TN", "37203"), "S08": ("Indianapolis", "IN", "46204"), "S09": ("Memphis", "TN", "38103"),
    "S10": ("Kansas City", "MO", "64105"), "S11": ("Austin", "TX", "78701"), "S12": ("Tampa", "FL", "33602"),
    "S13": ("Raleigh", "NC", "27601"), "S14": ("Columbus", "OH", "43215"), "S15": ("Las Vegas", "NV", "89101"),
    "S16": ("Orlando", "FL", "32801"), "S17": ("Minneapolis", "MN", "55401"), "S18": ("Seattle", "WA", "98101"),
    "S19": ("Cincinnati", "OH", "45202"), "S20": ("Columbus", "OH", "43215"),
    "S21": ("Houston", "TX", "77002"), "S22": ("Richmond", "VA", "23219"), "S23": ("Durham", "NC", "27701"),
    "S24": ("Omaha", "NE", "68102"), "S25": ("Ashburn", "VA", "20147"), "S26": ("Madison", "WI", "53703"),
    "S27": ("Pittsburgh", "PA", "15222"), "S28": ("Fresno", "CA", "93721"), "S29": ("Tulsa", "OK", "74103"),
    "S30": ("Sacramento", "CA", "95814"), "S31": ("Boise", "ID", "83702"), "S32": ("Scottsdale", "AZ", "85251"),
    "S33": ("St. Louis", "MO", "63101"),
}
TYPE_TEXT = {"office": "Multi-Tenant Office", "retail": "Neighborhood Shopping Center", "industrial": "Industrial Warehouse",
             "multifamily": "Garden Multifamily", "self_storage": "Self Storage Facility", "seniors": "Seniors Housing (IL/AL/MC)",
             "mall": "Enclosed Regional Mall", "data_center": "Multi-Tenant Data Center",
             "other": "Special Purpose Laboratory / R&D Building"}


def words(v: float) -> str:
    m = v / 1e6
    return f"{m:,.2f} Million Dollars".replace(".00 ", " ")


def leased_loan(lid, ptype, nra, n, psf, vac, recov, opex_psf, other_psf, anchors=None, recovery="NNN"):
    c = CITIES[lid]
    lo = Loan(lid, ptype, f"Sample {ptype.title()} {lid}", *c, year_built=rnd.randint(1978, 2016), nra=nra)
    lo.suites = leased_suites(n, nra, psf, vac, anchors, recovery)
    leased_lines(lo, recov, opex_psf, other_psf, 0.015)
    return lo


def unit_loan(lid, ptype, units_by_type: list[tuple[str, int, float, float, float]], other, opex, level="unit"):
    """units_by_type: (type, count, sf, market $/mo, occupancy)."""
    c = CITIES[lid]
    lo = Loan(lid, ptype, f"Sample {ptype.replace('_', ' ').title()} {lid}", *c, year_built=rnd.randint(1985, 2018))
    lo.unit_count = sum(t[1] for t in units_by_type)
    if level == "unit":
        k = 0
        for t, cnt, sf, mkt, occ in units_by_type:
            for i in range(cnt):
                k += 1
                occupied = rnd.random() < occ
                rent = round(mkt * rnd.uniform(0.9, 1.0), 0) if occupied else None
                st, ex = lease_dates(1, rnd.randint(-3, 12)) if occupied else (None, None)
                lo.units.append(UnitRow(f"{100 + k}", t, sf, fake_person() if occupied else None, rent, mkt, st, ex))
        lo.nra = sum(u.sf for u in lo.units)
    else:
        for t, cnt, sf, mkt, occ in units_by_type:
            occd = round(cnt * occ)
            lo.mix.append({"type": t, "units": cnt, "occupied": occd, "sf": sf, "market": mkt,
                           "rent": round(mkt * 0.96, 0)})
        lo.nra = sum(t[1] * t[2] for t in units_by_type) if ptype != "seniors" else 0
    unit_lines(lo, other, opex, 0.01, ptype)
    return lo


def set_appraisal(lo: Loan, eff: date, cap: float, discount: float | None, **kw):
    yrs = (AS_OF - eff).days / 365.25
    f = (1 + GROWTH) ** -yrs
    t12 = totals(lo.lines)
    egi, opex = t12["egi"] * f, t12["opex"] * f
    noi = egi - opex
    value = round(noi / cap * kw.get("value_factor", 1.0) / 100000) * 100000
    occ = kw.get("occ", 0.93)
    if lo.ptype in ("multifamily", "self_storage", "seniors"):
        gpr = lo.lines["gross_potential_rent"] * f
        other = sum(lo.lines.get(c, 0) for c in REVENUE if c != "gross_potential_rent" and c not in DEDUCTIONS) * f
        vac_amt = gpr + other - egi
        a = dict(gpr=round(gpr), base_rent=None, recoveries=None, other=round(other), vac_amt=round(vac_amt))
        mkt = ([(r["type"], f"${r['market'] * f:,.0f} per month") for r in lo.mix] if lo.mix else
               sorted({(u.unit_type, f"${u.market_month * f:,.0f} per month") for u in lo.units}))
    else:
        base = lo.lines["base_rent"] * f
        rec = lo.lines["recoveries"] * f
        other = sum(lo.lines.get(c, 0) for c in REVENUE
                    if c not in ("gross_potential_rent", "base_rent", "recoveries") and c not in DEDUCTIONS) * f
        vac_amt = base + rec + other - egi
        a = dict(gpr=None, base_rent=round(base), recoveries=round(rec), other=round(other), vac_amt=round(vac_amt))
        mpsf = sum(s.rent_psf * s.area for s in lo.suites if s.tenant) / sum(s.area for s in lo.suites if s.tenant)
        mkt = [(f"{TYPE_TEXT[lo.ptype].split()[-1]} space", f"${mpsf * f:,.2f} per SF / year, NNN")]
    a.update(eff=eff, cap=cap, discount=discount, exit_cap=cap + 0.005 if discount else None, egi=round(egi),
             opex=round(opex), noi=round(noi), value=value, value_words=words(value), occ=occ,
             vac_pct=a["vac_amt"] / (egi + a["vac_amt"]), market=mkt, street=f"{rnd.randint(100, 9900)} Example Parkway",
             type_text=TYPE_TEXT[lo.ptype])
    a.update(kw)
    lo.appraisal = a


def build() -> list[Loan]:
    L: list[Loan] = []
    # --- office
    lo = leased_loan("S01", "office", 120_000, 14, 28.0, 0.10, 0.25, 11.5, 0.6, recovery="Base Year")
    set_appraisal(lo, date(2022, 6, 30), 0.0675, 0.0775)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {}),
               ("statement", "annual3", {"file": "S01_operating_statement_2023_2025.xlsx", "budget": True, "cover_sheet": True})]
    lo.edge = ["clean xlsx rent roll", "3 annual columns + empty budget column", "cover sheet before the statement tab",
               "capex / debt service below NOI", "latest full year ends 9 months before as-of"]
    L.append(lo)

    lo = leased_loan("S02", "office", 86_500, 11, 31.0, 0.18, 0.20, 12.0, 0.4, recovery="Base Year")
    set_appraisal(lo, date(2021, 3, 31), 0.0700, 0.0800, variant="narrative")
    lo.docs = [("appraisal", "narrative", {}), ("rent_roll", "preamble", {"vacant_word": "Available"}),
               ("statement", "t12", {"file": "S02_T12_operating_statement.pdf"})]
    lo.edge = ["narrative appraisal (value in a sentence)", "rent roll preamble + 'Available' vacancies + totals row",
               "PDF trailing-12 monthly statement"]
    L.append(lo)

    lo = leased_loan("S03", "office", 64_000, 9, 34.0, 0.12, 0.30, 13.0, 0.5, recovery="Base Year")
    set_appraisal(lo, date(2023, 12, 31), 0.0725, 0.0825)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "pdf", {"file": "S03_rent_roll.pdf"}),
               ("statement", "monthly", {"file": "S03_operating_statement_2025_monthly.xlsx", "year": 2025}),
               ("statement", "monthly", {"file": "S03_operating_statement_2026_YTD.xlsx", "year": 2026, "upto": (2026, 9)})]
    lo.edge = ["rent roll only as PDF", "2025 monthly xlsx + 2026 YTD monthly xlsx (T-12 must be stitched)"]
    L.append(lo)

    lo = leased_loan("S04", "office", 152_000, 16, 26.0, 0.22, 0.20, 10.5, 0.8, recovery="Full Service")
    exp_suite = next(s for s in lo.suites if s.tenant)
    exp_suite.exp = date(2026, 6, 30)  # expired, still in place (holdover)
    set_appraisal(lo, date(2020, 9, 30), 0.0650, 0.0750)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"file": "S04_rent_roll.csv", "rent_col": "monthly",
                                                                       "date_fmt": "%m/%d/%y", "mtm_text": True}),
               ("statement", "annual3", {"file": "S04_operating_statement.pdf", "years": (2024, 2025), "thousands": True})]
    lo.edge = ["CSV rent roll with monthly rent, 2-digit-year dates", "expired lease shown as 'MTM'",
               "PDF annual statement in $000s", "appraisal 6 years old"]
    L.append(lo)

    # --- retail
    lo = leased_loan("S05", "retail", 98_000, 12, 22.0, 0.08, 0.85, 7.0, 0.3, anchors=[42_000])
    set_appraisal(lo, date(2022, 12, 31), 0.0700, 0.0800)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"rent_col": "psf"}),
               ("statement", "quarterly", {"file": "S05_operating_statement_quarterly.xlsx"})]
    lo.edge = ["anchor 42,000 SF + inline shops", "rent roll gives $/SF only", "quarterly statement columns + trailing 12"]
    L.append(lo)

    lo = leased_loan("S06", "retail", 71_000, 13, 24.0, 0.15, 0.80, 7.5, 0.2)
    set_appraisal(lo, date(2021, 8, 31), 0.0725, 0.0825)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"duplicate": True, "vacant_word": "Available"}),
               ("statement", "annual3", {"file": "S06_operating_statement_2025.pdf", "years": (2025,)}),
               ("statement", "ytd", {"file": "S06_operating_statement_2026_YTD_June.pdf", "upto_month": 6})]
    lo.edge = ["duplicate suite row", "2025 annual PDF + 2026 YTD (Jan-Jun) PDF: no monthly detail to stitch"]
    L.append(lo)

    lo = leased_loan("S07", "retail", 54_500, 10, 27.0, 0.10, 0.80, 8.0, 0.2)
    set_appraisal(lo, date(2023, 6, 30), 0.0750, None)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"serial": True, "text_numbers": True}),
               ("statement", "t12", {"file": "S07_T12.xlsx", "parens": True, "egi_line": False, "mgmt_line": False})]
    lo.edge = ["Excel serial dates + '$1,234.00' text numbers", "parenthesis negatives (text cells)",
               "no EGI subtotal", "no management fee line", "appraisal has no DCF"]
    L.append(lo)

    # --- industrial
    lo = leased_loan("S08", "industrial", 250_000, 1, 6.75, 0.0, 0.95, 2.4, 0.0)
    set_appraisal(lo, date(2022, 3, 31), 0.0575, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {}),
               ("statement", "fiscal", {"file": "S08_operating_statement_FY_June.xlsx"})]
    lo.edge = ["single tenant 250,000 SF", "fiscal years ending June"]
    L.append(lo)

    lo = leased_loan("S09", "industrial", 180_000, 3, 7.25, 0.0, 0.95, 2.6, 0.0)
    s = lo.suites[1]
    s.start, s.exp = date(2027, 1, 1), date(2026, 12, 31)  # start after expiry (typo in the source)
    set_appraisal(lo, date(2024, 3, 31), 0.0600, 0.0725)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "merged", {}),
               ("statement", "t12", {"file": "S09_T12_operating_statement.pdf"})]
    lo.edge = ["merged title row", "lease start after expiry (typo)", "PDF T-12"]
    L.append(lo)

    lo = leased_loan("S10", "industrial", 132_000, 4, 7.00, 0.20, 0.90, 2.5, 0.0)
    set_appraisal(lo, date(2022, 9, 30), 0.0600, 0.0725)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {}),
               ("statement", "ytd", {"file": "S10_operating_statement_YTD_Sep_2026.xlsx"})]
    lo.edge = ["only a 9-month YTD statement (no full year)", "20% vacant"]
    L.append(lo)

    # --- multifamily
    lo = unit_loan("S11", "multifamily", [("1BR/1BA", 30, 720, 1450, 0.94), ("2BR/2BA", 24, 1050, 1890, 0.92),
                                          ("3BR/2BA", 6, 1280, 2350, 0.9)], 900, 6200)
    lo.units[3].resident, lo.units[3].status, lo.units[3].rent_month = None, "MODEL", None
    lo.units[7].resident, lo.units[7].status, lo.units[7].rent_month = None, "DOWN", None
    unit_lines(lo, 900, 6200, 0.01, "multifamily")
    set_appraisal(lo, date(2022, 1, 31), 0.0525, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "unit", {}),
               ("statement", "t12", {"file": "S11_T12.xlsx"})]
    lo.edge = ["60-unit rent roll with resident names", "MODEL and DOWN units", "xlsx T-12"]
    L.append(lo)

    lo = unit_loan("S12", "multifamily", [("A1", 16, 690, 1600, 0.95), ("B1", 18, 980, 2050, 0.93),
                                          ("B2", 6, 1100, 2250, 0.9)], 1100, 6800)
    set_appraisal(lo, date(2021, 5, 31), 0.0500, 0.0675)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "unit", {"file": "S12_rent_roll.csv"}),
               ("statement", "annual3", {"file": "S12_operating_statement.pdf", "years": (2024, 2025), "dollar": True})]
    lo.edge = ["CSV unit rent roll", "PDF 2-year annual statement with $ signs"]
    L.append(lo)

    lo = unit_loan("S13", "multifamily", [("1x1", 40, 700, 1350, 0.95), ("2x2", 32, 1010, 1700, 0.94)], 800, 5900)
    set_appraisal(lo, date(2023, 3, 31), 0.0550, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mf_summary", {}),
               ("statement", "monthly", {"file": "S13_operating_statement_2025_monthly.xlsx", "year": 2025}),
               ("statement", "ytd", {"file": "S13_operating_statement_2026_YTD.pdf"})]
    lo.edge = ["unit rent roll with GPR / loss-to-lease summary block", "2025 monthly xlsx + 2026 YTD single-column PDF"]
    L.append(lo)

    lo = unit_loan("S14", "multifamily", [("Studio", 20, 480, 1050, 0.96), ("1 Bed", 48, 690, 1300, 0.95),
                                          ("2 Bed", 28, 960, 1650, 0.93)], 700, 5600, level="mix")
    set_appraisal(lo, date(2022, 10, 31), 0.0550, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mix", {}),
               ("statement", "undated", {"file": "S14_operating_history.xlsx"})]
    lo.edge = ["unit-mix summary instead of unit rent roll", "statement columns 'Year 1/2/3' (no dates)"]
    L.append(lo)

    # --- self storage
    lo = unit_loan("S15", "self_storage", [("5x5", 120, 25, 65, 0.9), ("10x10", 260, 100, 135, 0.88),
                                           ("10x20", 90, 200, 230, 0.86), ("10x30", 30, 300, 310, 0.83)], 40, 420,
                   level="mix")
    set_appraisal(lo, date(2022, 7, 31), 0.0575, 0.0750)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mix", {}),
               ("statement", "t12", {"file": "S15_T12_operating_statement.pdf"})]
    lo.edge = ["storage unit mix", "PDF T-12"]
    L.append(lo)

    lo = unit_loan("S16", "self_storage", [("5x10", 150, 50, 85, 0.91), ("10x10", 210, 100, 140, 0.9),
                                           ("10x15", 80, 150, 180, 0.87)], 35, 400, level="mix")
    set_appraisal(lo, date(2021, 12, 31), 0.0575, 0.0750)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mix", {"file": "S16_unit_mix.csv"}),
               ("statement", "annual3", {"file": "S16_operating_statement_2023.xlsx", "years": (2023,)})]
    lo.edge = ["stale statement: only calendar 2023 (21 months before as-of)", "CSV unit mix"]
    L.append(lo)

    # --- seniors
    lo = unit_loan("S17", "seniors", [("IL Studio", 40, 450, 3400, 0.9), ("AL 1BR", 50, 600, 5200, 0.88),
                                      ("MC Suite", 24, 350, 7400, 0.85)], 1500, 38000, level="mix")
    set_appraisal(lo, date(2023, 9, 30), 0.0700, 0.0850)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mix", {}),
               ("statement", "annual3", {"file": "S17_operating_statement.xlsx", "years": (2024, 2025)})]
    lo.edge = ["seniors IL/AL/MC unit mix", "payroll-heavy expenses"]
    L.append(lo)

    # --- edge-case loans
    lo = leased_loan("S18", "office", 77_000, 10, 36.0, 0.14, 0.25, 14.0, 0.5, recovery="Base Year")
    set_appraisal(lo, date(2022, 4, 30), 0.0675, None, no_eff_date=True)
    old_as_of = date(2025, 12, 31)  # the stale roll: 3% lower rents, leases that start later shown vacant
    old = Loan(**{**lo.__dict__, "suites": [
        replace(s, tenant=None, rent_psf=None, start=None, exp=None) if s.tenant and s.start and s.start > old_as_of
        else replace(s, rent_psf=round(s.rent_psf * 0.97, 2) if s.rent_psf else s.rent_psf) for s in lo.suites]})
    lo.docs = [("appraisal", "standard", {}),
               ("rent_roll", "plain", {"file": "S18_rent_roll_2025-12-31.xlsx", "source": old}),
               ("rent_roll", "plain", {"file": "S18_rent_roll_2026-09-30.xlsx"}),
               ("statement", "t12", {"file": "S18_T12.xlsx", "lump_opex": True})]
    lo.edge = ["appraisal without an effective date or DCF", "two rent rolls (older + current)",
               "statement opex as one all-in line"]
    L.append(lo)

    lo = leased_loan("S19", "office", 58_000, 9, 30.0, 0.10, 0.30, 12.5, 0.4, recovery="Base Year")
    for s in lo.suites[:3]:
        s.unit_type = "retail"
        s.note = "ground-floor retail"
    set_appraisal(lo, date(2024, 6, 30), 0.0700, 0.0800)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {}),
               ("statement", "monthly", {"file": "S19_operating_statement_2025_monthly.pdf", "year": 2025})]
    lo.edge = ["office with ground-floor retail", "only calendar-2025 monthly PDF (ends 9 months before as-of)"]
    L.append(lo)

    lo = leased_loan("S20", "industrial", 96_000, 3, 7.50, 0.0, 0.95, 2.4, 0.0)
    lo.appraisal = {}
    lo.docs = [("rent_roll", "plain", {}), ("statement", "t12", {"file": "S20_T12.xlsx"})]
    lo.edge = ["no appraisal uploaded"]
    L.append(lo)

    # --- floor-plan-first reads (added 2026-11-20): unit-level rolls whose floor-plan summary sits at the end
    lo = unit_loan("S21", "multifamily", [("A1", 30, 650, 1250, 0.95), ("A2", 28, 720, 1340, 0.94),
                                          ("B1", 34, 980, 1690, 0.93), ("B2", 26, 1060, 1780, 0.92),
                                          ("B3", 22, 1120, 1850, 0.95), ("C1", 18, 1320, 2150, 0.9),
                                          ("C2", 12, 1400, 2290, 0.92), ("TH", 10, 1550, 2600, 0.9)], 900, 6100)
    set_appraisal(lo, date(2022, 4, 30), 0.0525, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mf_floorplan_pdf", {"file": "S21_rent_roll.pdf"}),
               ("statement", "t12", {"file": "S21_T12.xlsx"})]
    lo.edge = ["180-unit PDF rent roll, floor-plan summary split over the last two pages"]
    L.append(lo)

    lo = unit_loan("S22", "multifamily", [("S0", 24, 520, 1150, 0.96), ("A1", 40, 700, 1380, 0.95),
                                          ("A2", 30, 760, 1450, 0.93), ("B1", 26, 1010, 1820, 0.94),
                                          ("B2", 20, 1100, 1950, 0.9)], 850, 5800)
    set_appraisal(lo, date(2023, 1, 31), 0.0525, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mf_floorplan", {}),
               ("statement", "t12", {"file": "S22_T12.xlsx"})]
    lo.edge = ["140-unit xlsx rent roll with a floor-plan summary below the units"]
    L.append(lo)

    # S23 (2026-11-20): non-revenue and non-apartment units listed in the roll. Manager and super units earn no rent and
    # are set aside; the model and down units are vacant (leasable); 12 parking spaces are left out of the mix entirely.
    lo = unit_loan("S23", "multifamily", [("1x1", 40, 700, 1350, 0.95), ("2x2", 36, 1000, 1700, 0.94)], 800, 5900)
    lo.units += [UnitRow("190", "1x1", 700, None, None, 1350, status="Non-Revenue - Manager"),
                 UnitRow("191", "2x2", 1000, None, None, 1700, status="Employee Unit - Super"),
                 UnitRow("192", "1x1", 700, None, None, 1350, status="Model"),
                 UnitRow("193", "2x2", 1000, None, None, 1700, status="Down")]
    parking = []
    for i in range(1, 13):
        taken = i <= 10
        parking.append(UnitRow(f"P{i:02d}", "Parking", 0, fake_person() if taken else None, 50.0 if taken else None, 50.0))
    lo.units += parking
    lo.unit_count = 80
    set_appraisal(lo, date(2023, 6, 30), 0.0525, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {}), ("statement", "t12", {"file": "S23_T12.xlsx"})]
    lo.edge = ["80 apartments incl. a manager and a super unit (non-revenue) and a model and a down unit (vacant); "
               "12 parking spaces listed as units (left out)"]
    apts = [u for u in lo.units if u.unit_type != "Parking"]
    occ = [u for u in apts if u.resident]
    lo.truth_extra = {"rent_roll": {"units": len(apts), "rentable_units": len(apts) - 2, "non_revenue_units": 2,
                                    "occupied": len(occ), "parking_excluded": len(parking),
                                    "occupancy": round(len(occ) / (len(apts) - 2), 4),
                                    "annual_rent": round(sum(u.rent_month * 12 for u in occ))}}
    L.append(lo)
    build_weird(L)
    return L


def build_weird(L: list[Loan]) -> None:
    """S24-S33 (2026-11-21): ten more loans, every property type, odd document shapes. Appended after S23 so the
    shared random stream (and S01-S23) is unchanged."""
    # S24 mall: nominal-rent anchors, kiosks and food court, a department store that owns its own pad listed in the
    # roll (not collateral), percentage rent, T-12 newest month first with parenthesis negatives
    lo = leased_loan("S24", "mall", 610_000, 16, 36.0, 0.12, 0.70, 14.0, 0.9, anchors=[140_000, 110_000])
    for s, t in zip(lo.suites[:2], ("Anchor Dept Store A Inc", "Anchor Dept Store B LLC")):
        s.tenant, s.rent_psf, s.unit_type, s.recovery = t, 0.50, "anchor", "CAM only"
    for i, (sf, kind) in enumerate([(1_200, "food_court"), (950, "food_court"), (140, "kiosk"), (120, "kiosk")]):
        st, ex = lease_dates(3, 6 + 8 * i)
        lo.suites.append(Suite(f"FC{i + 1}" if kind == "food_court" else f"K{i - 1}", f"{rnd.choice(BIZ)} Express",
                               sf, 120.0 if kind == "food_court" else 260.0, st, ex, "Gross", unit_type=kind))
    lo.nra = sum(s.area for s in lo.suites)
    leased_lines(lo, 0.70, 14.0, 0.9, 0.015)
    lo.lines["percentage_rent"] = round(0.025 * lo.lines["base_rent"])
    set_appraisal(lo, date(2022, 11, 30), 0.0850, 0.0950)

    def s24_hook(hdr, rows, lo):
        rows.insert(2, ["A-3", "Dept Store C - not collateral", 165_000,
                        None, None, None, None, "REA only", "Anchor"])
        return hdr, rows
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "pdf", {"file": "S24_mall_rent_roll.pdf", "type_col": True,
                                                                     "hook": s24_hook}),
               ("statement", "t12", {"file": "S24_T12.xlsx", "reverse": True, "parens": True})]
    lo.edge = ["mall: two anchors at $0.50/SF, food court + kiosks", "non-owned anchor (165,000 SF) listed in the roll",
               "percentage rent line", "T-12 newest month first, total column first, parenthesis negatives"]
    L.append(lo)

    # S25 data center: rent per critical kW per month, power billed as a pass-through, one hall unleased
    lo = leased_loan("S25", "data_center", 96_000, 5, 1.0, 0.0, 0.0, 0.0, 0.0)
    for i, s in enumerate(lo.suites):
        s.unit_type, s.recovery = ("wholesale" if i < 3 else "colo"), "NNN"
        s.capacity_kw = float(round(s.area / 1000 * 110 / 50) * 50)  # ~110 W/SF
        if i == 4:
            s.tenant, s.rent_psf, s.start, s.exp = None, None, None, None
        else:
            rate = rnd.choice([135.0, 145.0, 160.0, 185.0])
            s.rent_psf = round(s.capacity_kw * rate * 12 / s.area, 4)
    leased_lines(lo, 0.0, 9.0, 0.0, 0.0)
    kw_leased = sum(s.capacity_kw for s in lo.suites if s.tenant)
    lo.lines["power_reimbursement"] = round(kw_leased * 0.65 * 730 * 12 * 0.085)  # 65% load, $0.085/kWh
    lo.lines["power"] = round(lo.lines["power_reimbursement"] * 1.04)
    set_appraisal(lo, date(2024, 1, 31), 0.0600, 0.0725, market=[("Wholesale (per kW / month)", "$150.00"),
                                                                  ("Colocation (per kW / month)", "$185.00")])
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"file": "S25_customer_schedule.xlsx", "dc": True}),
               ("statement", "annual3", {"file": "S25_operating_statement.xlsx", "years": (2024, 2025)}),
               ("statement", "ytd", {"file": "S25_operating_statement_YTD_Sep_2026.xlsx"})]
    lo.edge = ["data center customer schedule priced $/kW/month (MRC), SF secondary", "one hall available",
               "power reimbursement revenue and power expense, both large", "annual 2024-25 + 2026 YTD workbooks"]
    L.append(lo)

    # S26 other: lab / R&D (no recognised type word), semicolon CSV with European numbers and day-first dates, PDF
    # statement with a filled-in budget column next to the actuals
    lo = leased_loan("S26", "other", 72_000, 6, 48.0, 0.15, 0.90, 19.0, 0.4)
    set_appraisal(lo, date(2023, 4, 30), 0.0700, 0.0800)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"file": "S26_rent_roll.csv", "euro": True}),
               ("statement", "custom", {"file": "S26_operating_statement.pdf",
                                        "cols": [("Actual 10/2025-9/2026", months_back(12))],
                                        "extra_cols": [("Budget 2027", 1.07)]})]
    lo.edge = ["property type not stated in a recognised word (lab / R&D)",
               "semicolon CSV, 1.234,56 numbers, DD.MM.YYYY dates", "statement with a filled budget column"]
    L.append(lo)

    # S27 office: rent roll workbook with Summary / Rent Roll / Lease Expirations tabs, one tenant in two suites,
    # rooftop antenna licence with no SF; statement workbook with a 2025 tab, a 2026 YTD tab and a hidden budget tab
    lo = leased_loan("S27", "office", 104_000, 12, 29.0, 0.11, 0.25, 12.0, 0.5, recovery="Base Year")
    leased = [s for s in lo.suites if s.tenant]
    leased[1].tenant = leased[0].tenant  # one tenant, two suites
    set_appraisal(lo, date(2023, 8, 31), 0.0725, 0.0825)

    def s27_hook(hdr, rows, lo):
        rows.append(["ROOF", "Wireless Carrier (rooftop antenna licence)", 0, 24_000.0, None, date(2021, 1, 1),
                     date(2031, 12, 31), "Gross"])
        return hdr, rows
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"tabs": True, "hook": s27_hook}),
               ("statement", "tabs", {"file": "S27_financials.xlsx",
                                      "sheet_cols": [("2025", [(date(y, m, 1).strftime("%b %Y"), [(y, m)])
                                                               for y, m in year_months(2025)] + [("Total 2025", year_months(2025))]),
                                                     ("2026 YTD", [(date(y, m, 1).strftime("%b %Y"), [(y, m)])
                                                                   for y, m in year_months(2026, upto=(2026, 9))]
                                                      + [("YTD Sep 2026", year_months(2026, upto=(2026, 9)))])],
                                      "hidden_budget": ("Budget 2026 (draft)", [("Budget 2026", year_months(2026))], 1.08)})]
    lo.edge = ["rent roll workbook: Summary, Rent Roll and Lease Expirations tabs", "one tenant in two suites",
               "rooftop antenna licence row with 0 SF ($24,000/yr, not space rent)",
               "statement workbook: 2025 tab + 2026 YTD tab (T-12 must be stitched across tabs)", "hidden draft budget tab"]
    lo.truth_extra = {"antenna_licence_annual": 24_000}
    L.append(lo)

    # S28 industrial: "cold storage" in the type text, a free-rent credit row, a signed lease not yet commenced on a
    # vacant suite, quarterly PDF with the newest quarter first
    lo = leased_loan("S28", "industrial", 210_000, 5, 9.25, 0.18, 0.95, 3.4, 0.0)
    set_appraisal(lo, date(2023, 2, 28), 0.0600, 0.0725, type_text="Cold Storage Distribution Warehouse")

    def s28_hook(hdr, rows, lo):
        i = next(k for k, s in enumerate(lo.suites) if s.tenant)
        s = lo.suites[i]
        rows.insert(i + 1, ["", "  Free Rent Credit (Oct-Dec 2026)", None, round(-s.area * s.rent_psf / 4, 2), None,
                            date(2026, 10, 1), date(2026, 12, 31), None])
        j = next((k for k, s in enumerate(lo.suites) if not s.tenant), None)
        if j is not None:
            rows[j + (1 if j > i else 0)][1] = "Signed - Not Commenced: Future Foods Cold Chain LLC (starts 03/01/2027)"
        return hdr, rows
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "plain", {"hook": s28_hook}),
               ("statement", "quarterly", {"file": "S28_operating_statement_quarterly.pdf", "reverse": True})]
    lo.edge = ["type text 'Cold Storage Distribution Warehouse' (industrial, not self storage)",
               "free-rent credit row with a negative amount", "vacant suite shows a signed lease starting 2027",
               "quarterly PDF newest quarter first"]
    L.append(lo)

    # S29 retail: single-tenant absolute NNN, March fiscal year + 6-month stub, narrative appraisal
    lo = leased_loan("S29", "retail", 14_500, 1, 31.0, 0.0, 0.0, 0.4, 0.0)
    lo.suites[0].tenant, lo.suites[0].recovery = "Pretend Pharmacy Inc (Absolute NNN)", "Absolute NNN"
    leased_lines(lo, 0.0, 0.4, 0.0, 0.0)
    set_appraisal(lo, date(2024, 9, 30), 0.0625, None, variant="narrative")
    lo.docs = [("appraisal", "narrative", {}), ("rent_roll", "plain", {"file": "S29_rent_roll.csv"}),
               ("statement", "custom", {"file": "S29_operating_statement.xlsx",
                                        "cols": [("FYE 3/31/2025", year_months(2025, fy_end=3)),
                                                 ("FYE 3/31/2026", year_months(2026, fy_end=3)),
                                                 ("6 Mo. Ended 9/30/2026", months_back(6))]})]
    lo.edge = ["single tenant absolute NNN: almost no expenses", "fiscal years ending March + a 6-month stub",
               "narrative appraisal without DCF"]
    L.append(lo)

    # S30 multifamily: co-residents on their own rows, LIHTC set-aside units, a recurring concession column,
    # T-12 newest month first with a separate concessions line
    lo = unit_loan("S30", "multifamily", [("1BD", 36, 680, 1750, 0.95), ("2BD", 30, 980, 2300, 0.93),
                                          ("3BD", 8, 1210, 2850, 0.9)], 1000, 6900)
    for u in [u for u in lo.units if u.resident][::9][:6]:
        u.rent_month = round(u.market_month * 0.62, 0)
        u.status = "Occupied - LIHTC 60% AMI"
    unit_lines(lo, 1000, 6900, 0.01, "multifamily")
    lo.lines["concessions"] = round(0.012 * lo.lines["gross_potential_rent"])
    set_appraisal(lo, date(2023, 10, 31), 0.0525, 0.0700)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "unit", {"roommates": 9, "concession": 150}),
               ("statement", "t12", {"file": "S30_T12.xlsx", "reverse": True, "neg_vacancy": True})]
    lo.edge = ["9 co-resident rows repeating a unit number with no rent", "6 LIHTC units at 62% of market",
               "recurring concession column (not contract rent)", "T-12 newest first, separate concessions line"]
    L.append(lo)

    # S31 self storage: climate / drive-up / RV parking, PDF unit mix, transposed T-12 (months down, lines across)
    lo = unit_loan("S31", "self_storage", [("5x5 CC", 90, 25, 75, 0.9), ("10x10 CC", 180, 100, 165, 0.89),
                                           ("10x10 Drive-Up", 140, 100, 140, 0.91), ("10x30 Drive-Up", 40, 300, 330, 0.85),
                                           ("RV / Boat Parking (uncovered)", 35, 400, 95, 0.8)], 30, 430, level="mix")
    lo.lines["tenant_insurance"] = round(12 * 11 * sum(r["occupied"] for r in lo.mix) * 0.6)
    set_appraisal(lo, date(2022, 5, 31), 0.0575, 0.0725)
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "mix", {"file": "S31_unit_mix.pdf"}),
               ("statement", "t12", {"file": "S31_T12_transposed.xlsx", "transpose": True})]
    lo.edge = ["storage mix incl. RV / boat parking spaces", "unit mix only as PDF", "tenant insurance income line",
               "T-12 transposed: months down the rows, line items across"]
    L.append(lo)

    # S32 seniors: respite suites, dietary expense, T-12 in $000s with budget, variance and notes columns
    lo = unit_loan("S32", "seniors", [("IL 1BR", 52, 700, 3900, 0.91), ("AL Studio", 44, 420, 5600, 0.89),
                                      ("MC Companion", 20, 380, 8100, 0.85), ("Respite (short stay)", 4, 420, 6200, 0.5)],
                   1800, 41000, level="mix")
    lo.lines["dietary"] = round(0.12 * lo.lines["payroll"])
    lo.lines["payroll"] = round(lo.lines["payroll"] * 0.88)
    set_appraisal(lo, date(2024, 2, 29), 0.0725, 0.0875)
    lo.docs = [("appraisal", "standard", {}),
               ("rent_roll", "mix", {"file": "S32_census.csv", "mix_header": ["Care Level / Unit", "Licensed Units",
                                                                              "Census (Occupied)", "Avg SF",
                                                                              "Base Monthly Fee", "Avg In-Place Fee"]}),
               ("statement", "custom", {"file": "S32_T12.xlsx", "cols": [("T12 Actual Sep-26", months_back(12))],
                                        "thousands": True, "extra_cols": [("T12 Budget", 1.05), ("Variance", -0.05)],
                                        "notes": {"Payroll": "agency staffing in Q1", "Dietary / Food Service": "new vendor 4/26"}})]
    lo.edge = ["seniors census incl. respite suites", "dietary expense line", "T-12 in $000s",
               "budget, variance and notes columns next to the actuals"]
    L.append(lo)

    # S33 office (medical): rent basis mixed by row (monthly / annual flag), appraisal prints an as-stabilized value
    # before the as-is value, statements overlap (2025 annual PDF + T-12 xlsx)
    lo = leased_loan("S33", "office", 48_000, 10, 33.0, 0.08, 0.30, 14.5, 0.3, recovery="Modified Gross")
    set_appraisal(lo, date(2025, 3, 31), 0.0675, 0.0775, type_text="Medical Office Building",
                  stabilized_value=0, stabilized_date="March 31, 2027")
    lo.appraisal["stabilized_value"] = round(lo.appraisal["value"] * 1.12 / 100000) * 100000

    def s33_hook(hdr, rows, lo):
        hdr = hdr[:4] + ["Rent Basis"] + hdr[4:]
        for k, r in enumerate(rows):
            if r[3] is not None and k % 2:
                r[3] = round(r[3] / 12, 2)
                r.insert(4, "Monthly")
            else:
                r.insert(4, "Annual" if r[3] is not None else None)
        return hdr, rows
    lo.docs = [("appraisal", "standard", {}), ("rent_roll", "preamble", {"hook": s33_hook}),
               ("statement", "annual3", {"file": "S33_operating_statement_2025.pdf", "years": (2025,)}),
               ("statement", "t12", {"file": "S33_T12_Sep_2026.xlsx"})]
    lo.edge = ["medical office", "rent roll mixes monthly and annual rent rows (Rent Basis column)",
               "appraisal shows an as-stabilized value above the as-is value", "2025 annual PDF overlaps a T-12 workbook"]
    L.append(lo)


def truth(lo: Loan) -> dict:
    t12 = period_sum(lo, months_back(12))
    tt = totals(t12)
    leased = [s for s in lo.suites if s.tenant]
    out = {"loan_id": lo.loan_id, "property_type": lo.ptype, "edge_cases": lo.edge,
           "t12_to_as_of": {**{k: round(v) for k, v in t12.items()}, **{k: round(v) for k, v in tt.items()}},
           "nra_sf": lo.nra, "unit_count": lo.unit_count}
    if lo.suites:
        out["rent_roll"] = {"suites": len(lo.suites), "leased_sf": sum(s.area for s in leased),
                            "occupancy": round(sum(s.area for s in leased) / lo.nra, 4),
                            "annual_rent": round(sum(s.area * s.rent_psf for s in leased))}
    elif lo.units:
        occ = [u for u in lo.units if u.resident]
        out["rent_roll"] = {"units": len(lo.units), "occupied": len(occ), "occupancy": round(len(occ) / len(lo.units), 4),
                            "annual_rent": round(sum(u.rent_month * 12 for u in occ))}
    else:
        out["rent_roll"] = {"units": lo.unit_count, "occupied": sum(r["occupied"] for r in lo.mix),
                            "annual_rent": round(sum(r["occupied"] * r["rent"] * 12 for r in lo.mix))}
    out.update(getattr(lo, "truth_extra", {}))
    if lo.appraisal:
        a = lo.appraisal
        out["appraisal"] = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in a.items()
                            if k in ("eff", "value", "cap", "discount", "exit_cap", "noi", "egi", "opex", "occ")}
    return out


def main() -> None:
    only = set(sys.argv[1:])  # loan ids: (re)write only these; none = all
    if ROOT.exists() and not only:
        shutil.rmtree(ROOT / "collateral", ignore_errors=True)
    TRUTH.mkdir(parents=True, exist_ok=True)
    for lo in build():
        if only and lo.loan_id not in only:
            continue
        d = ROOT / "collateral" / lo.loan_id
        if only:  # a full run already cleared collateral/; clear this loan so renamed documents leave no stale file
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        for kind, variant, kw in lo.docs:
            if kind == "appraisal":
                doc_appraisal(lo, d, variant)
            elif kind == "rent_roll":
                doc_rent_roll(kw.get("source", lo), d, variant, **kw)
            else:
                doc_statement(lo, d, variant, **kw)
        (TRUTH / f"{lo.loan_id}.json").write_text(json.dumps(truth(lo), indent=2, default=str))
        print(lo.loan_id, lo.ptype, sorted(p.name for p in d.iterdir()))


if __name__ == "__main__":
    main()
