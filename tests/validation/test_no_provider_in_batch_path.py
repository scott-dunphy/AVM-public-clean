"""Decision 5a / E.1: the batch ingest path (standardize -> extract -> assemble) never touches a provider.

A provider that raises on any use is installed in place of ``avm.ai`` (and sockets are disabled); the
office loan still standardizes and assembles to the same ``EngineInput`` (same hash) as an ordinary run.
The valuations.csv-level version of this check is WP9's ``tests/cli/test_batch.py::test_batch_makes_no_provider_calls``.
"""

from __future__ import annotations

import ast
import socket
import sys
import types
from pathlib import Path

import pytest

from avm.ingest.appraisal import load_extract
from tests.ingest.helpers import assemble, golden_office_input, make_data_root

PKG = Path(__file__).resolve().parents[2] / "avm"


class RaisingProvider(types.ModuleType):
    def __getattr__(self, name):
        raise AssertionError(f"provider touched during batch ingest: {name}")


def _run(tmp_path):
    g = golden_office_input()
    root = make_data_root(tmp_path, "office_001")
    ld = load_extract(root / "properties" / "office_001" / "origination" / "appraisal_extract.json")
    inp, flags = assemble(root, "office_001", g.assumptions, g.ncreif)
    return ld, inp, flags


def test_batch_ingest_completes_with_raising_provider(tmp_path, monkeypatch):
    _, baseline, base_flags = _run(tmp_path / "a")
    for name in ("avm.ai", "avm.ai.provider", "avm.ai.backends"):
        monkeypatch.setitem(sys.modules, name, RaisingProvider(name))

    def no_socket(*a, **k):
        raise AssertionError("network used during batch ingest")

    monkeypatch.setattr(socket, "socket", no_socket)
    monkeypatch.setattr(socket, "create_connection", no_socket)
    ld, inp, flags = _run(tmp_path / "b")
    assert ld.usable
    assert inp.input_hash == baseline.input_hash == golden_office_input().input_hash
    assert flags == base_flags


@pytest.mark.parametrize("sub", ["ingest", "validation"])
def test_no_runtime_ai_import(sub):
    """``avm.ai`` appears in ingest/validation only under ``TYPE_CHECKING`` (proposal file format typing)."""
    for f in sorted((PKG / sub).rglob("*.py")):
        tree = ast.parse(f.read_text())
        guarded = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and "TYPE_CHECKING" in ast.unparse(node.test):
                guarded |= {id(n) for n in ast.walk(node)}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)) and id(node) not in guarded:
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                assert not any(n == "avm.ai" or n.startswith("avm.ai.") for n in names), f"{f}: runtime import of {names}"
