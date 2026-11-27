"""Golden workbooks: the six golden loans, end to end, through the workbook.

For each loan: raw golden files -> engine (``value_loan``) -> per-loan workbook
(``layout.build`` / ``workbook.write``).  The workbook is then checked two ways:

* cached mode: the cached values written by ``workbook.write`` carry the engine
  numbers, and ``Checks_AllPass`` is TRUE;
* recalculated mode (``recalc`` marker): every formula cell is written with a
  sentinel, LibreOffice recalculates the file from its formulas, and each
  engine-backed cell and each headline named range must equal the engine value
  within tolerance; ``Bridge_Check`` is 0 and ``Checks_AllPass`` is TRUE.

Nothing here reads or writes the project data root; the engine runs use a
pytest temporary directory.
"""

from __future__ import annotations

import math
from datetime import datetime

import openpyxl
import pytest

from avm.contracts import EngineResult
from avm.engine.run import value_loan
from avm.reporting import layout, recalc, workbook
from avm.reporting.book import date_serial
from avm.reporting.formula import SENTINEL
from tests.integration.pipeline import GOLDENS, build_input


def _tol(expected: float) -> float:
    """$1 on a $10M value, 1e-6 on a rate: ``max(1e-6, 1e-7 |e|)``."""
    return max(1e-6, 1e-7 * abs(expected))


@pytest.fixture(scope="module")
def golden_results(tmp_path_factory) -> dict[str, EngineResult]:
    out = {}
    for loan in GOLDENS:
        inp, _ = build_input(tmp_path_factory.mktemp(loan), loan)
        out[loan] = value_loan(inp)
    return out


def _headline_engine_values(res: EngineResult) -> dict[str, object]:
    """Engine value for each named range the workbook exposes as a headline."""
    ip, dcf, idx, rec = res.in_place, res.dcf, res.indexing, res.reconciliation
    lines = res.schedule.lines
    return {
        "Val_DCF": dcf.value,
        "Val_Cap": ip.value,
        "Val_Index": idx.value if idx is not None else None,
        "Val_Reconciled": rec.value,
        "NOI_InPlace": ip.noi_in_place,
        "Rate_Discount": dcf.discount_rate,
        "Rate_ExitCap": dcf.exit_cap,
        "CF_NOI": list(lines["noi"]),
        "CF_CashFlow": list(lines["cash_flow"]),
    }


@pytest.mark.parametrize("loan", GOLDENS)
def test_cached_workbook_carries_engine_values_and_checks_pass(golden_results, loan):
    res = golden_results[loan]
    book = layout.build(res)
    nv = book.named_values(book.evaluate("cached"))
    assert nv["Checks_AllPass"] is True
    assert nv["Bridge_Check"] == pytest.approx(0.0, abs=1e-6)
    for name, want in _headline_engine_values(res).items():
        got = nv[name]
        if want is None:
            assert got is None, name
        elif isinstance(want, list):
            assert len(got) == len(want), name
            for g, w in zip(got, want):
                assert math.isclose(g, w, rel_tol=0, abs_tol=_tol(w)), (name, g, w)
        else:
            assert math.isclose(got, want, rel_tol=0, abs_tol=_tol(want)), (name, got, want)


def _recalculated_values(book, out_path):
    """``(sheet, row, col) -> value`` for every formula cell, read from the LibreOffice-recalculated copy."""
    wb = openpyxl.load_workbook(out_path, data_only=True)
    vals = {}
    for (s, r, c), v in book.evaluate("pure").items():
        got = wb[s].cell(r + 1, c + 1).value
        if isinstance(got, datetime):
            got = date_serial(got)
        vals[(s, r, c)] = got
    return vals


