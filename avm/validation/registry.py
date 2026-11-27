"""Rule registry (plan section D).

Each rule has a code, a default severity, a stage (``input`` or ``engine``),
a default threshold (the *primary* threshold, overridable in
``config/avm.yaml: validation.<code>.threshold``), and a check function that
returns ``Hit`` records.  The runner turns hits into ``ValidationFlag``s,
applying the configured severity override.

Two-tier rules (V-IN-08, 10, 11, 13, 20, V-EN-05) return hits with an explicit
severity; a configured ``severity`` replaces only the default-tier hits
(``RuleSetting`` carries one severity and one threshold).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from avm.contracts import Approach, Config, RuleSetting, Severity, ValidationFlag


@dataclass(frozen=True)
class Hit:
    """One rule violation before severity/threshold configuration is applied."""

    message: str
    severity: Severity | None = None  # None = rule default
    field: str | None = None
    observed: float | None = None
    threshold: float | None = None
    source_file: str | None = None
    locator: str | None = None
    approach: Approach | None = None


@dataclass(frozen=True)
class Rule:
    code: str
    severity: Severity
    stage: str  # "input" | "engine"
    description: str
    check: Callable[[Any, "RuleParams"], list[Hit]]
    threshold: float | None = None
    approach: Approach | None = None


@dataclass(frozen=True)
class RuleParams:
    """What a check sees of the configuration: its effective threshold and the full config."""

    threshold: float | None
    config: Config = field(default_factory=Config)


RULES: dict[str, Rule] = {}


def rule(code: str, severity: Severity | str, stage: str, description: str, *, threshold: float | None = None,
         approach: Approach | None = None):
    """Decorator registering a rule check."""

    def deco(fn: Callable[[Any, RuleParams], list[Hit]]):
        if code in RULES:
            raise ValueError(f"duplicate rule {code}")
        RULES[code] = Rule(code, Severity(severity), stage, description, fn, threshold, approach)
        return fn

    return deco


def setting_for(code: str, cfg: Config | None) -> RuleSetting:
    if cfg is None:
        return RuleSetting()
    return cfg.validation.get(code, RuleSetting())


def evaluate(r: Rule, subject: Any, cfg: Config | None, loan_id: str | None) -> list[ValidationFlag]:
    """Run one rule and convert its hits to flags."""
    st = setting_for(r.code, cfg)
    params = RuleParams(st.threshold if st.threshold is not None else r.threshold, cfg or Config())
    out = []
    for h in r.check(subject, params):
        sev = h.severity or r.severity
        if st.severity is not None and (h.severity is None or h.severity is r.severity):
            sev = st.severity
        out.append(ValidationFlag(rule_code=r.code, severity=sev, message=h.message, field=h.field, observed=h.observed,
                                  threshold=h.threshold if h.threshold is not None else params.threshold, source_file=h.source_file,
                                  locator=h.locator, loan_id=loan_id, approach=h.approach or r.approach))
    return out


__all__ = ["Hit", "RULES", "Rule", "RuleParams", "evaluate", "rule", "setting_for"]
