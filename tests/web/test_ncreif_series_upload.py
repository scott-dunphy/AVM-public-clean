"""NCREIF series on the Assumption library page: Excel export, upload check (dry run) and save.

Synthetic rows in a temp data root only: the real series is never read or written here.  No network, no MetIQ.
"""

from __future__ import annotations

import ast
import base64
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from openpyxl import Workbook, load_workbook

from avm.contracts import Config, NcreifRow
from avm.reference import ncreif
from avm.reference import ncreif_upload as nu
from avm.reference.ncreif_series_io import COLUMNS, read_series, series_csv_text, write_series

REPO = Path(__file__).resolve().parents[2]
OLD, NEW = "2098Q3", "2098Q4"
QUARTERS = (20981, 20982, 20983, 20984)
AWKWARD = 0.1 + 0.2  # 0.30000000000000004: needs 17 significant digits to survive a round trip


def _row(vintage: str, q: int, ptype: str = "Office", *, income: float = 0.0125, capital: float = 0.004,
         level: str = "national", code: str = "US", subtype: str | None = None, count: int = 300,
         mvi: float | None = None) -> NcreifRow:
    return NcreifRow(vintage=vintage, yyyyq=q, property_type=ptype, property_subtype=subtype, geo_level=level,
                     geo_code=code, cbsa_vintage="2020", income_return=income, capital_return=capital,
                     price_change=capital + 0.001, total_return=income + capital, cap_rate=0.055, prop_count=count,
                     mvi=mvi)  # fmt: skip


def _seed_rows() -> list[NcreifRow]:
    rows = [_row(v, q, t) for v in (OLD, NEW) for q in QUARTERS for t in ("Office", "All Property")]
    rows += [_row(NEW, q, "Office", level="cbsa", code="12060", income=AWKWARD / 20, mvi=0.002) for q in QUARTERS]
    return rows


@pytest.fixture
def series(data_root) -> Path:
    """A synthetic stored series (two vintages) in the temp data root."""
    path = nu.series_path(data_root)
    write_series(path, sorted(_seed_rows(), key=lambda r: (r.vintage, r.property_type, r.geo_level.value, r.yyyyq)))
    ncreif.clear_store_cache()
    return path


def _post(client, data: bytes, name: str = "series.xlsx", **kw):
    return client.post("/api/ncreif/upload", json={"file_name": name, "content_base64": base64.b64encode(data).decode(),
                                                   **kw})


def _save(client, data: bytes, name: str = "series.xlsx", **kw):
    return _post(client, data, name, dry_run=False, editor="tester", reason="test upload", **kw)


def _edit(xlsx: bytes, fn) -> bytes:
    """The workbook after ``fn(ws)`` has edited its ``series`` sheet."""
    wb = load_workbook(io.BytesIO(xlsx))
    fn(wb[nu.SERIES_SHEET])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _col(name: str) -> int:
    return COLUMNS.index(name) + 1


def _sheet_row(ws, **want) -> int:
    """Spreadsheet row whose cells equal ``want`` (column name -> value)."""
    for n in range(2, ws.max_row + 1):
        if all(ws.cell(n, _col(k)).value == v for k, v in want.items()):
            return n
    raise AssertionError(f"no row with {want}")


def _csv_bytes(rows: list[NcreifRow]) -> bytes:
    return series_csv_text(rows).encode()


def _uploads(data_root) -> list[Path]:
    d = nu.uploads_dir(data_root)
    return sorted(d.iterdir()) if d.exists() else []


# ---------------------------------------------------------------- export


