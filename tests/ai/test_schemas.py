"""E.3 response validation: one JSON object valid against the request's schema, no repair."""

from __future__ import annotations

import copy
import json

import pytest

from avm.ai.provider import ProposalRejected
from avm.ai.schemas import extraction_response_schema, validate_proposal
from tests.ai.fakes import EXTRACT_FIELDS, GOOD_EXTRACTION, wire_extraction


def _raw(d) -> str:
    return json.dumps(d)


def test_rejects_non_json_and_extra_keys(extraction_request):
    good = _raw(GOOD_EXTRACTION)
    assert validate_proposal(good, extraction_request).fields["cap_rate"].value == 0.0675
    for bad in (
        "",
        "{}",  # valid JSON, but the schema requires every top-level key
        "I read the appraisal as follows.",
        f"```json\n{good}\n```",
        f"Here you go: {good}",
        f"{good}\n{good}",
        "[1, 2]",
        '{"fields": [], "fields": []}',
        '{"fields": NaN}',
    ):
        with pytest.raises(ProposalRejected):
            validate_proposal(bad, extraction_request)
    with pytest.raises(ProposalRejected, match="unexpected keys"):
        validate_proposal(_raw({**GOOD_EXTRACTION, "valuation": {"cap_rate": 0.065}}), extraction_request)
    with pytest.raises(ProposalRejected, match="unexpected keys"):
        validate_proposal(_raw({**GOOD_EXTRACTION, "ai_run_id": "spoofed"}), extraction_request)
    nested = copy.deepcopy(GOOD_EXTRACTION)
    nested["fields"][2]["expression"] = "x * 12"
    with pytest.raises(ProposalRejected, match="schema violation"):
        validate_proposal(_raw(nested), extraction_request)
    missing = {k: v for k, v in GOOD_EXTRACTION.items() if k != "not_found"}
    with pytest.raises(ProposalRejected, match="missing keys"):
        validate_proposal(_raw(missing), extraction_request)


def test_wire_schemas_within_structured_output_limits(extraction_request):
    """Every object closed and fully required; no unions, no optional keys, no numeric/length constraints.

    Anthropic structured-outputs limits per request: 24 optional parameters, 16 union-typed parameters.
    """
    unions = optional = 0

    def walk(node):
        nonlocal unions, optional
        if isinstance(node, dict):
            if "anyOf" in node or "oneOf" in node or isinstance(node.get("type"), list):
                unions += 1
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                optional += len(set(node["properties"]) - set(node["required"]))
            for banned in ("minimum", "maximum", "minLength", "maxLength", "multipleOf", "pattern"):
                assert banned not in node
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    es = extraction_response_schema(extraction_request)
    walk(es)
    assert unions == 0 and optional == 0
    assert es["properties"]["fields"]["items"]["properties"]["page"]["enum"] == [1, 12, 13]


def test_extraction_rejects_page_not_supplied_long_quote_and_bad_values(extraction_request):
    def with_field(name, **changes):
        fields = copy.deepcopy(EXTRACT_FIELDS)
        fields[name] = {**fields.get(name, fields["cap_rate"]), **changes}
        return _raw(wire_extraction(fields))

    with pytest.raises(ProposalRejected, match="page 99"):
        validate_proposal(with_field("cap_rate", page=99), extraction_request)
    with pytest.raises(ProposalRejected, match="200"):
        validate_proposal(with_field("cap_rate", quote="x" * 201), extraction_request)
    with pytest.raises(ProposalRejected, match="not in schema"):
        validate_proposal(with_field("going_in_irr"), extraction_request)
    with pytest.raises(ProposalRejected, match="not a number"):
        validate_proposal(with_field("cap_rate", value="six and three quarters"), extraction_request)
    with pytest.raises(ProposalRejected, match="ISO date"):
        validate_proposal(with_field("effective_date", value="September 30, 2025"), extraction_request)
    with pytest.raises(ProposalRejected, match="both found and not_found"):
        validate_proposal(_raw(wire_extraction(not_found=["cap_rate"])), extraction_request)
