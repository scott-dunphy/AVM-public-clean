"""Reporting (WP7): ``EngineResult`` -> per-loan workbook (F), bridge JSON and portfolio CSVs (C.10).

Modules: ``workbook`` (XlsxWriter writer), ``layout`` (tab/cell/named-range
assignment), ``formula``/``book`` (formula model with a Python evaluator),
``json_out``, ``portfolio_csv``, ``atomic`` (atomic replace), ``recalc``
(LibreOffice recalculation).  Never imports ``avm.engine`` (A.2).
"""
