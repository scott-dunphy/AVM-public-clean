"""The loan stage of a batch: template and override layers, the schedule, V-LN flags, CSV rows (plan 5.3).

Called by ``cli.batch.process_loan`` after the engine, in its own ``try``: a failure here becomes ``debt.status =
failed`` with an error record and never changes the valuation.  Every function is deterministic and reads only the
batch folder (no model call).  The template is parsed once per distinct file content (``_TEMPLATE_CACHE``).
"""

from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from avm.contracts.base import canonical_json
from avm.contracts.config import Config
from avm.contracts.enums import DebtStatus, PaymentSizing, RateIndex, RateType
from avm.contracts.loan import DebtResult, LoanInput, LoanTerms, LoanTermsFile, loan_input_hash
from avm.contracts.periods import Grid, analysis_start_for
from avm.contracts.results import EngineResult, ValuationRow
from avm.engine.loan import attribute_period, debt_result
from avm.engine.loan.calendar import timeline
from avm.engine.loan.schedule import extended_maturity, size_payment
from avm.ingest.loan_template import VERSION as TEMPLATE_VERSION, TemplateRead, is_template, parse_template
from avm.ingest.loan_terms import Layer, apply_defaults, build_loan_input, merge, missing_required
from avm.reference import rates as rate_store
from avm.validation.rules_loan import loan_rules

TEMPLATE_NAME = "loan_terms.xlsx"
TERMS_DIR = "loan_terms"
SCHEDULE_COLUMNS: tuple[str, ...] = (
    "loan_id", "k", "due_date", "accrual_start", "accrual_end", "days", "rate", "index_rate", "begin_balance",
    "interest", "principal", "balloon", "payment", "end_balance", "grid_period",
)
"""Exact column order of ``output/loan_schedules.csv`` (plan 5.3)."""

_TEMPLATE_CACHE: dict[str, TemplateRead] = {}


class RateSource:
    """The forward curve a floating loan uses (plan 4.5): the snapshot pinned by ``Manifest.rate_curve_date``, else the
    latest with ``curve_date <= as_of``.  Offline: it reads the store, never the network.  ``for_loan`` returns the
    curve trimmed to the loan and the snapshot facts V-LN-10 reports."""

    def __init__(self, root: Path, *, pinned: date | None = None, max_age_days: int = 45) -> None:
        self.root = root
        self.pinned = pinned
        self.max_age_days = max_age_days
        self.used: dict[str, str] = {}  # index -> curve_date, for the run manifest (informational)

    def pick_snapshot(self, as_of: date) -> Any:
        """The snapshot this source uses for ``as_of`` (informational: the run manifest)."""
        return rate_store.pick(self.root, rate_store.CURVE_SOFR, as_of, self.pinned)

    def for_loan(self, terms: LoanTerms, as_of: date, start: date) -> tuple[Any, tuple[str, ...]]:
        """``(RateCurve or None, facts)``.  Facts: ``no_snapshot``, ``stale:<days>``, ``chatham_failed:<points>``."""
        snap = rate_store.pick(self.root, rate_store.CURVE_SOFR, as_of, self.pinned)
        if snap is None:
            return None, ("no_snapshot",)
        self.used[rate_store.CURVE_SOFR] = snap.curve_date.isoformat()
        facts: list[str] = []
        age = (as_of - snap.curve_date).days
        if age > self.max_age_days:
            facts.append(f"stale:{age}")
        chk = snap.chatham_check
        if chk and chk.get("points_over"):
            facts.append(f"chatham_failed:{chk['points_over']}")
        end = extended_maturity(terms) if terms.maturity_date is not None else as_of
        return rate_store.rate_curve(self.root, snap, start, end), tuple(facts)


def input_for(terms: LoanTerms, as_of: date, cfg: Config, rates: RateSource | None):
    """Public form of ``_input``: the hashed input and the curve facts, for callers outside the batch (the web
    preview), so every path reads the curve the same way."""
    return _input(terms, as_of, cfg, rates)


def _floating(terms: LoanTerms) -> bool:
    """A floater whose coupon needs a curve (every index but the all-in proxy, plan 3.4)."""
    return terms.rate_type is not None and terms.rate_type.value is RateType.FLOATING and \
        terms.index is not None and terms.index.value is not RateIndex.OTHER


