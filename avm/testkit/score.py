"""Score pipeline outputs against a corpus manifest and its truth.

Inputs (contract shapes, C.10 / C.2 / C.8b):

* ``<outputs>/valuations.csv``   rows of ``ValuationRow``
* ``<outputs>/validation.csv``   rows of ``ValidationFlag``
* ``<outputs>/bridge/<loan_id>.json``   ``EngineResult``
* optional ``<standardized>/<loan_id>/{rent_roll.csv, operations.csv, osar_meta.json}``

Classification of each defect (four classes):

* **CAUGHT**: a matching flag was raised: the expected rule code, or one of the
  defect's ``acceptable_flags``, for this loan, whose ``source_file`` (when the
  flag carries one) names one of the defect's ``flag_source_files``.
* **RECOVERED**: the target value is observable and within tolerance of truth.
* **SILENT_WRONG**: the target value is observable, off tolerance, and no matching flag.
* **MISSED**: no matching flag and the target is not observable (e.g. the loan
  failed with an unrelated error, or the field never reached the outputs).

Precedence: when the expected outcome is a flag, CAUGHT > RECOVERED >
SILENT_WRONG > MISSED; when it is ``recovered``, RECOVERED > CAUGHT >
SILENT_WRONG > MISSED.  ``meets_expectation`` is true when the class equals
the expected one (CAUGHT for flag defects, RECOVERED for recovered defects).
"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

from avm.contracts import EngineResult, OperationsRow, OsarMeta, RentRollRow, ValidationFlag, ValuationRow

from avm.contracts.text import squash
from avm.reporting.portfolio_csv import unguard_text
from avm.testkit.files import atomic_write_text

CLASSES = ("CAUGHT", "RECOVERED", "MISSED", "SILENT_WRONG")
UNAVAILABLE = object()


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="") as f:
        # cells written with a formula guard (portfolio_csv.guard_text / standardizer._guard_cell) are read back unguarded
        return [{k: unguard_text(v) if isinstance(v, str) else v for k, v in row.items()} for row in csv.DictReader(f)]


def norm_name(s: str | None) -> str:
    return squash((s or "").casefold())


class Outputs:
    """Pipeline outputs for one loan, read through the contract models."""

    def __init__(self, loan_id: str, outputs: Path, standardized: Path | None = None):
        self.loan_id = loan_id
        self.errors: list[str] = []
        self.valuation: ValuationRow | None = None
        for row in _read_csv(outputs / "valuations.csv"):
            if row.get("loan_id") == loan_id:
                try:
                    self.valuation = ValuationRow.model_validate({k: (v if v != "" else None) for k, v in row.items()})
                except ValueError as exc:
                    self.errors.append(f"valuations.csv row invalid: {exc}")
        self.flags: list[ValidationFlag] = []
        for row in _read_csv(outputs / "validation.csv"):
            if row.get("loan_id") == loan_id:
                try:
                    self.flags.append(ValidationFlag.model_validate({k: (v if v != "" else None) for k, v in row.items()}))
                except ValueError as exc:
                    self.errors.append(f"validation.csv row invalid: {exc}")
        self.result: EngineResult | None = None
        jp = outputs / "bridge" / f"{loan_id}.json"
        if jp.exists():
            try:
                self.result = EngineResult.model_validate_json(jp.read_text())
            except ValueError as exc:
                self.errors.append(f"{jp.name} is not a valid EngineResult: {str(exc)[:200]}")
        if self.result is not None:
            seen = {(f.rule_code, f.source_file, f.message) for f in self.flags}
            for f in self.result.flags:
                if (f.rule_code, f.source_file, f.message) not in seen:
                    self.flags.append(f)
        self.std_rr: list[RentRollRow] | None = None
        self.std_ops: list[OperationsRow] | None = None
        self.osar_meta: OsarMeta | None = None
        if standardized is not None:
            d = standardized / loan_id
            if (d / "rent_roll.csv").exists():
                self.std_rr = [RentRollRow.model_validate(r) for r in _read_csv(d / "rent_roll.csv")]
            if (d / "operations.csv").exists():
                self.std_ops = [OperationsRow.model_validate(r) for r in _read_csv(d / "operations.csv")]
            if (d / "osar_meta.json").exists():
                self.osar_meta = OsarMeta.model_validate_json((d / "osar_meta.json").read_text())

    # ---------------------------------------------------------------- rent roll
    def rent_rows(self) -> list[tuple[RentRollRow, float]] | None:
        """(row, annual rent) from the engine input, else the standardized rent roll."""
        if self.result is not None and self.result.inputs.rent_roll:
            return [(r, r.annual_rent) for r in self.result.inputs.rent_roll]
        if self.std_rr is not None:
            return [(r, r.normalized_annual_rent()) for r in self.std_rr]
        return None

    def observe(self, target: dict[str, Any], truth_suites: set[str]) -> Any:
        key: str = target["key"]
        excl = set(target.get("exclude_suites", []))
        if key.startswith("suite:") or key.startswith("rent_roll.") or key.startswith("tenant_area:"):
            rows = self.rent_rows()
            if rows is None:
                return UNAVAILABLE
            if key.startswith("suite:"):
                sid, field = key[len("suite:"):].rsplit(".", 1)
                mine = [(r, a) for r, a in rows if r.suite_id == sid]
                if field == "count":
                    return len(mine)
                if not mine:
                    return UNAVAILABLE
                r, a = mine[0]
                return {"annual_rent": a, "area_sf": r.area_sf, "lease_exp": r.lease_exp, "vacant": r.is_vacant,
                        "escalation_pct": r.escalation_pct}.get(field, UNAVAILABLE)  # fmt: skip
            if key.startswith("tenant_area:"):
                name = norm_name(key[len("tenant_area:"):])
                return sum(r.area_sf for r, _ in rows if norm_name(r.tenant_name) == name)
            keep = [(r, a) for r, a in rows if r.suite_id in truth_suites and r.suite_id not in excl]
            if key == "rent_roll.total_annual_rent":
                return sum(a for _, a in keep)
            if key == "rent_roll.total_area":
                return sum(r.area_sf for r, _ in keep)
            if key == "rent_roll.extra_rows":
                return sum(1 for r, _ in rows if r.suite_id not in truth_suites)
            return UNAVAILABLE
        if key.startswith("ops:"):
            _, start, end, code = key.split(":")
            return self._ops(date.fromisoformat(start), date.fromisoformat(end), code)
        if key == "osar.occupancy_pct":
            return self.osar_meta.occupancy_pct if self.osar_meta else UNAVAILABLE
        if key.startswith("osar.normalized:"):
            code = key.split(":", 1)[1]
            if self.std_ops is None:
                return UNAVAILABLE
            hits = [r.amount for r in self.std_ops if r.period_type.value == "normalized" and r.line_code.value == code]
            return sum(hits) if hits else UNAVAILABLE
        if key.startswith("origination."):
            field = key.split(".", 1)[1]
            o = self.result.inputs.origination if self.result is not None else None
            if o is not None and getattr(o, field, None) is not None:
                return getattr(o, field).value
            if field == "value" and self.valuation is not None and self.valuation.origination_value is not None:
                return self.valuation.origination_value
            return UNAVAILABLE
        if key.startswith("valuation."):
            v = getattr(self.valuation, key.split(".", 1)[1], None) if self.valuation else None
            return UNAVAILABLE if v is None else v
        return UNAVAILABLE

    def _ops(self, start: date, end: date, code: str) -> Any:
        if self.std_ops is not None:
            rows = [r for r in self.std_ops if r.period_start == start and r.period_end == end
                    and r.period_type.value == "actual"]  # fmt: skip
            if code == "occupancy":
                occ = [r.occupancy_pct for r in rows if r.occupancy_pct is not None]
                if occ:
                    return occ[0]
            else:
                hits = [r.amount for r in rows if r.line_code.value == code]
                if hits:
                    return sum(hits)
        if self.result is not None:
            bp = self.result.inputs.base_period
            if bp.start == start and bp.end == end:
                if code in ("noi", "egi", "total_opex"):
                    v = getattr(bp, code)
                    return UNAVAILABLE if v is None else v
                if code == "occupancy":
                    return bp.occupancy
                for line in self.result.inputs.opex_lines:
                    if line.code.value == code:
                        return line.statement_amount
                for line in self.result.inputs.other_income_lines:
                    if line.code == code:
                        return line.statement_amount
        return UNAVAILABLE


def within(observed: Any, truth: Any, tol: dict[str, Any]) -> bool:
    if truth is None or observed is None:
        return observed == truth
    if isinstance(truth, bool) or isinstance(observed, bool):
        return bool(observed) == bool(truth)
    if "days" in tol:
        o = observed if isinstance(observed, date) else date.fromisoformat(str(observed))
        t = truth if isinstance(truth, date) else date.fromisoformat(str(truth))
        return abs((o - t).days) <= tol["days"]
    o, t = float(observed), float(truth)
    if "rel" in tol:
        return abs(o - t) <= tol["rel"] * max(abs(t), 1e-9) if t else abs(o) <= tol["rel"]
    return abs(o - t) <= float(tol.get("abs", 0))


_PUNCT = str.maketrans({c: " " for c in ",;:()[]{}\"'"})


def _flag_matches(flag: ValidationFlag, codes: set[str], files: list[str], suites: list[str] | None = None) -> bool:
    """Code matches, the flag names no file or one of the defect's files (paths relative to the data root), and,
    when the defect is about named suites, the flag's message or locator names one of them (a flag on another
    suite with the same code does not catch this defect)."""
    if flag.rule_code not in codes:
        return False
    if flag.source_file:
        src = flag.source_file.replace("\\", "/").lstrip("./")
        if not any(src == f or src.endswith("/" + f) or f.endswith("/" + src) for f in files):
            return False
    if not suites:
        return True
    words = set(f"{flag.message} {flag.locator or ''}".translate(_PUNCT).split())
    return any(s in words for s in suites)


def _defect_suites(entry: dict[str, Any]) -> list[str]:
    """The suite ids a defect is about (``params.suite_id`` or ``params.suite_ids``); none for a loan-level defect."""
    params = entry.get("params") or {}
    if params.get("suite_id"):
        return [str(params["suite_id"])]
    return [str(s) for s in params.get("suite_ids") or []]


def classify(entry: dict[str, Any], truth: Any, out: Outputs, truth_suites: set[str]) -> dict[str, Any]:
    exp = entry["expected"]
    codes = set(entry.get("acceptable_flags", []))
    if exp["outcome"] == "flag":
        codes.add(exp["rule_code"])
    matched = [f for f in out.flags if _flag_matches(f, codes, entry.get("flag_source_files", []),
                                                     _defect_suites(entry))]
    observed = out.observe(entry["target"], truth_suites)
    available = observed is not UNAVAILABLE
    ok = available and within(observed, truth, entry["tolerance"])
    caught = bool(matched)
    if exp["outcome"] == "flag":
        cls = "CAUGHT" if caught else "RECOVERED" if ok else "SILENT_WRONG" if available else "MISSED"
        want = "CAUGHT"
    else:
        cls = "RECOVERED" if ok else "CAUGHT" if caught else "SILENT_WRONG" if available else "MISSED"
        want = "RECOVERED"
    obs = observed.isoformat() if isinstance(observed, date) else (None if not available else observed)
    return {
        "id": entry["id"], "kind": entry["kind"], "doc_type": entry["doc_type"], "expected": exp,
        "target": entry["target"]["key"], "classification": cls, "meets_expectation": cls == want,
        "observed": obs, "truth": truth, "flags_matched": sorted({f.rule_code for f in matched}),
    }  # fmt: skip


def score_corpus(corpus: str | Path, outputs: str | Path, standardized: str | Path | None = None) -> dict[str, Any]:
    """Classify every manifest defect; return the machine-readable report (``summary_text`` included)."""
    corpus, outputs = Path(corpus), Path(outputs)
    manifest = json.loads((corpus / "manifest.json").read_text())
    tdir = corpus / manifest.get("truth_dir", "truth")
    defect_truth = json.loads((tdir / "defects_truth.json").read_text())
    truth_suites = set(json.loads((tdir / "truth.json").read_text())["suites"])
    out = Outputs(manifest["loan_id"], outputs, Path(standardized) if standardized else None)
    rows = [classify(e, defect_truth.get(e["id"]), out, truth_suites) for e in manifest["defects"]]
    counts = {c: sum(1 for r in rows if r["classification"] == c) for c in CLASSES}
    by_kind: dict[str, dict[str, int]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], {c: 0 for c in CLASSES})[r["classification"]] += 1
    met = sum(1 for r in rows if r["meets_expectation"])
    report = {
        "corpus": corpus.name,
        "loan_id": manifest["loan_id"],
        "level": manifest["level"],
        "seed": manifest["seed"],
        "loan_status": out.valuation.status.value if out.valuation else None,
        "inputs_found": {
            "valuations_row": out.valuation is not None,
            "validation_flags": len(out.flags),
            "engine_json": out.result is not None,
            "standardized_rent_roll": out.std_rr is not None,
            "standardized_operations": out.std_ops is not None,
            "osar_meta": out.osar_meta is not None,
        },
        "input_errors": out.errors,
        "total": len(rows),
        "counts": counts,
        "met_expectation": met,
        "by_kind": dict(sorted(by_kind.items())),
        "defects": rows,
    }
    report["summary_text"] = summary_text(report)
    return report


def summary_text(report: dict[str, Any], limit: int = 12) -> str:
    c, n = report["counts"], report["total"]
    pct = f"{100 * report['met_expectation'] / n:.0f}%" if n else "n/a"
    lines = [
        f"Corpus {report['corpus']} (loan {report['loan_id']}, level {report['level']}, seed {report['seed']}): "
        f"{n} defects; loan status {report['loan_status'] or 'not in valuations.csv'}.",
        f"CAUGHT {c['CAUGHT']}  RECOVERED {c['RECOVERED']}  MISSED {c['MISSED']}  SILENT_WRONG {c['SILENT_WRONG']}.  "
        f"Met expectation: {report['met_expectation']}/{n} ({pct}).",
    ]
    bad = [r for r in report["defects"] if r["classification"] == "SILENT_WRONG"]
    if bad:
        lines.append("SILENT_WRONG (value off, no flag) - fix these first:")
        lines += [f"  {r['id']} {r['kind']}: {r['target']} observed {r['observed']!r}, truth {r['truth']!r}" for r in bad[:limit]]
    missed = [r for r in report["defects"] if r["classification"] == "MISSED"]
    if missed:
        lines.append("MISSED (no flag, value not in outputs):")
        lines += [f"  {r['id']} {r['kind']}: {r['target']}" for r in missed[:limit]]
    for e in report["input_errors"]:
        lines.append(f"warning: {e}")
    return "\n".join(lines)


def write_report(report: dict[str, Any], path: str | Path) -> Path:
    """Write ``score.json`` and a ``.txt`` summary next to it (atomically)."""
    p = Path(path)
    atomic_write_text(p, json.dumps(report, indent=2, default=str) + "\n")
    atomic_write_text(p.with_suffix(".txt"), report["summary_text"] + "\n")
    return p


__all__ = ["CLASSES", "Outputs", "classify", "norm_name", "score_corpus", "summary_text", "within", "write_report"]
