"""Code review 2026-11-24: a latest T-12 with line items but no printed NOI / EGI / total opex is still capitalized."""

from datetime import date

from avm.contracts import BasePeriodSource, LineCode, PeriodType
from avm.ingest import operations as ops
from avm.ingest.operations import BaseSelection, Section, StatementLine


def _sel(lines):
    return BaseSelection(BasePeriodSource.TRAILING_12, date(2025, 10, 1), date(2026, 9, 30), PeriodType.ACTUAL,
                         tuple(StatementLine(c, c.value, sec, a, None, None) for c, sec, a in lines), 0.9)


def test_the_latest_t12_without_subtotals_is_derived_from_its_lines(monkeypatch):
    base = _sel([(LineCode.BASE_RENT, Section.REVENUE, 1000.0), (LineCode.REAL_ESTATE_TAXES, Section.OPEX, 300.0)])
    monkeypatch.setattr(ops, "latest_t12", lambda rows, provs, as_of: base)
    c = ops.cap_t12(["row"], [], [], [], base, date(2026, 10, 1))
    assert c is not None and c.noi == 700.0 and c.end == base.end and c.source == "operating_statement"


def test_a_printed_noi_stays_with_the_base_period(monkeypatch):
    base = _sel([(LineCode.BASE_RENT, Section.REVENUE, 1000.0), (LineCode.REAL_ESTATE_TAXES, Section.OPEX, 300.0),
                 (LineCode.NOI, Section.SUBTOTAL, 650.0)])
    monkeypatch.setattr(ops, "latest_t12", lambda rows, provs, as_of: base)
    assert ops.cap_t12(["row"], [], [], [], base, date(2026, 10, 1)) is None