def _input(terms: LoanTerms, as_of: date, cfg: Config, rates: RateSource | None) -> tuple[LoanInput, tuple[str, ...]]:
    """The hashed input (with the trimmed curve for a floater) and the curve facts for V-LN-10."""
    inp = build_loan_input(terms, as_of, cfg.loan)
    if not _floating(terms):
        return inp, ()
    if rates is None:
        return inp, ("no_snapshot",)
    curve, facts = rates.for_loan(terms, as_of, inp.analysis_start)
    return inp.model_copy(update={"curve": curve}), facts


@dataclass(frozen=True)
class LoanStage:
    """Everything the batch needs from the loan stage of one loan."""

    debt: DebtResult | None
    flags: tuple[Any, ...] = ()
    loan_input_hash: str | None = None
    inp: LoanInput | None = None
    grid_t: dict[int, int] | None = None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def template_path(batch_dir: Path) -> Path:
    return batch_dir / TEMPLATE_NAME


def load_template(batch_dir: Path) -> TemplateRead | None:
    """The batch's template, parsed once per distinct content; ``None`` when there is no template file."""
    p = template_path(batch_dir)
    if not p.is_file():
        return None
    data = p.read_bytes()
    key = _sha(data)
    hit = _TEMPLATE_CACHE.get(key)
    if hit is None:
        if not is_template(data):
            hit = TemplateRead("", {}, {}, ("not a loan-terms template (Read me!A1 is not the marker)",))
        else:
            hit = parse_template(data, source_file=p.name)
        _TEMPLATE_CACHE[key] = hit
    return hit


def _overrides(batch_dir: Path, loan_id: str) -> LoanTermsFile | None:
    p = batch_dir / TERMS_DIR / f"{loan_id}.yaml"
    if not p.is_file():
        return None
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return LoanTermsFile.model_validate(doc)


def has_terms(batch_dir: Path, loan_id: str) -> bool:
    """True when the batch holds terms for the loan (template or page file).  Reads no rate store and parses nothing."""
    return load_template(batch_dir) is not None or (batch_dir / TERMS_DIR / f"{loan_id}.yaml").is_file()


def _override_state(batch_dir: Path, loan_id: str) -> tuple[LoanTermsFile | None, tuple[str, ...]]:
    """The page-edit file of the loan, or the error it has (review finding 5): an unreadable file is a loan input error,
    the same in the validate path and the full run, never an exception."""
    try:
        return _overrides(batch_dir, loan_id), ()
    except (yaml.YAMLError, ValueError) as e:  # pydantic's ValidationError is a ValueError
        return None, (f"loan terms file {loan_id}.yaml is not valid YAML or fails its schema ({type(e).__name__})",)


def _error_hash(errors: tuple[str, ...]) -> str:
    return hashlib.sha256(canonical_json({"loan_terms_errors": list(errors)}).encode("utf-8")).hexdigest()


def input_hash_for(batch_dir: Path, loan_id: str, as_of: date, cfg: Config,
                   rates: RateSource | None = None) -> str | None:
    """The ``loan_input_hash`` a loan would get now, without running the schedule (validate path, partial reruns)."""
    tmpl = load_template(batch_dir)
    ov, ov_errors = _override_state(batch_dir, loan_id)
    if ov_errors:
        return _error_hash(ov_errors)
    if tmpl is None and ov is None:
        return None
    if tmpl is not None and tmpl.file_errors:
        return _error_hash(tmpl.file_errors)
    if tmpl is not None and loan_id in tmpl.errors:
        return _error_hash(tmpl.errors[loan_id])
    t_terms = tmpl.loans.get(loan_id) if tmpl is not None else None
    if t_terms is None and ov is None:
        return None
    merged, _conf = merge(loan_id, [Layer("override", ov.overrides if ov else None), Layer("template", t_terms)])
    terms, _d = apply_defaults(merged, as_of, cfg.loan)
    inp, _facts = _input(terms, as_of, cfg, rates)
    return loan_input_hash(inp)


