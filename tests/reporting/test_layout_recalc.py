"""The layout is recalculable: LibreOffice, recalculating a sentinel-cached copy, gets the same value as the
Python evaluator in every formula cell (WP7a; WP7b's test_recalc.py compares against engine goldens)."""

from __future__ import annotations

from datetime import datetime

import openpyxl
import pytest

from avm.reporting import layout, recalc, workbook
from avm.reporting.book import date_serial

pytestmark = pytest.mark.recalc


@pytest.fixture(scope="module", autouse=True)
def _need_soffice():
    if recalc.soffice_path() is None:
        pytest.skip("soffice (LibreOffice) not installed: recalculation not checked")


@pytest.mark.parametrize("variant", ["office", "multifamily", "quarterly", "embed_series", "datacenter", "storage", "seniors"])
def test_libreoffice_agrees_with_python_evaluator(tmp_path, variant_results, variant):
    r = variant_results[variant]
    pure = layout.build(r).evaluate("pure")
    p = workbook.write(r, tmp_path / "s.xlsx", cached_values=False)
    out = recalc.recalculate(p, tmp_path / "re.xlsx")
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
    assert not bad, bad[:10]
