"""Workbook layout (F): the single place that assigns every cell of the per-loan workbook.

``build(result)`` turns an ``EngineResult`` into a ``Book`` model: tabs in the
F order, inputs as blue values, the model as live formulas (with the engine
value stored as cached value where the ``EngineResult`` has one), static
engine outputs in grey italic, and the named ranges that tests and WP7b rely
on.  Formulas follow section B; only the F vocabulary is used.

The layout never imports ``avm.engine``: it renders the result, it does not
re-run the engine.  The Python evaluation of the same formulas
(``Book.evaluate``) exists so the writer can cache a value in intermediate
cells the ``EngineResult`` does not carry, and so tests can recalculate.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel

from avm.contracts import (
    Approach,
    BridgeMode,
    CapSource,
    Cohort,
    EngineResult,
    Grid,
    GrowthKey,
    LineCode,
    PropertyType,
    Provenance,
    RecoverySource,
    RecoveryStructure,
    RentBasis,
    Sourced,
    SourceType,
    add_months,
    months_between,
    quarter_bounds,
)
from avm.contracts.enums import ROLL_MARKET_FIRST_TYPES, UNIT_KERNEL_TYPES, MarketRentSource
from avm.reporting import benchmark_tab, loan_tabs
from avm.reporting.book import Book, Cell
from avm.reporting.formula import (
    ABS,
    AND,
    CEIL,
    EDATE,
    EOMONTH,
    MONTH,
    YEAR,
    IF,
    INDEX,
    INT,
    MAX,
    MIN,
    POWER,
    ROUND,
    SUM,
    SUMPRODUCT,
    Expr,
    Num,
    Ref,
    Rng,
    lit,
    months_between_expr,
    overlap,
    total,
)
from avm.reporting.book import date_serial
from avm.validation.review_gate import review_status_label

DEFAULT_MTM_TERM = 6.0
"""MTM term when the library has none (mirrors avm.ingest.rent_roll.DEFAULT_MTM_TERM)."""

TABS: tuple[str, ...] = (
    "README",
    "Summary",
    "Inputs",
    "Assumptions",
    "RentRoll",
    "Rollover",
    "Opex",
    "Recoveries",
    "TenantRecoveries",
    "CashFlow",
    "DCF",
    "InPlaceCap",
    "Indexing",
    "Reconciliation",
    "Bridge",
    "Sensitivity",
    "Checks",
    "Provenance",
)
"""Tab names in workbook order (F)."""

README_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("What this is", (
        "This workbook values one loan's collateral property as of the as-of date, three ways, and blends them into one value.",
        "Every number is an input (blue), a live Excel formula (black), or a fixed engine figure (grey italic). Orange = an "
        "analyst override.",
        "Change a blue input and the formulas recalculate. The Python engine computed the same numbers; Checks shows workbook vs "
        "engine.",
        "Hover a header or row label with a red corner: the note says what the field is, how it is calculated, and what it feeds.",
    )),
    ("Where the inputs come from", (
        "Documents: the appraisal PDF, the rent roll and the operating statements were uploaded and read by MetIQ (AI). MetIQ "
        "sorts each file,",
        "then reads the rent-roll rows, the statement lines and the appraisal figures. No code parses or classifies a document.",
        "The prepare step's prepared_inputs.xlsx shows what was read, the tie-outs (stated vs recomputed totals) and the warnings.",
        "Base period: the trailing 12 months ending nearest the as-of date, combined from the statements' columns (TTM build).",
        "Market assumptions (market rent, downtime, renewal odds, TI, leasing commissions, growth, cap and discount rates) come "
        "from the",
        "assumption library by property type and market; Assumptions shows each value, its source and its allowed range.",
        "Appraisal: its value and date start the index approach and the bridge. NCREIF series give the market change since then.",
    )),
    ("How the value is built (tab by tab)", (
        "1. Inputs: property facts, the rent roll, base-period income and expenses, the appraisal figures.",
        "2. Assumptions: the market and leasing assumptions; Growth rows turn annual rates into period factors.",
        "3. RentRoll: one row per suite. Suites are grouped into cohorts by space type and lease-expiry year (office|2 = office "
        "space expiring",
        "   in year 2); vacant and month-to-month space get their own cohorts. Apartments, storage and seniors use a unit mix "
        "instead.",
        "4. Rollover: each cohort earns contract rent (with its steps) until expiry, then renews (renewal probability) or goes "
        "vacant for",
        "   the downtime and re-leases at market rent with free rent, TI and leasing commissions; each new lease is a "
        "generation (g1, g2).",
        "   Vacant space leases up toward stabilized occupancy.",
        "5. Opex: base-period expenses by line, grown each year; management fee = a percent of EGI.",
        "6. Recoveries: what tenants pay back under their leases (gross, base-year stop, NNN), on the recoverable expense pool.",
        "7. CashFlow: potential rent - vacancy - free rent + recoveries + other income - credit loss = EGI; EGI - opex = NOI;",
        "   NOI - TI - leasing commissions - reserves - capital items = cash flow.",
        "8. DCF: cash flows plus a terminal value (next-year NOI / exit cap, less selling costs) discounted at the discount rate.",
        "9. InPlaceCap: in-place NOI today (contract rent + recoveries + other income - credit loss - opex) / going-in cap rate.",
        "   Occupancy = occupied rent-roll area / NRA, where NRA is the larger of the property's NRA and the rent roll's total "
        "area.",
        "   Rent for every space on the rent roll (storage included) is contract rent; other income is only income with no "
        "space.",
        "10. Indexing: appraisal value x the NCREIF capital change for the property type and region from the appraisal date to "
        "the as-of date.",
        "11. Reconciliation: base weight x confidence (reduced by validation flags) = final weight; value = weighted average, "
        "rounded.",
        "    An approach that could not run (for example no reviewed appraisal) gets weight 0.",
        "12. Bridge: walks the appraisal value to today's value in steps (occupancy, rent, other income, expenses, cap rate, "
        "market).",
        "13. Sensitivity: the value at other discount, exit and cap rates.",
        "14. Checks: identities (EGI, NOI, cash flow, DCF, weights, bridge) and workbook vs engine; FALSE turns red. Flags are "
        "listed below them.",
        "15. Provenance: where every input came from (file, page or row, the words on the page, who or what extracted it).",
        "Summary: the final value, the three approach values and weights, and the key rates.",
    )),
    ("Reading the flags", (
        "Codes: V-IN-* inputs, V-EN-* engine, V-APP-* appraisal, V-AI-* AI reads. fail = an approach dropped or the loan not "
        "valued;",
        "warn = review it; info = for the record. A serious flag sets the review status to NEEDS_REVIEW.",
    )),
)
"""README tab text (``Layout.readme_tab``): how the workbook works, one line per cell."""

NAMED_RANGES: tuple[str, ...] = (
    "Val_Cap",
    "Val_DCF",
    "Val_Index",
    "Val_Reconciled",
    "NOI_InPlace",
    "NOI_Terminal",
    "Rate_Discount",
    "Rate_ExitCap",
    "Rate_CapInPlace",
    "Idx_A",
    "Bridge_Check",
    "Bridge_Steps",
    "CF_NOI",
    "CF_CashFlow",
    "Checks_AllPass",
)
"""Named ranges (F contract between WP7 and tests)."""


GROWTH_KEYS: tuple[GrowthKey, ...] = tuple(k for k in GrowthKey if k is not GrowthKey.NONE)

BEYOND_MONTHS = 1.0e9
"""Stand-in for ``x_0 = +inf`` (BEYOND cohorts never roll inside the horizon)."""

SCALAR_FIELDS: tuple[str, ...] = (
    "discount_rate", "going_in_cap_rate", "exit_cap_rate", "exit_cap_spread", "selling_cost_pct",
    "general_vacancy_pct", "credit_loss_pct", "stabilized_occupancy", "mgmt_fee_pct", "mgmt_fee_floor_pct", "reserve_rate",
    "market_recovery_efficiency", "ltl_burnoff_months", "stab_months", "concession_pct", "turnover_rate",
    "turn_cost_per_unit", "other_income_per_unit", "moveout_monthly", "ecri_annual", "move_in_discount",
    "anc_pct", "care_pct", "fee_per_move_in", "variable_share_default", "sales_psf", "occupancy_cost_ceiling",
)  # fmt: skip

UNIT_TYPE_FIELDS: tuple[str, ...] = (
    "market_rent", "renewal_probability", "downtime_months", "term_new_months", "term_renewal_months",
    "ti_new", "ti_renewal", "lc_new", "lc_renewal", "free_rent_new_months", "free_rent_renewal_months",
    "renewal_rent_adjustment", "in_place_escalation_pct", "lease_escalation_pct", "vacant_lease_up_months",
    "mtm_term_months",
)  # fmt: skip

SEVERITY_ORDER = ("fail", "warn", "info")

# RentRoll "Match basis": a suite's own match status in plain English (``Assumptions.suite_match_status``)
SUITE_MATCH_LABELS = {
    "named_suite": "Appraisal names the suite",
    "named_tenant": "Appraisal names the tenant",
    "floor": "By floor",
    "size_band": "By suite size",
    "space_type": "Only profile for its space type",
    "retail_role": "By retail role",
    "inferred": "Inferred by MetIQ",
    "none": "No match: space-type average",
    "average": "Average mode",
}

# column layout of the Inputs tab
IN_LABEL, IN_VALUE, IN_UNIT, IN_SRC, IN_FILE, IN_LOC, IN_AI, IN_REV = range(8)

_UNIT_FMT = {
    "rate": "rate",
    "share": "pct",
    "months": "num2",
    "usd": "money",
    "usd_psf_year": "money2",
    "usd_psf": "money2",
    "usd_unit_month": "money2",
    "usd_unit": "money2",
    "usd_kw": "money2",
    "usd_kw_year": "money2",
    "usd_kw_month": "money2",
    "sf": "int",
    "date": "date",
}


def _fmt_for_unit(unit: str | None) -> str:
    return _UNIT_FMT.get(unit or "", "num")


def _is_unit_market_rent_field(field: str) -> bool:
    """``unit_types.<u>.market_rent``, with or without the ``assumptions.`` prefix (the override loader accepts both)."""
    parts = field.split(".")
    if parts and parts[0] == "assumptions":
        parts = parts[1:]
    return len(parts) == 3 and parts[0] == "unit_types" and parts[2] == "market_rent"


def _suite_unit_type(s: Any) -> str | None:
    """A rent-roll suite's unit type: its cohort's (``"<unit type>|<bucket>"``), else the suite's own."""
    return s.cohort_id.split("|")[0] if s.cohort_id else s.unit_type


