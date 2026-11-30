"""``build_engine_input`` (A.3 step e): canonical tables + property + extract + resolved
assumptions + NCREIF series + overrides -> frozen ``EngineInput`` and its input flags.

Assumptions and the NCREIF series arrive already resolved (WP4).  Input
rules (D.1) run on the assembled context; their flags become
``EngineInput.input_flags`` and drive the confidence deductions (B.11).
Approach-scoped fails drop that approach's inputs: V-APP-01/02 remove
``origination`` (index + bridge), V-IN-30 removes ``ncreif``.  Loan-level
fails are returned for the caller to mark the loan ``FAILED_INPUT``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Sequence

from avm.contracts.files import tenant_key
from avm.contracts.enums import MarketRentSource
from avm.contracts.inputs import BasisFlag
from avm.contracts import (
    AssumptionUnit,
    RentSchedule,
    RentStep,
    Section,
    TenantTerms,
    DEFAULT_WEIGHTS,
    AppraisalExtract,
    Approach,
    Assumptions,
    CapitalItem,
    ConfidenceDeduction,
    Config,
    DocType,
    EngineInput,
    FieldCatalog,
    Grid,
    HotelInputs,
    IndexSeries,
    Kernel,
    LineCode,
    LoanFacts,
    LoanRow,
    Manifest,
    OsarExtract,
    PropertyFacts,
    PropertyType,
    PropertyYaml,
    Provenance,
    RecoveryCalibration,
    RecoverySource,
    RecoveryStructure,
    ReviewStatus,
    Severity,
    SourceType,
    ValidationFlag,
    analysis_start_for,
    quarter_of,
)
from avm.ingest.appraisal import ExtractLoad, build_origination
from avm.ingest.calibration import (
    EFF_MAX,
    apply_history,
    calibrate,
    calibrate_history,
    calibration_warnings,
    history_gross_warnings,
    history_warnings,
    power_efficiency,
    proxy_pool_lines,
    tax_pass_through,
    taxes_in_pool,
    utility_efficiency,
    zero_efficiency_rule,
)
from avm.ingest.operations import (
    LineOptions,
    apply_recoverable_defaults,
    base_period_model,
    build_income_lines,
    build_opex_lines,
    osar_normalized,
    repair_statement,
    cap_t12,
    latest_t12,
    select_base_period,
    trailing_12,
)
from avm.ingest.hotel import CAPITAL_LINE_CODES, HOTEL_UNIT_TYPE, build_hotel, hotel_assumptions
from avm.ingest.osar import extract_rows
from avm.ingest.overrides import OverrideSet, Parts, apply_overrides, validate_overrides
from avm.ingest.rent_roll import (UNIT_MARKET_RENT_MONTHLY_BOUNDS, UnitMixResult, _combined, apply_schedule, step_months,
                                  build_cohorts, build_unit_mix, physical_occupancy, quantity_basis, suite_rows,
                                  unit_type_of)
from avm.ingest.standardizer import NeedsMapping, StandardizedTable
from avm.ingest.type_facts import REGISTERED_TYPES, TYPE_FACTS, TypeFacts
from avm.validation import InputContext, run_input


class AssemblyError(RuntimeError):
    """The inputs are too incomplete to build an ``EngineInput`` (loan ``FAILED_INPUT`` / ``NEEDS_MAPPING``)."""

    def __init__(self, message: str, flags: list[ValidationFlag]):
        super().__init__(message)
        self.flags = flags


@dataclass(frozen=True)
class _Tables:
    rent_roll: StandardizedTable | None
    operations: StandardizedTable | None
    osar: StandardizedTable | None
    std_flags: list[ValidationFlag]
    needs_mapping: bool


def _tables(tables: Mapping[Any, StandardizedTable | NeedsMapping | None]) -> _Tables:
    got: dict[DocType, StandardizedTable | None] = {}
    flags: list[ValidationFlag] = []
    needs = False
    for k, t in (tables or {}).items():
        dt = DocType(k)
        if t is None:
            continue
        flags.extend(t.flags)
        if isinstance(t, NeedsMapping):
            needs = True
            continue
        got[dt] = t
    return _Tables(got.get(DocType.RENT_ROLL), got.get(DocType.OPERATIONS), got.get(DocType.OSAR), flags, needs)


def property_facts(py: PropertyYaml, cbsa_code: str | None = None) -> PropertyFacts:
    return PropertyFacts(property_name=py.property_name, address=py.address, city=py.city, state=py.state, zip=py.zip,
                         cbsa_code=cbsa_code or py.cbsa_code, property_type=py.property_type, subtype=py.subtype,
                         quality_score=py.quality_score if py.quality_score is not None else 3.0, nra_sf=py.nra_sf,
                         unit_count=py.unit_count, critical_kw=py.critical_kw, anchor_owned_sf=py.anchor_owned_sf or 0.0,
                         year_built=py.year_built, year_renovated=py.year_renovated, fiscal_year_end_month=py.fiscal_year_end_month)


ROLL_AREA_MAX_EXCESS = 0.10
"""The most the rent roll's total area may exceed the NRA and still be taken as the NRA (V-IN-08's fail tier)."""


def effective_nra(prop: PropertyFacts, rr_rows: list[Any], *, unit_kernel: bool, basis: str) -> PropertyFacts:
    """The NRA the model runs on: the property's NRA, or the rent roll's total area when the roll lists more.

    Occupancy is occupied rent-roll area over NRA, so an NRA below the roll's own total (an appraisal measuring the
    building without its basement or storage, say) overstates occupancy and leaves vacant roll area outside the
    building (2026-11-21, user: "fix problems 1 and 2 for the whole app").  The roll's area is then the building.
    Not for malls, whose NRA leaves out anchor-owned area the roll may list on purpose (mall type check), nor for
    unit kernels or a data center run on kW.  V-IN-08 still compares the roll with property.yaml's NRA.

    Only within ``ROLL_AREA_MAX_EXCESS`` (10%) of the NRA (2026-11-22, code review): a roll listing far more area is
    more likely misread (land area on ground leases, duplicated rows) than a truer building, so the NRA stays and
    V-IN-08 fails."""
    if unit_kernel or basis != "sf" or prop.property_type is PropertyType.MALL or not prop.nra_sf:
        return prop
    area = float(sum(r.area_sf or 0.0 for r in rr_rows))
    if area <= prop.nra_sf * (1 + 1e-9) or area > prop.nra_sf * (1 + ROLL_AREA_MAX_EXCESS):
        return prop
    return prop.model_copy(update={"nra_sf": area})


def apply_confidence(flags: list[ValidationFlag], deductions: tuple[ConfidenceDeduction, ...]
                     ) -> tuple[dict[Approach, float], tuple[ConfidenceDeduction, ...]]:
    """Start at 1 and subtract each configured deduction once per triggering flag code (B.11)."""
    conf = {Approach.DCF: 1.0, Approach.CAP: 1.0, Approach.INDEX: 1.0}
    codes = {f.rule_code for f in flags}
    used = []
    for d in deductions:
        if d.flag_code in codes:
            conf[d.approach] = max(0.0, conf[d.approach] - d.deduction)
            used.append(d)
    return conf, tuple(used)


def _unit_market_bounds(catalog: FieldCatalog | None) -> tuple[float, float]:
    """The monthly bounds for a unit-kernel market rent: the catalog's ``bounds_by_unit`` usd_unit_month when it has one,
    else ``UNIT_MARKET_RENT_MONTHLY_BOUNDS``.  The entry's generic ``bounds`` (another unit's range) are not used
    (2026-11-25 review)."""
    entry = catalog.fields.get("market_rent") if catalog is not None else None
    b = entry.bounds_by_unit.get(AssumptionUnit.USD_UNIT_MONTH) if entry is not None else None
    return (float(b[0]), float(b[1])) if b is not None else UNIT_MARKET_RENT_MONTHLY_BOUNDS


def _roll_covered(flag: BasisFlag, mix) -> bool:
    """A V-IN-51..53 message about a unit type whose multifamily market rent is the rent roll's: the index is not used
    there, so the message does not apply and the loan's hash does not move with the toggle (plan 3.9, P4).  Matched on
    the structured unit type the flag carries, never on its text (2026-11-25 review)."""
    if mix is None or not flag.unit:
        return False
    return mix.market_source.get(flag.unit) == MarketRentSource.RENT_ROLL_MARKET.value


def build_engine_input(
    loan_row: LoanRow,
    tables: Mapping[Any, StandardizedTable | NeedsMapping | None],
    property_yaml: PropertyYaml | None,
    extract: AppraisalExtract | ExtractLoad | None,
    assumptions: Assumptions,
    series: IndexSeries | None,
    overrides: OverrideSet | list[dict] | None,
    cfg: Config,
    *,
    as_of: date | None = None,
    manifest: Manifest | None = None,
    catalog: FieldCatalog | None = None,
    pdf_sha256: str | None = None,
    cbsa_code: str | None = None,
    type_facts: TypeFacts | None = None,
    registered_types: frozenset[str] | None = None,
    unresolved_fields: tuple[str, ...] = (),
    market_rent_source: dict[str, str] | None = None,
    rent_roll_date: date | None = None,
    osar_extract: OsarExtract | None = None,
    property_source: str | None = None,
    appraisal_mla: Sequence[Mapping[str, Any]] = (),
    rent_schedule: RentSchedule | None = None,
    market_indexed: Mapping[str, tuple[float, Any]] | None = None,
    market_basis_flags: Sequence[BasisFlag] = (),
    leasing_profiles: Mapping[str, Any] | None = None,
    leasing_suite_profiles: Mapping[str, str] | None = None,
    hotel: HotelInputs | None = None,
) -> tuple[EngineInput, list[ValidationFlag]]:
    """Assemble the ``EngineInput`` (golden recipe: tests/golden/office_001/NOTES.md).

    ``hotel`` (2026-11-27): a hotel's inputs (``batches/{batch}/hotel/{loan_id}.json``).  A hotel is assembled from
    them alone (``avm.ingest.hotel``): no rent roll, suites, cohorts, tenants or rent-roll unit mix; without them the
    loan fails V-IN-60 and is not valued.  Not read for any other property type.

    ``leasing_profiles`` / ``leasing_suite_profiles`` (2026-11-26, ``leasing_terms_from_appraisal`` on): the appraisal
    leasing parameter sets and the suite -> profile match; ``None`` (toggle off) changes nothing.
    """
    loan_id = loan_row.loan_id
    if leasing_profiles:
        assumptions = assumptions.model_copy(update={"leasing_profiles": dict(leasing_profiles)})
    as_of = as_of or loan_row.as_of or (manifest.as_of if manifest is not None else None)
    if as_of is None:
        raise ValueError("as_of required (loans.csv, manifest or keyword)")
    tb = _tables(tables)
    if property_yaml is None:
        raise AssemblyError("property.yaml missing", [ValidationFlag(rule_code="V-IN-04", severity=Severity.FAIL,
                                                                     message="property.yaml missing", loan_id=loan_id)])
    pt = property_yaml.property_type
    facts = type_facts or TYPE_FACTS.get(pt)
    if facts is None:
        raise AssemblyError(f"no type facts for {pt}", [ValidationFlag(rule_code="V-IN-04", severity=Severity.FAIL,
                                                                     message=f"property_type {pt.value!r} not registered", loan_id=loan_id)])
    hotel_mode = pt is PropertyType.HOTEL
    if hotel_mode:
        # a hotel has no index approach (weight 0, user 2026-11-27): a series on file for the NCREIF Hotel type is not
        # used, so its gaps are not a failed approach (V-IN-30) either (2026-11-28, hotel test)
        series = None
    if not hotel_mode and (tb.rent_roll is None or not tb.rent_roll.rows):
        flags = list(tb.std_flags)
        if not any(f.rule_code in ("V-IN-02", "V-IN-03", "V-IN-07") for f in flags):
            flags.append(ValidationFlag(rule_code="V-IN-01", severity=Severity.FAIL, message="rent roll missing", loan_id=loan_id))
        raise AssemblyError("rent roll missing or not standardized", flags)

    settings = cfg.settings()
    if manifest is not None:
        settings = settings.model_copy(update={"frequency": manifest.frequency, "hold_years": manifest.hold_years,
                                               "discount_timing": manifest.discount_timing,
                                               "recoveries_t12_ratio": manifest.recoveries_t12_ratio,
                                               "cap_noi_source": manifest.cap_noi_source or settings.cap_noi_source})
    if hotel_mode:
        # Industry standard (USALI / hospitality appraisal & CREFC): hotel going-in and exit cap rates apply to
        # Hotel NOI after deducting the FF&E / replacement reserve (EBITDA less FF&E reserve). Setting this on
        # EngineInput.settings keeps Python Direct Cap, DCF reversion, validation rules, and Excel in.cap_net_res in parity.
        settings = settings.model_copy(update={"cap_noi_net_of_reserves": True})
    a_start = analysis_start_for(as_of)
    grid = Grid.build(settings.frequency, settings.hold_years, a_start)
    unit_kernel = facts.kernel is Kernel.UNIT
    prop = property_facts(property_yaml, cbsa_code)

    # ---- rent roll (a hotel has none: rows found beside a hotel are not used, V-IN-61 warns)
    rr_rows = [] if hotel_mode else list(tb.rent_roll.rows)
    rr_provs = () if hotel_mode else tb.rent_roll.row_provs
    rr_source = None if hotel_mode else tb.rent_roll.source_file
    hotel_warnings: list[tuple[str, str, str, float | None, float | None]] = []
    if hotel_mode and tb.rent_roll is not None and tb.rent_roll.rows:
        hotel_warnings.append(("V-IN-61", "warn", f"{len(tb.rent_roll.rows)} rent roll row(s) on file are not used: a "
                               "hotel has no tenants, leases, tenant improvements or leasing commissions", None, None))
    # printed rent schedules (2026-11-23): extended expiries, a cohort per scheduled suite carrying its steps
    sched = apply_schedule(rr_rows, None if unit_kernel else rent_schedule, as_of)
    rr_rows = list(sched.rows)
    sched_warnings = [("V-IN-48", "warn", w, None, None) for w in sched.warnings]
    rr_occ = physical_occupancy(rr_rows, unit_kernel, started_by=as_of)  # a lease not started yet is vacant today
    suites = suite_rows(rr_rows, rr_provs, as_of, grid, facts, assumptions, leased=not unit_kernel,
                        scheduled=frozenset(sched.rent_steps))
    basis = quantity_basis(rr_rows, property_yaml.critical_kw, property_yaml.property_type)
    cohorts = () if unit_kernel else build_cohorts(rr_rows, as_of, grid, facts, assumptions, basis, sched.rent_steps,
                                                   suite_profiles=leasing_suite_profiles if leasing_profiles else None)
    rec_sched_warnings = [("V-IN-48", "warn", w, None, None) for w in sched.recovery_warnings]
    tenants_all = tenant_terms(suites, cohorts, sched.recovery_steps, grid, rec_sched_warnings)
    prop = effective_nra(prop, rr_rows, unit_kernel=unit_kernel, basis=basis)

    # ---- operations / base period
    raw_ops = tb.operations.rows if tb.operations else ()
    ops_rows = apply_recoverable_defaults(raw_ops, pt, catalog) if tb.operations else ()
    ops_provs = tb.operations.row_provs if tb.operations else ()
    raw_osar = tb.osar.rows if tb.osar else ()
    osar_rows = apply_recoverable_defaults(raw_osar, pt, catalog) if tb.osar else ()
    osar_provs = tb.osar.row_provs if tb.osar else ()
    if tb.osar is None and osar_extract is not None:  # reviewed PDF OSAR (C.8b); unreviewed -> nothing (V-IN-28)
        x_rows, osar_provs = extract_rows(osar_extract)
        raw_osar = x_rows
        osar_rows = apply_recoverable_defaults(x_rows, pt, catalog)
    ex_obj = extract.extract if isinstance(extract, ExtractLoad) else extract
    if isinstance(extract, ExtractLoad) and pdf_sha256 is None:
        pdf_sha256 = extract.pdf_sha256
    reviewed = ex_obj is not None and ex_obj.status is ReviewStatus.REVIEWED and (
        pdf_sha256 is None or pdf_sha256.lower() == ex_obj.appraisal_sha256.lower())
    sel = select_base_period(ops_rows, ops_provs, osar_rows, osar_provs, ex_obj if reviewed else None, as_of)
    if sel is None:
        msg = "operations statement and OSAR both absent"
        if ops_rows or osar_rows:  # present but every period is too old (or too short) for a trailing 12 months
            last = max(r.period_end for r in (*ops_rows, *osar_rows))
            msg = (f"operating statement present but no trailing 12 months ends within 12 months of as_of {as_of} "
                   f"(latest period ends {last}); a current statement is needed")
        raise AssemblyError("no base period (operations, OSAR and appraisal all unavailable)", tb.std_flags + [ValidationFlag(
            rule_code="V-IN-01", severity=Severity.FAIL, message=msg, loan_id=loan_id)])
    # lump-sum statements made explicit (total_opex-only -> one line; fee split out of a lump with no fee line): V-IN-45
    sel, repairs = repair_statement(sel, assumptions.mgmt_fee_pct.value if assumptions.mgmt_fee_pct is not None else 0.0)
    stmt_occ = sel.occupancy
    hb = None
    if hotel_mode:
        # the hotel's unit row, room-night occupancy and checks from the hotel section; a missing input stops here
        hb = build_hotel(hotel, sel, property_yaml, source_file=f"batches/{manifest.as_of_label}/hotel/{loan_id}.json"
                         if manifest is not None else None)
        if hb.row is None:
            fl = [ValidationFlag(rule_code="V-IN-60", severity=Severity.FAIL, message=f"hotel: {m}", loan_id=loan_id,
                                 field="hotel") for m in hb.missing]
            fl += [ValidationFlag(rule_code=c, severity=Severity(sv), message=f"hotel: {m}", loan_id=loan_id,
                                  field="hotel", observed=o, threshold=t) for c, sv, m, o, t in hb.warnings
                   if sv == "fail"]
            raise AssemblyError("hotel inputs missing or unusable: not valued", tb.std_flags + fl)
        hotel_warnings.extend(hb.warnings)
        # the loan's own overrides are applied further down: a rate the loan overrides is not a house-wide value the
        # hotel runs on, so it is not flagged V-IN-65 and the occupancy is not held (2026-11-28, hotel test)
        ov_early = overrides if isinstance(overrides, OverrideSet) else (
            validate_overrides(overrides, as_of, loan_id=loan_id) if overrides else OverrideSet((), ()))
        overridden = frozenset(e.field.split(".", 1)[1] for e in ov_early.entries
                               if e.field.startswith("assumptions.") and e.field.count(".") == 1)
        assumptions, more = hotel_assumptions(assumptions, hb, overridden=overridden)
        hotel_warnings.extend(more)
        stmt_occ = rr_occ = hb.occupancy  # room-night occupancy, never a lease or statement-carrier occupancy
        prop = prop.model_copy(update={"unit_count": hb.keys})
    if stmt_occ is None and not unit_kernel:
        stmt_occ_rr = (physical_occupancy(rr_rows, False, sel.start) + physical_occupancy(rr_rows, False, sel.end)) / 2.0
    else:
        stmt_occ_rr = None
    occ_hist = stmt_occ if stmt_occ is not None else (stmt_occ_rr if stmt_occ_rr is not None else rr_occ)
    base_period = base_period_model(sel, occ_hist if stmt_occ is not None else rr_occ, prop.fiscal_year_end_month)
    base_period = base_period.model_copy(update=_reported_recoveries(sel, pt))
    stmt_warnings = [("V-IN-45", "warn", n, None, None) for n in (*sel.notes, *repairs)]
    if sel.occ_zero:  # a reported 0 is missing, never a divisor
        stmt_warnings.append(("V-IN-45", "warn", f"statement occupancy reported as 0: treated as missing; occupancy {occ_hist:.1%} "
                              f"from the rent roll", 0.0, None))

    # ---- recovery calibration
    structure = property_yaml.recovery_structure or facts.recovery_structure_default
    structure_basis = "property_yaml" if property_yaml.recovery_structure else "type_default"
    mla_structures = appraisal_market_structures(appraisal_mla)
    if not property_yaml.recovery_structure and not unit_kernel:
        # the evidence before the type default (2026-11-23, user: "not every property uses a base stop structure"):
        # the in-place leases as the rent roll prints them, else the appraisal's market leasing assumption of the
        # largest unit type; the operating history still wins below when it identifies the structure
        rr_struct = _not_fsg(rent_roll_structure(rr_rows, ut_of=lambda r: unit_type_of(r, facts)), structure)
        app_struct = _largest_type_structure(mla_structures, cohorts)
        if rr_struct is not None:
            structure, structure_basis = rr_struct, "rent_roll"
        elif app_struct is not None:
            structure, structure_basis = app_struct, "appraisal"
    if unit_kernel:
        structure, structure_basis = RecoveryStructure.OTHER_INCOME, "unit_kernel"
    power = pt is PropertyType.DATA_CENTER
    osar_sel = None
    if osar_rows:
        osar_sel = osar_normalized(osar_rows, osar_provs) or trailing_12(osar_rows, osar_provs, as_of)
    base_excl: tuple[LineCode, ...] = (LineCode.POWER,) if power else ()
    stmt_sel = sel if sel.source.value != "appraisal" else None
    # taxes billed net, on their own, when the statement prints tax recoveries as their own line (2026-11-23); a
    # property.yaml gross / none is the user's word: no pass-through (history_gross_warnings flags the recoveries)
    stated_none = property_yaml.recovery_structure in (RecoveryStructure.GROSS, RecoveryStructure.NONE)
    tax_pt = None if unit_kernel or stated_none else tax_pass_through(stmt_sel, occ_hist, structure, NET_EVIDENCE_EFF)
    tax_r = stmt_sel.tax_reimbursements() if stmt_sel is not None else None
    tax_out = tax_pt is None and tax_r is not None and not taxes_in_pool(stmt_sel)
    excl = base_excl + ((LineCode.REAL_ESTATE_TAXES,) if tax_pt else ())

    def _cal(ex: tuple[LineCode, ...], less: float):
        return calibrate(structure, statement=stmt_sel, statement_occ=occ_hist,
                         osar=osar_sel, osar_occ=osar_sel.occupancy if osar_sel else None,
                         extract=ex_obj if reviewed else None, admin_default=facts.recovery_efficiency_default,
                         exclude_codes=ex, pass_through_reimb=less)

    # tax recoveries count only against a pool that has the taxes in it (review)
    cal = _cal(excl, tax_pt[1] if tax_pt else (tax_r if tax_out else 0.0))
    if tax_pt and cal.pass_through_reimb <= 0:
        tax_pt, excl = None, base_excl  # calibrated off another source: taxes stay in the pool
        cal = _cal(excl, 0.0)
    net_evidence = cal.raw is not None and cal.raw >= NET_EVIDENCE_EFF
    if net_evidence and cal.raw > EFF_MAX and stmt_sel is not None and cal.occ_hist:
        # above the cap the pool may just be too narrow: net only if the widest pool (every fixed line) is recovered
        wide = stmt_sel.total_opex_ex_fee(excl)
        net_evidence = wide > 0 and (cal.reimb_hist or 0.0) / (wide * cal.occ_hist) >= NET_EVIDENCE_EFF
    if (structure_basis == "type_default" and structure is RecoveryStructure.BASE_YEAR and net_evidence
            and cal.source in (RecoverySource.OPERATING_STATEMENT, RecoverySource.OSAR)):
        # tenants paid (nearly) their whole share of the pool: no stop is visible, so the leases recover net (Frisco
        # review, 2026-11-23: a base-year default kept on a building that recovers 100% burns off at every rollover)
        structure, structure_basis = RecoveryStructure.NET, "statement"
    rec_kwargs: dict[str, Any] = {}
    if unit_kernel:
        eu = utility_efficiency(sel, occ_hist)
        rec_kwargs["eff_util"] = eu
        source = RecoverySource.OPERATING_STATEMENT if eu is not None else RecoverySource.ADMIN_DEFAULT
    else:
        source = cal.source
    if power:
        rec_kwargs.update(power_pass_through=True, eff_power=power_efficiency(sel), power_markup=0.0)
    rec_warnings = calibration_warnings(cal, structure, ex_obj if reviewed else None)
    if cal.raw is not None and cal.raw > EFF_MAX and cal.rec_opex_hist and cal.occ_hist:
        rec_warnings.append(("V-IN-24", "warn",
                             f"reimbursements {cal.reimb_hist or 0:,.0f} are {cal.raw:.0%} of the recoverable pool "
                             f"{cal.rec_opex_hist:,.0f} x occupancy {cal.occ_hist:.1%} (capped at {EFF_MAX:.0%}): the "
                             "pool is too narrow (lines tenants pay are not marked recoverable) or the reimbursements "
                             "include charges outside it", cal.raw, EFF_MAX))
    # total-expense ratio tier: one ratio on the total-expense pool under the stated structure (base_year keeps the
    # implied B.5 stop RecOpex_base x (1 - eff) and its reset at rollover); no fitted stop, no gross-up
    proxy = cal.source is RecoverySource.TOTAL_EXPENSE_RATIO
    if tax_pt and not taxes_in_pool(stmt_sel):
        rec_warnings.append(("V-IN-24", "warn", "taxes not flagged recoverable on the statement, but it prints tax "
                             f"recoveries ({tax_pt[1]:,.0f}): taxes are recovered on their own", None, None))
    if tax_out:
        rec_warnings.append(("V-IN-24", "warn", f"tax recoveries {tax_r:,.0f} left out of the calibration: taxes are "
                             "not in the recoverable pool", None, None))
    if tax_pt:
        rec_kwargs["pass_through"] = {LineCode.REAL_ESTATE_TAXES.value: tax_pt[0]}
        if tax_pt[2] > EFF_MAX:
            rec_warnings.append(("V-IN-24", "warn", f"tax recoveries {tax_pt[1]:,.0f} are {tax_pt[2]:.0%} of taxes x "
                                 f"occupancy (capped at {EFF_MAX:.0%})", tax_pt[2], EFF_MAX))
    recovery = RecoveryCalibration(structure=structure, efficiency=cal.efficiency, source=source,
                                   reimb_hist=cal.reimb_hist, rec_opex_hist=cal.rec_opex_hist, occ_hist=cal.occ_hist, prov=cal.prov,
                                   **rec_kwargs)
    # history calibration (I1, avm.calibration.recovery): structure, efficiency and base-year stop from the
    # operating history (actuals, else OSAR normalized), the appraisal's stated stop as fallback.  When it
    # cannot identify the structure the B.5 source chain above stands.  Not on the total-expense ratio tier:
    # the history pool is line-level, the engine pool there is total expenses.
    hist = None
    if not unit_kernel and not proxy:
        hist = calibrate_history(loan_id, list(ops_rows) or list(osar_rows), nra_sf=prop.nra_sf, structure_hint=structure,
                                 fiscal_year_end_month=prop.fiscal_year_end_month, extract=ex_obj if reviewed else None,
                                 rent_roll=rr_rows, settings=cfg.recovery_calibration, exclude_codes=excl)
        recovery = apply_history(recovery, hist, prop.nra_sf)
        if recovery.calibration_method is not None:  # the history identified the structure: it wins
            structure_basis = "history"
    opex_years, occ_years = _opex_by_year(ops_rows or osar_rows)
    recovery = recovery.model_copy(update={"structure_basis": structure_basis, "opex_by_year": opex_years,
                                           "occupancy_by_year": occ_years})
    if not unit_kernel:
        # property.yaml sets the building's structure; rolled space by unit type still follows the evidence.  When the
        # operating history identified the building's structure, the rent roll's per-type majority does not overrule it
        ms, msb = market_structures(rr_rows, mla_structures, cohorts, RecoveryStructure(recovery.structure),
                                    ut_of=lambda r: unit_type_of(r, facts), use_rent_roll=structure_basis != "history")
        recovery = recovery.model_copy(update={"market_structure": ms, "market_structure_basis": msb})
    # base_year with efficiency 0 and no fitted stop: b = 0, so no cost growth is recovered (every tier)
    recovery, zero_warnings = zero_efficiency_rule(recovery)
    rec_warnings = rec_warnings + zero_warnings

    opts = LineOptions(pt, facts.kernel, power_pass_through=power)
    opex_lines = build_opex_lines(sel, assumptions, a_start, opts)
    opex_lines = _with_recoverable_basis(opex_lines, sel, raw_osar if sel.from_osar else raw_ops)
    if hotel_mode:  # the FF&E reserve and other capital lines are never an expense: the model's reserve line is the one
        opex_lines = tuple(ln for ln in opex_lines if ln.code not in CAPITAL_LINE_CODES)
    if proxy:
        opex_lines = tuple(ln.model_copy(update={"recoverable_basis": "total_expense_ratio"})
                           if ln.pct_of_egi is None else ln for ln in proxy_pool_lines(opex_lines, power))
    income_lines = build_income_lines(sel, assumptions, a_start)
    if settings.recoveries_t12_ratio and not unit_kernel:
        # run setting (2026-11-23, user): recoveries at the trailing-12 ratio instead of the modeled structure
        t12r = t12_ratio_recovery(stmt_sel or latest_t12(ops_rows, ops_provs, as_of) or (
            latest_t12(osar_rows, osar_provs, as_of) if osar_rows else None), occ_hist, base_excl, rec_kwargs)
        if t12r is not None:
            recovery, opex_lines, rec_warnings = t12r[0], proxy_pool_lines(opex_lines, power), t12r[1]
            opex_lines = tuple(ln.model_copy(update={"recoverable_basis": "t12_ratio"}) if ln.pct_of_egi is None else ln
                               for ln in opex_lines)
            hist = None
        else:
            rec_warnings = rec_warnings + [("V-IN-24", "warn", "recoveries at the trailing-12 ratio asked for, but no "
                                            "operating statement gives expenses and occupancy for 12 months: modeled "
                                            "recoveries used",
                                            None, None)]

    # ---- capital, origination, weights, loan
    psrc = property_source or f"properties/{loan_id}/property.yaml"
    cap_items = tuple(CapitalItem(date=c.date, amount=c.amount, description=c.description,
                                  prov=Provenance(source_type=SourceType.PROPERTY_YAML, source_file=psrc, locator=f"capital_items[{i}]"))
                      for i, c in enumerate(property_yaml.capital_items))
    origination = None
    if reviewed and ex_obj is not None:
        origination = build_origination(ex_obj, quantity=float(prop.unit_count) if unit_kernel and prop.unit_count else None)
    weights = dict(cfg.weights.get(pt, DEFAULT_WEIGHTS[pt]))
    orig_amt = property_yaml.origination.loan_amount if property_yaml.origination is not None else None
    loan = LoanFacts(servicer=loan_row.servicer, current_balance=loan_row.current_balance, maturity_date=loan_row.maturity_date,
                     origination_loan_amount=orig_amt)

    # ---- overrides
    if overrides is None or isinstance(overrides, OverrideSet):
        ovs = overrides or OverrideSet((), ())
    else:
        ovs = validate_overrides(overrides, as_of, loan_id=loan_id)
    parts = apply_overrides(Parts(assumptions, opex_lines, weights, cap_items, recovery), ovs)
    # unit kernels: market rent has no override layer (user, 2026-11-25; storage and seniors as multifamily, V-IN-54), so
    # the mix is built from the library's assumptions before overrides.  Other overrides still reach the engine.
    rr_date = rent_roll_date or loan_row.rent_roll_date
    if hotel_mode:  # the one hotel row, from the hotel section: never the rent-roll unit mix
        mix = UnitMixResult((hb.row,), {}, (), {})
    else:
        mix = build_unit_mix(rr_rows, facts, assumptions, rent_roll_date=rr_date,
                             market_bounds=_unit_market_bounds(catalog), indexed=market_indexed) if unit_kernel else None
    # indexed appraisal market rent (plan 3.6, P3-P4): a leased type's basis survives only while its figure is still the
    # indexed one (an override replaces it); a unit kernel's basis is what the unit mix used.  Written only when used.
    leased_basis = {u: b for u, b in assumptions.market_rent_basis.items()
                    if u in parts.assumptions.unit_types and parts.assumptions.unit_types[u].market_rent is not None
                    and parts.assumptions.unit_types[u].market_rent.prov.resolution_level == MarketRentSource.APPRAISAL_INDEXED.value}
    basis_all = {**leased_basis, **(mix.basis if mix is not None else {})}
    if basis_all != dict(parts.assumptions.market_rent_basis):
        parts.assumptions = parts.assumptions.model_copy(update={"market_rent_basis": basis_all})
    mr_source = dict(market_rent_source or {})
    if mix is not None:
        for u, s in mix.market_source.items():
            mr_source.setdefault(u, s)
    mr_warnings = [w for _, w in mix.market_warnings] if mix is not None else []
    if parts.recovery.structure_basis == "t12_ratio":
        # recoveries are the T-12 ratio (run setting): no tenant build, so the recovery schedules' notes are moot
        if rec_sched_warnings:
            rec_sched_warnings = [("V-IN-48", "warn", "schedule: printed recovery schedules not used: recoveries from "
                                   "the T-12 recovery ratio (run setting)", None, None)]
    elif parts.recovery.pass_through and any(t.recovery_steps for t in tenants_all):
        # taxes recovered on their own already bill every tenant's share: a printed recovery schedule (which prints the
        # tax charge too) would count it twice, so those tenants keep their computed recoveries (2026-11-23)
        rec_sched_warnings = []
        for t in tenants_all:
            if t.recovery_steps:
                rec_sched_warnings.append(("V-IN-48", "warn", f"schedule: tenant {t.tenant}'s printed recovery charges not "
                                       f"used: {', '.join(parts.recovery.pass_through)} are recovered on their own "
                                       "line; recoveries computed as usual", None, None))
        tenants_all = tuple(t.model_copy(update={"recovery_steps": ()}) for t in tenants_all)

    cap_noi = cap_t12(ops_rows, ops_provs, osar_rows, osar_provs, sel, as_of, source=settings.cap_noi_source)
    if hotel_mode and (sel.from_osar or (cap_noi is not None and cap_noi.source == "osar")):
        # the package's statement is restated before the reserve at import; an OSAR's NOI is the servicer's and is not
        hotel_warnings.append(("V-IN-64", "warn", "the NOI the direct cap capitalises is the OSAR's, which is not "
                               "restated: check it is before the FF&E reserve, so the reserve is not deducted twice",
                               cap_noi.noi if cap_noi is not None else None, None))

    # ---- input rules
    ctx = InputContext(
        loan_id=loan_id, as_of=as_of, hold_years=settings.hold_years,
        has_rent_roll=None if hotel_mode else True, has_operations=tb.operations is not None and bool(tb.operations.rows),
        has_osar=(tb.osar is not None and bool(tb.osar.rows)) or (osar_extract is not None and osar_extract.status is ReviewStatus.REVIEWED),
        standardization_flags=list(tb.std_flags),
        mappings_used=[t.mapping for t in ((None if hotel_mode else tb.rent_roll), tb.operations, tb.osar)
                       if t is not None],
        property_yaml=property_yaml, property_yaml_present=True, registered_types=registered_types or REGISTERED_TYPES,
        cbsa_code=prop.cbsa_code, kernel=facts.kernel.value,
        rent_roll=rr_rows, rent_roll_locators=[p.locator for p in rr_provs], rent_roll_source=rr_source,
        rent_roll_date=rent_roll_date or loan_row.rent_roll_date, nra=property_yaml.nra_sf,
        nra_from_rent_roll=bool(prop.nra_sf and property_yaml.nra_sf and prop.nra_sf != property_yaml.nra_sf),
        operations=list(ops_rows), operations_source=tb.operations.source_file if tb.operations else None,
        base_period=base_period, statement_occupancy=stmt_occ, rent_roll_occupancy=rr_occ, opex_lines=list(parts.opex_lines),
        quantity=float(prop.unit_count) if unit_kernel and prop.unit_count else prop.nra_sf,
        recovery=parts.recovery, recovery_structure=parts.recovery.structure.value, osar_extract=osar_extract,
        recovery_warnings=sched_warnings + rec_sched_warnings + stmt_warnings + rec_warnings + history_gross_warnings(hist, structure) + history_warnings(hist),
        assumptions=parts.assumptions, catalog=catalog, unresolved_fields=list(unresolved_fields), market_rent_source=mr_source,
        # a hotel has no index approach (no NCREIF hotel index is used, weight 0: user 2026-11-27), so a missing series
        # is not a failed approach (V-IN-30) on a hotel
        series=series, series_expected=origination is not None and not hotel_mode, q0=quarter_of(origination.date) if origination is not None else None,
        override_flags=list(ovs.flags), extract=ex_obj, extract_present=ex_obj is not None, pdf_sha256=pdf_sha256,
        unit_mix=list(mix.rows) if mix is not None else [], market_rent_warnings=mr_warnings,
        market_basis_warnings=[f for f in market_basis_flags if not _roll_covered(f, mix)],
        hotel_warnings=hotel_warnings, hotel_facts=dict(hb.facts) if hb is not None else {},
    )
    flags = run_input(ctx, cfg)

    fail_codes = {f.rule_code for f in flags if f.severity is Severity.FAIL}
    if "V-APP-01" in fail_codes or any(f.rule_code == "V-APP-05" for f in flags):
        origination = None
    if "V-IN-30" in fail_codes:
        series = None
    confidence, used = apply_confidence(flags, cfg.confidence_deductions)

    inp = EngineInput(
        loan_id=loan_id, as_of=as_of, analysis_start=a_start, property=prop, settings=settings, cohorts=cohorts,
        unit_mix=mix.rows if mix is not None else (), rent_roll=suites,
        tenants=() if parts.recovery.structure_basis == "t12_ratio" else tenants_all,
        assumptions=parts.assumptions, opex_lines=parts.opex_lines,
        other_income_lines=income_lines, base_period=base_period, recovery=parts.recovery, capital_items=parts.capital_items,
        cap_noi=cap_noi,
        origination=origination, ncreif=series, weights=parts.weights, confidence=confidence, confidence_deductions=used,
        overrides=ovs.entries, loan=loan, input_flags=tuple(flags),
    )
    return inp, flags


__all__ = ["AssemblyError", "apply_confidence", "build_engine_input", "effective_nra", "property_facts", "tenant_terms"]


# ---------------------------------------------------------------- recovery tie-out facts (recorded only; V-EN-18)

_ELSEWHERE = (LineCode.UTILITY_REIMBURSEMENT, LineCode.POWER_REIMBURSEMENT)


def t12_ratio_recovery(sel, occ_hist: float | None, excl: tuple[LineCode, ...], rec_kwargs: dict[str, Any]):
    """Recoveries at the trailing-12 ratio (run setting ``recoveries_t12_ratio``, 2026-11-23): one net pool of every
    fixed expense line, efficiency = recoveries / (operating expenses excluding the fee x occupancy) of the trailing 12
    months, so year-1 recoveries at that occupancy equal the statement's and they move with expenses and occupancy.
    No rent-roll terms, stops, tenant-by-tenant build, gross-up or taxes on their own.  ``(recovery, warnings)``, or
    ``None`` when there is no statement period."""
    if sel is None:
        return None
    occ = sel.occupancy if sel.occupancy is not None else occ_hist
    reimb = sel.reimbursements() or 0.0
    pool = sel.total_opex_ex_fee(excl)
    if pool <= 0 or not occ:
        return None  # no ratio without expenses and occupancy: modeled recoveries (warned by the caller)
    raw = reimb / (pool * occ)
    eff = min(max(raw, 0.0), EFF_MAX)
    period = f"{sel.start.isoformat()} to {sel.end.isoformat()}"
    warns = [("V-IN-24", "warn", f"recoveries at the trailing-12 ratio (run setting): recoveries {reimb:,.0f} / "
              f"(operating expenses excl. fee {pool:,.0f} x occupancy {occ or 0:.1%}) = {raw:.1%} for {period}, applied "
              "to every expense line as one net pool; the modeled structure, stops and tenant terms are not used",
              raw, None)]
    if raw != eff:
        warns.append(("V-IN-24", "warn", f"trailing-12 recovery ratio {raw:.1%} outside [0, {EFF_MAX:.0%}]: {eff:.1%} "
                      "used", raw, eff))
    keep = {k: v for k, v in rec_kwargs.items() if k in ("power_pass_through", "eff_power", "power_markup")}
    rc = RecoveryCalibration(structure=RecoveryStructure.NET, efficiency=eff, source=RecoverySource.TOTAL_EXPENSE_RATIO,
                             reimb_hist=reimb, rec_opex_hist=pool, occ_hist=occ, structure_basis="t12_ratio", **keep)
    return rc, warns


def _reported_recoveries(sel, pt: PropertyType) -> dict[str, Any]:
    """The base period's reported recovery income, and reimbursement lines kept out of it (by code), annual."""
    out: dict[str, Any] = {"recoveries": sel.reimbursements()}
    other: dict[str, float] = {}
    for code in _ELSEWHERE:
        if code is LineCode.POWER_REIMBURSEMENT and pt is PropertyType.DATA_CENTER:
            continue  # modelled: the data-center power pass-through
        amt = sel.amount(code)
        if amt:
            other[code.value] = float(amt)
    if other:
        out["other_reimbursements"] = other
    return out


