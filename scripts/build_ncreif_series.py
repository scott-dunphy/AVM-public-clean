"""Build ``avm_data/reference/ncreif/ncreif_series.csv`` from a licensed user's NCREIF export (C.7).

Run by a licensed user only; never in tests or batch runs; the output is
git-ignored and must not be committed (PLAN H.1, H.2 #1).  Input format: see
``avm_data/reference/ncreif/README.md``.

    python scripts/build_ncreif_series.py export.csv --vintage 2026Q3 [--out PATH] [--data-root DIR]

Rows of the given vintage already in the output are replaced; other vintages are kept.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from avm.contracts import NcreifRow  # noqa: E402
from avm.reference._io import read_csv_rows, reference_dir  # noqa: E402
from avm.reference.ncreif import SERIES_RELPATH  # noqa: E402
from avm.reference.ncreif_series_io import (  # noqa: E402
    COLUMNS,
    EXPORT_REQUIRED as REQUIRED,
    OPTIONAL_MVI,
    merge_vintages,
    read_series,
    rows_from_export,
    write_series,
)

# The row maths, the replace-a-vintage merge and the writer live in ``avm.reference.ncreif_series_io`` (shared with the
# web upload, ``POST /api/ncreif/upload``); this script is the command-line entry.


def build(export: Path, vintage: str) -> list[NcreifRow]:
    rows, errors = rows_from_export(read_csv_rows(export), vintage)
    if errors:
        n, msg = errors[0]
        raise SystemExit(f"{export}: {msg}" if n is None else f"{export} row {n}: {msg}")
    return [r for _, r in rows]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("export", type=Path)
    ap.add_argument("--vintage", required=True, help="release, e.g. 2026Q3")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--data-root", default=None)
    a = ap.parse_args(argv)
    out = a.out or reference_dir(a.data_root) / SERIES_RELPATH
    new = build(a.export, a.vintage)
    rows = merge_vintages(read_series(out), new)
    write_series(out, rows)  # validates strings, duplicates, total = income + capital; atomic
    print(f"wrote {len(new)} rows for {a.vintage} ({len(rows)} total) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
