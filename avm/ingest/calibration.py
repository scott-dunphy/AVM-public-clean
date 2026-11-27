"""Recovery calibration (B.5). Pure functions; the engine never recalibrates.

``eff = Reimb_hist / (RecOpex_hist * occ_hist)``, clamped to [0, 1.10].
Source order: (1) base-period operating statement with a reimbursement line,
recoverable flags and occupancy; (1b) when that statement does not break out
recoverable opex (recoverable pool 0): its total-expense ratio
``Reimb / (TotalOpex_ex_fee * occ)``, every fixed line then in the engine pool
(``total_expense_ratio``, stated structure kept); (2) OSAR expense-reimbursement line;
(3) appraisal ``reimb / (recoverable opex * (1 - vacancy))``; (4) admin
default by property type.  (1b), (3) and (4) raise V-IN-24 (in the rule set).
``occ_hist`` is physical occupancy by area for the same period: statement
value, else the average of rent-roll occupancy at period start and end, else
as-of occupancy.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass

from avm.calibration.recovery import (
    METHOD_BASE_YEAR,
    METHOD_BASE_YEAR_APPRAISAL,
    METHOD_GROSS,
    METHOD_NET,
    AppraisalRecoveryTerms,
    RecoveryCalibrationConfig,
    RecoveryCalibrationRecord,
    calibrate_recoveries,
)
from avm.contracts import (
    AppraisalExtract,
    LineCode,
    OperationsRow,
    OpexLine,
    Provenance,
    RecoveryCalibration,
    RecoveryCalibrationSettings,
    RecoverySource,
    RecoveryStructure,
    RentRollRow,
    SourceType,
    derived_prov,
    default_prov,
)
from avm.contracts.inputs import EFF_MAX, EFF_MIN
from avm.ingest.operations import BaseSelection


def recovery_efficiency(reimb_hist: float, rec_opex_hist: float, occ_hist: float) -> float:
    """B.5 formula, clamped to [0, 1.10]. Raises on a non-positive denominator."""
    denom = rec_opex_hist * occ_hist
    if denom <= 0:
        raise ValueError("recoverable opex x occupancy must be > 0")
    return min(EFF_MAX, max(EFF_MIN, reimb_hist / denom))


def clamp_eff(x: float) -> float:
    return min(EFF_MAX, max(EFF_MIN, x))


@dataclass(frozen=True)
class Calibration:
    efficiency: float
    source: RecoverySource
    reimb_hist: float | None = None
    rec_opex_hist: float | None = None
    occ_hist: float | None = None
    raw: float | None = None  # unclamped value (for V-IN-24)
    prov: Provenance | None = None
    notes: tuple[str, ...] = ()  # tiers tried and skipped, for V-IN-24 (never silent)
    pass_through_reimb: float = 0.0  # recoveries taken out of reimb_hist (statement tiers only; review)


_STMT_PROV = ("operations.expense_reimbursement", "operations.recoverable_opex", "operations.occupancy_pct")
_OSAR_PROV = ("osar.expense_reimbursement", "osar.recoverable_opex", "osar.occupancy_pct")
_TER_PROV = ("operations.expense_reimbursement", "operations.total_opex_ex_fee", "operations.occupancy_pct")
PROXY_STRUCTURES = (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR)  # the stated structure is kept


def _total_expense_ratio(sel: BaseSelection, occ: float | None, exclude: tuple[LineCode, ...],
                         less: float = 0.0) -> Calibration | str:
    """Total-expense ratio tier: the statement does not break out recoverable opex.

    ``r = Reimb / TotalPool`` (one trailing-year number; ``TotalPool`` = every fixed opex line, management
    fee and ``exclude`` left out = the engine pool once those lines are put in it) and
    ``eff = r / occ = Reimb / (TotalPool x occ)`` (the B.5 formula on that pool), clamped [0, 1.10].
    Returns the reason as a string when the tier cannot be used (falls to the next tier).
    """
    reimb = sel.reimbursements()
    if reimb is None:
        return "total-expense ratio tier skipped: the statement has no expense_reimbursement line"
    reimb -= less
    pool = sel.total_opex_ex_fee(exclude)
    if pool <= 0 or occ is None or occ <= 0:
        return (f"total-expense ratio tier skipped: denominator <= 0 (total expenses excl. fee {pool:,.0f}, "
                f"occupancy {'missing' if occ is None else f'{occ:.1%}'})")
    raw = reimb / (pool * occ)
    return Calibration(clamp_eff(raw), RecoverySource.TOTAL_EXPENSE_RATIO, reimb, pool, occ, raw, derived_prov(*_TER_PROV),
                       pass_through_reimb=less)


def _from_statement(sel: BaseSelection | None, occ: float | None, paths: tuple[str, ...], source: RecoverySource,
                    exclude: tuple[LineCode, ...], less: float = 0.0) -> Calibration | None:
    if sel is None or occ is None or occ <= 0:
        return None
    reimb = sel.reimbursements()
    if reimb is None:
        return None
    reimb -= less
    rec = sel.recoverable_opex(exclude)
    if rec <= 0:
        return None
    raw = reimb / (rec * occ)
    return Calibration(clamp_eff(raw), source, reimb, rec, occ, raw, derived_prov(*paths), pass_through_reimb=less)


def calibrate(
    structure: RecoveryStructure,
    *,
    statement: BaseSelection | None,
    statement_occ: float | None,
    osar: BaseSelection | None = None,
    osar_occ: float | None = None,
    extract: AppraisalExtract | None = None,
    admin_default: float,
    exclude_codes: tuple[LineCode, ...] = (),
    pass_through_reimb: float = 0.0,
) -> Calibration:
    """Pick the first available source in B.5 order.

    (1) statement, recoverable lines -> (1b) statement total-expense ratio, only when the statement does not
    break out recoverable opex (its recoverable pool is 0: no later tier has a pool to apply to) ->
    (2) OSAR -> (3) appraisal -> (4) admin default.  A skipped (1b) is recorded in ``notes``.
    ``pass_through_reimb``: the statement's recoveries of lines recovered on their own (taxes, ``exclude_codes``),
    taken out of its reimbursements on the statement tiers (1) and (1b).
    """
    if structure in (RecoveryStructure.OTHER_INCOME,):
        return Calibration(0.0, RecoverySource.ADMIN_DEFAULT if statement is None else RecoverySource.OPERATING_STATEMENT,
                           prov=default_prov("unit kernel: no recovery line (B.5 other_income)"))
    notes: list[str] = []
    if statement is not None and statement.source.value != "appraisal":
        osar_base = statement.from_osar  # base period taken from the OSAR: labelled osar, not operating_statement
        c = _from_statement(statement, statement_occ, _OSAR_PROV if osar_base else _STMT_PROV,
                            RecoverySource.OSAR if osar_base else RecoverySource.OPERATING_STATEMENT, exclude_codes,
                            pass_through_reimb)
        if c is not None:
            return c
        if structure in PROXY_STRUCTURES and statement.recoverable_opex(exclude_codes) <= 0:
            t = _total_expense_ratio(statement, statement_occ, exclude_codes, pass_through_reimb)
            if isinstance(t, Calibration):
                return t
            notes.append(t)
    c = _from_statement(osar, osar_occ, _OSAR_PROV, RecoverySource.OSAR, exclude_codes)
    if c is not None:
        return dataclasses.replace(c, notes=tuple(notes))
    if extract is not None and extract.recoveries is not None and extract.recoverable_opex is not None:
        vac = extract.vacancy_pct.value
        denom = extract.recoverable_opex.value * (1.0 - vac)
        if denom > 0:
            raw = extract.recoveries.value / denom
            return Calibration(clamp_eff(raw), RecoverySource.APPRAISAL, extract.recoveries.value, extract.recoverable_opex.value,
                               1.0 - vac, raw, derived_prov("appraisal.recoveries", "appraisal.recoverable_opex", "appraisal.vacancy_pct"),
                               tuple(notes))
    return Calibration(clamp_eff(admin_default), RecoverySource.ADMIN_DEFAULT, raw=admin_default,
                       prov=default_prov("recovery_efficiency_default by property type (B.5 source 4)"), notes=tuple(notes))


def proxy_pool_lines(lines: Sequence[OpexLine], power_pass_through: bool) -> tuple[OpexLine, ...]:
    """Total-expense ratio tier: every fixed opex line goes in the recoverable pool.

    The fee (``pct_of_egi``) stays out (no EGI -> fee -> pool circularity) and so does power under pass-through,
    so ``rec_opex_base`` equals the ``rec_opex_hist`` the ratio was fitted on.
    """
    def put(ln: OpexLine) -> bool:
        return ln.pct_of_egi is None and not (power_pass_through and ln.code is LineCode.POWER)

    return tuple(ln.model_copy(update={"recoverable": True}) if put(ln) and not ln.recoverable else ln for ln in lines)


def calibration_warnings(cal: Calibration, structure: RecoveryStructure,
                         extract: AppraisalExtract | None) -> list[tuple[str, str, str, float | None, float | None]]:
    """V-IN-24 warnings of the B.5 source chain (same tuple shape as ``history_warnings``).

    * tiers skipped on the way (``cal.notes``);
    * a negative ratio floored at 0 (any tier);
    * total-expense ratio tier: the tier itself, the implied (not fitted) ``base_year`` stop on the proxy pool,
      and an appraisal gross-up that is not applied on the proxy pool.
    """
    out: list[tuple[str, str, str, float | None, float | None]] = [("V-IN-24", "warn", n, None, None) for n in cal.notes]
    if cal.raw is not None and cal.raw < 0:
        out.append(("V-IN-24", "warn", f"recovery ratio {cal.raw:.3f} from {cal.source.value} is negative; floored at 0",
                    cal.raw, 0.0))
    if cal.source is RecoverySource.TOTAL_EXPENSE_RATIO:
        if structure is RecoveryStructure.BASE_YEAR and cal.efficiency > 0:  # efficiency 0: zero_efficiency_rule
            stop = (cal.rec_opex_hist or 0.0) * (1.0 - cal.efficiency)
            out.append(("V-IN-24", "warn", f"base_year on the total-expense ratio tier: implied stop Stop_0 = total expenses x "
                        f"(1 - eff) = {stop:,.0f} on the proxy pool (not fitted), reset at rollover", stop, None))
        if extract is not None and extract.gross_up_occupancy is not None:
            g = extract.gross_up_occupancy.value
            out.append(("V-IN-24", "warn", f"appraisal states a gross-up to {g:.0%}; not applied on the total-expense ratio tier",
                        g, None))
    return out


def zero_efficiency_rule(rc: RecoveryCalibration) -> tuple[RecoveryCalibration, list[tuple[str, str, str, float | None, float | None]]]:
    """``base_year`` with efficiency 0 (floored) and no fitted stop: pass-through share ``b = 0``, recoveries 0.

    Without it the implied stop ``Stop_0 = RecOpex_base x (1 - 0)`` equals the pool and tenants would recover cost
    growth on a building that recovered nothing.  Same rule on every tier (statement, OSAR, total-expense ratio,
    appraisal, admin default); flagged V-IN-24.
    """
    if rc.structure is not RecoveryStructure.BASE_YEAR or rc.efficiency > 0 or rc.base_stop is not None:
        return rc, []
    msg = (f"base_year with efficiency 0 from {rc.source.value}: pass-through share b = 0, recoveries 0 "
           "(no implied stop, no recovery of cost growth)")
    return rc.model_copy(update={"stop_share": 0.0}), [("V-IN-24", "warn", msg, 0.0, None)]


def history_gross_warnings(rec: RecoveryCalibrationRecord | None,
                           structure: RecoveryStructure) -> list[tuple[str, str, str, float | None, float | None]]:
    """V-IN-24 when the history turns a stated ``net`` / ``base_year`` structure ``gross`` (recoveries 0)."""
    if rec is None or rec.method != METHOD_GROSS or structure not in PROXY_STRUCTURES:
        return []
    return [("V-IN-24", "warn", f"history shows no recoveries (expense_reimbursement missing or zero); stated structure "
             f"{structure.value} (property.yaml or type default) applied as gross: recoveries are 0", 0.0, None)]


TAX_PASS_THROUGH_STRUCTURES = (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR, RecoveryStructure.GROSS,
                               RecoveryStructure.NONE)


def tax_pass_through(sel: BaseSelection | None, occ: float | None, structure: RecoveryStructure,
                     min_share: float) -> tuple[float, float, float] | None:
    """Taxes billed net, on their own (2026-11-23, Frisco review): the statement prints tax recoveries as their own
    line (MetIQ's ``tax_reimbursement``) and they are at least ``min_share`` of taxes x occupancy.  A printed tax
    recovery line is evidence the taxes are recovered, whatever their row flag.  A lower share is an escalation over a
    tax base: taxes stay in the pool (stops, reset at rollover).  Returns (``e_tax`` = tax recoveries / (taxes x
    occ), clamped [0, 1.10]; the tax recoveries; the raw ratio), else None."""
    if sel is None or structure not in TAX_PASS_THROUGH_STRUCTURES or occ is None or occ <= 0:
        return None
    reimb = sel.tax_reimbursements()
    taxes = sum(ln.amount for ln in sel.lines if ln.code is LineCode.REAL_ESTATE_TAXES)
    if reimb is None or taxes <= 0:
        return None
    raw = reimb / (taxes * occ)
    if raw < min_share:
        return None
    return clamp_eff(raw), reimb, raw


def taxes_in_pool(sel: BaseSelection | None) -> bool:
    """The statement's taxes are flagged recoverable (in the pool)."""
    return sel is not None and any(ln.code is LineCode.REAL_ESTATE_TAXES and ln.recoverable for ln in sel.lines)


def utility_efficiency(sel: BaseSelection | None, occ: float | None) -> float | None:
    """RUBS efficiency ``eff_util = utility reimbursements / (utility expense * occ)`` (B.5 other_income).

    None (the admin default) when either nets to zero or below: statement amounts are signed (2026-11-21), so a
    credit larger than the category can leave a negative line, and a negative ratio is not an efficiency."""
    if sel is None or not occ or occ <= 0:
        return None
    reimb = sel.amount(LineCode.UTILITY_REIMBURSEMENT)
    util = sel.amount(LineCode.UTILITIES)
    if reimb is None or util is None or util <= 0 or reimb < 0:
        return None
    return reimb / (util * occ)


def power_efficiency(sel: BaseSelection | None) -> float:
    """``eff_power = power reimbursements / power cost`` from history; default 1.0 (B.5), also when either nets to
    zero or below (signed statement amounts)."""
    if sel is None:
        return 1.0
    reimb = sel.amount(LineCode.POWER_REIMBURSEMENT)
    cost = sel.amount(LineCode.POWER)
    if reimb is None or cost is None or cost <= 0 or reimb < 0:
        return 1.0
    return reimb / cost


# ---------------------------------------------------------------- history calibration (I1)
#
# ``avm.calibration.recovery`` fits the recovery structure and the base-year
# stop from the operating history (docs/RECOVERIES.md).  The engine never
# imports it: ingest runs it here and passes the result in through the
# additive ``RecoveryCalibration`` fields (``base_stop``, ``stop_share``,
# ``calibration_method``, ``stop_source``).  The appraisal is the fallback:
# its stated stop / base year (AppraisalExtract recovery terms) is used by
# the calibration when the history cannot identify the stop, and its year-1
# ratio is the B.5 source-3 efficiency when there is no history at all.

IDENTIFIED_METHODS = frozenset({METHOD_NET, METHOD_BASE_YEAR, METHOD_BASE_YEAR_APPRAISAL, METHOD_GROSS})
"""Calibration outcomes that drive the engine inputs; anything else keeps the B.5 source chain."""

REC_TO_D: dict[str, str] = {
    "REC-STOP-DRIFT": "V-IN-42",
    "REC-CAP-PROBABLE": "V-IN-43",
    "REC-CAP-OR-DRIFT": "V-IN-43",
}
"""Calibration warnings that have a plan-D rule (D.1 V-IN-42..43, added at I1). REC-APPRAISAL-VARIANCE has none:
the appraisal is not checked (2026-11-20)."""


def appraisal_terms(extract: AppraisalExtract | None) -> AppraisalRecoveryTerms | None:
    """``AppraisalRecoveryTerms`` from the (reviewed) extract's additive recovery-term fields."""
    if extract is None:
        return None
    kw: dict[str, object] = {}
    loc: dict[str, str] = {}

    def take(name: str, attr: str, cast=float) -> None:
        sv = getattr(extract, attr)
        if sv is not None:
            kw[name] = cast(sv.value)
            if sv.prov is not None and sv.prov.locator:
                loc[name] = sv.prov.locator

    take("stated_stop_psf", "expense_stop_psf")
    take("stated_base_year", "base_year", int)
    take("gross_up_occupancy", "gross_up_occupancy")
    take("variable_share", "gross_up_variable_share")
    take("admin_fee_rate", "admin_fee_pct")
    if extract.admin_fee_in_recoveries is not None:
        kw["admin_fee_in_recoveries"] = bool(extract.admin_fee_in_recoveries)
    if extract.mgmt_fee_recoverable is not None:
        kw["mgmt_fee_recoverable"] = bool(extract.mgmt_fee_recoverable)
    return AppraisalRecoveryTerms(locators=loc, **kw)  # type: ignore[arg-type]


def _exclude(terms: AppraisalRecoveryTerms | None, codes: tuple[LineCode, ...]) -> AppraisalRecoveryTerms | None:
    if not codes:
        return terms
    import dataclasses

    t = terms or AppraisalRecoveryTerms()
    by_line = dict(t.recoverable_by_line)
    by_line.update({c.value: False for c in codes})
    upd: dict[str, object] = {"recoverable_by_line": by_line}
    if LineCode.REAL_ESTATE_TAXES in codes:
        # taxes recovered on their own (2026-11-23): a stated blended stop includes them, so it is not on the
        # pool's basis any more; the history fits the stop on the pool without taxes
        upd["stated_stop_psf"] = None
    return dataclasses.replace(t, **upd)


def calibrate_history(
    loan_id: str,
    rows: Sequence[OperationsRow],
    *,
    nra_sf: float,
    structure_hint: RecoveryStructure | None,
    fiscal_year_end_month: int | None,
    extract: AppraisalExtract | None,
    rent_roll: Sequence[RentRollRow] | None,
    settings: RecoveryCalibrationSettings | None = None,
    exclude_codes: tuple[LineCode, ...] = (),
) -> RecoveryCalibrationRecord | None:
    """Run ``avm.calibration.recovery`` on a leased loan's history; ``None`` when it does not apply.

    ``exclude_codes`` are kept out of the recoverable pool whatever the row flag
    says (data-center power under pass-through), so the pool matches the
    engine's ``RecOpex``.  The management fee is never in the pool (PLAN H.3).
    When the appraisal states a gross-up, the calibration fits on the grossed
    pool and ``apply_history`` hands the same convention to the engine
    (``gross_up_occupancy`` / ``gross_up_shares``), so ``base_stop`` and the
    efficiency are applied on the basis they were fitted on.
    """
    st = settings or RecoveryCalibrationSettings()
    if not st.enabled or not rows or nra_sf <= 0:
        return None
    if structure_hint in (RecoveryStructure.OTHER_INCOME,):
        return None
    cfg = RecoveryCalibrationConfig.from_mapping(st.as_mapping())
    terms = _exclude(appraisal_terms(extract), exclude_codes)  # AppraisalTermsError (out-of-range share) propagates
    try:
        return calibrate_recoveries(
            loan_id, list(rows), nra_sf=nra_sf, structure_hint=structure_hint,
            fiscal_year_end_month=fiscal_year_end_month or 12, appraisal=extract,
            appraisal_terms=terms, rent_roll=list(rent_roll or ()), config=cfg,
        )  # fmt: skip
    except ValueError:
        return None  # unusable history: the B.5 source chain below decides


def apply_history(rc: RecoveryCalibration, rec: RecoveryCalibrationRecord | None, nra_sf: float) -> RecoveryCalibration:
    """Engine recovery inputs from the calibration record when it identified the structure, else ``rc`` unchanged.

    * efficiency = the record's trailing-window ratio (same formula as B.5 source 1);
    * structure  = the history's (it wins over property.yaml; REC-STRUCTURE-DISAGREES records it);
    * base_stop  = ``S_eff * NRA`` ($/yr), ``stop_share`` = fit slope ``b`` (base-year stop methods);
    * the appraisal stop is used by the record itself when the history cannot identify one;
    * recovery basis: ``gross_up_occupancy`` / ``gross_up_shares`` from the record (the pool the
      stop and efficiency were fitted on); ``rec_opex_hist`` is that grossed trailing pool and
      ``occ_hist`` its pool-weighted occupancy, so ``recovery_efficiency(reimb_hist, rec_opex_hist,
      occ_hist)`` reproduces ``efficiency`` (before the clamp).
    """
    if rec is None or rec.method not in IDENTIFIED_METHODS:
        return rc
    structure = RecoveryStructure(rec.structure)
    if structure in (RecoveryStructure.OTHER_INCOME,):
        return rc
    src = RecoverySource(rec.source) if rec.source in RecoverySource._value2member_map_ else rc.source
    t = rec.t12
    stop = rec.s_eff * nra_sf if (rec.s_eff is not None and structure is RecoveryStructure.BASE_YEAR) else None
    share = None
    if stop is not None and rec.b is not None:  # history fit, or b = y/(x - appraisal stop) on the trailing window
        share = clamp_eff(rec.b)
    prov = Provenance(source_type=SourceType.DERIVED, derived_from=_STMT_PROV if src is not RecoverySource.OSAR else _OSAR_PROV,
                      note=f"avm.calibration.recovery method={rec.method} stop={rec.stop_status}")
    # model_validate, not model_copy: the bounds (gross_up_occupancy and shares in [0, 1], b <= 1.10) are enforced
    return RecoveryCalibration.model_validate({**rc.model_dump(), **dict(
        structure=structure, efficiency=clamp_eff(rec.efficiency), source=src,
        reimb_hist=t.recoveries_pass_through if t else rc.reimb_hist,
        rec_opex_hist=t.recoverable_opex_grossed if t else rc.rec_opex_hist,
        occ_hist=(t.occupancy_pool_weighted if t.occupancy_pool_weighted is not None else t.occupancy) if t else rc.occ_hist,
        prov=prov, base_stop=stop, stop_share=share, calibration_method=rec.method, stop_source=rec.stop_source,
        gross_up_occupancy=rec.gross_up_occupancy, gross_up_shares=dict(rec.gross_up_shares or {}),
    )})  # fmt: skip


def history_warnings(rec: RecoveryCalibrationRecord | None) -> list[tuple[str, str, str, float | None, float | None]]:
    """``(d_code, severity, message, observed, threshold)`` for warnings with a V-IN-42..44 rule."""
    if rec is None:
        return []
    out = []
    for w in rec.warnings:
        code = REC_TO_D.get(w.code)
        if code is not None:
            out.append((code, w.severity, f"[{w.code}] {w.message}", w.observed, w.threshold))
    return out


__all__ = [
    "Calibration",
    "EFF_MAX",
    "EFF_MIN",
    "IDENTIFIED_METHODS",
    "REC_TO_D",
    "apply_history",
    "appraisal_terms",
    "PROXY_STRUCTURES",
    "calibrate",
    "calibrate_history",
    "calibration_warnings",
    "clamp_eff",
    "tax_pass_through",
    "taxes_in_pool",
    "history_gross_warnings",
    "history_warnings",
    "proxy_pool_lines",
    "power_efficiency",
    "recovery_efficiency",
    "utility_efficiency",
    "zero_efficiency_rule",
]