def run(batch_dir: Path, loan_id: str, *, as_of: date, cfg: Config, result: EngineResult | None,
        grid: Grid | None, loan_row: Any = None, source_file: str | None = None,
        rates: RateSource | None = None) -> LoanStage:
    """Terms of ``loan_id``, its schedule (when the engine result exists), and the V-LN flags.

    ``grid`` is the effective DCF grid for alignment (``None``: no alignment).  Never raises for bad terms: those
    come back as ``incomplete`` with V-LN-02 or V-LN-15.
    """
    tmpl = load_template(batch_dir)
    ov, ov_errors = _override_state(batch_dir, loan_id)
    if ov_errors:
        debt = DebtResult(status=DebtStatus.INCOMPLETE, loan_input_hash=_error_hash(ov_errors))
        fl = loan_rules(loan_id=loan_id, terms=LoanTerms(loan_id=loan_id), debt=debt, template_errors=ov_errors,
                        as_of=as_of, source_file=source_file)
        return LoanStage(debt=debt, flags=fl, loan_input_hash=debt.loan_input_hash)
    if tmpl is None and ov is None:
        return LoanStage(debt=None)
    if tmpl is not None and tmpl.file_errors:  # a file-level error rejects the whole template: no loan is valued from it
        errs = tmpl.file_errors
        debt = DebtResult(status=DebtStatus.INCOMPLETE, loan_input_hash=_error_hash(errs))
        fl = loan_rules(loan_id=loan_id, terms=LoanTerms(loan_id=loan_id), debt=debt, template_errors=errs,
                        as_of=as_of, source_file=source_file)
        return LoanStage(debt=debt, flags=fl, loan_input_hash=debt.loan_input_hash)
    if tmpl is not None and loan_id in tmpl.errors:
        errs = tmpl.errors[loan_id]
        debt = DebtResult(status=DebtStatus.INCOMPLETE, loan_input_hash=_error_hash(errs))
        fl = loan_rules(loan_id=loan_id, terms=LoanTerms(loan_id=loan_id), debt=debt, template_errors=errs,
                        as_of=as_of, source_file=source_file)
        return LoanStage(debt=debt, flags=fl, loan_input_hash=debt.loan_input_hash)
    t_terms = tmpl.loans.get(loan_id) if tmpl is not None else None
    if t_terms is None and ov is None:
        return LoanStage(debt=DebtResult(status=DebtStatus.NO_TERMS))
    merged, conflicts = merge(loan_id, [Layer("override", ov.overrides if ov else None),
                                        Layer("template", t_terms)])
    terms, defaults = apply_defaults(merged, as_of, cfg.loan)
    inp, curve_facts = _input(terms, as_of, cfg, rates)
    if result is None:  # the validate path: terms only
        return LoanStage(debt=None, loan_input_hash=loan_input_hash(inp), inp=inp)
    missing = missing_required(terms)
    if missing:
        debt = DebtResult(status=DebtStatus.INCOMPLETE, loan_input_hash=loan_input_hash(inp), inputs=inp)
        fl = loan_rules(loan_id=loan_id, terms=terms, debt=debt, defaults=defaults, conflicts=conflicts,
                        missing=missing, as_of=as_of, source_file=source_file, curve_facts=curve_facts)
        return LoanStage(debt=debt, flags=fl, loan_input_hash=debt.loan_input_hash, inp=inp)
    debt, reasons = debt_result(inp, grid)
    row = None
    if loan_row is not None:
        row = (loan_row.current_balance, loan_row.maturity_date)
    horizon_end = grid.periods[-1].end if grid is not None else None
    computed, dues = engine_checks(terms)
    fl = loan_rules(loan_id=loan_id, terms=terms, debt=debt, defaults=defaults, conflicts=conflicts,
                    missing=reasons, loan_row=row, as_of=as_of, horizon_end=horizon_end, source_file=source_file,
                    computed_payment=computed, calendar_dues=dues, curve_facts=curve_facts,
                    template_version=tmpl.version if tmpl is not None else None,
                    current_template_version=TEMPLATE_VERSION)
    if fl and debt.status is DebtStatus.OK:
        debt = debt.model_copy(update={"status": DebtStatus.OK_WITH_WARNINGS})
    debt = debt.model_copy(update={"flags": fl})
    return LoanStage(debt=debt, flags=fl, loan_input_hash=debt.loan_input_hash, inp=inp)


