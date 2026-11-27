"""Readers for CLEAN corpus files (canonical CSVs and the house OSAR/appraisal layouts).

Used to prove the clean level parses back to truth exactly.  Canonical files
go through the contract row models; nothing here reads ``truth/``.
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import yaml

from avm.contracts import LoanRow, Manifest, OperationsRow, PropertyYaml, RentRollRow
from avm.reporting.portfolio_csv import unguard_text

from avm.testkit.files import DIGITS, number_after, read_grid


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        # cells written with a formula guard are read back unguarded (see portfolio_csv.guard_text)
        return [{k: unguard_text(v) if isinstance(v, str) else v for k, v in row.items()} for row in csv.DictReader(f)]


def read_rent_roll_csv(path: Path) -> list[RentRollRow]:
    return [RentRollRow.model_validate(r) for r in _rows(path)]


def read_operations_csv(path: Path) -> list[OperationsRow]:
    return [OperationsRow.model_validate(r) for r in _rows(path)]


def read_loans_csv(path: Path) -> list[LoanRow]:
    return [LoanRow.model_validate(r) for r in _rows(path)]


def read_property_yaml(path: Path) -> PropertyYaml:
    return PropertyYaml.model_validate(yaml.safe_load(path.read_text()))


def read_batch_manifest(path: Path) -> Manifest:
    return Manifest.model_validate(yaml.safe_load(path.read_text()))


def read_osar_house(path: Path) -> dict[str, Any]:
    """House-layout OSAR (xlsx or PDF): ``{meta: {label: value}, lines: {label: (actual, normalized)}}``."""
    g = read_grid(path)
    meta: dict[str, Any] = {}
    lines: dict[str, tuple[float, float]] = {}
    if g.format == "xlsx":
        rows = g.sheets.get("OSAR") or g.first
        in_table = False
        for r in rows:
            vals = [v for v in r if v is not None]
            if not vals:
                continue
            if vals[0] == "Line Item":
                in_table = True
                continue
            if in_table and len(vals) == 3:
                lines[str(vals[0])] = (float(vals[1]), float(vals[2]))
            elif len(vals) == 2:
                meta[str(vals[0])] = vals[1]
    else:
        for line in g.all_text().splitlines():
            parts = line.strip().rsplit(" ", 2)
            if len(parts) == 3 and parts[0] and _is_plain_number(parts[1]) and _is_plain_number(parts[2]):
                lines[parts[0]] = (float(parts[1]), float(parts[2]))
    return {"meta": meta, "lines": lines}


_DIGITS_DOT = DIGITS + "."
_DIGITS_COMMA = DIGITS + ","


def _is_plain_number(text: str) -> bool:
    """An optional ``-`` then ASCII digits and dots (``-1234.5``), as the OSAR PDF prints a figure."""
    body = text[1:] if text.startswith("-") else text
    return bool(body) and all(c in _DIGITS_DOT for c in body)


# key -> (label printed before the figure, characters of the figure, text right after it)
APPRAISAL_LABELS = {
    "value_as_is": ("As-Is Market Value: $", _DIGITS_COMMA, ""),
    "cap_rate": ("Overall Capitalization Rate: ", _DIGITS_DOT, "%"),
    "discount_rate": ("Discount Rate: ", _DIGITS_DOT, "%"),
    "occupancy": ("Occupancy: ", _DIGITS_DOT, "%"),
}
NOI_LABEL = "Net Operating Income ("


def _noi_figure(page: str) -> str | None:
    """The figure in ``Net Operating Income (<basis>): $1,234,567``; the basis is one word (``in_place``)."""
    at = page.find(NOI_LABEL)
    while at >= 0:
        j = at + len(NOI_LABEL)
        k = j
        while k < len(page) and (page[k].isalnum() or page[k] == "_"):
            k += 1
        if k > j and page.startswith("): $", k):
            i = m = k + len("): $")
            while m < len(page) and page[m] in _DIGITS_COMMA:
                m += 1
            if m > i:
                return page[i:m]
        at = page.find(NOI_LABEL, at + 1)
    return None


def read_appraisal_page1(path: Path) -> dict[str, float]:
    """Headline figures from page 1 of the generated appraisal PDF (rates as fractions)."""
    g = read_grid(path)
    page = g.pages[0]
    figures = {key: number_after(page, label, chars, end) for key, (label, chars, end) in APPRAISAL_LABELS.items()}
    figures["noi"] = _noi_figure(page)
    out = {}
    for key in ("value_as_is", "cap_rate", "discount_rate", "noi", "occupancy"):
        figure = figures[key]
        if figure is not None:
            v = float(figure.replace(",", ""))
            out[key] = v / 100 if key in ("cap_rate", "discount_rate", "occupancy") else v
    return out


__all__ = [
    "read_appraisal_page1", "read_batch_manifest", "read_loans_csv", "read_operations_csv", "read_osar_house",
    "read_property_yaml", "read_rent_roll_csv",
]  # fmt: skip
