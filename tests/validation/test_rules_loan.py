"""V-LN rules: each triggers on its case and stays silent on a clean loan; every flag is WARN (plan 6.1)."""

from __future__ import annotations

from datetime import date


from avm.contracts.enums import DayCount, DebtStatus, PaymentSizing, Severity
from avm.contracts.loan import DebtResult, LoanTerms, PrepayPeriod, RateStep
from avm.engine.loan import debt_result
from avm.ingest.loan_terms import Layer, build_loan_input, merge
from avm.validation.rules_loan import loan_rules
from tests.engine.loan.helpers import S, fixed_terms, loan_input

AS_OF = date(2026, 1, 1)


def _run(terms: LoanTerms, **kw):
    from avm.cli.loan_stage import engine_checks

    inp = build_loan_input(terms, AS_OF, loan_input(terms).settings)
    debt, reasons = debt_result(inp, None)
    missing = kw.pop("missing", reasons)
    computed, dues = engine_checks(terms)
    return loan_rules(loan_id=terms.loan_id, terms=terms, debt=debt, missing=missing, as_of=AS_OF,
                      computed_payment=computed, calendar_dues=dues, **kw)


def _codes(flags) -> set[str]:
    return {f.rule_code for f in flags}


def test_clean_fixed_loan_raises_no_rule():
    assert _run(fixed_terms(), loan_row=(1_000_000.0, date(2056, 1, 1))) == ()


def test_every_flag_is_warn_and_coded_ln():
    flags = _run(fixed_terms(note_rate=S(0.9, "rate")))
    assert flags and all(f.severity is Severity.WARN and f.rule_code.startswith("V-LN-") for f in flags)


def test_v_ln_03_lists_defaults():
    assert "V-LN-03" in _codes(_run(fixed_terms(), defaults=("day_count",)))


def test_v_ln_04_first_payment_after_maturity():
    assert "V-LN-04" in _codes(_run(fixed_terms(maturity_date=S(date(2025, 1, 1), "date"))))


def test_v_ln_05_rate_out_of_range():
    assert "V-LN-05" in _codes(_run(fixed_terms(note_rate=S(0.3, "rate"))))


def test_v_ln_07_stated_payment_far_from_computed():
    t = fixed_terms(payment_sizing=S(PaymentSizing.STATED, "enum"), stated_payment=S(9000.0, "usd"))
    assert "V-LN-07" in _codes(_run(t))
    ok = fixed_terms(payment_sizing=S(PaymentSizing.STATED, "enum"), stated_payment=S(5995.51, "usd"))
    assert "V-LN-07" not in _codes(_run(ok))


def test_v_ln_08_conflict_is_listed():
    template = fixed_terms(note_rate=S(0.0575, "rate"))
    override = LoanTerms(loan_id="L1", note_rate=S(0.06, "rate"))
    _m, conflicts = merge("L1", [Layer("override", override), Layer("template", template)])
    assert "V-LN-08" in _codes(_run(template, conflicts=conflicts))


def test_v_ln_09_disagrees_with_loans_csv():
    assert "V-LN-09" in _codes(_run(fixed_terms(), loan_row=(900_000.0, date(2056, 1, 1))))


def test_v_ln_06_reported_balance_off_the_roll_forward():
    t = fixed_terms(current_balance=S(950_000.0, "usd"), balance_date=S(date(2036, 1, 1), "date"))
    assert "V-LN-06" in _codes(_run(t))


def test_v_ln_14_recorded_but_not_modelled():
    from avm.contracts.enums import CovenantMetric, CovenantPurpose
    from avm.contracts.loan import Covenant

    t = fixed_terms(covenants=(Covenant(purpose=CovenantPurpose.CASH_SWEEP_TRIGGER, metric=CovenantMetric.DSCR_NCF,
                                        test="min", threshold=1.15),))
    assert "V-LN-14" in _codes(_run(t))


def test_v_ln_14_is_not_raised_for_a_prepayment_schedule_that_is_now_modelled():
    t = fixed_terms(prepay=(PrepayPeriod(seq=1, start_date=date(2026, 1, 1), end_date=date(2030, 1, 1),
                                         type="lockout", prov=None),))
    assert "V-LN-14" not in _codes(_run(t))


def test_v_ln_14_extension_spread_step_on_a_fixed_loan():
    from avm.contracts.loan import ExtensionOption

    t = fixed_terms(extensions=(ExtensionOption(seq=1, months=60, spread_step=0.005),))
    assert "V-LN-14" in _codes(_run(t))


def test_v_ln_02_missing_required_term_is_named():
    t = fixed_terms(first_payment_date=None)
    flags = _run(t, missing=("first_payment_date",))
    assert "V-LN-02" in _codes(flags)
    assert any("first_payment_date" in f.message for f in flags if f.rule_code == "V-LN-02")