class Layout:
    """Builds the ``Book`` for one ``EngineResult``. Use ``build(result)``."""

    def __init__(self, result: EngineResult, mla_crosscheck: dict[str, Any] | None = None) -> None:
        self.r = result
        self.inp = result.inputs
        self.a = self.inp.assumptions
        # the other appraisal MLA mode's value (batch: ``mla_mode_crosscheck``); None when not run
        self.mla_cross = mla_crosscheck
        self.book = Book()
        for name in TABS:
            self.book.sheet(name)
        s = self.inp.settings
        # hold extended by the engine (rollover in the year after the set hold): the columns follow the effective hold
        self.ext = result.dcf.hold_extension_years if result.dcf is not None else 0
        self.grid = Grid.build(s.frequency, s.hold_years + self.ext, self.inp.analysis_start)
        self.K, self.N, self.m = self.grid.k, self.grid.n, self.grid.m
        self.Y = -(-self.K * self.m // 12)
        self.unit_kernel = self.inp.property.property_type in UNIT_KERNEL_TYPES
        # a lease signed but not started at as-of (Cohort.start_months): extra columns only when one exists
        self.has_later = any(c.start_months is not None for c in self.inp.cohorts)
        # a suite with its own lease terms is a cohort of its own (rent_roll.cohort_id_of, "|l:{suite}")
        self.has_own = any("|l:" in c.cohort_id for c in self.inp.cohorts)
        # suites with a printed rent schedule (Cohort.rent_steps): a cohort each, a steps table on RentRoll
        self.sched_suites = {sid for c in self.inp.cohorts if c.rent_steps for sid in c.suite_ids}
        self.has_sched = bool(self.sched_suites)
        self.sched_col = 22 if self.has_later else 21
        # appraisal MLA leasing profiles (leasing_terms_from_appraisal on): the profile columns on RentRoll, the profile
        # sections on Assumptions and the cross-check line on Summary exist only then (toggles off: unchanged workbook)
        self.has_mla = bool(self.a.leasing_profiles) or any(c.leasing_profile for c in self.inp.cohorts)
        self.suite_profile: dict[str, str] = {sid: c.leasing_profile for c in self.inp.cohorts if c.leasing_profile
                                              for sid in c.suite_ids}
        self.mla_col = 21 + int(self.has_later) + int(self.has_sched)  # RentRoll: "MLA profile", then "Match basis"
        # fixed-amount opex lines (not pct_of_egi), in input order as engine.opex.fixed_lines
        self.fixed_lines = [ln for ln in self.inp.opex_lines if ln.pct_of_egi is None]
        self.full = result.schedule is not None
        self.lines = dict(result.schedule.lines) if result.schedule is not None else {}
        tr = result.tenant_recoveries
        # tenant by tenant drives the recoveries line only when some tenant carries rent-roll terms (2026-11-23)
        self.tenant_path = tr is not None and tr.drives
        self._rows: dict[str, int] = {name: 0 for name in TABS}
        # the Loan and LoanSchedule tabs exist only for a schedule the formulas can mirror (plan 5.1)
        self._loan_on = loan_tabs.supported(self.r.debt)
        # the value benchmark block exists only for a benchmark that produced a range (docs/VALUE_BENCHMARK_PLAN 5.3)
        self._bench_on = self.r.benchmark is not None and self.r.benchmark.status == "ok"
        # a CBSA with no usable cell gets the block too, showing the cells tried (user decision 2026-11-25)
        self._bench_block = self._bench_on or (self.r.benchmark is not None and self.r.benchmark.status == "no_data"
                                               and self.r.benchmark.cbsa_code is not None)

    # ================================================================ low-level cell helpers

    def _put(self, sheet: str, row: int, col: int, cell: Cell, key: str | None) -> Ref | None:
        self.book.sheets[sheet].put(row, col, cell)
        if key is not None:
            return self.book.anchor(key, sheet, row, col)
        return None

    def label(self, sheet: str, row: int, col: int, text: Any, kind: str = "label") -> None:
        if text is None or text == "":
            return
        self.book.sheets[sheet].put(row, col, Cell(kind=kind, value=text))

    def text(self, sheet: str, row: int, col: int, value: Any) -> None:
        if value is None or value == "":
            return
        self.book.sheets[sheet].put(row, col, Cell(kind="text", value=value))

    def inp_cell(self, sheet: str, row: int, col: int, value: Any, fmt: str | None = None,
                 key: str | None = None, override: bool = False) -> Ref | None:
        return self._put(sheet, row, col, Cell(kind="input", value=value, fmt=fmt, override=override), key)

    def static(self, sheet: str, row: int, col: int, value: Any, fmt: str | None = None, key: str | None = None) -> Ref | None:
        return self._put(sheet, row, col, Cell(kind="static", value=value, fmt=fmt), key)

    def f(self, sheet: str, row: int, col: int, expr: Any, fmt: str | None = None, key: str | None = None,
          engine: Any = ...) -> Ref | None:
        cell = Cell(kind="formula", expr=lit(expr), fmt=fmt)
        if engine is not ...:
            cell.engine = engine
        return self._put(sheet, row, col, cell, key)

    def R(self, key: str) -> Ref:
        return Ref(key)

    def P(self, key: str, t: int) -> Ref:
        """Period cell ``t`` (1-based) of a period row anchored at ``key``."""
        return Ref(key, dc=t - 1)

    def PR(self, key: str, t0: int = 1, t1: int | None = None) -> Rng:
        return Rng(Ref(key, dc=t0 - 1), Ref(key, dc=(self.K if t1 is None else t1) - 1))

    def col_range(self, key: str, n_rows: int, dc: int = 0) -> Rng:
        """Column ``dc`` of ``n_rows`` contiguous rows starting at anchor ``key``."""
        return Rng(Ref(key, dc=dc), Ref(key, dc=dc, dr=n_rows - 1))

    def opt(self, key: str, default: float = 0.0) -> Expr:
        """Reference if the anchor exists, else a literal default (missing optional assumption)."""
        return Ref(key) if self.book.has(key) else Num(default)

    def lk_key(self, u: str, field: str, profile: str | None = None) -> str:
        """Anchor of a cohort's leasing parameter: the appraisal MLA profile's ``lp.{profile}.{field}`` when the cohort
        carries one that is in ``Assumptions.leasing_profiles``, else the unit type's ``ut.{u}.{field}`` (library), as
        ``revenue_leased._params`` does."""
        if profile is not None and profile in self.a.leasing_profiles:
            return f"lp.{profile}.{field}"
        return f"ut.{u}.{field}"

    def lk(self, u: str, field: str, profile: str | None = None) -> Expr:
        """A cohort's leasing parameter (see ``lk_key``); 0 when the anchor is absent, as ``opt``."""
        return self.opt(self.lk_key(u, field, profile))

    def next_row(self, sheet: str, n: int = 1) -> int:
        r = self._rows[sheet]
        self._rows[sheet] = r + n
        return r

    def title(self, sheet: str, text: str, sub: str | None = None) -> None:
        r = self.next_row(sheet)
        self.label(sheet, r, 0, text, kind="title")
        if sub:
            self.label(sheet, r, 3, sub, kind="label")
        self.next_row(sheet)

    def header_row(self, sheet: str, labels: tuple[str, ...], row: int | None = None) -> int:
        """Header labels from column 0 on ``row`` (default: the next row); returns the row."""
        r = self.next_row(sheet) if row is None else row
        for c, h in enumerate(labels):
            self.label(sheet, r, c, h, kind="header")
        return r

    def section(self, sheet: str, text: str) -> int:
        self.next_row(sheet)
        r = self.next_row(sheet)
        self.label(sheet, r, 0, text, kind="header")
        return r

    def period_header(self, sheet: str, col0: int, prefix: str, with_dates: bool = True) -> int:
        """Rows ``t`` and ``year`` (formulas) plus period start/end dates; anchors ``{prefix}.t``/``.y``."""
        r = self.next_row(sheet)
        self.label(sheet, r, col0 - 1, "Period t", kind="header")
        for t in range(1, self.K + 1):
            expr = Num(1) if t == 1 else self.P(f"{prefix}.t", t - 1) + 1
            self.f(sheet, r, col0 + t - 1, expr, "int", key=f"{prefix}.t" if t == 1 else None)
        r2 = self.next_row(sheet)
        self.label(sheet, r2, col0 - 1, "Analysis year y(t)", kind="header")
        for t in range(1, self.K + 1):
            self.f(sheet, r2, col0 + t - 1, CEIL(self.P(f"{prefix}.t", t) * Ref("in.m") / 12), "int",
                   key=f"{prefix}.y" if t == 1 else None)
        if with_dates:
            r3 = self.next_row(sheet)
            r4 = self.next_row(sheet)
            self.label(sheet, r3, col0 - 1, "Start")
            self.label(sheet, r4, col0 - 1, "End")
            a0, m = Ref("in.analysis_start"), Ref("in.m")
            for p in self.grid.periods:
                tt = self.P(f"{prefix}.t", p.t)
                self.f(sheet, r3, col0 + p.t - 1, EDATE(a0, (tt - 1) * m), "date", engine=date_serial(p.start))
                self.f(sheet, r4, col0 + p.t - 1, EDATE(a0, tt * m) - 1, "date", engine=date_serial(p.end))
        return r

    def period_row(self, sheet: str, col0: int, label: str, key: str, fn, fmt: str = "money",
                   engine: tuple[float, ...] | None = None, row: int | None = None, desc: str | None = None) -> int:
        """One row of K period formulas ``fn(t)``; engine values cached when given."""
        r = self.next_row(sheet) if row is None else row
        self.label(sheet, r, 0, label)
        if desc:
            self.label(sheet, r, 1, desc)
        for t in range(1, self.K + 1):
            eng = engine[t - 1] if engine is not None else ...
            self.f(sheet, r, col0 + t - 1, fn(t), fmt, key=key if t == 1 else None, engine=eng)
        return r

    def note(self, sheet: str, text: str) -> int:
        r = self.next_row(sheet)
        self.label(sheet, r, 0, text, kind="note")
        return r

    # ================================================================ build

    def build(self) -> Book:
        self.readme_tab()
        self.inputs_tab()
        self.assumptions_tab()
        self.rentroll_tab()
        if self.full:
            if self.unit_kernel:
                self.unit_revenue_tab()
            else:
                self.rollover_tab()
            self.opex_tab()
            self.recoveries_tab()
            self.tenant_recoveries_tab()
            self.cashflow_tab()
            self.dcf_tab()
            self.inplace_tab()
            self.indexing_tab()
            self.reconciliation_tab()
            self.bridge_tab()
            self.sensitivity_tab()
        else:
            self.not_produced_tabs()
        if self._loan_on:
            loan_tabs.build(self, self.r.debt)
        self.checks_tab()
        self.provenance_tab()
        self.summary_tab()
        self._widths()
        annotate(self.book)
        missing = [n for n in NAMED_RANGES if n not in self.book.names]
        if missing:  # pragma: no cover - layout bug
            raise AssertionError(f"named ranges not assigned: {missing}")
        return self.book

    # ================================================================ README

    def readme_tab(self) -> None:
        """How the workbook works, in plain words (2026-11-21, user: "add a readme to the excel also that explains how
        the whole thing works").  Text only: no cell here is referenced by a formula."""
        sh = "README"
        p, meta = self.inp.property, self.r.meta
        self.title(sh, "README - how this valuation workbook works")
        self.text(sh, self.next_row(sh), 0, f"Loan {self.inp.loan_id}  |  {p.property_name}  |  {p.property_type.value}  |  "
                                            f"as of {self.inp.as_of.isoformat()}  |  status {meta.status.value}")
        if self.r.reconciliation is not None:
            used = ", ".join(f"{a.approach.value} {a.weight:.0%}" for a in self.r.reconciliation.approaches if a.weight > 0)
            dropped = ", ".join(a.approach.value for a in self.r.reconciliation.approaches if a.weight <= 0)
            self.text(sh, self.next_row(sh), 0, f"Approaches used (final weight): {used or 'none'}"
                                                + (f".  Not used: {dropped} (see Checks for the flag that dropped it)."
                                                   if dropped else "."))
        for head, lines in README_SECTIONS:
            self.section(sh, head)
            for ln in lines:
                self.text(sh, self.next_row(sh), 0, ln)

    # ================================================================ Inputs

    def _prov_cols(self, sheet: str, row: int, prov: Provenance | None) -> None:
        if prov is None:
            return
        self.text(sheet, row, IN_SRC, prov.source_type.value)
        self.text(sheet, row, IN_FILE, prov.source_file)
        self.text(sheet, row, IN_LOC, prov.locator)
        self.text(sheet, row, IN_AI, "AI" if prov.ai_extracted else None)
        self.text(sheet, row, IN_REV, prov.reviewed_by)

    def in_row(self, label: str, key: str | None, value: Any, unit: str | None = None, fmt: str | None = None,
               prov: Provenance | None = None, formula: Expr | None = None, override: bool = False) -> int:
        sh = "Inputs"
        r = self.next_row(sh)
        self.label(sh, r, IN_LABEL, label)
        if formula is not None:
            self.f(sh, r, IN_VALUE, formula, fmt or _fmt_for_unit(unit), key=key)
        elif value is None:
            if key is not None:  # keep the anchor: blank input
                self.inp_cell(sh, r, IN_VALUE, None, fmt or _fmt_for_unit(unit), key=key)
        else:
            if isinstance(value, bool):
                value = 1.0 if value else 0.0
                unit = unit or "flag"
            self.inp_cell(sh, r, IN_VALUE, value, fmt or _fmt_for_unit(unit), key=key, override=override)
        self.text(sh, r, IN_UNIT, unit)
        self._prov_cols(sh, r, prov)
        return r

    def in_sourced(self, label: str, key: str, s: Sourced | None, fmt: str | None = None) -> int:
        if s is None:
            return self.in_row(label, key, None, None, fmt)
        return self.in_row(label, key, s.value, s.unit, fmt, s.prov,
                           override=s.prov.source_type.value == "override")

    def inputs_tab(self) -> None:
        sh, inp, p = "Inputs", self.inp, self.inp.property
        self.title(sh, f"Inputs - {inp.loan_id}", "blue = input value; provenance columns are text")
        r = self.header_row(sh, ("Item", "Value", "Unit", "Source type", "Source file", "Locator", "AI", "Reviewed by"))

        self.section(sh, "Property")
        self.in_row("Loan id", None, inp.loan_id)
        self.in_row("Property name", "in.name", p.property_name)
        self.in_row("Address", None, ", ".join(x for x in (p.address, p.city, p.state, p.zip) if x))
        self.in_row("CBSA", None, p.cbsa_code)
        self.in_row("Property type", "in.ptype", p.property_type.value)
        self.in_row("Subtype", None, p.subtype)
        self.in_row("Quality score (1-5)", "in.quality", p.quality_score, "score", "num2")
        self.in_row("NRA", "in.nra", p.nra_sf, "sf", "int")
        self.in_row("Unit count", "in.units", p.unit_count, "units", "int")
        self.in_row("Critical load (informational; data center runs on the SF basis)", "in.critical_kw", p.critical_kw, "kw", "num")
        self.in_row("Anchor-owned SF (excluded from NRA)", None, p.anchor_owned_sf or None, "sf", "int")
        self.in_row("Year built", None, p.year_built, None, "int")
        self.in_row("Fiscal year end month", None, p.fiscal_year_end_month, None, "int")
        qty, qty_unit = self._model_quantity()
        self.in_row("Model quantity (occupancy denominator)", "in.qty", qty, qty_unit, "num")
        rqty, rqty_unit = self._reserve_quantity()
        self.in_row("Reserve quantity", "in.res_qty", rqty, rqty_unit, "num")

        self.section(sh, "Dates and settings")
        st = inp.settings
        self.in_row("As-of date", "in.as_of", inp.as_of, "date", "date")
        # periods.analysis_start_for: as_of + 1 day snapped to the next month start = EOMONTH(as_of, 0) + 1
        self.in_row("Analysis start", "in.analysis_start", None, "date", "date",
                           formula=EOMONTH(Ref("in.as_of"), 0) + 1)
        self.in_row("Frequency", "in.freq", st.frequency.value)
        self.in_row("Months per period m", "in.m", None, "months", "int",
                    formula=IF(Ref("in.freq").eq("quarterly"), 3, 12))
        self.in_row("Period length in years (Delta)", "in.delta", None, "years", "num",
                    formula=Ref("in.m") / 12)
        self.in_row("Hold years (setting)", "in.hold_set", st.hold_years, "years", "int")
        x = st.hold_extension_noi_drop
        self.in_row("Hold extension on (run setting)", "in.hold_on", x is not None, "flag", "int")
        self.in_row("Hold extension: forward-year NOI drop limit", "in.hold_x", 0.0 if x is None else x, "pct")
        self.in_row("Hold extended by (engine decision)", "in.hold_ext", self.ext, "years", "int")
        self.in_row("Hold years", "in.hold", None, "years", "int", formula=Ref("in.hold_set") + Ref("in.hold_ext"))
        self.in_row("Hold periods N", "in.N", None, "periods", "int", formula=Ref("in.hold") * 12 / Ref("in.m"))
        self.in_row("Projected periods K", "in.K", None, "periods", "int", formula=Ref("in.N") + 12 / Ref("in.m"))
        self.in_row("Discount timing", "in.timing", st.discount_timing.value)
        self.in_row("Mid-period flag", "in.mid", None, "flag", "int", formula=IF(Ref("in.timing").eq("mid"), 1, 0))
        self.in_row("Terminal NOI basis", "in.term_basis", st.terminal_noi_basis.value)
        self.in_row("Final-year terminal flag", "in.term_final", None, "flag", "int",
                    formula=IF(Ref("in.term_basis").eq("final_year"), 1, 0))
        self.in_row("Cap NOI net of reserves", "in.cap_net_res", st.cap_noi_net_of_reserves, "flag", "int")
        self.in_row("Recoveries (run setting)", None, "trailing-12 ratio" if self.inp.recovery.structure_basis == "t12_ratio"
                    else "modeled" + (" (trailing-12 ratio asked for: no statement or unit kernel)"
                                      if st.recoveries_t12_ratio else ""))
        ix = st.index
        self.in_row("Index basis", None, ix.basis.value)
        self.in_row("Embed NCREIF series", None, "yes" if ix.embed_series else "no")
        rd = st.rounding
        self.in_row("Rounding threshold", "in.round_thr", rd.threshold, "usd", "money")
        self.in_row("Rounding digits at or above threshold", "in.round_hi", rd.digits_at_or_above, None, "int")
        self.in_row("Rounding digits below threshold", "in.round_lo", rd.digits_below, None, "int")
        self.in_row("Never-rolls expiry stand-in (BEYOND)", "in.inf", BEYOND_MONTHS, "months", "num")
        self.in_row("MTM term when the library has none (months)", "in.mtm_default", DEFAULT_MTM_TERM, "months", "num")

        self.section(sh, "Base period (B.4)")
        bp = inp.base_period
        self.in_row("Base period start", "in.bp_start", bp.start, "date", "date")
        self.in_row("Base period end", "in.bp_end", bp.end, "date", "date")
        self.in_row("Source", None, bp.source.value)
        self.in_row("Period type", None, bp.period_type.value)
        self.in_row("Fiscal year", None, bp.fiscal_year_label, None, "int")
        self.in_row("Base-period occupancy (physical)", "in.bp_occ", bp.occupancy, "share", "pct")
        self.in_row("Base-period NOI (T-12)", "in.bp_noi", bp.noi, "usd", "money")
        self.in_row("Base-period EGI", None, bp.egi, "usd", "money")
        self.in_row("Base-period total opex", None, bp.total_opex, "usd", "money")
        rip = self.r.in_place if self.r is not None else None
        cap_t12 = rip.noi_capitalized if rip is not None else None
        self.in_row("Direct cap NOI: " + (rip.noi_basis if rip is not None and rip.noi_basis else "none"),
                    "in.cap_t12", cap_t12, "usd", "money")

        self.section(sh, "Base-period statement lines (annual $, unrestated)")
        for ln in inp.opex_lines:
            self.in_row(f"Opex: {ln.label}", f"in.ox.{ln.code.value}", ln.statement_amount, "usd", "money", ln.prov)
            self.in_row(f"  restatement gap months ({ln.code.value})", f"in.oxgap.{ln.code.value}", ln.gap_months,
                        "months", "num2")
        for ln in inp.other_income_lines:
            self.in_row(f"Other income: {ln.label}", f"in.oi.{ln.code}", ln.statement_amount, "usd", "money", ln.prov)
            self.in_row(f"  restatement gap months ({ln.code})", f"in.oigap.{ln.code}", ln.gap_months, "months", "num2")

        self.section(sh, "Recovery calibration (B.5)")
        rc = inp.recovery
        self.in_row("Recovery structure", "in.rec_struct", rc.structure.value, prov=rc.prov)
        self.in_row("Calibration source", "in.rec_source", rc.source.value)
        self.in_row("Recovery efficiency (as calibrated)", "in.rec_eff", rc.efficiency, "share", "pct", rc.prov,
                    override=rc.source is RecoverySource.OVERRIDE)
        self.in_row("Market recovery efficiency (rolled space)", "in.rec_eff_mkt", rc.eff_market, "share", "pct")
        self.in_row("Reimbursements (history)", "in.reimb_hist", rc.reimb_hist, "usd", "money")
        self.in_row("Recoverable opex (history; recovery pool, grossed up when G > 0)", "in.recopex_hist", rc.rec_opex_hist, "usd",
                    "money")
        self.in_row("Occupancy (history, physical)", "in.occ_hist", rc.occ_hist, "share", "pct")
        self.in_row("Efficiency clamp maximum", "in.eff_cap", 1.10, "share", "pct")
        self.in_row("Calibrated base-year stop Stop_0 (blank = RecOpex_base x (1 - eff))", "in.base_stop", rc.base_stop, "usd",
                    "money", rc.prov)
        self.in_row("Pass-through share b (blank = 1)", "in.stop_share", rc.stop_share, "share", "pct", rc.prov)
        self.in_row("Gross-up occupancy G (appraisal convention; 0 = none)", "in.gu_occ", rc.gross_up_occupancy or 0.0,
                    "share", "pct")
        self.in_row("Base occupancy used for gross-up = IF(base occupancy > 0, base occupancy, 1)", "in.gu_bp", None, "share",
                    "pct", formula=IF(Ref("in.bp_occ").gt(0), Ref("in.bp_occ"), 1))
        self.in_row("RUBS efficiency", "in.eff_util", rc.eff_util, "share", "pct")
        self.in_row("Power pass-through", "in.ppt", rc.power_pass_through, "flag", "int")
        self.in_row("Power efficiency", "in.eff_power", rc.eff_power if rc.eff_power is not None else 1.0, "share", "pct")
        self.in_row("Power markup", "in.power_markup", rc.power_markup or 0.0, "share", "pct")

        self.section(sh, "Capital items (dated, nominal $)")
        self.in_row("Cap-deduction window (months from analysis start)", "in.deduct_window", 24.0, "months", "int")
        r = self.header_row(sh, ("Description", "Amount", "Date", "Months from start x", "Period per(x)"))
        items = inp.capital_items
        if not items:
            r = self.next_row(sh)
            self.label(sh, r, 0, "(none)")
            self.inp_cell(sh, r, 1, 0.0, "money", key="in.ci.amt")
            self.inp_cell(sh, r, 3, -1.0, "num2", key="in.ci.x")
            self.static(sh, r, 4, 0, "int", key="in.ci.per")  # 0 = not booked
            self.n_ci = 1
        else:
            for i, ci in enumerate(items):
                r = self.next_row(sh)
                self.label(sh, r, 0, ci.description)
                self.inp_cell(sh, r, 1, ci.amount, "money", key="in.ci.amt" if i == 0 else None)
                self.inp_cell(sh, r, 2, ci.date, "date")
                x = months_between(inp.analysis_start, ci.date)
                a0, d = Ref("in.analysis_start"), Ref("in.ci.amt", dc=1, dr=i)
                self.f(sh, r, 3, IF(d.ge(a0), months_between_expr(a0, d), -months_between_expr(d, a0)), "num2",
                       key="in.ci.x" if i == 0 else None, engine=x)
                # engine.capital: x < 0 books in period 1; x >= K*m is past the horizon (0 = not booked)
                xi, km = Ref("in.ci.x", dr=i), Ref("in.K") * Ref("in.m")
                self.f(sh, r, 4, IF(xi.ge(km), 0, IF(xi.lt(0), 1, MIN(Ref("in.K"), INT(xi / Ref("in.m")) + 1))), "int",
                       key="in.ci.per" if i == 0 else None)
                if ci.prov is not None:
                    self.text(sh, r, 5, ci.prov.locator)
            self.n_ci = len(items)

        self.section(sh, "Origination (reviewed appraisal)")
        o = inp.origination
        if o is None:
            self.note(sh, "No reviewed appraisal extract: index approach and bridge not produced (V-APP-01).")
        else:
            self.in_sourced("Appraised value V0", "in.o_value", o.value)
            self.in_row("Appraisal effective date d0", "in.o_date", o.date, "date", "date")
            self.in_sourced("Appraisal NOI", "in.o_noi", o.noi)
            self.in_row("NOI basis", None, o.noi_basis.value)
            self.in_sourced("Appraisal cap rate", "in.o_cap", o.cap_rate)
            self.in_sourced("Appraised occupancy", "in.o_occ", o.occupancy)
            self.in_row("Quantity at origination", "in.o_qty", o.quantity, "qty", "num")
            self.in_sourced("Rent + recoveries net of vacancy/credit", "in.o_rrnet", o.rent_and_recoveries_net)
            for lbl, key, s in (("Base rent", "in.o_base_rent", o.base_rent), ("Recoveries", "in.o_rec", o.recoveries),
                                ("Other income", "in.o_other", o.other_income), ("EGI", "in.o_egi", o.egi),
                                ("Vacancy", "in.o_vac", o.vacancy_pct), ("Total opex", "in.o_opex", o.total_opex),
                                ("Appraisal discount rate", "in.o_dr", o.discount_rate),
                                ("Appraisal exit cap", "in.o_xc", o.exit_cap_rate)):
                self.in_sourced(lbl, key, s)
            # Engine convention (indexing.YEAR_DAYS, the sigma of B.11): days / 365.25, not months / 12.
            self.in_row("Years from origination to as-of", "in.o_years", None, "years", "num2",
                        formula=(Ref("in.as_of") - Ref("in.o_date")) / 365.25)

        self.section(sh, "Loan")
        ln = inp.loan
        self.in_row("Servicer", None, ln.servicer if ln else None)
        self.in_row("Current balance", "in.balance", ln.current_balance if ln else None, "usd", "money")
        self.in_row("Maturity date", None, ln.maturity_date if ln else None, "date", "date")
        self.in_row("Origination loan amount", None, ln.origination_loan_amount if ln else None, "usd", "money")

    @property
    def dc_power(self) -> bool:
        """Data center: the power line and its reimbursement scale with leased SF (data_center.power_scale, SF basis)."""
        return self.inp.property.property_type is PropertyType.DATA_CENTER

    def _model_quantity(self) -> tuple[float, str]:
        p = self.inp.property
        if self.unit_kernel:
            units = sum(u.units for u in self.inp.unit_mix) or p.unit_count or 1  # as UnitModule.reserve_quantity
            return float(units), "units"
        return float(p.nra_sf), "sf"

    def _reserve_quantity(self) -> tuple[float, str]:
        p = self.inp.property
        if p.property_type in (PropertyType.MULTIFAMILY, PropertyType.SENIORS, PropertyType.HOTEL):
            return self._model_quantity()  # a hotel's reserve is per key (hotel.py: UnitModule.reserve_quantity)
        return float(p.nra_sf), "sf"

    # ================================================================ Assumptions

    def assumptions_tab(self) -> None:
        sh, a = "Assumptions", self.a
        self.title(sh, "Assumptions", "value used = blue input (orange = override); positioned = formula (B.14)")
        self.section(sh, "Scalars (value used by the model)")
        r = self.header_row(sh, ("Field", "Unit type", "Value used", "Unit", "Source type", "Resolution level", "Locator"))
        for name in SCALAR_FIELDS:
            s = getattr(a, name)
            if s is None:
                continue
            self._as_row(sh, name, None, s, f"as.{name}")
        for name, s in a.extra.items():
            self._as_row(sh, name, None, s, f"as.extra.{name}")
        # Rate_ExitCap: the exit_cap_rate input itself, or (spread form) the going-in + spread formula (B.7)
        if a.exit_cap_rate is not None:
            self.exit_key = "as.exit_cap_rate"
        else:
            r = self.next_row(sh)
            self.label(sh, r, 0, "exit_cap = going_in_cap_rate + exit_cap_spread")
            self.f(sh, r, 2, Ref("as.going_in_cap_rate") + Ref("as.exit_cap_spread"), "rate", key="as.exit_cap")
            self.text(sh, r, 3, "rate")
            self.exit_key = "as.exit_cap"
        self.book.name("Rate_ExitCap", sh, *self.book.anchors[self.exit_key][1:])
        self.book.name("Rate_Discount", sh, *self.book.anchors["as.discount_rate"][1:])

        if a.unit_types:
            self.section(sh, "Leasing parameters by unit type (B.2)")
            r = self.header_row(sh, ("Field", "Unit type", "Value used", "Unit", "Source type", "Resolution level", "Locator"))
            # retail/mall: assumptions.extra anchor_renewal_probability replaces the anchor row's renewal probability
            # (RetailModule._unit_overrides); the value used is that one
            anchor_p = (a.extra.get("anchor_renewal_probability")
                        if self.inp.property.property_type in (PropertyType.RETAIL, PropertyType.MALL) else None)
            mf = self.inp.property.property_type in ROLL_MARKET_FIRST_TYPES
            mix = {m.unit_type: m for m in self.inp.unit_mix}
            for u, uta in a.unit_types.items():
                for name in UNIT_TYPE_FIELDS:
                    s = getattr(uta, name)
                    label = name
                    if u == "anchor" and name == "renewal_probability" and anchor_p is not None:
                        s, label = anchor_p, f"{name} (anchor_renewal_probability, extra)"
                    if name == "market_rent" and s is not None and u in a.market_rent_basis \
                            and s.prov.resolution_level == MarketRentSource.APPRAISAL_INDEXED.value:
                        # indexed appraisal market rent (plan 3.10, P3): the basis block; the figure is the formula
                        self._market_rent_basis_rows(sh, u, s, a.market_rent_basis[u])
                        continue
                    if mf and name == "market_rent" and s is not None:
                        # unit-kernel market rent is the unit mix's (rent roll, indexed appraisal, else library); an override is not used
                        # (2026-11-25, user).  The value used is the unit-mix figure, so the formulas that read this
                        # cell see what the engine used.
                        if s.prov.source_type is SourceType.OVERRIDE:
                            self._mf_override_not_used_row(sh, u, s)
                            if u in mix:  # the anchor still carries the figure used (the formulas read it)
                                self._mf_market_rent_row(sh, u, mix[u])
                            continue
                        if u in mix:
                            self._mf_market_rent_row(sh, u, mix[u])
                            continue
                    if s is not None:
                        self._as_row(sh, label, u, s, f"ut.{u}.{name}")
            if anchor_p is not None and "anchor" not in a.unit_types:
                # junior_anchor inherits anchor_renewal_probability even when unit_types has no anchor row (LeasedModule)
                self._as_row(sh, "renewal_probability (anchor_renewal_probability, extra)", "anchor", anchor_p,
                             "ut.anchor.renewal_probability")
            if mf:  # a unit type in the unit mix with no unit_types entry (its market rent is in the mix only)
                for u, m in mix.items():
                    if u not in a.unit_types or a.unit_types[u].market_rent is None:
                        self._mf_market_rent_row(sh, u, m)

        if self.has_mla:
            self._profile_sections(sh)

        self.growth_block()

        if a.resolved:
            self.section(sh, "Resolved library values (low / base / high, quality positioning)")
            r = self.next_row(sh)
            hdr = ("Field", "Unit type", "Year", "Low", "Base", "High", "Quality", "Direction", "Positioned",
                   "Resolution level", "Source", "As of", "Source quality", "Locator", "Overridden")
            self.header_row(sh, hdr, r)
            for ra in a.resolved:
                self._resolved_row(sh, ra)

        if self.inp.overrides:
            self.section(sh, "Overrides applied (C.2)")
            r = self.header_row(sh, ("Field", "Value", "Reason", "Expires", "Author", "Created"))
            mf = self.inp.property.property_type in ROLL_MARKET_FIRST_TYPES
            for ov in self.inp.overrides:
                r = self.next_row(sh)
                ignored = mf and _is_unit_market_rent_field(ov.field)  # shown as not used (2026-11-25)
                self.label(sh, r, 0, f"{ov.field} (not used: unit-kernel market rent comes from the rent roll, the indexed appraisal or the library)"
                           if ignored else ov.field)
                if ignored:
                    self.text(sh, r, 1, "not used")
                else:
                    v = ov.value if isinstance(ov.value, (int, float, str, bool)) else str(ov.value)
                    self.inp_cell(sh, r, 1, v, "num", override=True)
                self.text(sh, r, 2, ov.reason)
                self.inp_cell(sh, r, 3, ov.expires, "date", override=True)
                self.text(sh, r, 4, ov.author)
                self.inp_cell(sh, r, 5, ov.created, "date", override=True)

    def _profile_sections(self, sh: str) -> None:
        """Leasing parameters by appraisal MLA profile (``Assumptions.leasing_profiles``, keyed ``lp.{id}.{field}``).

        One block per profile: a header row (its label, base unit type, scope, match basis, suites and printed page),
        then every leasing field with its value used, the resolution and the appraisal page and quote it came from.
        A profile's market rent with an indexed basis (``market_rent_basis["lp:{id}"]``) gets the basis rows, as a unit
        type's does.  Only shown while ``leasing_terms_from_appraisal`` is on (``has_mla``)."""
        self.section(sh, "Leasing parameters by appraisal MLA profile")
        self.header_row(sh, ("Field", "Profile", "Value used", "Unit", "Source type", "Resolution level", "Locator",
                             "Appraisal quote"))
        info_all = self.a.leasing_profile_info
        for pid, uta in self.a.leasing_profiles.items():
            info = info_all.get(pid)
            r = self.next_row(sh)
            basis = "; ".join(x for x in (
                info.scope if info is not None else "",
                f"match {info.match_status}" if info is not None and info.match_status else "",
                f"suites {', '.join(info.matched_suites)}" if info is not None and info.matched_suites else "",
                f"source {info.source}" if info is not None and info.source else "",
            ) if x)
            base = f", base unit type {info.base_unit_type}" if info is not None else ""
            self.label(sh, r, 0, f"Profile {pid}: {info.label if info is not None else pid}{base}")
            self.text(sh, r, 1, pid)
            self.text(sh, r, 6, basis or None)
            self.text(sh, r, 7, f"appraisal page {info.page}" if info is not None and info.page else None)
            from avm.reporting.notes import note_for

            for name in UNIT_TYPE_FIELDS:
                s = getattr(uta, name)
                if s is None:
                    continue
                if name == "market_rent" and f"lp:{pid}" in self.a.market_rent_basis:
                    self._market_rent_basis_rows(sh, pid, s, self.a.market_rent_basis[f"lp:{pid}"],
                                                 mrb_id=f"lp.{pid}", mr_key=f"lp.{pid}.market_rent")
                    continue
                r = self.next_row(sh)
                self.label(sh, r, 0, name)
                # the comment names the profile and its appraisal page, then the field's own note (notes.NOTES)
                page = f", appraisal page {info.page}" if info is not None and info.page else ""
                lab = info.label if info is not None else pid
                own = note_for("Assumptions", name) or ""
                self.book.sheets[sh].cells[(r, 0)].comment = f"Appraisal MLA profile {pid} ({lab}{page}). {own}"
                self.text(sh, r, 1, pid)
                self.inp_cell(sh, r, 2, s.value, _fmt_for_unit(s.unit), key=f"lp.{pid}.{name}")
                self.text(sh, r, 3, s.unit)
                self.text(sh, r, 4, s.prov.source_type.value)
                self.text(sh, r, 5, s.prov.resolution_level)
                self.text(sh, r, 6, s.prov.locator)
                self.text(sh, r, 7, s.prov.raw_text)

    def _market_rent_basis_rows(self, sh: str, u: str, s: Sourced, b: Any, *, mrb_id: str | None = None,
                                mr_key: str | None = None) -> None:
        """Indexed appraisal market rent (plan 3.10, P3; 2026-11-25 workbook review): the MLA growth shown step by step.

        Inputs first: the MLA figure (with its page and quote), the date of value, the analysis start, the rent index
        vintage and level.  Then, for a grown figure, one row per period of the chain: the quarter, its growth rate (an
        input from the uploaded index), the window's days in the period, the fraction ``days in window / days in period``,
        the growth applied ``(1 + rate) ^ fraction`` and the running product.  An extension quarter (past the series end)
        has its own row at the library year-1 rate.  The final factor is the product rounded to six places (as the engine
        stores it) and the unit type's ``ut.<u>.market_rent`` anchor is ``MLA x final factor``.  A figure dated after the
        analysis start is used unadjusted: factor 1 and the reason."""
        from avm.reporting.book import date_serial
        from avm.reporting.formula import MAX, MIN, POWER, ROUND

        # ``u`` labels the rows; the anchors are ``mrb.{mrb_id}.*`` and the figure ``mr_key`` (an appraisal profile's
        # ``lp.{id}`` basis, or the unit type's ``ut.{u}`` basis by default)
        mrb_id = u if mrb_id is None else mrb_id
        mr_key = f"ut.{u}.market_rent" if mr_key is None else mr_key
        unit_fmt = _fmt_for_unit(b.base_unit)
        r = self.next_row(sh)
        self.label(sh, r, 0, "market_rent basis: appraisal, grown by the rent index")
        self.text(sh, r, 1, u)
        self.text(sh, r, 4, MarketRentSource.APPRAISAL_INDEXED.value)
        r = self.next_row(sh)
        self.label(sh, r, 0, "Appraisal market rent (MLA), as printed")
        self.text(sh, r, 1, u)
        self.static(sh, r, 2, b.base_value, unit_fmt, key=f"mrb.{mrb_id}.base")
        self.text(sh, r, 3, b.base_unit)
        self.text(sh, r, 4, "appraisal MLA read")
        self.text(sh, r, 6, b.locator)
        r = self.next_row(sh)
        self.label(sh, r, 0, "MLA quote")
        self.text(sh, r, 1, u)
        self.text(sh, r, 2, b.raw_text)
        self.text(sh, r, 6, b.mla_label)
        r = self.next_row(sh)
        self.label(sh, r, 0, "Date of value")
        self.text(sh, r, 1, u)
        self.static(sh, r, 2, date_serial(b.base_date), "date", key=f"mrb.{mrb_id}.d0")
        self.text(sh, r, 4, "appraisal extract, effective date")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Analysis start (growth to)")
        self.text(sh, r, 1, u)
        self.static(sh, r, 2, date_serial(b.growth_to), "date", key=f"mrb.{mrb_id}.d1")
        self.text(sh, r, 4, "analysis start for the as-of date")
        if b.unadjusted_reason is not None:
            r = self.next_row(sh)
            self.label(sh, r, 0, "Growth not applied")
            self.text(sh, r, 1, u)
            self.text(sh, r, 2, b.unadjusted_reason)
            r = self.next_row(sh)
            self.label(sh, r, 0, "Growth factor (not grown)")
            self.text(sh, r, 1, u)
            self.static(sh, r, 2, 1.0, "factor", key=f"mrb.{mrb_id}.factor")
            r = self.next_row(sh)
            self.label(sh, r, 0, "market_rent at analysis start (base x factor)")
            self.text(sh, r, 1, u)
            self.text(sh, r, 3, b.base_unit)
            self.f(sh, r, 2, self.R(f"mrb.{mrb_id}.base") * self.R(f"mrb.{mrb_id}.factor"), unit_fmt,
                   key=mr_key, engine=s.value)
            return
        r = self.next_row(sh)
        self.label(sh, r, 0, "Rent growth index: vintage, level and geography")
        self.text(sh, r, 1, u)
        self.text(sh, r, 2, b.rent_index_vintage)
        self.text(sh, r, 3, b.rent_index_level)
        self.text(sh, r, 4, "uploaded series")
        self.text(sh, r, 6, f"{b.property_type}, {b.rent_index_level} {b.rent_index_geo}")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Series cut used")
        self.text(sh, r, 1, u)
        self.text(sh, r, 2, b.cut)
        if b.steps:
            self.header_row(sh, ("Period", "Unit type", "Growth rate (quarter; library year-1 rate for an extension)",
                                 "Period start", "Period end (exclusive)", "Days in window", "Days in period",
                                 "Fraction of period", "Growth applied (1 + rate) ^ fraction", "Cumulative factor",
                                 "Source of the rate"))
            prev = None
            for i, st in enumerate(b.steps):
                ext = st.kind == "extension"
                r = self.next_row(sh)
                q = f"{st.quarter // 10}Q{st.quarter % 10}"
                self.label(sh, r, 0, f"{q} extension at library year-1 rate" if ext else q)
                self.text(sh, r, 1, u)
                self.static(sh, r, 2, st.rate, "rate", key=f"mrb.{mrb_id}.g.{i}")
                self.static(sh, r, 3, date_serial(st.start), "date", key=f"mrb.{mrb_id}.s.{i}")
                self.static(sh, r, 4, date_serial(st.end_excl), "date", key=f"mrb.{mrb_id}.e.{i}")
                win = self.f(sh, r, 5, MAX(0, MIN(self.R(f"mrb.{mrb_id}.e.{i}"), self.R(f"mrb.{mrb_id}.d1"))
                                           - MAX(self.R(f"mrb.{mrb_id}.s.{i}"), self.R(f"mrb.{mrb_id}.d0"))), "int",
                             key=f"mrb.{mrb_id}.w.{i}")
                if ext:  # a year rate: the period is a year of 365.25 days (the engine's basis)
                    self.static(sh, r, 6, st.period_days, "num2", key=f"mrb.{mrb_id}.p.{i}")
                else:
                    self.f(sh, r, 6, self.R(f"mrb.{mrb_id}.e.{i}") - self.R(f"mrb.{mrb_id}.s.{i}"), "int", key=f"mrb.{mrb_id}.p.{i}")
                self.f(sh, r, 7, self.R(f"mrb.{mrb_id}.w.{i}") / self.R(f"mrb.{mrb_id}.p.{i}"), "num4", key=f"mrb.{mrb_id}.fr.{i}")
                self.f(sh, r, 8, POWER(1 + self.R(f"mrb.{mrb_id}.g.{i}"), self.R(f"mrb.{mrb_id}.fr.{i}")), "factor",
                       key=f"mrb.{mrb_id}.ga.{i}")
                cum = (self.R(f"mrb.{mrb_id}.ga.{i}") if prev is None
                       else self.R(f"mrb.{mrb_id}.cum.{i - 1}") * self.R(f"mrb.{mrb_id}.ga.{i}"))
                self.f(sh, r, 9, cum, "factor", key=f"mrb.{mrb_id}.cum.{i}")
                self.text(sh, r, 10, ("library market_rent_growth, year 1" if ext else
                                      f"uploaded index {b.rent_index_vintage}, {b.rent_index_level} {b.rent_index_geo}"))
                prev = i
            last = len(b.steps) - 1
            r = self.next_row(sh)
            self.label(sh, r, 0, "Growth factor, chain product (unrounded)")
            self.text(sh, r, 1, u)
            self.f(sh, r, 2, self.R(f"mrb.{mrb_id}.cum.{last}"), "factor", key=f"mrb.{mrb_id}.chain")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Growth factor, final (rounded to 6 places, as stored)")
        self.text(sh, r, 1, u)
        if b.steps:
            self.f(sh, r, 2, ROUND(self.R(f"mrb.{mrb_id}.chain"), 6), "factor", key=f"mrb.{mrb_id}.factor", engine=b.growth_factor)
        else:  # no period to show (the window is empty): the stored factor, as it is
            self.static(sh, r, 2, b.growth_factor, "factor", key=f"mrb.{mrb_id}.factor")
        r = self.next_row(sh)
        self.label(sh, r, 0, "market_rent at analysis start (base x factor)")
        self.text(sh, r, 1, u)
        self.text(sh, r, 3, b.base_unit)
        self.f(sh, r, 2, self.R(f"mrb.{mrb_id}.base") * self.R(f"mrb.{mrb_id}.factor"), unit_fmt, key=mr_key,
               engine=s.value)

    def _mf_market_rent_row(self, sh: str, u: str, m: Any) -> None:
        """Multifamily: the market rent the engine used for a unit type (the unit mix, annual per unit) and its source.
        The cell keeps the ``ut.<u>.market_rent`` anchor, so the Unit tab's formulas read the same figure (2026-11-25)."""
        r = self.next_row(sh)
        self.label(sh, r, 0, "market_rent (unit mix)")
        self.text(sh, r, 1, u)
        self.static(sh, r, 2, m.market_monthly * 12.0, _fmt_for_unit("usd_unit_year"), key=f"ut.{u}.market_rent")
        self.text(sh, r, 3, "usd_unit_year")
        self.text(sh, r, 4, m.market_source.value if m.market_source is not None else None)
        self.text(sh, r, 6, m.market_note)

    def _mf_override_not_used_row(self, sh: str, u: str, s: Sourced) -> None:
        """Unit kernels: an override of unit market rent is ignored; shown as not used, with no figure."""
        r = self.next_row(sh)
        self.label(sh, r, 0, "market_rent (override not used: unit-kernel market rent comes from the rent roll, the indexed appraisal or the library)")
        self.text(sh, r, 1, u)
        self.text(sh, r, 2, "not used")
        self.text(sh, r, 3, s.unit)
        self.text(sh, r, 4, SourceType.OVERRIDE.value)
        self.text(sh, r, 6, s.prov.locator)

    def _as_row(self, sh: str, name: str, ut: str | None, s: Sourced, key: str) -> None:
        r = self.next_row(sh)
        self.label(sh, r, 0, name)
        self.text(sh, r, 1, ut)
        ovr = s.prov.source_type.value == "override"
        self.inp_cell(sh, r, 2, s.value, _fmt_for_unit(s.unit), key=key, override=ovr)
        self.text(sh, r, 3, s.unit)
        self.text(sh, r, 4, s.prov.source_type.value)
        self.text(sh, r, 5, s.prov.resolution_level)
        self.text(sh, r, 6, s.prov.locator)

    def _resolved_row(self, sh: str, ra) -> None:
        r = self.next_row(sh)
        self.label(sh, r, 0, ra.field)
        self.text(sh, r, 1, ra.unit_type)
        if ra.year_index is not None:
            self.static(sh, r, 2, ra.year_index, "int")
        if ra.low is not None:
            self.inp_cell(sh, r, 3, ra.low, "num4")
        self.inp_cell(sh, r, 4, ra.base, "num4", override=ra.overridden)
        if ra.high is not None:
            self.inp_cell(sh, r, 5, ra.high, "num4")
        self.inp_cell(sh, r, 6, ra.quality_score, "num2")
        self.text(sh, r, 7, ra.direction.value)
        positioned = self._positioned_expr(sh, r, ra)
        if positioned is not None:
            self.f(sh, r, 8, positioned, "num4", engine=ra.positioned)
        else:
            self.static(sh, r, 8, ra.positioned, "num4")
        self.text(sh, r, 9, ra.resolution_level)
        self.text(sh, r, 10, ra.source)
        self.static(sh, r, 11, ra.as_of, "date")
        self.static(sh, r, 12, ra.source_quality, "int")
        self.text(sh, r, 13, ra.locator)
        self.text(sh, r, 14, "yes" if ra.overridden else None)

    def _positioned_expr(self, sh: str, r: int, ra) -> Expr | None:
        """B.14 positioning: 5 -> favorable end, 3 -> base, 1 -> unfavorable end, linear between."""
        if ra.overridden or ra.low is None or ra.high is None or ra.direction.value == "none":
            return None
        lo, base, hi = ra.low, ra.base, ra.high
        q = ra.quality_score
        s = (q - 3.0) / 2.0
        if ra.direction.value == "higher_better":
            py = base + s * (hi - base) if s >= 0 else base + s * (base - lo)
        else:
            py = base - s * (base - lo) if s >= 0 else base - s * (hi - base)
        if abs(py - ra.positioned) > 1e-9 * max(1.0, abs(py)):
            return None  # quality-specific row or another rule applied: show the value
        key = f"res.{r}"
        self.book.anchor(key, sh, r, 3)
        L, B, H, Q = Ref(key), Ref(key, dc=1), Ref(key, dc=2), Ref(key, dc=3)
        S = (Q - 3) / 2
        if ra.direction.value == "higher_better":
            return IF(S.ge(0), B + S * (H - B), B + S * (B - L))
        return IF(S.ge(0), B - S * (B - L), B - S * (H - B))

    def growth_block(self) -> None:
        sh, a = "Assumptions", self.a
        self.section(sh, "Growth schedules by analysis year and index G by period (B.1)")
        col0 = 3
        r = self.next_row(sh)
        self.label(sh, r, 0, "Schedule", kind="header")
        self.label(sh, r, 1, "Row", kind="header")
        for y in range(1, self.Y + 1):
            self.label(sh, r, col0 + y - 1, y, kind="header")
        own_attr = {
            GrowthKey.MARKET_RENT: "market_rent_growth", GrowthKey.OPEX: "opex_growth", GrowthKey.TAX: "tax_growth",
            GrowthKey.INSURANCE: "insurance_growth", GrowthKey.UTILITIES: "utilities_growth",
            GrowthKey.LEASING_COST: "leasing_cost_growth", GrowthKey.RATE: "rate_growth",
            GrowthKey.OTHER_INCOME: "other_income_growth",
        }
        order = (GrowthKey.MARKET_RENT, GrowthKey.OPEX, GrowthKey.TAX, GrowthKey.INSURANCE, GrowthKey.UTILITIES,
                 GrowthKey.LEASING_COST, GrowthKey.RATE, GrowthKey.OTHER_INCOME)
        for key in order:
            sched = getattr(a, own_attr[key])
            rr = self.next_row(sh)
            self.label(sh, rr, 0, key.value)
            if sched is not None:
                self.label(sh, rr, 1, "rate g_y")
                n = len(sched.rates)
                for y in range(1, self.Y + 1):
                    c = col0 + y - 1
                    k = f"g.{key.value}.rate" if y == 1 else None
                    if y <= n:
                        s = sched.rates[y - 1]
                        self.inp_cell(sh, rr, c, s.value, "rate", key=k,
                                      override=s.prov.source_type.value == "override")
                    else:  # last value held
                        self.f(sh, rr, c, Ref(f"g.{key.value}.rate", dc=y - 2), "rate", key=k)
            else:
                src = a.growth_fallback(key)
                self.label(sh, rr, 1, f"rate g_y (falls back to {src.value})")
                for y in range(1, self.Y + 1):
                    self.f(sh, rr, col0 + y - 1, Ref(f"g.{src.value}.rate", dc=y - 1), "rate",
                           key=f"g.{key.value}.rate" if y == 1 else None)
            rg = self.next_row(sh)
            self.label(sh, rg, 1, "G by year")
            for y in range(1, self.Y + 1):
                expr = Num(1) if y == 1 else Ref(f"g.{key.value}.Gy", dc=y - 2) * (1 + Ref(f"g.{key.value}.rate", dc=y - 1))
                self.f(sh, rg, col0 + y - 1, expr, "factor", key=f"g.{key.value}.Gy" if y == 1 else None)
        # period index rows
        self.next_row(sh)
        self.period_header(sh, col0, "as", with_dates=False)
        for key in order:
            rg = self.next_row(sh)
            self.label(sh, rg, 0, key.value)
            self.label(sh, rg, 1, "G(t)")
            gy = Rng(Ref(f"g.{key.value}.Gy"), Ref(f"g.{key.value}.Gy", dc=self.Y - 1))
            for t in range(1, self.K + 1):
                self.f(sh, rg, col0 + t - 1, INDEX(gy, self.P("as.y", t)), "factor",
                       key=f"g.{key.value}.Gt" if t == 1 else None)

    def G(self, key: GrowthKey | str, t: int) -> Expr:
        k = GrowthKey(key)
        if k is GrowthKey.NONE:
            return Num(1)
        return self.P(f"g.{k.value}.Gt", t)

    def G_at(self, key: GrowthKey | str, period: Expr) -> Expr:
        k = GrowthKey(key)
        if k is GrowthKey.NONE:
            return Num(1)
        return INDEX(self.PR(f"g.{k.value}.Gt"), period)

    def g1(self, key: GrowthKey | str) -> Expr:
        k = GrowthKey(key)
        if k is GrowthKey.NONE:
            return Num(0)
        return Ref(f"g.{k.value}.rate")

    # ================================================================ RentRoll

    def rentroll_tab(self) -> None:
        sh, inp = "RentRoll", self.inp
        self.title(sh, "Rent roll (standardized)", "annual rent, months to expiry and bucket are formulas")
        if inp.rent_roll:
            self.section(sh, "Suites")
            r = self.next_row(sh)
            hdr = ("Suite", "Tenant", "Unit type", "Area SF", "Rent", "Rent basis", "Occupied units", "Capacity kW",
                   "Lease start", "Lease exp", "Annual rent", "Whole months n", "Anchor date", "Next anchor",
                   "Months to expiry", "Bucket", "Cohort", "Locator", "Renewal prob", "Escalation", "Free rent (months)")
            if self.has_later:
                hdr += ("Months to lease start (blank: in place at as-of)",)
            if self.has_sched:
                hdr += ("Printed rent schedule (1: own cohort, steps below)",)
            if self.has_mla:  # the suite's appraisal MLA profile and how it was matched (profile's match basis)
                hdr += ("MLA profile", "Match basis")
            self.header_row(sh, hdr, r)
            for i, s in enumerate(inp.rent_roll):
                self._suite_row(sh, i, s)
        if self.unit_kernel or inp.unit_mix:
            self.unit_mix_block(sh)
        if inp.cohorts:
            self.cohort_block(sh)
        if self.has_sched:
            self.rent_steps_block(sh)

    def _suite_row(self, sh: str, i: int, s) -> None:
        r = self.next_row(sh)
        k = f"rr.{i}"
        self.label(sh, r, 0, s.suite_id)
        self.inp_cell(sh, r, 1, "VACANT" if s.is_vacant else s.tenant_name, key=k)
        self.text(sh, r, 2, _suite_unit_type(s))
        self.inp_cell(sh, r, 3, s.area_sf, "int")
        if s.rent_psf is not None:
            self.inp_cell(sh, r, 4, s.rent_psf, "money2")
        self.inp_cell(sh, r, 5, s.rent_basis.value)
        if s.occupied_units is not None or s.unit_count is not None or s.rent_basis is RentBasis.UNIT_MONTH:
            self.inp_cell(sh, r, 6, s.occupied_units if s.occupied_units is not None else (s.unit_count or 1), "int")
        if s.capacity_kw is not None:
            self.inp_cell(sh, r, 7, s.capacity_kw, "num")
        if s.lease_start is not None:
            self.inp_cell(sh, r, 8, s.lease_start, "date")
        if s.lease_exp is not None:
            self.inp_cell(sh, r, 9, s.lease_exp, "date")
        tenant, area, rent, basis = Ref(k), Ref(k, dc=2), Ref(k, dc=3), Ref(k, dc=4)
        occ_u, kw = Ref(k, dc=5), Ref(k, dc=6)
        vacant = tenant.eq("VACANT")
        mult = IF(basis.eq(RentBasis.PSF_YEAR.value), area,
                  IF(basis.eq(RentBasis.PSF_MONTH.value), 12 * area,
                     IF(basis.eq(RentBasis.TOTAL_YEAR.value), 1,
                        IF(basis.eq(RentBasis.TOTAL_MONTH.value), 12,
                           IF(basis.eq(RentBasis.UNIT_MONTH.value), 12 * occ_u, 12 * kw)))))
        self.f(sh, r, 10, IF(vacant, 0, rent * mult), "money", engine=s.annual_rent)
        if s.lease_exp is not None:
            exp1 = s.lease_exp + timedelta(days=1)
            start = self.inp.analysis_start
            n = math.floor(months_between(start, exp1))
            while add_months(start, n) > exp1:
                n -= 1
            while add_months(start, n + 1) <= exp1:
                n += 1
            anchor, nxt = add_months(start, n), add_months(start, n + 1)
            # whole months from analysis start to the day after expiry, then the anchors (periods.months_between)
            a0, e1 = Ref("in.analysis_start"), Ref(k, dc=8) + 1
            n0 = (YEAR(e1) - YEAR(a0)) * 12 + MONTH(e1) - MONTH(a0)
            self.f(sh, r, 11, n0 - IF(EDATE(a0, n0).gt(e1), 1, 0), "int", engine=float(n))
            self.f(sh, r, 12, EDATE(a0, Ref(k, dc=10)), "date", engine=date_serial(anchor))
            self.f(sh, r, 13, EDATE(a0, Ref(k, dc=10) + 1), "date", engine=date_serial(nxt))
            x_date = Ref(k, dc=10) + (Ref(k, dc=8) + 1 - Ref(k, dc=11)) / (Ref(k, dc=12) - Ref(k, dc=11))
            start_, exp_ = Ref(k, dc=7), Ref(k, dc=8)
            # rent_roll.place_suite: MTM when the lease has ended by the analysis start or starts after it expires
            mtm = OR_(x_date.le(0), AND(start_.ne(""), start_.gt(exp_)))
            u = _suite_unit_type(s) or ""
            key = self.lk_key(u, "mtm_term_months", self.suite_profile.get(s.suite_id))
            mtm_term = Ref(key) if self.book.has(key) else Ref("in.mtm_default")
            self.f(sh, r, 14, IF(mtm, mtm_term, x_date), "num2",
                   engine=s.months_to_expiry if s.months_to_expiry is not None else ...)
            xr = Ref(k, dc=13)
            bucket = IF(vacant, "VACANT", IF(mtm, "MTM", IF(xr.gt((Ref("in.hold_set") + 2) * 12), "BEYOND", CEIL(xr / 12))))
        else:
            bucket = IF(vacant, "VACANT", "MTM")
        eng_b: Any = ...
        if s.bucket is not None:
            eng_b = s.bucket if isinstance(s.bucket, str) else float(s.bucket)
        self.f(sh, r, 15, bucket, "int", engine=eng_b)
        self.text(sh, r, 16, s.cohort_id)
        self.text(sh, r, 17, s.prov.locator if s.prov else None)
        for col, v, fmt in ((18, s.renewal_prob, "pct"), (19, s.escalation_pct, "rate"), (20, s.free_rent_months, "num2")):
            if v is not None:
                self.inp_cell(sh, r, col, v, fmt)
        if self.has_later:
            # a lease that starts after as-of (rent_roll.start_months): months from analysis start to its start, as
            # periods.months_between (whole months, then the fraction of the month it starts in); blank otherwise
            if s.start_months is not None:
                a0, ls = Ref("in.analysis_start"), Ref(k, dc=7)
                n0 = (YEAR(ls) - YEAR(a0)) * 12 + MONTH(ls) - MONTH(a0)
                n = n0 - IF(EDATE(a0, n0).gt(ls), 1, 0)
                frac = n + (ls - EDATE(a0, n)) / (EDATE(a0, n + 1) - EDATE(a0, n))
                self.f(sh, r, 21, MAX(0, frac), "num2", engine=s.start_months)
            else:
                self.static(sh, r, 21, None)
        if self.has_sched:
            if s.suite_id in self.sched_suites:
                self.inp_cell(sh, r, self.sched_col, 1, "int")
            else:
                self.static(sh, r, self.sched_col, None)
        if self.has_mla:
            pid = self.suite_profile.get(s.suite_id)
            info = self.a.leasing_profile_info.get(pid) if pid is not None else None
            self.static(sh, r, self.mla_col, pid)
            own = self.a.suite_match_status.get(s.suite_id)  # this suite's own status (documents without it: the profile's)
            if own is not None:
                basis = SUITE_MATCH_LABELS.get(own, own)
            else:
                basis = (info.match_status or info.source or None) if info is not None else None
            self.static(sh, r, self.mla_col + 1, basis if pid is not None else None)

    def cohort_block(self, sh: str) -> None:
        self.section(sh, "Cohorts (engine input, B.2)")
        r = self.next_row(sh)
        hdr = ("Cohort", "Unit type", "Bucket", "Quantity unit", "Area A_c", "Annual rent R_c", "Months to expiry x_c",
               "Renewal prob override", "Escalation override", "Free rent remaining (months)", "Suites")
        if self.has_later:
            hdr += ("Months to lease start s_c (lease not started at as-of)",)
        self.header_row(sh, hdr, r)
        self.cohort_index: dict[str, int] = {}
        live = self._cohorts_live()
        ns = len(self.inp.rent_roll)
        S = lambda dc: self.col_range("rr.0", ns, dc=dc - 1)  # noqa: E731 - suite column (0-based sheet column)
        for i, c in enumerate(self.inp.cohorts):
            r = self.next_row(sh)
            self.cohort_index[c.cohort_id] = i
            self.label(sh, r, 0, c.cohort_id)
            self.static(sh, r, 1, c.unit_type, key=f"co.{i}.ut")
            bucket = c.bucket if isinstance(c.bucket, str) else float(c.bucket)
            self.inp_cell(sh, r, 2, bucket, key=f"co.{i}.bucket")
            self.text(sh, r, 3, c.quantity_unit.value)
            if not live:
                self.inp_cell(sh, r, 4, c.area, "num", key=f"co.{i}.area")
                self.inp_cell(sh, r, 5, c.annual_rent, "money", key=f"co.{i}.rent")
                self.inp_cell(sh, r, 6, c.months_to_expiry, "num2", key=f"co.{i}.x")
                self.inp_cell(sh, r, 7, c.renewal_prob, "pct", key=f"co.{i}.p")
                self.inp_cell(sh, r, 8, c.escalation_pct, "rate", key=f"co.{i}.esc")
                self.inp_cell(sh, r, 9, c.free_rent_remaining, "num2", key=f"co.{i}.fr")
            else:
                # rent_roll.build_cohorts: suites grouped by (unit type, bucket); sums and area-weighted averages
                M = S(2).eq(Ref(f"co.{i}.ut")) * S(15).eq(Ref(f"co.{i}.bucket"))
                if self.has_later:  # a lease not started yet is its own cohort (|pre)
                    M = M * (S(21).ne("") if c.start_months is not None else S(21).eq(""))
                if self.has_sched:  # a suite with a printed schedule is its own cohort (|s:{suite})
                    sc = self.sched_col
                    M = M * (S(sc).eq(1) * S(0).eq(c.suite_ids[0]) if c.rent_steps else S(sc).ne(1))
                if self.has_mla:  # a profiled cohort holds its profile's suites; the others hold none (|m:{profile})
                    pc = S(self.mla_col)
                    M = M * (pc.eq(c.leasing_profile) if c.leasing_profile else pc.eq(""))
                if self.has_own and not c.rent_steps and c.bucket != "VACANT":
                    # a suite with its own renewal probability, escalation or free rent (suite columns 18-20) is its
                    # own cohort (rent_roll.own_lease_terms, |l:{suite}); the rest carry none of the three
                    none = S(18).eq("") * S(19).eq("") * S(20).eq("")
                    M = M * ((1 - none) * S(0).eq(c.suite_ids[0]) if "|l:" in c.cohort_id else none)
                area = SUMPRODUCT(M * S(3))
                self.f(sh, r, 4, area, "num", key=f"co.{i}.area", engine=c.area)
                self.f(sh, r, 5, SUMPRODUCT(M * S(10)), "money", key=f"co.{i}.rent", engine=c.annual_rent)
                vac, mtm = c.bucket == "VACANT", c.bucket == "MTM"
                if vac or mtm:  # vacant: no expiry; MTM: the MTM term, not the lease dates
                    self.inp_cell(sh, r, 6, c.months_to_expiry, "num2", key=f"co.{i}.x")
                else:
                    self.f(sh, r, 6, IF(Ref(f"co.{i}.area").gt(0), SUMPRODUCT(M * S(14) * S(3)) / Ref(f"co.{i}.area"), 0),
                           "num2", key=f"co.{i}.x", engine=c.months_to_expiry)

                def wavg(col: int, none: Any) -> Expr:
                    w = SUMPRODUCT(M * S(col).ne("") * S(3))
                    return IF(w.gt(0), SUMPRODUCT(M * S(col) * S(3)) / w, none)

                if vac:
                    self.inp_cell(sh, r, 7, None, "pct", key=f"co.{i}.p")
                    self.inp_cell(sh, r, 8, None, "rate", key=f"co.{i}.esc")
                    self.inp_cell(sh, r, 9, 0.0, "num2", key=f"co.{i}.fr")
                else:
                    self.f(sh, r, 7, wavg(18, ""), "pct", key=f"co.{i}.p",
                           engine=c.renewal_prob if c.renewal_prob is not None else "")
                    self.f(sh, r, 8, wavg(19, ""), "rate", key=f"co.{i}.esc",
                           engine=c.escalation_pct if c.escalation_pct is not None else "")
                    self.f(sh, r, 9, wavg(20, 0), "num2", key=f"co.{i}.fr", engine=c.free_rent_remaining)
            self.text(sh, r, 10, ", ".join(c.suite_ids))
            if c.start_months is not None:
                if live:
                    self.f(sh, r, 11, IF(Ref(f"co.{i}.area").gt(0), SUMPRODUCT(M * S(21) * S(3)) / Ref(f"co.{i}.area"), 0),
                           "num2", key=f"co.{i}.s", engine=c.start_months)
                else:
                    self.inp_cell(sh, r, 11, c.start_months, "num2", key=f"co.{i}.s")
        self.n_co = len(self.inp.cohorts)
        if live:
            r = self.next_row(sh)
            self.label(sh, r, 0, "Suite area not in any cohort (must be 0; a suite moved to a new expiry year needs a re-run)")
            self.f(sh, r, 4, SUM(S(3)) - SUM(self.col_range("co.0.area", self.n_co)), "num", key="co.unassigned", engine=0.0)

    def rent_steps_block(self, sh: str) -> None:
        """Printed rent schedules (``Cohort.rent_steps``): each step's date, its months from analysis start (as the
        lease-start column: whole months, then the fraction of the month) and the annual rent from it."""
        self.section(sh, "Printed rent schedules (each step's rent until the next; the last escalates every 12 months)")
        self.header_row(sh, ("Cohort", "Suite", "Step date", "Months from analysis start", "Annual rent from the step"),
                        self.next_row(sh))
        for ci, c in enumerate(self.inp.cohorts):
            for j, st in enumerate(c.rent_steps):
                r = self.next_row(sh)
                self.label(sh, r, 0, c.cohort_id)
                self.text(sh, r, 1, ", ".join(c.suite_ids))
                self.step_cells(sh, r, 2, st, f"st.{ci}.{j}")

    def step_cells(self, sh: str, r: int, col: int, st, k: str) -> None:
        """A printed step (``RentStep``): its date (input, ``{k}.d``), months from analysis start (``{k}.s``: whole
        months, then the fraction of the month, as the lease-start column) and the annual amount (``{k}.r``)."""
        a0 = Ref("in.analysis_start")
        if st.start is not None:
            self.inp_cell(sh, r, col, st.start, "date", key=f"{k}.d")
            d = Ref(f"{k}.d")
            n0 = (YEAR(d) - YEAR(a0)) * 12 + MONTH(d) - MONTH(a0)
            n = n0 - IF(EDATE(a0, n0).gt(d), 1, 0)
            frac = n + (d - EDATE(a0, n)) / (EDATE(a0, n + 1) - EDATE(a0, n))
            self.f(sh, r, col + 1, MAX(0, frac), "num2", key=f"{k}.s", engine=st.start_month)
        else:
            self.inp_cell(sh, r, col + 1, st.start_month, "num2", key=f"{k}.s")
        self.inp_cell(sh, r, col + 2, st.annual_rent, "money", key=f"{k}.r")

    def _cohorts_live(self) -> bool:
        """Cohorts as formulas over the suite rows: leased kernel, every cohort's suites listed on the rent roll."""
        rr = self.inp.rent_roll
        ids = {s.suite_id for s in rr}
        ok = (bool(rr) and not self.unit_kernel and all(s.cohort_id for s in rr)
              and all(set(c.suite_ids) <= ids for c in self.inp.cohorts))
        if ok and self.has_mla:  # the |m: split: each suite's cohort (with its profile) is one of the cohorts
            ok = all(s.cohort_id in {c.cohort_id for c in self.inp.cohorts} for s in rr)
        return ok

    def unit_mix_block(self, sh: str) -> None:
        self.section(sh, "Unit mix (unit kernel, B.9)")
        mix = self.inp.unit_mix
        # the source columns are written only when a row carries one (every unit kernel, plan P1 2026-11-25)
        sourced = any(u.market_source is not None for u in mix)
        r = self.header_row(sh, ("Unit type", "Units n", "Occupied o", "In-place $/unit/mo", "Market $/unit/mo",
                                 "SF per unit") + (("Market rent source", "Source note") if sourced else ()))
        for i, u in enumerate(mix):
            r = self.next_row(sh)
            self.label(sh, r, 0, u.unit_type)
            self.inp_cell(sh, r, 1, u.units, "int", key="um.n" if i == 0 else None)
            # a hotel row carries its room-night occupancy exactly (UnitTypeRow.occupancy_rate): keys x occupancy
            self.inp_cell(sh, r, 2, u.occupied if u.occupancy_rate is None else u.occupied_units,
                          "int" if u.occupancy_rate is None else "num2", key="um.o" if i == 0 else None)
            self.inp_cell(sh, r, 3, u.in_place_monthly, "money2", key="um.ip" if i == 0 else None)
            self.inp_cell(sh, r, 4, u.market_monthly, "money2", key="um.mr" if i == 0 else None)
            self.inp_cell(sh, r, 5, u.sf_per_unit, "num", key="um.sf" if i == 0 else None)
            if sourced:
                self.label(sh, r, 6, u.market_source.value if u.market_source is not None else "")
                self.label(sh, r, 7, u.market_note or "")
        self.n_um = len(mix)
        if mix:
            r = self.next_row(sh)
            self.label(sh, r, 0, "Total / occupancy")
            self.f(sh, r, 1, SUM(self.col_range("um.n", self.n_um)), "int", key="um.n_tot")
            self.f(sh, r, 2, SUM(self.col_range("um.o", self.n_um)), "int", key="um.o_tot")
            self.f(sh, r, 3, IF(Ref("um.n_tot").gt(0), Ref("um.o_tot") / Ref("um.n_tot"), 0), "pct", key="um.occ0")

    # ================================================================ Rollover (leased kernel)

    def rollover_tab(self) -> None:
        sh = "Rollover"
        rows = self.r.rollover
        self.title(sh, "Rollover (cohort generations, B.2)", "blended values, s_g, x_g, S_g and period cells are formulas")
        self.section(sh, "Generations")
        r = self.next_row(sh)
        hdr = ("Cohort", "Unit type", "Bucket", "Generation", "In-place flag", "Rolled flag", "Area A_c",
               "Renewal p", "Downtime d", "Blended downtime d_b", "Blended term T_b", "Blended free rent fr_b",
               "Blended TI ti_b", "Rent blend", "LC blend", "Prior expiry x_(g-1)", "Start s_g", "Expiry x_g",
               "per(x_(g-1))", "G_mkt at per(x_(g-1))", "Market rent MR_u", "Start rent S_g", "Booked period per(s_g)",
               "G_lc at per(s_g)", "avg_esc", "TI_g", "LC_g", "In-place escalation g_ip", "New-lease escalation g_new",
               "Base-year stop", "In occupancy group (1 = yes; one SF group, data center included)")
        if self.has_mla:  # the appraisal MLA profile whose leasing parameters this generation uses (blank: library)
            hdr += ("MLA profile",)
        self.header_row(sh, hdr, r)
        self.n_ro = len(rows)
        if not rows:
            self.note(sh, "No cohort generations.")
        base_year = self.inp.recovery.structure is RecoveryStructure.BASE_YEAR
        for i, row in enumerate(rows):
            rr = self.next_row(sh)
            self._generation_row(sh, rr, i, row, base_year)
        # period blocks
        col0 = 4
        self.next_row(sh)
        self.period_header(sh, col0, "ro")
        blocks = (("occm", "Occupied months", "num2"), ("rent", "Rent", "money"), ("free", "Free rent", "money"),
                  ("down", "Turnover vacancy (downtime at market)", "money"), ("ti", "TI booked", "money"),
                  ("lc", "LC booked", "money"))
        for bkey, blabel, fmt in blocks:
            self.section(sh, blabel)
            for i, row in enumerate(rows):
                rr = self.next_row(sh)
                self.label(sh, rr, 0, row.cohort_id)
                self.static(sh, rr, 1, row.generation, "int")
                last = not any(o.cohort_id == row.cohort_id and o.generation > row.generation for o in rows)
                for t in range(1, self.K + 1):
                    expr = self._block_expr(bkey, i, row, t)
                    if bkey == "down" and last:  # vacant from the chain's last expiry to the horizon (revenue_leased)
                        C = lambda dc, k=f"ro.{i}": Ref(k, dc=dc - 3)  # noqa: E731
                        expr = expr + C(6) * C(20) * self.G(GrowthKey.MARKET_RENT, t) / 12 * overlap(
                            C(17), Ref("in.K") * Ref("in.m"), self.P("ro.t", t), Ref("in.m"))
                    self.f(sh, rr, col0 + t - 1, expr, fmt,
                           key=f"rb.{bkey}" if (i == 0 and t == 1) else None)
            if not rows:
                rr = self.next_row(sh)
                for t in range(1, self.K + 1):
                    self.f(sh, rr, col0 + t - 1, Num(0), fmt, key=f"rb.{bkey}" if t == 1 else None)
        # structural vacancy per VACANT cohort
        self.section(sh, "Structural vacancy (vacant space never leased, at market)")
        vac = [(i, c) for i, c in enumerate(self.inp.cohorts) if c.bucket == "VACANT"]
        self.n_struct = max(1, len(vac))
        if not vac:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "(no vacant cohorts)")
            for t in range(1, self.K + 1):
                self.f(sh, rr, col0 + t - 1, Num(0), "money", key="rb.struct" if t == 1 else None)
        for j, (ci, c) in enumerate(vac):
            rr = self.next_row(sh)
            self.label(sh, rr, 0, c.cohort_id)
            leaseup = [Ref(f"ro.{i}", dc=3) for i, row in enumerate(rows)
                       if row.cohort_id == c.cohort_id and row.generation == 1]
            self.f(sh, rr, 2, Ref(f"co.{ci}.area") - total(leaseup), "num", key=f"rs.{j}.area")
            self.label(sh, rr, 1, "structural area")
            mr = self.lk(c.unit_type, "market_rent", c.leasing_profile)
            for t in range(1, self.K + 1):
                self.f(sh, rr, col0 + t - 1,
                       Ref(f"rs.{j}.area") * mr * self.G(GrowthKey.MARKET_RENT, t) / 12 * Ref("in.m"), "money",
                       key="rb.struct" if (j == 0 and t == 1) else None)

    def _lease_up_live(self) -> bool:
        """Vacant lease-up area as a formula: one SF group with the NRA as its quantity (else the engine's value)."""
        cos = self.inp.cohorts
        return (bool(cos) and all(str(getattr(c.quantity_unit, "value", c.quantity_unit)) == "sf" for c in cos)
                and self.inp.property.nra_sf is not None and self.book.has("as.stabilized_occupancy"))

    def _ramp(self, o0: Expr, occ_star: Expr, stab: Expr, t: int) -> Expr:
        """Unit-kernel occupancy at period ``t``: ``o0`` ramping linearly to ``occ_star`` over ``stab`` months (unit_kernel.ramp)."""
        return o0 + (occ_star - o0) * IF(stab.gt(0), MIN(1, self.P("ur.mid", t) / stab), 1)

    def _cohort_area(self, vacant: bool) -> Expr:
        """Total cohort area (RentRoll cohort table) in VACANT cohorts (``vacant``) or in leased ones."""
        buckets, areas = self.col_range("co.0.bucket", self.n_co), self.col_range("co.0.area", self.n_co)
        return SUMPRODUCT((buckets.eq("VACANT") if vacant else buckets.ne("VACANT")) * areas)

    def _later_cohorts(self) -> list[int]:
        """Cohorts of leases not started at as-of (``Cohort.start_months``): not in place, so left out of in-place sums."""
        return [i for i, c in enumerate(self.inp.cohorts) if c.start_months is not None]

    def _less_later(self, expr: Expr, field: str) -> Expr:
        """``expr`` less the not-started cohorts' ``co.{i}.{field}`` (unchanged when there are none)."""
        for i in self._later_cohorts():
            expr = expr - Ref(f"co.{i}.{field}")
        return expr

    def _prev_gen(self, i: int, row) -> int:
        """Index of the previous generation of the same cohort (rows are not assumed ordered)."""
        for j, other in enumerate(self.r.rollover):
            if other.cohort_id == row.cohort_id and other.generation == row.generation - 1:
                return j
        return i - 1

    def _cohort_of(self, row) -> int | None:
        return getattr(self, "cohort_index", {}).get(row.cohort_id)

    def _generation_row(self, sh: str, rr: int, i: int, row, base_year: bool) -> None:
        k = f"ro.{i}"
        self.label(sh, rr, 0, row.cohort_id)
        self.text(sh, rr, 1, row.unit_type)
        self.text(sh, rr, 2, str(row.bucket))
        self.inp_cell(sh, rr, 3, row.generation, "int", key=k)  # anchor at col 3 (generation)
        C = lambda dc: Ref(k, dc=dc - 3)  # noqa: E731 - column accessor for this row
        u = row.unit_type
        ci = self._cohort_of(row)
        # every generation of a profiled cohort takes its profile's parameters (not only the first roll: the
        # appraisal's terms are the space's terms, rent-roll suite overrides stay first-roll only)
        prof = self.inp.cohorts[ci].leasing_profile if ci is not None else None
        ut = lambda f: self.lk(u, f, prof)  # noqa: E731
        gen = row.generation
        vacant = row.bucket == "VACANT"
        self.f(sh, rr, 4, IF(C(3).eq(0), 1, 0), "int")
        self.f(sh, rr, 5, 1 - C(4), "int")
        # area
        if ci is not None and not vacant:
            self.f(sh, rr, 6, Ref(f"co.{ci}.area"), "num", engine=row.area)
        elif ci is not None and vacant and gen >= 1 and self._lease_up_live():
            # split_vacant: lease-up = clip(occ* x NRA - occupied, 0, vacant), pro rata to this cohort's vacant area
            vac_total = self._cohort_area(vacant=True)
            lu = MIN(MAX(0, Ref("as.stabilized_occupancy") * Ref("in.nra") - self._cohort_area(vacant=False)), vac_total)
            self.f(sh, rr, 6, IF(vac_total.gt(0), lu * Ref(f"co.{ci}.area") / vac_total, 0), "num", engine=row.area)
        else:
            self.static(sh, rr, 6, row.area, "num")
        # renewal probability for this generation
        if gen == 1 and vacant:
            p = Num(0)
        elif gen <= 1 and ci is not None and not vacant:  # suite override when given, else the library (as the engine)
            p = IF(Ref(f"co.{ci}.p").eq(""), ut("renewal_probability"), Ref(f"co.{ci}.p"))
        else:
            p = ut("renewal_probability")
        self.f(sh, rr, 7, p, "pct", engine=row.renewal_prob)
        self.f(sh, rr, 8, ut("downtime_months"), "num2")
        P, D = C(7), C(8)
        if gen == 0:
            for c in range(9, 15):
                self.f(sh, rr, c, Num(0), "num4")
        else:
            db = ut("vacant_lease_up_months") / 2 if (gen == 1 and vacant) else (1 - P) * D
            self.f(sh, rr, 9, db, "num2", engine=row.downtime_months)
            self.f(sh, rr, 10, P * ut("term_renewal_months") + (1 - P) * ut("term_new_months"), "num2",
                   engine=row.term_months if row.term_months is not None else ...)
            self.f(sh, rr, 11, P * ut("free_rent_renewal_months") + (1 - P) * ut("free_rent_new_months"), "num2",
                   engine=row.free_rent_months)
            self.f(sh, rr, 12, P * ut("ti_renewal") + (1 - P) * ut("ti_new"), "money2")
            self.f(sh, rr, 13, P * (1 + ut("renewal_rent_adjustment")) + (1 - P), "num4")
            self.f(sh, rr, 14, P * (1 + ut("renewal_rent_adjustment")) * ut("lc_renewal") + (1 - P) * ut("lc_new"),
                   "num4")
        # timing
        later = gen == 0 and ci is not None and self.inp.cohorts[ci].start_months is not None
        if later:  # a lease not started yet: vacant from 0 (col 15) to its start s_c (col 16)
            self.f(sh, rr, 15, Num(0), "num2")
            self.f(sh, rr, 16, Ref(f"co.{ci}.s"), "num2", engine=row.start_month)
        if gen == 0 and not later:
            self.static(sh, rr, 15, None)
            self.f(sh, rr, 16, Num(0), "num2", engine=row.start_month)
        if gen == 0:
            if row.bucket == "BEYOND":
                x0 = Ref("in.inf")
            elif ci is not None and self.inp.cohorts[ci].months_to_expiry is not None:
                x0 = Ref(f"co.{ci}.x")
            else:
                x0 = Num(row.expiry_month if row.expiry_month is not None else BEYOND_MONTHS)
            self.f(sh, rr, 17, x0, "num2", engine=row.expiry_month if row.expiry_month is not None else ...)
        else:
            if gen == 1:
                if vacant:
                    xp: Expr = Num(0)
                elif ci is not None and self.inp.cohorts[ci].months_to_expiry is not None:
                    xp = Ref(f"co.{ci}.x")
                else:
                    xp = Num(row.start_month - row.downtime_months)
            else:
                xp = Ref(f"ro.{self._prev_gen(i, row)}", dc=17 - 3)
            self.f(sh, rr, 15, xp, "num2")
            self.f(sh, rr, 16, C(15) + C(9), "num2", engine=row.start_month)
            self.f(sh, rr, 17, C(16) + C(10), "num2",
                   engine=row.expiry_month if row.expiry_month is not None else ...)
        m, Kc = Ref("in.m"), Ref("in.K")
        if later:  # market index of the period the lease starts in (no printed rent: market at the start)
            # period of a month offset: as engine grid.per, an offset within 1e-9 of a whole month books in that month
            self.f(sh, rr, 18, MIN(Kc, INT(ROUND(C(16), 9) / m) + 1), "int")
            self.f(sh, rr, 19, self.G_at(GrowthKey.MARKET_RENT, C(18)), "factor")
        elif gen == 0:
            for c in (18, 19):
                self.f(sh, rr, c, Num(0), "num4")
        else:
            self.f(sh, rr, 18, MIN(Kc, INT(ROUND(C(15), 9) / m) + 1), "int")
            self.f(sh, rr, 19, self.G_at(GrowthKey.MARKET_RENT, C(18)), "factor")
        self.f(sh, rr, 20, ut("market_rent"), "money2")
        if gen == 0:
            if later:
                a_, r_ = Ref(f"co.{ci}.area"), Ref(f"co.{ci}.rent")
                self.f(sh, rr, 21, IF(AND(a_.gt(0), r_.gt(0)), r_ / a_, C(20) * C(19)), "money2", engine=row.start_rent)
            elif ci is not None:
                a_, r_ = Ref(f"co.{ci}.area"), Ref(f"co.{ci}.rent")
                self.f(sh, rr, 21, IF(a_.gt(0), r_ / a_, 0), "money2", engine=row.start_rent)
            else:
                self.static(sh, rr, 21, row.start_rent, "money2")
            for c in (22, 23, 24):
                self.f(sh, rr, c, Num(0), "num4")
            self.f(sh, rr, 25, Num(0), "money", engine=row.ti)
            self.f(sh, rr, 26, Num(0), "money", engine=row.lc)
        else:
            self.f(sh, rr, 21, C(20) * C(19) * C(13), "money2", engine=row.start_rent)
            self.f(sh, rr, 22, MIN(Kc, INT(ROUND(C(16), 9) / m) + 1), "int",
                   engine=float(row.booked_period) if row.booked_period is not None else ...)
            self.f(sh, rr, 23, self.G_at(GrowthKey.LEASING_COST, C(22)), "factor")
            gn, tb = C(28), C(10)
            self.f(sh, rr, 24, IF(gn.gt(0), (POWER(1 + gn, tb / 12) - 1) / (gn * tb / 12), 1), "num4")
            self.f(sh, rr, 25, C(6) * C(12) * C(23), "money", engine=row.ti)
            self.f(sh, rr, 26, C(6) * C(20) * C(19) * (C(10) / 12) * C(24) * C(14), "money", engine=row.lc)
        if ci is not None and not vacant:
            self.f(sh, rr, 27, IF(Ref(f"co.{ci}.esc").eq(""), ut("in_place_escalation_pct"), Ref(f"co.{ci}.esc")), "rate")
        else:
            self.f(sh, rr, 27, ut("in_place_escalation_pct"), "rate")
        self.f(sh, rr, 28, ut("lease_escalation_pct"), "rate")
        if (base_year or self.inp.recovery.market_structure) and gen >= 1:
            self.f(sh, rr, 29, INDEX(self.PR("rc.recopex"), C(22)), "money")
        # one quantity group for every leased type (data center: SF basis, all unit types in SF)
        self.f(sh, rr, 30, Num(1), "int")
        if self.has_mla:
            self.static(sh, rr, 31, prof)

    def _block_expr(self, bkey: str, i: int, row, t: int) -> Expr:
        k = f"ro.{i}"
        C = lambda dc: Ref(k, dc=dc - 3)  # noqa: E731
        m = Ref("in.m")
        tt = self.P("ro.t", t)
        gen = row.generation
        occm = Ref("rb.occm", dc=t - 1, dr=i)
        ci = self._cohort_of(row)
        later = gen == 0 and ci is not None and self.inp.cohorts[ci].start_months is not None
        steps_c = self.inp.cohorts[ci].rent_steps if gen == 0 and ci is not None else ()
        if steps_c:  # printed schedule (revenue_leased): each step until the next, the last escalating from its start
            s0, x0 = C(16), C(17)
            if bkey == "occm":
                return overlap(s0, x0, tt, m)
            if bkey in ("rent", "free"):
                hi_free = MIN(s0 + Ref(f"co.{ci}.fr"), x0)
                terms = []
                n = len(steps_c)
                for j in range(n):
                    sj = Ref(f"st.{ci}.{j}.s")
                    lo = MAX(sj, s0)
                    hi = x0 if j == n - 1 else MIN(Ref(f"st.{ci}.{j + 1}.s"), x0)
                    r = Ref(f"st.{ci}.{j}.r") / 12
                    if j == n - 1:
                        r = r * POWER(1 + C(27), MAX(0, INT(((tt - 0.5) * m - sj) / 12)))
                    terms.append(r * overlap(lo, hi if bkey == "rent" else MIN(hi, hi_free), tt, m))
                return total(terms)
            if bkey == "down":
                if later:
                    return C(6) * C(20) * self.G(GrowthKey.MARKET_RENT, t) / 12 * overlap(C(15), MIN(C(16), C(17)), tt, m)
                return Num(0)
            if bkey in ("ti", "lc"):
                return Num(0)
        if later:  # lease not started at as-of: from its start, escalating every 12 months from it (revenue_leased)
            steps = MAX(0, INT(((tt - 0.5) * m - C(16)) / 12))
            rent_t = C(6) * C(21) / 12 * POWER(1 + C(27), steps)
            if bkey == "occm":
                return overlap(C(16), C(17), tt, m)
            if bkey == "rent":
                return rent_t * occm
            if bkey == "free":
                return rent_t * overlap(C(16), MIN(C(16) + Ref(f"co.{ci}.fr"), C(17)), tt, m)
            if bkey == "down":
                return C(6) * C(20) * self.G(GrowthKey.MARKET_RENT, t) / 12 * overlap(C(15), MIN(C(16), C(17)), tt, m)
            if bkey in ("ti", "lc"):
                return Num(0)
        if bkey == "occm":
            return overlap(0 if gen == 0 else C(16), C(17), tt, m)
        if bkey == "rent":
            if gen == 0:
                rent = Ref(f"co.{ci}.rent") if ci is not None else C(6) * C(21)
                return rent / 12 * POWER(1 + C(27), self.P("ro.y", t) - 1) * occm
            steps = MAX(0, INT(((tt - 0.5) * m - C(16)) / 12))
            return C(6) * C(21) / 12 * POWER(1 + C(28), steps) * occm
        if bkey == "free":
            if gen == 0:
                if ci is None:
                    return Num(0)
                return (Ref(f"co.{ci}.rent") / 12 * POWER(1 + C(27), self.P("ro.y", t) - 1)
                        * overlap(0, MIN(Ref(f"co.{ci}.fr"), C(17)), tt, m))
            steps = MAX(0, INT(((tt - 0.5) * m - C(16)) / 12))
            return C(6) * C(21) / 12 * POWER(1 + C(28), steps) * overlap(C(16), MIN(C(16) + C(11), C(17)), tt, m)
        if bkey == "down":
            if gen == 0:
                return Num(0)
            return C(6) * C(20) * self.G(GrowthKey.MARKET_RENT, t) / 12 * overlap(C(15), C(16), tt, m)
        if bkey in ("ti", "lc"):
            if gen == 0:
                return Num(0)
            return IF(C(22).eq(tt), C(25 if bkey == "ti" else 26), 0)
        raise AssertionError(bkey)

    # ================================================================ Unit revenue (unit kernel, on the Rollover tab)

    def unit_revenue_tab(self) -> None:
        sh = "Rollover"
        pt = self.inp.property.property_type
        self.title(sh, "Unit-type revenue (unit-occupancy kernel, B.9)",
                   "no lease generations for unit types; occupancy path and revenue build are formulas")
        col0 = 4
        self.period_header(sh, col0, "ro")
        a = lambda f: self.opt(f"as.{f}")  # noqa: E731
        m, D = Ref("in.m"), Ref("in.delta")
        n = max(1, getattr(self, "n_um", 0))
        self.section(sh, "Occupancy path")
        self.period_row(sh, col0, "Period midpoint (months)", "ur.mid", lambda t: (self.P("ro.t", t) - 0.5) * m, "num2")
        stab = a("stab_months")
        occ0 = Ref("um.occ0") if self.book.has("um.occ0") else Ref("in.bp_occ")
        self.period_row(
            sh, col0, "Occupancy occ_t", "ur.occ",
            lambda t: self._ramp(occ0, a("stabilized_occupancy"), stab, t),
            "pct", engine=self.lines.get("occupancy"))
        mix = self.inp.unit_mix
        gm = lambda t: self.G(GrowthKey.MARKET_RENT, t)  # noqa: E731
        um = lambda f, j: Ref(f"um.{f}", dr=j)  # noqa: E731
        if pt is PropertyType.MULTIFAMILY:
            self.section(sh, "Gross potential rent by unit type")
            for j, u in enumerate(mix):
                self.period_row(sh, col0, u.unit_type, "ur.gpr" if j == 0 else f"ur.gpr.{j}",
                                lambda t, j=j: um("n", j) * um("mr", j) * 12 * D * gm(t))
            self.section(sh, "Loss to lease by unit type")
            burn = a("ltl_burnoff_months")
            for j, u in enumerate(mix):
                self.period_row(
                    sh, col0, u.unit_type, "ur.ltl" if j == 0 else f"ur.ltl.{j}",
                    lambda t, j=j: um("n", j) * (um("mr", j) - um("ip", j)) * 12 * D * gm(t)
                    * MAX(0, 1 - IF(burn.gt(0), self.P("ur.mid", t) / burn, 1)))
            self.section(sh, "Totals")
            self.period_row(sh, col0, "GPR", "ur.gpr_tot", lambda t: SUM(Rng(Ref("ur.gpr", dc=t - 1), Ref("ur.gpr", dc=t - 1, dr=n - 1))),
                            engine=self.lines.get("gpr"))
            self.period_row(sh, col0, "Loss to lease", "ur.ltl_tot",
                            lambda t: SUM(Rng(Ref("ur.ltl", dc=t - 1), Ref("ur.ltl", dc=t - 1, dr=n - 1))),
                            engine=self.lines.get("loss_to_lease"))
            self.period_row(sh, col0, "Vacancy", "ur.vac",
                            lambda t: (1 - self.P("ur.occ", t)) * (self.P("ur.gpr_tot", t) - self.P("ur.ltl_tot", t)),
                            engine=self.lines.get("turnover_vacancy"))
            self.period_row(sh, col0, "Concessions", "ur.conc",
                            lambda t: a("concession_pct") * (self.P("ur.gpr_tot", t) - self.P("ur.ltl_tot", t) - self.P("ur.vac", t)),
                            engine=self.lines.get("free_rent"))
            self.period_row(sh, col0, "Base rent", "ur.base",
                            lambda t: self.P("ur.gpr_tot", t) - self.P("ur.ltl_tot", t) - self.P("ur.vac", t),
                            engine=self.lines.get("base_rent"))
            self.period_row(sh, col0, "Turn cost (capital, in TI)", "ur.turn",
                            lambda t: a("turn_cost_per_unit") * Ref("um.n_tot") * self.P("ur.occ", t) * a("turnover_rate")
                            * D * self.G(GrowthKey.OPEX, t), engine=self.lines.get("ti"))
        elif pt is PropertyType.SELF_STORAGE:
            self.section(sh, "Street rate and in-place rate by unit type")
            self.f(sh, self.next_row(sh), 2, 1 - POWER(1 - a("moveout_monthly"), m), "pct", key="ur.churn")
            self.label(sh, self._rows[sh] - 1, 0, "Churn per period = 1 - (1 - moveout)^m")
            for j, u in enumerate(mix):
                self.period_row(sh, col0, f"{u.unit_type} street", f"ur.street.{j}", lambda t, j=j: um("mr", j) * gm(t),
                                "money2")
                self.period_row(
                    sh, col0, f"{u.unit_type} in-place", f"ur.ip.{j}",
                    lambda t, j=j: (1 - Ref("ur.churn")) * (um("ip", j) if t == 1 else self.P(f"ur.ip.{j}", t - 1))
                    * (1 + a("ecri_annual") * D) + Ref("ur.churn") * self.P(f"ur.street.{j}", t) * (1 - a("move_in_discount")),
                    "money2")
            self.section(sh, "Totals")
            self.period_row(sh, col0, "Base rent", "ur.base",
                            lambda t: total([um("n", j) * self.P("ur.occ", t) * self.P(f"ur.ip.{j}", t) * 12 * D
                                             for j in range(len(mix))]), engine=self.lines.get("base_rent"))
            self.period_row(sh, col0, "Vacancy at street", "ur.vac",
                            lambda t: total([um("n", j) * (1 - self.P("ur.occ", t)) * self.P(f"ur.street.{j}", t) * 12 * D
                                             for j in range(len(mix))]), engine=self.lines.get("turnover_vacancy"))
        else:  # seniors
            # B.9: occ_{u,t} ramps from each care level's own occupied/units to the stabilized rate (seniors.py
            # care_level_occupancy); the aggregate occupancy row is the unit-weighted sum of these paths.
            self.section(sh, "Occupancy by care level (own occ_0 ramping to stabilized)")
            stab_occ, stab = a("stabilized_occupancy"), a("stab_months")
            for j, u in enumerate(mix):
                o0 = IF(um("n", j).gt(0), um("o", j) / um("n", j), 0)
                self.period_row(sh, col0, u.unit_type, f"ur.occl.{j}",
                                lambda t, o0=o0: self._ramp(o0, stab_occ, stab, t),
                                "pct")
            self.section(sh, "Monthly rate by care level")
            for j, u in enumerate(mix):
                self.period_row(sh, col0, u.unit_type, f"ur.rate.{j}", lambda t, j=j: um("ip", j) * self.G(GrowthKey.RATE, t),
                                "money2")
            self.section(sh, "Totals")
            self.period_row(sh, col0, "Base rent", "ur.base",
                            lambda t: total([um("n", j) * self.P(f"ur.occl.{j}", t) * self.P(f"ur.rate.{j}", t) * 12 * D
                                             for j in range(len(mix))]), engine=self.lines.get("base_rent"))
            self.period_row(sh, col0, "Vacancy at rate", "ur.vac",
                            lambda t: total([um("n", j) * (1 - self.P(f"ur.occl.{j}", t)) * self.P(f"ur.rate.{j}", t) * 12 * D
                                             for j in range(len(mix))]), engine=self.lines.get("turnover_vacancy"))

    # ================================================================ Opex

    def opex_tab(self) -> None:
        sh = "Opex"
        self.title(sh, "Operating expenses (B.4)", "Opex = base x Delta x G(key, t) x [(1 - v) + v x occ_t / occ_base]")
        col0 = 14
        r = self.next_row(sh)
        hdr = ("Line", "Code", "Statement $", "Gap months", "Growth key", "Year-1 rate", "Base (year-1 level)",
               "In recoverable pool", "Variable share", "% of EGI", "Gross-up share v", "Gross-up factor at base occupancy", "Variable share used v'",
               "Recovered on its own: share e (outside the pool)")
        self.header_row(sh, hdr, r)
        self.period_header(sh, col0, "ox")
        fixed = self.fixed_lines
        fees = [ln for ln in self.inp.opex_lines if ln.pct_of_egi is not None]
        self.section(sh, "Fixed-amount lines")
        if self.inp.recovery.source is RecoverySource.TOTAL_EXPENSE_RATIO:
            why = ("recoveries at the trailing-12 ratio (run setting)" if self.inp.recovery.structure_basis == "t12_ratio"
                   else "recoverable opex not broken out")
            self.label(sh, self.next_row(sh), 0, f"Total-expense ratio tier: {why}, every fixed line is in "
                                                 "the recoverable pool (management fee excluded)")
        self.n_fixed = len(fixed)
        ppt = self.inp.recovery.power_pass_through
        if not fixed:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "(none)")
            self.inp_cell(sh, rr, 7, 0.0, "int", key="ox.0")
            self.inp_cell(sh, rr, 2, 0.0, "money")
            self.inp_cell(sh, rr, 10, 0.0, "pct")
            self.inp_cell(sh, rr, 11, 1.0, "factor")
            self.inp_cell(sh, rr, 12, 0.0, "pct")
            self.inp_cell(sh, rr, 13, 0.0, "pct")
            for t in range(1, self.K + 1):
                self.f(sh, rr, col0 + t - 1, Num(0), "money", key="ox.line.0" if t == 1 else None)
        for i, ln in enumerate(fixed):
            rr = self.next_row(sh)
            code = ln.code.value
            self.label(sh, rr, 0, ln.label)
            self.text(sh, rr, 1, code)
            self.f(sh, rr, 2, Ref(f"in.ox.{code}"), "money")
            self.f(sh, rr, 3, Ref(f"in.oxgap.{code}"), "num2")
            self.inp_cell(sh, rr, 4, ln.growth_key.value)
            self.f(sh, rr, 5, self.g1(ln.growth_key), "rate")
            k = f"oxr.{i}"
            self.book.anchor(k, sh, rr, 0)
            self.f(sh, rr, 6, Ref(k, dc=2) * POWER(1 + Ref(k, dc=5), Ref(k, dc=3) / 12), "money", engine=ln.base_amount)
            own = self.inp.recovery.pass_through.get(code)
            in_pool = 1.0 if (ln.recoverable and not (ppt and ln.code is LineCode.POWER) and own is None) else 0.0
            self.inp_cell(sh, rr, 7, in_pool, "int", key="ox.0" if i == 0 else None)
            self.inp_cell(sh, rr, 13, own if own is not None else 0.0, "pct")
            self.inp_cell(sh, rr, 8, ln.variable_share, "pct")
            gv = self.inp.recovery.gross_up_shares.get(code, 0.0)
            self.inp_cell(sh, rr, 10, gv, "pct")
            self.f(sh, rr, 11, (1 - Ref(k, dc=10) + Ref(k, dc=10) * MAX(Ref("in.gu_occ"), Ref("in.gu_bp")))
                   / (1 - Ref(k, dc=10) + Ref(k, dc=10) * Ref("in.gu_bp")), "factor")
            # opex.variable_share_used: gross-up loans vary the line as the appraisal convention says,
            # v' = v x occ_base / ((1 - v) + v x occ_base); otherwise the input variable share
            gvr, bp = Ref(k, dc=10), Ref("in.bp_occ")
            v_in = Ref(k, dc=8)
            self.f(sh, rr, 12, IF(Ref("in.gu_occ").gt(0), IF(gvr.gt(0), IF(bp.gt(0), gvr * bp / ((1 - gvr) + gvr * bp), v_in),
                                                              v_in), v_in), "pct")
            occ_base = Ref("in.bp_occ")
            # B.5: x SF_leased_t / SF_leased_base (opex.power_scale), the SF ratio row on Recoveries
            power_scaled = ppt and ln.code is LineCode.POWER and self.dc_power
            for t in range(1, self.K + 1):
                occ_t = self.P("cf.occupancy", t)
                if power_scaled:  # the SF ratio moves it with occupancy; no variable share on top (opex.project_line)
                    expr = Ref(k, dc=6) * Ref("in.delta") * self.G(ln.growth_key, t) * self.P("rc.power_ratio", t)
                else:
                    expr = Ref(k, dc=6) * Ref("in.delta") * self.G(ln.growth_key, t) * (
                        (1 - Ref(k, dc=12)) + Ref(k, dc=12) * IF(occ_base.gt(0), occ_t / occ_base, 1))
                self.f(sh, rr, col0 + t - 1, expr, "money", key="ox.line.0" if (i == 0 and t == 1) else None,
                       engine=self.lines.get(f"opex.{code}", (None,) * self.K)[t - 1] if f"opex.{code}" in self.lines else ...)
        self.section(sh, "Percent-of-EGI lines (management fee; never recoverable)")
        rr = self.next_row(sh)
        # B.4 / opex.fee_pct: the (first) statement fee line's % of EGI; no fee line -> the assumption mgmt_fee_pct
        phi = IF(Ref("oxf.0", dc=9).eq(""), Ref("as.mgmt_fee_pct"), Ref("oxf.0", dc=9))
        if self.a.mgmt_fee_floor_pct is not None:  # opex.fee_pct: never below the library's minimum fee
            self.label(sh, rr, 0, "Management fee rate phi = MAX(first fee line % of EGI, blank -> mgmt_fee_pct; "
                                  "minimum mgmt_fee_floor_pct)")
            phi = MAX(phi, Ref("as.mgmt_fee_floor_pct"))
        else:
            self.label(sh, rr, 0, "Management fee rate phi = first fee line % of EGI; blank -> assumption mgmt_fee_pct")
        self.f(sh, rr, 9, phi, "pct", key="ox.phi")
        if not fees:
            rr = self.next_row(sh)
            self.book.anchor("oxf.0", sh, rr, 0)
            self.label(sh, rr, 0, "(no fee line in the statement)")
            self.inp_cell(sh, rr, 9, None, "pct")
        for j, ln in enumerate(fees):
            rr = self.next_row(sh)
            self.book.anchor(f"oxf.{j}", sh, rr, 0)
            self.label(sh, rr, 0, ln.label)
            self.text(sh, rr, 1, ln.code.value)
            self.f(sh, rr, 2, Ref(f"in.ox.{ln.code.value}"), "money")
            self.inp_cell(sh, rr, 9, ln.pct_of_egi, "pct")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Management fee = phi x MAX(0, EGI_t)")
        for t in range(1, self.K + 1):
            self.f(sh, rr, col0 + t - 1, Ref("ox.phi") * MAX(0, self.P("cf.egi", t)), "money", key="ox.fee" if t == 1 else None,
                   engine=self.lines["management_fee"][t - 1] if "management_fee" in self.lines else ...)
        self.section(sh, "Totals")
        nf = max(1, self.n_fixed)
        rng_col = lambda t: Rng(Ref("ox.line.0", dc=t - 1), Ref("ox.line.0", dc=t - 1, dr=nf - 1))  # noqa: E731
        pool = self.col_range("ox.0", nf)
        self.period_row(sh, col0, "Recoverable pool RecOpex_t", "ox.pool", lambda t: SUMPRODUCT(pool, rng_col(t)),
                        engine=self.lines.get("recoverable_opex"))
        self.ox_pool, self.ox_rng_col, self.ox_gv_col = pool, rng_col, self.col_range("ox.0", nf, dc=3)
        self.ox_own_col = self.col_range("ox.0", nf, dc=6)  # share recovered on its own (col 13; ox.0 is col 7)
        self.period_row(sh, col0, "Total opex", "ox.total", lambda t: SUM(rng_col(t)) + self.P("ox.fee", t),
                        engine=self.lines.get("total_opex"))
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Base-period recoverable opex (statement, unrestated)")
        stmt = Rng(Ref("ox.0", dc=-5), Ref("ox.0", dc=-5, dr=nf - 1))
        self.f(sh, rr, 2, SUMPRODUCT(pool, stmt) if fixed else Num(0), "money", key="ox.recbase")
        if self.inp.recovery.pass_through:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Base-period recovered on their own = SUMPRODUCT(statement, share e) (fully occupied)")
            self.f(sh, rr, 2, SUMPRODUCT(self.col_range("ox.0", nf, dc=6), stmt) if fixed else Num(0), "money",
                   key="ox.ptbase")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Base-period recovery pool = SUM in-pool statement x gross-up factor at base occupancy")
        self.f(sh, rr, 2, SUMPRODUCT(pool, stmt, self.col_range("ox.0", nf, dc=4)), "money", key="ox.recbase_g")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Base-period fixed opex (statement, unrestated)")
        self.f(sh, rr, 2, SUM(stmt) if fixed else Num(0), "money", key="ox.fixedbase")
        # other income lines (restated)
        self.section(sh, "Other income lines (B.3: base x Delta x G(key, t))")
        for i, ln in enumerate(self.inp.other_income_lines):
            rr = self.next_row(sh)
            k = f"oir.{ln.code}"
            self.book.anchor(k, sh, rr, 0)
            self.label(sh, rr, 0, ln.label)
            self.text(sh, rr, 1, ln.code)
            self.f(sh, rr, 2, Ref(f"in.oi.{ln.code}"), "money")
            self.f(sh, rr, 3, Ref(f"in.oigap.{ln.code}"), "num2")
            self.inp_cell(sh, rr, 4, ln.growth_key.value)
            self.f(sh, rr, 5, self.g1(ln.growth_key), "rate")
            self.f(sh, rr, 6, Ref(k, dc=2) * POWER(1 + Ref(k, dc=5), Ref(k, dc=3) / 12), "money", engine=ln.base_amount)

    # ================================================================ Recoveries

    def recoveries_tab(self) -> None:
        sh = "Recoveries"
        rc = self.inp.recovery
        self.title(sh, "Recoveries (B.5)", f"structure: {rc.structure.value}")
        self.section(sh, "Calibration")
        rows = (("Reimbursements (history)", "in.reimb_hist"), ("Recoverable opex (history)", "in.recopex_hist"),
                ("Occupancy (history)", "in.occ_hist"))
        for lbl, k in rows:
            r = self.next_row(sh)
            self.label(sh, r, 0, lbl)
            self.f(sh, r, 2, Ref(k), "money" if "occ" not in k else "pct")
        have_hist = None not in (rc.reimb_hist, rc.rec_opex_hist, rc.occ_hist) and (rc.rec_opex_hist or 0) * (rc.occ_hist or 0) > 0
        proxy = rc.source is RecoverySource.TOTAL_EXPENSE_RATIO
        if proxy and have_hist:
            # total-expense ratio tier: recoverable opex not broken out; the pool is every fixed line (fee excluded)
            r = self.next_row(sh)
            # the guards mirror ingest: a denominator <= 0 never reaches this tier (0 here), a negative r floors at 0
            self.label(sh, r, 0, "Total-expense ratio r = Reimb / total expenses excl. fee (" + (
                "run setting: recoveries at the trailing-12 ratio" if rc.structure_basis == "t12_ratio"
                else "recoverable opex not broken out") + "; 0 if total expenses <= 0)")
            self.f(sh, r, 2, IF(Ref("in.recopex_hist").gt(0), Ref("in.reimb_hist") / Ref("in.recopex_hist"), 0), "pct", key="rc.ter")
            r = self.next_row(sh)
            self.label(sh, r, 0, "eff = r / occ, clamped [0, cap] (= Reimb / (total expenses x occ); 0 if occ <= 0)")
            self.f(sh, r, 2, IF(Ref("in.occ_hist").gt(0), MIN(Ref("in.eff_cap"), MAX(0, Ref("rc.ter") / Ref("in.occ_hist"))), 0), "pct",
                   key="rc.eff_calc")
        else:
            r = self.next_row(sh)
            self.label(sh, r, 0, "eff = Reimb / (RecOpex x occ), clamped [0, cap]")
            if have_hist:
                self.f(sh, r, 2, MIN(Ref("in.eff_cap"), MAX(0, Ref("in.reimb_hist") / (Ref("in.recopex_hist") * Ref("in.occ_hist")))),
                       "pct", key="rc.eff_calc")
            else:
                self.label(sh, r, 2, "n/a (no history)")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Efficiency used")
        calibrated = rc.source in (RecoverySource.OPERATING_STATEMENT, RecoverySource.OSAR, RecoverySource.TOTAL_EXPENSE_RATIO)
        if have_hist and calibrated:
            self.f(sh, r, 2, Ref("rc.eff_calc"), "pct", key="rc.eff")
        else:
            self.f(sh, r, 2, Ref("in.rec_eff"), "pct", key="rc.eff")
        self.text(sh, r, 3, f"source: {rc.source.value}")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Market efficiency (rolled space)")
        self.f(sh, r, 2, IF(Ref("in.rec_eff_mkt").eq(""), Ref("rc.eff"), Ref("in.rec_eff_mkt")), "pct", key="rc.eff_mkt")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Base-period recovery pool RecOpex_base (grossed up when G > 0)")
        self.f(sh, r, 2, Ref("ox.recbase_g"), "money", key="rc.recbase")
        if proxy:
            r = self.next_row(sh)
            self.label(sh, r, 0, "Proxy basis: total expenses the ratio was fitted on - RecOpex_base (must be 0)")
            self.f(sh, r, 2, Ref("in.recopex_hist") - Ref("rc.recbase"), "money", key="rc.ter_basis")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Stop_0 = calibrated stop if given, else RecOpex_base x (1 - eff)")
        self.f(sh, r, 2, IF(Ref("in.base_stop").eq(""), Ref("rc.recbase") * (1 - Ref("rc.eff")), Ref("in.base_stop")), "money",
               key="rc.stop0")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Pass-through share b (in place and rolled generations; 1 if not calibrated)")
        self.f(sh, r, 2, IF(Ref("in.stop_share").eq(""), 1, Ref("in.stop_share")), "pct", key="rc.b")
        mkt = bool(rc.market_structure) and not self.unit_kernel
        if mkt:
            self.section(sh, "Market structure of rolled leases by unit type (other unit types roll at the building's)")
            for u, s_ in rc.market_structure.items():
                r = self.next_row(sh)
                self.label(sh, r, 0, f"{u}: {RecoveryStructure(s_).value}")
                self.text(sh, r, 2, f"from {rc.market_structure_basis.get(u, '')}")
            r = self.next_row(sh)
            self.label(sh, r, 0, "Net market leases: share recovered (eff_mkt on a net building, else market efficiency or 1)")
            e_net = Ref("rc.eff_mkt") if RecoveryStructure(rc.structure) is RecoveryStructure.NET \
                else IF(Ref("in.rec_eff_mkt").eq(""), 1, Ref("in.rec_eff_mkt"))
            self.f(sh, r, 2, e_net, "pct", key="rc.e_net_mkt")
            r = self.next_row(sh)
            self.label(sh, r, 0, "Base-year market leases: b (the building's b on a base-year building, else 1)")
            self.f(sh, r, 2, Ref("rc.b") if RecoveryStructure(rc.structure) is RecoveryStructure.BASE_YEAR else Num(1),
                   "pct", key="rc.b_mkt")
        col0 = 4
        self.next_row(sh)
        self.period_header(sh, col0, "rc")
        self.section(sh, "Recoveries by period")
        pool, rng_col, gv_col = self.ox_pool, self.ox_rng_col, self.ox_gv_col
        self.period_row(sh, col0, "Occupancy used for gross-up o_t = IF(occ_t > 0, occ_t, 1)", "rc.guocc",
                        lambda t: IF(self.P("cf.occupancy", t).gt(0), self.P("cf.occupancy", t), 1), "pct")
        self.period_row(sh, col0, "Gross-up reference occupancy MAX(G, o_t) (G = 0: no gross-up)", "rc.geff",
                        lambda t: MAX(Ref("in.gu_occ"), self.P("rc.guocc", t)), "pct")
        self.period_row(sh, col0, "RecOpex_t = SUMPRODUCT(in pool, Opex_t, ((1 - v) + v x MAX(G, o_t)) / ((1 - v) + v x o_t))",
                        "rc.recopex",
                        lambda t: SUMPRODUCT(pool, rng_col(t), (1 - gv_col + gv_col * self.P("rc.geff", t))
                                             / (1 - gv_col + gv_col * self.P("rc.guocc", t))),
                        engine=self.lines.get("recoverable_opex_grossed", self.lines.get("recoverable_opex")))
        self.period_row(sh, col0, "Occupancy, in-place leases", "rc.occ_ip", lambda t: self.P("cf.occ_in_place", t), "pct")
        self.period_row(sh, col0, "Occupancy, rolled leases", "rc.occ_roll", lambda t: self.P("cf.occ_rolled", t), "pct")
        st = rc.structure
        own = bool(rc.pass_through) and not self.unit_kernel
        if own:  # lines recovered on their own (taxes), outside the pool (2026-11-23)
            # rolled space whose market structure is stated gross / none pays none of them (recoveries.pass_through)
            ms = rc.market_structure
            coh = {c.cohort_id: c for c in self.inp.cohorts}
            units = {str(getattr(c.quantity_unit, "value", c.quantity_unit)) for c in self.inp.cohorts}
            prim = "kw" if "kw" in units else "sf"
            none_rows = [i for i, row in enumerate(self.r.rollover) if row.generation >= 1
                         and row.cohort_id in coh
                         and str(getattr(coh[row.cohort_id].quantity_unit, "value", coh[row.cohort_id].quantity_unit)) == prim
                         and ms.get(coh[row.cohort_id].unit_type) is not None
                         and RecoveryStructure(ms[coh[row.cohort_id].unit_type]) in (RecoveryStructure.GROSS,
                                                                                     RecoveryStructure.NONE)]

            def w(t):
                less = total([Ref(f"ro.{i}", dc=6 - 3) / Ref("in.qty") * Ref("rb.occm", dc=t - 1, dr=i) / Ref("in.m")
                              for i in none_rows]) if none_rows else Num(0)
                return MAX(0, self.P("cf.occupancy", t) - less)

            self.period_row(sh, col0, "Occupancy paying them w_t = occ_t - rolled gross / none space (A/qty x months/m)",
                            "rc.ptw", w, "pct")
            self.period_row(sh, col0, "Recovered on their own (outside the pool) = SUMPRODUCT(Opex_t, share e) x w_t",
                            "rc.pt", lambda t: SUMPRODUCT(self.ox_own_col, rng_col(t)) * self.P("rc.ptw", t),
                            engine=self.lines.get("recoveries_pass_through"))
        tk = "rc.bldg" if self.tenant_path else ("rc.core" if own else "rc.total")
        eng = None if (self.tenant_path or own) else self.lines.get("recoveries")
        bl = " [building path, not used: tenant by tenant]" if self.tenant_path else ""
        if mkt:
            self._recoveries_by_market(sh, col0, st, tk, eng, bl)
        elif st is RecoveryStructure.NET:
            self.period_row(sh, col0, "Recoveries = RecOpex x (occ_ip x eff + occ_roll x eff_mkt)" + bl, tk,
                            lambda t: self.P("rc.recopex", t) * (self.P("rc.occ_ip", t) * Ref("rc.eff")
                                                                + self.P("rc.occ_roll", t) * Ref("rc.eff_mkt")),
                            engine=eng)
        elif st is RecoveryStructure.BASE_YEAR and not self.unit_kernel:
            self.period_row(sh, col0, "In place: b x MAX(0, RecOpex - Stop_0 x Delta) x occ_ip", "rc.ip",
                            lambda t: Ref("rc.b") * MAX(0, self.P("rc.recopex", t) - Ref("rc.stop0") * Ref("in.delta"))
                            * self.P("rc.occ_ip", t))
            gens = [(i, row) for i, row in enumerate(self.r.rollover) if row.generation >= 1]
            self.section(sh, "Rolled generations: b x MAX(0, RecOpex_t - Stop_g) x A/qty x occupied months / m")
            first = None
            for j, (i, row) in enumerate(gens):
                k = "rc.gen" if j == 0 else None
                rr = self.next_row(sh)
                first = rr if first is None else first
                self.label(sh, rr, 0, f"{row.cohort_id} g{row.generation}")
                for t in range(1, self.K + 1):
                    expr = (Ref("rc.b") * MAX(0, self.P("rc.recopex", t) - Ref(f"ro.{i}", dc=29 - 3)) * Ref(f"ro.{i}", dc=6 - 3)
                            / Ref("in.qty") * Ref("rb.occm", dc=t - 1, dr=i) / Ref("in.m"))
                    self.f(sh, rr, col0 + t - 1, expr, "money", key=k if t == 1 else None)
            ng = len(gens)
            self.period_row(sh, col0, "Recoveries total" + bl, tk,
                            lambda t: self.P("rc.ip", t) + (SUM(Rng(Ref("rc.gen", dc=t - 1), Ref("rc.gen", dc=t - 1, dr=ng - 1)))
                                                            if ng else Num(0)),
                            engine=eng)
        else:
            self.period_row(sh, col0, f"Recoveries ({st.value}: none)" + bl, tk, lambda t: Num(0), engine=eng)
        if self.tenant_path:
            self.period_row(sh, col0, "Recoveries total = tenant by tenant (TenantRecoveries tab)"
                            + (" + recovered on their own" if own else ""), "rc.total",
                            lambda t: self.P("tr.total", t) + (self.P("rc.pt", t) if own else Num(0)),
                            engine=self.lines.get("recoveries"))
        elif own:
            self.period_row(sh, col0, "Recoveries total = pool recoveries + recovered on their own", "rc.total",
                            lambda t: self.P("rc.core", t) + self.P("rc.pt", t), engine=self.lines.get("recoveries"))
        if rc.power_pass_through or "power_reimbursement" in self.lines:
            self.section(sh, "Power pass-through (data center)")
            power = next((ln for ln in self.inp.opex_lines if ln.code is LineCode.POWER), None)
            r = self.next_row(sh)
            self.label(sh, r, 0, "Power base (year-1 level)")
            if power is not None:
                idx = self.fixed_lines.index(power)
                self.f(sh, r, 2, Ref(f"oxr.{idx}", dc=6), "money", key="rc.power_base")
            else:
                self.inp_cell(sh, r, 2, 0.0, "money", key="rc.power_base")
            gk = power.growth_key if power is not None else GrowthKey.UTILITIES
            if self.dc_power:
                # data_center.sf_leased_base / power_scale (SF basis): from the cohort table on RentRoll
                r = self.next_row(sh)
                self.label(sh, r, 0, "Leased SF in place (cohorts not VACANT)")
                self.f(sh, r, 2, self._cohort_area(vacant=False), "num", key="rc.sf_leased0")
                r = self.next_row(sh)
                self.label(sh, r, 0, "Base leased SF = leased SF in place, else NRA SF (nothing leased)")
                self.f(sh, r, 2, IF(Ref("rc.sf_leased0").gt(0), Ref("rc.sf_leased0"), Ref("in.qty")), "num", key="rc.sf_base")
                self.period_row(sh, col0, "SF ratio = SF_leased_t / base leased SF = occ_t x NRA SF / base leased SF", "rc.power_ratio",
                                lambda t: self.P("cf.occupancy", t) * Ref("in.qty") / Ref("rc.sf_base"), "factor")
                ratio = lambda t: self.P("rc.power_ratio", t)  # noqa: E731
            else:
                ratio = lambda t: Num(0)  # noqa: E731  (not a data center: no power reimbursement)
            self.period_row(sh, col0, f"Power cost = base x Delta x G({gk.value}) x SF ratio"
                            + ("" if self.dc_power else " (not a data center: 0)"), "rc.power_cost",
                            lambda t: Ref("rc.power_base") * Ref("in.delta") * self.G(gk, t) * ratio(t))
            self.period_row(sh, col0, "Power reimbursement = cost x eff_power x (1 + markup)", "rc.power",
                            lambda t: self.P("rc.power_cost", t) * Ref("in.eff_power") * (1 + Ref("in.power_markup")),
                            engine=self.lines.get("power_reimbursement"))
        util = next((ln for ln in self.inp.opex_lines if ln.code is LineCode.UTILITIES), None)
        if self.unit_kernel and rc.eff_util is not None and util is not None:
            self.section(sh, "RUBS (utility reimbursement, reported in other income)")
            uidx = self.fixed_lines.index(util)
            self.period_row(sh, col0, "RUBS = utilities opex x occ x eff_util", "rc.rubs",
                            lambda t: Ref("ox.line.0", dc=t - 1, dr=uidx) * self.P("cf.occupancy", t) * Ref("in.eff_util"),
                            engine=self.lines.get("other_income.utility_reimbursement"))

    # ================================================================ TenantRecoveries

    def _recoveries_by_market(self, sh, col0: int, st: RecoveryStructure, tk: str, eng, bl: str) -> None:
        """Recoveries with rolled leases at their unit type's market structure (``recovery.market_structure``): the
        in-place part at the building structure, one row per rolled generation at its own structure."""
        if st is RecoveryStructure.NET:
            self.period_row(sh, col0, "In place: RecOpex x occ_ip x eff", "rc.ip",
                            lambda t: self.P("rc.recopex", t) * self.P("rc.occ_ip", t) * Ref("rc.eff"))
        elif st is RecoveryStructure.BASE_YEAR:
            self.period_row(sh, col0, "In place: b x MAX(0, RecOpex - Stop_0 x Delta) x occ_ip", "rc.ip",
                            lambda t: Ref("rc.b") * MAX(0, self.P("rc.recopex", t) - Ref("rc.stop0") * Ref("in.delta"))
                            * self.P("rc.occ_ip", t))
        else:
            self.period_row(sh, col0, f"In place ({st.value}: none)", "rc.ip", lambda t: Num(0))
        gens = [(i, row) for i, row in enumerate(self.r.rollover) if row.generation >= 1]
        self.section(sh, "Rolled generations at their market structure: net RecOpex_t x e_net x A/qty x months / m; "
                         "base year b_mkt x MAX(0, RecOpex_t - Stop_g) x A/qty x months / m; gross 0")
        ut_of = {c.cohort_id: c.unit_type for c in self.inp.cohorts}
        qu_of = {c.cohort_id: str(getattr(c.quantity_unit, "value", c.quantity_unit)) for c in self.inp.cohorts}
        units = set(qu_of.values())  # the model quantity's group: kW when any cohort is in kW, else SF
        prim = "kw" if "kw" in units else "sf"
        rc = self.inp.recovery
        for j, (i, row) in enumerate(gens):
            k = "rc.gen" if j == 0 else None
            rr = self.next_row(sh)
            u = ut_of.get(row.cohort_id)
            s_ = RecoveryStructure(rc.market_structure.get(u, rc.structure)) if u is not None else st
            other_group = qu_of.get(row.cohort_id, prim) != prim
            self.label(sh, rr, 0, f"{row.cohort_id} g{row.generation}")
            self.text(sh, rr, 1, "not on the model quantity" if other_group else s_.value)
            if other_group:
                s_ = RecoveryStructure.GROSS  # 0: a secondary quantity group
            for t in range(1, self.K + 1):
                area = Ref(f"ro.{i}", dc=6 - 3) / Ref("in.qty") * Ref("rb.occm", dc=t - 1, dr=i) / Ref("in.m")
                if s_ is RecoveryStructure.NET:
                    expr = self.P("rc.recopex", t) * Ref("rc.e_net_mkt") * area
                elif s_ is RecoveryStructure.BASE_YEAR:
                    expr = Ref("rc.b_mkt") * MAX(0, self.P("rc.recopex", t) - Ref(f"ro.{i}", dc=29 - 3)) * area
                else:
                    expr = Num(0)
                self.f(sh, rr, col0 + t - 1, expr, "money", key=k if t == 1 else None)
        ng = len(gens)
        self.period_row(sh, col0, "Recoveries total" + bl, tk,
                        lambda t: self.P("rc.ip", t) + (SUM(Rng(Ref("rc.gen", dc=t - 1), Ref("rc.gen", dc=t - 1, dr=ng - 1)))
                                                        if ng else Num(0)),
                        engine=eng)

    def tenant_recoveries_tab(self) -> None:
        """Tenant-by-tenant recoveries (2026-11-23, user: "build recoveries individually by tenant (not by suite but
        tenant) and include that tenant recovery analysis within the spreadsheet so humans can audit and review it").
        Mirrors ``avm.engine.tenant_recoveries``: every period cell is a live formula off the Recoveries pool rows and
        the Rollover in-place months."""
        sh = "TenantRecoveries"
        tr = self.r.tenant_recoveries
        self.title(sh, "Recoveries tenant by tenant", "suites pooled by tenant; space that rolls recovers at market (Recoveries tab)")
        if tr is None or self.unit_kernel:
            self.note(sh, "Not built: unit kernel, no rent-roll tenants, or the tenants' areas do not add up to the leased "
                          "cohorts (the building path on the Recoveries tab stands).")
            return
        if not self.tenant_path and self.inp.recovery.source is RecoverySource.OVERRIDE:
            self.note(sh, "Shown only: the recovery efficiency is overridden, so the Recoveries tab's building path stands.")
        elif not self.tenant_path:
            self.note(sh, "No tenant carries recovery terms of its own on the rent roll: every tenant is on building terms, "
                          "and the tenants add up to the Recoveries tab's building path (which the cash flow uses).")
        else:
            self.note(sh, "Tenants with rent-roll terms drive the recoveries line (factor x sum of tenants + rolled space).")
        own = any(row.terms == "rent_roll" for row in tr.tenants) and tr.factor_raw is not None
        self.section(sh, "Calibration to the operating statement (estimated stops move by one shift; a residual factor "
                         "only where the stops cannot close the gap)")
        rc, bp = self.inp.recovery, self.inp.base_period
        reimb = rc.reimb_hist if rc.reimb_hist is not None else bp.recoveries
        occ_h = rc.occ_hist if rc.occ_hist is not None else bp.occupancy
        r = self.next_row(sh)
        self.label(sh, r, 0, "Statement recoveries (pass-through reimbursements, base period)")
        self.inp_cell(sh, r, 2, reimb, "money", key="tr.reimb")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Statement occupancy (base period)")
        self.inp_cell(sh, r, 2, occ_h, "pct", key="tr.occh")
        n = len(tr.tenants)
        r = self.next_row(sh)
        self.label(sh, r, 0, "Rent-roll occupancy = tenants' SF / NRA SF")
        later = [j for j, tn in enumerate(self.inp.tenants) if tn.starts_later]  # not started: not calibrated
        fixed_rows = [j for j, tn in enumerate(self.inp.tenants) if tn.recovery_steps]  # printed schedule: not calibrated

        def less_later(expr: Expr, dc: int, also: list[int] = ()) -> Expr:
            for j in sorted(set(later) | set(also)):
                expr = expr - Ref("tr.row", dr=j, dc=dc)
            return expr

        self.f(sh, r, 2, less_later(SUM(self.col_range("tr.row", n, dc=0)), 0) / Ref("in.nra"), "pct", key="tr.occ",
               engine=tr.occupancy)
        r = self.next_row(sh)
        self.label(sh, r, 0, "Tenants on a printed recovery schedule: charges in force at as-of (not calibrated)")
        self.f(sh, r, 2, total([Ref("tr.row", dr=j, dc=9) for j in fixed_rows if j not in later]), "money",
               key="tr.fixed", engine=tr.fixed_in_place)
        r = self.next_row(sh)
        self.label(sh, r, 0, "Stop shift (solved by the engine: estimated stops - shift, floored at 0, make the base build = "
                             "target)")
        self.inp_cell(sh, r, 2, tr.stop_shift, "money", key="tr.shift")
        if tr.base_build_estimated is not None:
            r = self.next_row(sh)
            self.label(sh, r, 0, "Base build with the estimated stops (before the shift)")
            self.inp_cell(sh, r, 2, tr.base_build_estimated, "money")
        r = self.next_row(sh)
        self.label(sh, r, 0, "Base build = tenants' recoveries at RecOpex_base, every lease in place (calibrated stops)")
        self.f(sh, r, 2, less_later(SUM(self.col_range("tr.row", n, dc=9)), 9, fixed_rows), "money", key="tr.base",
               engine=tr.base_build)
        r = self.next_row(sh)
        if own and tr.factor_raw is not None:
            self.label(sh, r, 0, "Target = statement recoveries / statement occupancy x rent-roll occupancy - scheduled "
                                 "tenants' charges")
            self.f(sh, r, 2, Ref("tr.reimb") / Ref("tr.occh") * Ref("tr.occ") - Ref("tr.fixed"), "money",
                   key="tr.target", engine=tr.target)
            r = self.next_row(sh)
            self.label(sh, r, 0, "Residual factor = target / base build (1 when the stops close the gap)")
            self.f(sh, r, 2, Ref("tr.target") / Ref("tr.base"), "factor", key="tr.kraw", engine=tr.factor_raw)
            r = self.next_row(sh)
            self.label(sh, r, 0, "Factor k = raw factor clamped to [0.25, 4]")
            self.f(sh, r, 2, MIN(4, MAX(0.25, Ref("tr.kraw"))), "factor", key="tr.k", engine=tr.factor)
        else:
            why = ("every tenant on building terms" if not own else
                   "no statement recoveries, the base build is 0, or the printed recovery schedules reach the "
                   "statement's recoveries")
            self.label(sh, r, 0, f"Factor k = 1 ({why})")
            self.f(sh, r, 2, Num(1), "factor", key="tr.k", engine=tr.factor)
        r = self.next_row(sh)
        self.label(sh, r, 0, "In-place recoveries, every tenant in place = k x base build + scheduled charges "
                             "(direct cap: x as-of occupancy / rent-roll occupancy)")
        self.f(sh, r, 2, Ref("tr.k") * Ref("tr.base") + Ref("tr.fixed"), "money", key="tr.ip", engine=tr.in_place)
        if tr.note:
            self.note(sh, tr.note)
        if fixed_rows:
            self.next_row(sh)
            self.section(sh, "Printed recovery schedules (tenant's charges from each step to the next; the last held to "
                             "the lease expiry)")
            self.header_row(sh, ("Tenant", "Suites", "Step date", "Months from analysis start", "Annual charges from the step"),
                            self.next_row(sh))
            for j in fixed_rows:
                tn = self.inp.tenants[j]
                for i, st in enumerate(tn.recovery_steps):
                    rs = self.next_row(sh)
                    self.label(sh, rs, 0, tn.tenant)
                    self.text(sh, rs, 1, ", ".join(tn.suite_ids))
                    self.step_cells(sh, rs, 2, st, f"trs.{j}.{i}")

        col0 = 16
        self.next_row(sh)
        self.period_header(sh, col0, "tr")
        self.section(sh, "Tenants (in place until each cohort's lease rolls)")
        hdr = ("Tenant", "Suites", "Area SF", "Share", "Structure", "Terms", "Base year", "Stop (annual, building)",
               "Stop from", "Cohorts (SF)", "Billed recoveries (rent roll, annual)", "Base build (at RecOpex_base)",
               "Model year 1 (pool)", "Model year 1 + own-line share - billed", "(Model year 1 + own-line share) / billed", "Estimated stop (before the shift)")
        self.header_row(sh, hdr)
        g0 = {row.cohort_id: i for i, row in enumerate(self.r.rollover) if row.generation == 0}
        ppy = 12 // self.m
        for j, row in enumerate(tr.tenants):
            rr = self.next_row(sh)
            tn = self.inp.tenants[j]
            self.label(sh, rr, 0, row.tenant)
            self.text(sh, rr, 1, ", ".join(row.suite_ids))
            self.inp_cell(sh, rr, 2, row.area, "int", key="tr.row" if j == 0 else None)
            own_j = row.terms == "rent_roll"
            if own_j and tn.pro_rata_share is not None:
                self.inp_cell(sh, rr, 3, row.share, "pct")
            else:
                self.f(sh, rr, 3, Ref("tr.row", dr=j, dc=0) / Ref("in.nra"), "pct", engine=row.share)
            self.text(sh, rr, 4, row.structure)
            self.text(sh, rr, 5, "printed schedule" if row.terms == "schedule" else ("rent roll" if own_j else "building"))
            if row.base_year is not None:
                self.inp_cell(sh, rr, 6, row.base_year, "int")
            st = RecoveryStructure(row.structure)
            if st is RecoveryStructure.BASE_YEAR:
                if own_j and row.stop_estimated is not None:  # estimate moved by the calibration shift
                    self.inp_cell(sh, rr, 15, row.stop_estimated, "money")
                    self.f(sh, rr, 7, MAX(0, Ref("tr.row", dr=j, dc=15 - 2) - Ref("tr.shift")), "money", engine=row.stop)
                elif own_j and row.stop_source == "billed":
                    sh_j = Ref("tr.row", dr=j, dc=3 - 2)
                    billed = Ref("tr.row", dr=j, dc=10 - 2)
                    if self.book.has("ox.ptbase"):  # its share of what is recovered on its own comes out first
                        billed = MAX(0, billed - sh_j * Ref("ox.ptbase"))
                    self.f(sh, rr, 7, MAX(0, Ref("rc.recbase") - billed / sh_j), "money", engine=row.stop)
                elif own_j and row.stop_source != "building":
                    if row.stop is not None:
                        self.inp_cell(sh, rr, 7, row.stop, "money")
                    else:
                        self.text(sh, rr, 7, "after the hold")
                elif own_j:
                    self.f(sh, rr, 7, Ref("rc.stop0"), "money")
                else:
                    self.f(sh, rr, 7, Ref("rc.stop0"), "money")
                less = ", less the shift" if row.stop_estimated is not None else ""
                self.text(sh, rr, 8, {"expense_stop": "printed stop $/SF x NRA", "statement_year": "statement pool of the base year",
                                      "projected": "model pool of the base year", "backcast": "earliest known pool at opex growth" + less,
                                      "forward": "latest known pool carried forward at opex growth" + less,
                                      "billed": "RecOpex_base - billed / share",
                                      "building": "building stop Stop_0" + less}
                           .get(row.stop_source or "", row.stop_source))
            self.text(sh, rr, 9, "; ".join(f"{c}: {a:,.0f}" for c, a in tn.cohort_areas.items()))
            if row.billed is not None:
                self.inp_cell(sh, rr, 10, row.billed, "money")
            C = lambda dc: Ref("tr.row", dr=j, dc=dc - 2)  # noqa: E731,B023
            share, stop = C(3), C(7)

            def amount(pool, delta, st=st, own_j=own_j, share=share, stop=stop, no_stop=(row.stop is None and row.stop_source == "projected")):
                if st is RecoveryStructure.NET:
                    return pool * share if own_j else pool * Ref("rc.eff") * share
                if st is RecoveryStructure.BASE_YEAR:
                    if no_stop:
                        return Num(0)
                    if own_j:
                        return MAX(0, pool - stop * delta) * share
                    return Ref("rc.b") * MAX(0, pool - Ref("rc.stop0") * delta) * share
                return Num(0)

            if tn.recovery_steps:  # printed schedule: the charges in force at as-of
                self.f(sh, rr, 11, Ref(f"trs.{j}.0.r") if not tn.starts_later else Num(0), "money",
                       engine=row.base_annual)
            else:
                self.f(sh, rr, 11, amount(Ref("rc.recbase"), Num(1)), "money", engine=row.base_annual)
            first = Ref("tr.row", dr=j, dc=col0 - 2)
            self.f(sh, rr, 12, SUM(Rng(first, Ref("tr.row", dr=j, dc=col0 - 2 + ppy - 1))), "money",
                   engine=sum(row.by_period[:ppy]))
            if row.billed is not None:
                # billed includes the tenant's share of what is recovered on its own (taxes): added to the model side
                y1 = C(12) + (C(3) * Ref("ox.ptbase") if self.book.has("ox.ptbase") else Num(0))
                self.f(sh, rr, 13, y1 - C(10), "money")
                self.f(sh, rr, 14, IF(C(10).gt(0), y1 / C(10), Num(0)), "factor")
            areas = [(g0[c], a) for c, a in tn.cohort_areas.items() if c in g0]
            if tn.recovery_steps:
                ns = len(tn.recovery_steps)
                for t in range(1, self.K + 1):
                    terms = []
                    for i, a in areas:
                        s_c, x_c = Ref(f"ro.{i}", dc=16 - 3), Ref(f"ro.{i}", dc=17 - 3)
                        for q in range(ns):
                            sq = Ref(f"trs.{j}.{q}.s")
                            hi = x_c if q == ns - 1 else MIN(Ref(f"trs.{j}.{q + 1}.s"), x_c)
                            terms.append(Num(a) / C(2) * Ref(f"trs.{j}.{q}.r") / 12
                                         * overlap(MAX(sq, s_c), hi, self.P("ro.t", t), Ref("in.m")))
                    self.f(sh, rr, col0 + t - 1, total(terms), "money", engine=row.by_period[t - 1])
                continue
            for t in range(1, self.K + 1):
                clock = total([Num(a) * Ref("rb.occm", dc=t - 1, dr=i) for i, a in areas]) / (C(2) * Ref("in.m")) \
                    if areas else Num(0)
                expr = Ref("tr.k") * amount(self.P("rc.recopex", t), Ref("in.delta")) * clock
                self.f(sh, rr, col0 + t - 1, expr, "money", engine=row.by_period[t - 1])
        bst = RecoveryStructure(rc.structure)
        self.next_row(sh)
        if rc.market_structure:
            ng = sum(1 for row in self.r.rollover if row.generation >= 1)
            self.period_row(sh, col0, "Rolled space = rolled generations by market structure (Recoveries tab)", "tr.rolled",
                            lambda t: SUM(Rng(Ref("rc.gen", dc=t - 1), Ref("rc.gen", dc=t - 1, dr=ng - 1))) if ng else Num(0),
                            engine=tr.rolled)
        elif bst is RecoveryStructure.NET:
            self.period_row(sh, col0, "Rolled space = RecOpex x occ_roll x eff_mkt", "tr.rolled",
                            lambda t: self.P("rc.recopex", t) * self.P("rc.occ_roll", t) * Ref("rc.eff_mkt"), engine=tr.rolled)
        elif bst is RecoveryStructure.BASE_YEAR and self.book.has("rc.gen"):
            ng = sum(1 for row in self.r.rollover if row.generation >= 1)
            self.period_row(sh, col0, "Rolled space = rolled generations (Recoveries tab)", "tr.rolled",
                            lambda t: SUM(Rng(Ref("rc.gen", dc=t - 1), Ref("rc.gen", dc=t - 1, dr=ng - 1))), engine=tr.rolled)
        else:
            self.period_row(sh, col0, f"Rolled space ({bst.value}: none)", "tr.rolled", lambda t: Num(0), engine=tr.rolled)
        tot = [sum(row.by_period[t] for row in tr.tenants) + tr.rolled[t] for t in range(self.K)]
        self.period_row(sh, col0, "Recoveries = tenants + rolled space", "tr.total",
                        lambda t: SUM(Rng(Ref("tr.row", dc=col0 - 2 + t - 1), Ref("tr.row", dc=col0 - 2 + t - 1, dr=n - 1)))
                        + self.P("tr.rolled", t), engine=tuple(tot))

    # ================================================================ CashFlow

    def _oi_codes(self) -> list[str]:
        # The engine does not project input lines the property-type module supersedes (storage and
        # seniors model their own other income; cashflow.other_income). Such a line has no
        # ``other_income.<code>`` in the schedule, so it gets no row here either.
        codes = [ln.code for ln in self.inp.other_income_lines
                 if not self.lines or f"other_income.{ln.code}" in self.lines]
        for k in self.lines:
            if k.startswith("other_income.") and k.split(".", 1)[1] not in codes:
                codes.append(k.split(".", 1)[1])
        return codes

    def cashflow_tab(self) -> None:
        sh = "CashFlow"
        L = self.lines
        self.title(sh, "Cash flow (B.2-B.6)", "formulas referencing Rollover, Opex, Recoveries, Assumptions")
        col0 = 3
        self.period_header(sh, col0, "cf")
        P = lambda k, t: self.P(f"cf.{k}", t)  # noqa: E731
        E = lambda k: L.get(k)  # noqa: E731
        nro = max(1, self.n_ro) if not self.unit_kernel else 1
        blk = lambda name, t, n: SUM(Rng(Ref(f"rb.{name}", dc=t - 1), Ref(f"rb.{name}", dc=t - 1, dr=n - 1)))  # noqa: E731
        pt = self.inp.property.property_type
        self.section(sh, "Revenue")
        if self.unit_kernel:
            if pt is PropertyType.MULTIFAMILY:
                self.period_row(sh, col0, "Gross potential rent", "cf.gpr", lambda t: self.P("ur.gpr_tot", t), engine=E("gpr"))
                self.period_row(sh, col0, "Loss to lease", "cf.loss_to_lease", lambda t: self.P("ur.ltl_tot", t),
                                engine=E("loss_to_lease"))
            self.period_row(sh, col0, "Vacancy", "cf.turnover_vacancy", lambda t: self.P("ur.vac", t),
                            engine=E("turnover_vacancy"))
            if pt is PropertyType.MULTIFAMILY:
                self.period_row(sh, col0, "Concessions", "cf.free_rent", lambda t: self.P("ur.conc", t), engine=E("free_rent"))
            else:
                self.period_row(sh, col0, "Concessions", "cf.free_rent", lambda t: Num(0), engine=E("free_rent"))
            self.period_row(sh, col0, "Base rent", "cf.base_rent", lambda t: self.P("ur.base", t), engine=E("base_rent"))
            self.period_row(sh, col0, "Potential rent", "cf.potential_rent", lambda t: P("base_rent", t) + P("turnover_vacancy", t),
                            engine=E("potential_rent"))
        else:
            self.period_row(sh, col0, "Potential rent", "cf.potential_rent", lambda t: P("base_rent", t) + P("turnover_vacancy", t),
                            engine=E("potential_rent"))
            self.period_row(sh, col0, "Turnover vacancy", "cf.turnover_vacancy",
                            lambda t: blk("down", t, nro) + blk("struct", t, self.n_struct), engine=E("turnover_vacancy"))
            self.period_row(sh, col0, "Base rent", "cf.base_rent", lambda t: blk("rent", t, nro), engine=E("base_rent"))
            self.period_row(sh, col0, "Free rent", "cf.free_rent", lambda t: blk("free", t, nro), engine=E("free_rent"))
        self.period_row(sh, col0, "Recoveries", "cf.recoveries", lambda t: self.P("rc.total", t), engine=E("recoveries"))
        has_power = self.book.has("rc.power")
        if has_power:
            self.period_row(sh, col0, "Power reimbursement", "cf.power_reimbursement", lambda t: self.P("rc.power", t),
                            engine=E("power_reimbursement"))
        oi_keys: list[str] = []
        for code in self._oi_codes():
            key = f"cf.oi.{code}"
            eng = E(f"other_income.{code}")
            fn = self._oi_expr(code)
            if fn is None:
                r = self.next_row(sh)
                self.label(sh, r, 0, f"Other income: {code}")
                self.label(sh, r, 1, "static (engine)")
                vals = eng or (0.0,) * self.K
                for t in range(1, self.K + 1):
                    self.static(sh, r, col0 + t - 1, vals[t - 1], "money", key=key if t == 1 else None)
            else:
                self.period_row(sh, col0, f"Other income: {code}", key, fn, engine=eng)
            oi_keys.append(key)
        basis = lambda t: (P("potential_rent", t) + P("recoveries", t) + total([self.P(k, t) for k in oi_keys])  # noqa: E731
                           + (P("power_reimbursement", t) if has_power else Num(0)))
        self.period_row(sh, col0, "General vacancy = MAX(0, gv x Basis - turnover vacancy)", "cf.general_vacancy",
                        lambda t: MAX(0, Ref("as.general_vacancy_pct") * basis(t) - P("turnover_vacancy", t)),
                        engine=E("general_vacancy"))
        self.period_row(sh, col0, "Credit loss = cl x (Basis - turnover vacancy)", "cf.credit_loss",
                        lambda t: Ref("as.credit_loss_pct") * (basis(t) - P("turnover_vacancy", t)), engine=E("credit_loss"))
        self.oi_keys = oi_keys
        self.has_power = has_power
        self.period_row(sh, col0, "Effective gross income", "cf.egi", self._egi_expr, engine=E("egi"))
        self.section(sh, "Operating expenses")
        fixed = self.fixed_lines
        self.opex_keys = []
        for i, ln in enumerate(fixed):
            key = f"cf.opex.{ln.code.value}"
            self.period_row(sh, col0, ln.label, key, lambda t, i=i: Ref("ox.line.0", dc=t - 1, dr=i),
                            engine=E(f"opex.{ln.code.value}"))
            self.opex_keys.append(key)
        self.period_row(sh, col0, "Management fee", "cf.management_fee", lambda t: self.P("ox.fee", t), engine=E("management_fee"))
        self.period_row(sh, col0, "Total opex", "cf.total_opex", lambda t: self.P("ox.total", t), engine=E("total_opex"))
        self.period_row(sh, col0, "memo: recoverable opex", "cf.recoverable_opex", lambda t: self.P("ox.pool", t),
                        engine=E("recoverable_opex"))
        r = self.period_row(sh, col0, "Net operating income", "cf.noi", lambda t: P("egi", t) - P("total_opex", t), engine=E("noi"))
        self.book.name("CF_NOI", sh, r, col0, r, col0 + self.K - 1)
        self.section(sh, "Capital")
        if self.unit_kernel:
            if pt is PropertyType.MULTIFAMILY:
                self.period_row(sh, col0, "TI / turn cost", "cf.ti", lambda t: self.P("ur.turn", t), engine=E("ti"))
            else:
                self.period_row(sh, col0, "TI / turn cost", "cf.ti", lambda t: Num(0), engine=E("ti"))
            self.period_row(sh, col0, "Leasing commissions", "cf.lc", lambda t: Num(0), engine=E("lc"))
        else:
            self.period_row(sh, col0, "Tenant improvements", "cf.ti", lambda t: blk("ti", t, nro), engine=E("ti"))
            self.period_row(sh, col0, "Leasing commissions", "cf.lc", lambda t: blk("lc", t, nro), engine=E("lc"))
        self.period_row(sh, col0, "Reserves = rate x quantity x Delta x G(opex)", "cf.reserves",
                        lambda t: Ref("as.reserve_rate") * Ref("in.res_qty") * Ref("in.delta") * self.G(GrowthKey.OPEX, t),
                        engine=E("reserves"))
        ci_amt, ci_per = self.col_range("in.ci.amt", self.n_ci), self.col_range("in.ci.per", self.n_ci)
        self.period_row(sh, col0, "Scheduled capital items", "cf.capital_items",
                        lambda t: SUMPRODUCT(ci_per.eq(self.P("cf.t", t)) * ci_amt), engine=E("capital_items"))
        r = self.period_row(sh, col0, "Cash flow", "cf.cash_flow",
                            lambda t: P("noi", t) - P("ti", t) - P("lc", t) - P("reserves", t) - P("capital_items", t),
                            engine=E("cash_flow"))
        self.book.name("CF_CashFlow", sh, r, col0, r, col0 + self.K - 1)
        self.section(sh, "Occupancy (physical)")
        m, qty = Ref("in.m"), Ref("in.qty")
        if self.unit_kernel:
            self.period_row(sh, col0, "Occupancy", "cf.occupancy", lambda t: self.P("ur.occ", t), "pct", engine=E("occupancy"))
            self.period_row(sh, col0, "In-place occupancy", "cf.occ_in_place", lambda t: P("occupancy", t), "pct",
                            engine=E("occ_in_place"))
            self.period_row(sh, col0, "Rolled occupancy", "cf.occ_rolled", lambda t: Num(0), "pct", engine=E("occ_rolled"))
        else:
            area = self.col_range("ro.0", nro, dc=3) if self.n_ro else None
            gen0 = self.col_range("ro.0", nro, dc=1) if self.n_ro else None
            rolled = self.col_range("ro.0", nro, dc=2) if self.n_ro else None
            grp = self.col_range("ro.0", nro, dc=30 - 3) if self.n_ro else None
            occm = lambda t: Rng(Ref("rb.occm", dc=t - 1), Ref("rb.occm", dc=t - 1, dr=nro - 1))  # noqa: E731
            if self.n_ro:
                self.period_row(sh, col0, "Occupancy", "cf.occupancy", lambda t: SUMPRODUCT(grp, area, occm(t)) / (m * qty), "pct",
                                engine=E("occupancy"))
                self.period_row(sh, col0, "In-place occupancy", "cf.occ_in_place",
                                lambda t: SUMPRODUCT(grp, gen0, area, occm(t)) / (m * qty), "pct", engine=E("occ_in_place"))
                self.period_row(sh, col0, "Rolled occupancy", "cf.occ_rolled",
                                lambda t: SUMPRODUCT(grp, rolled, area, occm(t)) / (m * qty), "pct", engine=E("occ_rolled"))
            else:
                for k, lbl in (("occupancy", "Occupancy"), ("occ_in_place", "In-place occupancy"),
                               ("occ_rolled", "Rolled occupancy")):
                    self.period_row(sh, col0, lbl, f"cf.{k}", lambda t: Num(0), "pct", engine=E(k))

    def _oi_expr(self, code: str):
        """Formula for other-income line ``code`` (None -> static engine values)."""
        a = lambda f: self.opt(f"as.{f}")  # noqa: E731
        D = Ref("in.delta")
        if self.unit_kernel:
            if code == "utility_reimbursement" and self.book.has("rc.rubs"):
                return lambda t: self.P("rc.rubs", t)
            if code == "ancillary":
                return lambda t: a("anc_pct") * self.P("cf.base_rent", t)
            if code == "care":
                return lambda t: a("care_pct") * self.P("cf.base_rent", t)
            if code == "community_fees":
                return lambda t: a("fee_per_move_in") * Ref("um.n_tot") * self.P("cf.occupancy", t) * a("turnover_rate") * D
        ln = next((x for x in self.inp.other_income_lines if x.code == code), None)
        if ln is None:
            return None
        return lambda t: Ref(f"oir.{code}", dc=6) * D * self.G(ln.growth_key, t)

    def _egi_expr(self, t: int) -> Expr:
        P = lambda k: self.P(f"cf.{k}", t)  # noqa: E731
        oi = total([self.P(k, t) for k in self.oi_keys])
        pw = P("power_reimbursement") if self.has_power else Num(0)
        return P("base_rent") - P("free_rent") + P("recoveries") + pw + oi - P("general_vacancy") - P("credit_loss")

    # ================================================================ DCF

    def dcf_tab(self) -> None:
        sh = "DCF"
        d = self.r.dcf
        self.title(sh, "Discounted cash flow (B.7)")
        col0 = 3
        self.period_header(sh, col0, "dc")
        m, D, N = Ref("in.m"), Ref("in.delta"), Ref("in.N")
        r_ = Ref("as.discount_rate")
        L = self.lines
        self.period_row(sh, col0, "Discount exponent (years)", "dc.exp",
                        lambda t: IF(Ref("in.mid").eq(1), (self.P("dc.t", t) - 0.5) * D, self.P("dc.t", t) * D), "num4")
        self.period_row(sh, col0, "NOI", "dc.noi", lambda t: self.P("cf.noi", t), engine=L.get("noi"))
        self.period_row(sh, col0, "Reserves", "dc.res", lambda t: self.P("cf.reserves", t), engine=L.get("reserves"))
        self.period_row(sh, col0, "Cash flow", "dc.cf", lambda t: self.P("cf.cash_flow", t), engine=L.get("cash_flow"))
        self.period_row(sh, col0, "Discount factor", "dc.df",
                        lambda t: IF(self.P("dc.t", t).le(N), POWER(1 + r_, -self.P("dc.exp", t)), 0), "factor",
                        engine=L.get("discount_factor"))
        self.period_row(sh, col0, "Present value", "dc.pv", lambda t: self.P("dc.cf", t) * self.P("dc.df", t),
                        engine=L.get("pv"))
        self.section(sh, "Terminal value and value")
        T = self.PR("dc.t")
        forward = SUMPRODUCT(T.gt(N) * T.le(N + 12 / m) * self.PR("dc.noi"))  # the year after the hold only
        final = SUMPRODUCT(T.gt(N - 12 / m) * T.le(N) * self.PR("dc.noi"))
        res_fwd = SUMPRODUCT(T.gt(N) * T.le(N + 12 / m) * self.PR("dc.res"))
        res_fin = SUMPRODUCT(T.gt(N - 12 / m) * T.le(N) * self.PR("dc.res"))

        def row(label: str, key: str, expr: Expr, fmt: str, eng: Any = ..., name: str | None = None) -> None:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, label)
            self.f(sh, rr, 2, expr, fmt, key=key, engine=eng)
            if name:
                self.book.name(name, sh, rr, 2)

        g = (lambda f: getattr(d, f)) if d is not None else (lambda f: ...)
        row("Discount rate r", "dc.r", r_, "rate", g("discount_rate"))
        row("Exit cap rate", "dc.xc", Ref(self.exit_key), "rate", g("exit_cap") if d and d.exit_cap is not None else ...)
        row("Selling cost", "dc.sc", Ref("as.selling_cost_pct"), "pct", g("selling_cost"))
        row("Terminal NOI (forward or final year; net of reserves if configured)", "dc.noi_term",
            IF(Ref("in.term_final").eq(1), final, forward) - IF(Ref("in.cap_net_res").eq(1), IF(Ref("in.term_final").eq(1), res_fin, res_fwd), 0),
            "money", g("noi_terminal") if d and d.noi_terminal is not None else ..., name="NOI_Terminal")
        row("Gross reversion = NOI_term / exit cap", "dc.tvg", Ref("dc.noi_term") / Ref("dc.xc"), "money",
            g("tv_gross") if d and d.tv_gross is not None else ...)
        row("Net reversion = gross x (1 - selling cost)", "dc.tvn", Ref("dc.tvg") * (1 - Ref("dc.sc")), "money", g("tv_net"))
        row("PV of reversion (from end of hold)", "dc.pvtv", Ref("dc.tvn") * POWER(1 + Ref("dc.r"), -N * D), "money",
            g("pv_terminal"))
        row("PV of cash flows", "dc.pvcf", SUM(self.PR("dc.pv")), "money", g("pv_cash_flows"))
        row("DCF value", "dc.value", Ref("dc.pvcf") + Ref("dc.pvtv"), "money", g("value"), name="Val_DCF")
        row("Terminal share", "dc.ts", IF(Ref("dc.value").ne(0), Ref("dc.pvtv") / Ref("dc.value"), 0), "pct", g("terminal_share"))
        row("Implied going-in cap = year-1 NOI / value", "dc.igc",
            IF(Ref("dc.value").ne(0), SUMPRODUCT(T.le(12 / m) * self.PR("dc.noi")) / Ref("dc.value"), 0), "rate",
            g("implied_going_in_cap") if d and d.implied_going_in_cap is not None else ...)
        if d is None:
            self.note(sh, "DCF not produced by the engine for this loan; formulas shown for reference only.")

    # ================================================================ InPlaceCap

    def inplace_tab(self) -> None:
        sh = "InPlaceCap"
        ip = self.r.in_place
        self.title(sh, "In-place direct capitalization (B.8)")
        st = self.inp.recovery.structure

        def row(label: str, key: str, expr: Any, fmt: str = "money", eng: Any = ..., name: str | None = None,
                kind: str = "f") -> None:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, label)
            if kind == "f":
                self.f(sh, rr, 2, expr, fmt, key=key, engine=eng)
            else:
                self.inp_cell(sh, rr, 2, expr, fmt, key=key)
            if name:
                self.book.name(name, sh, rr, 2)

        self.section(sh, "Occupancy and in-place revenue")
        if self.unit_kernel:
            row("As-of occupancy (occupied units / units)", "ip.occ", Ref("um.occ0") if self.book.has("um.occ0") else Ref("in.bp_occ"),
                "pct", ip.occupancy if ip else ...)
        elif self.inp.cohorts:
            # LeasedModule.in_place_revenue (data center included, SF basis): capped at 1
            row("As-of occupancy = MIN(1, occupied area / quantity)", "ip.occ",
                MIN(1, self._less_later(self._cohort_area(vacant=False), "area") / Ref("in.qty")), "pct",
                ip.occupancy if ip else ...)
        else:
            row("As-of occupancy", "ip.occ", Ref("in.bp_occ"), "pct", ip.occupancy if ip else ...)
        comps = list(ip.rev_components) if ip else ["contract_rent", "recoveries", "other_income_base"]
        comp_keys = []
        for name in comps:
            eng = ip.rev_components[name] if ip else ...
            key = f"ip.c.{name}"
            if name == "contract_rent":
                if self.unit_kernel and self.book.has("um.o"):
                    expr = SUMPRODUCT(self.col_range("um.o", self.n_um), self.col_range("um.ip", self.n_um)) * 12
                elif self.inp.cohorts:
                    expr = self._less_later(SUM(self.col_range("co.0.rent", self.n_co)), "rent")
                else:
                    expr = None
            elif name == "recoveries" and self.tenant_path:
                # tenant by tenant: factor x base build (TenantRecoveries tab) at the as-of occupancy
                expr = Ref("tr.ip") * Ref("ip.occ") / Ref("tr.occ")
            elif name == "recoveries":
                if st in (RecoveryStructure.NET, RecoveryStructure.BASE_YEAR):
                    expr = Ref("rc.b") * MAX(0, Ref("rc.recbase") - Ref("rc.stop0")) * Ref("ip.occ") if st is RecoveryStructure.BASE_YEAR \
                        else Ref("rc.recbase") * Ref("ip.occ") * Ref("rc.eff")
                else:
                    expr = Num(0)
            elif name == "other_income_base":
                oi = [Ref(f"in.oi.{ln.code}") for ln in self.inp.other_income_lines]
                expr = total(oi)
            else:
                expr = None
            if name == "recoveries" and expr is not None and self.book.has("ox.ptbase"):
                expr = expr + Ref("ox.ptbase") * Ref("ip.occ")  # lines recovered on their own (taxes)
            rr = self.next_row(sh)
            self.label(sh, rr, 0, f"Revenue: {name}")
            if expr is None:
                self.static(sh, rr, 2, eng if eng is not ... else 0.0, "money", key=key)
            else:
                self.f(sh, rr, 2, expr, "money", key=key, engine=eng)
            comp_keys.append(key)
        row("Other income (base period)", "ip.oi_base", Ref("ip.c.other_income_base") if "other_income_base" in comps else Num(0),
            "money", ip.other_income_base if ip else ...)
        row("Rev_ip", "ip.rev", total([Ref(k) for k in comp_keys]), "money", ip.rev_in_place if ip else ...)
        row("Credit loss = cl x Rev_ip", "ip.cl", Ref("as.credit_loss_pct") * Ref("ip.rev"), "money", ip.credit_loss if ip else ...)
        row("Management fee = phi x MAX(0, Rev_ip - CL)", "ip.fee", Ref("ox.phi") * MAX(0, Ref("ip.rev") - Ref("ip.cl")),
            "money",
            ip.management_fee if ip else ...)
        row("Fixed base opex (statement)", "ip.fixed", Ref("ox.fixedbase"), "money", ip.fixed_opex if ip else ...)
        row("NOI in place", "ip.noi", Ref("ip.rev") - Ref("ip.cl") - Ref("ip.fixed") - Ref("ip.fee"), "money",
            ip.noi_in_place if ip else ..., name="NOI_InPlace")
        has_t12 = ip is not None and ip.noi_capitalized is not None
        row("NOI capitalized: latest trailing 12 months (Inputs), else NOI in place", "ip.noi_t12cap",
            Ref("in.cap_t12") if has_t12 else Ref("ip.noi"), "money", ip.noi_for_cap if ip else ...)
        row("Reserves deducted for cap = reserve rate x reserve quantity (if configured)", "ip.res",
            IF(Ref("in.cap_net_res").eq(1), Ref("as.reserve_rate") * Ref("in.res_qty"), 0), "money")
        row("NOI used for cap (less reserves if configured)", "ip.noi_cap", Ref("ip.noi_t12cap") - Ref("ip.res"), "money")
        row("NOI T-12 (cross-check)", "ip.t12", Ref("in.bp_noi"), "money", ip.noi_t12 if ip and ip.noi_t12 is not None else ...)
        row("NOI in place vs T-12", "ip.var", IF(Ref("ip.t12").ne(0), (Ref("ip.noi") - Ref("ip.t12")) / ABS(Ref("ip.t12")), 0), "pct")
        self.section(sh, "Value")
        src = ip.cap_source if ip else CapSource.LIBRARY
        rr = self.next_row(sh)
        self.label(sh, rr, 0, f"Cap rate (source: {src.value})")
        if src is CapSource.LIBRARY:
            self.f(sh, rr, 2, Ref("as.going_in_cap_rate"), "rate", key="ip.cap", engine=ip.cap_rate if ip else ...)
        else:
            self.inp_cell(sh, rr, 2, ip.cap_rate if ip else None, "rate", key="ip.cap", override=src is CapSource.OVERRIDE)
        self.book.name("Rate_CapInPlace", sh, rr, 2)
        ci_amt, ci_x = self.col_range("in.ci.amt", self.n_ci), self.col_range("in.ci.x", self.n_ci)
        row("Capital deduction (scheduled items before month window; earlier dates included, as DCF period 1)",
            "ip.deduct", SUMPRODUCT(ci_x.lt(Ref("in.deduct_window")) * ci_amt), "money", ip.cap_deduct if ip else ...)
        row("NOI / cap - deduction (0 if cap <= 0)", "ip.raw",
            IF(Ref("ip.cap").gt(0), Ref("ip.noi_cap") / Ref("ip.cap") - Ref("ip.deduct"), 0), "money")
        val_eng = ip.value if ip is not None and ip.value is not None else ...
        if ip is not None and ip.value is None:
            val_eng = ""
        row("Direct cap value (blank = dropped: NOI <= 0 or value <= 0 after deduction)", "ip.value",
            IF(Ref("ip.noi_t12cap").gt(0), IF(Ref("ip.raw").gt(0), Ref("ip.raw"), ""), ""), "money", val_eng, name="Val_Cap")

    # ================================================================ Indexing

    def indexing_tab(self) -> None:
        sh = "Indexing"
        ix = self.r.indexing
        self.title(sh, "NCREIF indexing of the origination value (B.10)")
        if ix is None:
            self.note(sh, "Index approach not produced (no reviewed appraisal or no NCREIF series).")
            for nm, key in (("Idx_A", "ix.A"), ("Val_Index", "ix.value")):
                rr = self.next_row(sh)
                self.label(sh, rr, 0, nm)
                self.static(sh, rr, 2, None, key=key)
                self.book.name(nm, sh, rr, 2)
            return
        embed = self.inp.settings.index.embed_series

        def row(label: str, key: str, expr: Any, fmt: str, eng: Any = ..., name: str | None = None, kind: str = "f") -> None:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, label)
            if kind == "f":
                self.f(sh, rr, 2, expr, fmt, key=key, engine=eng)
            elif kind == "s":
                self.static(sh, rr, 2, expr, fmt, key=key)
            else:
                self.inp_cell(sh, rr, 2, expr, fmt, key=key)
            if name:
                self.book.name(name, sh, rr, 2)

        row("Origination value V0", "ix.v0", Ref("in.o_value") if self.book.has("in.o_value") else Num(ix.v0), "money", ix.v0)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Appraisal date d0")
        self.f(sh, rr, 2, Ref("in.o_date") if self.book.has("in.o_date") else Num(0), "date", key="ix.d0")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "NCREIF cut")
        self.text(sh, rr, 2, ix.cut.description)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Basis / lag quarters")
        self.text(sh, rr, 2, ix.basis.value)
        self.static(sh, rr, 3, ix.lag_quarters, "int")
        if ix.basis != self.inp.settings.index.basis:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Configured basis (not in the NCREIF series; basis above used instead)")
            self.text(sh, rr, 2, self.inp.settings.index.basis.value)
        for m in self.inp.ncreif.skipped_cuts if self.inp.ncreif is not None else ():
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Skipped incomplete NCREIF cut (V-IN-32; more specific cut missing quarters)")
            self.text(sh, rr, 2, m)
        if self.inp.ncreif is not None and embed:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Property count (min over quarters used)")
            pc = [c for q, c in zip(self.inp.ncreif.quarters, self.inp.ncreif.prop_count) if q in ix.quarters]
            self.static(sh, rr, 2, min(pc) if pc else None, "int")
        if embed and ix.quarters:
            self._index_series(sh, ix)
            Aexpr = Ref("ixq.cumA", dr=len(ix.quarters) - 1)
            Iexpr = Ref("ixq.cumI", dr=len(ix.quarters) - 1) - 1
            self.section(sh, "Products")
            row("Appreciation factor A", "ix.A", Aexpr, "factor", ix.A, name="Idx_A")
            row("Cumulative income return I", "ix.I", Iexpr, "factor", ix.I)
        else:
            self.note(sh, "NCREIF quarterly series not embedded (index.embed_series = false, H.1); products are static values.")
            self.section(sh, "Products")
            row("Appreciation factor A", "ix.A", ix.A, "factor", name="Idx_A", kind="s")
        self.section(sh, "Value")
        row("Indexed value V0 x A (market value change only)", "ix.value", Ref("ix.v0") * Ref("ix.A"), "money", ix.value,
            name="Val_Index")

    def _index_series(self, sh: str, ix) -> None:
        self.section(sh, "Quarterly series (values) and growth factors (formulas)")
        r = self.next_row(sh)
        hdr = ("Quarter", "Start", "End", "a_q", "Income return", "Price change", "Cap rate", "Weight",
               "(1+a)^w", "Cumulative A", "(1+inc)^w", "Cumulative I+1")
        self.header_row(sh, hdr, r)
        ser = self.inp.ncreif
        nq = len(ix.quarters)
        lag = ix.lag_quarters > 0
        for i, q in enumerate(ix.quarters):
            rr = self.next_row(sh)
            k = "ixq" if i == 0 else None
            self.static(sh, rr, 0, q, "int", key=k)
            qs, qe = quarter_bounds(q)
            self.static(sh, rr, 1, qs, "date")
            self.static(sh, rr, 2, qe, "date")
            self.inp_cell(sh, rr, 3, ix.a_q[i], "rate4")
            self.inp_cell(sh, rr, 4, ix.income_q[i], "rate4")
            if ser is not None and q in ser.quarters:
                j = ser.quarters.index(q)
                self.inp_cell(sh, rr, 5, ser.price_change[j], "rate4")
                self.inp_cell(sh, rr, 6, ser.cap_rate[j], "rate4")
            Q = lambda dc: Ref("ixq", dc=dc, dr=i)  # noqa: E731
            days = Q(2) - Q(1) + 1
            as_of, d0 = Ref("in.as_of"), Ref("ix.d0")
            if nq == 1 and lag:  # q0 is the last published quarter: rest of q0 only (engine.indexing.quarter_weights)
                w, eng = (Q(2) - d0) / days, ix.w0
            elif nq == 1:  # same quarter: (as_of - d0) / days in q0
                d0_date = self.inp.origination.date if self.inp.origination is not None else qs
                w, eng = (as_of - d0) / days, (self.inp.as_of - d0_date).days / ((qe - qs).days + 1)
            elif i == 0:
                w, eng = (Q(2) - d0) / days, ix.w0
            elif i == nq - 1:
                w, eng = ((Num(1), 1.0) if lag else ((as_of - Q(1) + 1) / days, ix.w1))
            else:
                w, eng = Num(1), 1.0
            self.f(sh, rr, 7, w, "num4", engine=eng)
            for fc, src, cum, ck in ((8, 3, 9, "cumA"), (10, 4, 11, "cumI")):
                self.f(sh, rr, fc, POWER(1 + Q(src), Q(7)), "factor")
                prev = Num(1) if i == 0 else Ref(f"ixq.{ck}", dr=i - 1)
                self.f(sh, rr, cum, prev * Q(fc), "factor", key=f"ixq.{ck}" if i == 0 else None)

    # ================================================================ Reconciliation

    def reconciliation_tab(self) -> None:
        sh = "Reconciliation"
        rec = self.r.reconciliation
        self.title(sh, "Reconciliation (B.11)", "confidence values come from flags (listed below)")
        r = self.next_row(sh)
        hdr = ("Approach", "Value (blank = dropped: value <= 0 or absent)", "Base weight", "Confidence",
               "Effective confidence", "Final weight", "Value if weighted")
        self.header_row(sh, hdr, r)
        rows = {a.approach: a for a in rec.approaches} if rec else {}
        val_ref = {Approach.DCF: "dc.value", Approach.CAP: "ip.value", Approach.INDEX: "ix.value"}
        for i, ap in enumerate((Approach.DCF, Approach.CAP, Approach.INDEX)):
            rr = self.next_row(sh)
            k = "rec" if i == 0 else None
            self.label(sh, rr, 0, ap.value)
            if k:
                self.book.anchor("rec", sh, rr, 0)
            ra = rows.get(ap)
            V = lambda dc: Ref("rec", dc=dc, dr=i)  # noqa: E731
            if ra is not None and self.book.has(val_ref[ap]):
                src = Ref(val_ref[ap])
                # B.8 / B.11: a value <= 0 is a dropped approach (blank, weight 0); the cap cell is already blank then
                self.f(sh, rr, 1, src if ap is Approach.CAP else IF(src.gt(0), src, ""), "money",
                       engine=ra.value if ra.value is not None else "")
            else:
                self.static(sh, rr, 1, None)
                self.label(sh, rr, 2, "dropped")
            bw = ra.base_weight if ra else self.inp.weights.get(ap, 0.0)
            self.inp_cell(sh, rr, 2, bw, "pct")
            self.f(sh, rr, 3, MIN(1, MAX(0, Ref(f"rec.conf0.{ap.value}"))), "pct")
            self.f(sh, rr, 4, IF(V(1).eq(""), 0, V(3)), "pct")
            denom = SUMPRODUCT(self.col_range("rec", 3, dc=2), self.col_range("rec", 3, dc=4))
            self.f(sh, rr, 5, IF(denom.gt(0), V(2) * V(4) / denom, 0), "pct", engine=ra.weight if ra else ...)
            self.f(sh, rr, 6, IF(V(5).gt(0), V(1), ""), "money")
        w, v = self.col_range("rec", 3, dc=5), self.col_range("rec", 3, dc=1)

        def row(label: str, key: str, expr: Expr, fmt: str, eng: Any = ..., name: str | None = None) -> None:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, label)
            self.f(sh, rr, 1, expr, fmt, key=key, engine=eng)
            if name:
                self.book.name(name, sh, rr, 1)

        self.next_row(sh)
        g = (lambda f: getattr(rec, f)) if rec else (lambda f: ...)
        row("Reconciled value V = sum w_k V_k", "rec.v", SUMPRODUCT(w, v), "money", g("value"), "Val_Reconciled")
        vw = self.col_range("rec", 3, dc=6)
        row("Dispersion = (max - min of weighted values) / V", "rec.disp",
            IF(Ref("rec.v").ne(0), (MAX(vw) - MIN(vw)) / Ref("rec.v"), 0), "pct", g("dispersion"))
        row("Reported value (rounded, H.2 #13)", "rec.rounded",
            IF(ABS(Ref("rec.v")).ge(Ref("in.round_thr")), ROUND(Ref("rec.v"), Ref("in.round_hi")),
               ROUND(Ref("rec.v"), Ref("in.round_lo"))), "money", g("value_rounded"))
        row("Sum of weights", "rec.wsum", SUM(w), "pct")
        self.section(sh, "Confidence deductions (B.11)")
        r = self.header_row(sh, ("Flag code", "Approach", "Deduction"))
        if not self.inp.confidence_deductions:
            self.note(sh, "(none)")
        for cd in self.inp.confidence_deductions:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, cd.flag_code)
            self.text(sh, rr, 1, cd.approach.value)
            self.static(sh, rr, 2, cd.deduction, "pct")
        self.section(sh, "Pre-engine confidence (EngineInput.confidence; 1 when not given)")
        for ap in (Approach.DCF, Approach.CAP, Approach.INDEX):
            rr = self.next_row(sh)
            self.label(sh, rr, 0, ap.value)
            self.inp_cell(sh, rr, 2, self.inp.confidence.get(ap, 1.0), "pct", key=f"rec.conf0.{ap.value}")
        if self._bench_block:
            benchmark_tab.build(self, self.r.benchmark)

    def _dcf_at(self, r_: Expr, xc: Expr) -> Expr:
        """DCF value at discount rate ``r_`` and exit cap ``xc``, cash flows held (run.py dcf_at)."""
        cf = self.PR("dc.cf") * self.PR("dc.t").le(Ref("in.N"))  # cash flows inside the hold (follows Inputs)
        return (SUMPRODUCT(cf, POWER(1 + r_, -self.PR("dc.exp")))
                + Ref("dc.noi_term") / xc * (1 - Ref("dc.sc")) * POWER(1 + r_, -Ref("in.N") * Ref("in.delta")))

    # ================================================================ Bridge

    def bridge_tab(self) -> None:
        sh = "Bridge"
        b = self.r.bridge
        self.title(sh, "Value bridge, origination to current (B.12)", "step 6 = residual; Bridge_Check must equal 0")
        if b is None:
            self.note(sh, "Bridge not produced (no reviewed appraisal or no reconciled value).")
            self._bridge_placeholder(sh)
            return
        self.text(sh, self.next_row(sh), 0, f"mode: {b.mode.value}")
        if self.r.in_place is not None and self.r.in_place.noi_capitalized is not None:
            self.note(sh, "State 1 is the in-place NOI and its pieces; the direct cap capitalizes the latest T-12 NOI "
                          "(In_Place). The difference, and the other approaches' weight, fall in the last step.")
        r = self.header_row(sh, ("Argument", "", "State 0 (origination)", "State 1 (current)"))
        s0, s1 = b.state0, b.state1
        have_o = self.book.has("in.o_value")
        args = ("occ", "rev_occ", "other", "opex", "cap", "quantity")
        o = self.inp.origination
        st0 = {
            "occ": Ref("in.o_occ") if have_o else None,
            "quantity": Ref("in.o_qty") if have_o else None,
            # occ*Q of 0 (fully vacant): bridge.py collapses to the NOI bridge and never uses rev_occ; show 0, not #DIV/0!
            "rev_occ": IF((Ref("in.o_occ") * Ref("in.o_qty")).eq(0), 0,
                          Ref("in.o_rrnet") / (Ref("in.o_occ") * Ref("in.o_qty")))
            if (o is not None and o.rent_and_recoveries_net is not None) else None,
            "other": None,
            "opex": None,
            "cap": Ref("in.o_noi") / Ref("in.o_value") if have_o else None,
        }
        if o is not None and o.rent_and_recoveries_net is not None and have_o:
            # bridge.py: a missing other income or total opex is implied from NOI_0 = R + other - opex (both missing: other 0)
            rr0, noi0 = Ref("in.o_rrnet"), Ref("in.o_noi")
            has_oth, has_opx = o.other_income is not None, o.total_opex is not None
            oth = Ref("in.o_other") if has_oth else (Num(0) if not has_opx else None)
            opx = Ref("in.o_opex") if has_opx else None
            st0["other"] = oth if oth is not None else noi0 + opx - rr0
            st0["opex"] = opx if opx is not None else rr0 + st0["other"] - noi0
        st1 = {
            "occ": Ref("ip.occ"),
            "quantity": Ref("in.qty"),
            "rev_occ": IF((Ref("ip.occ") * Ref("in.qty")).eq(0), 0,
                          (Ref("ip.rev") - Ref("ip.cl") - Ref("ip.oi_base")) / (Ref("ip.occ") * Ref("in.qty"))),
            "other": Ref("ip.oi_base"),
            "opex": Ref("ip.fixed") + Ref("ip.fee"),
            "cap": IF(Ref("rec.v").ne(0), Ref("ip.noi") / Ref("rec.v"), 0),
        }
        for i, a in enumerate(args):
            rr = self.next_row(sh)
            if i == 0:
                self.book.anchor("br.st", sh, rr, 2)
            self.label(sh, rr, 0, a)
            for col, st, sm in ((2, st0, s0), (3, st1, s1)):
                eng = getattr(sm, a) if sm is not None else ...
                if st[a] is None:
                    self.static(sh, rr, col, eng if eng is not ... else None, "num4")
                else:
                    self.f(sh, rr, col, st[a], "num4", engine=eng)
        S = lambda a, s: Ref("br.st", dc=s, dr=args.index(a))  # noqa: E731
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "NCREIF cap-rate change dcap (q0 -> q1)")
        self.inp_cell(sh, rr, 2, b.dcap_ncreif if b.dcap_ncreif is not None else 0.0, "rate", key="br.dcap")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "V0")
        self.f(sh, rr, 2, Ref("in.o_value") if have_o else Num(b.v0), "money", key="br.v0", engine=b.v0)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "V (reconciled, unrounded)")
        self.f(sh, rr, 2, Ref("rec.v"), "money", key="br.v1", engine=b.v1)

        def F(occ: Expr, rev: Expr, q: Expr, oth: Expr, opx: Expr, cap: Expr) -> Expr:
            return (occ * q * rev + oth - opx) / cap

        exprs: list[Expr | None] = []
        n = len(b.steps)
        V0, V1 = Ref("br.v0"), Ref("br.v1")
        if b.mode is BridgeMode.FULL and n == 6 and None not in (st0["rev_occ"], st0["other"], st0["opex"]):
            o1, r0, q0, r1, q1 = S("occ", 1), S("rev_occ", 0), S("quantity", 0), S("rev_occ", 1), S("quantity", 1)
            oth0, oth1, opx0, opx1, c0 = S("other", 0), S("other", 1), S("opex", 0), S("opex", 1), S("cap", 0)
            f1 = F(o1, r0, q0, oth0, opx0, c0)
            f2 = F(o1, r1, q1, oth0, opx0, c0)
            f3 = F(o1, r1, q1, oth1, opx0, c0)
            f4 = F(o1, r1, q1, oth1, opx1, c0)
            f5 = F(o1, r1, q1, oth1, opx1, c0 + Ref("br.dcap"))
            exprs = [f1 - V0, f2 - f1, f3 - f2, f4 - f3, f5 - f4, None]
        elif b.mode is BridgeMode.TWO_STEP and n == 2:
            exprs = [V0 * (Ref("ix.A") - 1) if self.r.indexing is not None else None, None]
        elif b.mode is BridgeMode.NOI_COLLAPSED and n == 3 and have_o:
            c0 = S("cap", 0)
            exprs = [Ref("ip.noi") / c0 - V0, Ref("ip.noi") / (c0 + Ref("br.dcap")) - Ref("ip.noi") / c0, None]
        else:
            exprs = [None] * n
        self.section(sh, "Steps (fixed order, sequential substitution)")
        r = self.header_row(sh, ("#", "Step", "Amount", "Rounded", "Cumulative"))
        first = self._rows[sh]
        for i in range(6):
            rr = self.next_row(sh)
            if i == 0:
                self.book.anchor("br.steps", sh, rr, 2)
            if i >= n:
                self.static(sh, rr, 0, i + 1, "int")
                self.label(sh, rr, 1, "(not used in this mode)")
                continue
            stp = b.steps[i]
            self.static(sh, rr, 0, stp.n, "int")
            self.label(sh, rr, 1, stp.label)
            A = lambda j, dc=0: Ref("br.steps", dc=dc, dr=j)  # noqa: E731
            if i == n - 1:
                amt: Expr | None = V1 - V0 - (SUM(Rng(A(0), A(n - 2))) if n > 1 else Num(0))
            else:
                amt = exprs[i] if i < len(exprs) else None
            if amt is None:
                self.static(sh, rr, 2, stp.amount, "money")
            else:
                self.f(sh, rr, 2, amt, "money", engine=stp.amount)
            if i == n - 1:
                rnd = ROUND(V1, 0) - ROUND(V0, 0) - (SUM(Rng(A(0, 1), A(n - 2, 1))) if n > 1 else Num(0))
            else:
                rnd = ROUND(A(i), 0)
            self.f(sh, rr, 3, rnd, "money", engine=stp.amount_rounded)
            self.f(sh, rr, 4, A(i) if i == 0 else A(i - 1, 2) + A(i), "money", engine=stp.cumulative)
        self.book.name("Bridge_Steps", sh, first, 2, first + 5, 2)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Bridge_Check = sum(rounded) - (round(V) - round(V0))")
        self.f(sh, rr, 3, SUM(Rng(Ref("br.steps", dc=1), Ref("br.steps", dc=1, dr=5))) - (ROUND(V1, 0) - ROUND(V0, 0)),
               "money", key="br.check", engine=b.check)
        self.book.name("Bridge_Check", sh, rr, 3)

    def _bridge_placeholder(self, sh: str) -> None:
        first = self._rows[sh]
        for i in range(6):
            rr = self.next_row(sh)
            self.static(sh, rr, 0, i + 1, "int")
            self.static(sh, rr, 2, None, key="br.steps" if i == 0 else None)
        self.book.name("Bridge_Steps", sh, first, 2, first + 5, 2)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Bridge_Check (no bridge: 0)")
        self.f(sh, rr, 3, Num(0), "money", key="br.check")
        self.book.name("Bridge_Check", sh, rr, 3)

    # ================================================================ Sensitivity

    def sensitivity_tab(self) -> None:
        sh = "Sensitivity"
        sens = self.r.sensitivities
        self.title(sh, "Sensitivities (B.13)", "DCF and cap grids are live; tornado and index alternatives are static")
        g = sens.dcf_grid
        if g is not None and self.r.dcf is not None:
            self.section(sh, "DCF value: discount rate (rows) x exit cap (columns), cash flows held")
            base_r, base_x = self.r.dcf.discount_rate, self.r.dcf.exit_cap or self.a.exit_cap()
            r = self.next_row(sh)
            self.label(sh, r, 0, "offset", kind="header")
            for j, cv in enumerate(g.col_values):
                self.inp_cell(sh, r, 2 + j, cv - base_x, "rate", key="sg.dcf.coff" if j == 0 else None)
            r = self.next_row(sh)
            self.label(sh, r, 1, "exit cap ->", kind="header")
            for j in range(len(g.col_values)):
                self.f(sh, r, 2 + j, Ref(self.exit_key) + Ref("sg.dcf.coff", dc=j), "rate", key="sg.dcf.x" if j == 0 else None,
                       engine=g.col_values[j])
            for i, rv in enumerate(g.row_values):
                rr = self.next_row(sh)
                self.inp_cell(sh, rr, 0, rv - base_r, "rate", key="sg.dcf.roff" if i == 0 else None)
                rate = Ref("as.discount_rate") + Ref("sg.dcf.roff", dr=i)
                self.f(sh, rr, 1, rate, "rate", engine=rv)
                for j in range(len(g.col_values)):
                    expr = self._dcf_at(Ref("sg.dcf.roff", dc=1, dr=i), Ref("sg.dcf.x", dc=j))
                    eng = g.values[i][j]
                    self.f(sh, rr, 2 + j, expr, "money", key="sg.dcf" if (i == 0 and j == 0) else None,
                           engine=eng if eng is not None else ...)
        cg = sens.cap_grid
        if cg is not None and self.r.in_place is not None:
            self.section(sh, "In-place cap value: cap rate (rows) x NOI change (columns)")
            base_c = self.r.in_place.cap_rate
            r = self.next_row(sh)
            self.label(sh, r, 1, "NOI change ->", kind="header")
            for j, cv in enumerate(cg.col_values):
                self.inp_cell(sh, r, 2 + j, cv, "pct", key="sg.cap.chg" if j == 0 else None)
            for i, rv in enumerate(cg.row_values):
                rr = self.next_row(sh)
                self.inp_cell(sh, rr, 0, rv - base_c, "rate", key="sg.cap.roff" if i == 0 else None)
                self.f(sh, rr, 1, Ref("ip.cap") + Ref("sg.cap.roff", dr=i), "rate", engine=rv)
                for j in range(len(cg.col_values)):
                    # direct_cap.value_at: NOI capitalized x (1 + chg), reserves held, blank when NOI <= 0, cap <= 0 or
                    # value <= 0
                    noi_j = Ref("ip.noi_t12cap") * (1 + Ref("sg.cap.chg", dc=j))
                    cap_i = Ref("sg.cap.roff", dc=1, dr=i)
                    v = (noi_j - Ref("ip.res")) / cap_i - Ref("ip.deduct")
                    expr = IF(noi_j.gt(0), IF(cap_i.gt(0), IF(v.gt(0), v, ""), ""), "")
                    eng = cg.values[i][j]
                    self.f(sh, rr, 2 + j, expr, "money", engine=eng if eng is not None else "")
        self.section(sh, "Tornado (one-at-a-time full engine re-runs; static)")
        r = self.header_row(sh, ("Driver", "Case", "V_dcf", "V", "Delta V_dcf", "Delta V"))
        for tr in sens.tornado:
            rr = self.next_row(sh)
            self.static(sh, rr, 0, tr.driver)
            self.static(sh, rr, 1, tr.case)
            for c, v in enumerate((tr.value_dcf, tr.value, tr.delta_dcf, tr.delta_value), start=2):
                self.static(sh, rr, c, v, "money")
        self.section(sh, "Index alternatives (static)")
        for ia in sens.index_alt:
            rr = self.next_row(sh)
            self.static(sh, rr, 0, ia.label)
            self.static(sh, rr, 1, ia.cut)
            self.static(sh, rr, 2, ia.value, "money")

    # ================================================================ not-produced (failed loans)

    def not_produced_tabs(self) -> None:
        status = self.r.meta.status.value
        for sh in ("Rollover", "Opex", "Recoveries", "TenantRecoveries", "CashFlow", "DCF", "InPlaceCap", "Indexing", "Reconciliation",
                   "Bridge", "Sensitivity"):
            self.title(sh, sh)
            self.note(sh, f"Not produced: loan status {status}.")
        place = {"Val_DCF": "DCF", "NOI_Terminal": "DCF", "Val_Cap": "InPlaceCap", "NOI_InPlace": "InPlaceCap",
                 "Rate_CapInPlace": "InPlaceCap", "Idx_A": "Indexing", "Val_Index": "Indexing",
                 "Val_Reconciled": "Reconciliation"}
        for nm, sh in place.items():
            rr = self.next_row(sh)
            self.label(sh, rr, 0, nm)
            self.static(sh, rr, 2, None)
            self.book.name(nm, sh, rr, 2)
        self._bridge_placeholder("Bridge")
        for nm in ("CF_NOI", "CF_CashFlow"):
            rr = self.next_row("CashFlow")
            self.label("CashFlow", rr, 0, nm)
            self.book.name(nm, "CashFlow", rr, 3, rr, 3 + self.K - 1)

    # ================================================================ Checks

    def checks_tab(self) -> None:
        sh = "Checks"
        self.title(sh, "Checks", "identities, bridge, weights, workbook vs engine; flags below")
        r = self.header_row(sh, ("Check", "Workbook", "Engine (constant)", "Difference", "Tolerance", "Pass"))
        checks: list[tuple[str, Expr, Any, float]] = []  # label, workbook expr, engine const (... = identity), tol
        if self._bench_on and self.book.has("bm.ratio"):  # one workbook-against-engine line for the benchmark (plan 5.3)
            checks.append(("Benchmark ratio DCF / median (B.8, V-EN-21)", Ref("bm.ratio"), self.r.benchmark.ratio, 1e-9))
        if self.full:
            PR = self.PR
            L = lambda k: PR(f"cf.{k}")  # noqa: E731
            oi = [PR(k) for k in self.oi_keys]
            egi_rhs = L("base_rent") - L("free_rent") + L("recoveries") - L("general_vacancy") - L("credit_loss")
            for x in oi:
                egi_rhs = egi_rhs + x
            if self.has_power:
                egi_rhs = egi_rhs + L("power_reimbursement")
            checks.append(("EGI identity (B.3)", SUMPRODUCT(ABS(L("egi") - egi_rhs)), ..., 1e-6))
            checks.append(("Potential rent = base rent + turnover vacancy",
                           SUMPRODUCT(ABS(L("potential_rent") - L("base_rent") - L("turnover_vacancy"))), ..., 1e-6))
            opex_sum = L("management_fee")
            for k in self.opex_keys:
                opex_sum = opex_sum + PR(k)
            checks.append(("Total opex = lines + fee", SUMPRODUCT(ABS(L("total_opex") - opex_sum)), ..., 1e-6))
            checks.append(("NOI = EGI - total opex", SUMPRODUCT(ABS(L("noi") - L("egi") + L("total_opex"))), ..., 1e-6))
            checks.append(("Cash flow = NOI - TI - LC - reserves - capital",
                           SUMPRODUCT(ABS(L("cash_flow") - L("noi") + L("ti") + L("lc") + L("reserves") + L("capital_items"))),
                           ..., 1e-6))
            checks.append(("DCF value = PV cash flows + PV reversion",
                           ABS(Ref("dc.value") - Ref("dc.pvcf") - Ref("dc.pvtv")), ..., 1e-6))
            # the hold extension recomputed from this workbook's NOI: the set hold's last year vs the year after it
            T, ppy = self.PR("dc.t"), 12 / Ref("in.m")
            n_set = Ref("in.hold_set") * ppy
            noi_c = self.PR("dc.noi") - Ref("in.cap_net_res") * self.PR("dc.res")
            y_last = SUMPRODUCT(T.gt(n_set - ppy) * T.le(n_set) * noi_c)
            y_fwd = SUMPRODUCT(T.gt(n_set) * T.le(n_set + ppy) * noi_c)
            trig = Ref("in.hold_on") * (1 - Ref("in.term_final")) * IF(AND(y_last.gt(0), y_fwd.lt((1 - Ref("in.hold_x")) * y_last)), 1, 0)
            checks.append(("Hold extension = forward-year NOI drop test", ABS(trig - Ref("in.hold_ext")), ..., 0.5))
            checks.append(("Weights sum to 1", ABS(Ref("rec.wsum") - 1), ..., 1e-9))
            checks.append(("Bridge check = 0", ABS(Ref("br.check")), ..., 0.0))
            if self.book.has("co.unassigned"):  # an edited lease date moved a suite to an expiry year with no cohort
                checks.append(("Every suite is in a cohort", ABS(Ref("co.unassigned")), ..., 0.5))
            # an analyst opex override changes the pool after the ratio was fitted: the Recoveries row still shows it
            opex_ov = any(o.field.startswith("opex.") for o in self.inp.overrides)
            if self.inp.recovery.source is RecoverySource.TOTAL_EXPENSE_RATIO and "rc.ter_basis" in self.book.anchors and not opex_ov:
                checks.append(("Total-expense ratio: fitted pool = RecOpex_base", ABS(Ref("rc.ter_basis")), ..., 1e-6))
            r_ = self.r
            heads = (
                ("Val_DCF", "dc.value", r_.dcf.value if r_.dcf else None, 1.0),
                ("Val_Cap", "ip.value", r_.in_place.value if r_.in_place else None, 1.0),
                ("Val_Index", "ix.value", r_.indexing.value if r_.indexing else None, 1.0),
                ("Val_Reconciled", "rec.v", r_.reconciliation.value if r_.reconciliation else None, 1.0),
                ("Reported value (rounded)", "rec.rounded", r_.reconciliation.value_rounded if r_.reconciliation else None, 0.5),
                ("NOI_InPlace", "ip.noi", r_.in_place.noi_in_place if r_.in_place else None, 1.0),
                ("NOI_Terminal", "dc.noi_term", r_.dcf.noi_terminal if r_.dcf else None, 1.0),
                ("Rate_CapInPlace", "ip.cap", r_.in_place.cap_rate if r_.in_place else None, 1e-6),
                ("Idx_A", "ix.A", r_.indexing.A if r_.indexing else None, 1e-6),
            )
            for lbl, key, eng, tol in heads:
                checks.append((f"Workbook vs engine: {lbl}", Ref(key), eng, tol))
        if self._loan_on:
            checks.extend(loan_tabs.checks(self))
        first = None
        for i, (lbl, expr, eng, tol) in enumerate(checks):
            rr = self.next_row(sh)
            first = rr if first is None else first
            k = f"ck.{i}"
            self.label(sh, rr, 0, lbl)
            self.book.anchor(k, sh, rr, 1)
            W, C_, Dd, T = Ref(k), Ref(k, dc=1), Ref(k, dc=2), Ref(k, dc=3)
            if eng is ...:
                self.f(sh, rr, 1, expr, "num6")
                self.f(sh, rr, 3, W, "num6")
                self.inp_cell(sh, rr, 4, tol, "num6")
                self.f(sh, rr, 5, ABS(Dd).le(T), "bool")
            elif eng is None:
                self.f(sh, rr, 1, IF(expr.eq(""), "", expr), "num6")
                self.label(sh, rr, 2, "n/a")
                self.inp_cell(sh, rr, 4, tol, "num6")
                self.f(sh, rr, 5, W.eq(""), "bool")
            else:
                self.f(sh, rr, 1, expr, "num6")
                self.static(sh, rr, 2, eng, "num6")
                self.f(sh, rr, 3, IF(W.eq(""), C_, W - C_), "num6")
                self.inp_cell(sh, rr, 4, tol, "num6")
                self.f(sh, rr, 5, AND(W.ne(""), ABS(Dd).le(T)), "bool")
        self.next_row(sh)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Checks_AllPass", kind="header")
        if checks:
            n = len(checks)
            self.f(sh, rr, 5, AND(Rng(Ref("ck.0", dc=4), Ref("ck.0", dc=4, dr=n - 1))), "bool", key="ck.all")
            self.book.sheets[sh].check_pass_ranges.append((first, 5, first + n - 1, 5))
        else:
            self.f(sh, rr, 5, lit(True), "bool", key="ck.all")
        self.book.sheets[sh].check_pass_ranges.append((rr, 5, rr, 5))
        self.book.name("Checks_AllPass", sh, rr, 5)
        # flags
        self.section(sh, "Validation flags")
        r = self.next_row(sh)
        hdr = ("Rule", "Severity", "Message", "Field", "Observed", "Threshold", "Approach", "Source file", "Locator")
        self.header_row(sh, hdr, r)
        flags = self.r.flags
        fr0 = self._rows[sh]
        for i, fl in enumerate(flags):
            rr = self.next_row(sh)
            self.static(sh, rr, 0, fl.rule_code)
            self.static(sh, rr, 1, fl.severity.value, key="ck.sev" if i == 0 else None)
            self.static(sh, rr, 2, fl.message)
            self.static(sh, rr, 3, fl.field)
            self.static(sh, rr, 4, fl.observed, "num4")
            self.static(sh, rr, 5, fl.threshold, "num4")
            self.static(sh, rr, 6, fl.approach.value if fl.approach else None)
            self.static(sh, rr, 7, fl.source_file)
            self.static(sh, rr, 8, fl.locator)
        if not flags:
            self.static(sh, fr0, 1, None, key="ck.sev")
            self._rows[sh] = fr0 + 1
        self.n_flags = max(1, len(flags))

    # ================================================================ Provenance

    def provenance_tab(self) -> None:
        sh = "Provenance"
        self.title(sh, "Provenance of values used (C.11)")
        r = self.next_row(sh)
        hdr = ("Field", "Value", "Unit", "Source type", "File", "Locator", "SHA-256", "Extracted by", "AI extracted",
               "Mapping id", "Mapping version", "AI run", "Reviewed by", "Reviewed at", "Resolution level", "Raw text", "Note")
        self.header_row(sh, hdr, r)
        for path, value, unit, prov in _walk_provenance(self.inp, "inputs"):
            rr = self.next_row(sh)
            self.static(sh, rr, 0, path)
            if isinstance(value, (int, float, str, date)) and not isinstance(value, bool):
                self.static(sh, rr, 1, value, "date" if isinstance(value, date) else "num4")
            elif value is not None:
                self.static(sh, rr, 1, str(value))
            vals = (unit, prov.source_type.value, prov.source_file, prov.locator, prov.file_sha256,
                    prov.extracted_by.value, "yes" if prov.ai_extracted else "no", prov.mapping_id,
                    prov.mapping_version, prov.ai_run_id, prov.reviewed_by,
                    prov.reviewed_at.isoformat() if prov.reviewed_at else None, prov.resolution_level,
                    prov.raw_text, prov.note)
            for c, v in enumerate(vals, start=2):
                self.static(sh, rr, c, v)

    # ================================================================ Summary

    def summary_tab(self) -> None:
        sh = "Summary"
        inp, meta = self.inp, self.r.meta
        self.title(sh, f"AVM valuation - {inp.loan_id}", "all values below are formulas referencing other tabs")

        def row(label: str, expr: Any, fmt: str = "money", eng: Any = ...) -> None:
            rr = self.next_row(sh)
            self.label(sh, rr, 0, label)
            self.f(sh, rr, 1, expr, fmt, engine=eng)

        self.section(sh, "Property")
        row("Property", Ref("in.name"), None)
        row("Property type", Ref("in.ptype"), None)
        row("As-of date", Ref("in.as_of"), "date")
        # a hotel's square feet may be unknown: blank, never 0 (code review 2026-11-28)
        row("NRA (SF)", Ref("in.nra") if inp.property.nra_sf else "", "int")
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Loan status")
        self.static(sh, rr, 1, meta.status.value)
        rr = self.next_row(sh)
        self.label(sh, rr, 0, "Engine version / input hash")
        self.static(sh, rr, 1, meta.engine_version)
        self.static(sh, rr, 2, meta.input_hash)
        self.section(sh, "Approaches")
        rr = self.header_row(sh, ("Approach", "Value", "Weight"))
        recw = {a.approach: a.weight for a in self.r.reconciliation.approaches} if self.r.reconciliation else {}
        for i, (ap, nm) in enumerate(((Approach.DCF, "Val_DCF"), (Approach.CAP, "Val_Cap"), (Approach.INDEX, "Val_Index"))):
            rr = self.next_row(sh)
            self.label(sh, rr, 0, ap.value)
            s, r0, c0, _, _ = self.book.names[nm]
            self.book.anchor(f"sm.{nm}", s, r0, c0)
            self.f(sh, rr, 1, IF(Ref(f"sm.{nm}").eq(""), "", Ref(f"sm.{nm}")), "money")
            if self.full:
                self.f(sh, rr, 2, Ref("rec", dc=5, dr=i), "pct", engine=recw.get(ap, ...))
        self.section(sh, "Reconciled value")
        for lbl, nm in (("Reconciled value (unrounded)", "Val_Reconciled"),):
            s, r0, c0, _, _ = self.book.names[nm]
            key = f"sm.{nm}"
            self.book.anchor(key, s, r0, c0)
            row(lbl, IF(Ref(key).eq(""), "", Ref(key)))
        if self.full:
            row("Reported value (rounded)", Ref("rec.rounded"))
        self.section(sh, "Origination and loan")
        V = Ref("sm.Val_Reconciled")
        if self.book.has("in.o_value"):
            row("Origination value", Ref("in.o_value"))
            row("Origination date", Ref("in.o_date"), "date")
            row("Change since origination", IF(V.eq(""), "", V / Ref("in.o_value") - 1), "pct")
        row("Current balance", IF(Ref("in.balance").eq(""), "", Ref("in.balance")))
        if self._bench_on and self.book.has("bm.value"):
            self.section(sh, "Market value benchmark (cross-check; not in the reconciled value)")
            row("Benchmark value (NCREIF median)", Ref("bm.value"))
            if self.book.has("bm.ratio"):
                row("DCF / benchmark median", Ref("bm.ratio"), "num4")
                row("DCF percentile in the NCREIF cell", Ref("bm.pctl"), "pct")
                row("V-EN-21 result", Ref("bm.v21"))
        row("LTV = balance / reconciled value", IF(OR_(Ref("in.balance").eq(""), V.eq("")), "", Ref("in.balance") / V), "pct")
        self.section(sh, "Key ratios")
        if inp.property.nra_sf:  # a hotel's square feet may be unknown: no value per SF then (never per key count)
            row("Value per SF", IF(V.eq(""), "", V / Ref("in.nra")), "money2")
        else:
            row("Value per SF", "", "money2")
        if self.full:
            row("In-place occupancy", Ref("ip.occ"), "pct")
            row("NOI in place", Ref("ip.noi"))
            row("Cap rate in place", Ref("ip.cap"), "rate")
            row("Discount rate", Ref("dc.r"), "rate")
            row("Exit cap rate", Ref("dc.xc"), "rate")
            row("Implied going-in cap", Ref("dc.igc"), "rate")
            row("Terminal share", Ref("dc.ts"), "pct")
        cx = self.mla_cross
        if cx is not None and cx.get("value_reconciled") is not None:
            # the other appraisal MLA mode, run as a cross-check (batch, not a formula: a value from a second engine run)
            self.section(sh, "Appraisal MLA cross-check (static: second engine run)")
            other, main = cx.get("mode", ""), cx.get("main_mode", "")
            rr = self.next_row(sh)
            self.label(sh, rr, 0, f"Reconciled value by the other MLA mode ({other})")
            self.static(sh, rr, 1, cx["value_reconciled"], "money")
            rr = self.next_row(sh)
            self.label(sh, rr, 0, f"Difference vs this run's MLA mode ({main}): other less this, over this")
            self.static(sh, rr, 1, cx.get("diff_pct"), "pct")
        self.section(sh, "Flags and checks")
        sev = self.col_range("ck.sev", self.n_flags)
        for s in SEVERITY_ORDER:
            row(f"Flags: {s}", SUMPRODUCT(sev.eq(s) * 1), "int")
        row("All checks pass", Ref("ck.all"), "bool")
        if meta.review_status is not None:  # serious-flag review gate (batch runs; avm.validation.review_gate)
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Review status (serious-flag gate)")
            self.static(sh, rr, 1, review_status_label(meta.review_status, self.r.flags))
            if meta.review_signoff is not None:
                so = meta.review_signoff
                self.static(sh, rr, 2, f"signed off by {so.approved_by} on {so.approved_at.isoformat()}")
            rr = self.next_row(sh)
            self.label(sh, rr, 0, "Serious flags (pending human sign-off)")
            self.static(sh, rr, 1, "; ".join(f"({f.criterion}) {f.rule_code or f.field}" for f in meta.serious_flags)
                        or "none")
        pt = inp.property.property_type
        if pt in (PropertyType.SENIORS, PropertyType.DATA_CENTER, PropertyType.HOTEL):
            self.next_row(sh)
            self.note(sh, "Going concern: this value includes business value (operations) as well as real estate (H.1).")

    def _widths(self) -> None:
        for name, s in self.book.sheets.items():
            s.col_widths[0] = 44 if name not in ("Rollover", "RentRoll") else 16
            s.col_widths[1] = 16
            s.col_widths[2] = 16
        self.book.sheets["Inputs"].col_widths.update({1: 18, 3: 14, 4: 40, 5: 22})
        self.book.sheets["Checks"].col_widths[2] = 18
        self.book.sheets["Provenance"].col_widths.update({0: 60, 4: 40})
        self.book.sheets["README"].col_widths[0] = 150