def test_export_has_the_stored_columns_the_stored_row_count_and_a_readme(client, series):
    r = client.get("/api/ncreif/series.xlsx")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert "ncreif_series_export.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == [nu.SERIES_SHEET, nu.README_SHEET]
    table = list(wb[nu.SERIES_SHEET].iter_rows(values_only=True))
    assert list(table[0]) == COLUMNS == list(NcreifRow.model_fields)
    stored = read_series(series)
    assert len(table) - 1 == len(stored) == len(_seed_rows())
    # text stays text (a CBSA code is never a number in the sheet); the quarter is a whole number
    cbsa = next(t for t in table[1:] if t[_col("geo_level") - 1] == "cbsa")
    assert cbsa[_col("geo_code") - 1] == "12060" and cbsa[_col("cbsa_vintage") - 1] == "2020" and cbsa[1] in QUARTERS
    readme = " ".join(str(c) for row in wb[nu.README_SHEET].iter_rows(values_only=True) for c in row if c)
    for col in COLUMNS:
        assert col in readme
    assert "YYYYQn" in readme and "20263" in readme
    one = client.get("/api/ncreif/series.xlsx", params={"vintage": OLD})
    assert len(list(load_workbook(io.BytesIO(one.content))[nu.SERIES_SHEET].iter_rows())) - 1 == 8
    assert client.get("/api/ncreif/series.xlsx", params={"vintage": "2001Q1"}).status_code == 404
    assert client.get("/api/ncreif/series.xlsx", params={"vintage": "../x"}).status_code == 422


def test_export_then_upload_shows_no_changes(client, series, data_root):
    before = series.read_bytes()
    xlsx = client.get("/api/ncreif/series.xlsx").content
    d = _post(client, xlsx).json()
    assert d["saved"] is False and d["error_count"] == 0 and d["rows"] == len(_seed_rows())
    assert (d["added"], d["changed"], d["removed"], d["unchanged"]) == (0, 0, 0, len(_seed_rows()))
    assert d["can_save"] is False and d["changed_sample"] == []
    assert [(v["vintage"], v["rows"], v["quarters"]) for v in d["vintages"]] == [(OLD, 8, 4), (NEW, 12, 4)]
    # exact, not approximately equal: the awkward float comes back as the stored float
    assert float("%.16g" % (AWKWARD / 20)) != AWKWARD / 20  # a 16-digit writer would lose it
    parsed = nu.parse_upload(xlsx, "s.xlsx", None, max_cells=10**6)[2]
    assert sorted(parsed, key=lambda r: r.model_dump_json()) == sorted(read_series(series), key=lambda r: r.model_dump_json())
    # a workbook re-saved by a 16-digit writer (openpyxl): still no changes, and the stored numbers are the ones kept
    resaved = _edit(xlsx, lambda ws: None)
    assert nu.parse_upload(resaved, "s.xlsx", None, max_cells=10**6)[2] != parsed
    chk = nu.check_upload(data_root, resaved, "s.xlsx", max_cells=10**6)
    assert chk.report["changed"] == 0 and chk.report["can_save"] is False
    assert any(r.income_return == AWKWARD / 20 for r in chk.rows)
    refused = _save(client, xlsx)
    assert refused.status_code == 400 and "nothing to save" in refused.text
    assert series.read_bytes() == before and _uploads(data_root) == []
    # the same holds for the stored CSV itself
    d = _post(client, before, "series.csv").json()
    assert (d["added"], d["changed"], d["removed"]) == (0, 0, 0) and d["file_kind"] == "csv"


def test_get_routes_and_a_check_write_nothing(client, series, data_root):
    before = series.read_bytes()
    folder = sorted(p.name for p in series.parent.iterdir())
    listed = client.get("/api/ncreif/series").json()
    assert [(v["vintage"], v["rows"], v["quarters"], v["first_quarter"], v["last_quarter"]) for v in listed["vintages"]] == [
        (OLD, 8, 4, "2098Q1", "2098Q4"), (NEW, 12, 4, "2098Q1", "2098Q4")]
    assert listed["rows"] == 20 and listed["sha256"] == hashlib.sha256(before).hexdigest() and listed["error"] is None
    xlsx = client.get("/api/ncreif/series.xlsx").content
    changed = _edit(xlsx, lambda ws: ws.cell(2, _col("prop_count"), 999))
    assert _post(client, changed).json()["changed"] == 1
    assert series.read_bytes() == before and sorted(p.name for p in series.parent.iterdir()) == folder


def test_no_series_on_file(client, data_root):
    assert not nu.series_path(data_root).exists()
    assert client.get("/api/ncreif/series").json()["vintages"] == []
    assert client.get("/api/ncreif/series.xlsx").status_code == 404
    first = _csv_bytes([_row(NEW, q) for q in QUARTERS])
    d = _post(client, first, "first.csv").json()
    assert d["added"] == 4 and d["vintages"][0]["new_vintage"] is True and d["stored_sha256"] is None
    assert _save(client, first, "first.csv").json()["series_rows"] == 4
    assert client.get("/api/ncreif/series").json()["rows"] == 4


