"""Workbook parity off the golden path, after a real LibreOffice recalculation.

Promoted from the reviewer scripts (``rev-workbook/case_a..d``,
``rev-engine/probe.py``, ``rev-unreviewed/grossup_stop.py``).  For every case
the engine runs on an input built through the ingest path (or the golden input
edited and revalidated), the workbook is written with sentinel cached values
and recalculated by LibreOffice, and every engine-backed cell and headline
named range must equal the engine; ``Checks_AllPass`` must be TRUE.

Cases:
* the six goldens;
* cap approach dropped (capital item > capitalized NOI) and tiny-positive;
* negative DCF (dropped, reconciliation renormalised over the rest);
* ``cap_noi_net_of_reserves=True`` for each property type (cap grid included);
* no operating statement (appraisal base period; management fee at the assumption rate);
* data center (SF basis): base occupancy != leased SF / NRA, critical kW x 1.25 and no critical kW (informational:
  same values as the golden), halls plus powered shell in one SF group (``mixed_kw_sf``, NRA 145,000 SF),
  leased SF above NRA (in-place occupancy capped at 1);
* history-calibrated recoveries: base-year stop and net efficiency with an appraisal gross-up;
* tenant-by-tenant recoveries: tenants on rent-roll terms (net with a printed share, base years in the statement,
  before it, during and after the hold, a printed expense stop, gross), on base-year and net buildings;
* recovery source chain over statement shapes (``tests/recovery/statement_shapes``): lump sum,
  no recoverable flags, recoveries missing / zero / negative / above expenses, occupancy blank / 0,
  monthly and partial-year statements, no statement; the total-expense ratio tier among them.

The recalc tests must RUN: they fail (not skip) when ``soffice`` is missing.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import openpyxl
import pytest

from avm.contracts import CapitalItem, Config, EngineInput, RecoveryStructure, add_months
from avm.contracts.enums import DrawPurpose, DrawStatus
from avm.contracts.loan import Draw, ExtensionOption, PrincipalRow, RateStep
from avm.engine.run import value_loan
from avm.reporting import recalc
from tests.integration import pipeline
from tests.recovery import statement_shapes
from tests.recovery.engine_cases import calibrate, engine_input, extract, truth
from tests.reporting.parity import recalc_problems, with_debt

GOLDENS = pipeline.GOLDENS


def _build(tmp: Path, loan: str, cfg: Config | None = None) -> EngineInput:
    return pipeline.build_input(tmp, loan, cfg)[0]


def _revalidate(inp: EngineInput, **upd) -> EngineInput:
    d = inp.model_dump()
    d.pop("input_hash", None)
    d.update(upd)
    return EngineInput.model_validate(d)


def _capital(inp: EngineInput, frac: float) -> EngineInput:
    """A month-23 capital item sized so V_cap = (frac - 1) x capitalized value (case_a)."""
    base = value_loan(inp, sensitivities=False)
    amt = frac * (base.in_place.value + base.in_place.cap_deduct)
    items = list(inp.model_dump()["capital_items"]) + [
        dict(date=add_months(inp.analysis_start, 23), amount=amt - base.in_place.cap_deduct, description="big roof")]
    return _revalidate(inp, capital_items=items)


def _negative_dcf(tmp: Path) -> EngineInput:
    """probe.py claim B: a year-1 capital item of 1.05 x V_cap drops the cap and drives the DCF negative."""
    inp = _build(tmp, "office_001", Config(cap_noi_net_of_reserves=True))
    base = value_loan(inp, sensitivities=False)
    item = CapitalItem(date=date(inp.analysis_start.year + 1, 1, 1), amount=base.in_place.value * 1.05, description="x")
    return _revalidate(inp, capital_items=[item.model_dump()])


def _no_statement(tmp: Path, loan: str, monkeypatch) -> EngineInput:
    """case_c: the operations CSV has its header only, so the base period comes from the appraisal."""
    orig = pipeline.make_data_root

    def root(t, loan_id):
        r = orig(t, loan_id)
        f = next((r / "batches").glob(f"*/operations/{loan_id}.csv"))
        f.write_text(f.read_text().splitlines()[0] + "\n")
        return r

    monkeypatch.setattr(pipeline, "make_data_root", root)
    return _build(tmp, loan)


def _datacenter(tmp: Path, variant: str) -> EngineInput:
    inp = _build(tmp, "datacenter_002")
    p = inp.property
    if variant == "bp_occ_070":
        return _revalidate(inp, base_period={**inp.base_period.model_dump(), "occupancy": 0.70})
    if variant == "critical_kw_x125":
        # the SF golden states no kW; a stated critical kW is informational on the SF basis
        return _revalidate(inp, property={**p.model_dump(), "critical_kw": 5000.0})
    if variant == "mixed_kw_sf":
        # SF basis: powered-shell SF next to the (formerly kW) halls, all one SF group. One leased and one vacant
        # shell cohort; NRA grows by the 25,000 shell SF to 145,000 so occupancy = (75,000 + 20,000) / 145,000.
        c0 = inp.cohorts[0].model_dump()
        sf = [{**c0, "cohort_id": "powered_shell|3", "unit_type": "powered_shell", "bucket": 3, "quantity_unit": "sf", "area": 20_000.0,
               "annual_rent": 400_000.0, "months_to_expiry": 30.0, "suite_ids": ("S1",)},
              {**c0, "cohort_id": "powered_shell|VACANT", "unit_type": "powered_shell", "bucket": "VACANT", "quantity_unit": "sf",
               "area": 5_000.0, "annual_rent": 0.0, "months_to_expiry": 0.0, "suite_ids": ("S2",)}]
        asm = inp.assumptions.model_dump()
        shell = {**asm["unit_types"]["colo"], "unit_type": "powered_shell"}
        shell["market_rent"] = {**shell["market_rent"], "value": 20.0, "unit": "usd_psf_year"}
        asm["unit_types"] = {**asm["unit_types"], "powered_shell": shell}
        return _revalidate(inp, cohorts=[c.model_dump() for c in inp.cohorts] + sf, assumptions=asm,
                           property={**p.model_dump(), "nra_sf": p.nra_sf + 25_000.0})
    if variant == "nra_below_leased_sf":
        # leased SF 75,000 > NRA 60,000: in-place occupancy capped at 1 in Python and Excel (MIN(1, ...))
        return _revalidate(inp, property={**p.model_dump(), "nra_sf": 60_000.0})
    assert variant == "critical_kw_none"
    return _revalidate(inp, property={**p.model_dump(), "critical_kw": None})


def _calibrated(kind: str, area: float) -> EngineInput:
    tr = truth(kind, area)
    rec = calibrate(tr, extract(), RecoveryStructure.BASE_YEAR if kind == "base_year" else RecoveryStructure.NET)
    return engine_input(tr, rec)


def _two_profiles(tmp: Path) -> EngineInput:
    """Appraisal MLA leasing profiles (leasing_terms_from_appraisal) on the office golden: two profiles on the one unit
    type, each with its own term, TI, LC, downtime and market rent.  P1 is suite S100 (leased, bucket 3); P2 is suite
    S200 (leased, bucket 5) and the vacant suite S400, so the vacant cohort's structural vacancy and every rollover
    generation of P2 take P2's parameters.  S300 keeps the library terms.  The workbook must reproduce the engine."""
    from datetime import date

    from avm.contracts import SourceType
    from avm.contracts.inputs import LeasingProfileInfo, MarketRentBasis, MarketRentStep
    from avm.contracts.provenance import Provenance

    inp = _build(tmp, "office_001")
    lib = inp.assumptions.unit_types["office"]

    def profile(pid: str, page: int, quote: str, **vals: float):
        prov = Provenance(source_type=SourceType.APPRAISAL, source_file="appraisal.pdf", locator=f"page {page}",
                          raw_text=quote, resolution_level="appraisal_mla_profile", note=f"profile {pid}")
        return lib.model_copy(update={k: getattr(lib, k).model_copy(update={"value": v, "prov": prov})
                                      for k, v in vals.items()})

    # P1's market rent is indexed: $26.00 at the appraisal date, grown by one actual quarter's rate (the chain product
    # rounded to six places, as the batch writes it), so the workbook's basis rows and the engine agree
    d0, d1 = date(2026, 6, 30), inp.analysis_start
    start, end = date(2026, 6, 1), date(2026, 9, 1)
    win = (min(end, d1) - max(start, d0)).days
    growth = round((1 + 0.01) ** (win / float((end - start).days)), 6)
    basis = MarketRentBasis(
        base_value=26.0, base_unit="usd_psf_year", base_date=d0, growth_to=d1, growth_factor=growth,
        series_source="uploaded index", cut="test cut", last_quarter=20262, locator="page 154",
        raw_text="Suite A market rent $26.00", mla_label="Suite A", property_type="office",
        rent_index_vintage="2026Q3", rent_index_level="CBSA", rent_index_geo="19100",
        steps=(MarketRentStep(quarter=20262, kind="actual", rate=0.01, start=start, end_excl=end,
                              days_in_window=win, period_days=float((end - start).days)),))
    p1 = profile("P1", 154, "Suite A: 60 months, 6 months vacant, $12.00 TI new, 5% LC",
                 market_rent=26.0 * growth, renewal_probability=0.6, downtime_months=9.0, term_new_months=60.0,
                 term_renewal_months=36.0, ti_new=12.0, lc_new=0.05)
    p2 = profile("P2", 155, "Floor 2: 120 months, 4 months vacant, $6.00 TI new, 3% LC",
                 market_rent=21.5, renewal_probability=0.7, downtime_months=4.0, term_new_months=120.0,
                 term_renewal_months=60.0, ti_new=6.0, lc_new=0.03)
    info = {
        "P1": LeasingProfileInfo(label="Suite A", base_unit_type="office", scope="suite", space_type="office",
                                 matched_suites=("S100",), match_status="named_suite", page=154, source="profile"),
        "P2": LeasingProfileInfo(label="Floor 2", base_unit_type="office", scope="floor", space_type="office",
                                 matched_suites=("S200", "S400"), match_status="floor", page=155, source="profile"),
    }
    cohort = {c.cohort_id: c for c in inp.cohorts}
    cohorts = [
        cohort["office|3"].model_copy(update={"cohort_id": "office|3|m:P1", "leasing_profile": "P1"}),
        cohort["office|5"].model_copy(update={"cohort_id": "office|5|m:P2", "leasing_profile": "P2"}),
        cohort["office|BEYOND"],
        cohort["office|VACANT"].model_copy(update={"cohort_id": "office|VACANT|m:P2", "leasing_profile": "P2"}),
    ]
    suite_cohort = {"S100": "office|3|m:P1", "S200": "office|5|m:P2", "S400": "office|VACANT|m:P2"}
    rent_roll = [s.model_copy(update={"cohort_id": suite_cohort.get(s.suite_id, s.cohort_id)}) for s in inp.rent_roll]
    asm = inp.assumptions.model_copy(update={"leasing_profiles": {"P1": p1, "P2": p2}, "leasing_profile_info": info,
                                             "market_rent_basis": {"lp:P1": basis}})
    return _revalidate(inp, assumptions=asm, cohorts=cohorts, rent_roll=rent_roll)


