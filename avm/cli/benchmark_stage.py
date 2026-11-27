"""The value benchmark stage of a batch (docs/VALUE_BENCHMARK_PLAN.md 4.1, 4.3).

Called by ``cli.batch.process_loan`` after the loan schedule, in its own ``try``: a failure here never changes the
valuation.  Nothing here reads the network or MetIQ; the NCREIF value vintage is read from the store once per batch
(``resolve_vintage``), and a loan's benchmark is pure arithmetic on the engine result.  Nothing is added to
``EngineInput``, so no hash moves.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

from avm.contracts import Config, EngineResult, PropertyType, ValidationFlag
from avm.contracts.benchmark import ValueBenchmark
from avm.contracts.periods import quarter_of
from avm.reference import value_benchmark as vb
from avm.validation.runner import run_benchmark

if TYPE_CHECKING:
    from avm.reference.geo import Geo

BASIS_BY_TYPE: dict[PropertyType, str] = {
    PropertyType.OFFICE: vb.BASIS_SF,
    PropertyType.INDUSTRIAL: vb.BASIS_SF,
    PropertyType.RETAIL: vb.BASIS_SF,
    PropertyType.MALL: vb.BASIS_SF,
    PropertyType.SELF_STORAGE: vb.BASIS_SF,
    PropertyType.MULTIFAMILY: vb.BASIS_UNIT,
    PropertyType.SENIORS: vb.BASIS_UNIT,
}
"""Plan Q3 and 3.1: per SF for commercial and self storage, per unit for multifamily and seniors. Data center and
other have no benchmark (plan Q7)."""


@dataclass(frozen=True)
class BenchmarkStage:
    benchmark: ValueBenchmark | None
    flags: tuple[ValidationFlag, ...] = ()


def resolve_vintage(data_root: str | Path, *, enabled: bool = True) -> tuple[vb.Vintage | None, str | None]:
    """The newest NCREIF value vintage on file, read once per batch.  ``(None, None)`` when none is on file, or when the
    benchmark is switched off (``enabled`` false: nothing is read at all); ``(None, note)`` when a file cannot be used.
    A tampered file is refused on load and any other read or parse failure is caught here: the batch (or a web
    valuation) goes on with no benchmark and V-EN-22 says why.  The note names only the kind of failure, never a path."""
    if not enabled:
        return None, None
    d = vb.vintage_dir(data_root)
    try:
        v = vb.load(d)
    except vb.BenchmarkStoreError as e:
        return None, f"value benchmark not used: {e}"
    except (OSError, ValueError, csv.Error) as e:  # UnicodeDecodeError is a ValueError
        return None, f"value benchmark not used: unreadable ({type(e).__name__})"
    return v, None  # v is None when nothing is on file: no note, no benchmark, no flag


def vintage_facts(v: vb.Vintage | None) -> dict[str, str]:
    """``RunManifest.value_benchmark`` (informational): vintage, sha256 and quarter, or nothing when none is used."""
    if v is None:
        return {}
    return {"vintage": v.meta.vintage, "sha256": v.meta.sha256, "quarter": str(v.meta.last_quarter)}


def geo_keys(geo: "Geo | None", cbsa: str | None) -> vb.GeoKeys:
    """The property's NCREIF CBSA (2020 crosswalk, then 2010; ``value_benchmark.ncreif_cbsa``).  The CBSA is the only
    geography used (user decision 2026-11-25): no division, region or state fallback.  Not on the crosswalk: no CBSA,
    so the chain has no steps."""
    return vb.GeoKeys(cbsa=vb.ncreif_cbsa(geo, cbsa))


def run(result: EngineResult, *, vintage: vb.Vintage | None, vintage_note: str | None, cfg: Config,
        cbsa: str | None, geo: "Geo | None", ncreif_type: str | None, ncreif_subtype: str | None, as_of: date,
        balance: float | None, loan_id: str) -> BenchmarkStage:
    """The loan's benchmark and its V-EN-21 / V-EN-22 flags.  ``benchmark`` is None only when the setting is off."""
    s = cfg.value_benchmark
    if not s.enabled or (vintage is None and vintage_note is None):
        # off, or no NCREIF value vintage on file at all: the batch carries no benchmark and no flag (its outputs are
        # the same as before the benchmark existed)
        return BenchmarkStage(None)
    prop = result.inputs.property
    ptype = PropertyType(prop.property_type)
    ip = result.in_place
    occupancy = ip.occupancy if ip is not None else None
    year_built = prop.year_built
    year_src = "property.yaml year_built" if year_built is not None else None
    dcf = result.dcf.value if result.dcf is not None else None
    rec = result.reconciliation.value if result.reconciliation is not None else None
    bm = _benchmark(result, vintage, vintage_note, cfg, cbsa, geo, ptype, ncreif_type, ncreif_subtype, as_of, balance,
                    year_built, year_src, dcf, rec, occupancy)
    flags = tuple(run_benchmark(bm, cfg, loan_id))
    return BenchmarkStage(bm, flags)