# ---------------------------------------------------------------- check


def test_a_changed_row_shows_in_the_check(client, series):
    xlsx = client.get("/api/ncreif/series.xlsx").content
    at = {}

    def edit(ws):
        n = at["n"] = _sheet_row(ws, vintage=NEW, yyyyq=20983, property_type="Office", geo_level="national")
        ws.cell(n, _col("income_return"), 0.02)
        ws.cell(n, _col("total_return"), 0.02 + 0.004)

    d = _post(client, _edit(xlsx, edit)).json()
    assert d["error_count"] == 0 and d["can_save"] is True
    assert (d["added"], d["changed"], d["removed"]) == (0, 1, 0)
    by = {v["vintage"]: v for v in d["vintages"]}
    assert by[NEW]["changed"] == 1 and by[OLD]["changed"] == 0 and by[OLD]["unchanged"] == 8
    (c,) = d["changed_sample"]
    assert c["row"] == at["n"] and c["vintage"] == NEW and c["yyyyq"] == 20983 and c["geo_code"] == "US"
    assert c["changes"] == {"income_return": {"from": 0.0125, "to": 0.02},
                            "total_return": {"from": 0.0125 + 0.004, "to": 0.02 + 0.004}}


def test_bad_rows_are_refused_with_their_row_numbers(client, series, data_root):
    before = series.read_bytes()
    xlsx = client.get("/api/ncreif/series.xlsx").content

    def edit(ws):
        ws.cell(3, _col("total_return"), ws.cell(3, _col("total_return")).value + 0.001)  # total != income + capital
        ws.cell(5, _col("geo_level"), "county")  # not a geography level
        ws.cell(7, _col("property_type"), "O")  # a Classic code
        ws.cell(9, _col("prop_count"), "many")

    bad = _edit(xlsx, edit)
    d = _post(client, bad).json()
    assert d["saved"] is False and d["can_save"] is False and d["error_count"] == 4 and d["vintages"] == []
    by_row = {e["row"]: e["message"] for e in d["errors"]}
    assert sorted(by_row) == [3, 5, 7, 9]
    assert "total_return" in by_row[3] and "income" in by_row[3]
    assert "geo_level" in by_row[5] and "property_type" in by_row[7] and "prop_count" in by_row[9]
    r = _save(client, bad)
    assert r.status_code == 422
    assert sorted(e["row"] for e in r.json()["detail"]["errors"]) == [3, 5, 7, 9] and r.json()["detail"]["error_count"] == 4
    assert series.read_bytes() == before and _uploads(data_root) == []


def test_duplicate_rows_missing_columns_and_wrong_files_are_refused(client, series):
    rows = [_row(NEW, q) for q in QUARTERS]
    dup = _post(client, _csv_bytes(rows + [rows[1]]), "d.csv").json()
    assert dup["error_count"] == 1 and dup["errors"][0]["row"] == 6 and "duplicate of row 3" in dup["errors"][0]["message"]
    text = series_csv_text(rows)
    short = "\n".join(line.rsplit(",", 3)[0] for line in text.splitlines())  # drops cap_rate, prop_count, mvi
    miss = _post(client, short.encode(), "m.csv").json()
    assert miss["error_count"] == 1 and "cap_rate" in miss["errors"][0]["message"] and "mvi" not in miss["errors"][0]["message"]
    extra = _post(client, text.replace("vintage,", "vintage,note,", 1).encode(), "e.csv").json()
    assert "unknown column" in extra["errors"][0]["message"]
    for name, data in (("s.pdf", b"x"), ("s.xlsx", b"not a workbook"), ("s.csv", b"PK\x03\x04"), ("s.csv", b"\n")):
        r = _post(client, data, name)
        assert r.status_code == 422 and r.json()["detail"]["errors"][0]["message"], name
    wb = Workbook()
    wb.active.title = "Sheet1"
    wb.create_sheet("Sheet2")
    buf = io.BytesIO()
    wb.save(buf)
    assert "no sheet named 'series'" in _post(client, buf.getvalue()).text
    bad_q = _post(client, _csv_bytes([_row(NEW, 20985)]), "q.csv").json()
    assert bad_q["errors"][0]["row"] == 2 and "yyyyq" in bad_q["errors"][0]["message"]
    wrong_vintage = _post(client, _csv_bytes(rows), "v.csv", vintage=OLD).json()
    assert wrong_vintage["error_count"] == 1 and NEW in wrong_vintage["errors"][0]["message"]
    assert _post(client, _csv_bytes(rows), "v.csv", vintage="20984").status_code == 422
    assert _post(client, b"x", "s.csv", surprise=1).status_code == 422


