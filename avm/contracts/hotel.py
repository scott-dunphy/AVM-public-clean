"""Hotel inputs (2026-11-27, user decision "option 2"): the operating facts a hotel is valued on, each as printed with
its page and quote, by statement period.

A hotel has no rent roll.  Its keys, its room-night occupancy (or the sold room nights it comes from), its ADR and its
room revenue come from this section of the loan package (``LoanPackage.hotel``); the import writes it to
``batches/{batch}/hotel/{loan_id}.json`` and the valuation reads it there.  Nothing here is ever derived from a lease,
a suite or a square footage, and a figure that is not given stays missing (V-IN-60): it is never made up.

Every figure is optional in the contract so that an incomplete section is imported and named by the input rules
(V-IN-60 to V-IN-65), rather than refused as a file.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from avm.contracts.base import Contract

HOTEL_INPUTS_FORMAT = "avm.hotel_inputs.v1"


class HotelFigure(Contract):
    """One printed figure: its value, the page it is on and the words as printed."""

    value: float
    page: int | None = Field(default=None, ge=1)
    quote: str = Field(default="", max_length=300)


class HotelPeriod(Contract):
    """One operating period (the same ``period_start`` .. ``period_end`` as the operating statement column it describes).

    ``occupancy``: room-night occupancy as a decimal (78.1% = 0.781), as printed.  ``rooms_sold``: sold (occupied) room
    nights of the period; ``rooms_available``: available room nights (keys x days when not printed).  ``adr``: average
    daily rate in dollars, as printed, or left out when the document prints room revenue and sold room nights only.
    ``room_revenue``: rooms department revenue of the period, dollars.  Fees and the FF&E reserve are the period's
    dollar amounts as printed, each on its own (never added together)."""

    period_start: date
    period_end: date
    occupancy: HotelFigure | None = None
    rooms_sold: HotelFigure | None = None
    rooms_available: HotelFigure | None = None
    adr: HotelFigure | None = None
    room_revenue: HotelFigure | None = None
    management_fee: HotelFigure | None = None
    franchise_fee: HotelFigure | None = None
    incentive_fee: HotelFigure | None = None
    ffe_reserve: HotelFigure | None = None

    @model_validator(mode="after")
    def _dates(self) -> "HotelPeriod":
        if self.period_end < self.period_start:
            raise ValueError("hotel period: period_end before period_start")
        return self


class HotelInputs(Contract):
    """The hotel section.  ``keys``: the number of guest rooms (never a square footage; the building's square feet are
    ``property.nra_sf``, left out when unknown).  ``source_file`` and ``source_date``: the document the figures are
    from and its date."""

    format: Literal["avm.hotel_inputs.v1"] = HOTEL_INPUTS_FORMAT
    keys: HotelFigure | None = None
    source_file: str = Field(default="", max_length=200)
    source_date: date | None = None
    periods: tuple[HotelPeriod, ...] = ()
    file_sha256: str | None = None
    """Set by the import: the sha256 of the loan package the section came from."""

    @model_validator(mode="after")
    def _one_per_period(self) -> "HotelInputs":
        seen = [(p.period_start, p.period_end) for p in self.periods]
        if len(set(seen)) != len(seen):
            raise ValueError("hotel: a period is given twice")
        return self


__all__ = ["HOTEL_INPUTS_FORMAT", "HotelFigure", "HotelInputs", "HotelPeriod"]
