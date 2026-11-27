"""WP7a acceptance (section G): workbook tabs, named ranges, cached values, vocabulary, links, styles."""

from __future__ import annotations

import re
import zipfile
from datetime import datetime

import openpyxl
import pytest

from avm.contracts import EngineResult
from avm.reporting import layout, workbook
from avm.reporting.book import date_serial
from avm.reporting.formula import ALLOWED_FUNCTIONS, SENTINEL

from .conftest import VARIANTS, restamp, sample_dict

EXPECTED_TABS = [
    "README", "Summary", "Inputs", "Assumptions", "RentRoll", "Rollover", "Opex", "Recoveries", "TenantRecoveries", "CashFlow", "DCF",
    "InPlaceCap", "Indexing", "Reconciliation", "Bridge", "Sensitivity", "Checks", "Provenance",
]  # fmt: skip
EXPECTED_NAMES = {
    "Val_Cap", "Val_DCF", "Val_Index", "Val_Reconciled", "NOI_InPlace", "NOI_Terminal",
    "Rate_Discount", "Rate_ExitCap", "Rate_CapInPlace", "Idx_A", "Bridge_Check", "Bridge_Steps", "CF_NOI",
    "CF_CashFlow", "Checks_AllPass",
}  # fmt: skip
BLUE, BLACK, GREY = "FF0000FF", "FF000000", "FF808080"


def _formula_cells(path):
    wb_f = openpyxl.load_workbook(path, data_only=False)
    wb_v = openpyxl.load_workbook(path, data_only=True)
    for ws in wb_f.worksheets:
        wv = wb_v[ws.title]
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    yield ws.title, c, wv[c.coordinate].value


def _name_cells(wb, name):
    dn = wb.defined_names[name]
    out = []
    for sheet, coord in dn.destinations:
        cells = wb[sheet][coord]
        if isinstance(cells, tuple):
            for row in cells:
                out.extend(row if isinstance(row, tuple) else (row,))
        else:
            out.append(cells)
    return dn, out


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_all_tabs_present_in_order(written, variant):
    wb = openpyxl.load_workbook(written[variant], read_only=True)
    assert wb.sheetnames == EXPECTED_TABS
    assert list(layout.TABS) == EXPECTED_TABS


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_named_ranges_exist(written, variant_results, variant):
    wb = openpyxl.load_workbook(written[variant])
    assert set(wb.defined_names.keys()) == EXPECTED_NAMES
    r = variant_results[variant]
    k = len(r.schedule.periods) if r.schedule else None
    for name in EXPECTED_NAMES:
        dn, cells = _name_cells(wb, name)
        assert len(list(dn.destinations)) == 1, name
        if name == "Bridge_Steps":
            assert len(cells) == 6 and len({c.column for c in cells}) == 1
        elif name in ("CF_NOI", "CF_CashFlow"):
            if k is not None:
                assert len(cells) == k and len({c.row for c in cells}) == 1
        else:
            assert len(cells) == 1, name
    sheet_of = {n: next(iter(wb.defined_names[n].destinations))[0] for n in EXPECTED_NAMES}
    assert sheet_of["CF_NOI"] == "CashFlow" and sheet_of["Checks_AllPass"] == "Checks"
    assert sheet_of["Rate_ExitCap"] == "Assumptions" and sheet_of["Bridge_Check"] == "Bridge"


def test_named_ranges_carry_engine_values(written, sample_result):
    wb = openpyxl.load_workbook(written["office"], data_only=True)
    r = sample_result

    def val(name):
        return _name_cells(wb, name)[1][0].value

    expect = {
        "Val_DCF": r.dcf.value, "Val_Cap": r.in_place.value, "Val_Index": r.indexing.value,
        "Val_Reconciled": r.reconciliation.value,
        "NOI_InPlace": r.in_place.noi_in_place, "NOI_Terminal": r.dcf.noi_terminal, "Rate_Discount": r.dcf.discount_rate,
        "Rate_ExitCap": r.dcf.exit_cap, "Rate_CapInPlace": r.in_place.cap_rate, "Idx_A": r.indexing.A,
        "Bridge_Check": r.bridge.check,
    }  # fmt: skip
    for name, v in expect.items():
        assert val(name) == pytest.approx(v, rel=1e-12, abs=1e-9), name
    assert val("Checks_AllPass") is True
    steps = [c.value for c in _name_cells(wb, "Bridge_Steps")[1]]
    assert steps == pytest.approx([s.amount for s in r.bridge.steps], rel=1e-12)
    noi = [c.value for c in _name_cells(wb, "CF_NOI")[1]]
    assert noi == pytest.approx(list(r.schedule.lines["noi"]), rel=1e-12)
    cfl = [c.value for c in _name_cells(wb, "CF_CashFlow")[1]]
    assert cfl == pytest.approx(list(r.schedule.lines["cash_flow"]), rel=1e-12)


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_formula_cells_have_cached_values(written, variant_results, variant):
    book = layout.build(variant_results[variant])
    cached = book.evaluate("cached")
    n = 0
    for sheet, cell, value in _formula_cells(written[variant]):
        n += 1
        expected = cached[(sheet, cell.row - 1, cell.column - 1)]
        if expected == "":
            assert value in ("", None), (sheet, cell.coordinate)
            continue
        assert value is not None, (sheet, cell.coordinate, cell.value)
        if isinstance(value, datetime):
            value = date_serial(value)
        assert value != SENTINEL, (sheet, cell.coordinate)
        if isinstance(expected, bool):
            assert value is expected
        elif isinstance(expected, float):
            assert value == pytest.approx(expected, rel=1e-14, abs=1e-12), (sheet, cell.coordinate)
        else:
            assert value == expected
    assert n == len(cached) and n > 100