def test_numbers_typed_in_text_columns_are_read_as_text(client, series):
    """Excel turns a CBSA code or 2020 into a number as soon as it is retyped."""
    xlsx = client.get("/api/ncreif/series.xlsx").content

    def edit(ws):
        for n in range(2, ws.max_row + 1):
            ws.cell(n, _col("cbsa_vintage"), 2020)
            if ws.cell(n, _col("geo_level")).value == "cbsa":
                ws.cell(n, _col("geo_code"), 12060.0)
            ws.cell(n, _col("yyyyq"), float(ws.cell(n, _col("yyyyq")).value))

    d = _post(client, _edit(xlsx, edit)).json()
    assert d["error_count"] == 0 and (d["added"], d["changed"], d["removed"]) == (0, 0, 0)


def test_a_workbook_over_the_cell_limit_is_refused(client, series, monkeypatch):
    from avm.web import ncreif_series_api

    xlsx = client.get("/api/ncreif/series.xlsx").content
    monkeypatch.setattr(ncreif_series_api, "MAX_XLSX_CELLS", 50)
    r = _post(client, xlsx)
    assert r.status_code == 413 and "one vintage per workbook" in r.text
    # a .csv is plain text: the workbook cell cap does not apply to it, the byte cap does
    assert _post(client, series.read_bytes(), "series.csv").json()["rows"] == 20
    monkeypatch.setattr(ncreif_series_api, "MAX_XLSX_BYTES", 10)
    assert _post(client, xlsx).status_code == 413 and _post(client, series.read_bytes(), "series.csv").status_code == 413


# ---------------------------------------------------------------- save


def test_saving_replaces_only_the_uploaded_vintage(client, series, data_root):
    old_rows = [r for r in read_series(series) if r.vintage == OLD]
    # the upload: the new vintage only, one row changed, one added, the CBSA cut and All Property left out
    upload = [_row(NEW, q, income=0.03 if q == 20982 else 0.0125) for q in QUARTERS]
    upload.append(_row(NEW, 20984, "Retail"))
    data = _csv_bytes(upload)
    check = _post(client, data, "new.csv").json()
    assert (check["added"], check["changed"], check["removed"], check["unchanged"]) == (1, 1, 8, 3)
    assert check["kept_rows"] == 8 and len(check["removed_sample"]) == 8 and check["can_save"] is True
    assert [v["vintage"] for v in check["vintages"]] == [NEW]
    no_name = _post(client, data, "new.csv", dry_run=False)
    assert no_name.status_code == 400 and "editor is required" in no_name.text
    stale = _save(client, data, "new.csv", expected_sha256="0" * 64)
    assert stale.status_code == 409 and "check the upload again" in stale.text
    saved = _save(client, data, "new.csv", expected_sha256=check["stored_sha256"])
    assert saved.status_code == 200, saved.text
    s = saved.json()
    assert s["saved"] is True and s["series_rows"] == 8 + 5

    after = read_series(series)
    assert [r for r in after if r.vintage == OLD] == old_rows  # the other vintage: every row as it was
    assert len(after) == 13 and [r for r in after if r.vintage == NEW] == sorted(upload, key=lambda r: (r.property_type, r.yyyyq))
    assert {(r.property_type, r.geo_level.value) for r in after if r.vintage == NEW} == {("Office", "national"), ("Retail", "national")}
    assert series.read_bytes() == _csv_bytes(after)  # the builder's file format and order
    assert not series.with_name(series.name + ".tmp").exists()
    # the old vintage's lines are byte-identical
    assert [ln for ln in series.read_text().splitlines() if ln.startswith(OLD)] == series_csv_text(old_rows).splitlines()[1:]

    # audit copy: the uploaded bytes, their sha256 and the time
    kept, meta_file = _uploads(data_root)
    assert kept.suffix == ".csv" and kept.read_bytes() == data and meta_file.name == kept.stem + ".meta.json"
    meta = json.loads(meta_file.read_text())
    sha = hashlib.sha256(data).hexdigest()
    assert meta["sha256"] == sha and sha[:12] in kept.name and s["kept_as"] == f"reference/ncreif/uploads/{kept.name}"
    assert meta["saved_at"].startswith("20") and meta["editor"] == "tester" and meta["reason"] == "test upload"
    assert (meta["added"], meta["changed"], meta["removed"]) == (1, 1, 8)
    assert meta["series_sha256_before"] == check["stored_sha256"]
    assert meta["series_sha256_after"] == hashlib.sha256(series.read_bytes()).hexdigest() == s["stored_sha256"]
    # the same file again: nothing to save, and no second copy
    assert _save(client, data, "new.csv").status_code == 400 and len(_uploads(data_root)) == 2


