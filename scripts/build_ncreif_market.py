"""Market-level NCREIF series and the CBSA -> NCREIF geography crosswalk, from the NCREIF Query Tool API (C.7, C.8a).

Licensed user only; never in tests or batch runs; outputs are git-ignored (see avm_data/reference/ncreif/README.md).

    python scripts/build_ncreif_market.py --credentials CREDS.json --vintage 2026Q3 [--from 20131] [--to 20263]

* ``reference/geo/cbsa_ncreif.csv``: one row per CBSA in the NPI (its NCREIF division, region and state, from the
  properties' own fields; a CBSA spanning several takes the one holding most properties).  ``ncreif_cbsa_or_div`` is
  the CBSA itself: the series are pulled by whole CBSA (2026-11-23, user: "use chicago msa industrial"), so the key
  of the crosswalk and of the series are the same code.  Synthetic rows (999xx) are kept.
* ``reference/ncreif/ncreif_series.csv``: rows of the vintage at geo level cbsa, division and region, by property
  type and by subtype, are replaced; every other row (national cuts, other vintages) is kept.  Masked cuts (fewer
  than 3 properties or managers) are simply absent.

CREDS.json: ``{"email": ..., "password": ...}`` (or env NCREIF_EMAIL / NCREIF_PASSWORD).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from avm.contracts import NcreifRow  # noqa: E402
from avm.reference._io import read_csv_rows, reference_dir  # noqa: E402
from avm.reference.ncreif import SERIES_RELPATH, NcreifStore, series_row_from_sums  # noqa: E402

BASE = "https://qt-api.ncreif.org"
PAUSE = 8.0
CBSA_VINTAGE = "2020"
GEO_FIELD = {"cbsa": "[CBSA]", "division": "[Division]", "region": "[Region]"}
MIN_CROSSWALK_SHARE = 0.9
"""A new crosswalk with fewer real CBSAs than this share of the one on file is refused unless ``--allow-partial``
(2026-11-25 review: a short answer must not replace a full crosswalk and drop CBSAs from every benchmark)."""
MAIN = ("SUM(NOI) AS NOI, SUM(MV) AS MV, SUM(MVLag1) AS MVLag1, SUM(CapEx) AS CapEx, SUM(PSales) AS PSales, "
        "SUM(Denom) AS Denom, COUNT(MV) AS Prop_Count")
MVI = "SUM(MV) AS MVI_MV, SUM(MVLag1) AS MVI_MVLag1, SUM(PSales) AS MVI_PSales"


class Api:
    def __init__(self, email: str, password: str):
        self.token = self._post("/Login/Login", {"Email": email, "Password": password})["message"]

    def _post(self, path: str, body: dict, token: str | None = None) -> dict:
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read())

    def query(self, select: str, where: str, group: str) -> list[dict]:
        out = self._post("/QT_V2/ExecuteQuery", {"p_DataTypeId": 3, "p_SelectQuery": select, "p_WhereClause": where,
                                                  "p_GroupbyClause": group, "p_QueryData": 0, "kpi": ""}, self.token)
        time.sleep(PAUSE)
        rows = out.get("rows") if isinstance(out, dict) else None
        if not isinstance(rows, list):  # an error body is not an empty result (2026-11-25 review)
            raise RuntimeError("NCREIF query response has no rows list; nothing is written")
        return [{f["name"]: f["value"] for f in row["fields"]} for row in rows]


def write_atomic(path: Path, write) -> None:
    """``write(fh)`` into a temporary file beside ``path``, then renamed over it: a failed write leaves the old file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        write(fh)
    os.replace(tmp, path)


def check_crosswalk(new: list[dict], prev_real: int, *, allow_partial: bool) -> None:
    """Raise unless the fetched crosswalk is usable: not empty, and not much smaller than the one on file."""
    if not new:
        raise RuntimeError("crosswalk query returned no CBSAs; nothing is written")
    if prev_real and len(new) < MIN_CROSSWALK_SHARE * prev_real and not allow_partial:
        raise RuntimeError(f"crosswalk has {len(new)} CBSAs, fewer than {MIN_CROSSWALK_SHARE:.0%} of the {prev_real} on "
                           "file; nothing is written (--allow-partial to accept it)")


def crosswalk(api: Api, quarter: int) -> list[dict]:
    rows = api.query("COUNT(MV) AS Props", f"[NPI_Plus]=1 AND [YYYYQ]={quarter} AND [CBSA] IS NOT NULL",
                     "[CBSA],[Division],[Region],[State]")
    best: dict[str, dict] = {}
    for r in rows:
        code = str(r.get("CBSA") or "").strip()
        if not (len(code) == 5 and code.isdigit()) or not r.get("Division") or not r.get("Region"):
            continue
        if code not in best or float(r["Props"]) > float(best[code]["Props"]):
            best[code] = r
    return [{"cbsa_code": c, "cbsa_vintage": CBSA_VINTAGE, "ncreif_cbsa_or_div": c, "ncreif_division": r["Division"],
             "ncreif_region": r["Region"], "state": r["State"]} for c, r in sorted(best.items())]


