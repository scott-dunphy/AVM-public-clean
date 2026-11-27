"""Rent growth index: vintages, the chain, and the growth factor (docs/MARKET_RENT_PLAN.md 3.4 and 3.5).

Expected values are derived by hand in the comments (quarter day counts, pro-rating by days, compounding), not by
calling the code under test.  Quarter day counts: Q1 2024 = 91 (leap year), Q2 = 91, Q3 = 92, Q4 = 92; 2025 Q1 = 90,
Q2 = 91, Q3 = 92, Q4 = 92; 2026 Q1 = 90.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from avm.reference import rent_index as ri

NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)
OFFICE, MF = "office", "multifamily"
CBSA = "12060"  # Atlanta, used as the example CBSA


def row(ptype: str, q: int, g: float, *, code: str = CBSA, source: str = ri.UPLOAD_SOURCE,
        level: str = ri.GEO_CBSA) -> ri.RentGrowthRow:
    return ri.RentGrowthRow(property_type=ptype, geo_level=level, geo_code=code, cbsa_name=None, quarter=q,
                            rent_growth=g, source=source)


def vintage(rows: list[ri.RentGrowthRow], label: str = "2026Q4") -> ri.RentIndexVintage:
    meta = ri.VintageMeta(vintage=label, sha256="0" * 64, rows=len(rows), first_quarter=min(r.quarter for r in rows),
                          last_quarter=max(r.quarter for r in rows), source="test", upload_name=None,
                          upload_sha256=None, imported_at="2026-11-25T09:00:00")
    return ri.RentIndexVintage.from_rows(meta, tuple(rows))


def _next(q: int) -> int:
    y, k = divmod(q, 10)
    return (y + 1) * 10 + 1 if k == 4 else y * 10 + k + 1


def series(ptype: str, first: int, growths: list[float], **kw) -> list[ri.RentGrowthRow]:
    out, q = [], first
    for g in growths:
        out.append(row(ptype, q, g, **kw))
        q = _next(q)
    return out


# ---------------------------------------------------------------- growth factor, by hand


def test_whole_quarters_compound_one_for_one():
    # 2024Q1..2026Q1 at 1% a quarter: nine whole quarters, window 2024-01-01 .. 2026-04-01 (exclusive).
    v = vintage(series(OFFICE, 20241, [0.01] * 9))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 1), date(2026, 4, 1))
    assert g.factor == round(1.01 ** 9, 6) == 1.093685
    assert g.first_quarter == 20241 and g.last_quarter == 20261 and g.extended_quarters == 0
    assert g.source == "upload" and g.level == "cbsa"
    assert g.warnings == () and g.skipped_cuts == ()


def test_start_quarter_is_pro_rated_by_days():
    # d0 = 2024-01-16. Q1 2024 has 91 days; inside the window: 16 Jan .. 31 Mar = 76 days (Apr 1 - Jan 16).
    # Full quarters 2024Q2..2024Q4 (3), 2025 (4), 2026Q1 (1) = 8.  Exponent 8 + 76/91.
    v = vintage(series(OFFICE, 20241, [0.01] * 9))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 16), date(2026, 4, 1))
    assert g.factor_exact == pytest.approx(1.01 ** (8 + 76 / 91), rel=1e-12)
    assert g.factor == round(1.01 ** (8 + 76 / 91), 6)


def test_window_inside_one_quarter():
    # 2024-01-01 .. 2024-02-15: 31 + 14 = 45 days of Q1 2024 (91 days).  Exponent 45/91 on 1.01.
    v = vintage(series(OFFICE, 20241, [0.01]))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 1), date(2024, 2, 15))
    assert g.factor_exact == pytest.approx(1.01 ** (45 / 91), rel=1e-12)
    assert g.first_quarter == 20241 and g.last_quarter == 20241


def test_end_quarter_is_pro_rated_by_days():
    # 2024-01-01 .. 2024-05-16 (exclusive): Q1 is whole (weight 1). Q2 2024 has 91 days; inside the window are
    # 1 Apr .. 15 May = 30 + 15 = 45 days.  Weight 45/91 on 1.02.
    v = vintage(series(OFFICE, 20241, [0.01, 0.02]))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 1), date(2024, 5, 16))
    assert g.factor_exact == pytest.approx(1.01 ** 1 * 1.02 ** (45 / 91), rel=1e-12)
    assert g.last_quarter == 20242


def test_extension_past_the_series_end_uses_year_one_rate_by_days():
    # Series 2025Q1..2025Q4 at 0.5% a quarter. Window 2025-01-01 .. 2026-07-01.
    # Product: four whole quarters, 1.005^4.  Series ends 2025-12-31; extension 2026-01-01 .. 2026-06-30 = 181 days.
    # Extension rate 3% a year: 1.03^(181/365.25).  Extended quarters 2026Q1 and 2026Q2 = 2 (at the limit: no warning).
    v = vintage(series(OFFICE, 20251, [0.005] * 4))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2025, 1, 1), date(2026, 7, 1), extension_rate=0.03)
    assert g.factor_exact == pytest.approx(1.005 ** 4 * 1.03 ** (181 / 365.25), rel=1e-12)
    assert g.extended_quarters == 2
    assert g.extension_months == pytest.approx(181 * 12 / 365.25)
    assert g.series_last_quarter == 20254 and g.last_quarter == 20254
    assert not any("extended" in w for w in g.warnings)


def test_extension_longer_than_two_quarters_warns_but_is_used():
    v = vintage(series(OFFICE, 20251, [0.005] * 4))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2025, 1, 1), date(2026, 10, 1), extension_rate=0.03)
    assert g.extended_quarters == 3  # 2026Q1, Q2, Q3
    assert g.factor is not None
    assert any("3 quarter(s) extended" in w and "limit 2" in w for w in g.warnings)


def test_no_extension_rate_means_the_cut_cannot_reach_the_window():
    v = vintage(series(OFFICE, 20251, [0.005] * 4))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2025, 1, 1), date(2026, 7, 1))
    assert g.factor is None
    assert any("no extension rate" in s for s in g.skipped_cuts + g.warnings)


def test_series_starting_after_the_date_of_value_is_skipped_and_named():
    # The window starts in 2025Q1; the uploaded series starts 2025Q2, so 2025Q1 is missing: the cut is skipped.
    v = vintage(series(OFFICE, 20252, [0.01] * 4))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2025, 1, 15), date(2025, 12, 1))
    assert g.factor is None
    assert g.skipped_cuts == ("uploaded CBSA 12060",)
    assert any("missing from 2025Q1" in w for w in g.warnings)


def test_zero_length_window_is_exactly_one():
    g = ri.growth_factor(None, OFFICE, CBSA, date(2025, 5, 5), date(2025, 5, 5))
    assert g.factor == 1.0 and g.source is None and g.hash_payload()["factor"] == 1.0


def test_end_before_start_is_refused():
    with pytest.raises(ValueError, match="before d0"):
        ri.growth_factor(None, OFFICE, CBSA, date(2026, 1, 2), date(2026, 1, 1))


def test_a_gap_inside_the_window_skips_the_cut_and_names_the_missing_quarter():
    # 2024Q1, Q2 and Q4 are published; Q3 is not. The window 2024-01-01 .. 2025-01-01 needs all four: no factor.
    rows = series(OFFICE, 20241, [0.01, 0.01]) + series(OFFICE, 20244, [0.01])
    g = ri.growth_factor(vintage(rows), OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    assert g.factor is None and g.factor_exact is None
    assert any("2024Q3" in w and "missing" in w for w in g.warnings)
    assert g.skipped_cuts == ("uploaded CBSA 12060",)


def test_no_vintage_on_file_gives_no_factor_with_a_warning():
    g = ri.growth_factor(None, OFFICE, CBSA, date(2025, 1, 1), date(2026, 1, 1))
    assert g.factor is None and g.vintage is None
    assert any("no rent index vintage" in w for w in g.warnings)


def test_factor_outside_the_band_is_used_with_a_warning():
    # 2024Q1..2026Q1 (nine whole quarters) at 10%: 1.1^9 = 2.357948 is above the band top of 2.00.
    v = vintage(series(OFFICE, 20241, [0.10] * 10))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 1), date(2026, 4, 1))
    assert g.factor == round(1.1 ** 9, 6) == 2.357948
    assert any("outside the band" in w for w in g.warnings)


def test_hash_payload_is_the_plan_set_and_leaves_out_the_vintage():
    v = vintage(series(OFFICE, 20241, [0.01] * 9), label="2026Q4")
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 1, 16), date(2026, 4, 1))
    assert g.hash_payload() == {"factor": round(1.01 ** (8 + 76 / 91), 6), "cut": "uploaded CBSA 12060",
                                "last_quarter": 20261, "extended_quarters": 0}


# ---------------------------------------------------------------- the chain


def test_no_series_for_the_type_gives_no_factor_and_says_so():
    g = ri.growth_factor(vintage(series(MF, 20241, [0.01] * 4)), OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    assert g.factor is None and g.source is None
    assert any("no uploaded rent growth series covers office" in w for w in g.warnings)


def test_series_of_another_type_is_not_used():
    g = ri.growth_factor(vintage(series(MF, 20241, [0.01] * 4)), OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    assert g.factor is None


# ---------------------------------------------------------------- vintages: store, pin, immutability


def _rows_for(growth: float) -> list[ri.RentGrowthRow]:
    return series(OFFICE, 20241, [growth] * 4)


def test_store_then_load_round_trips_and_checks_the_sha(tmp_path):
    meta = ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name="x.xlsx",
                    upload_bytes=b"PKfake", imported_at=NOW)
    assert meta.rows == 4 and meta.first_quarter == 20241 and meta.last_quarter == 20244
    v = ri.load_vintage(tmp_path)
    assert v is not None and v.meta.vintage == "2026Q4" and len(v.rows) == 4
    assert v.rows[0].rent_growth == 0.01 and v.meta.source == "CoStar"
    assert (ri.vintage_dir(tmp_path) / "2026Q4.upload.xlsx").read_bytes() == b"PKfake"
    # tamper with the stored file: the load refuses it rather than using changed numbers
    path = ri.vintage_dir(tmp_path) / "2026Q4.csv"
    path.write_text(path.read_text().replace("0.01", "0.02"))
    ri._load_cached.cache_clear()
    with pytest.raises(ri.RentIndexError, match="sha mismatch"):
        ri.load_vintage(tmp_path)


def test_the_same_rows_again_are_a_no_op(tmp_path):
    a = ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
                 imported_at=NOW)
    b = ri.store(tmp_path, "2026Q4", list(reversed(_rows_for(0.01))), source="CoStar", upload_name="again.csv",
                 upload_bytes=b"a,b", imported_at=datetime(2027, 1, 1, tzinfo=UTC))
    assert a.sha256 == b.sha256 and a.imported_at == b.imported_at  # the first write stands


def test_different_rows_under_the_same_label_are_refused(tmp_path):
    ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
             imported_at=NOW)
    with pytest.raises(ri.RentIndexConflict, match="immutable"):
        ri.store(tmp_path, "2026Q4", _rows_for(0.02), source="CoStar", upload_name=None, upload_bytes=None,
                 imported_at=NOW)


def test_a_vintage_label_must_be_a_quarter(tmp_path):
    with pytest.raises(ri.RentIndexError, match="not a quarter label"):
        ri.store(tmp_path, "Q4 2026", _rows_for(0.01), source="x", upload_name=None, upload_bytes=None,
                 imported_at=NOW)


def test_duplicate_quarter_in_one_series_is_refused(tmp_path):
    rows = _rows_for(0.01) + _rows_for(0.02)
    with pytest.raises(ri.RentIndexError, match="duplicate"):
        ri.store(tmp_path, "2026Q4", rows, source="x", upload_name=None, upload_bytes=None, imported_at=NOW)


def test_latest_is_the_newest_label_and_a_pin_reads_the_older_vintage(tmp_path):
    ri.store(tmp_path, "2026Q3", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
             imported_at=NOW)
    ri.store(tmp_path, "2026Q4", _rows_for(0.02), source="CoStar", upload_name=None, upload_bytes=None,
             imported_at=NOW)
    assert ri.latest_vintage(tmp_path) == "2026Q4"
    latest = ri.load_vintage(tmp_path)
    pinned = ri.load_vintage(tmp_path, "2026Q3")
    assert latest.meta.vintage == "2026Q4" and pinned.meta.vintage == "2026Q3"
    g_latest = ri.growth_factor(latest, OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    g_pinned = ri.growth_factor(pinned, OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    assert g_latest.factor == round(1.02 ** 4, 6) and g_pinned.factor == round(1.01 ** 4, 6)
    assert g_latest.vintage == "2026Q4" and g_pinned.vintage == "2026Q3"


def test_a_pinned_vintage_that_is_not_on_file_is_an_error_not_a_fallback(tmp_path):
    ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
             imported_at=NOW)
    with pytest.raises(ri.RentIndexError, match="2026Q1 is not on file"):
        ri.load_vintage(tmp_path, "2026Q1")


def test_no_vintage_on_file_loads_none(tmp_path):
    assert ri.load_vintage(tmp_path) is None and ri.list_vintages(tmp_path) == []


def test_the_vintage_label_does_not_change_the_hash_payload_for_the_same_series(tmp_path):
    g1 = ri.growth_factor(vintage(_rows_for(0.01), "2026Q3"), OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    g2 = ri.growth_factor(vintage(_rows_for(0.01), "2026Q4"), OFFICE, CBSA, date(2024, 1, 1), date(2025, 1, 1))
    assert g1.hash_payload() == g2.hash_payload() and g1.vintage != g2.vintage



def test_pro_rating_with_a_different_rate_in_every_quarter_and_both_ends_partial():
    # Rates 1%, 2%, 3%, 4% for 2024Q1..Q4.  Window 2024-02-10 (inclusive) .. 2024-11-20 (exclusive).
    # Q1 2024 (91 days): 10 Feb .. 31 Mar is 20 days of February from the 10th to 1 Mar, plus 31 days of March: 51 days.
    # Q2 (91 days): whole, weight 1.  Q3 (92 days): whole, weight 1.
    # Q4 2024 (92 days): 1 Oct .. 19 Nov is 31 + 19 = 50 days.  No extension: the series ends in Q4 2024.
    v = vintage(series(OFFICE, 20241, [0.01, 0.02, 0.03, 0.04]))
    g = ri.growth_factor(v, OFFICE, CBSA, date(2024, 2, 10), date(2024, 11, 20))
    expected = (1.01 ** (51 / 91)) * (1.02 ** 1) * (1.03 ** 1) * (1.04 ** (50 / 92))
    assert g.factor_exact == pytest.approx(expected, rel=1e-12)
    assert g.factor == round(expected, 6)
    assert (g.first_quarter, g.last_quarter, g.extended_quarters) == (20241, 20244, 0)


def test_a_vintage_with_no_rows_is_refused(tmp_path):
    with pytest.raises(ri.RentIndexError, match="the vintage has no rows"):
        ri.store(tmp_path, "2026Q4", [], source="x", upload_name=None, upload_bytes=None, imported_at=NOW)


def test_editor_and_reason_are_recorded_in_the_sidecar_and_do_not_change_the_sha(tmp_path):
    a = ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
                 imported_at=NOW, editor="scott", reason="Q4 pull")
    assert (a.editor, a.reason) == ("scott", "Q4 pull")
    back = ri.load_meta(tmp_path, "2026Q4")
    assert (back.editor, back.reason) == ("scott", "Q4 pull")
    b = ri.store(tmp_path, "2026Q4", _rows_for(0.01), source="CoStar", upload_name=None, upload_bytes=None,
                 imported_at=NOW, editor="someone else", reason="again")
    assert b.sha256 == a.sha256 and b.editor == "scott"  # the first write stands


@pytest.mark.parametrize("text, message", [
    ("a,b,c,d,e,f,g\n", "the stored vintage header is not"),
    ("property_type,geo_level,geo_code,cbsa_name,quarter,rent_growth,source\n"
     "office,zip,12060,,20241,0.01,upload\n", "stored line 2: bad growth or geo_level 'zip'"),
    ("property_type,geo_level,geo_code,cbsa_name,quarter,rent_growth,source\n"
     "office,cbsa,12060,,20245,0.01,upload\n", "stored line 2: bad quarter 20245"),
    ("property_type,geo_level,geo_code,cbsa_name,quarter,rent_growth,source\n"
     "office,cbsa,12060,,20241,nan,upload\n", "stored line 2: bad growth or geo_level 'cbsa'"),
    ("property_type,geo_level,geo_code,cbsa_name,quarter,rent_growth,source\n", "the stored vintage has no rows"),
])
def test_a_stored_file_with_a_bad_line_is_refused_with_its_line(text, message):
    with pytest.raises(ri.RentIndexError, match=message.replace("(", r"\(").replace(")", r"\)")):
        ri.parse_canonical(text.encode())


def test_a_stored_file_that_is_not_utf8_is_refused():
    with pytest.raises(ri.RentIndexError, match="not UTF-8 text"):
        ri.parse_canonical(b"\xff\xfe\xfd")
