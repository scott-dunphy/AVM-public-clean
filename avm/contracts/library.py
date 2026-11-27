"""Reference-data records: assumption library (C.8), field catalog and geography (C.8a),
NCREIF series rows (C.7).

These are the row/entry formats WP4 reads and WP5/WP7 display.  The *resolved*
values reach the engine as ``Sourced[float]`` on ``Assumptions`` (inputs.py);
``ResolvedAssumption`` keeps low/base/high and positioning for the workbook.
"""

from __future__ import annotations

from datetime import date

from typing import Literal

from pydantic import Field, model_validator
from avm.contracts.checks import Digits5, Quarter, StateCode

from avm.contracts.base import Contract, FileRow, additive_field
from avm.contracts.enums import ANNUAL_TO_MONTHLY_UNIT, AssumptionUnit, CbsaVintage, Direction, GeoLevel, PropertyType


class AssumptionRow(FileRow):
    """One row of ``reference/assumptions/assumptions.csv`` (C.8).

    Blank cells read as ``None``.  ``property_type`` blank = house default
    for all types; ``cbsa_code`` blank = not market specific; ``quality`` set =
    row specific to that quality score (overrides positioning).
    """

    property_type: PropertyType | None = None
    subtype: str | None = None
    cbsa_code: Digits5 | None = None
    state: StateCode | None = None
    unit_type: str | None = None
    quality: int | None = Field(default=None, ge=1, le=5)
    field: str
    year_index: int | None = Field(default=None, ge=1)
    low: float | None = None
    base: float
    high: float | None = None
    unit: AssumptionUnit
    source: str
    as_of: date
    source_quality: int = Field(ge=1, le=5)
    notes: str | None = None


class FieldCatalogEntry(Contract):
    """One field of ``reference/assumptions/field_catalog.yaml`` (C.8a)."""

    unit: AssumptionUnit
    direction: Direction = Direction.NONE
    applies_to: tuple[str, ...] = ("all",)
    per_unit_type: bool = False
    schedule: bool = False
    required: bool = False
    bounds: tuple[float, float] | None = None
    """Hard sanity range in ``unit`` (and the outer envelope over every unit a row may carry)."""
    bounds_by_unit: dict[AssumptionUnit, tuple[float, float]] = additive_field(default_factory=dict)
    """Hard sanity range per row unit, for a field whose rows carry different units (``market_rent``:
    ``usd_psf_year`` for leased kernels, ``usd_unit_month`` for unit kernels, ``usd_kw_month``). Wins over
    ``bounds`` for a value in that unit."""

    @model_validator(mode="after")
    def _bounds_ordered(self) -> "FieldCatalogEntry":
        for b in (self.bounds, *self.bounds_by_unit.values()):
            if b is not None and b[0] > b[1]:
                raise ValueError("bounds must be [lo, hi] with lo <= hi")
        return self

    def bounds_for(self, unit: str | None) -> tuple[float, float] | None:
        """Hard bounds for a value expressed in ``unit`` (an ``assumptions.csv`` unit): the per-unit range, else ``bounds``."""
        if unit is not None and unit in self.bounds_by_unit:
            return self.bounds_by_unit[AssumptionUnit(unit)]
        return self.bounds


def to_catalog_unit(value: float, unit: str | None) -> tuple[float, str | None]:
    """A resolved value in the unit its catalog bounds are expressed in.

    Monthly market rents are annualised on resolution (``usd_unit_month`` x12 ->
    ``usd_unit_year``, ``usd_kw_month`` -> ``usd_kw_year``); their bounds stay
    monthly, so the value is divided back by 12.  Every other unit is returned
    unchanged.
    """
    if unit in ANNUAL_TO_MONTHLY_UNIT:
        return value / 12.0, ANNUAL_TO_MONTHLY_UNIT[unit]
    return value, unit


