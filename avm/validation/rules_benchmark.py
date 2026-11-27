"""Value benchmark rules, stage ``benchmark`` (docs/VALUE_BENCHMARK_PLAN.md 4.2).

V-EN-21 (warn): the DCF value falls outside the NCREIF P10-P90 range of its cell.  V-EN-22 (info): no benchmark was
produced for the CBSA, or a fallback age band or subtype, or a lagged quarter, was used.

Both are registered under their own stage, so ``run_engine`` never runs them, and they never enter ``result.flags``:
status, ``n_warn``, confidence, weights, the review gate and the reconciled value do not change.  They reach
``validation.csv``, the workbook and the page only.  Pure: the subject is a ``ValueBenchmark``.
"""

from __future__ import annotations

from avm.contracts.benchmark import ValueBenchmark
from avm.contracts.enums import Severity
from avm.validation.registry import Hit, RuleParams, rule

STAGE = "benchmark"


def _money(x: float | None) -> str:
    return "n/a" if x is None else f"${x:,.0f}"


@rule("V-EN-21", Severity.WARN, STAGE, "DCF value outside the NCREIF P10-P90 range of its benchmark cell")
def _v_en_21(bm: ValueBenchmark, params: RuleParams) -> list[Hit]:
    if bm.status != "ok" or bm.position not in ("below", "above") or bm.dcf_value is None:
        return []
    bound = bm.low if bm.position == "below" else bm.high
    edge = "P10" if bm.position == "below" else "P90"
    occ = "n/a" if bm.occupancy is None else f"{bm.occupancy:.0%}"
    msg = (f"DCF value {_money(bm.dcf_value)} is {bm.position} the NCREIF {edge} of {_money(bound)} "
           f"(benchmark median {_money(bm.value)}, range {_money(bm.low)} to {_money(bm.high)}); "
           f"ratio DCF/median {bm.ratio:.2f}, percentile {bm.percentile:.0%}; "
           f"cell {bm.cut.description if bm.cut else 'n/a'}, quarter {bm.quarter}, "
           f"{bm.prop_count} properties; occupancy {occ}")
    return [Hit(message=msg, field="benchmark.position", observed=bm.percentile, threshold=None,
                source_file=None, locator="value_benchmark")]


@rule("V-EN-22", Severity.INFO, STAGE, "No NCREIF value benchmark for the CBSA, a fallback age band or subtype, or a lagged quarter")
def _v_en_22(bm: ValueBenchmark, params: RuleParams) -> list[Hit]:
    reasons = []
    if bm.status != "ok":
        reasons.append(bm.note or f"no benchmark ({bm.status})")
    else:
        if bm.trail:
            reasons.append(f"fallback to {bm.cut.description if bm.cut else 'a wider cell'}")
        limit = params.config.index.max_lag_quarters
        if bm.lag_quarters is not None and bm.lag_quarters > limit:
            reasons.append(f"quarter lag {bm.lag_quarters} is above the limit ({limit})")
    if not reasons:
        return []
    return [Hit(message="; ".join(reasons), field="benchmark", source_file=None, locator="value_benchmark")]
