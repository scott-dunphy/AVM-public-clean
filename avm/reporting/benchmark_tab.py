"""The value benchmark block of the Reconciliation tab (docs/VALUE_BENCHMARK_PLAN.md 5.3, user 2026-11-25).

Written when the result has a benchmark: status ``ok`` in full, or ``no_data`` with a CBSA (the cells tried, no range).  A workbook without one
is byte-identical to today's.  Every step of the calculation is a live formula over the cell figures, so a reader can
follow it: basis, cell used and fallback trail, moments, lognormal parameters (floor and cap shown), the percentiles
P10 to P90 per quantity and in dollars, the DCF per quantity, the ratio, the DCF percentile (NORM.S.DIST) and the
V-EN-21 result.  Blue cells are inputs taken from the NCREIF vintage or the property; black cells are formulas.

The benchmark cell figures (value per SF or unit, spread) are NCREIF data.  They are written only when the result
carries them (``value_benchmark.embed_cell``; plan 5.5); otherwise the dollar figures are inputs and the formulas
start from them.
"""

from __future__ import annotations

from statistics import NormalDist
from typing import TYPE_CHECKING, Any

from avm.contracts.benchmark import ValueBenchmark, ValueBenchmarkSettings
from avm.reference.value_benchmark import AGE_TEXT, GEO_TEXT
from avm.reporting.formula import EXP, IF, LN, MAX, MIN, NORM_S_DIST, SQRT, Ref

if TYPE_CHECKING:
    from avm.reporting.layout import Layout

SHEET = "Reconciliation"
PREFIX = "bm"
"""Anchor prefix of every key in this block (keys are unique in the book)."""


def _basis_text(bm: ValueBenchmark) -> str:
    return "per square foot (NRA)" if bm.basis == "sf" else "per unit"


def _trail_text(t: Any) -> str:
    what = t.property_subtype or t.property_type
    geo = GEO_TEXT.get(t.geo_level, t.geo_level)
    code = f" {t.geo_code}" if t.geo_level != "national" else ""
    band = AGE_TEXT.get(t.age_band, t.age_band)
    if t.reason == "masked":
        how = "no cell published (masked)"
    else:
        how = f"{t.prop_count} properties, below the minimum"
    return f"step {t.rank}: {what}, {geo}{code}, {band}: {how}"


def build_no_data(L: "Layout", bm: ValueBenchmark) -> None:
    """The block for a CBSA with no usable cell: no range, no DCF test, the cells tried and why (user decision 2026-11-25)."""
    sh = SHEET
    L.section(sh, "Market value benchmark (cross-check; not in the reconciled value)")
    L.text(sh, L.next_row(sh), 0, f"No NCREIF value for CBSA {bm.cbsa_code}: no cell in the CBSA has enough properties "
                                  "(no geographic fallback). No benchmark range or DCF test is shown.")
    r = L.next_row(sh)
    L.label(sh, r, 0, "CBSA")
    L.text(sh, r, 1, bm.cbsa_code)
    L.section(sh, "CBSA cells tried (in order) and why each was not used")
    if not bm.trail:
        L.note(sh, "no cell of any subtype or age band is published for this CBSA")
    for t in bm.trail:
        L.note(sh, _trail_text(t))
    if bm.note:
        L.note(sh, f"result: {bm.note}")


