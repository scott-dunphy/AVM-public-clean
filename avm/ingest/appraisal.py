"""Appraisal extract gate and origination facts (C.4, V-APP-01/02, B.10, B.12).

The gate lives here (not in ``assemble``): an extract that is missing,
not ``reviewed``, or whose ``appraisal_sha256`` does not match the PDF yields
no ``Origination``; the index approach and the bridge are dropped (fail
V-APP-01 with ``approach = index``), the loan still runs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from avm.contracts import (
    AppraisalExtract,
    Origination,
    ReviewStatus,
    Severity,
    Sourced,
    ValidationFlag,
    derived_prov,
)
from avm.ingest.readers import file_sha256


@dataclass(frozen=True)
class ExtractLoad:
    extract: AppraisalExtract | None
    pdf_sha256: str | None
    flags: tuple[ValidationFlag, ...] = ()

    @property
    def usable(self) -> bool:
        return self.extract is not None and not any(f.severity is Severity.FAIL for f in self.flags)


def _app01(msg: str, loan_id: str | None, source_file: str | None) -> ValidationFlag:
    return ValidationFlag(rule_code="V-APP-01", severity=Severity.FAIL, message=msg, source_file=source_file, loan_id=loan_id,
                          approach="index + bridge", field="origination")


def check_extract(extract: AppraisalExtract | None, pdf_sha256: str | None, *, loan_id: str | None = None,
                  source_file: str | None = None) -> list[ValidationFlag]:
    """V-APP-01 on an already-parsed extract.  ``pdf_sha256=None`` = PDF not available (hash not checked)."""
    if extract is None:
        return [_app01("appraisal_extract.json absent: index approach and bridge dropped", loan_id, source_file)]
    if extract.status is not ReviewStatus.REVIEWED:
        return [_app01(f"appraisal extract status {extract.status.value!r} (not reviewed): index approach and bridge dropped",
                       loan_id, source_file)]
    if pdf_sha256 is not None and pdf_sha256.lower() != extract.appraisal_sha256.lower():
        return [_app01("appraisal_sha256 does not match origination/appraisal.pdf: index approach and bridge dropped",
                       loan_id, source_file)]
    return []


def load_extract(extract_path: Path | str, pdf_path: Path | str | None = None, *, loan_id: str | None = None,
                 source_file: str | None = None) -> ExtractLoad:
    """Read ``appraisal_extract.json`` and apply the V-APP-01 gate."""
    p = Path(extract_path)
    sf = source_file or p.as_posix()
    pdf_sha = None
    if pdf_path is not None and Path(pdf_path).exists():
        pdf_sha = file_sha256(Path(pdf_path))
    if not p.exists():
        return ExtractLoad(None, pdf_sha, tuple(check_extract(None, pdf_sha, loan_id=loan_id, source_file=sf)))
    try:
        ex = AppraisalExtract.model_validate(json.loads(p.read_text()))
    except (ValidationError, json.JSONDecodeError) as e:
        return ExtractLoad(None, pdf_sha, (_app01(f"appraisal_extract.json invalid: {str(e).splitlines()[0]}", loan_id, sf),))
    return ExtractLoad(ex, pdf_sha, tuple(check_extract(ex, pdf_sha, loan_id=loan_id, source_file=sf)))


RR_EGI_TOL = 0.005
"""Rent + recoveries + other income within this share of EGI: already net of vacancy (used as stated)."""


def build_origination(ex: AppraisalExtract, quantity: float | None = None) -> Origination:
    """``Origination`` from a reviewed extract (golden recipe: ``rent_and_recoveries_net = base_rent + recoveries``)."""
    rr = None
    if ex.base_rent is not None and ex.recoveries is not None:
        rr = Sourced[float](value=ex.base_rent.value + ex.recoveries.value, unit="usd",
                            prov=derived_prov("appraisal.base_rent", "appraisal.recoveries"))
        oth = ex.other_income.value if ex.other_income is not None else 0.0
        if ex.egi is not None and abs(rr.value + oth - ex.egi.value) > RR_EGI_TOL * abs(ex.egi.value):
            # rent and recoveries stated before vacancy (they do not add up to EGI): net them as EGI - other income
            rr = Sourced[float](value=ex.egi.value - oth, unit="usd", prov=derived_prov(
                "appraisal.egi", "appraisal.other_income",
                note=f"base rent + recoveries {ex.base_rent.value + ex.recoveries.value:,.0f} + other {oth:,.0f} "
                     f"!= EGI {ex.egi.value:,.0f}: stated before vacancy, so EGI - other income used"))
    return Origination(value=ex.value_as_is, date=ex.effective_date.value, noi=ex.noi, noi_basis=ex.noi_basis, cap_rate=ex.cap_rate,
                       occupancy=ex.occupancy, quantity=quantity if quantity is not None else _nra(ex), rent_and_recoveries_net=rr, base_rent=ex.base_rent,
                       recoveries=ex.recoveries, other_income=ex.other_income, egi=ex.egi, vacancy_pct=ex.vacancy_pct,
                       total_opex=ex.total_opex, discount_rate=ex.discount_rate, exit_cap_rate=ex.exit_cap_rate)


def _nra(ex: AppraisalExtract) -> float:
    """The appraisal's square feet; only a hotel's may be absent, and a hotel's quantity is its keys (given by the
    caller), so this is reached with a value."""
    if ex.nra_sf is None:
        raise ValueError("appraisal extract has no nra_sf and no unit quantity was given")
    return ex.nra_sf.value


def find_appraisal_pdf(origination: Path) -> Path | None:
    """The appraisal PDF in a loan's ``origination/`` folder: ``appraisal.pdf``, else the first ``*.pdf`` by name, else
    None.  Used by ``avm run-batch``/``value-loan`` and ``avm extract-appraisal``."""
    if (origination / "appraisal.pdf").exists():
        return origination / "appraisal.pdf"
    pdfs = sorted(origination.glob("*.pdf")) if origination.is_dir() else []
    return pdfs[0] if pdfs else None


__all__ = ["ExtractLoad", "build_origination", "check_extract", "find_appraisal_pdf", "load_extract"]