CaseFn = Callable[[Path, pytest.MonkeyPatch], EngineInput]
CASES: dict[str, CaseFn] = {}
for _loan in GOLDENS:
    CASES[f"golden-{_loan}"] = lambda t, mp, _l=_loan: _build(t, _l)
    CASES[f"net_reserves-{_loan}"] = lambda t, mp, _l=_loan: _build(t, _l, Config(cap_noi_net_of_reserves=True))
    CASES[f"no_statement-{_loan}"] = lambda t, mp, _l=_loan: _no_statement(t, _l, mp)
# 1.06, not the reviewer's 1.05: at 1.05 the +5% NOI column of the cap grid is exactly 0 and its sign is float noise
for _loan, _frac in (("office_001", 1.06), ("office_001", 0.97), ("multifamily_001", 1.06), ("datacenter_002", 0.97)):
    CASES[f"capital_{_frac}-{_loan}"] = lambda t, mp, _l=_loan, _f=_frac: _capital(_build(t, _l), _f)
CASES["negative_dcf-office_001"] = lambda t, mp: _negative_dcf(t)
CASES["mla-two-profiles-office_001"] = lambda t, mp: _two_profiles(t)
for _v in ("bp_occ_070", "critical_kw_x125", "critical_kw_none", "mixed_kw_sf", "nra_below_leased_sf"):
    CASES[f"datacenter-{_v}"] = lambda t, mp, _v=_v: _datacenter(t, _v)
def _zero_base_occupancy() -> EngineInput:
    """Divide-by-zero guard: fully variable gross-up lines (v = 1) and a 0% base period; Python and Excel both use o = 1."""
    inp = _calibrated("base_year", 70_000)
    rc = inp.recovery.model_copy(update={"gross_up_shares": {k: 1.0 for k in inp.recovery.gross_up_shares}})
    return _revalidate(inp, recovery=rc.model_dump(), base_period={**inp.base_period.model_dump(), "occupancy": 0.0})


CASES["calibrated-zero_base_occupancy_full_variable"] = lambda t, mp: _zero_base_occupancy()
for _area in (70_000, 50_000):  # the 70% and 50% legs of the recovery-basis tests
    CASES[f"calibrated-base_year_stop_grossed_{_area // 1000}pct"] = lambda t, mp, _a=_area: _calibrated("base_year", _a)
    CASES[f"calibrated-net_grossed_{_area // 1000}pct"] = lambda t, mp, _a=_area: _calibrated("nnn", _a)
for _shape in statement_shapes.SHAPES:
    CASES[f"shape-{_shape}"] = lambda t, mp, _s=_shape: statement_shapes.build(t, _s)[0]
CASES["shape-a_lump_sum-osar_line_level"] = lambda t, mp: statement_shapes.build(
    t, "a_lump_sum", osar=statement_shapes.normalized(statement_shapes.period(statement_shapes.P1)))[0]
CASES["shape-a_lump_sum-no_extract"] = lambda t, mp: statement_shapes.build(t, "a_lump_sum", extract="none")[0]
CASES["shape-datacenter_flags_false"] = lambda t, mp: statement_shapes.build(
    t, None, loan="datacenter_002", rows=statement_shapes.flags_false("datacenter_002"))[0]


def _ov(field: str, value) -> list[dict]:
    return [{"field": field, "value": value, "reason": "analyst review of the statement", "expires": date(2027, 12, 31),
             "author": "t", "created": date(2026, 10, 1)}]


CASES["shape-a_lump_sum-occupancy_90"] = lambda t, mp: statement_shapes.build(t, "a_lump_sum", rent_roll=statement_shapes.rent_roll_90())[0]
CASES["shape-line_level_occupancy_zero"] = lambda t, mp: statement_shapes.build(
    t, None, rows=statement_shapes.period(statement_shapes.P1, occ="0") + statement_shapes.period(statement_shapes.P0, reimb=186000, occ="0"))[0]
CASES["shape-osar_only_line_level"] = lambda t, mp: statement_shapes.build(
    t, "g_no_statement", osar=statement_shapes.normalized(statement_shapes.period(statement_shapes.P1)))[0]
CASES["shape-a_lump_sum-efficiency_override"] = lambda t, mp: statement_shapes.build(
    t, "a_lump_sum", overrides=_ov("recovery.efficiency", 0.30))[0]
