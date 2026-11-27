"""The Value a Loan page's benchmark block wording (review 2026-11-25): quantity shown as a number, and the quarter lag
said as quarters before the as-of quarter."""

from pathlib import Path

VALUATE_JS = (Path(__file__).resolve().parents[2] / "avm" / "web" / "static" / "valuate.js").read_text()


def test_quantity_is_formatted_as_a_number_not_money():
    assert "${num(b.quantity)}" in VALUATE_JS
    assert "money(b.quantity)" not in VALUATE_JS


def test_quarter_lag_is_said_as_quarters_before_the_as_of_quarter():
    assert "quarter(s) before the as-of quarter" in VALUATE_JS
    assert "after the last on file" not in VALUATE_JS
