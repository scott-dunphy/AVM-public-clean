"""Document classification for the prepare step (2026-11-21, user: "Use haiku to classify all docs ... Only have haiku
read first two pages").

A small model reads the first two pages of an uploaded file (a PDF's first two pages of text; a workbook's first two
sheets, cut to ``avm.ingest.collateral.CLASSIFY_PAGE_CHARS`` each) and says which kind of document it is: an appraisal, an operating
statement, a rent roll, or something else.  It also gives the dates it can see: the document's as-of date and, for an
operating statement, each period column's end date and length.  The prepare step stores the answer by file sha256
(``doc_classifications`` in the app store), so a file is classified once.

Wire schema rules as in ``avm.ai.documents``: every key required, ``""`` for an absent value.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import Field

from avm.contracts import PROPERTY_SUBTYPES as SUBTYPES_BY_TYPE
from avm.contracts.base import Contract
from avm.ai.documents import _arr, _obj, _s
from avm.ai.errors import ProposalRejected

DOC_KINDS = ("appraisal", "final_transaction_memo", "operating_statement", "rent_roll", "other")
PROPERTY_TYPES = ("office", "multifamily", "self_storage", "seniors", "hotel", "industrial", "retail", "mall",
                  "data_center", "other")
"""``avm.contracts.enums.PropertyType`` values (v2, 2026-11-21: the property type is MetIQ's call, never code's)."""
PROPERTY_SUBTYPES = tuple(dict.fromkeys(s for subs in SUBTYPES_BY_TYPE.values() for s in subs))
"""The assumptions library's subtypes (v3, 2026-11-23, user's list: ``avm.contracts.PROPERTY_SUBTYPES``)."""
PERIOD_BASES = ("actual", "budget", "pro_forma", "variance", "unknown")
MAX_PERIODS = 72


class ClassifyPage(Contract):
    page_no: int
    text: str


class ClassificationRequest(Contract):
    """One file to classify: its name, its sheet names (workbooks) and the text of its first two pages."""

    file_name: str
    sheet_names: tuple[str, ...] = ()
    pages: tuple[ClassifyPage, ...]
    # context only, never sent
    file_sha256: str | None = None


CONTEXT_FIELDS = {"file_sha256"}


class ClassifiedPeriod(Contract):
    """A statement period column as printed, with the dates MetIQ read for it."""

    label: str
    end_date: date | None = None
    months: int | None = Field(default=None, ge=1, le=12)
    basis: str = "unknown"


class ClassificationProposal(Contract):
    doc_type: str
    reason: str = ""
    as_of_date: date | None = None
    as_of_quote: str = ""
    property_type: str = ""
    property_subtype: str = ""
    periods: tuple[ClassifiedPeriod, ...] = ()
    ai_run_id: str | None = None


def wire_payload(req: ClassificationRequest) -> dict[str, Any]:
    return req.model_dump(mode="json", exclude=CONTEXT_FIELDS)


def classification_response_schema() -> dict[str, Any]:
    return _obj({
        "doc_type": _s(DOC_KINDS),
        "reason": _s(),
        "as_of_date": _s(),
        "as_of_quote": _s(),
        "property_type": _s(("", *PROPERTY_TYPES)),
        "property_subtype": _s(("", *PROPERTY_SUBTYPES)),
        "periods": _arr(_obj({"label": _s(), "end_date": _s(), "months": {"type": "integer"},
                              "basis": _s(PERIOD_BASES)})),
    })


def _iso(v: Any, what: str) -> date | None:
    t = str(v or "").strip()
    if not t:
        return None
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise ProposalRejected(f"{what}: {v!r} is not an ISO date (YYYY-MM-DD)") from None


def validate_classification(data: dict[str, Any]) -> ClassificationProposal:
    """Validate a wire reply.  Raises ``ProposalRejected``."""
    if not isinstance(data, dict):
        raise ProposalRejected("classification reply is not an object")
    extra = sorted(set(data) - {"doc_type", "reason", "as_of_date", "as_of_quote", "property_type", "property_subtype",
                                "periods"})
    if extra:
        raise ProposalRejected(f"unexpected key(s) {extra}")
    kind = str(data.get("doc_type", "")).strip().casefold()
    if kind not in DOC_KINDS:
        raise ProposalRejected(f"doc_type {data.get('doc_type')!r} not one of {DOC_KINDS}")
    periods_in = data.get("periods") or []
    if not isinstance(periods_in, list) or len(periods_in) > MAX_PERIODS:
        raise ProposalRejected("periods must be a list of at most %d columns" % MAX_PERIODS)
    periods = []
    for i, p in enumerate(periods_in):
        if not isinstance(p, dict):
            raise ProposalRejected(f"periods[{i}] is not an object")
        label = str(p.get("label", "")).strip()
        if not label:
            continue
        months = p.get("months")
        months = int(months) if isinstance(months, (int, float)) and 1 <= int(months) <= 12 else None
        basis = str(p.get("basis") or "unknown").strip().casefold()
        if basis not in PERIOD_BASES:
            raise ProposalRejected(f"periods[{i}].basis {p.get('basis')!r} not one of {PERIOD_BASES}")
        periods.append(ClassifiedPeriod(label=label[:120], end_date=_iso(p.get("end_date"), f"periods[{i}].end_date"),
                                        months=months, basis=basis))
    ptype = str(data.get("property_type") or "").strip().casefold()
    if ptype and ptype not in PROPERTY_TYPES:
        raise ProposalRejected(f"property_type {data.get('property_type')!r} not one of {PROPERTY_TYPES}")
    sub = str(data.get("property_subtype") or "").strip()
    if sub and sub not in PROPERTY_SUBTYPES:
        raise ProposalRejected(f"property_subtype {sub!r} not one of {PROPERTY_SUBTYPES}")
    if sub and sub not in SUBTYPES_BY_TYPE.get(ptype, ()):  # a subtype of another type: no subtype
        sub = ""
    return ClassificationProposal(
        doc_type=kind, reason=str(data.get("reason", ""))[:300],
        as_of_date=_iso(data.get("as_of_date"), "as_of_date"), as_of_quote=str(data.get("as_of_quote", ""))[:300],
        property_type=ptype, property_subtype=sub,
        periods=tuple(periods) if kind == "operating_statement" else (),
    )


__all__ = [
    "DOC_KINDS",
    "PERIOD_BASES",
    "PROPERTY_SUBTYPES",
    "PROPERTY_TYPES",
    "ClassificationProposal",
    "ClassificationRequest",
    "ClassifiedPeriod",
    "ClassifyPage",
    "classification_response_schema",
    "validate_classification",
    "wire_payload",
]
