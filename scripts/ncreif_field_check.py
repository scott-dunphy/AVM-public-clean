"""Phase 0 field check for the value benchmark (docs/VALUE_BENCHMARK_PLAN.md 6, P0).

Licensed user only.  About two dozen small national single-quarter queries.  Prints one JSON document (no credentials):
the control, the unit-field candidates, the size and year-built coverage, and whether the expression aggregates
(AVG, StDev, LOG) are accepted.  A query the API rejects with HTTP 500 is recorded as REJECTED and the check goes on.

    python scripts/ncreif_field_check.py [--credentials FILE] [--quarter 20263] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ncreif_api import NcreifApi, QueryRejected, load_credentials  # noqa: E402

UNIT_CANDIDATES = ("Units", "UnitCount", "NumUnits", "NumberOfUnits", "Unit_Count")
IMPOSSIBLE = 100000000
BY_TYPE = "[PropertyType]"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--credentials", type=Path, default=None)
    ap.add_argument("--quarter", type=int, default=20263)
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    q = a.quarter
    api = NcreifApi(*load_credentials(a.credentials))
    base = f"[NPI_Plus]=1 AND [YYYYQ]={q}"
    checks: dict = {}

    def safe(select: str, where: str, group: str):
        """Rows, or the string REJECTED when the API returns 500 (a query-shape error, not retried)."""
        try:
            return api.query(select, where, group)
        except QueryRejected as e:
            return f"REJECTED: {e}"

    def count(where: str):
        rows = safe("COUNT(MV) AS n", where, "[YYYYQ]")
        if isinstance(rows, str):
            return rows
        return int(float(rows[0]["n"])) if rows else 0

    # (a) baseline and control: a field name that does not exist.
    checks["baseline"] = count(base)
    checks["control_fake_field_gt0"] = count(f"{base} AND [ZzNoSuchField]>0")
    checks["control_fake_field_impossible"] = count(f"{base} AND [ZzNoSuchField]>{IMPOSSIBLE}")

    # (b) square feet: a positive filter keeps most rows; an impossible one keeps none.
    checks["sqft_gt0"] = count(f"{base} AND [SqFt]>0")
    checks["sqft_impossible"] = count(f"{base} AND [SqFt]>{IMPOSSIBLE}")

    # (c) unit-count candidates. A real field: the impossible filter gives 0 and the positive one keeps some rows.
    # A misspelled name gives the control's count for both filters, so a count equal to the control is rejected.
    units = {}
    for name in UNIT_CANDIDATES:
        units[name] = {"gt0": count(f"{base} AND [{name}]>0"),
                       "impossible": count(f"{base} AND [{name}]>{IMPOSSIBLE}")}
    checks["units_candidates"] = units
    control = checks["control_fake_field_gt0"]
    accepted = [n for n, v in units.items()
                if isinstance(v["gt0"], int) and isinstance(v["impossible"], int)
                and v["gt0"] > 0 and v["impossible"] == 0 and v["gt0"] != control]
    checks["units_accepted"] = accepted
    unit_field = accepted[0] if accepted else None

    # (d) expression aggregates over square feet (value per SF), with the plan's outlier guard on the ratio.
    where_psf = f"{base} AND [SqFt]>0 AND [MV]>0"
    checks["psf_expr"] = safe("COUNT(MV) AS n, SUM(SqFt) AS sqft_sum, AVG(MV/[SqFt]) AS mean_psf, "
                              "StDev(MV/[SqFt]) AS sd_psf, SUM(MV) AS mv_sum", where_psf, "[YYYYQ]")
    # (e) LOG inside the aggregates, one function per query so a rejection is pinned to it.
    checks["avg_log"] = safe("AVG(LOG(MV/[SqFt])) AS ln_mean, COUNT(MV) AS n", where_psf, "[YYYYQ]")
    checks["stdev_log"] = safe("StDev(LOG(MV/[SqFt])) AS ln_sd, COUNT(MV) AS n", where_psf, "[YYYYQ]")
    # Same aggregates with the outlier guard of the plan (5 to 5,000 per SF), to see the effect.
    where_guard = f"{where_psf} AND MV/[SqFt]>=5 AND MV/[SqFt]<=5000"
    checks["psf_expr_guarded"] = safe("COUNT(MV) AS n, AVG(MV/[SqFt]) AS mean_psf, StDev(MV/[SqFt]) AS sd_psf",
                                      where_guard, "[YYYYQ]")
    checks["avg_log_guarded"] = safe("AVG(LOG(MV/[SqFt])) AS ln_mean, StDev(LOG(MV/[SqFt])) AS ln_sd, COUNT(MV) AS n",
                                     where_guard, "[YYYYQ]")

    # (f) coverage by type. Each on its own, so a rejection is pinned to one function.
    checks["by_type_count"] = safe("COUNT(MV) AS n", base, BY_TYPE)
    checks["by_type_sqft"] = safe("COUNT(MV) AS n_sqft", f"{base} AND [SqFt]>0", BY_TYPE)
    checks["by_type_yrbuilt_count"] = safe("COUNT(YrBuilt) AS n_yr", base, BY_TYPE)
    checks["by_type_yrbuilt_range"] = safe("MIN(YrBuilt) AS yr_min, MAX(YrBuilt) AS yr_max", base, BY_TYPE)
    checks["by_type_yrbuilt_le1800"] = safe("COUNT(MV) AS n", f"{base} AND [YrBuilt]<=1800", BY_TYPE)
    checks["by_type_yrbuilt_gt1800"] = safe("COUNT(MV) AS n", f"{base} AND [YrBuilt]>1800", BY_TYPE)
    if unit_field:
        checks["by_type_units"] = safe(f"COUNT(MV) AS n, COUNT({unit_field}) AS n_units, "
                                       f"SUM({unit_field}) AS units_sum", base, BY_TYPE)
        checks["by_type_mv_per_unit"] = safe(
            f"COUNT(MV) AS n, AVG(MV/[{unit_field}]) AS mv_per_unit, StDev(MV/[{unit_field}]) AS sd_per_unit",
            f"{base} AND [{unit_field}]>0 AND [MV]>0", BY_TYPE)

    res = {"quarter": q, "unit_field": unit_field, "checks": checks, "queries": api.query_count,
           "relogins": api.relogin_count}
    text = json.dumps(res, indent=2, sort_keys=True, default=str)
    if a.out:
        a.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
