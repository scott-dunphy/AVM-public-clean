"""WP4 acceptance: geography lookups (C.8a)."""

from __future__ import annotations

from pathlib import Path

from avm.reference import geo as geo_mod
from avm.reference.geo import Geo

REPO = Path(__file__).resolve().parents[2]

ZIP_COLS = ("zip", "cbsa_code", "land_share", "state", "census_vintage")
CBSA_COLS = ("cbsa_code", "title", "type", "principal_state", "census_vintage")


def _geo(write_csv, tmp_path):
    write_csv("zip_cbsa.csv", ZIP_COLS, [
        {"zip": "00501", "cbsa_code": "35620", "land_share": "1.0", "state": "NY", "census_vintage": "2020"},
        {"zip": "10101", "cbsa_code": "11111", "land_share": "0.3", "state": "NY", "census_vintage": "2020"},
        {"zip": "10101", "cbsa_code": "22222", "land_share": "0.7", "state": "NJ", "census_vintage": "2020"},
    ])  # fmt: skip
    write_csv("cbsa.csv", CBSA_COLS, [{"cbsa_code": "22222", "title": "Test Metro", "type": "metro", "principal_state": "NJ", "census_vintage": "2020"}])
    return Geo.load(tmp_path)


def test_zip_to_cbsa(write_csv, tmp_path):
    g = _geo(write_csv, tmp_path)
    assert g.cbsa_for_zip("00501") == "35620"
    assert g.cbsa_for_zip("501") == "35620"  # leading zeros restored
    assert g.cbsa_for_zip(501) == "35620"
    assert g.cbsa_for_zip("00501-1234") == "35620"  # ZIP+4
    assert g.cbsa_for_zip("10101") == "22222"  # ZIP spanning CBSAs takes the largest land share
    assert g.state_for_zip("10101") == "NJ"
    assert g.cbsa("22222").title == "Test Metro"
    assert geo_mod.cbsa_for_zip("10101", geo=g) == "22222"
    # shipped template (synthetic 999xx rows) loads
    shipped = Geo.load(REPO / "avm_data" / "reference" / "geo")
    assert shipped.cbsa_for_zip("99901") == "99901"
    assert shipped.ncreif_geo("99901", "2020").ncreif_region == "S"


def test_unknown_zip(write_csv, tmp_path):
    g = _geo(write_csv, tmp_path)
    assert g.cbsa_for_zip("99999") is None
    assert g.cbsa_for_zip("") is None
    assert g.cbsa_for_zip(None) is None
    assert g.cbsa_for_zip("ABCDE") is None
    assert g.state_for_zip("99999") is None
    assert g.cbsa("00000") is None
    # missing files are empty tables, not errors
    assert Geo.load(tmp_path / "nowhere").cbsa_for_zip("00501") is None
