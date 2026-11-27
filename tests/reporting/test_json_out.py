"""WP7a acceptance: bridge JSON (C.10)."""

from __future__ import annotations

import json
from datetime import datetime


import pytest
from pydantic import ValidationError

from avm.contracts import EngineResult
from avm.reporting import json_out

C10_KEYS = ["meta", "inputs", "schedule", "rollover", "dcf", "in_place", "indexing", "reconciliation", "bridge",
            "sensitivities", "flags"]


def test_json_schema_and_roundtrip(tmp_path, variant_results):
    for name, r in variant_results.items():
        p = json_out.write(r, tmp_path / f"{name}.json")
        doc = json.loads(p.read_text())
        assert list(doc) == C10_KEYS == list(json_out.TOP_LEVEL_KEYS)
        assert set(doc["meta"]) == {"loan_id", "as_of", "engine_version", "input_hash", "config_hash", "run_at", "status"}
        assert doc["meta"]["input_hash"] == r.inputs.input_hash
        if doc["schedule"] is not None:
            k = len(doc["schedule"]["periods"])
            assert all(len(v) == k for v in doc["schedule"]["lines"].values())
        redacted = json_out.needs_redaction(r)
        assert redacted == (not r.inputs.settings.index.embed_series and r.inputs.ncreif is not None)
        assert json_out.is_redacted(doc) == redacted == json_out.is_redacted(json_out.read_document(p))
        if redacted:
            # H.1: the full input is not in the file, so it carries no input hash of its own and is not an EngineResult
            assert "input_hash" not in doc["inputs"]
            with pytest.raises(json_out.RedactedDocumentError):
                json_out.read(p)
            with pytest.raises(ValidationError):
                EngineResult.model_validate(doc)
            p = json_out.write(r, tmp_path / f"{name}_full.json", redact=False)
            doc = json.loads(p.read_text())
        assert doc["meta"]["input_hash"] == doc["inputs"]["input_hash"]
        back = json_out.read(p)
        assert back == r
        assert EngineResult.model_validate(doc) == r


def test_json_deterministic_apart_from_run_at(tmp_path, sample_result):
    a = json_out.write(sample_result, tmp_path / "a.json").read_bytes()
    b = json_out.write(sample_result, tmp_path / "b.json").read_bytes()
    assert a == b and a.endswith(b"\n")
    c = json_out.write(sample_result, tmp_path / "c.json", run_at=datetime(2026, 10, 5, 8, 0)).read_text()
    da, dc = json.loads(a), json.loads(c)
    assert dc["meta"].pop("run_at") == "2026-10-05T08:00:00"
    da["meta"].pop("run_at")
    assert da == dc


# ---------------------------------------------------------------- H.1 NCREIF series redaction


def _marked_dict(embed: bool):
    """Sample result whose raw series (input series, its fallbacks, indexing per-quarter arrays) are distinctive floats."""
    from tests.reporting.conftest import sample_dict

    d = sample_dict()
    d["inputs"]["settings"]["index"]["embed_series"] = embed
    marks: list[float] = []

    def mark(n: int) -> list[float]:
        vals = [0.0071234567 + 1e-9 * (len(marks) + i) for i in range(n)]
        marks.extend(vals)
        return vals

    series = [d["inputs"]["ncreif"], *d["inputs"]["ncreif"]["fallbacks"]]
    for s in series:
        for k in json_out.SERIES_FIELDS:
            s[k] = mark(len(s["quarters"]))
    ix = d["indexing"]
    for k in json_out.INDEXING_SERIES_FIELDS:
        ix[k] = mark(len(ix["quarters"]))
    return d, marks


def _floats(obj) -> set[float]:
    if isinstance(obj, float):
        return {obj}
    if isinstance(obj, dict):
        return set().union(*map(_floats, obj.values())) if obj else set()
    if isinstance(obj, list):
        return set().union(*map(_floats, obj)) if obj else set()
    return set()


@pytest.fixture(scope="module")
def marked():
    from tests.reporting.conftest import restamp

    out = {}
    for embed in (False, True):
        d, marks = _marked_dict(embed)
        out[embed] = (restamp(d), marks)
    return out


def test_json_no_series_values_when_not_embedded(tmp_path, marked):
    r, marks = marked[False]
    text = json_out.write(r, tmp_path / "x.json").read_text()
    doc = json.loads(text)
    assert not _floats(doc) & set(marks)
    for v in marks:
        assert repr(v) not in text and repr(v)[:9] not in text
    nc, ix = doc["inputs"]["ncreif"], doc["indexing"]
    for s in (nc, *nc["fallbacks"]):
        assert not set(json_out.SERIES_FIELDS) & set(s) and s[json_out.REDACTED_MARK] is True
        assert s["quarters"] and s["prop_count"] and s["cut"]["description"]  # harmless metadata kept
    assert not set(json_out.INDEXING_SERIES_FIELDS) & set(ix)
    # products kept, exactly
    for k in ("A", "I", "value_market", "value", "w0", "w1"):
        assert ix[k] == getattr(r.indexing, k)
    assert doc["meta"]["input_hash"] == r.inputs.input_hash and doc["reconciliation"] is not None


def test_json_series_present_when_embedded(tmp_path, marked):
    r, marks = marked[True]
    p = json_out.write(r, tmp_path / "x.json")
    doc = json.loads(p.read_text())
    assert set(marks) <= _floats(doc)
    assert not json_out.is_redacted(doc) and json_out.read(p) == r


def test_json_redaction_can_be_forced_off(tmp_path, marked):
    r, marks = marked[False]
    doc = json.loads(json_out.dumps(r, redact=False))
    assert set(marks) <= _floats(doc) and json_out.read(json_out.write(r, tmp_path / "f.json", redact=False)) == r


def test_workbook_no_series_values_when_not_embedded(tmp_path, marked):
    import re

    import openpyxl

    from avm.reporting import workbook

    def numbers(path) -> set[float]:
        found: set[float] = set()
        for data_only in (False, True):
            wb = openpyxl.load_workbook(path, data_only=data_only)
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for c in row:
                        v = c.value
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            found.add(float(v))
                        elif isinstance(v, str):
                            found |= {float(x) for x in re.findall(r"\d*\.\d+(?:[eE][-+]?\d+)?", v)}
        return found

    off, marks = marked[False]
    on, marks_on = marked[True]
    assert not numbers(workbook.write(off, tmp_path / "off.xlsx")) & set(marks)
    # embedded: the series used by indexing is printed (input series price_change/cap_rate and a_q/income/noi growth)
    shown = numbers(workbook.write(on, tmp_path / "on.xlsx"))
    assert set(on.indexing.a_q) <= shown and set(on.inputs.ncreif.cap_rate) <= shown