def _with_recoverable_basis(lines, sel, raw_rows) -> tuple:
    """Each opex line's ``recoverable_basis``: ``statement`` when the statement itself marks the line in the base period,
    else ``default`` (the field catalog's default for the property type); the appraisal base period: ``appraisal``."""
    if sel.source.value == "appraisal":
        return tuple(ln.model_copy(update={"recoverable_basis": "appraisal"}) if ln.pct_of_egi is None else ln
                     for ln in lines)
    marked = {r.line_code for r in raw_rows
              if r.section is Section.OPEX and r.recoverable is not None and sel.start <= r.period_end <= sel.end}
    return tuple(ln if ln.pct_of_egi is not None else
                 ln.model_copy(update={"recoverable_basis": "statement" if ln.code in marked else "default"})
                 for ln in lines)


# ---------------------------------------------------------------- tenant-by-tenant recoveries (2026-11-23)


def tenant_terms(suites, cohorts, recovery_steps: dict | None = None, grid: Grid | None = None,
                 warnings: list | None = None) -> tuple[TenantTerms, ...]:
    """Occupied suites pooled by tenant, with each tenant's recovery terms (the first printed value among its suites;
    billed recoveries added up).  Empty unless every occupied suite sits in a cohort by its ``cohort_id`` (a type with
    two quantity groups keeps the building-level recoveries).  Every leased (commercial) type: office, industrial,
    retail, mall, data center, other.  Always in SF, a data center too (2026-11-23, user: "do data center in SF never
    in KwH")."""

    def qty(r) -> float:
        return r.area_sf

    ids = {c.cohort_id for c in cohorts}
    occupied = [s for s in suites if not s.is_vacant and s.cohort_id is not None]
    if not occupied or any(s.cohort_id not in ids for s in occupied):
        return ()
    groups: dict[str, list] = {}
    for s in occupied:  # unnamed suites (TENANT placeholder) stay one tenant each
        # a lease not started yet is its own row (2026-11-23): its recoveries start with it, and it is not calibrated
        later = "\0later" if s.start_months is not None else ""
        groups.setdefault((tenant_key(s.tenant_name) or f"\0suite {s.suite_id}") + later, []).append(s)

    def first(rows, attr):
        return next((getattr(r, attr) for r in rows if getattr(r, attr) is not None), None)

    out = []
    for rows in groups.values():
        areas: dict[str, float] = {}
        for r in rows:
            areas[r.cohort_id] = areas.get(r.cohort_id, 0.0) + qty(r)
        billed = [r.recoveries_annual for r in rows if r.recoveries_annual is not None]
        structures = {r.recovery_type for r in rows if r.recovery_type is not None}
        out.append(TenantTerms(
            tenant=rows[0].tenant_name or rows[0].suite_id, suite_ids=tuple(r.suite_id for r in rows),
            area=sum(qty(r) for r in rows), cohort_areas=areas,
            # suites of one tenant on different structures: the structure of its largest suite
            structure=(max(rows, key=lambda r: r.area_sf if r.recovery_type is not None else -1).recovery_type
                       if structures else None),
            base_year=first(rows, "base_year"), expense_stop_psf=first(rows, "expense_stop_psf"),
            pro_rata_share=_tenant_share(rows),
            billed_recoveries=sum(billed) if billed else None,
            starts_later=rows[0].start_months is not None,
            recovery_steps=_tenant_recovery_steps(rows, recovery_steps or {}, grid, warnings)))
    return tuple(out)


