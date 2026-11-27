"""Synthetic NCREIF value benchmark vintage for tests (docs/VALUE_BENCHMARK_PLAN.md 2.1, 2.5).

Nothing here is NCREIF data: every figure is invented, and the file is written under a test's own tmp folder.  Each
property type has one all-ages cell per quarter in the golden loans' CBSA (50 properties), so the top of the CBSA chain
is found.  A national cell is written too; the benchmark never reads it.
"""

from __future__ import annotations

import math
from pathlib import Path

from avm.reference import value_benchmark as vb

# (basis, property_type, subtype, mean value per quantity, sd per quantity)
CELLS: tuple[tuple[str, str, str, float, float], ...] = (
    ("sf", "Office", "", 300.0, 120.0),
    ("sf", "Industrial", "", 110.0, 45.0),
    ("sf", "Retail", "", 220.0, 80.0),
    ("sf", "Retail", "Retail: Mall", 190.0, 60.0),
    ("sf", "Self Storage", "", 95.0, 30.0),
    ("unit", "Residential", "", 180_000.0, 50_000.0),
    ("unit", "Seniors Housing", "", 210_000.0, 60_000.0),
)
QUARTERS = (20262, 20263)


CBSA = "99901"
"""The CBSA of the golden loans: the only geography the benchmark reads (user decision 2026-11-25)."""


def cell_rows(*, log_moments: bool = True, prop_count: int = 50, quarters: tuple[int, ...] = QUARTERS,
              cbsas: tuple[str, ...] = (CBSA,)) -> list[vb.CellRow]:
    """One all-ages cell per type and CBSA, and one national cell per type, for each quarter."""
    out: list[vb.CellRow] = []
    for q in quarters:
        for basis, ptype, sub, mean, sd in CELLS:
            cv = sd / mean
            sig = math.sqrt(math.log(1.0 + cv * cv))
            mu = math.log(mean) - sig * sig / 2.0
            qty = 1_000_000.0 if basis == "sf" else 10_000.0
            for level, code, cvint in [(vb.GEO_CBSA, c, vb.CBSA_VINTAGE_2020) for c in cbsas] + \
                    [(vb.GEO_NATIONAL, vb.NATIONAL_CODE, "")]:
                out.append(vb.CellRow(
                    basis=basis, property_type=ptype, property_subtype=sub, geo_level=level, geo_code=code,
                    cbsa_vintage=cvint, age_band=vb.AGE_ALL, yyyyq=q, prop_count=prop_count,
                    sum_mv=mean * qty, sum_qty=qty, mean=mean, sd=sd,
                    ln_mean=mu if log_moments else None, ln_sd=sig if log_moments else None))
    return out


def write_vintage(data_root: Path, *, log_moments: bool = True, prop_count: int = 50) -> vb.VintageMeta:
    """Write the synthetic vintage ``2026Q3`` under ``{data_root}/reference/ncreif/value_benchmark``."""
    return vb.store(vb.vintage_dir(data_root), "2026Q3", cell_rows(log_moments=log_moments, prop_count=prop_count),
                    built_at="2026-11-25T00:00:00+00:00", source="tests/benchmark_helpers.py (synthetic)")