CASES["shape-a_lump_sum-opex_override"] = lambda t, mp: statement_shapes.build(
    t, "a_lump_sum", overrides=_ov("opex.other_opex.statement_amount", 700000.0))[0]


def _tenant_terms(tmp: Path, loan: str, terms: list[dict]) -> EngineInput:
    """Tenant-by-tenant recoveries (2026-11-23): the golden's tenants given rent-roll terms (by position)."""
    inp = _build(tmp, loan)
    tn = [t.model_dump() for t in inp.tenants]
    assert len(tn) >= len(terms), (loan, len(tn))
    for t, upd in zip(tn, terms):
        t.update(upd)
    return _revalidate(inp, tenants=tn)


CASES["tenants-office_001-mixed"] = lambda t, mp: _tenant_terms(t, "office_001", [
    {"structure": "base_year", "base_year": 2025}, {"structure": "net", "pro_rata_share": 0.20},
    {"structure": "gross", "billed_recoveries": 1000.0}])
CASES["tenants-office_001-stops"] = lambda t, mp: _tenant_terms(t, "office_001", [
    {"structure": "base_year", "expense_stop_psf": 6.0, "billed_recoveries": 25000.0},
    {"structure": "base_year", "base_year": 2019}, {"structure": "base_year", "base_year": 2040}])
CASES["tenants-office_001-projected_base_year"] = lambda t, mp: _tenant_terms(t, "office_001", [
    {"structure": "base_year", "base_year": 2028}])
CASES["tenants-office_001-calibrated_stops"] = lambda t, mp: _tenant_terms(t, "office_001", [
    {"structure": "base_year", "base_year": 2019}, {"structure": "base_year", "base_year": 2020},
    {"structure": "base_year", "base_year": 2018, "pro_rata_share": 0.10, "billed_recoveries": 9000.0}])
CASES["tenants-mall_001-net"] = lambda t, mp: _tenant_terms(t, "mall_001", [
    {"structure": "net"}, {"structure": "base_year", "base_year": 2020}])



def _market(inp: EngineInput, by_type: dict[str, str]) -> EngineInput:
    """Rolled leases at a market structure by unit type (2026-11-23: appraisal / rent roll evidence)."""
    rc = inp.recovery.model_dump()
    rc.update(market_structure=by_type, market_structure_basis={u: "appraisal" for u in by_type})
    return _revalidate(inp, recovery=rc)


def _types(inp: EngineInput) -> list[str]:
    return list(dict.fromkeys(c.unit_type for c in inp.cohorts))


def _roll_market_rent(tmp: Path) -> EngineInput:
    """Plan P1 (2026-11-25): multifamily, the roll prints $1,700 for 1br against the library $1,550. The unit mix carries
    the source and its note, and the workbook shows them in the two columns after SF per unit."""
    from avm.contracts import MarketRentSource

    inp = _build(tmp, "multifamily_001")
    mix = []
    for u in inp.unit_mix:
        upd = {"market_source": MarketRentSource.RENT_ROLL_MARKET, "market_note": f"rent roll dated 2026-09-30, {u.units} of {u.units} units"}
        if u.unit_type == "1br":
            upd["market_monthly"] = 1700.0
        mix.append(u.model_copy(update=upd).model_dump())
    return _revalidate(inp, unit_mix=mix)


CASES["unit_mix-multifamily_001-rent_roll_market"] = lambda t, mp: _roll_market_rent(t)


def _indexed_units(tmp: Path, *, roll_on_first: bool) -> EngineInput:
    """Plan P4 parity (3.10): the multifamily unit kernel with the appraisal market rent grown by the index (case 5).
    With ``roll_on_first`` (case 6) the first unit type also prints a roll market rent, which wins over the index; the
    second type keeps the index.  The workbook shows the figures as the unit mix inputs (``um.mr``)."""
    from avm.contracts import MarketRentSource

    inp = _build(tmp, "multifamily_001")
    rows = list(inp.unit_mix)
    first, second = rows[0].unit_type, rows[1].unit_type
    mix = []
    for u in rows:
        upd = {}
        if u.unit_type == first and roll_on_first:
            upd = {"market_source": MarketRentSource.RENT_ROLL_MARKET, "market_monthly": 1700.0,
                   "market_note": f"rent roll dated 2026-09-30, {u.units} of {u.units} units"}
        elif u.unit_type == second:
            upd = {"market_source": MarketRentSource.APPRAISAL_INDEXED, "market_monthly": round(1550.0 * 1.0302, 4),
                   "market_note": "appraisal MLA grown by the rent index (parity case)"}
        mix.append(u.model_copy(update=upd).model_dump())
    return _revalidate(inp, unit_mix=mix)


CASES["unit_mix-multifamily_001-appraisal_indexed"] = lambda t, mp: _indexed_units(t, roll_on_first=False)
CASES["unit_mix-multifamily_001-roll_wins_over_indexed"] = lambda t, mp: _indexed_units(t, roll_on_first=True)


def _indexed_leased(tmp: Path, loan: str, *, factor: float, frequency: str | None = None,
                    types: tuple[str, ...] | None = None) -> EngineInput:
    """Plan P3 parity (3.10): the unit type's market rent is the appraisal's figure grown by the rent index. The engine
    value is ``base x factor`` (annual per SF, unrounded); the workbook shows the basis and recomputes it by formula."""
    from avm.contracts import MarketRentBasis, Provenance, SourceType, Sourced, UnitTypeAssumptions
    from avm.contracts.enums import MarketRentSource

    inp = _build(tmp, loan)
    a = inp.assumptions
    targets = types or tuple(list(a.unit_types)[:1])
    uts, basis = dict(a.unit_types), dict(a.market_rent_basis)
    for u in targets:
        uta = a.unit_types[u]
        base = uta.market_rent.value  # the appraisal figure, annual per SF (the golden library row here)
        prov = Provenance(source_type=SourceType.DERIVED, source_file="appraisal_mla.json", locator="page 47",
                          raw_text="market rent (MLA)", resolution_level=MarketRentSource.APPRAISAL_INDEXED.value,
                          derived_from=("appraisal.market_rent", "rent_index"), note="parity case")
        uts[u] = uta.model_copy(update={"market_rent": Sourced[float](value=base * factor, unit="usd_psf_year", prov=prov)})
        basis[u] = MarketRentBasis(base_value=base, base_unit="usd_psf_year", base_date=date(2025, 7, 1),
                                   growth_to=inp.analysis_start, growth_factor=factor, series_source="upload",
                                   cut="uploaded CBSA 16984", last_quarter=20254, extension_months=0.0,
                                   locator="page 47", raw_text="market rent (MLA)", mla_label=u)
    a2 = a.model_copy(update={"unit_types": uts, "market_rent_basis": basis})
    settings = inp.settings.model_dump() if frequency is None else {**inp.settings.model_dump(), "frequency": frequency}
    return _revalidate(inp, assumptions=a2.model_dump(), settings=settings)


CASES["market_rent-office_001-appraisal_indexed"] = lambda t, mp: _indexed_leased(t, "office_001", factor=1.0302)
CASES["market_rent-office_001-appraisal_indexed-extended"] = lambda t, mp: _indexed_leased(t, "office_001", factor=1.0377)
CASES["market_rent-mall_001-mixed"] = lambda t, mp: _indexed_leased(t, "mall_001", factor=1.0302,
                                                                   types=(list(_build(t, "mall_001").assumptions.unit_types)[0],))
CASES["market_rent-office_001-quarterly"] = lambda t, mp: _indexed_leased(t, "office_001", factor=1.0302, frequency="quarterly")