def _tenant_recovery_steps(rows, rec: dict, grid: Grid | None, warnings: list | None) -> tuple[RentStep, ...]:
    """A tenant's printed recovery schedule (``apply_schedule``): its suites' dated charges added up (2026-11-23).
    Only when every suite of the tenant has one; a tenant with some suites on a schedule and some not keeps its
    computed recoveries (a warning says so)."""
    have = [r.suite_id for r in rows if r.suite_id in rec]
    if not have or grid is None:
        return ()
    if len(have) < len(rows):
        if warnings is not None:
            warnings.append(("V-IN-48", "warn", f"schedule: tenant {rows[0].tenant_name} has a printed recovery schedule "
                             f"for suites {', '.join(have)} but not for its other suites: recoveries computed as usual",
                             None, None))
        return ()
    comb = _combined({sid: dict(rec[sid]) for sid in have})
    return tuple(RentStep(start_month=step_months(d, grid), annual_rent=a, start=d) for d, a in comb)


MAJORITY_COVERAGE = 0.5
"""The rent roll states a structure for at least this share of the occupied area before its majority is used."""
NET_EVIDENCE_EFF = 0.85
"""Statement recovery efficiency at or above which a base-year *type default* gives way to net: base-year tenants pay
only the excess over their stops, so recovering 85%+ of the pool means stops are near 0 (2026-11-23)."""