def test_the_saved_series_is_used_at_once(client, series, data_root):
    """The cached store is dropped on save: ``resolve_series`` reads the uploaded row without a restart."""
    module = SimpleNamespace(ncreif_type="Office", ncreif_subtype=None)

    def resolved():
        store = ncreif.default_store(data_root)
        return ncreif.resolve_series(module, None, 20981, 20984, NEW, Config(), store=store).series

    assert resolved().income_return == (0.0125,) * 4  # primes the cache with the stored file
    assert ncreif.default_store(data_root) is ncreif.default_store(data_root)
    xlsx = client.get("/api/ncreif/series.xlsx").content

    def edit(ws):
        n = _sheet_row(ws, vintage=NEW, yyyyq=20983, property_type="Office", geo_level="national")
        ws.cell(n, _col("income_return"), 0.02)
        ws.cell(n, _col("total_return"), 0.02 + 0.004)

    data = _edit(xlsx, edit)
    assert _post(client, data).json()["changed"] == 1
    assert resolved().income_return == (0.0125,) * 4  # a check changes nothing
    assert _save(client, data).status_code == 200
    assert resolved().income_return == (0.0125, 0.0125, 0.02, 0.0125)
    assert {p.suffix for p in _uploads(data_root)} == {".xlsx", ".json"}