def _grown_leased(tmp: Path, *, d0: date, d1: date, first: int, growths: list[float], ext_rate: float | None) -> EngineInput:
    """Plan 3.10 (2026-11-25 workbook review): the MLA figure grown by a synthetic quarterly index, through the production
    path (``indexed_market_rents`` then ``with_indexed_market_rents``), so the basis carries the real period steps the
    workbook's quarter table is built from.  ``d0`` (date of value) and ``d1`` (analysis start) set the window; the engine
    takes the factor as given, so the window need not be the loan's as-of analysis start."""
    from avm.cli.batch import with_indexed_market_rents
    from avm.contracts import Provenance, Sourced, SourceType
    from avm.contracts.config import MarketRentSettings
    from avm.contracts.enums import MarketRentSource
    from avm.ingest import market_rent as mr
    from avm.reference import rent_index as ri

    inp = _build(tmp, "office_001")
    a = inp.assumptions
    u = list(a.unit_types)[0]
    uta = a.unit_types[u]
    base = uta.market_rent.value  # the MLA figure (annual per SF; the golden library row here)
    from avm.contracts.periods import quarter_add

    qs, q = [], first
    for _ in growths:
        qs.append(q)
        q = quarter_add(q, 1)
    rows = tuple(ri.RentGrowthRow("office", "cbsa", "16984", None, qq, g, "synthetic") for qq, g in zip(qs, growths))
    meta = ri.VintageMeta(vintage="2026Q3", sha256="0" * 64, rows=len(rows), first_quarter=qs[0], last_quarter=qs[-1],
                          source="synthetic", upload_name=None, upload_sha256=None,
                          imported_at=datetime(2026, 11, 25).isoformat())
    vintage = ri.RentIndexVintage.from_rows(meta, rows)
    rent = mr.AppraisalRent(base, "usd_psf_year", u, "page 47", "Office 30.00 per SF", "MLA column")
    res = mr.indexed_market_rents(
        units=[u], rents_by_unit={u: rent}, mla_file_present=True, extract_reviewed=True, has_extract=True, d0=d0,
        as_of=d1 - timedelta(days=1), analysis_start=d1, property_type="office", cbsa_code="16984", vintage=vintage,
        extension_rate=ext_rate, settings=MarketRentSettings(), unit_kernel=False)
    a2 = with_indexed_market_rents(a, res, "appraisal_extract.json")
    return _revalidate(inp, assumptions=a2.model_dump())


# full-quarter window: 2025Q1..2025Q4 exactly, no extension
CASES["market_rent-office_001-mla_grown_full_quarters"] = lambda t, mp: _grown_leased(
    t, d0=date(2025, 1, 1), d1=date(2026, 1, 1), first=20241,
    growths=[0.010, 0.012, -0.004, 0.011, 0.008, 0.009, 0.006, 0.007], ext_rate=None)
# both ends partial: the date of value mid-2025Q1, the analysis start mid-2026Q1 (a month start)
CASES["market_rent-office_001-mla_grown_partial_ends"] = lambda t, mp: _grown_leased(
    t, d0=date(2025, 2, 15), d1=date(2026, 2, 1), first=20241,
    growths=[0.010, 0.012, -0.004, 0.011, 0.008, 0.009, 0.006, 0.007, 0.005], ext_rate=None)
# extension window: the series ends 2025Q4, the window runs to 2026Q2: two quarters at the library year-1 rate
CASES["market_rent-office_001-mla_grown_extension"] = lambda t, mp: _grown_leased(
    t, d0=date(2025, 5, 10), d1=date(2026, 7, 1), first=20241,
    growths=[0.010, 0.012, -0.004, 0.011, 0.008, 0.009, 0.006, 0.007], ext_rate=0.03)
# date of value after the analysis start: used unadjusted, factor 1, the reason shown
CASES["market_rent-office_001-mla_unadjusted"] = lambda t, mp: _grown_leased(
    t, d0=date(2026, 3, 1), d1=date(2026, 1, 1), first=20241,
    growths=[0.010, 0.012, -0.004, 0.011, 0.008, 0.009, 0.006, 0.007], ext_rate=0.03)


def _ignored_override(tmp: Path) -> EngineInput:
    """2026-11-25 (user): a multifamily market-rent override is ignored.  The engine keeps the library's figure (the
    unit mix) and the workbook's ``ut.1br.market_rent`` shows and recalculates that figure, not the $20,400 override."""
    from avm.contracts import Provenance, Sourced, SourceType

    inp = _build(tmp, "multifamily_001")
    ov = Sourced[float](value=20400.0, unit="usd_unit_year", prov=Provenance(source_type=SourceType.OVERRIDE))
    uts = {**inp.assumptions.unit_types, "1br": inp.assumptions.unit_types["1br"].model_copy(update={"market_rent": ov})}
    return _revalidate(inp, assumptions=inp.assumptions.model_copy(update={"unit_types": uts}).model_dump())


CASES["unit_mix-multifamily_001-override_ignored"] = lambda t, mp: _ignored_override(t)
CASES["market-office_001-net"] = lambda t, mp: (lambda i: _market(i, {u: "net" for u in _types(i)}))(
    _build(t, "office_001"))
CASES["market-office_001-gross"] = lambda t, mp: (lambda i: _market(i, {u: "gross" for u in _types(i)}))(
    _build(t, "office_001"))
CASES["market-mall_001-mixed"] = lambda t, mp: (lambda i: _market(i, dict(zip(_types(i), ("base_year", "gross")))))(
    _build(t, "mall_001"))
CASES["market-tenants-office_001-net"] = lambda t, mp: (lambda i: _market(i, {u: "net" for u in _types(i)}))(
    _tenant_terms(t, "office_001", [{"structure": "base_year", "base_year": 2025},
                                    {"structure": "net", "pro_rata_share": 0.20}]))



def _own(inp: EngineInput, e: float = 0.9) -> EngineInput:
    """Taxes recovered on their own, outside the pool (2026-11-23)."""
    rc = inp.recovery.model_dump()
    rc.update(pass_through={"real_estate_taxes": e})
    return _revalidate(inp, recovery=rc)


CASES["own-taxes-office_001"] = lambda t, mp: _own(_build(t, "office_001"))
CASES["own-taxes-market-office_001-net"] = lambda t, mp: (lambda i: _own(_market(i, {u: "net" for u in _types(i)})))(
    _build(t, "office_001"))
CASES["own-taxes-market-mall_001-mixed"] = lambda t, mp: (lambda i: _own(_market(i, dict(zip(_types(i), ("gross", "net"))))))(
    _build(t, "mall_001"))
CASES["own-taxes-tenants-office_001"] = lambda t, mp: _own(_tenant_terms(t, "office_001", [
    {"structure": "base_year", "base_year": 2019},
    {"structure": "base_year", "base_year": 2018, "pro_rata_share": 0.10, "billed_recoveries": 40000.0}]))

def _t12_ratio(tmp: Path, loan: str) -> EngineInput:
    """Run setting recoveries_t12_ratio (2026-11-23): one net pool of every fixed line at the trailing-12 ratio, no
    tenant terms (as ``assemble.t12_ratio_recovery``)."""
    from avm.contracts import RecoveryCalibration

    inp = _build(tmp, loan)
    lines = [ln.model_copy(update={"recoverable": True, "recoverable_basis": "t12_ratio"}) if ln.pct_of_egi is None
             else ln for ln in inp.opex_lines]
    pool = sum(ln.statement_amount for ln in lines if ln.pct_of_egi is None)
    occ = inp.base_period.occupancy
    eff = min(1.10, (inp.recovery.reimb_hist or 0.0) / (pool * occ))
    rc = RecoveryCalibration(structure="net", efficiency=eff, source="total_expense_ratio", reimb_hist=inp.recovery.reimb_hist,
                             rec_opex_hist=pool, occ_hist=occ, structure_basis="t12_ratio")
    return _revalidate(inp, recovery=rc.model_dump(), opex_lines=[ln.model_dump() for ln in lines], tenants=())