@pytest.mark.recalc
@pytest.mark.parametrize("loan", GOLDENS)
def test_recalculated_workbook_matches_engine(tmp_path, golden_results, loan):
    if recalc.soffice_path() is None:
        pytest.skip("soffice (LibreOffice) not installed: golden workbook recalculation NOT checked")
    res = golden_results[loan]
    book = layout.build(res)
    src = workbook.write(res, tmp_path / f"{loan}.xlsx", cached_values=False)
    out = recalc.recalculate(src, tmp_path / f"{loan}_recalc.xlsx")
    vals = _recalculated_values(book, out)

    # no sentinel survives: every formula was recalculated, none kept the -999999 placeholder
    stale = [k for k, v in vals.items() if isinstance(v, (int, float)) and v == SENTINEL]
    assert not stale, stale[:10]
    errors = [(k, v) for k, v in vals.items() if isinstance(v, str) and v.startswith("#")]
    assert not errors, errors[:10]

    # every engine-backed cell agrees with the engine
    bad = []
    for sh in book.sheets.values():
        for (r, c), cell in sh.cells.items():
            if cell.kind != "formula" or not cell.has_engine:
                continue
            e = cell.engine
            if isinstance(e, bool) or not isinstance(e, (int, float)):
                continue
            g = vals.get((sh.name, r, c))
            if not isinstance(g, (int, float)) or abs(g - float(e)) > _tol(float(e)):
                lab = sh.cells.get((r, 0))
                bad.append((sh.name, r + 1, lab.value if lab else None, c + 1, g, e))
    assert not bad, f"{len(bad)} engine-backed cells differ, first: {bad[:8]}"

    nv = book.named_values(vals)
    assert nv["Checks_AllPass"] is True
    assert nv["Bridge_Check"] == pytest.approx(0.0, abs=1e-6)
    for name, want in _headline_engine_values(res).items():
        got = nv[name]
        if want is None:
            assert got is None, name
        elif isinstance(want, list):
            assert len(got) == len(want), name
            for g, w in zip(got, want):
                assert g is not None and abs(g - w) <= _tol(w), (name, g, w)
        else:
            assert got is not None and abs(got - want) <= _tol(want), (name, got, want)


# ---------------------------------------------------------------- targeted regressions on the golden workbooks


def test_superseded_input_other_income_has_no_cashflow_row(golden_results):
    """F1: storage and seniors model their own other income; input lines the engine does not project get no row."""
    for loan in ("storage_001", "seniors_001"):
        res = golden_results[loan]
        book = layout.build(res)
        for ln in res.inputs.other_income_lines:
            assert f"other_income.{ln.code}" not in res.schedule.lines, (loan, ln.code)
            assert not book.has(f"cf.oi.{ln.code}"), (loan, ln.code)
    office = layout.build(golden_results["office_001"])
    for ln in golden_results["office_001"].inputs.other_income_lines:
        assert office.has(f"cf.oi.{ln.code}"), ln.code


def test_datacenter_power_opex_is_scaled_by_leased_occupancy(golden_results):
    """F2: the Opex power line carries the B.5 leased ratio, so Opex power equals the engine line."""
    res = golden_results["datacenter_002"]
    book = layout.build(res)
    values = book.evaluate("pure")
    s, r, c = book.resolve("cf.opex.power")
    want = list(res.schedule.lines["opex.power"])
    got = [values[(s, r, c + t)] for t in range(len(want))]
    assert got == pytest.approx(want, rel=1e-9)


def test_seniors_base_rent_ramps_each_care_level_from_its_own_occupancy(golden_results):
    """F3: period-1 base rent = sum_u units_u x occ_u,1 x rate_u x 12 x Delta, with occ_u,t ramping from u's own occupancy."""
    res = golden_results["seniors_001"]
    inp = res.inputs
    book = layout.build(res)
    values = book.evaluate("pure")
    m = inp.settings.frequency.months
    delta = m / 12.0
    star = inp.assumptions.stabilized_occupancy.value
    stab = inp.assumptions.stab_months.value
    mid1 = 0.5 * m
    expected = 0.0
    for u in inp.unit_mix:
        o0 = u.occupied / u.units if u.units else 0.0
        occ1 = o0 + (star - o0) * (min(1.0, mid1 / stab) if stab > 0 else 1.0)
        expected += u.units * occ1 * u.in_place_monthly * 12.0 * delta  # G(rate, 1) = 1
    assert res.schedule.lines["base_rent"][0] == pytest.approx(expected, rel=1e-9)
    s, r, c = book.resolve("ur.base")
    assert values[(s, r, c)] == pytest.approx(expected, rel=1e-9)


def test_years_since_origination_is_days_over_365_25(golden_results):
    """F4: the workbook's years input is days / 365.25 (indexing.YEAR_DAYS), not months / 12."""
    res = golden_results["office_001"]
    book = layout.build(res)
    s, r, c = book.resolve("in.o_years")
    want = (res.inputs.as_of - res.inputs.origination.date).days / 365.25
    assert book.value(s, r, c) == pytest.approx(want, rel=1e-12)