def test_v_ln_15_template_cell_errors_list_the_cells():
    flags = _run(fixed_terms(), template_errors=("Loans!N3 (note_rate): 5.75 is above 0.25",))
    assert any(f.rule_code == "V-LN-15" and "Loans!N3" in f.message for f in flags)


def test_v_ln_24_fully_amortizing_with_a_balloon():
    # 30/360 sizing with Actual/360 accrual leaves a residual at a 360-month maturity
    t = fixed_terms(day_count=S(DayCount.ACTUAL_360, "enum"))
    inp = loan_input(t)
    debt = DebtResult(status=DebtStatus.OK, inputs=inp, schedule=debt_result(inp, None)[0].schedule)
    flags = loan_rules(loan_id="L1", terms=t, debt=debt, as_of=AS_OF)
    assert "V-LN-24" in _codes(flags)


def test_v_ln_25_matured_and_due_within_a_year():
    assert "V-LN-25" in _codes(_run(fixed_terms(maturity_date=S(date(2026, 6, 1), "date"))))
    assert "V-LN-25" in _codes(_run(fixed_terms(maturity_date=S(date(2026, 12, 1), "date"))))
    assert "V-LN-25" not in _codes(_run(fixed_terms()))


def test_v_ln_26_is_silent_when_the_schedule_ties():
    from avm.contracts.periods import Grid
    from avm.contracts.enums import Frequency
    from avm.engine.loan import align
    from avm.engine.loan.schedule import build_schedule

    t = fixed_terms()
    inp = loan_input(t)
    sch = build_schedule(inp)
    grid = Grid.build(Frequency.ANNUAL, 10, date(2026, 1, 1))
    debt = DebtResult(status=DebtStatus.OK, inputs=inp, schedule=sch, aligned=align(sch, grid))
    flags = loan_rules(loan_id="L1", terms=t, debt=debt, as_of=AS_OF, horizon_end=grid.periods[-1].end)
    assert "V-LN-26" not in _codes(flags) and "V-LN-22" not in _codes(flags) and "V-LN-21" not in _codes(flags)


def test_rate_step_spread_on_a_fixed_loan_is_not_modelled():
    t = fixed_terms(rate_steps=(RateStep(effective=date(2028, 1, 1), kind="spread", value=0.01, prov=None),))
    assert "V-LN-14" in _codes(_run(t))


def _float_codes(curve_facts=()):
    from avm.contracts.enums import RateIndex, RateType

    t = fixed_terms(rate_type=S(RateType.FLOATING, "enum"), index=S(RateIndex.TERM_SOFR_1M, "enum"),
                    spread=S(0.02, "rate"), note_rate=None)
    return _codes(loan_rules(loan_id="L1", terms=t, debt=_schedule_debt(t), curve_facts=tuple(curve_facts)))


def _schedule_debt(t):
    """A schedule on a flat monthly-chained curve covering the 30-year loan (so no window is extrapolated)."""
    from avm.contracts.enums import DebtStatus
    from avm.contracts.loan import DebtResult, RateCurve, RatePoint
    from avm.engine.loan.schedule import build_schedule

    cd = date(2026, 1, 1)
    pts = [(cd, 1.0)]
    from avm.contracts import add_months

    for i in range(420):
        a, b = add_months(cd, i), add_months(cd, i + 1)
        pts.append((b, pts[-1][1] / (1 + 0.04 * (b - a).days / 360)))
    curve = RateCurve(curve="sofr", curve_date=cd, source="t",
                      points=tuple(RatePoint(date=d, df=df) for d, df in pts))
    inp = loan_input(t).model_copy(update={"curve": curve})
    return DebtResult(status=DebtStatus.OK, inputs=inp, schedule=build_schedule(inp))


def test_v_ln_10_fires_for_a_missing_stale_failed_or_proxied_curve():
    assert "V-LN-10" in _float_codes(("no_snapshot",))
    assert "V-LN-10" in _float_codes(("stale:60",))
    assert "V-LN-10" in _float_codes(("chatham_failed:3",))
    assert "V-LN-10" not in _float_codes(())


def test_v_ln_10_reads_the_schedule_notes_and_v_ln_14_the_ignored_rate_step():
    from avm.contracts.enums import RateIndex, RateType
    from avm.contracts.loan import RateStep

    t = fixed_terms(rate_type=S(RateType.FLOATING, "enum"), index=S(RateIndex.PRIME, "enum"),
                    current_index_rate=S(0.07, "rate"), note_rate=None,
                    rate_steps=(RateStep(effective=date(2027, 6, 1), kind="rate", value=0.09),))
    codes = _codes(loan_rules(loan_id="L1", terms=t, debt=_schedule_debt(t)))
    assert "V-LN-10" in codes  # Prime is proxied
    assert "V-LN-14" in codes  # the rate step is ignored on a floater


def test_a_fixed_loan_raises_no_v_ln_10():
    assert "V-LN-10" not in _codes(loan_rules(loan_id="L1", terms=fixed_terms(), debt=_schedule_debt(fixed_terms())))