for _loan in ("office_001", "mall_001", "datacenter_002"):
    CASES[f"t12_ratio-{_loan}"] = lambda t, mp, _l=_loan: _t12_ratio(t, _l)


def _starts_later(tmp: Path, monkeypatch, rows: dict[str, str], loan: str = "office_001", **tenant_upd) -> EngineInput:
    """Leases signed but not started at as-of (2026-11-23, user: "it is vacant until the lease starts"): rent-roll rows
    replaced or added by suite id, assembled through ingest."""
    orig = pipeline.make_data_root

    def root(t, loan_id):
        r = orig(t, loan_id)
        f = next((r / "batches").glob(f"*/rent_roll/{loan_id}.csv"))
        lines = f.read_text().splitlines()
        out = [ln for ln in lines if ln.split(",")[0] not in rows]
        f.write_text("\n".join(out + list(rows.values())) + "\n")
        return r

    monkeypatch.setattr(pipeline, "make_data_root", root)
    inp = _build(tmp, loan)
    assert any(c.start_months for c in inp.cohorts), "no lease starts later"
    if tenant_upd:
        tn = [dict(t.model_dump(), **tenant_upd) if t.starts_later else t.model_dump() for t in inp.tenants]
        inp = _revalidate(inp, tenants=tn)
    return inp


_LATER = "S400,Delta Dental PC,10000,31.00,psf_year,2027-02-15,2032-02-14,office,,,,,base_year,,,"
CASES["starts_later-office_001-rent"] = lambda t, mp: _starts_later(t, mp, {"S400": _LATER})
CASES["starts_later-office_001-no_rent"] = lambda t, mp: _starts_later(
    t, mp, {"S400": "S400,Delta Dental PC,10000,,psf_year,2027-02-15,2032-02-14,office,,,,,base_year,,2,"})
CASES["starts_later-office_001-quarterly"] = lambda t, mp: (lambda i: _revalidate(
    i, settings={**i.settings.model_dump(), "frequency": "quarterly"}))(_starts_later(t, mp, {"S400": _LATER}))
CASES["starts_later-office_001-expansion_tenant_terms"] = lambda t, mp: _starts_later(
    t, mp, {"S400": "S400,Gamma Group LLP,10000,33.00,psf_year,2028-07-01,2038-12-31,office,,,,,base_year,0.03,,"},
    structure="base_year", base_year=2028)


def _scheduled(tmp: Path, monkeypatch, steps: list[dict], through: list[dict] = (), rows: dict[str, str] | None = None,
               loan: str = "office_001") -> EngineInput:
    """Printed rent schedules (2026-11-23, user: "if we have the rent schedule from the rent roll ... we should use
    those"): ``rent_schedule/{loan}.json`` beside the rent roll, assembled through ingest."""
    from avm.contracts import RentSchedule

    orig = pipeline.make_data_root

    def root(t, loan_id):
        r = orig(t, loan_id)
        f = next((r / "batches").glob(f"*/rent_roll/{loan_id}.csv"))
        if rows:
            lines = f.read_text().splitlines()
            out = [ln for ln in lines if ln.split(",")[0] not in rows]
            f.write_text("\n".join(out + list(rows.values())) + "\n")
        d = f.parent.parent / "rent_schedule"
        d.mkdir(exist_ok=True)
        (d / f"{loan_id}.json").write_text(RentSchedule.model_validate(
            {"steps": steps, "lease_through": list(through)}).model_dump_json())
        return r

    monkeypatch.setattr(pipeline, "make_data_root", root)
    inp = _build(tmp, loan)
    assert any(c.rent_steps for c in inp.cohorts), "no schedule applied"
    return inp


def _step(suite: str, start: str, amount: float, basis: str = "psf_year") -> dict:
    return {"suite_id": suite, "kind": "rent", "start": start, "amount": amount, "basis": basis}


# S100: 30.00 psf in force, mid-period steps, a $0 month, then the last step escalating; S200 (40,000/mo) extended
_SCHED = [_step("S100", "2026-07-01", 30.00), _step("S100", "2027-05-15", 31.50), _step("S100", "2028-03-01", 0.0),
          _step("S100", "2028-04-01", 32.25), _step("S200", "2025-10-01", 40000, "total_month"),
          _step("S200", "2029-10-01", 43000, "total_month")]
CASES["schedule-office_001"] = lambda t, mp: _scheduled(t, mp, _SCHED, [{"suite_id": "S200", "through": "2034-09-30"}])
CASES["schedule-office_001-quarterly"] = lambda t, mp: (lambda i: _revalidate(
    i, settings={**i.settings.model_dump(), "frequency": "quarterly"}))(_scheduled(t, mp, _SCHED))
CASES["schedule-office_001-starts_later"] = lambda t, mp: _scheduled(
    t, mp, [_step("S400", "2027-02-15", 31.00), _step("S400", "2028-02-15", 32.00), _step("S400", "2030-02-15", 34.00)],
    rows={"S400": _LATER})
CASES["schedule-office_001-starts_later-no_rent"] = lambda t, mp: _scheduled(
    t, mp, [_step("S400", "2027-02-15", 7.25), _step("S400", "2027-11-01", 7.50)],
    rows={"S400": "S400,Delta Dental PC,10000,,psf_year,2027-02-15,2032-02-14,office,,,,,base_year,,2,"})


def _rec(suite: str, start: str, amount: float, code: str) -> dict:
    return {"suite_id": suite, "kind": "recovery", "code": code, "start": start, "amount": amount,
            "basis": "total_year"}


# S100 bills printed recovery charges: CAM and tax stepping on different dates (summed code by code)
_REC = [_rec("S100", "2025-10-01", 60000, "CAM"), _rec("S100", "2027-01-01", 63000, "CAM"),
        _rec("S100", "2028-05-15", 66000, "CAM"), _rec("S100", "2026-01-01", 20000, "RET"),
        _rec("S100", "2027-07-01", 21000, "RET")]


def _scheduled_recoveries(t, mp, others: list[dict] = ()) -> EngineInput:
    inp = _scheduled(t, mp, _SCHED + _REC, [{"suite_id": "S200", "through": "2034-09-30"}])
    assert any(tn.recovery_steps for tn in inp.tenants), "no recovery schedule applied"
    if not others:
        return inp
    tn = [x.model_dump() for x in inp.tenants]
    rest = [x for x in tn if not x.get("recovery_steps")]
    for x, upd in zip(rest, others):
        x.update(upd)
    return _revalidate(inp, tenants=tn)


CASES["schedule-recoveries-office_001"] = lambda t, mp: _scheduled_recoveries(t, mp)
CASES["schedule-recoveries-office_001-calibrated"] = lambda t, mp: _scheduled_recoveries(
    t, mp, [{"structure": "base_year", "base_year": 2019}, {"structure": "net", "pro_rata_share": 0.20}])
CASES["schedule-recoveries-office_001-quarterly"] = lambda t, mp: (lambda i: _revalidate(
    i, settings={**i.settings.model_dump(), "frequency": "quarterly"}))(_scheduled_recoveries(
        t, mp, [{"structure": "base_year", "base_year": 2019}]))



def _escalated(tmp: Path, monkeypatch, rows: dict[str, str]) -> EngineInput:
    """Printed yearly escalations lease by lease (2026-11-24, user; docs/RENT_ROLL_EDGE_CASES.md H4): a suite with its
    own escalation is its own cohort (``|l:{suite}``), a live cohort formula over the suite rows."""
    orig = pipeline.make_data_root

    def root(t, loan_id):
        r = orig(t, loan_id)
        f = next((r / "batches").glob(f"*/rent_roll/{loan_id}.csv"))
        lines = f.read_text().splitlines()
        out = [ln for ln in lines if ln.split(",")[0] not in rows]
        f.write_text("\n".join(out + list(rows.values())) + "\n")
        return r

    monkeypatch.setattr(pipeline, "make_data_root", root)
    inp = _build(tmp, "office_001")
    own = [c for c in inp.cohorts if "|l:" in c.cohort_id]
    assert own and all(len(c.suite_ids) == 1 for c in own), "no suite with its own terms"
    plain = [c for c in inp.cohorts if c.bucket == own[0].bucket and "|l:" not in c.cohort_id and "|pre" not in c.cohort_id]
    assert plain and plain[0].escalation_pct is None, "no suite left at the library rate beside it"
    return inp


