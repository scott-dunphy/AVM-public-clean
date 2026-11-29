"""B.8 in-place cap value."""

from __future__ import annotations

import pytest

from avm.contracts import Approach, CapSource, Provenance
from avm.engine import direct_cap, revenue_leased
from avm.engine.run import value_loan


def test_noi_in_place_build(office_input):
    """Office golden, hand calc in tests/golden/office_001/NOTES.md (B.8)."""
    ip = direct_cap.value(office_input, revenue_leased.in_place_revenue(office_input))
    assert ip.rev_components == {"contract_rent": 1_230_000.0, "recoveries": pytest.approx(192_000.0), "other_income_base": 60_000.0}
    assert ip.rev_in_place == pytest.approx(1_482_000.0)
    assert ip.credit_loss == pytest.approx(14_820.0)
    assert ip.management_fee == pytest.approx(0.03 * 1_467_180.0)
    assert ip.fixed_opex == 640_000.0
    assert ip.noi_in_place == pytest.approx(783_164.6, rel=1e-12)
    assert ip.cap_rate == 0.065 and ip.cap_source is CapSource.LIBRARY
    assert ip.cap_deduct == 150_000.0
    # the direct cap capitalizes the trailing-12 NOI as stated (2026-11-23); NOI in place is the cross-check
    assert ip.noi_capitalized == 768_440.0 and ip.noi_basis == "trailing 12 months 2025-10-01 to 2026-09-30 (stated)"
    assert ip.value == pytest.approx(768_440.0 / 0.065 - 150_000.0, rel=1e-12)
    assert ip.noi_t12 == 768_440.0


def test_cap_fallback_origination_plus_ncreif_delta(office_input):
    a = office_input.assumptions
    unresolved = a.going_in_cap_rate.model_copy(update={"prov": Provenance(source_type="default", note="not in library")})
    inp = office_input.model_copy(update={"assumptions": a.model_copy(update={"going_in_cap_rate": unresolved})})
    # origination 2024-08-15 -> q0 = 2024Q3 (cap 0.0655); as-of 2026-09-30 -> q1 = 2026Q3 (cap 0.0650)
    assert direct_cap.ncreif_cap_delta(inp.ncreif, inp.origination.date, inp.as_of) == pytest.approx(0.065 - 0.0655)
    cap, src = direct_cap.choose_cap(inp)
    assert src is CapSource.ORIGINATION_PLUS_NCREIF
    assert cap == pytest.approx(0.065 + (0.065 - 0.0655))
    ip = direct_cap.value(inp, revenue_leased.in_place_revenue(inp))
    assert ip.value == pytest.approx(768_440.0 / 0.0645 - 150_000.0)
    # override provenance is reported as such
    ov = a.going_in_cap_rate.model_copy(update={"prov": Provenance(source_type="override")})
    inp2 = office_input.model_copy(update={"assumptions": a.model_copy(update={"going_in_cap_rate": ov})})
    assert direct_cap.choose_cap(inp2) == (0.065, CapSource.OVERRIDE)
    # no origination: falls back to the given value
    inp3 = inp.model_copy(update={"origination": None})
    assert direct_cap.choose_cap(inp3) == (0.065, CapSource.LIBRARY)


def test_nonpositive_noi_drops_approach(office_input, stub_deps):
    lines = tuple(
        line.model_copy(update={"statement_amount": 2_000_000.0}) if line.code.value == "general_admin" else line
        for line in office_input.opex_lines
    )
    bp = office_input.base_period.model_copy(update={"noi": -1_000.0})
    inp = office_input.model_copy(update={"opex_lines": lines, "base_period": bp})
    ip = direct_cap.value(inp, revenue_leased.in_place_revenue(inp))
    assert ip.noi_in_place < 0 and ip.noi_capitalized < 0 and ip.value is None
    res = value_loan(inp, stub_deps, sensitivities=False)
    assert res.in_place.value is None
    cap_row = next(r for r in res.reconciliation.approaches if r.approach is Approach.CAP)
    assert cap_row.weight == 0.0 and cap_row.value is None
    assert res.reconciliation.value == pytest.approx(res.dcf.value)


def test_cap_deduct_window(office_input):
    from datetime import date

    from avm.contracts import CapitalItem

    items = (
        CapitalItem(date=date(2026, 9, 1), amount=1.0, description="before start (deducted, as DCF period 1)"),
        CapitalItem(date=date(2026, 10, 1), amount=10.0, description="month 0"),
        CapitalItem(date=date(2028, 9, 30), amount=100.0, description="inside"),
        CapitalItem(date=date(2028, 10, 1), amount=1000.0, description="month 24"),
    )
    inp = office_input.model_copy(update={"capital_items": items})
    from avm.engine.capital import cap_deduct

    assert cap_deduct(inp) == 111.0


def test_cap_noi_inferred_and_no_statement(office_input):
    """A later or inferred trailing 12 months (``cap_noi``) is capitalized; with the appraisal as base period (no
    statement) the in-place NOI is."""
    from datetime import date

    from avm.contracts import BasePeriodSource, CapNoi

    ip_rev = revenue_leased.in_place_revenue(office_input)
    inp = office_input.model_copy(update={"cap_noi": CapNoi(noi=700_000.0, start=date(2025, 11, 1),
                                                            end=date(2026, 10, 31), method="annualized")})
    ip = direct_cap.value(inp, ip_rev)
    assert ip.value == pytest.approx(700_000.0 / 0.065 - 150_000.0, rel=1e-12)
    assert ip.noi_basis == "trailing 12 months 2025-11-01 to 2026-10-31 (annualized)"
    app = office_input.model_copy(update={"base_period": office_input.base_period.model_copy(
        update={"source": BasePeriodSource.APPRAISAL})})
    ip = direct_cap.value(app, ip_rev)
    assert ip.noi_capitalized is None and ip.value == pytest.approx(783_164.6 / 0.065 - 150_000.0, rel=1e-12)
