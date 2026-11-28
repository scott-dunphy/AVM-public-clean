"""Portfolio roll-up writers: ``output/valuations.csv`` and ``output/validation.csv`` (C.10).

* ``valuation_row(result)`` derives one ``ValuationRow`` from an ``EngineResult``;
  every derived column is defined in that one function (see the notes there).
* ``failed_row(...)`` builds the row for a loan that never produced a result
  (``NEEDS_MAPPING``, ``FAILED_INPUT`` before assembly): status set, numbers blank;
  ``append_failed(path, loan_id, as_of, status, message=..., flags=..., validation_path=...)``
  appends that row and the loan's flags (the CLI path for loans without a result).
* ``append(result_or_row, path)`` adds one row (header written for a new file);
  ``write(rows, path)`` writes a whole file.  Both replace the file atomically.
* ``validation_rows`` / ``append_validation`` do the same for ``validation.csv``.

Cell text: blank for ``None``; floats as ``repr`` (shortest round-trip form);
dates ISO; enums by value.  Output is deterministic for a given input order.
"""

from __future__ import annotations

import csv
import io
import os
from collections.abc import Iterable
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from avm.reporting.rent_source import market_rent_source_summary
from avm.contracts import (
    VALIDATION_CSV_COLUMNS,
    VALUATIONS_CSV_COLUMNS,
    Approach,
    EngineResult,
    LoanStatus,
    Severity,
    ValidationFlag,
    ValuationRow,
)
from avm.contracts.enums import FAILED_STATUSES
from avm.contracts.text import is_numeric_text
from avm.reporting.atomic import write_text


# ---------------------------------------------------------------- cell formatting


FORMULA_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")
"""Text cells starting with one of these are read as formulas by spreadsheet programs (OWASP CSV injection)."""


def guard_text(s: str) -> str:
    """``s`` with a leading apostrophe when a spreadsheet would read it as a formula.

    Only text is guarded: numeric-looking text (``-12``, ``+3.5``) is left alone so it stays numeric.
    ``unguard_text`` reverses it; text that already begins with an apostrophe followed by a trigger
    character is ambiguous and is not round-trip safe.
    """
    if s[:1] in FORMULA_TRIGGERS and not is_numeric_text(s):
        return "'" + s
    return s


def unguard_text(s: str) -> str:
    """Inverse of ``guard_text`` for a cell read back from one of these files."""
    if len(s) > 1 and s[0] == "'" and s[1] in FORMULA_TRIGGERS:
        return s[1:]
    return s


def fmt_cell(v: Any) -> str:
    """CSV text of one value (text cells pass through ``guard_text``; numbers, dates and enums never do)."""
    if v is None:
        return ""
    if isinstance(v, Enum):
        return str(v.value)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, str):
        return guard_text(v)
    return str(v)


