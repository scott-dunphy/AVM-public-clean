"""Test loans around REAL public multifamily rent rolls (downloaded 2026-11-20 with the user's approval):
the rent roll pages are cut out of the public filing unchanged; the appraisal and T-12 are fake, sized to the roll.
As-of 9/30/2026 for all (user: "assume the dates are 9/30/2026 for testing").

Run: .venv/bin/python -I synthetic20/real_build.py <download dir>
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import generate as g  # noqa: E402
import openpyxl  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402

DL = Path(sys.argv[1])
# id, source file, rent-roll pages (1-based, inclusive), name, city, units, occupied, avg market $/mo, avg sf, truth
REAL = [
    ("R01", "r01_willow_park_nd.pdf", (5, 11), "Willow Park Apartments", ("Fargo", "ND", "58103"), 102, 97, 992, 800,
     {"source": "ND State Tax Commissioner 2023 appeal (Yardi Rent Roll with Lease Charges, as of 12/31/2022)",
      "stated_units": 102, "stated_unit_occupancy_pct": 95.25, "stated_monthly_lease_charges": 97421.0}),
    ("R02", "r02_summit_point_nd.pdf", (5, 11), "Summit Point Apartments", ("Fargo", "ND", "58104"), 87, 84, 840, 750,
     {"source": "ND State Tax Commissioner 2023 appeal (Yardi, as of 12/31/2022)", "stated_units": 87,
      "stated_monthly_lease_charges": 71050.0}),
    ("R04", "r04_barry_pl_dc.pdf", (1, 12), "907 Barry Place", ("Washington", "DC", "20001"), 319, 300, 1900, 600,
     {"source": "DC Office of Zoning BZA 20241 exhibit (Yardi Rent Roll, as of 01/22/2020)", "stated_units": 319}),
    ("R05", "r05_gardnertown_ny.xlsx", None, "Gardnertown", ("Newburgh", "NY", "12550"), 164, 157, 2300, 1037,
     {"source": "public Google Sheet (AppFolio-style rent roll, as of 03/08/2023)", "stated_units": 164,
      "stated_occupancy_pct": 95.7, "stated_monthly_rent": 368026.15}),
    ("R10", "r10_bronx_188th.pdf", (15, 67), "480 East 188th Street", ("Bronx", "NY", "10458"), 765, 748, 1100, 700,
     {"source": "US Bankruptcy Court EDNY 1-25-45747, Doc 1-3 Exhibit A (rent roll printed 11/28/2025)",
      "stated_units": 765, "stated_occupied": 748, "stated_monthly_billed": 806896.69}),
]


def cut_pdf(src: Path, a: int, b: int, out: Path) -> None:
    pdf, new = pdfium.PdfDocument(str(src)), pdfium.PdfDocument.new()
    new.import_pages(pdf, list(range(a - 1, b)))
    new.save(str(out))


def cut_xlsx(src: Path, sheet: str, out: Path) -> None:
    wb = openpyxl.load_workbook(src, data_only=True)
    for ws in list(wb.worksheets):
        if ws.title != sheet:
            wb.remove(ws)
    wb.save(out)


def main() -> None:
    for lid, fname, pages, name, city, units, occ, mkt, sf, truth in REAL:
        g.CITIES[lid] = city
        lo = g.unit_loan(lid, "multifamily", [("All units", units, sf, mkt, occ / units)], 900, 5800, level="mix")
        lo.name = name
        g.set_appraisal(lo, date(2022, 6, 30), 0.0525, 0.0700)
        d = g.ROOT / "collateral" / lid
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        g.doc_appraisal(lo, d, "standard")
        g.doc_statement(lo, d, "t12", file=f"{lid}_T12_operating_statement.xlsx")
        src = DL / fname
        if pages:
            cut_pdf(src, pages[0], pages[1], d / f"{lid}_rent_roll.pdf")
        else:
            cut_xlsx(src, "Gardnertown Rent Roll", d / f"{lid}_rent_roll.xlsx")
        t = g.truth(lo)
        t["rent_roll"] = {"real": True, **truth}
        (g.TRUTH / f"{lid}.json").write_text(json.dumps(t, indent=2, default=str))
        print(lid, sorted(p.name for p in d.iterdir()))


if __name__ == "__main__":
    main()
