"""Test-corpus generator ("messy corpus") for the AVM pipeline.

A spec (``tests/messy/specs/<name>/spec.yaml``) describes one property's clean
TRUTH.  ``generate`` turns it into realistic, messy input documents in the
batch layout, plus ``manifest.json`` listing every injected defect and a
separate ``truth/`` folder the pipeline must never read.  ``score`` compares
pipeline outputs against the manifest and truth.

Everything is seeded and deterministic.  Only fake names are allowed
(``Test Tenant 017``, ``Sample Office A``).  See ``docs/CORPUS.md``.
"""

from __future__ import annotations

GENERATOR_VERSION = "0.1.0"

__all__ = ["GENERATOR_VERSION"]
