"""The value benchmark block of the Reconciliation tab (docs/VALUE_BENCHMARK_PLAN 5.3): presence, absence and the
LibreOffice recalculation of every formula against the Python evaluator, for each kind of benchmark (plan 5.3 parity
cases: cell at CBSA, fallback to division and region, below-minimum cell, per-unit basis, plain moments, DCF inside and
outside the range, no DCF, thin cell, quarter lag).  The synthetic vintage is in ``tests/benchmark_helpers.py``."""

from __future__ import annotations

import dataclasses
from datetime import datetime

import openpyxl
import pytest

from avm.cli.benchmark_stage import for_output
from avm.contracts import Config
from avm.contracts.benchmark import ValueBenchmarkSettings
from avm.reference import value_benchmark as vb
from avm.reporting import benchmark_tab, layout, recalc, workbook
from avm.reporting.book import date_serial
from tests.benchmark_helpers import cell_rows

GEO = vb.GeoKeys(cbsa="99901", division="SW", region="S")


def _cell(basis, ptype, sub, level, code, band, q, n, mean, sd, *, log=True, qty=1_000_000.0, cvint=""):
    import math
    cv = sd / mean
    sig = math.sqrt(math.log(1.0 + cv * cv))
    return vb.CellRow(basis=basis, property_type=ptype, property_subtype=sub, geo_level=level, geo_code=code,
                      cbsa_vintage=cvint, age_band=band, yyyyq=q, prop_count=n, sum_mv=mean * qty, sum_qty=qty,
                      mean=mean, sd=sd, ln_mean=math.log(mean) - sig * sig / 2 if log else None,
                      ln_sd=sig if log else None)


def _vintage(tmp_path, rows) -> vb.Vintage:
    d = tmp_path / "vb"
    vb.store(d, "2026Q3", rows, built_at="2026-11-25T00:00:00+00:00", source="test")
    return vb.load(d)


def _bm(vintage, *, basis="sf", ptype="Office", sub=None, geo=GEO, year=None, dcf=30_000_000.0, qty=100_000.0,
        q=20263, balance=None, settings=None):
    t = vb.Target(basis=basis, property_type=ptype, property_subtype=sub, geo=geo, year_built=year)
    return vb.compute(vintage, t, as_of_yyyyq=q, quantity=qty, quantity_source="test quantity",
                      settings=settings or ValueBenchmarkSettings(), dcf_value=dcf, reconciled_value=dcf,
                      loan_balance=balance)


def _attach(res, bm):
    return res.model_copy(update={"benchmark": for_output(bm)})


def _recalc_mismatches(res, tmp_path, tag):
    pure = layout.build(res).evaluate("pure")
    src = workbook.write(res, tmp_path / f"{tag}.xlsx", cached_values=False)
    out = recalc.recalculate(src, tmp_path / f"{tag}_recalc.xlsx")
    wb = openpyxl.load_workbook(out, data_only=True)
    bad = []
    for (s, row, col), v in pure.items():
        got = wb[s].cell(row + 1, col + 1).value
        if isinstance(got, datetime):
            got = date_serial(got)
        if isinstance(v, bool) or isinstance(v, str):
            ok = got == v or (v == "" and got is None)
        else:
            ok = isinstance(got, (int, float)) and abs(got - v) <= 1e-7 * max(1.0, abs(v))
        if not ok:
            bad.append((s, row + 1, col + 1, v, got))
    return bad


# ---------------------------------------------------------------- presence and absence (no LibreOffice)


def test_no_benchmark_no_block(variant_results):
    book = layout.build(variant_results["office"])
    assert not any(k.startswith("bm.") for k in book.names)
    assert not book.has("bm.value")
    labels = {c.value for c in book.sheets["Reconciliation"].cells.values() if isinstance(c.value, str)}
    assert "Market value benchmark (cross-check; not in the reconciled value)" not in labels


