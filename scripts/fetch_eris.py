"""Download the newest Eris SOFR discount-factor file into the forward-curve store (docs/LOAN_SCHEDULE_PLAN.md 4.5).

Run by hand, outside the ``avm`` package: the package itself never opens a network connection (tests/ai/test_audit.py).
Only a plain GET of two public files; no loan or user data is sent.

    .venv/bin/python scripts/fetch_eris.py [--data-root PATH]
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from avm.reference import rates
from avm.reference._io import data_root

MAX_BYTES = 20 * 1024 * 1024
USER_AGENT = "avm-rates/1"


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - a fixed public https URL
        return r.read(MAX_BYTES + 1)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data-root", type=Path, default=None)
    args = ap.parse_args(argv)
    try:
        snap = rates.fetch_latest(data_root(args.data_root), fetch=_get, fetched_at=datetime.now(UTC))
    except (rates.RateFileError, OSError) as e:
        print(f"fetch failed: {e}", file=sys.stderr)
        return 2
    print(f"curve {snap.curve} {snap.curve_date}: {snap.rows} rows {snap.first}..{snap.last} sha256 "
          f"{snap.sha256[:12]} from {snap.url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
