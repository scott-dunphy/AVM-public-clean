"""Cap NOI source (user, 2026-11-27): the most recent OSAR trailing 12 months NOI can be the direct cap's NOI."""

from datetime import date

from avm.contracts import BasePeriodSource, LineCode, PeriodType
from avm.ingest import operations as ops
from avm.ingest.operations import BaseSelection, Section, StatementLine


def _sel(end, noi, start=None):
    lines = (StatementLine(LineCode.BASE_RENT, "rent", Section.REVENUE, 1000.0, None, None),
             StatementLine(LineCode.REAL_ESTATE_TAXES, "taxes", Section.OPEX, 1000.0 - noi, None, None))
    return BaseSelection(BasePeriodSource.TRAILING_12, start or date(end.year - 1, end.month, 1), end,
                         PeriodType.ACTUAL, lines, 0.9)


def _patch(monkeypatch, ops_end, osar_end):
    ops_sel, osar_sel = _sel(ops_end, 500.0), _sel(osar_end, 700.0)
    monkeypatch.setattr(ops, "latest_t12", lambda rows, provs, as_of: osar_sel if rows == "osar" else ops_sel)


def test_osar_source_uses_the_osar_noi_even_when_the_statement_is_later(monkeypatch):
    _patch(monkeypatch, ops_end=date(2026, 9, 30), osar_end=date(2026, 6, 30))
    base = _sel(date(2026, 9, 30), 500.0)
    c = ops.cap_t12("ops", [], "osar", [], base, date(2026, 10, 1), source="osar")
    assert c is not None and c.source == "osar" and c.noi == 700.0 and c.end == date(2026, 6, 30)


def test_osar_source_without_osar_rows_falls_back_to_the_statement(monkeypatch):
    _patch(monkeypatch, ops_end=date(2026, 9, 30), osar_end=date(2026, 6, 30))
    base = _sel(date(2026, 3, 31), 400.0)
    c = ops.cap_t12("ops", [], [], [], base, date(2026, 10, 1), source="osar")
    assert c is not None and c.source == "operating_statement" and c.noi == 500.0


def test_default_source_is_the_operating_statement(monkeypatch):
    _patch(monkeypatch, ops_end=date(2026, 9, 30), osar_end=date(2026, 6, 30))
    base = _sel(date(2026, 3, 31), 400.0)
    c = ops.cap_t12("ops", [], "osar", [], base, date(2026, 10, 1))
    assert c is not None and c.source == "operating_statement" and c.noi == 500.0


def test_the_setting_defaults_to_the_operating_statement_and_is_per_run():
    from avm.contracts.config import Settings

    assert Settings().cap_noi_source == "operating_statement"