def _benchmark(result, vintage, vintage_note, cfg, cbsa, geo, ptype, ncreif_type, ncreif_subtype, as_of, balance,
               year_built, year_src, dcf, rec, occupancy) -> ValueBenchmark:
    s = cfg.value_benchmark
    prop = result.inputs.property
    common = dict(occupancy=occupancy, year_built=year_built, year_built_source=year_src, dcf_value=dcf,
                  embed_cell=s.embed_cell)
    basis = BASIS_BY_TYPE.get(ptype)
    if basis is None or not ncreif_type:
        return ValueBenchmark(status="not_applicable", note=f"no NCREIF value benchmark for {ptype.value}", **common)
    if vintage is None:
        return ValueBenchmark(status="no_data", note=vintage_note or "no NCREIF value benchmark on file", **common)
    if basis == vb.BASIS_UNIT:
        if not prop.unit_count:
            return ValueBenchmark(status="missing_quantity", note="per-unit benchmark needs the unit count",
                                  basis=basis, **common)
        quantity, qsrc = float(prop.unit_count), "property.yaml unit_count"
    else:
        quantity, qsrc = float(prop.nra_sf), "property.yaml nra_sf"
    keys = geo_keys(geo, cbsa)
    if cbsa and keys.cbsa is None:
        return ValueBenchmark(status="no_data", note=f"no NCREIF data: CBSA {cbsa} is not on the NCREIF crosswalk",
                              cbsa_code=cbsa, **common)
    target = vb.Target(basis=basis, property_type=ncreif_type, property_subtype=ncreif_subtype or None,
                       geo=keys, year_built=year_built)
    return vb.compute(vintage, target, as_of_yyyyq=quarter_of(as_of), quantity=quantity, quantity_source=qsrc,
                      settings=s, dcf_value=dcf, reconciled_value=rec, loan_balance=balance,
                      year_built_source=year_src, max_lag_quarters=cfg.index.max_lag_quarters) \
        .model_copy(update=common)


def rating_inputs(result: EngineResult) -> dict:
    """Reserved for the risk rating (docs/VALUE_BENCHMARK_PLAN 5.6; no grade is computed here): the benchmark figures a
    rating would read, beside ``DebtResult.rating``.  Empty when the result has no benchmark."""
    bm = result.benchmark
    if bm is None or bm.status != "ok":
        return {}
    return {"percentile": bm.percentile, "ratio": bm.ratio, "position": bm.position,
            "level_rank": bm.cut.level_rank if bm.cut else None, "ltv_at_benchmark": bm.ltv_at_benchmark,
            "ltv_at_benchmark_low": bm.ltv_at_benchmark_low}


BENCHMARK_CODES = frozenset({"V-EN-21", "V-EN-22"})
"""Rule codes of this stage: their flags go to ``validation.csv`` only, never to the store's flag rows."""

_CELL_FIELDS = ("per_quantity_median", "per_quantity_low", "per_quantity_high", "per_quantity_p25", "per_quantity_p75",
                "mean", "sd", "mu", "sigma", "sigma_raw", "z_low", "z_high", "moments")


def for_output(bm: ValueBenchmark) -> ValueBenchmark:
    """The benchmark as written to the result: with ``embed_cell`` false the per-quantity cell figures are removed
    (plan 5.5, NCREIF licence); the dollar benchmark, range, ratio, percentile and cut stay."""
    if bm.embed_cell:
        return bm
    return bm.model_copy(update={f: None for f in _CELL_FIELDS})


def row_columns(bm: ValueBenchmark | None) -> dict:
    """The nine ``valuations.csv`` benchmark columns of one loan (plan 5.2); empty when there is no benchmark."""
    if bm is None or bm.status != "ok":
        return {}
    cut = bm.cut
    return {"benchmark_value": bm.value, "benchmark_low": bm.low, "benchmark_high": bm.high,
            "benchmark_ratio": bm.ratio, "benchmark_percentile": bm.percentile, "benchmark_position": bm.position,
            "benchmark_cut": cut.description if cut else None, "benchmark_level": cut.level_rank if cut else None,
            "benchmark_vintage": bm.vintage}


__all__ = ["BASIS_BY_TYPE", "BENCHMARK_CODES", "BenchmarkStage", "for_output", "geo_keys", "rating_inputs",
           "resolve_vintage", "row_columns", "run", "vintage_facts"]
