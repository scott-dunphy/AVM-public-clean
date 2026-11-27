"""Value benchmark builder and the shared NCREIF client, on a fake transport (no network).

The fake API returns canned rows keyed by the GROUP BY string; the query-shape rules from the ncreif-query-tool skill are
checked on every generated query.
"""

from __future__ import annotations

import csv
import re
import sys
import urllib.error
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import build_ncreif_value_benchmark as bld  # noqa: E402
import ncreif_api as na  # noqa: E402

from avm.reference import value_benchmark as vb  # noqa: E402

LAST = 20263
WINDOW = (20254, 20263)


# ---------------------------------------------------------------- query plan and shape rules


def test_plan_is_128_queries_over_the_last_four_quarters():
    specs = bld.plan_queries(LAST)
    assert len(specs) == 128
    assert bld.window(LAST) == WINDOW
    assert {s.basis for s in specs} == {vb.BASIS_SF, vb.BASIS_UNIT}
    assert {s.geo_level for s in specs} == set(vb.GEO_LEVELS)
    assert {s.age_band for s in specs} == set(bld.BANDS) and len(bld.BANDS) == 8


def test_every_group_by_is_non_empty_and_its_fields_are_bracketed_in_where():
    for s in bld.plan_queries(LAST):
        assert s.group.strip()
        for field in re.findall(r"\[(\w+)\]", s.group):
            # a grouped field that appears in WHERE must be bracketing there (the skill's 500 rule); a field
            # that is only grouped needs nothing
            bare = re.sub(r"\[" + field + r"\]", "", s.where)
            assert not re.search(r"(?<![\[\w])" + field + r"(?![\w\]])", bare), (field, s.where)
        assert "[YYYYQ]>=20254" in s.where and "[YYYYQ]<=20263" in s.where
        assert "[NPI_Plus]=1" in s.where


def test_full_type_names_and_no_unbracketed_grouped_field():
    for s in bld.plan_queries(LAST):
        assert "Self-Storage" not in s.where
        assert "PropertyType=" not in s.where.replace("[PropertyType]=", "")


def test_bands_are_where_clauses_and_all_ages_has_no_year_filter():
    specs = bld.plan_queries(LAST)
    all_ages = [s for s in specs if s.age_band == vb.AGE_ALL]
    assert all_ages and all("YrBuilt" not in s.where for s in all_ages)
    band = [s for s in specs if s.age_band == "1980_1999" and s.basis == vb.BASIS_SF][0]
    assert "[YrBuilt]>=1980 AND [YrBuilt]<2000" in band.where
    assert "[YrBuilt]>1800" in [s for s in specs if s.age_band == "pre1980"][0].where


def test_per_unit_queries_are_residential_and_seniors_only_with_the_unit_guard():
    for s in (x for x in bld.plan_queries(LAST) if x.basis == vb.BASIS_UNIT):
        assert "([PropertyType]='Residential' OR [PropertyType]='Seniors Housing')" in s.where
        assert "[Units]>0" in s.where and "MV/[Units]>=5000" in s.where and "MV/[Units]<=2000000" in s.where
        assert "SUM(Units)" in s.select and "AVG(LOG(MV/[Units]))" in s.select
    for s in (x for x in bld.plan_queries(LAST) if x.basis == vb.BASIS_SF):
        assert "[SqFt]>0" in s.where and "MV/[SqFt]>=5" in s.where and "MV/[SqFt]<=5000" in s.where
        assert "SUM(SqFt)" in s.select


def test_geography_fields_and_subtype_filter():
    specs = bld.plan_queries(LAST)
    cbsa = [s for s in specs if s.geo_level == vb.GEO_CBSA and s.dimension == "subtype"][0]
    assert "[CBSA] IS NOT NULL" in cbsa.where and "[PropertySubType] IS NOT NULL" in cbsa.where
    assert cbsa.group == "[YYYYQ],[PropertyType],[PropertySubType],[CBSA]"
    nat = [s for s in specs if s.geo_level == vb.GEO_NATIONAL and s.dimension == "type"][0]
    assert nat.group == "[YYYYQ],[PropertyType]"