def _export_csv(rows: list[dict]) -> bytes:
    cols = ["yyyyq", "property_type", "property_subtype", "geo_level", "geo_code", "cbsa_vintage", "NOI", "MV",
            "MVLag1", "CapEx", "PSales", "Denom", "NOI_G", "NOILag1_G", "Prop_Count"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode()


def _export_row(q: int, **kw) -> dict:
    return {"yyyyq": q, "property_type": "Office", "property_subtype": "", "geo_level": "national", "geo_code": "US",
            "cbsa_vintage": "2020", "NOI": 100.0, "MV": 10150.0, "MVLag1": 10000.0, "CapEx": 20.0, "PSales": 5.0,
            "Denom": 10000.0, "NOI_G": 100.0, "NOILag1_G": 99.0, "Prop_Count": 300, **kw}


def test_a_query_tool_export_needs_a_vintage_and_uses_the_builder_formulas(client, series):
    data = _export_csv([_export_row(q) for q in (20991, 20992)] + [_export_row(20993, Denom=0), _export_row(20995),
                                                                    _export_row(20994.5)])
    r = _post(client, data, "export.csv")
    assert r.status_code == 422 and "enter the vintage" in r.text
    d = _post(client, data, "export.csv", vintage="2099Q3").json()
    assert d["format"] == "export" and [e["row"] for e in d["errors"]] == [4, 5, 6]  # zero Denom, quarter 5, half a quarter
    assert "not a quarter" in d["errors"][1]["message"] and "whole number" in d["errors"][2]["message"]
    good = _export_csv([_export_row(q) for q in (20991, 20992)])
    d = _post(client, good, "export.csv", vintage="2099Q3").json()
    assert d["error_count"] == 0 and d["added"] == 2 and d["vintages"][0]["new_vintage"] is True and d["kept_rows"] == 20
    assert _save(client, good, "export.csv", vintage="2099Q3").status_code == 200
    new = [r for r in read_series(series) if r.vintage == "2099Q3"]
    want = ncreif.series_row_from_sums(
        vintage="2099Q3", yyyyq=20991, property_type="Office", property_subtype=None, geo_level="national",
        geo_code="US", cbsa_vintage="2020", noi=100.0, mv=10150.0, mv_lag1=10000.0, capex=20.0, psales=5.0,
        denom=10000.0, prop_count=300)  # fmt: skip
    assert new[0] == want and len(read_series(series)) == 22


# ---------------------------------------------------------------- shared builder, page, boundaries


def test_the_builder_script_uses_the_same_merge_and_writer(series, tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("build_ncreif_series_t", REPO / "scripts" / "build_ncreif_series.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.COLUMNS == COLUMNS and "Denom" in mod.REQUIRED
    export = tmp_path / "export.csv"
    export.write_bytes(_export_csv([_export_row(q) for q in QUARTERS]))
    old_lines = [ln for ln in series.read_text().splitlines() if ln.startswith(OLD)]
    assert mod.main([str(export), "--vintage", NEW, "--out", str(series)]) == 0
    assert f"wrote 4 rows for {NEW} (12 total)" in capsys.readouterr().out
    after = read_series(series)
    assert [r.yyyyq for r in after if r.vintage == NEW] == list(QUARTERS)
    assert [ln for ln in series.read_text().splitlines() if ln.startswith(OLD)] == old_lines
    assert series.read_bytes() == _csv_bytes(after)
    export.write_bytes(_export_csv([_export_row(20981, Denom=0)]))
    with pytest.raises(SystemExit, match="row 2"):
        mod.build(export, NEW)
    ncreif.clear_store_cache()


def test_the_page_has_the_ncreif_section(client):
    html = client.get("/assumptions").text
    for text in ('id="ncreif"', "NCREIF series", "Download NCREIF series (Excel)", 'href="/api/ncreif/series.xlsx"',
                 "Check upload", "Save upload", '<script src="/static/ncreif_series.js"></script>'):
        assert text in html, text
    js = client.get("/static/ncreif_series.js")
    assert js.status_code == 200 and "/api/ncreif/upload" in js.text and "dry_run" in js.text


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
            out.update(f"{node.module}.{a.name}" for a in node.names)
    return out


def test_only_the_web_upload_route_reaches_the_upload():
    """Batch runs, the CLI, the engine, ingest and the builder scripts never import the upload module or call a save:
    the one caller is ``avm/web/ncreif_series_api.py``, whose only write route is ``POST /api/ncreif/upload``."""
    callers = []
    for path in sorted((REPO / "avm").rglob("*.py")) + sorted((REPO / "scripts").glob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel == "avm/reference/ncreif_upload.py":
            continue
        text = path.read_text()
        if "avm.reference.ncreif_upload" in _imports(path) or "ncreif_upload" in text or "save_upload" in text:
            callers.append(rel)
    assert callers == ["avm/web/ncreif_series_api.py"]
    api = (REPO / "avm" / "web" / "ncreif_series_api.py").read_text()
    assert api.count("@app.post(") == 1 and "@app.put(" not in api and "@app.delete(" not in api
    assert api.count("save_upload") == 1  # called from the POST route only, and only when dry_run is false
    for layer in ("cli", "engine", "ingest", "validation", "reporting", "ai", "store", "monitor", "calibration"):
        for path in (REPO / "avm" / layer).rglob("*.py"):
            assert "avm.web" not in {i if i == "avm.web" else i[:7] for i in _imports(path)}, path


def test_a_batch_run_never_writes_the_series(series, data_root, monkeypatch):
    """Resolving a series (what a batch run does) reads the stored file and calls neither the check nor the save."""
    def boom(*a, **kw):
        raise AssertionError("the upload was called outside the web route")

    monkeypatch.setattr(nu, "save_upload", boom)
    monkeypatch.setattr(nu, "check_upload", boom)
    monkeypatch.setattr("avm.reference.ncreif_series_io.write_series", boom)
    before = series.read_bytes()
    module = SimpleNamespace(ncreif_type="Office", ncreif_subtype=None)
    got = ncreif.series_for(module, None, 20981, 20984, NEW, Config(), store=ncreif.default_store(data_root))
    assert got.quarters == QUARTERS and series.read_bytes() == before and _uploads(data_root) == []