def effective_structure(r) -> RecoveryStructure | None:
    """A suite's recovery structure as the rent roll prints it: a gross lease with a base year or an expense stop is
    full-service gross over that stop (base year); ``none`` is gross."""
    s = r.recovery_type
    if s is None:
        return None
    s = RecoveryStructure(s)
    if s in (RecoveryStructure.GROSS, RecoveryStructure.NONE):
        if getattr(r, "base_year", None) is not None or getattr(r, "expense_stop_psf", None) is not None:
            return RecoveryStructure.BASE_YEAR
        return RecoveryStructure.GROSS
    return s if s in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR) else None


def rent_roll_structure(rows, unit_type: str | None = None, ut_of=None) -> RecoveryStructure | None:
    """The occupied area's majority structure (of ``unit_type``'s suites when given; ``ut_of`` resolves a suite's
    unit type as the cohorts do), when the rent roll states one for at least ``MAJORITY_COVERAGE`` of that area;
    ``None`` otherwise."""
    ut_of = ut_of or (lambda r: r.unit_type)
    occ = [r for r in rows if not r.is_vacant and (unit_type is None or ut_of(r) == unit_type)]
    total = sum(r.area_sf for r in occ)
    by: dict[RecoveryStructure, float] = {}
    for r in occ:
        s = effective_structure(r)
        if s is not None:
            by[s] = by.get(s, 0.0) + r.area_sf
    stated = sum(by.values())
    if total <= 0 or stated < MAJORITY_COVERAGE * total:
        return None
    return max(by, key=lambda k: (by[k], k.value))