def series(api: Api, level: str, by_subtype: bool, q0: int, q1: int) -> list[dict]:
    geo = GEO_FIELD[level]
    group = "[YYYYQ],[PropertyType]" + (",[PropertySubType]" if by_subtype else "") + f",{geo}"
    where = f"[NPI_Plus]=1 AND [YYYYQ]>={q0} AND [YYYYQ]<={q1} AND {geo} IS NOT NULL"
    if by_subtype:
        where += " AND [PropertySubType] IS NOT NULL"
    parts = {name: api.query(sel, where + extra, group) for name, sel, extra in (
        ("main", MAIN, ""), ("mvi", MVI, " AND [MVIFLAG]=1"))}

    def key(r):
        return (r["YYYYQ"], r["PropertyType"], r.get("PropertySubType") if by_subtype else None, r[geo.strip("[]")])

    extra = defaultdict(dict)
    for name in ("mvi",):
        for r in parts[name]:
            extra[key(r)].update(r)
    out = []
    for r in parts["main"]:
        k = key(r)
        if by_subtype and not str(k[2] or "").startswith(f"{k[1]}: "):
            continue
        out.append({**r, **{c: extra[k].get(c) for c in ("MVI_MV", "MVI_MVLag1", "MVI_PSales")},
                    "geo_level": level, "geo_code": str(k[3]), "property_subtype": k[2] if by_subtype else None})
    return out


def to_row(vintage: str, r: dict) -> NcreifRow | None:
    def f(k):
        v = r.get(k)
        return None if v in (None, "") else float(v)

    if not f("Denom"):
        return None
    return series_row_from_sums(
        vintage=vintage, yyyyq=int(r["YYYYQ"]), property_type=r["PropertyType"], property_subtype=r["property_subtype"],
        geo_level=r["geo_level"], geo_code=r["geo_code"], cbsa_vintage=CBSA_VINTAGE, noi=f("NOI"), mv=f("MV"),
        mv_lag1=f("MVLag1"), capex=f("CapEx") or 0.0, psales=f("PSales") or 0.0, denom=f("Denom"),
        prop_count=int(float(r["Prop_Count"])), mvi_mv=f("MVI_MV"), mvi_mv_lag1=f("MVI_MVLag1"),
        mvi_psales=f("MVI_PSales"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--credentials", type=Path)
    ap.add_argument("--vintage", required=True)
    ap.add_argument("--from", dest="q0", type=int, default=20131)
    ap.add_argument("--to", dest="q1", type=int, default=None, help="last quarter (default: the vintage's)")
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--allow-partial", action="store_true",
                    help="accept a crosswalk much smaller than the one on file (see MIN_CROSSWALK_SHARE)")
    a = ap.parse_args(argv)
    q1 = a.q1 or int(a.vintage.replace("Q", ""))
    email, password = os.environ.get("NCREIF_EMAIL"), os.environ.get("NCREIF_PASSWORD")
    if not (email and password) and a.credentials:
        c = json.loads(a.credentials.read_text())
        email, password = c["email"], c["password"]
    if not (email and password):
        ap.error("NCREIF credentials: --credentials or NCREIF_EMAIL / NCREIF_PASSWORD")
    api = Api(email, password)
    ref = reference_dir(a.data_root)

    # every query first; nothing is written until both answers are in and usable (2026-11-25 review)
    xw = crosswalk(api, q1)
    xw_path = ref / "geo" / "cbsa_ncreif.csv"
    cols = ["cbsa_code", "cbsa_vintage", "ncreif_cbsa_or_div", "ncreif_division", "ncreif_region", "state"]
    old_xw = [r for _, r in read_csv_rows(xw_path)] if xw_path.exists() else []
    keep = [r for r in old_xw if r["cbsa_code"].startswith("999")]
    check_crosswalk(xw, sum(1 for r in old_xw if not r["cbsa_code"].startswith("999")), allow_partial=a.allow_partial)

    new: list[NcreifRow] = []
    for level in ("cbsa", "division", "region"):
        for by_sub in (False, True):
            got = [x for x in (to_row(a.vintage, r) for r in series(api, level, by_sub, a.q0, q1)) if x is not None]
            print(f"{level} {'subtype' if by_sub else 'type'}: {len(got)} rows")
            new += got
    if not new:
        raise RuntimeError("series query returned no rows; nothing is written")
    out = reference_dir(a.data_root) / SERIES_RELPATH
    replaced = {(r.property_type, r.property_subtype, r.geo_level.value, r.geo_code) for r in new}
    kept = [NcreifRow.model_validate(r) for _, r in read_csv_rows(out)] if out.exists() else []
    kept = [r for r in kept if not (r.vintage == a.vintage and r.geo_level.value != "national"
                                    and (r.property_type, r.property_subtype, r.geo_level.value, r.geo_code) in replaced)]
    rows = sorted(kept + new, key=lambda r: (r.vintage, r.property_type, r.property_subtype or "", r.geo_level.value,
                                             r.geo_code, r.cbsa_vintage.value, r.yyyyq))
    NcreifStore(rows)  # validates

    def write_series(fh) -> None:
        w = csv.DictWriter(fh, fieldnames=list(NcreifRow.model_fields), lineterminator="\n")
        w.writeheader()
        for r in rows:
            d = r.model_dump(mode="json")
            d["property_subtype"] = d["property_subtype"] or ""
            w.writerow({k: repr(v) if isinstance(v, float) else v for k, v in d.items()})

    def write_crosswalk(fh) -> None:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(keep + xw)

    write_atomic(xw_path, write_crosswalk)
    print(f"crosswalk: {len(xw)} CBSAs -> {xw_path}")
    write_atomic(out, write_series)
    print(f"series: {len(new)} market rows, {len(rows)} total -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
