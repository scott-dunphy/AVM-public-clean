"""NCREIF builder guards (review 2026-11-25): a response without rows is an error, a short or empty crosswalk is refused,
writes are atomic, and the value benchmark has a coverage gate.  Fake transport only; no network."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import build_ncreif_market as bm  # noqa: E402
import build_ncreif_value_benchmark as bvb  # noqa: E402
import ncreif_api as na  # noqa: E402

from avm.reference import value_benchmark as vb  # noqa: E402


def _login_then(body):
    def transport(path, _body, _token):
        if path == "/Login/Login":
            return {"message": "token"}
        return body

    return transport


# ---------------------------------------------------------------- query response shape


def test_a_query_response_without_rows_is_an_error_not_an_empty_result():
    api = na.NcreifApi("e", "p", pause=0, transport=_login_then({"error": "bad body"}), sleep=lambda s: None)
    with pytest.raises(na.NcreifError, match="no rows list"):
        api.query("COUNT(MV) AS n", "[NPI_Plus]=1", "[CBSA]")


def test_an_empty_rows_list_is_an_empty_result():
    api = na.NcreifApi("e", "p", pause=0, transport=_login_then({"rows": []}), sleep=lambda s: None)
    assert api.query("COUNT(MV) AS n", "[NPI_Plus]=1", "[CBSA]") == []


def test_the_market_builder_refuses_a_response_without_rows(monkeypatch):
    api = bm.Api.__new__(bm.Api)
    api.token = "t"
    monkeypatch.setattr(bm.Api, "_post", lambda self, path, body, token=None: {"oops": 1})
    monkeypatch.setattr(bm.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="no rows list"):
        api.query("COUNT(MV) AS n", "[NPI_Plus]=1", "[CBSA]")


# ---------------------------------------------------------------- crosswalk gate and atomic writes


def test_an_empty_crosswalk_is_refused():
    with pytest.raises(RuntimeError, match="no CBSAs"):
        bm.check_crosswalk([], 400, allow_partial=False)


def test_a_much_smaller_crosswalk_is_refused_unless_allowed():
    short = [{"cbsa_code": str(i)} for i in range(50)]
    with pytest.raises(RuntimeError, match="fewer than"):
        bm.check_crosswalk(short, 100, allow_partial=False)
    bm.check_crosswalk(short, 100, allow_partial=True)  # accepted with --allow-partial


def test_a_crosswalk_close_to_the_one_on_file_is_accepted():
    bm.check_crosswalk([{"cbsa_code": str(i)} for i in range(95)], 100, allow_partial=False)
    bm.check_crosswalk([{"cbsa_code": "1"}], 0, allow_partial=False)  # nothing on file to compare with


def test_write_atomic_keeps_the_old_file_when_the_write_fails(tmp_path):
    target = tmp_path / "geo" / "cbsa_ncreif.csv"
    bm.write_atomic(target, lambda fh: fh.write("old\n"))
    assert target.read_text() == "old\n"

    def boom(fh):
        fh.write("partial")
        raise OSError("disk full")

    with pytest.raises(OSError):
        bm.write_atomic(target, boom)
    assert target.read_text() == "old\n"


def test_main_writes_nothing_when_the_crosswalk_query_returns_no_rows(tmp_path, monkeypatch):
    """The fetched crosswalk is empty: the on-file crosswalk is untouched and no series is written."""

    class EmptyApi:
        def __init__(self, email, password):
            pass

        def query(self, select, where, group):
            return []

    data = tmp_path / "avm_data"
    xw = data / "reference" / "geo" / "cbsa_ncreif.csv"
    xw.parent.mkdir(parents=True)
    xw.write_text("cbsa_code,cbsa_vintage,ncreif_cbsa_or_div,ncreif_division,ncreif_region,state\n"
                  "35620,2020,35620,Mid Atlantic,Northeast,NY\n")
    before = xw.read_text()
    monkeypatch.setattr(bm, "Api", EmptyApi)
    monkeypatch.setenv("NCREIF_EMAIL", "x@example.invalid")
    monkeypatch.setenv("NCREIF_PASSWORD", "not-a-real-password")
    with pytest.raises(RuntimeError, match="no CBSAs"):
        bm.main(["--vintage", "2026Q3", "--data-root", str(data)])
    assert xw.read_text() == before
    assert not (data / "reference" / "ncreif").exists()


# ---------------------------------------------------------------- value benchmark coverage gate


def _cell(geo_code: str):
    return vb.CellRow(basis=vb.BASIS_SF, property_type="Office", property_subtype="", geo_level=vb.GEO_CBSA,
                      geo_code=geo_code, cbsa_vintage=vb.CBSA_VINTAGE_2020, age_band=vb.AGE_ALL, yyyyq=20263,
                      prop_count=5, sum_mv=1.0, sum_qty=1.0, mean=1.0, sd=0.1, ln_mean=0.0, ln_sd=0.1)


def test_a_pull_with_no_cells_is_refused_even_with_allow_partial():
    with pytest.raises(RuntimeError, match="no cells"):
        bvb.check_coverage([], {"masked_share_cbsa_sf_types": None}, allow_partial=True)


def test_a_pull_with_too_many_masked_cells_is_refused_unless_allowed():
    stats = {"masked_share_cbsa_sf_types": bvb.MAX_MASKED_SHARE + 0.1}
    with pytest.raises(RuntimeError, match="absent"):
        bvb.check_coverage([_cell("1")], stats, allow_partial=False)
    bvb.check_coverage([_cell("1")], stats, allow_partial=True)


def test_a_pull_within_the_coverage_limit_or_without_a_crosswalk_is_stored():
    bvb.check_coverage([_cell("1")], {"masked_share_cbsa_sf_types": bvb.MAX_MASKED_SHARE}, allow_partial=False)
    bvb.check_coverage([_cell("1")], {"masked_share_cbsa_sf_types": None}, allow_partial=False)
