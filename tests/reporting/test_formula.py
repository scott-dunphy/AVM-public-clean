"""Formula DSL: Excel semantics of the Python evaluator and the vocabulary guard."""

from __future__ import annotations

import pytest

from avm.reporting.book import Book, Cell
from avm.reporting.formula import (
    CEIL, IF, INDEX, INT, MAX, ROUND, SUMPRODUCT, Fn, FormulaError, Num, Ref, Rng, excel_round, lit, overlap,
)


def _book():
    b = Book()
    s = b.sheet("S")
    for c, v in enumerate([1.0, 2.0, 3.0]):
        s.put(0, c, Cell(kind="input", value=v))
    s.put(1, 0, Cell(kind="input", value=None))
    b.anchor("a", "S", 0, 0)
    b.anchor("blank", "S", 1, 0)
    return b


def test_excel_semantics():
    b = _book()
    assert excel_round(2.5, 0) == 3.0 and excel_round(-2.5, 0) == -3.0 and excel_round(1234567.5, -3) == 1235000.0
    assert INT(Num(-1.5)).ev(b) == -2.0 and CEIL(Num(2.1)).ev(b) == 3.0 and CEIL(Num(3.0)).ev(b) == 3.0
    rng = Rng(Ref("a"), Ref("a", dc=2))
    assert SUMPRODUCT(rng.gt(1) * rng).ev(b) == 5.0
    assert SUMPRODUCT(rng.gt(1)).ev(b) == 0.0  # booleans are not numbers inside SUMPRODUCT
    assert INDEX(rng, 3).ev(b) == 3.0
    assert IF(Num(1).gt(0), 7, Num(1) / 0).ev(b) == 7.0  # lazy
    with pytest.raises(FormulaError):
        (Num(1) / 0).ev(b)
    assert Ref("blank").eq("").ev(b) is True and (Ref("blank") + 1).ev(b) == 1.0
    assert overlap(6, 30, 1, 12).ev(b) == 6.0 and overlap(6, 30, 3, 12).ev(b) == 6.0 and overlap(6, 30, 4, 12).ev(b) == 0.0
    assert MAX(rng, 0).ev(b) == 3.0
    assert ROUND(Num(0.125), 2).xl(b) == "ROUND(0.125,2)"
    assert (Num(-2) * Ref("a")).xl(b) == "((-2)*S!$A$1)"
    assert lit("x").xl(b) == '"x"'


def test_disallowed_function_rejected():
    with pytest.raises(ValueError):
        Fn("XLOOKUP", 1)
    with pytest.raises(ValueError):
        Fn("PRODUCT", 1)


def test_cycle_detected():
    b = Book()
    s = b.sheet("S")
    b.anchor("x", "S", 0, 0)
    b.anchor("y", "S", 0, 1)
    s.put(0, 0, Cell(kind="formula", expr=Ref("y") + 1))
    s.put(0, 1, Cell(kind="formula", expr=Ref("x") + 1))
    with pytest.raises(FormulaError):
        b.evaluate("pure")
