"""Messiness rules (data): which defects each level applies per document type."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from avm.testkit.defects import KINDS
from avm.testkit.spec import DOC_TYPES

DEFAULT_RULES = Path(__file__).with_name("rules") / "levels.yaml"
FORMATS = {"rent_roll": ("csv", "xlsx"), "operations": ("csv", "xlsx"), "osar": ("xlsx", "pdf"), "appraisal": ("pdf",)}


class RulesError(ValueError):
    def __init__(self, source: str, problems: list[str]):
        self.problems = problems
        super().__init__(f"rules {source} has {len(problems)} problem(s):\n" + "\n".join(f"  - {p}" for p in problems))


@dataclass(frozen=True)
class RuleEntry:
    kind: str
    params: dict[str, Any] = field(default_factory=dict)
    probability: float = 1.0


@dataclass(frozen=True)
class DocPlan:
    format: str
    defects: tuple[RuleEntry, ...]


@dataclass(frozen=True)
class Rules:
    levels: dict[str, dict[str, DocPlan]]
    vocab: dict[str, Any]
    source: str

    def plan(self, level: str, doc_type: str) -> DocPlan:
        if level not in self.levels:
            raise RulesError(self.source, [f"unknown level '{level}'; known: {', '.join(self.levels)}"])
        return self.levels[level][doc_type]


def load_rules(path: str | Path | None = None, extra: str | Path | None = None) -> Rules:
    """Load the default rules, or ``path``; ``extra`` adds/overrides levels and vocab entries."""
    p = Path(path) if path else DEFAULT_RULES
    data = yaml.safe_load(p.read_text())
    if extra:
        more = yaml.safe_load(Path(extra).read_text()) or {}
        data.setdefault("levels", {}).update(more.get("levels", {}))
        data.setdefault("vocab", {}).update(more.get("vocab", {}))
    return parse_rules(data, p.name)


def parse_rules(data: Any, source: str = "<memory>") -> Rules:
    problems: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("levels"), dict):
        raise RulesError(source, ["top level must have a 'levels' mapping"])
    levels: dict[str, dict[str, DocPlan]] = {}
    for lvl, docs in data["levels"].items():
        if not isinstance(docs, dict):
            problems.append(f"levels.{lvl}: must map document types to plans")
            continue
        levels[lvl] = {}
        for doc in DOC_TYPES:
            plan = docs.get(doc)
            where = f"levels.{lvl}.{doc}"
            if plan is None:
                problems.append(f"{where}: missing (every level must cover {', '.join(DOC_TYPES)})")
                continue
            fmt = plan.get("format")
            if fmt not in FORMATS[doc]:
                problems.append(f"{where}.format: '{fmt}' not allowed; use one of {', '.join(FORMATS[doc])}")
            entries = []
            for i, e in enumerate(plan.get("defects") or []):
                kind = e.get("kind") if isinstance(e, dict) else None
                if kind not in KINDS:
                    problems.append(f"{where}.defects[{i}].kind: unknown kind '{kind}'; known: {', '.join(sorted(KINDS))}")
                    continue
                if doc not in KINDS[kind].doc_types:
                    problems.append(f"{where}.defects[{i}]: kind '{kind}' does not apply to {doc}")
                    continue
                prob = float(e.get("probability", 1.0))
                if not 0 <= prob <= 1:
                    problems.append(f"{where}.defects[{i}].probability: must be between 0 and 1")
                entries.append(RuleEntry(kind, dict(e.get("params") or {}), prob))
            for doc_extra in sorted(set(docs) - set(DOC_TYPES)):
                problems.append(f"levels.{lvl}.{doc_extra}: unknown document type")
            levels[lvl][doc] = DocPlan(fmt, tuple(entries))
    if problems:
        raise RulesError(source, sorted(set(problems), key=problems.index))
    return Rules(levels, data.get("vocab") or {}, source)


__all__ = ["DEFAULT_RULES", "DocPlan", "RuleEntry", "Rules", "RulesError", "load_rules", "parse_rules"]
