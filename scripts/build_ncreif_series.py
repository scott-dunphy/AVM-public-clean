"""Build ``avm_data/reference/ncreif/ncreif_series.csv`` from a licensed user's NCREIF export (C.7).

Run by a licensed user only; never in tests or batch runs; the output is
git-ignored and must not be committed (PLAN H.1, H.2 #1).  Input format: see
``avm_data/reference/ncreif/README.md``.

    python scripts/build_ncreif_series.py export.csv --vintage 2026Q3 [--out PATH] [--data-root DIR]

Rows of the given vintage already in the output are replaced; other vintages are kept.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from avm.contracts import NcreifRow  # noqa: E402
from avm.reference._io import read_csv_rows, reference_dir  # noqa: E402
from avm.reference.ncreif import SERIES_RELPATH, NcreifStore, series_row_from_sums  # noqa: E402

COLUMNS = list(NcreifRow.model_fields)
REQUIRED = (
    "yyyyq", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage",
    "NOI", "MV", "MVLag1", "CapEx", "PSales", "Denom", "Prop_Count",
)  # fmt: skip
OPTIONAL_MVI = ("MVI_MV", "MVI_MVLag1", "MVI_PSales")
"""Optional NCREIF MVI sums (MVIFLAG = 1 subset); blank or absent -> no ``mvi`` for that row."""


def _opt(r: dict, k: str) -> float | None:
    v = r.get(k)
    return None if v is None or str(v).strip() == "" else float(v)


def build(export: Path, vintage: str) -> list[NcreifRow]:
    out = []
    for n, r in read_csv_rows(export):
        missing = [c for c in REQUIRED if c not in r]
        if missing:
            raise SystemExit(f"{export}: missing columns {missing}")
        try:
            out.append(
                series_row_from_sums(
                    vintage=vintage,
                    yyyyq=int(r["yyyyq"]),
                    property_type=r["property_type"],
                    property_subtype=r["property_subtype"] or None,
                    geo_level=r["geo_level"],
                    geo_code=r["geo_code"],
                    cbsa_vintage=r["cbsa_vintage"],
                    noi=float(r["NOI"]),
                    mv=float(r["MV"]),
                    mv_lag1=float(r["MVLag1"]),
                    capex=float(r["CapEx"]),
                    psales=float(r["PSales"] or 0.0),
                    denom=float(r["Denom"]),
                    prop_count=int(float(r["Prop_Count"])),
                    mvi_mv=_opt(r, "MVI_MV"),
                    mvi_mv_lag1=_opt(r, "MVI_MVLag1"),
                    mvi_psales=_opt(r, "MVI_PSales"),
                )
            )
        except (ValueError, ZeroDivisionError) as e:
            raise SystemExit(f"{export} row {n}: {e}") from e
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("export", type=Path)
    ap.add_argument("--vintage", required=True, help="release, e.g. 2026Q3")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--data-root", default=None)
    a = ap.parse_args(argv)
    out = a.out or reference_dir(a.data_root) / SERIES_RELPATH
    new = build(a.export, a.vintage)
    kept: list[NcreifRow] = []
    if out.exists():
        kept = [NcreifRow.model_validate(r) for _, r in read_csv_rows(out)]
        kept = [r for r in kept if r.vintage != a.vintage]
    rows = sorted(kept + new, key=lambda r: (r.vintage, r.property_type, r.property_subtype or "", r.geo_level.value,
                                             r.geo_code, r.cbsa_vintage.value, r.yyyyq))
    NcreifStore(rows)  # validates strings, duplicates, total = income + capital
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        for r in rows:
            d = r.model_dump(mode="json")
            d["property_subtype"] = d["property_subtype"] or ""
            w.writerow({k: repr(v) if isinstance(v, float) else v for k, v in d.items()})
    print(f"wrote {len(new)} rows for {a.vintage} ({len(rows)} total) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
