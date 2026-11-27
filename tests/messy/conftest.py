"""Fixtures for the messy-corpus generator tests.  Every corpus is written under pytest's tmp dirs."""

from __future__ import annotations

from pathlib import Path

import pytest

from avm.testkit.generate import generate

SPECS = Path(__file__).resolve().parent / "specs"
MAIN_SPECS = ("office_a", "multifamily_a", "retail_nnn_a")
ALL_SPECS = MAIN_SPECS + ("storage_a",)
LEVELS = ("clean", "light", "heavy")


@pytest.fixture(scope="session")
def corpus_factory(tmp_path_factory):
    """``make(spec, level, seed=5, **kw)`` -> corpus folder; cached per argument set."""
    cache: dict[tuple, Path] = {}
    root = tmp_path_factory.mktemp("corpora")

    def make(spec: str, level: str, seed: int = 5, **kw) -> Path:
        key = (spec, level, seed, tuple(sorted((k, repr(v)) for k, v in kw.items())))
        if key not in cache:
            out = root / f"run{len(cache)}"
            cache[key] = generate(SPECS / spec, out, level, seed, **kw)
        return cache[key]

    return make
