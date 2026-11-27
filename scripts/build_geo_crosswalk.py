"""Build ``avm_data/reference/geo/zip_cbsa.csv`` and ``cbsa.csv`` from two public Census files (C.8a).

    python scripts/build_geo_crosswalk.py --download [--data-root DIR]          # fetch both files from census.gov
    python scripts/build_geo_crosswalk.py ZCTA_COUNTY.txt DELINEATION.xlsx [--data-root DIR]

Inputs (free, no login):
* ``tab20_zcta520_county20_natl.txt``: 2020 ZCTA-to-county relationship file
  (www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/), land area of each ZCTA in each county.
* ``list1_2023.xlsx``: July 2023 CBSA delineation, the first built on 2020-Census CBSAs
  (www2.census.gov/programs-surveys/metro-micro/geographies/reference-files/2023/delineation-files/).

A ZIP (ZCTA) gets one row per CBSA its land falls in, ``land_share`` = its land in that CBSA's counties / its total
land; ``Geo.cbsa_for_zip`` takes the largest share.  A ZIP whose land is mostly outside every CBSA gets no rows (no
CBSA, V-IN-05 warn upstream) rather than the CBSA that holds a sliver of it.  PO-box-only ZIPs have no ZCTA and stay
unknown.  ``cbsa_vintage`` is 2020 (2020-Census CBSAs).  Rows of ``cbsa_code`` 999xx (synthetic placeholders) are kept.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VINTAGE = 2020
ZCTA_URL = "https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/tab20_zcta520_county20_natl.txt"
DELINEATION_URL = ("https://www2.census.gov/programs-surveys/metro-micro/geographies/reference-files/2023/"
                   "delineation-files/list1_2023.xlsx")
STATE_FIPS = {
    "01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC",
    "12": "FL", "13": "GA", "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY",
    "22": "LA", "23": "ME", "24": "MD", "25": "MA", "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT",
    "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY", "37": "NC", "38": "ND", "39": "OH",
    "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX", "49": "UT",
    "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "72": "PR",
}


def delineation(path: Path) -> tuple[dict[str, str], dict[str, dict]]:
    """``({county_fips5: cbsa}, {cbsa: {title, type, principal_state}})``."""
    import openpyxl

    ws = openpyxl.load_workbook(path, read_only=True).active
    county, cbsa = {}, {}
    header = None
    for row in ws.iter_rows(values_only=True):
        if header is None:
            if row and row[0] == "CBSA Code":
                header = {h: i for i, h in enumerate(row)}
            continue
        code = row[header["CBSA Code"]]
        st, co = row[header["FIPS State Code"]], row[header["FIPS County Code"]]
        if not code or not st or not co or not str(code).isdigit():
            continue  # notes below the table
        code = str(code).zfill(5)
        county[str(st).zfill(2) + str(co).zfill(3)] = code
        kind = row[header["Metropolitan/Micropolitan Statistical Area"]] or ""
        title = row[header["CBSA Title"]]
        # the principal state is the first state of the title ("Washington-Arlington-Alexandria, DC-VA-MD-WV" -> DC)
        principal = str(title).rsplit(", ", 1)[-1].split("-")[0] if title and ", " in str(title) else \
            STATE_FIPS.get(str(st).zfill(2), "")
        if code not in cbsa or row[header["Central/Outlying County"]] == "Central" and not cbsa[code]["central"]:
            cbsa[code] = {"title": title, "type": "metro" if kind.startswith("Metropolitan") else "micro",
                          "principal_state": principal, "central": row[header["Central/Outlying County"]] == "Central"}
    return county, cbsa


def zip_rows(path: Path, county_cbsa: dict[str, str]) -> list[dict]:
    land: dict[str, float] = {}
    by: dict[str, dict[str | None, float]] = defaultdict(lambda: defaultdict(float))
    state_land: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f, delimiter="|"):
            z = (r["GEOID_ZCTA5_20"] or "").strip()
            if not z:
                continue  # county land outside every ZCTA
            part = float(r["AREALAND_PART"] or 0)
            land[z] = float(r["AREALAND_ZCTA5_20"] or 0)
            fips = r["GEOID_COUNTY_20"]
            by[z][county_cbsa.get(fips)] += part
            state_land[z][STATE_FIPS.get(fips[:2], "")] += part
    out = []
    for z, parts in sorted(by.items()):
        total = land[z] or sum(parts.values())
        if total <= 0:
            continue
        outside = parts.get(None, 0.0)
        in_cbsa = {c: a for c, a in parts.items() if c is not None and a > 0}
        if not in_cbsa or outside > max(in_cbsa.values()):
            continue
        state = max(state_land[z].items(), key=lambda kv: kv[1])[0]
        for c, a in sorted(in_cbsa.items()):
            out.append({"zip": z, "cbsa_code": c, "land_share": round(a / total, 6), "state": state,
                        "census_vintage": VINTAGE})
    return out


def _keep_synthetic(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("cbsa_code", "").startswith("999")]


def _write(path: Path, cols: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def download(folder: Path) -> tuple[Path, Path]:
    """Both Census source files into ``folder`` (kept beside the built CSVs as the record of what they came from)."""
    import urllib.request

    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for url in (ZCTA_URL, DELINEATION_URL):
        dest = folder / url.rsplit("/", 1)[-1]
        req = urllib.request.Request(url, headers={"User-Agent": "avm-geo-crosswalk"})
        with urllib.request.urlopen(req, timeout=120) as r, dest.open("wb") as f:
            f.write(r.read())
        print(f"downloaded {dest.name} ({dest.stat().st_size:,} bytes)")
        out.append(dest)
    return out[0], out[1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("zcta_county", type=Path, nargs="?")
    ap.add_argument("delineation", type=Path, nargs="?")
    ap.add_argument("--download", action="store_true", help="fetch both Census files (about 7 MB) first")
    ap.add_argument("--data-root", type=Path, default=ROOT / "avm_data")
    a = ap.parse_args()
    if a.download:
        a.zcta_county, a.delineation = download(a.data_root / "reference" / "geo" / "census")
    elif a.zcta_county is None or a.delineation is None:
        ap.error("give both Census files, or --download")
    out = a.data_root / "reference" / "geo"
    out.mkdir(parents=True, exist_ok=True)
    county, cbsa = delineation(a.delineation)
    zrows = zip_rows(a.zcta_county, county)
    crows = [{"cbsa_code": c, "title": v["title"], "type": v["type"], "principal_state": v["principal_state"],
              "census_vintage": VINTAGE} for c, v in sorted(cbsa.items())]
    zcols = ["zip", "cbsa_code", "land_share", "state", "census_vintage"]
    ccols = ["cbsa_code", "title", "type", "principal_state", "census_vintage"]
    _write(out / "zip_cbsa.csv", zcols, zrows + _keep_synthetic(out / "zip_cbsa.csv"))
    _write(out / "cbsa.csv", ccols, crows + _keep_synthetic(out / "cbsa.csv"))
    print(f"{len({r['zip'] for r in zrows}):,} ZIPs, {len(zrows):,} ZIP-CBSA rows, {len(crows):,} CBSAs -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
