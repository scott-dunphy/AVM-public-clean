from __future__ import annotations

import json
from datetime import date

import pytest

from avm.contracts import AppraisalExtract, LineCode, OperationsRow, PropertyType, Section
from avm.ingest import standardize
from avm.ingest.operations import apply_recoverable_defaults, base_period_model, fiscal_labels, inferred_trailing_12, select_base_period, trailing_12
from avm.validation import InputContext, run_input
from tests.ingest.helpers import GOLDEN, catalog

AS_OF = date(2026, 9, 30)
QUARTERS = [(date(2025, 10, 1), date(2025, 12, 31)), (date(2026, 1, 1), date(2026, 3, 31)), (date(2026, 4, 1), date(2026, 6, 30)),
            (date(2026, 7, 1), date(2026, 9, 30))]


def op(s, e, code, amount, section="opex", ptype="actual", occ=None, rec=None):
    return OperationsRow(period_start=s, period_end=e, period_type=ptype, line_code=code, line_label=code.replace("_", " ").title(),
                         section=section, amount=amount, recoverable=rec, occupancy_pct=occ)


def quarterly(skip: int | None = None):
    rows = [op(date(2024, 10, 1), date(2025, 9, 30), "real_estate_taxes", 1000.0, occ=0.9)]
    for i, (s, e) in enumerate(QUARTERS):
        if i == skip:
            continue
        rows.append(op(s, e, "base_rent", 100.0 * (i + 1), "revenue", occ=0.80 + 0.02 * i))
        rows.append(op(s, e, "real_estate_taxes", 300.0, occ=0.80 + 0.02 * i))
    return rows


def test_t12_from_quarters():
    rows = quarterly()
    sel = trailing_12(rows, None, AS_OF)
    assert sel.used_quarters and (sel.start, sel.end) == (date(2025, 10, 1), date(2026, 9, 30))
    assert sel.amount(LineCode.BASE_RENT) == 1000.0 and sel.amount(LineCode.REAL_ESTATE_TAXES) == 1200.0
    assert sel.occupancy == pytest.approx(0.83)
    # a missing quarter: fall back to the latest annual period (here outside the window -> none) and flag V-IN-21
    gap = quarterly(skip=1)
    # the annual period ends 15 months before as_of: outside the 12-month window
    gap[0] = op(date(2024, 7, 1), date(2025, 6, 30), "real_estate_taxes", 1000.0, occ=0.9)
    assert trailing_12(gap, None, AS_OF) is None
    flags = run_input(InputContext(as_of=AS_OF, operations=gap))
    v21 = [f for f in flags if f.rule_code == "V-IN-21"]
    assert v21 and v21[0].severity.value == "fail"  # the only annual period ends 15 months before as_of: nothing to fall back on
    with_annual = gap + [op(date(2025, 10, 1), date(2026, 9, 30), "real_estate_taxes", 1200.0, occ=0.85)]
    assert [f.severity.value for f in run_input(InputContext(as_of=AS_OF, operations=with_annual)) if f.rule_code == "V-IN-21"] == ["warn"]
    fb = trailing_12(with_annual, None, AS_OF)
    assert not fb.used_quarters and fb.amount(LineCode.REAL_ESTATE_TAXES) == 1200.0


def test_fiscal_year_labels():
    t = standardize(GOLDEN / "office_001" / "operations.csv", "operations")
    labels = fiscal_labels(t.rows, 9)
    assert sorted(v for v in labels.values()) == [2025, 2026]
    assert labels[(date(2025, 10, 1), date(2026, 9, 30), t.rows[0].period_type)] == 2026
    assert fiscal_labels(t.rows, 12)[(date(2025, 10, 1), date(2026, 9, 30), t.rows[0].period_type)] == 2026
    assert fiscal_labels(t.rows, 6)[(date(2025, 10, 1), date(2026, 9, 30), t.rows[0].period_type)] == 2027
    exp = json.loads((GOLDEN / "office_001" / "expected_hand_calc.json").read_text())["fiscal_year_labels"]
    assert {f"{k[0]}..{k[1]}": v for k, v in labels.items()} == exp


