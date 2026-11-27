"""Forward-curve store (docs/LOAN_SCHEDULE_PLAN.md 4.5, 6.2).  No network: the fetch takes a fake HTTP layer."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from avm.reference import rates as ref

CD = date(2026, 11, 24)
HEADER = "Date,DiscountFactor,SpotRate (Actual360 Continuous),ForwardRate,ValueDate,MaturityDate"
NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)


def eris_csv(curve_date: date = CD, days: int = 400, rate: float = 0.04, *, iso: bool = True) -> bytes:
    lines = [HEADER]
    for i in range(days):
        d = curve_date + timedelta(days=i)
        df = (1 + rate / 360) ** -i
        text = d.isoformat() if iso else d.strftime("%m/%d/%Y")
        lines.append(f"{text},{df:.12f},0.04,0.04,{d.isoformat()},{d.isoformat()}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def test_a_valid_file_parses_to_ascending_factors():
    rows = ref.parse_curve_csv(eris_csv(), CD)
    assert rows[0][0] == CD and len(rows) == 400
    assert all(rows[i][0] < rows[i + 1][0] for i in range(len(rows) - 1))


def test_american_dates_are_read_too():
    assert ref.parse_curve_csv(eris_csv(iso=False), CD)[0][0] == CD


@pytest.mark.parametrize("bad, why", [
    (b"Day,Factor\n2026-11-24,1\n2026-11-25,0.99\n", "header"),
    (b"Date,DiscountFactor\n2026-11-24,1.5\n2026-11-25,0.99\n", "discount factor"),
    (b"Date,DiscountFactor\n2026-11-25,1\n2026-11-24,0.99\n", "ascending"),
    (b"Date,DiscountFactor\n2026-11-24,0.99\n2026-11-25,1.00\n", "rises"),
    (b"Date,DiscountFactor\n2026-11-24,1\n", "fewer than two"),
    (b"Date,DiscountFactor\n2026-01-01,1\n2026-01-02,0.99\n", "not near the curve date"),
])
def test_a_bad_file_is_refused(bad, why):
    with pytest.raises(ref.RateFileError) as e:
        ref.parse_curve_csv(bad, CD)
    assert why in str(e.value)


def test_store_writes_the_raw_file_and_sidecar_then_reads_back(tmp_path):
    data = eris_csv()
    snap = ref.store(tmp_path, "sofr", data, curve_date=CD, source="eris", url="https://x/y", fetched_at=NOW)
    d = tmp_path / "reference" / "rates" / "sofr"
    assert (d / "2026-11-24.csv").read_bytes() == data
    meta = ref.load_meta(tmp_path, "sofr", CD)
    assert meta.sha256 == snap.sha256 == ref._sha(data) and meta.rows == 400 and meta.first == CD
    assert ref.points_of(tmp_path, meta)[0][0] == CD


def test_same_bytes_again_is_a_no_op_and_different_bytes_are_refused(tmp_path):
    ref.store(tmp_path, "sofr", eris_csv(), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    again = ref.store(tmp_path, "sofr", eris_csv(), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    assert again.sha256 == ref._sha(eris_csv())
    with pytest.raises(ref.RateFileError) as e:
        ref.store(tmp_path, "sofr", eris_csv(rate=0.05), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    assert "immutable" in str(e.value)


def test_a_changed_file_on_disk_is_caught_by_its_sha(tmp_path):
    ref.store(tmp_path, "sofr", eris_csv(), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    meta = ref.load_meta(tmp_path, "sofr", CD)
    (tmp_path / "reference" / "rates" / "sofr" / "2026-11-24.csv").write_bytes(eris_csv(rate=0.05))
    with pytest.raises(ref.RateFileError) as e:
        ref.points_of(tmp_path, meta)
    assert "sha" in str(e.value)


def test_pinning_by_curve_date_and_by_as_of(tmp_path):
    for d in (date(2026, 10, 1), date(2026, 11, 1), date(2026, 11, 24)):
        ref.store(tmp_path, "sofr", eris_csv(curve_date=d), curve_date=d, source="eris", url=None, fetched_at=NOW)
    assert ref.pick(tmp_path, "sofr", date(2026, 12, 1)).curve_date == date(2026, 11, 24)
    assert ref.pick(tmp_path, "sofr", date(2026, 10, 15)).curve_date == date(2026, 10, 1)
    assert ref.pick(tmp_path, "sofr", date(2026, 9, 1)) is None
    assert ref.pick(tmp_path, "sofr", date(2026, 12, 1), pinned=date(2026, 11, 1)).curve_date == date(2026, 11, 1)


def test_the_listing_gives_the_newest_dated_eris_file():
    html = ('<html><a href="Eris_20261101_EOD_DiscountFactors_SOFR.csv">a</a>'
            '<a href="Eris_20261124_EOD_DiscountFactors_SOFR.csv">b</a>'
            '<a href="Eris_20261124_EOD_DiscountFactors_OTHER.csv">c</a>'
            '<a href="readme.txt">d</a></html>')
    assert ref.latest_eris_name(html) == "Eris_20261124_EOD_DiscountFactors_SOFR.csv"
    assert ref.eris_name_date("Eris_2026XX24_EOD_DiscountFactors_SOFR.csv") is None


def test_fetch_stores_the_latest_file_through_the_injected_http_layer(tmp_path):
    name = "Eris_20261124_EOD_DiscountFactors_SOFR.csv"
    calls: list[str] = []

    def fake(url: str) -> bytes:
        calls.append(url)
        return f'<a href="{name}">x</a>'.encode() if url == ref.ERIS_URL else eris_csv()

    snap = ref.fetch_latest(tmp_path, fetch=fake, fetched_at=NOW)
    assert calls == [ref.ERIS_URL, ref.ERIS_URL + name]
    assert snap.curve_date == CD and snap.url == ref.ERIS_URL + name and snap.source == "eris"


def test_the_chatham_check_is_recorded_in_the_sidecar(tmp_path):
    ref.store(tmp_path, "sofr", eris_csv(), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    snap = ref.load_meta(tmp_path, "sofr", CD)
    ref.set_chatham_check(tmp_path, snap, {"max_diff_bp": 12.5, "points_over": 2})
    assert ref.load_meta(tmp_path, "sofr", CD).chatham_check == {"max_diff_bp": 12.5, "points_over": 2}


def test_a_rate_curve_is_trimmed_to_the_loan_window(tmp_path):
    ref.store(tmp_path, "sofr", eris_csv(days=2000), curve_date=CD, source="eris", url=None, fetched_at=NOW)
    snap = ref.load_meta(tmp_path, "sofr", CD)
    c = ref.rate_curve(tmp_path, snap, CD, CD + timedelta(days=365))
    assert c.points[0].date >= CD and c.points[-1].date <= CD + timedelta(days=365 + 400)
    assert len(c.points) < 2000
