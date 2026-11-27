"""Layer rules (A.2), enforced by AST scan of the package source.

Rules for packages that do not exist yet pass vacuously and start biting as
soon as their files land.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

PKG = Path(__file__).resolve().parent.parent / "avm"
STDLIB = set(sys.stdlib_module_names)

ENGINE_BANNED_STDLIB = {
    "os", "random", "secrets", "socket", "subprocess", "pathlib", "io", "shutil", "tempfile",
    "urllib", "http", "glob", "fileinput", "sqlite3", "ssl", "asyncio", "threading", "multiprocessing",
}  # fmt: skip
ENGINE_BANNED_ATTRS = {"now", "today", "utcnow", "environ", "getenv"}


def _py_files(sub: str) -> list[Path]:
    root = PKG / sub
    return sorted(root.rglob("*.py")) if root.exists() else []


def _module_name(path: Path) -> str:
    rel = path.relative_to(PKG.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path) -> list[str]:
    """Absolute module names imported by a file (relative imports resolved)."""
    tree = ast.parse(path.read_text(), filename=str(path))
    mod = _module_name(path)
    pkg_parts = mod.split(".") if path.name == "__init__.py" else mod.split(".")[:-1]
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg_parts[: len(pkg_parts) - node.level + 1]
                name = ".".join(base + ([node.module] if node.module else []))
            else:
                name = node.module or ""
            out.append(name)
    return out


def _top(name: str) -> str:
    return name.split(".")[0]


def _is_within(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") for p in prefixes)


def test_engine_imports_only_contracts_and_stdlib():
    files = _py_files("engine")
    assert files, "avm/engine must exist (WP0 owns grid.py and growth.py)"
    for f in files:
        for name in _imports(f):
            if _top(name) == "avm":
                assert _is_within(name, ("avm.contracts", "avm.engine")), f"{f}: imports {name}"
            else:
                assert _top(name) in STDLIB, f"{f}: imports non-stdlib {name}"
                assert _top(name) not in ENGINE_BANNED_STDLIB, f"{f}: imports I/O or randomness module {name}"


def test_engine_has_no_io_clock_or_env_calls():
    for f in _py_files("engine"):
        tree = ast.parse(f.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"open", "input", "exec", "eval"}, f"{f}: calls {node.func.id}()"
            if isinstance(node, ast.Attribute):
                assert node.attr not in ENGINE_BANNED_ATTRS, f"{f}: uses .{node.attr}"


def test_contracts_import_only_pydantic_and_stdlib():
    files = _py_files("contracts")
    assert files
    for f in files:
        for name in _imports(f):
            if _top(name) == "avm":
                assert _is_within(name, ("avm.contracts",)), f"{f}: imports {name}"
            else:
                assert _top(name) in STDLIB | {"pydantic", "pydantic_core", "typing_extensions"}, f"{f}: imports {name}"


def test_reporting_does_not_import_engine():
    for f in _py_files("reporting"):
        for name in _imports(f):
            assert not _is_within(name, ("avm.engine",)), f"{f}: imports {name}"


@pytest.mark.parametrize(
    ("layer", "forbidden"),
    [
        ("reference", ("avm.engine", "avm.ai", "avm.reporting", "avm.cli")),
        ("ingest", ("avm.engine", "avm.reporting", "avm.cli")),
        ("validation", ("avm.engine", "avm.reporting", "avm.cli")),
        ("ai", ("avm.engine", "avm.reporting", "avm.cli", "avm.ingest")),
        # I1: the recovery calibration is pure (contracts + stdlib); ingest runs it, the engine never imports it
        ("calibration", ("avm.engine", "avm.ingest", "avm.reference", "avm.validation", "avm.ai", "avm.reporting", "avm.cli")),
    ],
)
def test_layer_rules(layer, forbidden):
    """A.2 table: these layers see the engine only through ``avm.contracts``."""
    for f in _py_files(layer):
        for name in _imports(f):
            assert not _is_within(name, forbidden), f"{f}: imports {name}"


def test_ai_imported_by_ingest_only_via_provider():
    for f in _py_files("ingest"):
        for name in _imports(f):
            if _is_within(name, ("avm.ai",)):
                assert _is_within(name, ("avm.ai.provider",)), f"{f}: imports {name}"


def test_pandas_only_in_ingest():
    for sub in ("contracts", "engine", "reference", "validation", "ai", "reporting", "cli", "parity"):
        for f in _py_files(sub):
            assert "pandas" not in {_top(n) for n in _imports(f)}, f"{f}: pandas outside ingest"