class FieldCatalog(Contract):
    """Whole ``field_catalog.yaml``: field entries plus ``opex_recoverable_defaults``.

    ``opex_recoverable_defaults`` maps ``line_code -> {property_type: bool}``.
    Load with ``FieldCatalog.from_yaml_dict(data)``.
    """

    fields: dict[str, FieldCatalogEntry]
    opex_recoverable_defaults: dict[str, dict[str, bool]] = Field(default_factory=dict)

    @classmethod
    def from_yaml_dict(cls, data: dict) -> "FieldCatalog":
        """Split the flat YAML mapping into field entries and the defaults block."""
        data = dict(data)
        defaults = data.pop("opex_recoverable_defaults", {}) or {}
        return cls(fields=data, opex_recoverable_defaults=defaults)


class ResolvedAssumption(Contract):
    """A resolved library value with its range and positioning (Assumptions tab, F).

    ``positioned`` is the value used: low/base/high positioned by
    ``quality_score`` and ``direction`` (B.14), or ``base`` when a
    quality-specific row or an override applies.
    """

    field: str
    unit_type: str | None = None
    year_index: int | None = None
    low: float | None = None
    base: float
    high: float | None = None
    quality_score: float = Field(ge=1.0, le=5.0)
    direction: Direction = Direction.NONE
    positioned: float
    resolution_level: str
    source: str
    as_of: date
    source_quality: int = Field(ge=1, le=5)
    locator: str | None = None
    overridden: bool = False


class NcreifRow(FileRow):
    """One row of ``reference/ncreif/ncreif_series.csv`` (C.7). Exact NPI strings."""

    vintage: Quarter
    yyyyq: int
    property_type: str
    property_subtype: str | None = None
    geo_level: GeoLevel
    geo_code: str
    cbsa_vintage: CbsaVintage
    income_return: float
    capital_return: float
    price_change: float
    total_return: float
    cap_rate: float
    prop_count: int = Field(ge=0)
    mvi: float | None = Field(default=None, exclude_if=lambda v: v is None)
    """NCREIF MVI quarterly appreciation (optional column; blank when the export has no MVI sums)."""


class ZipCbsaRow(FileRow):
    """``reference/geo/zip_cbsa.csv`` (C.8a)."""

    zip: Digits5
    cbsa_code: Digits5
    land_share: float
    state: str
    census_vintage: int


class CbsaRow(FileRow):
    """``reference/geo/cbsa.csv`` (C.8a)."""

    cbsa_code: Digits5
    title: str
    type: Literal["metro", "micro"]
    principal_state: str
    census_vintage: int


class CbsaNcreifRow(FileRow):
    """``reference/geo/cbsa_ncreif.csv`` (C.8a)."""

    cbsa_code: Digits5
    cbsa_vintage: CbsaVintage
    ncreif_cbsa_or_div: str
    ncreif_division: Literal["EN", "ME", "NE", "SE", "SW", "WM", "WN", "WP"]
    ncreif_region: Literal["E", "M", "S", "W"]
    state: str
    metro_division_code: Digits5 | None = additive_field(default=None)
    """Census metro division of this row when a CBSA has several (additive, I1)."""
    is_default: bool = additive_field(default=False)
    """Row used for the CBSA when the property's metro division is unknown."""


NCREIF_PROPERTY_TYPES: tuple[str, ...] = (
    "Residential",
    "Industrial",
    "Office",
    "Retail",
    "Hotel",
    "Self Storage",
    "Seniors Housing",
    "Other",
)
"""Exact transitioned-NPI property type strings (C.7). No Classic codes."""


__all__ = [
    "AssumptionRow",
    "CbsaNcreifRow",
    "CbsaRow",
    "FieldCatalog",
    "FieldCatalogEntry",
    "NCREIF_PROPERTY_TYPES",
    "NcreifRow",
    "ResolvedAssumption",
    "ZipCbsaRow",
    "to_catalog_unit",
]