def _csv_text(header: Iterable[str], rows: Iterable[Iterable[Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(list(header))
    for row in rows:
        w.writerow([fmt_cell(v) for v in row])
    return buf.getvalue()


def _append_rows(path: str | os.PathLike[str], header: tuple[str, ...], rows: list[list[Any]]) -> Path:
    p = Path(path)
    existing = p.read_text(encoding="utf-8") if p.exists() else ""
    if existing.strip():
        first = existing.splitlines()[0]
        if next(csv.reader([first])) != list(header):
            raise ValueError(f"{p}: header does not match the expected columns")
        if not existing.endswith("\n"):
            existing += "\n"
        body = _csv_text(header, rows).split("\n", 1)[1]
        return write_text(p, existing + body)
    return write_text(p, _csv_text(header, rows))


# ---------------------------------------------------------------- valuations.csv


def _flag_counts(flags: Iterable[ValidationFlag]) -> tuple[int, int]:
    n_fail = sum(1 for f in flags if f.severity is Severity.FAIL)
    n_warn = sum(1 for f in flags if f.severity is Severity.WARN)
    return n_fail, n_warn


def _count_ai_extracted(obj: Any) -> int:
    """Number of provenance records with ``ai_extracted = true`` in a JSON dump."""
    if isinstance(obj, dict):
        n = 1 if obj.get("ai_extracted") is True else 0
        return n + sum(_count_ai_extracted(v) for v in obj.values())
    if isinstance(obj, list):
        return sum(_count_ai_extracted(v) for v in obj)
    return 0


def valuation_row(result: EngineResult, workbook_path: str | None = None) -> ValuationRow:
    """One ``valuations.csv`` row from a result.

    Column definitions (C.10; choices where the plan is not explicit are marked *):

    * ``value_reconciled`` = ``reconciliation.value_rounded``; ``value_reconciled_unrounded`` = ``.value``.
    * ``change_pct`` = unrounded V / origination value - 1 (*unrounded V).
    * ``noi_year1`` = sum of schedule NOI over the first 12/m periods.
    * ``occupancy`` = in-place (as-of) physical occupancy; base-period occupancy when ``in_place`` is absent (*).
    * ``ncreif_appreciation`` = A - 1 (*a return, not the factor).
    * ``ncreif_cut`` = description of the cut used (indexing, else the input series).
    * ``ltv`` = current balance / unrounded V (*); ``value_psf`` = unrounded V / NRA SF (*).
    * ``n_fail``/``n_warn`` count ``result.flags`` (which already carries the input flags).
    * ``ai_extracted_inputs`` = provenance records in ``inputs`` with ``ai_extracted``.
    * ``recoveries_*`` = the recovery tie-out (``avm.validation.recovery_tieout``): trailing-12 and appraisal year-1
      recoveries, the model's year 1, hold average and final year; ``*_vs_*`` per occupied share (V-EN-18).
    """
    inp, meta = result.inputs, result.meta
    p = inp.property
    rec, dcf, ip, ix = result.reconciliation, result.dcf, result.in_place, result.indexing
    weights: dict[Approach, float] = {a.approach: a.weight for a in rec.approaches} if rec else {}
    V = rec.value if rec else None
    o = inp.origination
    v0 = o.value.value if o else None
    noi_y1 = None
    if result.schedule is not None and "noi" in result.schedule.lines:
        per_year = 12 // inp.settings.frequency.months
        noi_y1 = float(sum(result.schedule.lines["noi"][:per_year]))
    bal = inp.loan.current_balance if inp.loan else None
    cut = ix.cut.description if ix else (inp.ncreif.cut.description if inp.ncreif else None)
    n_fail, n_warn = _flag_counts(result.flags)
    from avm.validation.recovery_tieout import tieout

    t = tieout(result) or {}
    return ValuationRow(
        loan_id=meta.loan_id,
        property_name=p.property_name,
        property_type=p.property_type.value,
        cbsa_code=p.cbsa_code,
        as_of=meta.as_of,
        status=meta.status,
        value_reconciled=rec.value_rounded if rec else None,
        value_reconciled_unrounded=V,
        value_cap=ip.value if ip else None,
        value_dcf=dcf.value if dcf else None,
        value_indexed=ix.value if ix else None,
        market_rent_source=market_rent_source_summary(inp.assumptions.unit_types, inp.unit_mix),
        weight_cap=weights.get(Approach.CAP),
        weight_dcf=weights.get(Approach.DCF),
        weight_index=weights.get(Approach.INDEX),
        origination_value=v0,
        origination_date=o.date if o else None,
        change_pct=(V / v0 - 1.0) if (V is not None and v0) else None,
        noi_in_place=ip.noi_in_place if ip else None,
        noi_t12=ip.noi_t12 if ip else inp.base_period.noi,
        noi_year1=noi_y1,
        cap_rate_in_place=ip.cap_rate if ip else None,
        discount_rate=dcf.discount_rate if dcf else None,
        exit_cap_rate=dcf.exit_cap if dcf else None,
        implied_going_in_cap=dcf.implied_going_in_cap if dcf else None,
        terminal_share=dcf.terminal_share if dcf else None,
        occupancy=ip.occupancy if ip else inp.base_period.occupancy,
        recovery_efficiency=inp.recovery.efficiency,
        recovery_source=inp.recovery.source.value,
        recovery_structure=inp.recovery.structure.value if hasattr(inp.recovery.structure, "value") else inp.recovery.structure,
        recoveries_t12=t.get("t12"),
        recoveries_year1=t.get("year1"),
        recoveries_vs_t12=t.get("vs_t12"),
        recoveries_appraisal=t.get("appraisal"),
        recoveries_vs_appraisal=t.get("vs_appraisal"),
        recoveries_hold_avg=t.get("hold_avg"),
        recoveries_final_year=t.get("final_year"),
        ncreif_cut=cut,
        ncreif_appreciation=(ix.A - 1.0) if ix else None,
        current_balance=bal,
        ltv=(bal / V) if (bal is not None and V) else None,
        value_psf=(V / p.nra_sf) if V is not None and p.nra_sf else None,  # a hotel's square feet may be unknown
        n_fail=n_fail,
        n_warn=n_warn,
        ai_extracted_inputs=_count_ai_extracted(inp.model_dump(mode="json")),
        overrides_applied=len(inp.overrides),
        input_hash=meta.input_hash,
        engine_version=meta.engine_version,
        workbook_path=workbook_path,
    )


_DEFAULT_RULE: dict[LoanStatus, str] = {LoanStatus.NEEDS_MAPPING: "V-IN-03"}
"""Rule code used for a bare ``message`` when the caller gives none (D.1: V-IN-03 = no approved mapping)."""


def failed_flags(loan_id: str, status: LoanStatus | str, *, message: str | None = None,
                 flags: Iterable[ValidationFlag] = (), rule_code: str | None = None) -> tuple[ValidationFlag, ...]:
    """The flags recorded for a loan without a result: ``flags`` (``loan_id`` filled in) plus, when
    ``message`` is given, one ``fail`` flag carrying it (``rule_code``, else the status default:
    ``NEEDS_MAPPING`` -> ``V-IN-03``; any other status needs an explicit ``rule_code``)."""
    st = LoanStatus(status)
    out = [f if f.loan_id else f.model_copy(update={"loan_id": loan_id}) for f in flags]
    if message is not None:
        code = rule_code or _DEFAULT_RULE.get(st)
        if code is None:
            raise ValueError(f"message for status {st.value} needs an explicit rule_code")
        out.append(ValidationFlag(rule_code=code, severity=Severity.FAIL, message=message, loan_id=loan_id))
    return tuple(out)


def failed_row(loan_id: str, status: LoanStatus | str, *, as_of: date | None = None, property_name: str | None = None,
               property_type: str | None = None, cbsa_code: str | None = None,
               flags: Iterable[ValidationFlag] = (), current_balance: float | None = None,
               input_hash: str | None = None, engine_version: str | None = None) -> ValuationRow:
    """Row for a loan without an ``EngineResult`` (``NEEDS_MAPPING``, ``FAILED_INPUT``, ``FAILED_ENGINE``).

    Identity columns, ``status`` and the flag counts are filled; every value column is blank.
    Only ``loan_id`` and ``status`` are required.  ``OK`` statuses are rejected (they always have a result).
    """
    st = LoanStatus(status)
    if st not in FAILED_STATUSES:
        raise ValueError(f"failed_row: status {st.value} implies an EngineResult; use valuation_row")
    n_fail, n_warn = _flag_counts(flags)
    return ValuationRow(loan_id=loan_id, status=st, property_name=property_name,
                        property_type=property_type, cbsa_code=cbsa_code, as_of=as_of, n_fail=n_fail, n_warn=n_warn,
                        current_balance=current_balance, input_hash=input_hash, engine_version=engine_version)


def append_failed(path: str | os.PathLike[str], loan_id: str, as_of: date | None, status: LoanStatus | str, *,
                  message: str | None = None, flags: Iterable[ValidationFlag] = (), rule_code: str | None = None,
                  validation_path: str | os.PathLike[str] | None = None, **identity: Any) -> Path:
    """Append a loan without a result to ``valuations.csv`` and (if ``validation_path``) its flags to ``validation.csv``.

    ``identity`` takes the optional ``failed_row`` keywords (``property_name``, ``property_type``,
    ``cbsa_code``, ``current_balance``, ``input_hash``, ``engine_version``).  ``message``/``rule_code``
    as in ``failed_flags``; the counts ``n_fail``/``n_warn`` include that flag.  Returns ``path``.
    """
    fl = failed_flags(loan_id, status, message=message, flags=flags, rule_code=rule_code)
    row = failed_row(loan_id, status, as_of=as_of, flags=fl, **identity)
    out = append(row, path)
    if validation_path is not None and fl:
        append_validation(fl, validation_path, loan_id=loan_id)
    return out


def row_values(row: ValuationRow) -> list[Any]:
    """Values in ``VALUATIONS_CSV_COLUMNS`` order."""
    return [getattr(row, c) for c in VALUATIONS_CSV_COLUMNS]


def _as_row(item: EngineResult | ValuationRow, workbook_path: str | None) -> ValuationRow:
    if isinstance(item, ValuationRow):
        return item
    return valuation_row(item, workbook_path)


def append(result: EngineResult | ValuationRow, path: str | os.PathLike[str], workbook_path: str | None = None) -> Path:
    """Append one loan's row to ``valuations.csv`` (header written for a new file)."""
    return _append_rows(path, VALUATIONS_CSV_COLUMNS, [row_values(_as_row(result, workbook_path))])


def write(rows: Iterable[EngineResult | ValuationRow], path: str | os.PathLike[str]) -> Path:
    """Write a complete ``valuations.csv`` (rows in the given order)."""
    vals = [row_values(_as_row(r, None)) for r in rows]
    return write_text(path, _csv_text(VALUATIONS_CSV_COLUMNS, vals))


def read(path: str | os.PathLike[str]) -> list[dict[str, str]]:
    """Rows of a CSV as dicts of strings (helper for tests and the CLI)."""
    with open(path, newline="", encoding="utf-8") as fh:
        return [{k: unguard_text(v) if isinstance(v, str) else v for k, v in row.items()} for row in csv.DictReader(fh)]


# ---------------------------------------------------------------- validation.csv


def validation_rows(flags: Iterable[ValidationFlag], loan_id: str | None = None) -> list[list[Any]]:
    """``validation.csv`` rows (``VALIDATION_CSV_COLUMNS`` order) for a loan's flags."""
    out = []
    for f in flags:
        lid = f.loan_id or loan_id
        out.append([lid, f.rule_code, f.severity, f.message, f.field, f.observed, f.threshold, f.source_file, f.locator])
    return out


def append_validation(result: EngineResult | Iterable[ValidationFlag], path: str | os.PathLike[str],
                      loan_id: str | None = None) -> Path:
    """Append a loan's flags to ``validation.csv`` (``result.flags``, or a flag list with ``loan_id``)."""
    if isinstance(result, EngineResult):
        flags, loan_id = result.flags, result.meta.loan_id
    else:
        flags = tuple(result)
    return _append_rows(path, VALIDATION_CSV_COLUMNS, validation_rows(flags, loan_id))


__all__ = [
    "append",
    "append_failed",
    "append_validation",
    "failed_flags",
    "failed_row",
    "fmt_cell",
    "guard_text",
    "read",
    "row_values",
    "unguard_text",
    "validation_rows",
    "valuation_row",
    "write",
]