def test_sentinel_mode_writes_no_engine_number(tmp_path, sample_result):
    """Read the raw XML: every formula cell's cached <v> is the sentinel (openpyxl would turn date cells into errors)."""
    p = workbook.write(sample_result, tmp_path / "s.xlsx", cached_values=False)
    cell_re = re.compile(r"<c [^>]*>(<f>.*?</f>)(?:<v>(.*?)</v>)?</c>")
    n = 0
    with zipfile.ZipFile(p) as z:
        for name in z.namelist():
            if name.startswith("xl/worksheets/sheet"):
                for f, v in cell_re.findall(z.read(name).decode()):
                    n += 1
                    assert float(v) == SENTINEL, (name, f, v)
    assert n == len(layout.build(sample_result).evaluate("cached"))


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_only_allowed_functions(written, variant):
    fn = re.compile(r"([A-Z][A-Z0-9._]*)\(")
    seen: set[str] = set()
    for _, cell, _ in _formula_cells(written[variant]):
        text = re.sub(r'"[^"]*"', "", cell.value)
        names = set(fn.findall(text))
        assert names <= ALLOWED_FUNCTIONS, (cell.coordinate, names - ALLOWED_FUNCTIONS)
        assert "{" not in text and "[" not in text  # no array constants, no external workbook refs
        seen |= names
    if variant != "failed":
        assert {"SUMPRODUCT", "MAX", "MIN", "IF", "POWER", "INDEX"} <= seen


def test_no_magic_literals(written):
    """Numeric literals in formulas are structural only (months/year, mid-period, quality centre, bp, days/year)."""
    # 9.0: ROUND digits of the period snap (engine grid.per: an offset within 1e-9 of a whole month books in that month)
    allowed = {0.0, 1.0, 2.0, 3.0, 9.0, 12.0, 0.5, 10000.0, 365.25}
    ref = re.compile(r"[A-Za-z]+!\$?[A-Z]+\$?\d+(:\$?[A-Z]+\$?\d+)?")
    num = re.compile(r"(?<![A-Za-z_$])\d+(?:\.\d+)?(?:E[+-]?\d+)?")
    for variant in ("office", "multifamily", "quarterly"):
        for _, cell, _ in _formula_cells(written[variant]):
            text = ref.sub("R", re.sub(r'"[^"]*"', '""', cell.value))
            for lit in num.findall(text):
                assert float(lit) in allowed, (variant, cell.coordinate, cell.value)


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_no_external_links_or_macros(written, variant):
    p = written[variant]
    assert p.suffix == ".xlsx"
    with zipfile.ZipFile(p) as z:
        names = z.namelist()
        assert not any("externalLink" in n or "vbaProject" in n or n.endswith(".bin") for n in names)
        ct = z.read("[Content_Types].xml").decode()
        assert "macroEnabled" not in ct and "externalLink" not in ct
        wbxml = z.read("xl/workbook.xml").decode()
        assert "externalReference" not in wbxml
        for n in names:
            if n.endswith(".rels"):
                assert 'TargetMode="External"' not in z.read(n).decode()
    for _, cell, _ in _formula_cells(p):
        assert "[" not in cell.value and "http" not in cell.value.lower()


def _font_rgb(cell):
    c = cell.font.color
    return c.rgb if c is not None and isinstance(c.rgb, str) else None


