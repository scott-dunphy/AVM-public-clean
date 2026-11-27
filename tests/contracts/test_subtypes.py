"""Property subtypes are the assumptions library's (2026-11-23, user's list), inferred by MetIQ from the appraisal."""

from __future__ import annotations

import pytest

from avm.ai.classify import validate_classification
from avm.ai.errors import ProposalRejected
from avm.contracts import PROPERTY_SUBTYPES, PropertyType, library_subtype


def _reply(ptype: str, sub: str) -> dict:
    return {"doc_type": "appraisal", "reason": "", "as_of_date": "", "as_of_quote": "", "property_type": ptype,
            "property_subtype": sub, "periods": []}


def test_the_users_list():
    assert PROPERTY_SUBTYPES[PropertyType.INDUSTRIAL] == ("Flex", "Specialized", "Warehouse")
    assert PROPERTY_SUBTYPES[PropertyType.OFFICE] == ("General", "Life Science (Off)", "Medical Office")
    assert PROPERTY_SUBTYPES[PropertyType.RETAIL] == ("Street", "Strip")
    assert PROPERTY_SUBTYPES[PropertyType.MULTIFAMILY] == ("Apartment", "Manufactured Housing", "Student")
    assert PropertyType.MALL not in PROPERTY_SUBTYPES and PropertyType.DATA_CENTER not in PROPERTY_SUBTYPES


def test_library_subtype_translates_former_labels_and_refuses_the_rest():
    assert library_subtype("industrial", "Warehouse") == "Warehouse"
    assert library_subtype("office", "Office: Suburban") == "General"
    assert library_subtype("multifamily", "Residential: Student Housing") == "Student"
    assert library_subtype("multifamily", "Residential: Single Family Rental") is None
    assert library_subtype("retail", "-") is None and library_subtype("retail", "") is None
    with pytest.raises(ValueError, match="not a subtype of office"):
        library_subtype("office", "Warehouse")
    with pytest.raises(ValueError, match="not a subtype of mall"):
        library_subtype("mall", "Strip")


def test_classification_keeps_a_subtype_of_its_own_type_only():
    assert validate_classification(_reply("industrial", "Warehouse")).property_subtype == "Warehouse"
    assert validate_classification(_reply("office", "Warehouse")).property_subtype == ""
    with pytest.raises(ProposalRejected):
        validate_classification(_reply("office", "Office: Suburban"))


def test_document_json_and_package_take_library_subtypes():
    from avm.cli.document_json import DocumentRead
    from avm.ingest.package import LoanPackage

    base = {"format": "avm.document_read.v1", "kind": "rent_roll", "source": {"file_name": "rr.pdf", "sha256": "a" * 64},
            "property_type": "office", "read": {"rows": [], "stated": []}}
    with pytest.raises(ValueError, match="not a subtype of office"):
        DocumentRead.model_validate({**base, "property_subtype": "Flex"})
    schema = __import__("avm.cli.document_json", fromlist=["x"]).document_read_schema()
    assert schema["x-property-subtypes"]["industrial"] == ["Flex", "Specialized", "Warehouse"]
    with pytest.raises(ValueError, match="not a subtype of industrial"):
        LoanPackage.model_validate({"format": "avm.loan_package.v1", "loan_id": "L1", "as_of": "2026-09-30",
                                    "property": {"loan_id": "L1", "property_name": "P", "address": "1 Main",
                                                 "city": "C", "state": "TX", "zip": "75001",
                                                 "property_type": "industrial", "subtype": "General", "nra_sf": 1},
                                    "rent_roll": [], "operations": []})
