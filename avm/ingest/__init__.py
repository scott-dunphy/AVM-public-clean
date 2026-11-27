"""Ingest (WP5): files -> canonical tables with provenance -> ``EngineInput``.

``standardize(file, doc_type)`` (canonical-layout files only; every other file goes to MetIQ through prepare) and
``build_engine_input(loan_row, tables, property_yaml, extract, assumptions, series, overrides, cfg)``
are the package contracts (plan G, WP5).  No AI provider is ever called here.
"""

from avm.ingest.assemble import AssemblyError, build_engine_input
from avm.ingest.standardizer import NeedsMapping, StandardizedTable, write_standardized
from avm.ingest.standardizer import standardize as standardize  # noqa: PLC0414

__all__ = [
    "AssemblyError",
    "NeedsMapping",
    "StandardizedTable",
    "build_engine_input",
    "standardize",
    "write_standardized",
]
