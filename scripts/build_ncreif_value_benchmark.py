"""Licensed pull for the market value benchmark (docs/VALUE_BENCHMARK_PLAN.md 2 and 6, P1).

Licensed user only.  Batches never run this; tests run it only against a fake API.

    python scripts/build_ncreif_value_benchmark.py --last-quarter 20263 [--credentials FILE] [--out-dir DIR]
    python scripts/build_ncreif_value_benchmark.py --last-quarter 20263 --dry-run     (no network: lists the queries)
    python scripts/build_ncreif_value_benchmark.py --last-quarter 20263 --probe       (one query, to check the shape)

The pull is 128 queries: basis (per SF, per unit) x geography (CBSA, division, region, national) x dimension (type,
subtype) x age band (eight bands, each a WHERE clause).  Each query groups by quarter over the window (the last four
quarters) and by the cell keys, so one query returns every cell of its dimension.  Masked cells are absent from the
result.  Each cell carries count, summed value, summed quantity, and the mean and standard deviation of value per
quantity and of its natural log (NCREIF returns no medians).

Outputs ``{vintage}.csv`` and ``{vintage}.meta.json`` in the value-benchmark directory (avm/reference/value_benchmark.py).
A query the API rejects with HTTP 500 stops the build: the shape is wrong, and a retry will fail the same way.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(_REPO))

from ncreif_api import NcreifApi, load_credentials  # noqa: E402

from avm.contracts.periods import quarter_add  # noqa: E402
from avm.reference import value_benchmark as vb  # noqa: E402
from avm.reference._io import reference_dir  # noqa: E402

WINDOW_QUARTERS = 4
SF_RATIO_GUARD = (5.0, 5000.0)
UNIT_RATIO_GUARD = (5000.0, 2000000.0)
UNIT_TYPES = ("Residential", "Seniors Housing")
SF_TYPES_FOR_COVERAGE = ("Industrial", "Office", "Retail", "Self Storage")
MAX_MASKED_SHARE = 0.5
"""Coverage gate (2026-11-25 review): a pull whose CBSA x SF-type cells are more than this share absent is refused
unless ``--allow-partial``; a pull with no cells at all is always refused.  Judgement value, not from NCREIF."""
GEO_FIELD = {vb.GEO_CBSA: "CBSA", vb.GEO_DIVISION: "Division", vb.GEO_REGION: "Region", vb.GEO_NATIONAL: None}
BAND_WHERE = {
    "pre1980": "[YrBuilt]>1800 AND [YrBuilt]<1980",
    "1980_1999": "[YrBuilt]>=1980 AND [YrBuilt]<2000",
    "2000_2009": "[YrBuilt]>=2000 AND [YrBuilt]<2010",
    "2010_2019": "[YrBuilt]>=2010 AND [YrBuilt]<2020",
    "2020_plus": "[YrBuilt]>=2020",
    "pre2000": "[YrBuilt]>1800 AND [YrBuilt]<2000",
    "2000_plus": "[YrBuilt]>=2000",
    vb.AGE_ALL: None,
}
BANDS = tuple(BAND_WHERE)
DIMENSIONS = ("type", "subtype")
SOURCE = "NCREIF Query Tool, DataTypeId 3 (NPI_Plus=1), pulled by scripts/build_ncreif_value_benchmark.py"


@dataclass(frozen=True)
class QuerySpec:
    basis: str
    geo_level: str
    dimension: str
    age_band: str
    select: str
    where: str
    group: str


def quantity_field(basis: str) -> str:
    return "SqFt" if basis == vb.BASIS_SF else "Units"


def build_where(basis: str, geo_level: str, dimension: str, age_band: str, q0: int, q1: int) -> str:
    qty = quantity_field(basis)
    lo, hi = SF_RATIO_GUARD if basis == vb.BASIS_SF else UNIT_RATIO_GUARD
    parts = ["[NPI_Plus]=1", f"[YYYYQ]>={q0}", f"[YYYYQ]<={q1}", "[MV]>0", f"[{qty}]>0",
             f"MV/[{qty}]>={int(lo)}", f"MV/[{qty}]<={int(hi)}"]  # fmt: skip
    geo_field = GEO_FIELD[geo_level]
    if geo_field:
        parts.append(f"[{geo_field}] IS NOT NULL")
    if dimension == "subtype":
        parts.append("[PropertySubType] IS NOT NULL")
    if basis == vb.BASIS_UNIT:
        parts.append("([PropertyType]='Residential' OR [PropertyType]='Seniors Housing')")
    band = BAND_WHERE[age_band]
    if band:
        parts.append(f"({band})")
    return " AND ".join(parts)


def build_group(geo_level: str, dimension: str) -> str:
    cols = ["[YYYYQ]", "[PropertyType]"]
    if dimension == "subtype":
        cols.append("[PropertySubType]")
    geo_field = GEO_FIELD[geo_level]
    if geo_field:
        cols.append(f"[{geo_field}]")
    return ",".join(cols)


def build_select(basis: str) -> str:
    qty = quantity_field(basis)
    return (f"COUNT(MV) AS n, SUM(MV) AS sum_mv, SUM({qty}) AS sum_qty, AVG(MV/[{qty}]) AS mean_q, "
            f"StDev(MV/[{qty}]) AS sd_q, AVG(LOG(MV/[{qty}])) AS ln_mean, StDev(LOG(MV/[{qty}])) AS ln_sd")


def window(last_q: int) -> tuple[int, int]:
    return quarter_add(last_q, -(WINDOW_QUARTERS - 1)), last_q


def plan_queries(last_q: int) -> list[QuerySpec]:
    q0, q1 = window(last_q)
    out = []
    for basis in (vb.BASIS_SF, vb.BASIS_UNIT):
        for geo in vb.GEO_LEVELS:
            for dim in DIMENSIONS:
                for band in BANDS:
                    out.append(QuerySpec(basis=basis, geo_level=geo, dimension=dim, age_band=band,
                                         select=build_select(basis),
                                         where=build_where(basis, geo, dim, band, q0, q1),
                                         group=build_group(geo, dim)))
    return out


def _opt(s: Any) -> float | None:
    return None if s in (None, "") else float(s)


def parse_rows(spec: QuerySpec, rows: list[dict[str, Any]]) -> list[vb.CellRow]:
    geo_field = GEO_FIELD[spec.geo_level]
    cbsa_vintage = vb.CBSA_VINTAGE_2020 if spec.geo_level == vb.GEO_CBSA else ""
    out = []
    for r in rows:
        ptype = str(r["PropertyType"])
        sub = str(r.get("PropertySubType") or "") if spec.dimension == "subtype" else ""
        if sub and not sub.startswith(f"{ptype}: "):
            continue  # a subtype of another type can only come from a stray group; the transitioned names are "Type: X"
        code = str(r[geo_field]).strip() if geo_field else vb.NATIONAL_CODE
        if not code:
            continue
        n = int(float(r["n"]))
        if n <= 0:
            continue
        out.append(vb.CellRow(
            basis=spec.basis, property_type=ptype, property_subtype=sub, geo_level=spec.geo_level, geo_code=code,
            cbsa_vintage=cbsa_vintage, age_band=spec.age_band, yyyyq=int(float(r["YYYYQ"])), prop_count=n,
            sum_mv=float(r["sum_mv"]), sum_qty=float(r["sum_qty"]), mean=_opt(r.get("mean_q")),
            sd=_opt(r.get("sd_q")), ln_mean=_opt(r.get("ln_mean")), ln_sd=_opt(r.get("ln_sd"))))  # fmt: skip
    return out


def run(api: Any, specs: list[QuerySpec], *, log=print) -> list[vb.CellRow]:
    cells: list[vb.CellRow] = []
    for i, spec in enumerate(specs, start=1):
        rows = api.query(spec.select, spec.where, spec.group)
        cells.extend(parse_rows(spec, rows))
        if i % 16 == 0 or i == len(specs):
            log(f"queries {i}/{len(specs)}, cells so far {len(cells)}")
    return cells


def read_crosswalk_cbsas(data_root: str | None) -> list[str] | None:
    p = reference_dir(data_root) / "geo" / "cbsa_ncreif.csv"
    if not p.is_file():
        return None
    with p.open(newline="", encoding="utf-8-sig") as fh:
        return sorted({r["cbsa_code"].strip() for r in csv.DictReader(fh) if r.get("cbsa_code", "").strip()})


def coverage_stats(cells: list[vb.CellRow], last_q: int, cbsas: list[str] | None) -> dict[str, Any]:
    """Counts by basis and level, and the share of the CBSA x SF type cells (all ages, last quarter) that are
    absent.  The expected cells come from the NCREIF crosswalk (every CBSA in the NPI), so a masked cell shows as a gap."""
    by_level = Counter(f"{c.basis}/{c.geo_level}" for c in cells)
    stats: dict[str, Any] = {"cells": len(cells), "cells_by_level": dict(sorted(by_level.items()))}
    if cbsas is None:
        stats["masked_share_cbsa_sf_types"] = None
        stats["masked_share_note"] = "crosswalk not on file; no expected cell count"
        return stats
    present = {(c.geo_code, c.property_type) for c in cells
               if c.basis == vb.BASIS_SF and c.geo_level == vb.GEO_CBSA and c.property_type in SF_TYPES_FOR_COVERAGE
               and not c.property_subtype and c.age_band == vb.AGE_ALL and c.yyyyq == last_q}
    expected = [(cb, t) for cb in cbsas for t in SF_TYPES_FOR_COVERAGE]
    got = sum(1 for k in expected if k in present)
    stats["expected_cbsa_sf_type_cells"] = len(expected)
    stats["present_cbsa_sf_type_cells"] = got
    stats["masked_share_cbsa_sf_types"] = round(1 - got / len(expected), 4) if expected else None
    return stats


def check_coverage(cells: list[vb.CellRow], stats: dict[str, Any], *, allow_partial: bool) -> None:
    """Raise before anything is stored unless the pull has cells and not too many expected cells are masked."""
    if not cells:
        raise RuntimeError("the pull returned no cells; nothing is stored")
    share = stats.get("masked_share_cbsa_sf_types")
    if share is not None and share > MAX_MASKED_SHARE and not allow_partial:
        raise RuntimeError(f"{share:.0%} of the CBSA x SF-type cells are absent (limit {MAX_MASKED_SHARE:.0%}); nothing is "
                           "stored (--allow-partial to store it)")


def meta_extra(last_q: int, api_stats: dict[str, int], stats: dict[str, Any]) -> dict[str, Any]:
    q0, q1 = window(last_q)
    return {
        "as_of_quarter": last_q,
        "window_quarters": [q0, q1],
        "data_type_id": 3,
        "npi_plus": 1,
        "cbsa_vintage": vb.CBSA_VINTAGE_2020,
        "query_count": api_stats["queries"],
        "relogins": api_stats["relogins"],
        "field_names": {"value": "MV", "sf_quantity": "SqFt", "unit_quantity": "Units", "year_built": "YrBuilt",
                        "property_type": "PropertyType", "subtype": "PropertySubType", "cbsa": "CBSA",
                        "division": "Division", "region": "Region", "npi_flag": "NPI_Plus", "quarter": "YYYYQ"},
        "units_note": "per unit for Residential and Seniors Housing only; Units is blank or 0 for types that do not "
                      "report it",
        "guards": {"sf_ratio": list(SF_RATIO_GUARD), "unit_ratio": list(UNIT_RATIO_GUARD),
                   "unit_types": list(UNIT_TYPES)},
        "bands": {k: v for k, v in BAND_WHERE.items()},
        "moments": "log (ln_mean, ln_sd) and plain (mean, sd) of value per quantity",
        "stats": stats,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--credentials", type=Path, default=None)
    ap.add_argument("--last-quarter", type=int, required=True, help="yyyyq, e.g. 20263 for 2026Q3")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--data-root", default=None)
    ap.add_argument("--allow-partial", action="store_true", help="store a pull that fails the coverage gate")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="list the queries; no network")
    mode.add_argument("--probe", action="store_true", help="run one national query and print its shape")
    a = ap.parse_args(argv)

    specs = plan_queries(a.last_quarter)
    if a.dry_run:
        print(f"{len(specs)} queries for {vb.label_of(a.last_quarter)} window {window(a.last_quarter)}")
        for s in specs[:2]:
            print(s.where, "|", s.group)
        return 0
    if a.probe:
        probe = next(s for s in specs if s.geo_level == vb.GEO_NATIONAL and s.basis == vb.BASIS_SF
                     and s.dimension == "type" and s.age_band == vb.AGE_ALL)
        api = NcreifApi(*load_credentials(a.credentials))
        cells = parse_rows(probe, api.query(probe.select, probe.where, probe.group))
        for c in cells:
            print(c.key(), c.prop_count, c.mean, c.sd, c.ln_mean, c.ln_sd)
        print(f"probe ok: {len(cells)} cells, {api.query_count} query")
        return 0

    out_dir = a.out_dir or vb.vintage_dir(a.data_root)
    api = NcreifApi(*load_credentials(a.credentials))
    cells = run(api, specs)
    cbsas = read_crosswalk_cbsas(a.data_root)
    stats = coverage_stats(cells, a.last_quarter, cbsas)
    check_coverage(cells, stats, allow_partial=a.allow_partial)
    api_stats = {"queries": api.query_count, "relogins": api.relogin_count}
    label = vb.label_of(a.last_quarter)
    meta = vb.store(out_dir, label, cells, built_at=datetime.now(UTC).isoformat(timespec="seconds"), source=SOURCE,
                    extra=meta_extra(a.last_quarter, api_stats, stats))
    print(f"vintage {meta.vintage}: {meta.rows} cells, {api_stats['queries']} queries, sha256 {meta.sha256} -> {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