# S100 prints 4.5% a year; S400 (leased here, same expiry year) prints none and keeps the library rate
_ESC = {"S100": "S100,Alpha Analytics LLC,20000,30.00,psf_year,2022-01-01,2029-03-31,office,,,,,base_year,0.045,,",
        "S400": "S400,Delta Dental PC,10000,31.00,psf_year,2024-07-01,2029-06-30,office,,,,,base_year,,,"}
CASES["escalation_own-office_001"] = lambda t, mp: _escalated(t, mp, _ESC)
CASES["escalation_own-office_001-quarterly"] = lambda t, mp: (lambda i: _revalidate(
    i, settings={**i.settings.model_dump(), "frequency": "quarterly"}))(_escalated(t, mp, _ESC))
# S100 renews at 85%; S400 (same expiry year) has 2 months of free rent left; S300 prints nothing
CASES["lease_terms_own-office_001"] = lambda t, mp: _escalated(t, mp, {
    "S100": "S100,Alpha Analytics LLC,20000,30.00,psf_year,2022-01-01,2029-03-31,office,,,,,base_year,,,0.85",
    "S400": "S400,Delta Dental PC,10000,31.00,psf_year,2024-07-01,2029-06-30,office,,,,,base_year,,2,",
    "S500": "S500,Echo Eats LLC,4000,29.00,psf_year,2024-05-01,2029-05-31,office,,,,,base_year,,,"})
CASES["escalation_own-office_001-starts_later"] = lambda t, mp: _escalated(t, mp, {**_ESC, "S500": _LATER.replace(
    "S400", "S500")})

def _rollover_year_11(tmp: Path, monkeypatch, limit: float | None = 0.30, quarterly: bool = False,
                      year_12: bool = False, net_reserves: bool = False) -> EngineInput:
    """Hold extension (2026-11-24, user): every lease ends in analysis year 11, so the year after the 10-year hold has
    downtime and free rent for the whole building; at a 30% limit the hold runs to 11 years.  ``year_12``: the first
    leased suite ends in year 12 instead (its own bucket, rolling in the capitalized year of an extended hold)."""
    orig = pipeline.make_data_root

    def root(t, loan_id):
        r = orig(t, loan_id)
        f = next((r / "batches").glob(f"*/rent_roll/{loan_id}.csv"))
        head, *rows = f.read_text().splitlines()
        out, moved = [], not year_12
        for ln in rows:
            c = ln.split(",")
            if c[6]:
                c[6] = "2037-03-31" if moved else "2038-03-31"
                moved = True
            out.append(",".join(c))
        f.write_text("\n".join([head] + out) + "\n")
        return r

    monkeypatch.setattr(pipeline, "make_data_root", root)
    inp = _build(tmp, "office_001", Config(hold_extension_noi_drop=limit, cap_noi_net_of_reserves=net_reserves))
    if quarterly:
        inp = _revalidate(inp, settings={**inp.settings.model_dump(), "frequency": "quarterly"})
    return inp


CASES["hold_extended-office_001"] = lambda t, mp: _rollover_year_11(t, mp)
CASES["hold_extended-office_001-quarterly"] = lambda t, mp: _rollover_year_11(t, mp, quarterly=True)
CASES["hold_not_extended-office_001-limit_90"] = lambda t, mp: _rollover_year_11(t, mp, 0.90)
CASES["hold_not_extended-office_001-off"] = lambda t, mp: _rollover_year_11(t, mp, None)
CASES["hold_extended-office_001-lease_year_12"] = lambda t, mp: _rollover_year_11(t, mp, year_12=True)
CASES["hold_extended-office_001-lease_year_12-quarterly"] = lambda t, mp: _rollover_year_11(t, mp, quarterly=True,
                                                                                            year_12=True)
CASES["hold_not_extended-office_001-lease_year_12"] = lambda t, mp: _rollover_year_11(t, mp, 0.90, year_12=True)
CASES["hold_extended-office_001-net_reserves"] = lambda t, mp: _rollover_year_11(t, mp, net_reserves=True)


# ---------------------------------------------------------------- loan cases (P2, plan 5.1 parity 1-11, 14-16, 18)
# The loan terms are anchored on the analysis start; the case runs the base golden and attaches the debt result.
LOAN_CASES: dict[str, Callable[[date], object]] = {}


def _loan_at(as_of: date, **over):
    from avm.contracts import analysis_start_for
    from tests.engine.loan.helpers import S, fixed_terms

    af = analysis_start_for(as_of)
    base = dict(funding_date=S(af, "date"), first_payment_date=S(add_months(af, 1), "date"),
                maturity_date=S(add_months(af, 360), "date"), balance_date=S(af, "date"),
                original_balance=S(1_000_000.0, "usd"), current_balance=S(1_000_000.0, "usd"))
    base.update(over)
    return fixed_terms(**base)


def _loan_case(name: str, terms: Callable[[date], object], base: str = "golden-office_001") -> None:
    CASES[name] = lambda t, mp, _b=base: CASES[_b](t, mp)
    LOAN_CASES[name] = terms


def _quarterly(t, mp):
    from avm.contracts import Frequency

    inp = CASES["golden-office_001"](t, mp)
    return inp.model_copy(update={"settings": inp.settings.model_copy(update={"frequency": Frequency.QUARTERLY})})


CASES["loan-quarterly-base"] = _quarterly
_loan_case("loan-1-fixed_30_360-10y_balloon", lambda d: _loan_at(d, maturity_date=_s(add_months(
    _af(d), 120))))
_loan_case("loan-2-fixed_act360_sized_30_360", lambda d: _loan_at(d, day_count=_enum("actual_360")))
_loan_case("loan-3-io_act360", lambda d: _loan_at(d, day_count=_enum("actual_360"),
                                                  amort_type=_enum("interest_only")))
_loan_case("loan-5-fixed_act365f", lambda d: _loan_at(d, day_count=_enum("actual_365f")))
_loan_case("loan-7-stated_payment", lambda d: _loan_at(d, payment_sizing=_enum("stated"),
                                                      stated_payment=_s(6000.0)))
_loan_case("loan-10-quarterly", lambda d: _loan_at(d, payment_months=_s(3, "months"),
                                                  maturity_date=_s(add_months(_af(d), 120))),
           base="loan-quarterly-base")


_loan_case("loan-9-maturity_inside_hold", lambda d: _loan_at(d, maturity_date=_s(add_months(_af(d), 60))))
_loan_case("loan-11-hold_extended", lambda d: _loan_at(d), base="hold_extended-office_001")


_loan_case("loan-4-partial_io_24", lambda d: _loan_at(d, io_months=_s(24, "months")))
_loan_case("loan-6-stub_month_end", lambda d: _loan_at(
    d, funding_date=_s(_af(d) - timedelta(days=31)), balance_date=_s(_af(d) - timedelta(days=31)),
    first_payment_date=_s(add_months(_af(d), 1) - timedelta(days=1))))
_loan_case("loan-8-mid_life_pre_grid", lambda d: _loan_at(
    d, funding_date=_s(add_months(_af(d), -36)), balance_date=_s(add_months(_af(d), -6)),
    first_payment_date=_s(add_months(_af(d), -35)), current_balance=_s(900_000.0, "usd"),
    original_balance=_s(1_000_000.0, "usd")))
