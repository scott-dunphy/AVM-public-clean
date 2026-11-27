"""Plain string checks in the testkit (no regular expressions): fake names, number and cell shapes."""

from __future__ import annotations

from avm.testkit import defects as D
from avm.testkit import readback as R
from avm.testkit.files import _split_cell_ref, number_after
from avm.testkit.spec import has_fake_word, is_fake_name, is_fake_place


def test_fake_names():
    assert is_fake_name("Test Tenant 017") and is_fake_name("Sample Appraisal Co.") and is_fake_name("Test")
    assert not is_fake_name("Tester Co") and not is_fake_name("Real Tenant") and not is_fake_name("Test Café")
    assert has_fake_word("100 Sample Street") and has_fake_word("Unit 4, Test")
    assert not has_fake_word("100 Sampleton Rd") and not has_fake_word("x_Test") and not has_fake_word("Test2 Way")
    assert is_fake_place("Sampleton") and is_fake_place("Test Falls")
    assert not is_fake_place("Test  Falls") and not is_fake_place("Test Falls ") and not is_fake_place("Austin")


def test_numbers_and_cells():
    assert D._first_number("--5") == "-5" and D._first_number("-.5") == "-.5" and D._first_number("-.") is None
    assert D._first_number("1.2.3") == "1.2" and D._first_number("1,,2.") == "1,,2." and D._first_number("a-5") == "-5"
    assert D.parse_number("(1,200)") == -1200 and D.parse_number("85.0%") == 85.0
    assert _split_cell_ref("AB12") == ("AB", "12") and _split_cell_ref("a1") is None and _split_cell_ref("A") is None
    assert D._is_row_locator("Rent Roll!12:12") and D._is_row_locator("7:7") and not D._is_row_locator("A1:B2")
    assert D._is_sqm_text("1,114.84 sq m") and not D._is_sqm_text("1114.8 sq m")
    assert D._is_mdy_text("03/31/2027") and not D._is_mdy_text("3/31/2027")
    assert D._is_mon_yy("Mar-27") and not D._is_mon_yy("MAR-27")
    assert D._parens_end("($1,234.50)", 0) == 11 and D._parens_end("(1.)", 0) == -1
    assert D._has_cell_token("101 | Test\n102 | x", "102") and not D._has_cell_token("1010 | 101x", "101")
    assert D._variants("Test Tenant 017")[1] == "Test Tenant #17"


def test_appraisal_figures():
    page = "Occupancy: n/a Occupancy: 91.0% As-Is Market Value: $12,500,000 Net Operating Income (in_place): $1,234,567"
    assert number_after(page, "Occupancy: ", "0123456789.", "%") == "91.0"
    assert number_after(page, "As-Is Market Value: $") == "12,500,000"
    assert R._noi_figure(page) == "1,234,567" and R._noi_figure("Net Operating Income (): $5") is None
