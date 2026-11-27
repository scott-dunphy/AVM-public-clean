"""Small file helpers shared by the reference loaders (I/O lives in this layer, A.2)."""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any

import yaml

DATA_ROOT_ENV = "AVM_DATA_ROOT"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def data_root(root: str | os.PathLike[str] | None = None) -> Path:
    """Data root: explicit ``root``, else ``$AVM_DATA_ROOT``, else ``{project}/avm_data``.

    The only implementation: ``avm.store.config`` re-exports it, so the CLI, the web app and the reference loaders
    (and ``scripts/build_ncreif_series.py`` without ``--data-root``) agree whatever the working directory."""
    if root is not None:
        return Path(root)
    env = os.environ.get(DATA_ROOT_ENV)
    return Path(env) if env else PROJECT_ROOT / "avm_data"


def reference_dir(root: str | os.PathLike[str] | None = None) -> Path:
    """``{data_root}/reference``."""
    return data_root(root) / "reference"


def read_csv_rows(path: str | os.PathLike[str]) -> list[tuple[int, dict[str, str]]]:
    """``(spreadsheet_row, row_dict)`` pairs; the header is row 1, first data row is 2.

    Fully blank lines are skipped (their row numbers are still counted).
    """
    out: list[tuple[int, dict[str, str]]] = []
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if all((v is None or str(v).strip() == "") for v in row.values()):
                continue
            clean = {(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items() if k is not None}
            out.append((reader.line_num, clean))
    return out


def read_yaml(path: str | os.PathLike[str]) -> Any:
    """Parsed YAML document (``None`` for an empty file)."""
    with Path(path).open(encoding="utf-8") as f:
        return yaml.safe_load(f)