_loan_case("loan-14-rate_step_recast", lambda d: _loan_at(
    d, rate_steps=(RateStep(effective=add_months(_af(d), 36), kind="rate", value=0.07),)))
_loan_case("loan-15-principal_table", lambda d: _loan_at(
    d, amort_type=_enum("table"), maturity_date=_s(add_months(_af(d), 60)),
    principal_table=tuple(PrincipalRow(due_date=add_months(_af(d), i), principal=2000.0) for i in range(1, 61))))
_loan_case("loan-16-fixed_principal", lambda d: _loan_at(
    d, amort_type=_enum("fixed_principal"), fixed_principal_amount=_s(3000.0, "usd"),
    maturity_date=_s(add_months(_af(d), 120))))
_loan_case("loan-17-act_act", lambda d: _loan_at(d, day_count=_enum("actual_actual")))



def _p5_cases() -> None:
    """P5 parity: a scheduled future draw, semi-annual and annual payments, and a prepayment step-down table."""
    from avm.contracts.enums import DrawPurpose, DrawStatus, PrepayType
    from avm.contracts.loan import Draw, PrepayPeriod

    _loan_case("loan-25-future_draw", lambda d: _loan_at(d, future_funding=(Draw(
        date=_af(d) + timedelta(days=5 * 30 + 14), amount=100_000.0, purpose=DrawPurpose.TI_LC,
        status=DrawStatus.SCHEDULED),)))
    _loan_case("loan-26-semiannual", lambda d: _loan_at(
        d, payment_months=_s(6, "months"), maturity_date=_s(add_months(_af(d), 120)),
        first_payment_date=_s(add_months(_af(d), 6))))
    _loan_case("loan-27-annual", lambda d: _loan_at(
        d, payment_months=_s(12, "months"), maturity_date=_s(add_months(_af(d), 120)),
        first_payment_date=_s(add_months(_af(d), 12))))
    _loan_case("loan-28-prepay_stepdown", lambda d: _loan_at(
        d, exit_fee_pct=_s(0.01, "rate"),
        prepay=(PrepayPeriod(seq=1, start_date=_af(d), end_date=add_months(_af(d), 23), type=PrepayType.LOCKOUT),
                PrepayPeriod(seq=2, start_date=add_months(_af(d), 24), end_date=add_months(_af(d), 47),
                             type=PrepayType.FIXED_PCT, pct=0.03),
                PrepayPeriod(seq=3, start_date=add_months(_af(d), 48), end_date=add_months(_af(d), 119),
                             type=PrepayType.OPEN))))


_p5_cases()


def synthetic_curve(as_of: date, rate: float = 0.042, years: int = 40):
    """A discount-factor curve on the analysis start: ``DF = 1 / (1 + rate x days/360)`` at monthly points.  The
    engine and the workbook read the same points, so this tests the formulas, not the curve's realism."""
    from avm.contracts.loan import RateCurve, RatePoint

    cd = _af(as_of)
    pts = tuple(RatePoint(date=add_months(cd, i), df=1.0 / (1.0 + rate * (add_months(cd, i) - cd).days / 360.0))
                for i in range(years * 12 + 1))
    return RateCurve(curve="sofr", curve_date=cd, source="synthetic", points=pts)


CURVE_CASES: dict[str, Callable[[date], object]] = {}


def _floating_case(name: str, over: dict, curve_rate: float = 0.042) -> None:
    from avm.contracts.enums import AmortType, DayCount, FloatingAmortBasis, RateIndex, RateType

    _loan_case(name, lambda d: _loan_at(d, **over))
    CURVE_CASES[name] = lambda d, _r=curve_rate: synthetic_curve(d, _r)


def _af(d: date) -> date:
    from avm.contracts import analysis_start_for

    return analysis_start_for(d)


def _s(v, unit: str = "x"):
    from tests.engine.loan.helpers import S

    return S(v, unit)


def _enum(v: str):
    from avm.contracts import AmortType, DayCount, PaymentSizing

    from tests.engine.loan.helpers import S

    from avm.contracts import FloatingAmortBasis, RateIndex, RateType

    m = {"actual_360": DayCount.ACTUAL_360, "actual_365f": DayCount.ACTUAL_365F,
         "actual_actual": DayCount.ACTUAL_ACTUAL, "interest_only": AmortType.INTEREST_ONLY,
         "fixed_principal": AmortType.FIXED_PRINCIPAL, "table": AmortType.TABLE, "stated": PaymentSizing.STATED,
         "floating": RateType.FLOATING, "term_sofr_1m": RateIndex.TERM_SOFR_1M,
         "term_sofr_3m": RateIndex.TERM_SOFR_3M, "other": RateIndex.OTHER, "prime": RateIndex.PRIME,
         "recast_each_reset": FloatingAmortBasis.RECAST_EACH_RESET,
         "fixed_at_assumed_rate": FloatingAmortBasis.FIXED_AT_ASSUMED_RATE}
    return S(m[v], "enum")


_floating_case("loan-12-float_1m_recast_floor_cap", dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_1m"), spread=_s(0.025, "rate"),
    index_floor=_s(0.02, "rate"), all_in_floor=_s(0.05, "rate"), rate_cap=_s(0.065, "rate"),
    reset_months=_s(1, "months"), lookback_days=_s(0, "days"), day_count=_enum("actual_360"),
    floating_amort_basis=_enum("recast_each_reset")))
_floating_case("loan-13-float_3m_assumed_lookback", dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_3m"), spread=_s(0.02, "rate"),
    reset_months=_s(3, "months"), lookback_days=_s(5, "days"), current_index_rate=_s(0.043, "rate"),
    assumed_amort_rate=_s(0.05, "rate"), floating_amort_basis=_enum("fixed_at_assumed_rate")))
_floating_case("loan-19-float_other_io", dict(
    rate_type=_enum("floating"), index=_enum("other"), current_all_in_rate=_s(0.06, "rate"),
    amort_type=_enum("interest_only"), amort_months=None, payment_sizing=None, maturity_date=_s(
        add_months(_af(date(2026, 10, 15)), 60), "date")))
_floating_case("loan-20-float_prime", dict(
    rate_type=_enum("floating"), index=_enum("prime"), current_index_rate=_s(0.072, "rate"),
    floating_amort_basis=_enum("recast_each_reset")))


_loan_case("loan-21-midlife_partial_io", lambda d: _loan_at(
    d, funding_date=_s(add_months(_af(d), -36)), balance_date=_s(add_months(_af(d), -6)),
    first_payment_date=_s(add_months(_af(d), -5)), current_balance=_s(900_000.0, "usd"),
    original_balance=_s(1_000_000.0, "usd"), io_months=_s(12, "months")))
_loan_case("loan-22-quarterly_io_end", lambda d: _loan_at(
    d, payment_months=_s(3, "months"), io_end_date=_s(add_months(_af(d), 24), "date"),
    maturity_date=_s(add_months(_af(d), 120), "date")))
_loan_case("loan-23-step_partial_io", lambda d: _loan_at(
    d, io_months=_s(24, "months"),
    rate_steps=(RateStep(effective=add_months(_af(d), 36), kind="rate", value=0.07),)))
_floating_case("loan-24-float_3m_partial_io_stub", dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_3m"), spread=_s(0.02, "rate"),
    reset_months=_s(3, "months"), io_months=_s(12, "months"), day_count=_enum("actual_360"),
    funding_date=_s(date(2026, 9, 30), "date"), balance_date=_s(date(2026, 9, 30), "date"),
    first_payment_date=_s(date(2026, 10, 31), "date"), maturity_date=_s(add_months(_af(date(2026, 10, 15)), 120), "date"),
    floating_amort_basis=_enum("recast_each_reset")))