def test_dry_run_prints_the_plan_without_the_network(capsys, monkeypatch):
    monkeypatch.setattr(na, "urllib", None)  # any network call would fail loudly
    assert bld.main(["--last-quarter", str(LAST), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "128 queries" in out and "2026Q3" in out


# ---------------------------------------------------------------- parsing (masked cells absent)


def _row(**kw):
    base = {"YYYYQ": "20263", "PropertyType": "Office", "n": "25", "sum_mv": "1000000", "sum_qty": "50000",
            "mean_q": "300.5", "sd_q": "120.25", "ln_mean": "5.6", "ln_sd": "0.45"}
    base.update(kw)
    return base


def test_parse_rows_keeps_what_ncreif_returns_and_drops_masked_or_stray_rows():
    spec = next(s for s in bld.plan_queries(LAST) if s.basis == vb.BASIS_SF and s.geo_level == vb.GEO_CBSA
                and s.dimension == "subtype" and s.age_band == vb.AGE_ALL)
    rows = [_row(PropertySubType="Office: Suburban", CBSA="31084"),
            _row(PropertySubType="Industrial: Warehouse", CBSA="31084"),  # stray: subtype of another type
            _row(PropertySubType="Office: Urban", CBSA="")]  # no CBSA code
    cells = bld.parse_rows(spec, rows)
    assert len(cells) == 1
    c = cells[0]
    assert (c.basis, c.property_type, c.property_subtype, c.geo_level, c.geo_code) == (
        "sf", "Office", "Office: Suburban", "cbsa", "31084")
    assert (c.cbsa_vintage, c.age_band, c.yyyyq, c.prop_count) == ("2020", "all", 20263, 25)
    assert (c.sum_mv, c.sum_qty, c.mean, c.sd, c.ln_mean, c.ln_sd) == (1000000.0, 50000.0, 300.5, 120.25, 5.6, 0.45)


def test_national_cell_has_geo_code_us_and_no_cbsa_vintage():
    spec = next(s for s in bld.plan_queries(LAST) if s.geo_level == vb.GEO_NATIONAL and s.dimension == "type"
                and s.basis == vb.BASIS_SF and s.age_band == "pre2000")
    c = bld.parse_rows(spec, [_row()])[0]
    assert c.geo_code == vb.NATIONAL_CODE and c.cbsa_vintage == "" and c.age_band == "pre2000"
    assert c.property_subtype == ""


class FakeApi:
    """Canned rows keyed by GROUP BY; any other group returns no rows (masked)."""

    def __init__(self, by_group: dict[str, list[dict]]):
        self.by_group = by_group
        self.calls: list[tuple[str, str, str]] = []
        self.query_count = 0
        self.relogin_count = 0

    def query(self, select, where, group):
        self.calls.append((select, where, group))
        self.query_count += 1
        return self.by_group.get(group, [])


def test_run_makes_one_query_per_spec_and_keeps_masked_cells_absent():
    specs = bld.plan_queries(LAST)
    national_type = "[YYYYQ],[PropertyType]"
    fake = FakeApi({national_type: [_row(), _row(PropertyType="Retail", n="40")]})
    cells = bld.run(fake, specs, log=lambda *_: None)
    assert len(fake.calls) == 128
    # the national type group is asked once per basis x band (sf and unit both ask it; unit rows are filtered out
    # by the unit WHERE, so the fake returns the same rows for both; the test keeps only the sf ones)
    sf_national = [c for c in cells if c.geo_level == vb.GEO_NATIONAL and c.basis == vb.BASIS_SF]
    assert sf_national and {c.property_type for c in sf_national} == {"Office", "Retail"}
    assert all(c.geo_code == vb.NATIONAL_CODE for c in cells if c.geo_level == vb.GEO_NATIONAL)
    # a CBSA group the fake does not hold yields nothing: masked
    assert not [c for c in cells if c.geo_level == vb.GEO_CBSA]


def test_coverage_share_uses_the_crosswalk_list(tmp_path):
    cells = [vb.CellRow("sf", t, "", "cbsa", "31084", "2020", vb.AGE_ALL, LAST, 30, 1e6, 3e4, 300.0, 100.0, 5.5, 0.4)
             for t in ("Industrial", "Office")]
    stats = bld.coverage_stats(cells, LAST, ["31084", "99999"])
    # expected: 2 CBSAs x 4 SF types = 8; present: 31084 Industrial and Office = 2; absent 6 of 8 -> 0.75
    assert stats["expected_cbsa_sf_type_cells"] == 8 and stats["present_cbsa_sf_type_cells"] == 2
    assert stats["masked_share_cbsa_sf_types"] == pytest.approx(0.75)
    assert bld.coverage_stats(cells, LAST, None)["masked_share_cbsa_sf_types"] is None


def test_crosswalk_read_and_missing(tmp_path):
    ref = tmp_path / "reference" / "geo"
    ref.mkdir(parents=True)
    with (ref / "cbsa_ncreif.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["cbsa_code", "cbsa_vintage", "ncreif_cbsa_or_div", "ncreif_division", "ncreif_region", "state"])
        w.writerow(["31084", "2020", "31084", "PA", "E", "CA"])
        w.writerow(["31084", "2020", "31084", "PA", "E", "CA"])
    assert bld.read_crosswalk_cbsas(str(tmp_path)) == ["31084"]
    assert bld.read_crosswalk_cbsas(str(tmp_path / "nowhere")) is None


def test_build_writes_an_immutable_vintage_and_a_second_build_is_a_no_op(tmp_path):
    spec = next(s for s in bld.plan_queries(LAST) if s.basis == vb.BASIS_SF and s.geo_level == vb.GEO_NATIONAL
                and s.dimension == "type" and s.age_band == vb.AGE_ALL)
    cells = bld.parse_rows(spec, [_row(), _row(PropertyType="Retail", n="40")])
    stats = bld.coverage_stats(cells, LAST, None)
    extra = bld.meta_extra(LAST, {"queries": 128, "relogins": 0}, stats)
    m1 = vb.store(tmp_path, "2026Q3", cells, built_at="t", source=bld.SOURCE, extra=extra)
    assert m1.extra["query_count"] == 128 and m1.extra["as_of_quarter"] == LAST
    assert m1.extra["window_quarters"] == [20254, 20263] and m1.extra["data_type_id"] == 3
    m2 = vb.store(tmp_path, "2026Q3", list(reversed(cells)), built_at="t2", source=bld.SOURCE, extra=extra)
    assert m2.sha256 == m1.sha256
    assert vb.load(tmp_path, "2026Q3") is not None
    # the vintage carries no credentials: only the field names, guards and counts
    text = (tmp_path / "2026Q3.meta.json").read_text()
    assert "password" not in text.lower() and "email" not in text.lower()


# ---------------------------------------------------------------- the shared client (plan 2.4, skill rules)


class Clock:
    def __init__(self):
        self.t = 0.0
        self.sleeps: list[float] = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid", code, "x", {}, None)


def make_transport(script):
    """script: list of responses or exceptions, consumed in order; every call is recorded."""
    calls = []

    def transport(path, body, token):
        calls.append((path, token))
        item = script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    transport.calls = calls
    return transport


def test_client_logs_in_once_then_queries_and_sleeps_after_each_query():
    clk = Clock()
    tr = make_transport([{"message": "tok-1"}, {"rows": []}])
    api = na.NcreifApi("e", "p", transport=tr, clock=clk, sleep=clk.sleep, pause=8.0)
    assert api.query("COUNT(MV) AS n", "[NPI_Plus]=1", "[YYYYQ]") == []
    assert [c[0] for c in tr.calls] == ["/Login/Login", "/QT_V2/ExecuteQuery"]
    assert tr.calls[1][1] == "tok-1" and clk.sleeps == [8.0]


def test_client_refreshes_the_token_before_twenty_minutes():
    clk = Clock()
    tr = make_transport([{"message": "t1"}, {"rows": []}, {"message": "t2"}, {"rows": []}])
    api = na.NcreifApi("e", "p", transport=tr, clock=clk, sleep=clk.sleep, pause=0.0)
    api.query("S", "W", "G")
    clk.t += 19 * 60 + 1
    api.query("S", "W", "G")
    assert [c[0] for c in tr.calls] == ["/Login/Login", "/QT_V2/ExecuteQuery", "/Login/Login", "/QT_V2/ExecuteQuery"]
    assert tr.calls[3][1] == "t2" and api.relogin_count == 1


def test_client_relogins_on_401_and_retries_the_query_once():
    clk = Clock()
    tr = make_transport([{"message": "t1"}, _http(401), {"message": "t2"}, {"rows": [{"fields": [
        {"name": "n", "value": "7"}]}]}])
    api = na.NcreifApi("e", "p", transport=tr, clock=clk, sleep=clk.sleep, pause=0.0)
    rows = api.query("S", "W", "G")
    assert rows == [{"n": "7"}] and api.relogin_count == 1 and tr.calls[-1][1] == "t2"


def test_client_refuses_a_token_that_is_rejected_twice():
    clk = Clock()
    tr = make_transport([{"message": "t1"}, _http(401), {"message": "t2"}, _http(401)])
    api = na.NcreifApi("e", "p", transport=tr, clock=clk, sleep=clk.sleep, pause=0.0)
    with pytest.raises(na.NcreifAuthError):
        api.query("S", "W", "G")


def test_client_500_is_a_query_shape_error_with_no_retry():
    clk = Clock()
    tr = make_transport([{"message": "t1"}, _http(500)])
    api = na.NcreifApi("e", "p", transport=tr, clock=clk, sleep=clk.sleep, pause=0.0)
    with pytest.raises(na.QueryRejected):
        api.query("S", "W", "G")
    assert [c[0] for c in tr.calls] == ["/Login/Login", "/QT_V2/ExecuteQuery"]  # not retried


def test_client_refuses_an_empty_group_before_any_network_call():
    tr = make_transport([{"message": "t1"}])
    api = na.NcreifApi("e", "p", transport=tr, clock=Clock(), sleep=lambda s: None, pause=0.0)
    with pytest.raises(na.QueryRejected):
        api.query("S", "W", "  ")
    assert len(tr.calls) == 1  # only the login


def test_client_never_shows_the_password_or_token_in_its_repr():
    tr = make_transport([{"message": "SECRET-TOKEN"}, {"rows": []}])
    api = na.NcreifApi("me@example.invalid", "SECRET-PASSWORD", transport=tr, clock=Clock(), sleep=lambda s: None,
                       pause=0.0)
    api.query("S", "W", "G")
    assert "SECRET" not in repr(api) and "example.invalid" not in repr(api)


def test_credentials_from_env_and_file(tmp_path, monkeypatch):
    monkeypatch.setenv("NCREIF_EMAIL", "a@b.invalid")
    monkeypatch.setenv("NCREIF_PASSWORD", "pw")
    assert na.load_credentials() == ("a@b.invalid", "pw")
    monkeypatch.delenv("NCREIF_EMAIL")
    monkeypatch.delenv("NCREIF_PASSWORD")
    f = tmp_path / "creds.json"
    f.write_text('{"email": "x@y.invalid", "password": "p2"}')
    assert na.load_credentials(f) == ("x@y.invalid", "p2")
    with pytest.raises(na.NcreifError):
        na.load_credentials(tmp_path / "missing.json")