def _not_fsg(s: RecoveryStructure | None, base: RecoveryStructure) -> RecoveryStructure | None:
    """A rent-roll ``gross`` majority with no printed base year or stop does not overrule a base-year default: the
    rent-roll read writes full service gross as gross, and an office FSG lease usually carries a base-year stop
    (code review 2026-11-23).  ``None``: keep ``base``."""
    if s is RecoveryStructure.GROSS and base is RecoveryStructure.BASE_YEAR:
        return None
    return s


def appraisal_market_structures(entries) -> dict[str, RecoveryStructure]:
    """The appraisal's market leasing structure by space type, as MetIQ classified the printed recovery type
    (``recovery_structure`` entries of the ``appraisal_mla`` read; no code reads the printed text)."""
    stated: dict[str, set[RecoveryStructure]] = {}
    for e in entries:
        if e.get("name") == "recovery_structure" and e.get("space_type") not in (None, "", "property", "residential"):
            try:
                stated.setdefault(e["space_type"], set()).add(RecoveryStructure(e.get("text") or ""))
            except ValueError:
                continue
    # 2026-11-26 (MLA v2 rule, toggle-independent): a space type's structure comes from the MLA only when every profile
    # of that space type that states one agrees; disagreeing profiles mean no structure from the appraisal for it
    return {st: next(iter(vals)) for st, vals in stated.items() if len(vals) == 1}


