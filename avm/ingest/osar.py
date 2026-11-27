"""OSAR (CREFC operating statement analysis report) helpers (C.2 OSAR, C.8b).

xlsx OSARs are standardized through a mapping with a ``layout`` (periods in
columns, ``line_map`` on labels); ``standardize(..., "osar", ...)`` returns
``operations`` rows with ``period_type`` ``normalized`` / ``actual`` taken
from each column header.  PDF OSARs arrive as reviewed ``OsarExtract``s.
"""

from __future__ import annotations

from avm.contracts import (
    LineCode,
    OperationsRow,
    OsarExtract,
    OsarMeta,
    PeriodType,
    Provenance,
    ReviewStatus,
    Section,
)
from avm.ingest.standardizer import StandardizedTable
from avm.validation.ops_checks import DEDUCTION_CODES

_SECTIONS = {
    LineCode.EGI: Section.SUBTOTAL, LineCode.TOTAL_OPEX: Section.SUBTOTAL, LineCode.NOI: Section.SUBTOTAL, LineCode.NCF: Section.SUBTOTAL,
    LineCode.OCCUPANCY: Section.SUBTOTAL, LineCode.DSCR: Section.SUBTOTAL, LineCode.TI: Section.CAPITAL, LineCode.LC: Section.CAPITAL, LineCode.CAPEX: Section.CAPITAL,
    LineCode.RESERVES: Section.CAPITAL,
}  # fmt: skip
_REVENUE = {
    LineCode.BASE_RENT, LineCode.EXPENSE_REIMBURSEMENT, LineCode.PERCENTAGE_RENT, LineCode.PARKING, LineCode.UTILITY_REIMBURSEMENT,
    LineCode.POWER_REIMBURSEMENT, LineCode.OTHER_INCOME, LineCode.VACANCY_LOSS, LineCode.CREDIT_LOSS, LineCode.CONCESSIONS,
    LineCode.ADMIN_FEE_REIMBURSEMENT, LineCode.TAX_REIMBURSEMENT,
}  # fmt: skip


def section_of(code: LineCode) -> Section:
    if code in _SECTIONS:
        return _SECTIONS[code]
    return Section.REVENUE if code in _REVENUE else Section.OPEX


def osar_meta(table: StandardizedTable, servicer: str) -> OsarMeta | None:
    """``osar_meta.json`` from a standardized xlsx OSAR (latest period; occupancy and DSCR when present)."""
    if not table.rows:
        return None
    latest = max(table.rows, key=lambda r: (r.period_end, r.period_type is PeriodType.NORMALIZED))
    same = [r for r in table.rows if r.period_end == latest.period_end]
    occ = next((r.occupancy_pct for r in same if r.occupancy_pct is not None), None)
    dscr = table.extras.get("dscr", {})
    return OsarMeta(statement_date=latest.period_end, period_start=latest.period_start, period_end=latest.period_end,
                    occupancy_pct=occ if occ is not None else 0.0, dscr_noi=dscr.get("dscr_noi"), dscr_ncf=dscr.get("dscr_ncf"),
                    servicer=servicer, normalized_available=any(r.period_type is PeriodType.NORMALIZED for r in table.rows),
                    source_file=table.source_file, file_sha256=table.file_sha256, mapping_id=table.mapping.mapping_id,
                    mapping_version=table.mapping.version)


def extract_rows(ex: OsarExtract) -> tuple[tuple[OperationsRow, ...], tuple[Provenance, ...]]:
    """Operations rows from a *reviewed* PDF OSAR extract; unreviewed -> nothing (V-IN-28).  Amounts keep their sign,
    except deductions (vacancy, credit loss, concessions), which are positive magnitudes."""
    if ReviewStatus(ex.status) is not ReviewStatus.REVIEWED:
        return (), ()
    rows, provs = [], []
    for ln in ex.lines:
        rows.append(OperationsRow(period_start=ln.period_start, period_end=ln.period_end, period_type=ln.period_type, line_code=ln.line_code,
                                  line_label=ln.amount.prov.raw_text or ln.line_code.value, section=section_of(ln.line_code),
                                  amount=abs(ln.amount.value) if ln.line_code in DEDUCTION_CODES else ln.amount.value))
        provs.append(ln.amount.prov)
    return tuple(rows), tuple(provs)


__all__ = ["extract_rows", "osar_meta", "section_of"]