def OR_(*a: Any) -> Expr:
    from avm.reporting.formula import OR

    return OR(*a)


def _walk_provenance(obj: Any, path: str):
    """Yield ``(path, value, unit, prov)`` for every provenance-bearing value of the input, in field order."""
    if isinstance(obj, Sourced):
        yield path, obj.value, obj.unit, obj.prov
        return
    if isinstance(obj, BaseModel):
        prov = getattr(obj, "prov", None)
        if isinstance(prov, Provenance):
            value = None
            for f in ("statement_amount", "amount", "annual_rent", "efficiency"):
                if hasattr(obj, f):
                    value = getattr(obj, f)
                    break
            yield path, value, None, prov
        for name in type(obj).model_fields:
            if name in ("prov", "fallbacks", "input_flags"):
                continue
            yield from _walk_provenance(getattr(obj, name), f"{path}.{name}")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_provenance(v, f"{path}.{k}")
    elif isinstance(obj, (tuple, list)):
        for i, v in enumerate(obj):
            yield from _walk_provenance(v, f"{path}[{i}]")


def annotate(book: Book) -> None:
    """Attach the explanatory comment (``avm.reporting.notes``) to every label / header cell that names a field
    (2026-11-21, user: "add comments to the different headers for calculations explaining what the field is and
    what the calculation does and what it feeds")."""
    from avm.reporting.notes import note_for

    for sheet in book.sheets.values():
        for cell in sheet.cells.values():
            if cell.kind in ("label", "header") and isinstance(cell.value, str) and cell.comment is None:
                cell.comment = note_for(sheet.name, cell.value)


def build(result: EngineResult, mla_crosscheck: dict[str, Any] | None = None) -> Book:
    """Workbook model for one result (F).  ``mla_crosscheck``: the other MLA mode's value (batch), shown on Summary."""
    return Layout(result, mla_crosscheck).build()


__all__ = ["BEYOND_MONTHS", "Layout", "NAMED_RANGES", "TABS", "UNIT_KERNEL_TYPES", "build"]
