"""Truth spec: one property per ``spec.yaml``.  Loading validates every problem at once.

The spec is the clean TRUTH.  The generator never changes it; defects are
applied to rendered documents only.  ``load_spec`` raises ``SpecError`` whose
``problems`` list has one plain-English line per problem, prefixed by the
YAML path (``rent_roll[3].area_sf: ...``).
"""

from __future__ import annotations

import string
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from avm.contracts import LineCode, NoiBasis, PropertyType, RecoveryStructure, RentBasis, RentRollRow, Section
from avm.contracts.checks import Digits5, LoanId, Quarter, SnakeCode
from avm.contracts.periods import add_months, month_end

SPEC_FILENAME = "spec.yaml"
SPEC_VERSION = 1

# Fake naming (enforced): names start with the word "Test" or "Sample"; addresses contain one of them as a word.
FAKE_WORDS = ("Test", "Sample")
_LETTERS = frozenset(string.ascii_letters)
_NAME_PUNCT = frozenset(" .,#&()'/-")
_NAME_CHARS = _LETTERS | frozenset(string.digits) | _NAME_PUNCT


def _is_word_char(c: str) -> bool:
    return c.isalnum() or c == "_"


def is_fake_name(text: str) -> bool:
    """``Test`` or ``Sample`` as a whole first word, then ASCII letters, digits, spaces and ``.,#&()'/-`` only
    (``Test Tenant 017``, ``Sample Appraisal Co.``)."""
    for word in FAKE_WORDS:
        if text.startswith(word):
            rest = text[len(word):]
            return (rest == "" or rest[0] in _NAME_PUNCT) and all(c in _NAME_CHARS for c in rest)
    return False


def has_fake_word(text: str) -> bool:
    """``Test`` or ``Sample`` somewhere as a whole word (``100 Sample Street``)."""
    for word in FAKE_WORDS:
        at = text.find(word)
        while at >= 0:
            end = at + len(word)
            if (at == 0 or not _is_word_char(text[at - 1])) and (end == len(text) or not _is_word_char(text[end])):
                return True
            at = text.find(word, at + 1)
    return False


def is_fake_place(text: str) -> bool:
    """Starts with ``Test`` or ``Sample``; ASCII-letter words separated by single spaces (``Sampleton``,
    ``Test Falls``)."""
    if not text.startswith(FAKE_WORDS):
        return False
    return all(word and all(c in _LETTERS for c in word) for word in text.split(" "))
VACANT_NAMES = {"VACANT", ""}

SUBTOTAL_CODES = {LineCode.EGI, LineCode.TOTAL_OPEX, LineCode.NOI, LineCode.NCF, LineCode.OCCUPANCY}
DEDUCTION_CODES = {LineCode.VACANCY_LOSS, LineCode.CREDIT_LOSS, LineCode.CONCESSIONS}
UNIT_TYPES_KERNEL = {PropertyType.MULTIFAMILY, PropertyType.SELF_STORAGE, PropertyType.SENIORS, PropertyType.HOTEL}
DOC_TYPES = ("rent_roll", "operations", "osar", "appraisal")


class SpecError(ValueError):
    """Spec is invalid.  ``problems`` holds one message per problem."""

    def __init__(self, source: str, problems: list[str]):
        self.source = source
        self.problems = problems
        lines = "\n".join(f"  - {p}" for p in problems)
        super().__init__(f"spec {source} has {len(problems)} problem(s):\n{lines}")


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PropertySpec(_M):
    property_name: str
    property_type: PropertyType
    subtype: str | None = None
    address: str = "100 Sample Street"
    city: str = "Sampleton"
    state: str = Field(default="ZZ", min_length=2, max_length=2)
    zip: Digits5 = "99901"
    cbsa_code: Digits5 | None = None
    nra_sf: float = Field(gt=0)
    unit_count: int | None = Field(default=None, ge=1)
    quality_score: float | None = Field(default=3, ge=1, le=5)
    year_built: int | None = None
    fiscal_year_end_month: int = Field(default=12, ge=1, le=12)
    recovery_structure: RecoveryStructure | None = None


class AnalysisSpec(_M):
    as_of: date
    as_of_label: Quarter


class LoanSpec(_M):
    servicer: SnakeCode = "testkit_servicer"
    current_balance: float | None = Field(default=None, gt=0)
    maturity_date: date | None = None
    origination_date: date | None = None
    loan_amount: float | None = Field(default=None, gt=0)


class UnitMixSpec(_M):
    unit_type: str
    units: int = Field(ge=1)
    occupied: int = Field(ge=0)
    avg_sf: float = Field(gt=0)
    in_place_monthly: float = Field(ge=0)
    market_monthly: float = Field(ge=0)


