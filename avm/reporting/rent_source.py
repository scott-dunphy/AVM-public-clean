"""Where a unit type's market rent came from, in words for the UI (2026-11-27, user: make clear which loans ran off
library rent and which off the final transaction memo (FTM) or the appraisal).

Read from the provenance the engine already records, never from a printed label: an indexed or grown figure whose
``derived_from`` names the memo (``final_transaction_memo.market_rent``) is an FTM rent; any other appraisal figure is
an appraisal rent.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from avm.contracts.enums import MarketRentSource

MEMO_DERIVED = "final_transaction_memo"
"""The ``derived_from`` name a memo-based figure carries (``with_indexed_market_rents`` in avm/cli/batch.py)."""

_PLAIN = {
    MarketRentSource.LIBRARY.value: "Library",
    MarketRentSource.OVERRIDE.value: "Override",
    MarketRentSource.APPRAISAL.value: "Appraisal",
    MarketRentSource.APPRAISAL_GROWN.value: "Appraisal",
    MarketRentSource.APPRAISAL_INDEXED.value: "Appraisal",
    MarketRentSource.RENT_ROLL_MARKET.value: "Rent roll",
    MarketRentSource.IN_PLACE.value: "In-place rent",
}
_APPRAISAL_LEVELS = frozenset({MarketRentSource.APPRAISAL.value, MarketRentSource.APPRAISAL_GROWN.value,
                               MarketRentSource.APPRAISAL_INDEXED.value})


def is_memo_derived(derived_from: Iterable[Any] | None) -> bool:
    """Whether a provenance's ``derived_from`` names the final transaction memo as the rent's source."""
    return any(str(x).startswith(MEMO_DERIVED) for x in (derived_from or ()))


def rent_source_label(resolution_level: str | None, derived_from: Iterable[Any] | None = None) -> str:
    """The UI word for one market rent: Library, Appraisal, FTM, Override, Rent roll or In-place rent."""
    lvl = resolution_level or ""
    if lvl in _APPRAISAL_LEVELS:
        return "FTM" if is_memo_derived(derived_from) else "Appraisal"
    return _PLAIN.get(lvl, lvl or "Unknown")


def summarise(labels: Iterable[str]) -> str | None:
    """One word when every unit type used the same source; ``Mixed: a, b`` otherwise; None when there are none."""
    seen = list(dict.fromkeys(labels))
    if not seen:
        return None
    return seen[0] if len(seen) == 1 else "Mixed: " + ", ".join(seen)


def market_rent_source_summary(unit_types: Mapping[str, Any], unit_mix: Iterable[Any] | None = None) -> str | None:
    """The run's market rent source for a loan: from each unit type's market rent provenance, else (a unit-kernel loan
    with no unit-type rent) from the unit mix's ``market_source``."""
    labels = []
    for uta in unit_types.values():
        mr = getattr(uta, "market_rent", None)
        if mr is not None:
            labels.append(rent_source_label(mr.prov.resolution_level, mr.prov.derived_from))
    if not labels:
        for u in unit_mix or ():
            src = getattr(u, "market_source", None)
            if src is not None:
                labels.append(rent_source_label(getattr(src, "value", src), None))
    return summarise(labels)


__all__ = ["MEMO_DERIVED", "is_memo_derived", "market_rent_source_summary", "rent_source_label", "summarise"]