# ---------------------------------------------------------------- P5: draws (V-LN-17), template version (V-LN-16)

def _draw(d: date, amount: float, status):
    from avm.contracts.enums import DrawPurpose
    from avm.contracts.loan import Draw

    return Draw(date=d, amount=amount, purpose=DrawPurpose.TI_LC, status=status)


def test_v_ln_17_conditional_draw_is_excluded_and_warned():
    from avm.contracts.enums import DrawStatus

    t = fixed_terms(future_funding=(_draw(date(2026, 6, 15), 100_000.0, DrawStatus.CONDITIONAL),))
    flags = _run(t)
    assert "V-LN-17" in _codes(flags)
    assert all(f.severity is Severity.WARN for f in flags)


def test_v_ln_17_funded_draw_with_a_future_date_is_warned():
    from avm.contracts.enums import DrawStatus

    t = fixed_terms(future_funding=(_draw(date(2026, 6, 15), 100_000.0, DrawStatus.FUNDED),))
    assert "V-LN-17" in _codes(_run(t))


def test_v_ln_17_scheduled_draw_inside_the_term_is_modelled_without_a_warning():
    from avm.contracts.enums import DrawStatus

    t = fixed_terms(future_funding=(_draw(date(2026, 6, 15), 100_000.0, DrawStatus.SCHEDULED),))
    assert "V-LN-17" not in _codes(_run(t))
    assert "V-LN-22" not in _codes(_run(t))  # the identity counts the draw


def test_v_ln_17_scheduled_draw_after_the_base_maturity_is_not_in_the_base_case():
    from avm.contracts.enums import DrawStatus

    t = fixed_terms(future_funding=(_draw(date(2060, 6, 15), 100_000.0, DrawStatus.SCHEDULED),))
    assert "V-LN-17" in _codes(_run(t))


def test_v_ln_16_older_template_version_is_warned_against_the_current_one():
    from avm.cli.loan_stage import engine_checks  # noqa: F401  (keeps the helper import path exercised)

    inp = build_loan_input(fixed_terms(), AS_OF, loan_input(fixed_terms()).settings)
    debt, _ = debt_result(inp, None)
    flags = loan_rules(loan_id="L1", terms=fixed_terms(), debt=debt, as_of=AS_OF,
                       template_version="v0", current_template_version="v1")
    assert "V-LN-16" in _codes(flags)
    same = loan_rules(loan_id="L1", terms=fixed_terms(), debt=debt, as_of=AS_OF,
                      template_version="v1", current_template_version="v1")
    assert "V-LN-16" not in _codes(same)


def test_v_ln_11_hedge_cap_expiring_before_maturity_is_warned():
    from avm.contracts.loan import HedgeCap

    t = fixed_terms(hedge_caps=(HedgeCap(strike=0.05, notional=2_000_000.0, expiry=date(2030, 1, 1)),))
    flags = _run(t)
    assert "V-LN-11" in _codes(flags)


def test_v_ln_11_notional_below_the_balance_is_warned_and_a_covering_cap_is_not():
    from avm.contracts.loan import HedgeCap

    low = fixed_terms(hedge_caps=(HedgeCap(strike=0.05, notional=500_000.0, expiry=date(2060, 1, 1)),))
    assert "V-LN-11" in _codes(_run(low))
    ok = fixed_terms(hedge_caps=(HedgeCap(strike=0.05, notional=2_000_000.0, expiry=date(2060, 1, 1)),))
    assert "V-LN-11" not in _codes(_run(ok))


def test_an_extended_scenario_that_cannot_be_built_is_a_note_and_the_base_schedule_stands():
    """Review 2026-11-25: an extension option with neither months nor a date used to be dropped silently.  The base
    schedule is still built and ``missing`` stays empty (V-LN-02 would say no schedule); the reason is a note."""
    from avm.contracts.loan import ExtensionOption

    t = fixed_terms(extensions=(ExtensionOption(seq=1, exercised=False, prov=None),))
    inp = build_loan_input(t, AS_OF, loan_input(t).settings)
    debt, missing = debt_result(inp, None)
    assert debt.schedule is not None and missing == ()
    assert debt.extended_schedule is None
    assert debt.notes and debt.notes[0].startswith("extended scenario not built")


def test_v_ln_14_reports_an_extended_scenario_that_cannot_be_built_and_not_v_ln_02():
    from avm.contracts.loan import ExtensionOption

    t = fixed_terms(extensions=(ExtensionOption(seq=1, exercised=False, prov=None),))
    flags = _run(t)
    msgs = [f.message for f in flags if f.rule_code == "V-LN-14"]
    assert any(m.startswith("extended scenario not built") for m in msgs)
    assert "V-LN-02" not in _codes(flags)
    assert all(f.severity is Severity.WARN for f in flags)