class SuiteSpec(_M):
    suite_id: LoanId
    tenant_name: str
    area_sf: float = Field(gt=0)
    rent_psf: float | None = Field(default=None, ge=0)
    rent_basis: RentBasis
    lease_start: date | None = None
    lease_exp: date | None = None
    recovery_type: RecoveryStructure | None = None
    unit_type: str | None = None
    unit_count: int | None = Field(default=None, ge=1)
    occupied_units: int | None = Field(default=None, ge=0)
    market_rent: float | None = Field(default=None, ge=0)
    escalation_pct: float | None = Field(default=None, ge=0, le=0.25)

    @property
    def is_vacant(self) -> bool:
        return self.tenant_name.strip().upper() in VACANT_NAMES

    def canonical(self) -> RentRollRow:
        """This suite as a canonical contract row."""
        data = self.model_dump(exclude_none=True)
        if self.is_vacant:
            data["tenant_name"] = "VACANT"
        return RentRollRow.model_validate(data)


class LineSpec(_M):
    code: LineCode
    label: str = Field(min_length=1)
    section: Section
    recoverable: bool | None = None


class PeriodSpec(_M):
    period_start: date | None = None  # quarters: derived from period_end when omitted
    period_end: date
    occupancy_pct: float | None = Field(default=None, ge=0, le=1)
    amounts: dict[LineCode, float]


class OperationsSpec(_M):
    lines: tuple[LineSpec, ...] = Field(min_length=1)
    quarters: tuple[PeriodSpec, ...] = Field(min_length=4)
    annual: tuple[PeriodSpec, ...] = ()


class OsarSpec(_M):
    statement_date: date
    period_start: date
    period_end: date
    occupancy_pct: float = Field(ge=0, le=1)
    dscr_noi: float | None = None
    dscr_ncf: float | None = None
    normalized: dict[LineCode, float]


class MarketRentSpec(_M):
    unit_type: str
    rent: float = Field(gt=0)
    basis: RentBasis


class AppraisalSpec(_M):
    appraiser: str = "Sample Appraisal Co (fictitious)"
    effective_date: date
    value_as_is: float = Field(gt=0)
    cap_rate: float = Field(gt=0, lt=0.25)
    discount_rate: float = Field(gt=0, lt=0.30)
    exit_cap_rate: float | None = Field(default=None, gt=0, lt=0.25)
    noi: float = Field(gt=0)
    noi_basis: NoiBasis = NoiBasis.IN_PLACE
    vacancy_pct: float = Field(ge=0, le=1)
    occupancy: float = Field(ge=0, le=1)
    market_rent: tuple[MarketRentSpec, ...] = ()


class Spec(_M):
    spec_version: int = SPEC_VERSION
    name: SnakeCode
    loan_id: LoanId | None = None
    property: PropertySpec
    analysis: AnalysisSpec
    loan: LoanSpec = LoanSpec()
    unit_mix: tuple[UnitMixSpec, ...] = ()
    rent_roll: tuple[SuiteSpec, ...] = Field(min_length=1)
    operations: OperationsSpec
    osar: OsarSpec
    appraisal: AppraisalSpec
    messiness: dict[str, str] = Field(default_factory=dict)  # per doc type level override

    @property
    def loan_key(self) -> str:
        return self.loan_id or f"tk_{self.name}"

    def line(self, code: LineCode) -> LineSpec:
        return next(ln for ln in self.operations.lines if ln.code == code)

    def quarter_periods(self) -> list[tuple[date, date, PeriodSpec]]:
        return [(q.period_start or _quarter_start(q.period_end), q.period_end, q) for q in self.operations.quarters]

    def annual_periods(self) -> list[tuple[date, date, PeriodSpec]]:
        return [(a.period_start or _year_start(a.period_end), a.period_end, a) for a in self.operations.annual]


def _quarter_start(end: date) -> date:
    first = add_months(date(end.year, end.month, 1), -2)
    return date(first.year, first.month, 1)


def _year_start(end: date) -> date:
    first = add_months(date(end.year, end.month, 1), -11)
    return date(first.year, first.month, 1)


# ---------------------------------------------------------------- loading


def _fmt_loc(loc: tuple[Any, ...]) -> str:
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        else:
            out += ("." if out else "") + str(part)
    return out or "(top level)"


def load_spec(path: str | Path) -> Spec:
    """Load and validate ``spec.yaml`` (a file or the folder holding it)."""
    p = Path(path)
    if p.is_dir():
        p = p / SPEC_FILENAME
    source = p.parent.name + "/" + p.name
    if not p.exists():
        raise SpecError(source, [f"file not found: {p.name}"])
    try:
        data = yaml.safe_load(p.read_text())
    except yaml.YAMLError as exc:
        raise SpecError(source, [f"not valid YAML: {exc}"]) from None
    return parse_spec(data, source)