def _largest_type_structure(mla: dict[str, RecoveryStructure], cohorts) -> RecoveryStructure | None:
    areas: dict[str, float] = {}
    for c in cohorts:
        areas[c.unit_type] = areas.get(c.unit_type, 0.0) + c.area
    known = [u for u in mla if u in areas]
    if known:
        return mla[max(known, key=lambda u: areas[u])]
    return next(iter(mla.values())) if len(set(mla.values())) == 1 else None


def market_structures(rows, mla: dict[str, RecoveryStructure], cohorts, building: RecoveryStructure, *,
                      ut_of=None, use_rent_roll: bool = True) -> tuple[dict[str, RecoveryStructure], dict[str, str]]:
    """Structure of rolled (market and renewal) leases by unit type: the appraisal's market leasing assumption for
    that space type, else that unit type's majority on the rent roll, else the building's.  Only unit types that roll
    at a structure other than the building's are listed (the building's own formulas stand otherwise)."""
    out: dict[str, RecoveryStructure] = {}
    basis: dict[str, str] = {}
    for u in dict.fromkeys(c.unit_type for c in cohorts):
        s, src = mla.get(u), "appraisal"
        if s is None and use_rent_roll:
            s, src = _not_fsg(rent_roll_structure(rows, u, ut_of), building), "rent_roll"
        if s is not None and s is not building:
            out[u], basis[u] = s, src
    return out, basis