def test_base_period_precedence():
    ex = AppraisalExtract.model_validate_json((GOLDEN / "office_001" / "appraisal_extract.json").read_text())
    ops = standardize(GOLDEN / "office_001" / "operations.csv", "operations").rows
    osar = [op(date(2025, 1, 1), date(2025, 12, 31), "real_estate_taxes", 500.0, ptype="normalized", occ=0.85),
            op(date(2025, 1, 1), date(2025, 12, 31), "real_estate_taxes", 480.0, ptype="actual")]
    assert select_base_period(ops, None, osar, None, ex, AS_OF).source.value == "trailing_12"
    s = select_base_period((), None, osar, None, ex, AS_OF)  # OSAR normalized comes before OSAR actuals
    assert s.source.value == "osar_normalized" and s.amount(LineCode.REAL_ESTATE_TAXES) == 500.0 and s.occupancy == 0.85
    stale = [r.model_copy(update={"period_start": date(2024, 7, 1), "period_end": date(2025, 6, 30)})
             for r in ops if r.period_end == date(2025, 9, 30)]  # ends 15 months before as_of: outside the window
    a = select_base_period(stale, None, (), None, ex, AS_OF)
    assert a.source.value == "appraisal" and a.start == ex.effective_date.value
    flags = run_input(InputContext(as_of=AS_OF, base_period=base_period_model(a, 0.85, 12)))
    assert [f.rule_code for f in flags] == ["V-IN-22"]
    assert select_base_period((), None, (), None, None, AS_OF) is None


def test_recoverable_defaults_by_line_code():
    rows = [op(*QUARTERS[0], "real_estate_taxes", 1.0), op(*QUARTERS[0], "utilities", 1.0), op(*QUARTERS[0], "utilities", 1.0, rec=True),
            op(*QUARTERS[0], "payroll", 1.0), op(*QUARTERS[0], "management_fee", 1.0, rec=True), op(*QUARTERS[0], "base_rent", 1.0, "revenue")]
    cat = catalog()
    office = apply_recoverable_defaults(rows, PropertyType.OFFICE, cat)
    assert [r.recoverable for r in office] == [True, True, True, False, False, None]
    mall = apply_recoverable_defaults(rows, "mall", cat)
    assert [r.recoverable for r in mall][:3] == [True, False, True]  # explicit value wins over the default
    mf = apply_recoverable_defaults(rows, "multifamily", cat)
    assert [r.recoverable for r in mf][:2] == [False, False]


def test_window_is_twelve_months():
    """Widened 2026-11-20: a full year ending 9 or 12 months before as_of is the base period."""
    for end in (date(2025, 12, 31), date(2025, 9, 30)):
        rows = [op(date(end.year - 1, end.month % 12 + 1, 1) if end.month != 12 else date(end.year, 1, 1), end,
                   "real_estate_taxes", 1200.0, occ=0.9)]
        sel = trailing_12(rows, None, AS_OF)
        assert sel is not None and sel.end == end


def test_management_fee_rate_comes_from_the_statement():
    """2026-11-20: fee / EGI on the statement is the fee rate; library rate only when it can't be read."""
    from avm.ingest.operations import statement_fee_rate

    s, e = date(2025, 10, 1), date(2026, 9, 30)
    rows = [op(s, e, "egi", 1_762_000.0, "subtotal"), op(s, e, "management_fee", 70_300.0)]
    sel = trailing_12(rows, None, AS_OF)
    assert statement_fee_rate(sel) == pytest.approx(70_300 / 1_762_000)
    no_egi = trailing_12([op(s, e, "management_fee", 70_300.0), op(s, e, "base_rent", 1.0, "revenue")], None, AS_OF)
    assert statement_fee_rate(no_egi) is None
    revenue_only = trailing_12([op(s, e, "management_fee", 40_000.0), op(s, e, "base_rent", 1_000_000.0, "revenue")], None, AS_OF)
    assert statement_fee_rate(revenue_only) == pytest.approx(0.04)  # no EGI subtotal: revenue lines are EGI
    odd = trailing_12([op(s, e, "egi", 1_000_000.0, "subtotal"), op(s, e, "management_fee", 200_000.0)], None, AS_OF)
    assert statement_fee_rate(odd) is None  # 20%: outside the plausible range, library rate used


# ---- 2026-11-23, user: "for the direct cap we should use the most recent trailing twelve months available even if
# it is inferred based on what we already do"


