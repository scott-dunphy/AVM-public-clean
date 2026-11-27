"""Rule runner: ``run_input(ctx, cfg)``, ``run_engine(result, cfg)``, ``run_ai_gate(req, cfg)``."""

from __future__ import annotations

from avm.contracts import Config, EngineResult, Severity, ValidationFlag
from avm.contracts.benchmark import ValueBenchmark
from avm.validation import rules_engine as _rules_engine  # noqa: F401  (registers D.2)
from avm.validation import rules_benchmark as _rules_benchmark  # noqa: F401  (registers V-EN-21, V-EN-22)
from avm.validation import rules_input as _rules_input  # noqa: F401  (registers D.1 and V-AI-02/03)
from avm.validation.context import AiRequest, InputContext
from avm.validation.registry import RULES, evaluate


def _run(stage: str, subject, cfg: Config | None, loan_id: str | None) -> list[ValidationFlag]:
    out: list[ValidationFlag] = []
    for code, r in RULES.items():
        if r.stage == stage:
            out.extend(evaluate(r, subject, cfg, loan_id))
    return out


def run_input(ctx: InputContext, cfg: Config | None = None) -> list[ValidationFlag]:
    """Every D.1 rule over an input context, in registry order."""
    return _run("input", ctx, cfg, ctx.loan_id)


def run_engine(result: EngineResult, cfg: Config | None = None) -> list[ValidationFlag]:
    """Every D.2 rule over an engine result.

    Dedupe (I1): a rule code already present on ``result.flags`` for the same
    loan is not emitted again, whatever its wording.  The engine is
    authoritative for the codes it emits itself (V-EN-12 type checks come
    from the property-type module's ``type_checks``, which cover every check
    of the validation rule and more); the validation rule is the fallback for
    results whose module emitted nothing under that code.
    """
    loan = result.meta.loan_id
    seen = {(f.rule_code, f.loan_id or loan) for f in result.flags}
    return [f for f in _run("engine", result, cfg, loan) if (f.rule_code, f.loan_id or loan) not in seen]


def run_benchmark(bm: ValueBenchmark, cfg: Config | None = None, loan_id: str | None = None) -> list[ValidationFlag]:
    """V-EN-21 and V-EN-22 over a loan's value benchmark (stage ``benchmark``; never part of ``result.flags``)."""
    return _run("benchmark", bm, cfg, loan_id)


def run_ai_gate(req: AiRequest, cfg: Config | None = None) -> list[ValidationFlag]:
    """V-AI-02 before any offline AI call (decision 5a). Any fail = the call must not be made."""
    return _run("ai", req, cfg, req.loan_id)


def has_fail(flags: list[ValidationFlag], *, loan_level_only: bool = True) -> bool:
    """True if any fail flag stops the loan (approach-scoped fails only drop that approach)."""
    return any(f.severity is Severity.FAIL and (f.approach is None or not loan_level_only) for f in flags)


__all__ = ["has_fail", "run_ai_gate", "run_benchmark", "run_engine", "run_input"]