def _tenant_share(rows) -> float | None:
    """A tenant's printed pro rata share: one value printed on every suite (rolls often repeat the tenant's share)
    is taken once; different values per suite are added up; a total above 100% is no share (code review)."""
    vals = [r.pro_rata_share for r in rows if r.pro_rata_share is not None]
    if not vals:
        return None
    tot = vals[0] if len(set(vals)) == 1 else sum(vals)
    return tot if 0 < tot <= 1 else None


def _opex_by_year(rows) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
    """Every full (12-month) actual statement year's opex by line code (the management fee left out), keyed by the
    calendar year holding most of it, with that year's occupancy (area-weighted as printed).  The engine pools these
    lines as it pools the base period (recoverable flags after overrides, gross-up), so a tenant's base-year stop is
    on the same basis as the pool (code review)."""
    from avm.contracts import LineCode, PeriodType
    from avm.ingest.operations import _is_len

    by: dict[tuple, dict[str, float]] = {}
    occ: dict[tuple, float] = {}
    for r in rows:
        if r.section is not Section.OPEX or r.period_type is not PeriodType.ACTUAL or r.line_code is LineCode.MANAGEMENT_FEE:
            continue
        if not _is_len(r.period_start, r.period_end, 12):
            continue
        k = (r.period_start, r.period_end)
        d = by.setdefault(k, {})
        d[r.line_code.value] = d.get(r.line_code.value, 0.0) + float(r.amount)
        if getattr(r, "occupancy_pct", None) is not None and r.occupancy_pct > 0:  # 0 printed = not reported
            occ[k] = float(r.occupancy_pct)
    pick: dict[str, tuple] = {}
    for start, end in by:
        mid = date(start.year + (start.month + 5) // 12, (start.month + 5) % 12 + 1, 1)
        y = str(mid.year)
        cur = pick.get(y)
        if cur is None or (end.month == 12 and cur[1].month != 12) or (cur[1].month != 12 and end > cur[1]):
            pick[y] = (start, end)
    years = sorted(pick)
    return {y: by[pick[y]] for y in years}, {y: occ[pick[y]] for y in years if pick[y] in occ}