def _floating_loan_case(name: str, make: Callable[[date], dict]) -> None:
    """A floating loan whose terms depend on the analysis start (steps and draws are dated from it)."""
    _loan_case(name, lambda d: _loan_at(d, **make(d)))
    CURVE_CASES[name] = lambda d: synthetic_curve(d)


# the Prime margin and its spread step (P2 fix): the workbook adds the proxy to every step as the engine does
_floating_loan_case("loan-29-float_prime_margin_and_step", lambda d: dict(
    rate_type=_enum("floating"), index=_enum("prime"), current_index_rate=_s(0.072, "rate"), spread=_s(0.01, "rate"),
    rate_steps=(RateStep(effective=add_months(_af(d), 36), kind="spread", value=0.013),),
    floating_amort_basis=_enum("recast_each_reset")))
# a spread step on a term floater (the step replaces the margin from its date)
_floating_loan_case("loan-30-float_1m_spread_step", lambda d: dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_1m"), spread=_s(0.02, "rate"),
    rate_steps=(RateStep(effective=add_months(_af(d), 24), kind="spread", value=0.03),),
    floating_amort_basis=_enum("recast_each_reset")))
# an exercised extension with a spread step: the step adds to the spread from the old maturity (P5)
_floating_loan_case("loan-31-float_1m_exercised_extension_step", lambda d: dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_1m"), spread=_s(0.02, "rate"),
    maturity_date=_s(add_months(_af(d), 120), "date"), floating_amort_basis=_enum("recast_each_reset"),
    extensions=(ExtensionOption(seq=1, months=24, spread_step=0.005, exercised=True),)))
# assumed-rate principal basis with a scheduled draw inside the interest-only period (the basis is the balance at the
# first amortizing row, which includes the draw)
_floating_loan_case("loan-32-float_3m_assumed_draw_in_io", lambda d: dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_3m"), spread=_s(0.02, "rate"),
    reset_months=_s(3, "months"), current_index_rate=_s(0.043, "rate"), assumed_amort_rate=_s(0.05, "rate"),
    floating_amort_basis=_enum("fixed_at_assumed_rate"), io_months=_s(12, "months"),
    maturity_date=_s(add_months(_af(d), 120), "date"),
    future_funding=(Draw(date=_af(d) + timedelta(days=150), amount=100_000.0, purpose=DrawPurpose.TI_LC,
                         status=DrawStatus.SCHEDULED),)))
# a loan whose maturity is before the balance date: one row that pays the balance due; the workbook writes no loan tab
_loan_case("loan-33-matured", lambda d: _loan_at(d, maturity_date=_s(add_months(_af(d), -2), "date")))
# a level-payment loan interest-only to maturity: no row amortizes, so the engine's payment is blank (not zero)
_loan_case("loan-35-level_io_to_maturity", lambda d: _loan_at(
    d, io_months=_s(60, "months"), maturity_date=_s(add_months(_af(d), 60))))
# the principal table's three column flags: payment rows, balance rows, then principal rows
_loan_case("loan-34-principal_table_payment_balance", lambda d: _loan_at(
    d, amort_type=_enum("table"), maturity_date=_s(add_months(_af(d), 60)),
    principal_table=tuple(
        [PrincipalRow(due_date=add_months(_af(d), i), payment=6000.0) for i in range(1, 13)]
        + [PrincipalRow(due_date=add_months(_af(d), i), balance=980_000.0 - 1000.0 * (i - 13)) for i in range(13, 25)]
        + [PrincipalRow(due_date=add_months(_af(d), i), principal=2000.0) for i in range(25, 61)])))
# assumed-rate floater with a scheduled draw during amortization: principal re-sizes on the row after the draw
_floating_loan_case("loan-36-float_assumed_draw_in_amort", lambda d: dict(
    rate_type=_enum("floating"), index=_enum("term_sofr_1m"), spread=_s(0.02, "rate"),
    current_index_rate=_s(0.043, "rate"), assumed_amort_rate=_s(0.06, "rate"),
    floating_amort_basis=_enum("fixed_at_assumed_rate"),
    maturity_date=_s(add_months(_af(d), 60), "date"),
    future_funding=(Draw(date=_af(d) + timedelta(days=150), amount=250_000.0, purpose=DrawPurpose.CAPEX,
                         status=DrawStatus.SCHEDULED),)))


@pytest.mark.recalc
@pytest.mark.parametrize("case", sorted(CASES))
def test_recalculated_workbook_matches_engine(tmp_path, monkeypatch, case):
    assert recalc.soffice_path() is not None, "LibreOffice (soffice) is required: workbook parity must run, not skip"
    inp = CASES[case](tmp_path, monkeypatch)
    res = value_loan(inp)
    if case in LOAN_CASES:
        as_of = res.inputs.as_of
        res = with_debt(res, LOAN_CASES[case](as_of), CURVE_CASES[case](as_of) if case in CURVE_CASES else None)
    problems = recalc_problems(res, tmp_path, case)
    assert not problems, f"{len(problems)} parity problems, first: {problems[:10]}"


@pytest.mark.recalc
@pytest.mark.parametrize("status", ["none", "incomplete", "failed", "no_schedule"])
def test_a_workbook_without_a_schedule_is_cell_for_cell_unchanged(tmp_path, status):
    """Case 18 (plan 5.1): a loan with no terms, an incomplete or failed loan, and a result with no schedule keep the
    workbook they had before: same sheets, same cells, same formulas, same named ranges."""
    from avm.contracts import DebtResult, DebtStatus
    from avm.reporting import layout, workbook

    res = value_loan(CASES["golden-office_001"](tmp_path, None))
    debt = {"none": None, "incomplete": DebtResult(status=DebtStatus.INCOMPLETE),
            "failed": DebtResult(status=DebtStatus.FAILED), "no_schedule": DebtResult(status=DebtStatus.OK)}[status]
    base = layout.build(res)
    other = layout.build(res.model_copy(update={"debt": debt}))
    assert other.sheets.keys() == base.sheets.keys()
    assert other.names == base.names
    def shape(book):  # Expr objects compare by identity; the written file below is the real comparison
        return {n: [(k, c.kind, c.value, c.fmt, c.override, c.comment) for k, c in sh.cells.items()]
                for n, sh in book.sheets.items()}

    assert shape(other) == shape(base)
    a = workbook.write(res, tmp_path / f"{status}-a.xlsx")
    b = workbook.write(res.model_copy(update={"debt": debt}), tmp_path / f"{status}-b.xlsx")
    wa, wb = openpyxl.load_workbook(a), openpyxl.load_workbook(b)
    assert wa.sheetnames == wb.sheetnames and not any(n in wb.sheetnames for n in ("Loan", "LoanSchedule"))
    for sh in wa.sheetnames:
        ca = [(c.coordinate, c.value) for row in wa[sh].iter_rows() for c in row]
        cb = [(c.coordinate, c.value) for row in wb[sh].iter_rows() for c in row]
        assert ca == cb, sh


@pytest.mark.parametrize("net", [False, True])
def test_hotel_workbook_recalculates_to_the_engine_with_square_feet_unknown(tmp_path, net):
    """A hotel from the package's hotel section (2026-11-27): room-night occupancy carried exactly (keys x occupancy
    is not a whole number of rooms), reserves per key, no square feet (no value per SF), NOI capitalised with and
    without the reserve."""
    from avm.engine.run import value_loan
    from tests.ingest.test_hotel import _assemble
    from tests.reporting.parity import recalc_problems

    inp, _ = _assemble(tmp_path)
    assert inp.property.nra_sf is None and inp.unit_mix[0].occupancy_rate is not None
    inp = inp.model_copy(update={"settings": inp.settings.model_copy(update={"cap_noi_net_of_reserves": net})})
    assert recalc_problems(value_loan(inp), tmp_path, f"hotel_{net}") == []