@pytest.mark.parametrize("variant", ["office", "multifamily", "failed"])
def test_static_cells_are_marked(written, variant_results, variant):
    """Formula = black; every numeric constant is a blue input or a grey italic static (or a bold header)."""
    p = written[variant]
    wb = openpyxl.load_workbook(p)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                v = c.value
                if isinstance(v, str) and v.startswith("="):
                    assert _font_rgb(c) == BLACK, (ws.title, c.coordinate)
                elif isinstance(v, (int, float)) and not isinstance(v, bool):
                    rgb = _font_rgb(c)
                    ok = rgb == BLUE or (rgb == GREY and c.font.i) or c.font.b
                    assert ok, (ws.title, c.coordinate, v, rgb)
    r = variant_results[variant]
    if r.sensitivities.tornado:  # tornado / index alternatives are static engine outputs: grey italic
        ws = wb["Sensitivity"]
        drivers = [c for row in ws.iter_rows() for c in row if c.value == r.sensitivities.tornado[0].driver]
        assert drivers
        row = drivers[0].row
        for col in range(1, 7):
            c = ws.cell(row, col)
            assert _font_rgb(c) == GREY and c.font.i
    if variant == "office":  # inputs are blue
        ws = wb["Inputs"]
        hold = [c for row in ws.iter_rows() for c in row if c.value == "Hold years (setting)"][0]
        assert _font_rgb(ws.cell(hold.row, 2)) == BLUE


def test_override_cells_have_orange_fill(tmp_path):
    d = sample_dict()
    a = d["inputs"]["assumptions"]
    a["exit_cap_rate"]["value"] = 0.0725
    a["exit_cap_rate"]["prov"] = {"source_type": "override", "note": "broker opinion"}
    d["inputs"]["overrides"] = [{"field": "assumptions.exit_cap_rate", "value": 0.0725, "reason": "Broker opinion of value",
                                 "expires": "2027-03-31", "author": "jdoe", "created": "2026-10-02"}]
    r = restamp(d)
    p = workbook.write(r, tmp_path / "ovr.xlsx")
    wb = openpyxl.load_workbook(p)
    ws = wb["Assumptions"]
    cell = [c for row in ws.iter_rows() for c in row if c.value == "exit_cap_rate"][0]
    used = ws.cell(cell.row, 3)
    assert used.value == 0.0725 and used.fill.fgColor.rgb.endswith("FFD8A8")
    assert any(c.value == "assumptions.exit_cap_rate" for row in ws.iter_rows() for c in row)


def test_failed_check_has_red_conditional_format(written):
    wb = openpyxl.load_workbook(written["office"])
    cf = wb["Checks"].conditional_formatting
    rules = [r for rng in cf for r in rng.rules]
    assert rules and any(r.dxf is not None and r.dxf.fill is not None for r in rules)


def test_deterministic_bytes_apart_from_run_at(tmp_path, sample_result):
    from datetime import datetime

    a = workbook.write(sample_result, tmp_path / "a.xlsx").read_bytes()
    b = workbook.write(sample_result, tmp_path / "b.xlsx").read_bytes()
    assert a == b
    stamped = sample_result.model_copy(update={"meta": sample_result.meta.model_copy(update={"run_at": datetime(2026, 10, 5, 8, 0)})})
    c = workbook.write(stamped, tmp_path / "c.xlsx")
    with zipfile.ZipFile(tmp_path / "a.xlsx") as za, zipfile.ZipFile(c) as zc:
        assert za.namelist() == zc.namelist()
        assert {i.date_time for i in za.infolist()} == {i.date_time for i in zc.infolist()}
        diff = [n for n in za.namelist() if za.read(n) != zc.read(n)]
        assert diff == ["docProps/core.xml"]
        assert b"2026-10-05T08:00:00Z" in zc.read("docProps/core.xml")


def test_write_is_atomic_on_failure(tmp_path, sample_result, monkeypatch):
    target = tmp_path / "x.xlsx"
    target.write_bytes(b"previous")

    def boom(*a, **k):
        raise RuntimeError("render failed")

    monkeypatch.setattr(workbook, "render", boom)
    with pytest.raises(RuntimeError):
        workbook.write(sample_result, target)
    assert target.read_bytes() == b"previous"
    assert [p.name for p in tmp_path.iterdir()] == ["x.xlsx"]


def test_failed_loan_workbook_is_minimal(written, variant_results):
    r: EngineResult = variant_results["failed"]
    wb = openpyxl.load_workbook(written["failed"], data_only=True)
    assert any("Not produced" in str(c.value) for row in wb["CashFlow"].iter_rows() for c in row)
    assert _name_cells(wb, "Val_Reconciled")[1][0].value is None
    flags = [c.value for row in wb["Checks"].iter_rows() for c in row if c.value in ("V-IN-01", "V-IN-14")]
    assert flags == ["V-IN-01", "V-IN-14"]
    summary = {row[0]: row[1] for row in wb["Summary"].iter_rows(values_only=True) if row[0]}
    assert summary["Flags: fail"] == 1 and summary["Flags: info"] == 1
    assert r.meta.status.value in [str(v) for v in summary.values()]