def test_ten_months_alone_are_annualized():
    ytd = (date(2026, 1, 1), date(2026, 10, 31))
    rows = [op(*ytd, "base_rent", 1000.0, "revenue", occ=0.95), op(*ytd, "real_estate_taxes", 200.0)]
    sel = inferred_trailing_12(rows, None, date(2026, 10, 31))
    assert sel.ttm_method == "annualized" and (sel.start, sel.end) == (date(2025, 11, 1), date(2026, 10, 31))
    assert sel.amount(LineCode.BASE_RENT) == pytest.approx(1200.0) and sel.occupancy == 0.95
    assert any("annualized" in n for n in sel.notes)


def test_ytd_swap_with_the_prior_year():
    fy, ytd, prior = ((date(2025, 1, 1), date(2025, 12, 31)), (date(2026, 1, 1), date(2026, 9, 30)),
                      (date(2025, 1, 1), date(2025, 9, 30)))
    rows = [op(*fy, "base_rent", 1200.0, "revenue"), op(*ytd, "base_rent", 990.0, "revenue"),
            op(*prior, "base_rent", 900.0, "revenue")]
    sel = inferred_trailing_12(rows, None, AS_OF)
    assert sel.ttm_method == "ytd_swap" and sel.end == date(2026, 9, 30)
    assert sel.amount(LineCode.BASE_RENT) == pytest.approx(990.0 + 1200.0 - 900.0)


def test_the_dcf_base_period_uses_the_inferred_t12_when_no_full_12_months():
    """2026-11-23: with no stated 12 months the DCF base period is the inferred trailing 12 months the
    direct cap capitalizes, not the appraisal; a stated 12 months still wins."""
    ytd = (date(2026, 1, 1), date(2026, 9, 30))
    sel = select_base_period([op(*ytd, "base_rent", 900.0, "revenue")], None, [], None, None, AS_OF)
    assert sel is not None and sel.ttm_method is not None and sel.end == date(2026, 9, 30)
    assert sel.amount(LineCode.BASE_RENT) == pytest.approx(1200.0)
    full = (date(2025, 10, 1), date(2026, 9, 30))
    sel = select_base_period([op(*ytd, "base_rent", 900.0, "revenue"), op(*full, "base_rent", 1100.0, "revenue")],
                             None, [], None, None, AS_OF)
    assert sel.ttm_method is None and sel.amount(LineCode.BASE_RENT) == pytest.approx(1100.0)


def _app_extract(**drop):
    """The example package's appraisal as an AppraisalExtract (recoveries 610,071, total opex 596,617, EGI 2,000,868)."""
    import json
    from pathlib import Path

    from avm.contracts import AppraisalExtract
    from avm.ingest.package import appraisal_extract, parse_package

    raw = json.loads((Path(__file__).parents[2] / "skills/avm-loan-package/references/example_industrial.json").read_text())
    for k in drop:
        raw["appraisal"].pop(k, None)
    d = appraisal_extract(parse_package(json.dumps(raw)), "0" * 64)
    return AppraisalExtract.model_validate(d)


def test_appraisal_base_with_recoveries_and_no_split_is_recoverable():
    """2026-11-23: an appraisal stating recoveries but no recoverable expenses gave a net lease 0
    recoveries (every expense non-recoverable); its operating expenses are now the recoverable pool."""
    from avm.ingest.operations import appraisal_base

    ex = _app_extract()
    assert ex.recoverable_opex is None
    sel = appraisal_base(ex)
    opex = [ln for ln in sel.lines if ln.section is Section.OPEX]
    assert [(ln.recoverable, ln.amount) for ln in opex] == [(True, pytest.approx(596617.0))]
    assert sel.notes and "taken as recoverable" in sel.notes[0]
    sel = appraisal_base(_app_extract(recoveries=1))
    assert [ln.recoverable for ln in sel.lines if ln.section is Section.OPEX] == [False]


def test_appraisal_base_splits_out_the_management_fee():
    from avm.ingest.operations import appraisal_base, repair_statement

    sel, notes = repair_statement(appraisal_base(_app_extract()), 0.03)
    fee = 0.03 * 2000868.0
    assert sel.amount(LineCode.MANAGEMENT_FEE) == pytest.approx(fee)
    opex = sum(ln.amount for ln in sel.lines if ln.section is Section.OPEX)
    assert opex == pytest.approx(596617.0) and sel.amount(LineCode.TOTAL_OPEX) == pytest.approx(596617.0)
    assert notes and "not counted twice" in notes[0]
