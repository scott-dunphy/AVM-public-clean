"""NCREIF indexing of the origination value (B.10), plus the index range (B.11)
and the ``index_alt`` alternatives (B.13).

Index value: ``V_idx = V_0 * A`` on market value changes only (default basis
NCREIF MVI).  There is no NOI-growth factor and no property NOI adjustment.

Day-count convention (confirmed; the one proposed in the ``IndexResult``
docstring and used by every golden hand calculation): the appraisal value is
as of the *end* of ``d0`` and the valuation as of the *end* of ``as_of``::

    w0 = (last day of q0 - d0).days / days in q0
    w1 = ((as_of - first day of q1).days + 1) / days in q1
    same quarter: exponent (as_of - d0).days / days in q0   (= w0 + w1 - 1)

So ``d0`` on the last day of its quarter gives ``w0 = 0`` and ``as_of`` on the
last day of its quarter gives ``w1 = 1``.

Latest quarter: when ``q1`` is later than ``series.last_published`` the product
stops at ``q_last`` with ``w1 = 1`` (no extrapolation); ``lag_quarters`` is the
number of quarters from ``q_last`` to ``q1``.  If ``q0`` itself is unpublished
the factors are 1.

Pure: stdlib + ``avm.contracts`` only.
"""

from __future__ import annotations

from datetime import date

from avm.contracts import (
    Approach,
    ApproachValue,
    IndexAltRow,
    IndexBasis,
    IndexConfig,
    IndexResult,
    IndexSeries,
    Origination,
)
from avm.contracts.periods import YEAR_DAYS, quarter_bounds, quarter_of, quarters_between


def _days_in(yyyyq: int) -> int:
    first, last = quarter_bounds(yyyyq)
    return (last - first).days + 1


def quarter_weights(d0: date, as_of: date, last_published: int) -> tuple[tuple[int, ...], tuple[float, ...], float, float, int]:
    """Quarters used and the exponent applied to each one.

    Returns ``(quarters, exponents, w0, w1, lag_quarters)``.  ``quarters`` runs
    ``q0..min(q1, last_published)``; empty when ``q0`` is unpublished.
    """
    if as_of < d0:
        raise ValueError(f"as_of {as_of} is before the origination date {d0}")
    q0, q1 = quarter_of(d0), quarter_of(as_of)
    q0_first, q0_last = quarter_bounds(q0)
    q1_first, _ = quarter_bounds(q1)
    w0 = (q0_last - d0).days / _days_in(q0)
    w1 = ((as_of - q1_first).days + 1) / _days_in(q1)
    q_end = min(q1, last_published)
    lag = len(quarters_between(q_end, q1)) - 1 if q_end < q1 else 0
    if q_end < q0:
        return (), (), w0, 1.0, len(quarters_between(last_published, q1)) - 1
    if q_end < q1:
        w1 = 1.0  # stopped at the last published quarter: full quarter
    quarters = quarters_between(q0, q_end)
    if len(quarters) == 1:
        if q_end == q1:  # same quarter
            exps: tuple[float, ...] = ((as_of - d0).days / _days_in(q0),)
        else:  # q0 is the last published quarter: rest of q0 only
            exps = (w0,)
    else:
        exps = (w0,) + (1.0,) * (len(quarters) - 2) + (w1,)
    return quarters, exps, w0, w1, lag


def basis_used(series: IndexSeries, requested: IndexBasis) -> IndexBasis:
    """The appreciation series actually used: ``mvi`` falls back to ``capital_return`` when the series has no MVI.

    The fallback is never silent: ``IndexResult.basis`` records the basis used, and the Indexing tab prints
    the configured basis next to it when they differ.
    """
    if requested is IndexBasis.MVI and series.mvi is None:
        return IndexBasis.CAPITAL_RETURN
    return requested


