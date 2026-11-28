"""Reading, building and writing ``reference/ncreif/ncreif_series.csv`` (C.7).

One implementation for the builder script (``scripts/build_ncreif_series.py``) and the web upload
(the Assumption library page's NCREIF section): rows from a query-tool export, replace-a-vintage merge, sort order, CSV text and an
atomic write.  No index maths here beyond ``series_row_from_sums`` (``avm.reference.ncreif``).
"""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from avm.contracts import NcreifRow
from avm.reference._io import read_csv_rows
from avm.reference.ncreif import NcreifStore, series_row_from_sums

COLUMNS: list[str] = list(NcreifRow.model_fields)
"""Stored columns, in file order."""
EXPORT_REQUIRED = (
    "yyyyq", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage",
    "NOI", "MV", "MVLag1", "CapEx", "PSales", "Denom", "Prop_Count",
)  # fmt: skip
"""Columns of the NCREIF query-tool export (see ``avm_data/reference/ncreif/README.md``)."""
OPTIONAL_MVI = ("MVI_MV", "MVI_MVLag1", "MVI_PSales")
"""Optional NCREIF MVI sums (MVIFLAG = 1 subset); blank or absent -> no ``mvi`` for that row."""

RowError = tuple[int | None, str]
"""``(spreadsheet row or None for the whole file, message)``."""


def sort_key(r: NcreifRow) -> tuple:
    """File order: vintage, type, subtype, geography level, code, CBSA vintage, quarter."""
    return (r.vintage, r.property_type, r.property_subtype or "", r.geo_level.value, r.geo_code,
            r.cbsa_vintage.value, r.yyyyq)


def _opt(r: Mapping[str, Any], k: str) -> float | None:
    v = r.get(k)
    return None if v is None or str(v).strip() == "" else float(v)


def _whole(v: Any, name: str) -> int:
    """A whole number from a cell (``20263`` or ``20263.0``); a fraction is refused, never cut off."""
    f = float(v)
    if not f.is_integer():
        raise ValueError(f"{name} {v!r} is not a whole number")
    return int(f)


def rows_from_export(
    raw: Iterable[tuple[int, Mapping[str, Any]]], vintage: str
) -> tuple[list[tuple[int, NcreifRow]], list[RowError]]:
    """Series rows from query-tool export rows (C.7 formulas), with every bad row listed by its row number."""
    out: list[tuple[int, NcreifRow]] = []
    errors: list[RowError] = []
    for n, r in raw:
        missing = [c for c in EXPORT_REQUIRED if c not in r]
        if missing:
            return [], [(None, f"missing columns {missing}")]
        try:
            out.append((n, series_row_from_sums(
                vintage=vintage,
                yyyyq=_whole(r["yyyyq"], "yyyyq"),
                property_type=str(r["property_type"] or ""),
                property_subtype=(r["property_subtype"] or None),
                geo_level=r["geo_level"],
                geo_code=str(r["geo_code"] or ""),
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
            )))  # fmt: skip
        except (ValueError, TypeError, ZeroDivisionError) as e:
            errors.append((n, short_error(e)))
    return out, errors


def short_error(e: Exception) -> str:
    """One line per problem: pydantic errors as ``field: message``; anything else as its text."""
    errs = getattr(e, "errors", None)
    if callable(errs):
        try:
            parts = []
            for d in errs():
                loc = ".".join(str(x) for x in d.get("loc", ()))
                msg = str(d.get("msg", ""))
                parts.append(f"{loc}: {msg}" if loc else msg)
            if parts:
                return "; ".join(parts)
        except Exception:  # noqa: BLE001  fall back to the plain text
            pass
    return str(e) or type(e).__name__


def read_series(path: str | os.PathLike[str]) -> list[NcreifRow]:
    """Every row of a stored series file (``[]`` when the file is absent)."""
    p = Path(path)
    if not p.exists():
        return []
    rows = []
    for n, raw in read_csv_rows(p):
        try:
            rows.append(NcreifRow.model_validate(raw))
        except ValueError as e:
            raise ValueError(f"{p.name} row {n}: {short_error(e)}") from e
    return rows


def merge_vintages(kept: Iterable[NcreifRow], new: Iterable[NcreifRow]) -> list[NcreifRow]:
    """``new`` replaces every stored row of the vintages it holds; rows of other vintages are kept.  Sorted."""
    new = list(new)
    replaced = {r.vintage for r in new}
    return sorted([r for r in kept if r.vintage not in replaced] + new, key=sort_key)


def series_csv_text(rows: Iterable[NcreifRow]) -> str:
    """The stored file's text: header, one line per row, floats at full precision (``repr``)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        d = r.model_dump(mode="json")
        d["property_subtype"] = d["property_subtype"] or ""
        w.writerow({k: repr(v) if isinstance(v, float) else v for k, v in d.items()})
    return buf.getvalue()


def write_series(path: str | os.PathLike[str], rows: list[NcreifRow]) -> bytes:
    """Validate (strings, duplicates, total = income + capital) and write atomically; returns the bytes written.

    The text goes to a temporary file beside ``path`` and is renamed over it, so a failed write leaves the old file.
    """
    NcreifStore(rows)
    p = Path(path)
    data = series_csv_text(rows).encode("utf-8")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return data


__all__ = [
    "COLUMNS",
    "EXPORT_REQUIRED",
    "OPTIONAL_MVI",
    "merge_vintages",
    "read_series",
    "rows_from_export",
    "series_csv_text",
    "short_error",
    "sort_key",
    "write_series",
]