def parse_spec(data: Any, source: str = "<memory>") -> Spec:
    """Validate a parsed spec document; collect every problem."""
    if not isinstance(data, dict):
        raise SpecError(source, ["the spec must be a YAML mapping (key: value pairs)"])
    try:
        spec = Spec.model_validate(data)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            msg = err["msg"]
            if err["type"] == "extra_forbidden":
                msg = "unknown key (check spelling; see docs/CORPUS.md)"
            elif err["type"] == "missing":
                msg = "required key is missing"
            problems.append(f"{_fmt_loc(err['loc'])}: {msg}")
        raise SpecError(source, problems) from None
    problems = check_semantics(spec)
    if problems:
        raise SpecError(source, problems)
    return spec


def check_semantics(spec: Spec) -> list[str]:
    """Cross-field checks: the truth itself must be clean and fake."""
    pr: list[str] = []
    prop = spec.property
    # fake names only
    if not is_fake_name(prop.property_name):
        pr.append(f"property.property_name: '{prop.property_name}' must start with 'Sample' or 'Test' (fake names only)")
    if not is_fake_place(prop.city):
        pr.append(f"property.city: '{prop.city}' must start with 'Sample' or 'Test' (fake names only)")
    if not has_fake_word(prop.address):
        pr.append(f"property.address: '{prop.address}' must contain the word 'Sample' or 'Test' (fake addresses only)")
    if not is_fake_name(spec.appraisal.appraiser):
        pr.append(f"appraisal.appraiser: '{spec.appraisal.appraiser}' must start with 'Sample' or 'Test'")

    # rent roll
    seen: dict[str, int] = {}
    for i, s in enumerate(spec.rent_roll):
        where = f"rent_roll[{i}] ({s.suite_id})"
        if s.suite_id in seen:
            pr.append(f"{where}.suite_id: duplicate of rent_roll[{seen[s.suite_id]}]; suite ids must be unique")
        seen.setdefault(s.suite_id, i)
        if not s.is_vacant and not is_fake_name(s.tenant_name):
            pr.append(f"{where}.tenant_name: '{s.tenant_name}' must look like 'Test Tenant 017' (fake names only)")
        if not s.is_vacant:
            if s.rent_psf is None:
                pr.append(f"{where}.rent_psf: required for an occupied suite")
            if s.lease_exp is None and prop.property_type not in UNIT_TYPES_KERNEL:
                pr.append(f"{where}.lease_exp: required for an occupied suite (truth must be clean)")
        if s.lease_start and s.lease_exp and s.lease_start > s.lease_exp:
            pr.append(f"{where}: lease_start is after lease_exp")
        if s.lease_exp and s.lease_exp <= spec.analysis.as_of and not s.is_vacant:
            pr.append(f"{where}.lease_exp: already expired at as_of {spec.analysis.as_of}; truth must be clean")
        if s.rent_basis == RentBasis.UNIT_MONTH and s.occupied_units is None and not s.is_vacant:
            pr.append(f"{where}.occupied_units: required with rent_basis unit_month")
        if s.rent_basis == RentBasis.KW_MONTH:
            pr.append(f"{where}.rent_basis: kw_month is not supported by the corpus generator")
    total_area = sum(s.area_sf for s in spec.rent_roll)
    if abs(total_area - prop.nra_sf) / prop.nra_sf > 0.02:
        pr.append(
            f"rent_roll: total area {total_area:,.0f} SF differs from property.nra_sf {prop.nra_sf:,.0f} by more than 2%"
        )

    # unit mix
    if prop.property_type in UNIT_TYPES_KERNEL and not spec.unit_mix:
        pr.append("unit_mix: required for multifamily, self_storage and seniors")
    for i, u in enumerate(spec.unit_mix):
        rows = [s for s in spec.rent_roll if s.unit_type == u.unit_type]
        if not rows:
            pr.append(f"unit_mix[{i}] ({u.unit_type}): no rent_roll row has this unit_type")
            continue
        units = sum(s.unit_count or 1 for s in rows)
        occ = sum((s.occupied_units if s.occupied_units is not None else (0 if s.is_vacant else 1)) for s in rows)
        if units != u.units:
            pr.append(f"unit_mix[{i}] ({u.unit_type}): units {u.units} but rent_roll has {units}")
        if occ != u.occupied:
            pr.append(f"unit_mix[{i}] ({u.unit_type}): occupied {u.occupied} but rent_roll has {occ}")
        if u.occupied > u.units:
            pr.append(f"unit_mix[{i}] ({u.unit_type}): occupied exceeds units")
    if spec.unit_mix and prop.unit_count is not None and prop.unit_count != sum(u.units for u in spec.unit_mix):
        pr.append("property.unit_count: does not equal the sum of unit_mix units")

    # operations
    ops = spec.operations
    codes = [ln.code for ln in ops.lines]
    dup_codes = sorted({c for c in codes if codes.count(c) > 1})
    for c in dup_codes:
        pr.append(f"operations.lines: line code '{c}' declared twice")
    for i, ln in enumerate(ops.lines):
        if ln.code in SUBTOTAL_CODES:
            pr.append(f"operations.lines[{i}].code: '{ln.code}' is a subtotal; the generator computes it")
        if ln.section == Section.SUBTOTAL:
            pr.append(f"operations.lines[{i}].section: use revenue, opex or capital")
        if ln.section == Section.OPEX and ln.recoverable is None:
            pr.append(f"operations.lines[{i}].recoverable: required (true/false) for opex lines")
    declared = set(codes)
    quarters = spec.quarter_periods()
    for label, periods in (("quarters", quarters), ("annual", spec.annual_periods())):
        for i, (start, end, p) in enumerate(periods):
            where = f"operations.{label}[{i}] (ending {end})"
            if end != month_end(end):
                pr.append(f"{where}.period_end: must be a month end")
            months = (end.year - start.year) * 12 + end.month - start.month + 1
            want = 3 if label == "quarters" else 12
            if months != want or start.day != 1:
                pr.append(f"{where}: must cover {want} whole months (got {start} to {end})")
            for code in p.amounts:
                if code not in declared:
                    pr.append(f"{where}.amounts.{code}: not declared in operations.lines")
            for code in declared:
                if code not in p.amounts:
                    pr.append(f"{where}.amounts.{code}: missing (every declared line needs an amount)")
            if any(v < 0 for v in p.amounts.values()):
                pr.append(f"{where}.amounts: spec amounts are entered as non-negative numbers (deduction lines too; "
                          "the canonical rows keep these signs, with deductions held as positive magnitudes)")
    for i in range(1, len(quarters)):
        if month_end(add_months(quarters[i - 1][1], 3)) != quarters[i][1]:
            pr.append(f"operations.quarters[{i}]: quarters must be consecutive and in date order")
    if quarters and quarters[-1][1] != spec.analysis.as_of:
        pr.append(f"operations.quarters: the last quarter must end on analysis.as_of ({spec.analysis.as_of}) so the T-12 is defined")
    for i, (start, end, a) in enumerate(spec.annual_periods()):
        inside = [q for q in quarters if q[0] >= start and q[1] <= end]
        if len(inside) == 4:
            for code in declared:
                qsum = sum(q[2].amounts.get(code, 0.0) for q in inside)
                if abs(qsum - a.amounts.get(code, 0.0)) > 1.0:
                    pr.append(f"operations.annual[{i}].amounts.{code}: does not tie to the sum of its quarters (truth must tie)")

    # OSAR
    for code in spec.osar.normalized:
        if code not in declared:
            pr.append(f"osar.normalized.{code}: not declared in operations.lines")
    if spec.osar.period_end < spec.osar.period_start:
        pr.append("osar: period_end before period_start")

    # appraisal
    ap = spec.appraisal
    if abs(ap.noi / ap.cap_rate - ap.value_as_is) / ap.value_as_is > 0.15:
        pr.append("appraisal: noi / cap_rate must be within 15% of value_as_is (otherwise V-APP-02 fires on clean truth)")
    if ap.effective_date > spec.analysis.as_of:
        pr.append("appraisal.effective_date: after analysis.as_of")
    for code, v in (("messiness", spec.messiness),):
        for doc, lvl in v.items():
            if doc not in DOC_TYPES:
                pr.append(f"{code}.{doc}: unknown document type; use one of {', '.join(DOC_TYPES)}")
            if not isinstance(lvl, str):
                pr.append(f"{code}.{doc}: level must be a name such as clean, light or heavy")
    return pr


__all__ = [
    "AppraisalSpec", "DEDUCTION_CODES", "DOC_TYPES", "FAKE_WORDS", "LineSpec", "OperationsSpec",
    "OsarSpec", "PeriodSpec", "PropertySpec", "SPEC_FILENAME", "Spec", "SpecError", "SuiteSpec", "SUBTOTAL_CODES",
    "UNIT_TYPES_KERNEL", "UnitMixSpec", "check_semantics", "has_fake_word", "is_fake_name", "is_fake_place",
    "load_spec", "parse_spec",
]  # fmt: skip