def test_cohorts_and_dates_follow_the_inputs(written):
    """Lease groups sum the suite rows; period dates, suite anchors and the analysis start come from the as-of date."""
    wb = openpyxl.load_workbook(written["office"])
    rr, inp = wb["RentRoll"], wb["Inputs"]
    labels = {c.value: c.row for c in rr["A"] if isinstance(c.value, str)}
    first_cohort = next(r for v, r in labels.items() if "|" in v and rr.cell(r, 5).value is not None
                        and str(rr.cell(r, 5).value).startswith("=SUMPRODUCT"))
    assert "RentRoll!" in rr.cell(first_cohort, 5).value  # area sums suite rows
    assert any(str(c.value).startswith("Suite area not in any cohort") for c in rr["A"])
    start = next(c.row for c in inp["A"] if c.value == "Analysis start")
    assert str(inp.cell(start, 2).value).startswith("=(EOMONTH(")
    assert str(wb["DCF"]["D5"].value).startswith("=EDATE(")


def test_edge_suites_recalculate_to_the_engine():
    """Review fixes: start-after-expiry and expired leases are MTM with the MTM term, a padded ' Vacant ' tenant is
    vacant, and unit_month rent with no unit count uses one unit -- the recalculated RentRoll equals the cached one."""
    import copy

    d = sample_dict()
    inp = d["inputs"]
    base = inp["rent_roll"][0]

    def suite(**kw):
        s = copy.deepcopy(base)
        s.update(kw)
        return s

    inp["rent_roll"] += [
        suite(suite_id="S500", tenant_name="Delta", lease_start="2020-01-01", lease_exp="2026-06-30", months_to_expiry=6.0,
              bucket="MTM", cohort_id="office|MTM", area_sf=1000.0, rent_psf=30.0, annual_rent=30000.0),
        suite(suite_id="S600", tenant_name="Echo", lease_start="2030-01-01", lease_exp="2029-12-31", months_to_expiry=6.0,
              bucket="MTM", cohort_id="office|MTM", area_sf=2000.0, rent_psf=30.0, annual_rent=60000.0),
        suite(suite_id="S700", tenant_name=" Vacant ", rent_psf=None, lease_start=None, lease_exp=None, months_to_expiry=None,
              bucket="VACANT", cohort_id="office|VACANT", area_sf=500.0, annual_rent=0.0),
    ]
    mtm = copy.deepcopy(inp["cohorts"][0])
    mtm.update(cohort_id="office|MTM", bucket="MTM", area=3000.0, months_to_expiry=6.0, suite_ids=["S500", "S600"],
               annual_rent=90000.0)
    inp["cohorts"].append(mtm)
    vac = next(c for c in inp["cohorts"] if c["cohort_id"] == "office|VACANT")
    vac["area"] += 500
    vac["suite_ids"].append("S700")
    b = layout.build(restamp(d))
    pure, cached = b.evaluate("pure"), b.evaluate("cached")
    diffs = [k for k in cached if k[0] == "RentRoll" and k[2] in (1, 10, 13, 14, 15) and pure[k] != cached[k]
             and not (isinstance(pure[k], float) and isinstance(cached[k], float) and abs(pure[k] - cached[k]) < 1e-6)]
    assert not diffs, [(k, pure[k], cached[k]) for k in diffs]
    assert pure[b.resolve("co.unassigned")] == 0.0


def test_unit_month_rent_without_counts_uses_one_unit():
    d = sample_dict()
    s = d["inputs"]["rent_roll"][0]
    s.update(rent_basis="unit_month", rent_psf=500.0, occupied_units=None, unit_count=None, annual_rent=6000.0)
    b = layout.build(restamp(d))
    k = b.resolve("rr.0")
    assert b.evaluate("pure")[(k[0], k[1], k[2] + 9)] == pytest.approx(6000.0)


def test_mgmt_fee_floor_recalculates_to_the_engine():
    """A library fee floor above the fee rate: the workbook's phi is MAX(rate, floor) and recalculates to the engine."""
    from avm.contracts import EngineInput
    from avm.engine.run import value_loan

    d = sample_dict()
    d["inputs"].pop("input_hash", None)
    a = d["inputs"]["assumptions"]
    a["mgmt_fee_floor_pct"] = dict(a["mgmt_fee_pct"], value=a["mgmt_fee_pct"]["value"] + 0.02)
    inp = EngineInput.model_validate(d["inputs"])
    res = value_loan(inp)
    b = layout.build(res)
    pure, cached = b.evaluate("pure"), b.evaluate("cached")
    assert pure[b.resolve("ox.phi")] == pytest.approx(a["mgmt_fee_floor_pct"]["value"])
    diffs = [k for k in cached if isinstance(cached[k], float) and isinstance(pure.get(k), float)
             and abs(pure[k] - cached[k]) > 1e-6 * max(1.0, abs(cached[k]))]
    assert not diffs, [(k, pure[k], cached[k]) for k in diffs[:10]]
