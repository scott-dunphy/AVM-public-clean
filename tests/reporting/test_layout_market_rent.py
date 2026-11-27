"""Multifamily market rent on the Assumptions tab (2026-11-25 review, finding 3): the figure the engine used (the unit
mix, annual per unit) and its source are shown as used; an ignored override is labelled "not used" with no figure.
The unit-type cell keeps its ``ut.<u>.market_rent`` anchor, so the Unit tab's formulas read the same figure."""

from __future__ import annotations

from avm.engine.run import value_loan
from avm.reporting.layout import build
from tests.reporting.test_workbook_parity import CASES


def _assumptions_rows(tmp_path):
    inp = CASES["unit_mix-multifamily_001-override_ignored"](tmp_path, None)
    book = build(value_loan(inp, sensitivities=False))
    cells = book.sheets["Assumptions"].cells
    rows: dict[int, list] = {}
    for (r, c), cell in cells.items():
        rows.setdefault(r, {})[c] = cell
    return rows


def test_the_assumptions_tab_shows_the_unit_mix_market_rent_as_used_and_the_override_as_not_used(tmp_path):
    rows = _assumptions_rows(tmp_path)
    labels = {r: cells[0].value for r, cells in rows.items() if 0 in cells}
    used = [r for r, lab in labels.items() if lab == "market_rent (unit mix)"]
    not_used = [r for r, lab in labels.items() if str(lab).startswith("market_rent (override not used")]
    assert len(used) == 2 and len(not_used) == 1  # 1br and 2br show the unit mix; the 1br override is not used
    one = next(r for r in used if rows[r][1].value == "1br")
    assert rows[one][2].value == 1550.0 * 12  # the library figure the engine used, annual per unit
    assert rows[one][4].value == "rent_roll_market"  # the golden roll prints the library's figure: the roll is the source
    assert rows[not_used[0]][2].value == "not used"  # no figure for the ignored $20,400
    assert all(not (isinstance(c.value, float) and c.value == 20400.0) for c in rows[not_used[0]].values())


def test_an_ignored_multifamily_override_is_listed_as_not_used_under_overrides_applied(tmp_path):
    """The override is listed with its audit keys, its value shown as not used (no figure)."""
    from datetime import date

    from avm.contracts import OverrideEntry

    inp = CASES["unit_mix-multifamily_001-override_ignored"](tmp_path, None)
    ov = OverrideEntry(field="unit_types.1br.market_rent", value=20400.0,
                       reason="Broker opinion of value 2026-09, ref 4471", expires=date(2027, 3, 31), author="jdoe",
                       created=date(2026, 10, 2))
    book = build(value_loan(inp.model_copy(update={"overrides": (ov,)}), sensitivities=False))
    cells = book.sheets["Assumptions"].cells
    labels = [c.value for (r, col), c in cells.items() if col == 0 and c.kind == "label"]
    hit = [lab for lab in labels if isinstance(lab, str) and lab.startswith("unit_types.1br.market_rent (not used")]
    assert len(hit) == 1
    r = next(r for (r, col), c in cells.items() if col == 0 and c.value == hit[0])
    assert cells[(r, 1)].value == "not used"


def test_an_indexed_appraisal_market_rent_shows_its_basis_and_links_the_unit_type_cell_to_a_formula(tmp_path):
    """Plan 3.10 (P3): the basis block of an indexed appraisal market rent: the appraisal figure, the date of value,
    the series and the stored factor as inputs, and the market rent as the formula base x factor; the unit type's
    ``ut.<u>.market_rent`` anchor points at that formula, so the valuation's formulas read the basis."""
    from avm.reporting.formula import Ref

    inp = CASES["market_rent-office_001-appraisal_indexed"](tmp_path, None)
    book = build(value_loan(inp, sensitivities=False))
    cells = book.sheets["Assumptions"].cells
    rows: dict[int, dict[int, object]] = {}
    for (r, c), cell in cells.items():
        rows.setdefault(r, {})[c] = cell
    basis = [r for r, cs in rows.items() if 0 in cs and cs[0].value == "market_rent basis: appraisal, grown by the rent index"]
    assert len(basis) == 1
    final = [r for r, cs in rows.items() if 0 in cs and cs[0].value == "market_rent at analysis start (base x factor)"]
    assert len(final) == 1 and rows[final[0]][2].kind == "formula"
    sheet, r, c = book.anchors["ut.office.market_rent"]
    assert (sheet, r, c) == ("Assumptions", final[0], 2)  # the unit type's anchor is the formula cell, not an input


def _basis_cells(tmp_path, name: str):
    book = build(value_loan(CASES[name](tmp_path, None), sensitivities=False))
    cells = book.sheets["Assumptions"].cells
    rows: dict[int, dict[int, object]] = {}
    for (r, c), cell in cells.items():
        rows.setdefault(r, {})[c] = cell
    start = next(r for r, cs in rows.items() if 0 in cs and cs[0].value == "market_rent basis: appraisal, grown by the rent index")
    end = next(r for r, cs in rows.items() if 0 in cs and str(cs[0].value).startswith("market_rent at analysis start"))
    return book, rows, [rows[r] for r in range(start, end + 1)]


def test_a_grown_figure_shows_each_quarter_with_live_formulas_and_an_extension_row(tmp_path):
    from avm.reporting.formula import Expr

    book, rows, block = _basis_cells(tmp_path, "market_rent-office_001-mla_grown_extension")
    periods = [cs for cs in block if 0 in cs and isinstance(cs[0].value, str) and cs[0].value[:4].isdigit()
               and cs[0].value[4:5] == "Q"]
    labels = [cs[0].value for cs in periods]
    assert labels == ["2025Q2", "2025Q3", "2025Q4", "2026Q1 extension at library year-1 rate",
                      "2026Q2 extension at library year-1 rate"]
    # each period: the rate and the dates are inputs; the window days, the fraction, the growth applied and the running
    # product are formulas (Expr cells)
    for cs in periods:
        assert cs[2].kind == "static" and cs[3].kind == "static" and cs[4].kind == "static"
        assert all(isinstance(cs[c].expr, Expr) for c in (5, 7, 8, 9))
    assert periods[3][2].value == 0.03 and periods[3][6].value == 365.25  # the year basis of an extension
    # the final factor is the rounded running product and the unit type's anchor is MLA x factor
    final_row = next(r for r, cs in rows.items() if 0 in cs and str(cs[0].value).startswith("Growth factor, final"))
    assert rows[final_row][2].kind == "formula"
    sheet, r, c = book.anchors["ut.office.market_rent"]
    assert (sheet, r, c) == ("Assumptions", next(r for r, cs in rows.items() if 0 in cs and str(cs[0].value).startswith("market_rent at analysis start")), 2)


def test_an_unadjusted_figure_shows_factor_one_and_the_reason(tmp_path):
    book, rows, block = _basis_cells(tmp_path, "market_rent-office_001-mla_unadjusted")
    labels = [cs[0].value for cs in block if 0 in cs]
    assert not any(str(lab).startswith("2025") or str(lab).startswith("2026Q") for lab in labels)  # no period table
    reason = next(cs[2].value for cs in block if 0 in cs and cs[0].value == "Growth not applied")
    assert "after the analysis start" in reason and "not grown" in reason
    factor = next(cs[2] for cs in block if 0 in cs and cs[0].value == "Growth factor (not grown)")
    assert factor.kind == "static" and factor.value == 1.0