def build(L: "Layout", bm: ValueBenchmark) -> None:
    """Append the block to the Reconciliation tab (called at the end of ``Layout.reconciliation_tab``)."""
    if bm.status != "ok":
        build_no_data(L, bm)
        return
    settings = bm.settings or ValueBenchmarkSettings()
    sh = SHEET
    k = lambda name: f"{PREFIX}.{name}"  # noqa: E731
    embedded = bm.mu is not None
    L.section(sh, "Market value benchmark (cross-check; not in the reconciled value)")
    L.text(sh, L.next_row(sh), 0, "NCREIF market value per SF or per unit for the property's type, metro, age and quarter. "
                                  "It tests the DCF value; it does not change it, the status or the review gate.")

    # ---- property basis
    L.section(sh, "Property basis")
    r = L.next_row(sh)
    L.label(sh, r, 0, "Basis")
    L.text(sh, r, 1, _basis_text(bm))
    r = L.next_row(sh)
    L.label(sh, r, 0, "Quantity (NRA in SF, or unit count)")
    L.inp_cell(sh, r, 1, bm.quantity, "num", key=k("q"))
    L.text(sh, r, 2, bm.quantity_source)
    r = L.next_row(sh)
    L.label(sh, r, 0, "Year built")
    if bm.year_built is not None:
        L.inp_cell(sh, r, 1, bm.year_built, "int")
        L.text(sh, r, 2, bm.year_built_source)
    else:
        L.text(sh, r, 1, "not given: all ages used")

    # ---- cell used
    L.section(sh, "NCREIF cell used")
    cut = bm.cut
    rows = [
        ("Cut", cut.description if cut else "n/a"),
        ("Property type", cut.property_type if cut else "n/a"),
        ("Property subtype", (cut.property_subtype or "none (type cell)") if cut else "n/a"),
        ("Geography level", f"{GEO_TEXT.get(cut.geo_level, cut.geo_level)} {cut.geo_code}" if cut else "n/a"),
        ("Year-built band", AGE_TEXT.get(cut.age_band, cut.age_band) if cut else "n/a"),
        ("Vintage", bm.vintage or "n/a"),
        ("Vintage sha256", bm.vintage_sha256 or "n/a"),
    ]
    for label, text in rows:
        r = L.next_row(sh)
        L.label(sh, r, 0, label)
        L.text(sh, r, 1, text)
    r = L.next_row(sh)
    L.label(sh, r, 0, "Quarter used (yyyyq)")
    L.inp_cell(sh, r, 1, bm.quarter, "int")
    r = L.next_row(sh)
    L.label(sh, r, 0, "As-of quarter (yyyyq) and lag (quarters)")
    L.inp_cell(sh, r, 1, bm.as_of_quarter, "int")
    L.inp_cell(sh, r, 2, bm.lag_quarters or 0, "int")
    r = L.next_row(sh)
    L.label(sh, r, 0, "Properties in the cell")
    L.inp_cell(sh, r, 1, bm.prop_count, "int", key=k("n"))
    r = L.next_row(sh)
    L.label(sh, r, 0, "Cell level rank (0 = first choice)")
    L.inp_cell(sh, r, 1, cut.level_rank if cut else None, "int")
    L.section(sh, "Fallback trail (levels passed over and why)")
    if not bm.trail:
        L.note(sh, "none: the first choice of the chain has a cell with enough properties")
    for t in bm.trail:
        L.note(sh, _trail_text(t))
    if bm.note:
        L.note(sh, f"note: {bm.note}")

    # ---- moments and lognormal parameters
    L.section(sh, "Lognormal range (per SF or per unit)")
    r = L.next_row(sh)
    L.label(sh, r, 0, "Moments used")
    # None: the cell figures were left out (embed_cell off), so the method is not shown rather than guessed
    L.text(sh, r, 1, "not shown (cell figures left out)" if bm.moments is None
           else "log (ln mean, ln sd of value per quantity)" if bm.moments == "log"
           else "plain (mean and sd of value per quantity)")
    if embedded:
        r = L.next_row(sh)
        L.label(sh, r, 0, "Mean value per quantity (cell)")
        L.inp_cell(sh, r, 1, bm.mean, "money2", key=k("mean"))
        r = L.next_row(sh)
        L.label(sh, r, 0, "Standard deviation per quantity (cell)")
        L.inp_cell(sh, r, 1, bm.sd, "money2", key=k("sd"))
        if bm.moments == "log":
            r = L.next_row(sh)
            L.label(sh, r, 0, "Mean of ln(value per quantity) (cell)")
            L.inp_cell(sh, r, 1, bm.mu, "num6", key=k("mu"))
            r = L.next_row(sh)
            L.label(sh, r, 0, "Standard deviation of ln(value per quantity) (cell)")
            L.inp_cell(sh, r, 1, bm.sigma_raw, "num6", key=k("sraw"))
        else:
            r = L.next_row(sh)
            L.label(sh, r, 0, "Raw sigma = SQRT(LN(1 + (sd / mean)^2))")
            L.f(sh, r, 1, SQRT(LN(1 + (Ref(k("sd")) / Ref(k("mean"))) * (Ref(k("sd")) / Ref(k("mean"))))), "num6",
                key=k("sraw"), engine=bm.sigma_raw)
            r = L.next_row(sh)
            L.label(sh, r, 0, "mu = LN(mean) - raw sigma^2 / 2")
            L.f(sh, r, 1, LN(Ref(k("mean"))) - Ref(k("sraw")) * Ref(k("sraw")) / 2, "num6", key=k("mu"), engine=bm.mu)
        r = L.next_row(sh)
        L.label(sh, r, 0, "Sigma floor (config)")
        L.inp_cell(sh, r, 1, settings.sigma_floor, "num6", key=k("floor"))
        r = L.next_row(sh)
        L.label(sh, r, 0, "Sigma cap (config)")
        L.inp_cell(sh, r, 1, settings.sigma_cap, "num6", key=k("cap"))
        r = L.next_row(sh)
        L.label(sh, r, 0, "sigma used = MIN(MAX(raw sigma, floor), cap)")
        L.f(sh, r, 1, MIN(MAX(Ref(k("sraw")), Ref(k("floor"))), Ref(k("cap"))), "num6", key=k("sig"), engine=bm.sigma)
        for name, p in (("z10", settings.low_percentile), ("z25", 0.25), ("z75", 0.75), ("z90", settings.high_percentile)):
            r = L.next_row(sh)
            L.label(sh, r, 0, f"z of the {int(round(p * 100))}th percentile = NORM.S.INV({p:g})")
            L.inp_cell(sh, r, 1, NormalDist().inv_cdf(p), "num6", key=k(name))
        mu, sig = Ref(k("mu")), Ref(k("sig"))
        L.section(sh, "Percentiles per quantity = EXP(mu + z x sigma)")
        pq = {}
        for name, label, z, eng in (
            ("p10", "P10 per quantity", "z10", bm.per_quantity_low),
            ("p25", "P25 per quantity", "z25", bm.per_quantity_p25),
            ("p50", "P50 (median) per quantity = EXP(mu)", None, bm.per_quantity_median),
            ("p75", "P75 per quantity", "z75", bm.per_quantity_p75),
            ("p90", "P90 per quantity", "z90", bm.per_quantity_high),
        ):
            r = L.next_row(sh)
            L.label(sh, r, 0, label)
            expr = EXP(mu) if z is None else EXP(mu + Ref(k(z)) * sig)
            L.f(sh, r, 1, expr, "money2", key=k(name), engine=eng)
            pq[name] = Ref(k(name))
        L.section(sh, "Benchmark value in dollars = per-quantity figure x quantity")
        for name, label, eng in (
            ("low", "Low (P10) in dollars", bm.low), ("p25d", "P25 in dollars", bm.p25),
            ("value", "Benchmark value (median) in dollars", bm.value), ("p75d", "P75 in dollars", bm.p75),
            ("high", "High (P90) in dollars", bm.high),
        ):
            src = {"low": "p10", "p25d": "p25", "value": "p50", "p75d": "p75", "high": "p90"}[name]
            r = L.next_row(sh)
            L.label(sh, r, 0, label)
            L.f(sh, r, 1, pq[src] * Ref(k("q")), "money", key=k(name), engine=eng)
    else:
        L.note(sh, "cell figures not embedded (value_benchmark.embed_cell false, NCREIF licence): dollar range below is input")
        for name, label, eng in (("low", "Low (P10) in dollars", bm.low), ("value", "Benchmark value (median) in dollars", bm.value),
                                 ("high", "High (P90) in dollars", bm.high)):
            r = L.next_row(sh)
            L.label(sh, r, 0, label)
            L.inp_cell(sh, r, 1, eng, "money", key=k(name))
    # ---- DCF test
    L.section(sh, "DCF value against the benchmark (V-EN-21)")
    dcf_on = bm.dcf_value is not None and L.book.has("dc.value")
    if dcf_on:
        r = L.next_row(sh)
        L.label(sh, r, 0, "DCF value (Val_DCF)")
        L.f(sh, r, 1, Ref("dc.value"), "money", key=k("dcf"), engine=bm.dcf_value)
        r = L.next_row(sh)
        L.label(sh, r, 0, "DCF per quantity = DCF / quantity")
        L.f(sh, r, 1, Ref(k("dcf")) / Ref(k("q")), "money2", key=k("dcfpq"), engine=bm.dcf_per_quantity)
        r = L.next_row(sh)
        L.label(sh, r, 0, "DCF / benchmark median (ratio)")
        L.f(sh, r, 1, Ref(k("dcf")) / Ref(k("value")), "num4", key=k("ratio"), engine=bm.ratio)
        r = L.next_row(sh)
        L.label(sh, r, 0, "DCF percentile in the cell = NORM.S.DIST((LN(DCF per quantity) - mu) / sigma); 0 when DCF per quantity is not positive")
        if embedded:
            # a zero or negative DCF has no log: 0, as LognormalRange.percentile_of (user review 2026-11-25)
            dcfpq = Ref(k("dcfpq"))
            L.f(sh, r, 1, IF(dcfpq.gt(0), NORM_S_DIST((LN(dcfpq) - Ref(k("mu"))) / Ref(k("sig"))), 0), "pct",
                key=k("pctl"), engine=bm.percentile)
        else:
            L.inp_cell(sh, r, 1, bm.percentile, "pct", key=k("pctl"))
        r = L.next_row(sh)
        L.label(sh, r, 0, "Position against P10 to P90")
        L.f(sh, r, 1, IF(Ref(k("dcf")).lt(Ref(k("low"))), "below",
                         IF(Ref(k("dcf")).gt(Ref(k("high"))), "above", "inside")), None, key=k("pos"),
            engine=bm.position)
        r = L.next_row(sh)
        L.label(sh, r, 0, "V-EN-21 result (warn when outside P10 to P90)")
        L.f(sh, r, 1, IF(Ref(k("pos")).eq("inside"), "pass", "warn"), None, key=k("v21"),
            engine="pass" if bm.position == "inside" else "warn")
    else:
        L.note(sh, "no DCF value (approach dropped): the benchmark is shown; V-EN-21 is not evaluated")
    if L.book.has("rec.v"):
        r = L.next_row(sh)
        L.label(sh, r, 0, "Reconciled value / benchmark median (information)")
        L.f(sh, r, 1, Ref("rec.v") / Ref(k("value")), "num4", key=k("recratio"), engine=bm.ratio_reconciled)
    if bm.loan_balance is not None and bm.value:
        r = L.next_row(sh)
        L.label(sh, r, 0, "Current balance (loan)")
        L.inp_cell(sh, r, 1, bm.loan_balance, "money", key=k("bal"))
        r = L.next_row(sh)
        L.label(sh, r, 0, "LTV at benchmark median = balance / benchmark value")
        L.f(sh, r, 1, Ref(k("bal")) / Ref(k("value")), "pct", key=k("ltv"), engine=bm.ltv_at_benchmark)
        r = L.next_row(sh)
        L.label(sh, r, 0, "LTV at benchmark P10 = balance / low")
        L.f(sh, r, 1, Ref(k("bal")) / Ref(k("low")), "pct", key=k("ltvlo"), engine=bm.ltv_at_benchmark_low)


__all__ = ["PREFIX", "SHEET", "build"]