def _slice(series: IndexSeries, quarters: tuple[int, ...]) -> dict[str, tuple[float, ...]]:
    if not quarters:
        return {k: () for k in ("capital_return", "price_change", "mvi", "income_return", "cap_rate")}
    try:
        i0 = series.quarters.index(quarters[0])
    except ValueError:
        raise ValueError(f"NCREIF series {series.cut.description} does not cover origination quarter {quarters[0]}") from None
    i1 = i0 + len(quarters)
    if tuple(series.quarters[i0:i1]) != quarters:
        raise ValueError(f"NCREIF series {series.cut.description} is not contiguous over {quarters[0]}..{quarters[-1]}")
    out = {k: tuple(getattr(series, k)[i0:i1]) for k in ("capital_return", "price_change", "income_return", "cap_rate")}
    if series.mvi is not None:
        out["mvi"] = tuple(series.mvi[i0:i1])
    return out


def _product(rates: tuple[float, ...], exps: tuple[float, ...], name: str) -> float:
    out = 1.0
    for r, e in zip(rates, exps, strict=True):
        base = 1.0 + r
        if base <= 0.0:
            raise ValueError(f"{name}: 1 + rate <= 0 ({r})")
        out *= base**e
    return out


def other_bases(series: IndexSeries, used: IndexBasis) -> tuple[IndexBasis, ...]:
    """Sensitivity bases for ``index_alt``: every basis except the one used; ``mvi`` only when the series has it."""
    return tuple(b for b in IndexBasis if b is not used and (b is not IndexBasis.MVI or series.mvi is not None))


def index_value(
    orig: Origination,
    series: IndexSeries,
    as_of: date,
    cfg: IndexConfig,
) -> IndexResult:
    """``V_idx = V_0 * A`` (B.10): market value change only."""
    d0 = orig.date
    v0 = orig.value.value
    quarters, exps, w0, w1, lag = quarter_weights(d0, as_of, series.last_published)
    cols = _slice(series, quarters)
    basis = basis_used(series, cfg.basis)
    a_q = cols[basis.value]
    A = _product(a_q, exps, "appreciation")
    I = _product(cols["income_return"], exps, "income_return") - 1.0  # noqa: E741

    return IndexResult(
        v0=v0,
        d0=d0,
        cut=series.cut,
        basis=basis,
        quarters=quarters,
        a_q=a_q,
        income_q=cols["income_return"],
        w0=w0,
        w1=w1,
        A=A,
        I=I,
        lag_quarters=lag,
        value_market=v0 * A,
        value=v0 * A,
    )


def dcap_ncreif(series: IndexSeries, d0: date, as_of: date) -> float:
    """``ncreif_cap(q1) - ncreif_cap(q0)`` for bridge step 5 (B.12); ``q1`` capped at the last published quarter."""
    quarters, *_ = quarter_weights(d0, as_of, series.last_published)
    if not quarters:
        return 0.0
    caps = _slice(series, quarters)["cap_rate"]
    return caps[-1] - caps[0]


def index_approach_value(res: IndexResult) -> ApproachValue:
    """Index approach for ``reconcile`` (B.11): the indexed value (no range since 2026-11-21)."""
    return ApproachValue(approach=Approach.INDEX, value=res.value)


def index_alternatives(
    orig: Origination,
    series: IndexSeries,
    as_of: date,
    cfg: IndexConfig,
    n_fallbacks: int = 2,
) -> tuple[IndexAltRow, ...]:
    """B.13 ``index_alt``: the other available bases, then the next ``n_fallbacks`` cuts."""
    base = index_value(orig, series, as_of, cfg)
    rows = [
        IndexAltRow(
            label=f"{b.value} basis",
            value=index_value(orig, series, as_of, cfg.model_copy(update={"basis": b})).value,
            cut=series.cut.description,
        )
        for b in other_bases(series, base.basis)
    ]
    for fb in series.fallbacks[:n_fallbacks]:
        try:
            v: float | None = index_value(orig, fb, as_of, cfg).value
        except ValueError:
            v = None
        rows.append(IndexAltRow(label=f"fallback cut: {fb.cut.description}", value=v, cut=fb.cut.description))
    return tuple(rows)


__all__ = [
    "YEAR_DAYS",
    "basis_used",
    "dcap_ncreif",
    "index_alternatives",
    "index_approach_value",
    "index_value",
    "other_bases",
    "quarter_weights",
]