def engine_checks(terms: LoanTerms) -> tuple[float | None, frozenset | None]:
    """The two values of the rules that need the engine: the computed level payment (V-LN-07) and the payment dates
    of the loan's own calendar (V-LN-12). Each is None when the terms do not give it."""
    computed = None
    if terms.stated_payment is not None and terms.original_balance is not None and terms.amort_months is not None \
            and terms.note_rate is not None and terms.payment_months is not None:
        p = terms.payment_months.value
        computed = size_payment(terms.original_balance.value, terms.note_rate.value, terms.amort_months.value // p, p,
                                PaymentSizing.THIRTY_360, False)
    dues = None
    if terms.first_payment_date is not None and terms.maturity_date is not None and terms.payment_months is not None:
        dues = frozenset(a.due for a in timeline(
            terms.first_payment_date.value, terms.payment_months.value, terms.maturity_date.value,
            terms.funding_date.value if terms.funding_date is not None else None,
            bool(terms.interest_paid_at_closing.value) if terms.interest_paid_at_closing is not None else False))
    return computed, dues


def failed(loan_id: str, inp: LoanInput | None) -> DebtResult:
    """The debt result of a loan whose loan stage raised (valuation unaffected)."""
    return DebtResult(status=DebtStatus.FAILED, loan_input_hash=loan_input_hash(inp) if inp is not None else None,
                      inputs=inp)


def grid_for(frequency, hold_years: int, extension_years: int, as_of: date) -> Grid:
    """The effective DCF grid (hold plus any hold extension), as ``Layout`` builds it (plan 3.5)."""
    return Grid.build(frequency, hold_years + extension_years, analysis_start_for(as_of))


def schedule_rows(loan_id: str, debt: DebtResult | None, grid: Grid | None) -> tuple[dict[str, Any], ...]:
    """Long-form rows of ``loan_schedules.csv`` for one loan (empty when there is no schedule)."""
    sch = debt.schedule if debt is not None else None
    if sch is None:
        return ()
    out = []
    for r in sch.periods:
        gp = attribute_period(r.accrual_end - timedelta(days=1), grid) if grid is not None else None
        out.append({
            "loan_id": loan_id, "k": r.k, "due_date": r.due_date, "accrual_start": r.accrual_start,
            "accrual_end": r.accrual_end, "days": r.days, "rate": r.rate, "index_rate": r.index_rate,
            "begin_balance": r.begin_balance, "interest": r.interest, "principal": r.principal,
            "balloon": r.balloon, "payment": r.payment, "end_balance": r.end_balance, "grid_period": gp,
        })
    return tuple(out)


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v  # carried rows of an earlier run are written back exactly as read
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def schedule_csv_text(rows: Any) -> str:
    """``output/loan_schedules.csv``: header then one line per row (values in ``SCHEDULE_COLUMNS`` order)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(list(SCHEDULE_COLUMNS))
    for r in rows:
        w.writerow([_cell_text(r.get(c)) for c in SCHEDULE_COLUMNS])
    return buf.getvalue()


def debt_columns(debt: DebtResult | None, grid: Grid | None, loan_hash: str | None) -> dict[str, Any]:
    """The appended ``valuations.csv`` columns of one loan (plan row 53); blank when there is no debt result."""
    if debt is None:
        return {}
    cols: dict[str, Any] = {"debt_status": debt.status.value, "loan_input_hash": loan_hash}
    t = debt.inputs.terms if debt.inputs is not None else None
    if t is not None and t.note_rate is not None:
        cols["loan_rate"] = t.note_rate.value
    if t is not None and t.rate_type is not None:
        cols["loan_rate_type"] = t.rate_type.value.value
    if t is not None and t.day_count is not None:
        cols["loan_day_count"] = t.day_count.value.value
    sch = debt.schedule
    if sch is not None:
        cols.update({"loan_payment": sch.payment_amount, "loan_maturity": sch.maturity_date,
                     "loan_balloon": sch.balloon})
    al = debt.aligned
    if al is not None and al.periods:
        # year one is the first twelve months: 12 / grid months periods (one period on an annual grid, four quarterly)
        per_year = max(1, 12 // grid.m) if grid is not None else 1
        cols["debt_service_year1"] = sum(p.debt_service for p in al.periods[:per_year])
        if grid is not None:
            cols["loan_balance_end_hold"] = al.periods[grid.n - 1].end_balance
    return cols


def with_debt(row: ValuationRow, debt: DebtResult | None, grid: Grid | None, loan_hash: str | None) -> ValuationRow:
    cols = debt_columns(debt, grid, loan_hash)
    return row.model_copy(update=cols) if cols else row


__all__ = [
    "LoanStage", "SCHEDULE_COLUMNS", "TEMPLATE_NAME", "debt_columns", "failed", "grid_for",
    "input_hash_for", "load_template", "run", "schedule_csv_text", "schedule_rows", "template_path", "with_debt",
]
