"""Canonical file schemas (C.2): column names, required columns and field types of the rent roll and operations
files the prepare step writes.  (2026-11-21: the header-alias table that mapped other layouts in code is gone; every
other file goes to MetIQ.)
"""

from __future__ import annotations

from avm.contracts import DocType

# ---------------------------------------------------------------- canonical schemas (C.2)

RENT_ROLL_COLUMNS: tuple[str, ...] = (
    "suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_start", "lease_exp", "unit_type",
    "unit_count", "occupied_units", "market_rent", "capacity_kw", "recovery_type", "escalation_pct",
    "free_rent_months", "renewal_prob", "base_year", "pro_rata_share", "expense_stop_psf", "recoveries_annual",
)  # fmt: skip
RENT_ROLL_REQUIRED: tuple[str, ...] = ("suite_id", "tenant_name", "area_sf", "rent_psf", "rent_basis", "lease_exp")

OPERATIONS_COLUMNS: tuple[str, ...] = (
    "period_start", "period_end", "period_type", "line_code", "line_label", "section", "amount", "recoverable",
    "occupancy_pct",
)  # fmt: skip
OPERATIONS_REQUIRED: tuple[str, ...] = (
    "period_start", "period_end", "period_type", "line_code", "line_label", "section", "amount",
)

CANONICAL_COLUMNS: dict[DocType, tuple[str, ...]] = {
    DocType.RENT_ROLL: RENT_ROLL_COLUMNS,
    DocType.OPERATIONS: OPERATIONS_COLUMNS,
    DocType.OSAR: OPERATIONS_COLUMNS,
}
REQUIRED_COLUMNS: dict[DocType, tuple[str, ...]] = {
    DocType.RENT_ROLL: RENT_ROLL_REQUIRED,
    DocType.OPERATIONS: OPERATIONS_REQUIRED,
    DocType.OSAR: OPERATIONS_REQUIRED,
}

# Field types drive the transform applied to each cell.
NUMBER_FIELDS = {
    "area_sf", "rent_psf", "unit_count", "occupied_units", "market_rent", "capacity_kw", "escalation_pct",
    "free_rent_months", "renewal_prob", "amount", "occupancy_pct", "base_year", "pro_rata_share", "expense_stop_psf",
    "recoveries_annual",
}  # fmt: skip
DATE_FIELDS = {"lease_start", "lease_exp", "period_start", "period_end"}


_ALNUM = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")


def normalize_header(h: str | None) -> str:
    """Lower case; runs of characters other than ASCII letters and digits become one space; trimmed."""
    if h is None:
        return ""
    return " ".join("".join(c if c in _ALNUM else " " for c in str(h).lower()).split())


__all__ = ["CANONICAL_COLUMNS", "DATE_FIELDS", "NUMBER_FIELDS", "OPERATIONS_COLUMNS", "REQUIRED_COLUMNS",
           "RENT_ROLL_COLUMNS", "normalize_header"]