def test_benchmark_block_present_with_formulas(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    book = layout.build(_attach(variant_results["office"], _bm(v)))
    labels = {c.value for c in book.sheets["Reconciliation"].cells.values() if isinstance(c.value, str)}
    for want in ("Market value benchmark (cross-check; not in the reconciled value)", "Fallback trail (levels passed over and why)",
                 "sigma used = MIN(MAX(raw sigma, floor), cap)",
                 "DCF percentile in the cell = NORM.S.DIST((LN(DCF per quantity) - mu) / sigma); 0 when DCF per quantity is not positive",
                 "V-EN-21 result (warn when outside P10 to P90)"):
        assert want in labels, want
    assert book.has("bm.value") and book.has("bm.pctl") and book.has("bm.v21")


def test_summary_and_checks_lines_only_with_a_benchmark(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    book = layout.build(_attach(variant_results["office"], _bm(v)))
    labels = [c.value for c in book.sheets["Summary"].cells.values() if isinstance(c.value, str)]
    assert "V-EN-21 result" in labels
    checks = [c.value for c in book.sheets["Checks"].cells.values() if isinstance(c.value, str)]
    assert any(str(x).startswith("Benchmark ratio") for x in checks)
    plain = [c.value for c in layout.build(variant_results["office"]).sheets["Summary"].cells.values() if isinstance(c.value, str)]
    assert "V-EN-21 result" not in plain


def test_benchmark_not_ok_is_absent_from_the_workbook(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v).model_copy(update={"status": "no_data", "value": None})
    book = layout.build(variant_results["office"].model_copy(update={"benchmark": bm}))
    assert not book.has("bm.value")


def test_fallback_trail_lists_below_minimum_then_masked(tmp_path):
    rows = [_cell("sf", "Office", "", vb.GEO_CBSA, "99901", "all", 20263, 40, 280.0, 90.0, cvint="2020"),
            _cell("sf", "Office", "", vb.GEO_CBSA, "99901", "2000_2009", 20263, 5, 300.0, 100.0, cvint="2020")]
    v = _vintage(tmp_path, rows)
    bm = _bm(v, year=2005)
    assert bm.cut.age_band == "all"
    assert [(t.age_band, t.reason) for t in bm.trail] == [("2000_2009", "below_min"), ("2000_plus", "masked")]


def test_no_usable_cbsa_cell_shows_the_cells_tried_and_no_range(tmp_path, variant_results):
    rows = [_cell("sf", "Office", "", vb.GEO_CBSA, "99901", "all", 20263, 4, 300.0, 120.0, cvint="2020"),
            _cell("sf", "Office", "", vb.GEO_NATIONAL, vb.NATIONAL_CODE, "all", 20263, 900, 250.0, 80.0)]
    v = _vintage(tmp_path, rows)
    bm = _bm(v)
    assert bm.status == "no_data" and bm.note == "no NCREIF data for CBSA 99901"
    book = layout.build(_attach(variant_results["office"], bm))
    labels = {c.value for c in book.sheets["Reconciliation"].cells.values() if isinstance(c.value, str)}
    assert "CBSA cells tried (in order) and why each was not used" in labels
    assert not book.has("bm.value") and not book.has("bm.pctl")
    assert not any(str(x).startswith("Benchmark ratio") for x in
                   [c.value for c in book.sheets["Checks"].cells.values() if isinstance(c.value, str)])


def test_negative_dcf_percentile_is_zero_and_evaluates(tmp_path, variant_results):
    """A zero or negative DCF per quantity has no log: the percentile cell is 0 (as percentile_of), never an error
    (user review 2026-11-25).  Pure evaluation, no LibreOffice."""
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v, dcf=-5_000_000.0)
    assert bm.percentile == 0.0 and bm.position == "below"
    L = layout.Layout(_attach(variant_results["office"], bm))
    L.inp_cell("Reconciliation", L.next_row("Reconciliation"), 1, -5_000_000.0, "money", key="dc.value")
    benchmark_tab.build(L, bm)
    pure = L.book.evaluate("pure")  # must not raise
    sheet, row, col = L.book.anchors["bm.pctl"]
    assert pure[(sheet, row, col)] == 0.0


# ---------------------------------------------------------------- recalculation parity (LibreOffice)


def _parity_case(tmp_path, res, tag):
    bad = _recalc_mismatches(res, tmp_path, tag)
    assert not bad, bad[:10]


@pytest.mark.recalc
def test_parity_cell_found_at_cbsa_dcf_inside(tmp_path, variant_results):
    rows = [r for r in cell_rows(log_moments=True) if r.geo_level == vb.GEO_NATIONAL] + \
        [_cell("sf", "Office", "", vb.GEO_CBSA, "99901", vb.AGE_ALL, q, 30, 300.0, 120.0, cvint="2020")
         for q in (20262, 20263)]
    v = _vintage(tmp_path, rows)
    bm = _bm(v, balance=20_000_000.0)
    assert bm.cut.geo_level == "cbsa" and bm.position == "inside"
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "cbsa_inside")


@pytest.mark.recalc
def test_parity_no_usable_cbsa_cell(tmp_path, variant_results):
    rows = [_cell("sf", "Office", "", vb.GEO_CBSA, "99901", "all", 20263, 4, 300.0, 120.0, cvint="2020")]
    bm = _bm(_vintage(tmp_path, rows))
    assert bm.status == "no_data" and bm.trail
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "no_cbsa_cell")


@pytest.mark.recalc
def test_parity_per_unit_basis_multifamily(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    res = variant_results["multifamily"]
    bm = _bm(v, basis="unit", ptype="Residential", dcf=40_000_000.0, qty=250.0)
    assert bm.basis == "unit" and bm.quantity == 250.0
    _parity_case(tmp_path, _attach(res, bm), "per_unit")


@pytest.mark.recalc
def test_parity_plain_moments(tmp_path, variant_results):
    rows = [_cell("sf", "Office", "", vb.GEO_CBSA, "99901", vb.AGE_ALL, 20263, 50, 300.0, 120.0, log=False, cvint="2020")]
    v = _vintage(tmp_path, rows)
    bm = _bm(v)
    assert bm.moments == "plain"
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "plain")


@pytest.mark.recalc
def test_parity_dcf_above_the_range_warns(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v, dcf=500_000_000.0)
    assert bm.position == "above"
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "above")


@pytest.mark.recalc
def test_parity_no_dcf_value(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v, dcf=None)
    assert bm.position is None
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "no_dcf")


@pytest.mark.recalc
def test_parity_storage_per_sf(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v, ptype="Self Storage", dcf=12_000_000.0)
    _parity_case(tmp_path, _attach(variant_results["storage"], bm), "storage")


@pytest.mark.recalc
def test_parity_lagged_quarter(tmp_path, variant_results):
    v = _vintage(tmp_path, cell_rows(log_moments=True))
    bm = _bm(v, q=20264)
    assert bm.lag_quarters == 1
    _parity_case(tmp_path, _attach(variant_results["office"], bm), "lag")
