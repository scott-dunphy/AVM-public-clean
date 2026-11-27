"""Rent growth upload template: round trip, every error message, quarter normalisation, warnings (3.4, user 2026-11-25)."""

from __future__ import annotations

import io
from datetime import UTC, date, datetime

import pytest
from openpyxl import load_workbook

from avm.contracts import CbsaNcreifRow, CbsaRow, CbsaVintage, PropertyType
from avm.ingest import rent_growth_template as rgt
from avm.reference import rent_index as ri
from avm.reference.geo import Geo

NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)


def geo() -> Geo:
    return Geo(cbsa_rows=[CbsaRow(cbsa_code="12060", title="Atlanta-Sandy Springs-Alpharetta, GA", type="metro",
                                  principal_state="GA", census_vintage=2020)],
               crosswalk_rows=[CbsaNcreifRow(cbsa_code="12060", cbsa_vintage=CbsaVintage.V2020,
                                             ncreif_cbsa_or_div="12060", ncreif_division="SE", ncreif_region="S",
                                             state="GA")])


def sample_rows() -> list[ri.RentGrowthRow]:
    return [
        ri.RentGrowthRow("office", "cbsa", "12060", "Atlanta-Sandy Springs-Alpharetta, GA", 20241, 0.008, "upload"),
        ri.RentGrowthRow("office", "cbsa", "12060", "Atlanta-Sandy Springs-Alpharetta, GA", 20242, -0.002, "upload"),
        ri.RentGrowthRow("multifamily", "cbsa", "01000", None, 20243, 0.0, "upload"),
    ]


def edit(data: bytes, cells: dict[tuple[int, int], object]) -> bytes:
    """The template with some data cells replaced (row and column are 1-based, data sheet)."""
    wb = load_workbook(io.BytesIO(data))
    ws = wb[rgt.DATA]
    for (r, c), v in cells.items():
        ws.cell(r, c).value = v
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def line(cells: list[object], *, row: int = 2) -> dict[tuple[int, int], object]:
    return {(row, j + 1): v for j, v in enumerate(cells)}


def refused(data: bytes) -> tuple[str, ...]:
    with pytest.raises(ri.RentIndexError) as e:
        rgt.parse_upload(data, geo=geo())
    return e.value.errors


def mk(*cells, row: int = 2) -> bytes:
    """A template whose first data row is ``cells`` (the other data rows are blank)."""
    base = rgt.template_bytes()
    wb = load_workbook(io.BytesIO(base))
    ws = wb[rgt.DATA]
    for j, v in enumerate(cells, start=1):
        ws.cell(row, j).value = v
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


GOOD = ("office", "12060", "Atlanta-Sandy Springs-Alpharetta, GA", datetime(2026, 3, 31), 0.008)


# ---------------------------------------------------------------- round trip


def test_template_round_trips_the_rows_it_was_prefilled_with():
    rows = sample_rows()
    out = rgt.parse_upload(rgt.template_bytes(rows, vintage="2026Q4"), source="CoStar", geo=geo())
    assert out.file_format == "xlsx" and out.template_version == "v1"
    assert all("CBSA 01000 is not in the geography reference" in w for w in out.warnings)  # geo has 12060 only
    expected = [ri.RentGrowthRow(r.property_type, r.geo_level, r.geo_code, r.cbsa_name, r.quarter, r.rent_growth,
                                 "CoStar") for r in rows]
    assert sorted(out.rows, key=lambda r: (r.property_type, r.geo_code, r.quarter)) == sorted(
        expected, key=lambda r: (r.property_type, r.geo_code, r.quarter))


def test_a_blank_template_parses_to_no_rows_and_says_so():
    assert refused(rgt.template_bytes()) == ("the upload has no data rows",)


def test_the_marker_and_version_are_stamped_in_read_me():
    wb = load_workbook(io.BytesIO(rgt.template_bytes()))
    assert wb[rgt.README]["A1"].value == rgt.MARKER and wb[rgt.README]["B1"].value == rgt.VERSION


def test_the_header_is_the_contract_columns_in_order():
    wb = load_workbook(io.BytesIO(rgt.template_bytes()))
    assert tuple(c.value for c in wb[rgt.DATA][1][:5]) == ("property_type", "cbsa_code", "cbsa_name", "quarter",
                                                            "rent_growth")


def test_a_csv_with_the_same_header_is_accepted():
    csv_bytes = (b"property_type,cbsa_code,cbsa_name,quarter,rent_growth\n"
                 b'office,12060,"Atlanta-Sandy Springs-Alpharetta, GA",2026-03-31,0.008\n')
    out = rgt.parse_upload(csv_bytes, geo=geo())
    assert out.file_format == "csv" and out.template_version is None
    assert out.rows[0] == ri.RentGrowthRow("office", "cbsa", "12060", "Atlanta-Sandy Springs-Alpharetta, GA",
                                           20261, 0.008, "upload")


# ---------------------------------------------------------------- quarter normalisation


def test_a_date_outside_the_plausible_years_is_refused_not_normalised():
    assert refused(mk("office", "12060", None, datetime(1955, 6, 21), 0.01)) == (
        "Rent growth!row 2: quarter 1955-06-21 is outside 1990 to 2100; enter a date such as 2026-03-31",)


@pytest.mark.parametrize("value, expected", [
    (datetime(2026, 3, 31), 20261),   # quarter-end: no warning
    (datetime(2026, 2, 14), 20261),   # mid-quarter: normalised, warned
    (date(2026, 11, 1), 20264),       # a date object (openpyxl may return either)
    ("2026-07-15", 20263),            # ISO text
])
def test_any_date_inside_a_quarter_normalises_to_that_quarter(value, expected):
    out = rgt.parse_upload(mk("office", "12060", None, value, 0.01), geo=geo())
    assert out.rows[0].quarter == expected


def test_a_quarter_end_date_gives_no_warning_and_a_mid_quarter_date_does():
    assert rgt.parse_upload(mk("office", "12060", None, datetime(2026, 3, 31), 0.01), geo=geo()).warnings == ()
    out = rgt.parse_upload(mk("office", "12060", None, datetime(2026, 2, 14), 0.01), geo=geo())
    assert out.warnings == ("Rent growth!row 2: quarter 2026-02-14 is read as 2026Q1 (quarter-end dates are "
                            "recommended)",)


def test_a_bare_cbsa_number_regains_its_leading_zero():
    out = rgt.parse_upload(mk("multifamily", 1000, None, datetime(2026, 3, 31), 0.0), geo=geo())
    assert out.rows[0].geo_code == "01000"


# ---------------------------------------------------------------- every error message


@pytest.mark.parametrize("cells, message", [
    (("retail_outlet", "12060", None, datetime(2026, 3, 31), 0.01),
     "Rent growth!row 2: property_type 'retail_outlet' is not one of " + ", ".join(p.value for p in PropertyType)),
    ((None, "12060", None, datetime(2026, 3, 31), 0.01),
     "Rent growth!row 2: property_type is blank"),
    (("office", None, None, datetime(2026, 3, 31), 0.01), "Rent growth!row 2: cbsa_code is blank"),
    (("office", "ATL01", None, datetime(2026, 3, 31), 0.01),
     "Rent growth!row 2: cbsa_code 'ATL01' is not a CBSA code (up to 5 digits)"),
    (("office", "123456", None, datetime(2026, 3, 31), 0.01),
     "Rent growth!row 2: cbsa_code '123456' is not a CBSA code (up to 5 digits)"),
    (("office", "12060", None, None, 0.01), "Rent growth!row 2: quarter is blank"),
    (("office", "12060", None, "March 2026", 0.01),
     "Rent growth!row 2: quarter 'March 2026' is not a date; use an Excel date or 2026-03-31"),
    (("office", "12060", None, 20261, 0.01),  # a bare number in a date cell is an Excel serial: 1955-06-21
     "Rent growth!row 2: quarter 1955-06-21 is outside 1990 to 2100; enter a date such as 2026-03-31"),
    (("office", "12060", None, datetime(2026, 3, 31), None),
     "Rent growth!row 2: rent_growth is blank (enter 0 for no growth)"),
    (("office", "12060", None, datetime(2026, 3, 31), "0.8%"),
     "Rent growth!row 2: rent_growth '0.8%' is not a number"),
    (("office", "12060", None, datetime(2026, 3, 31), True),
     "Rent growth!row 2: rent_growth True is not a number"),
    (("office", "12060", None, datetime(2026, 3, 31), 0.8),
     "Rent growth!row 2: rent_growth 0.8 is larger than 0.25 in size; enter the quarter's growth as a decimal "
     "(0.8% is 0.008)"),
    (("office", "12060", None, datetime(2026, 3, 31), -0.4),
     "Rent growth!row 2: rent_growth -0.4 is larger than 0.25 in size; enter the quarter's growth as a decimal "
     "(0.8% is 0.008)"),
])
def test_each_bad_cell_is_named_with_its_row_and_reason(cells, message):
    assert refused(mk(*cells)) == (message,)


def test_a_wrong_header_is_refused_with_the_expected_order():
    base = rgt.template_bytes()
    wb = load_workbook(io.BytesIO(base))
    ws = wb[rgt.DATA]
    ws["B1"].value, ws["C1"].value = "cbsa_name", "cbsa_code"
    buf = io.BytesIO()
    wb.save(buf)
    assert refused(buf.getvalue()) == (
        "the header must be property_type, cbsa_code, cbsa_name, quarter, rent_growth in that order; found "
        "property_type, cbsa_name, cbsa_code, quarter, rent_growth",)


def test_a_duplicate_type_cbsa_quarter_is_refused_at_both_rows():
    data = edit(mk(*GOOD), {(3, 1): "office", (3, 2): "12060", (3, 4): datetime(2026, 3, 31), (3, 5): 0.02})
    assert refused(data) == ("Rent growth!row 3: same property type, CBSA and quarter as Rent growth!row 2",)


def test_several_bad_cells_are_all_listed_not_just_the_first():
    data = mk("retail_outlet", None, None, "not a date", 2.0)
    errs = refused(data)
    assert len(errs) == 4
    assert errs[0].startswith("Rent growth!row 2: property_type 'retail_outlet'")
    assert errs[1].startswith("Rent growth!row 2: cbsa_code is blank")
    assert errs[2].startswith("Rent growth!row 2: quarter 'not a date'")
    assert errs[3].startswith("Rent growth!row 2: rent_growth 2 is larger")


def test_a_workbook_without_the_marker_is_refused():
    base = rgt.template_bytes()
    wb = load_workbook(io.BytesIO(base))
    wb[rgt.README]["A1"].value = "something else"
    buf = io.BytesIO()
    wb.save(buf)
    assert refused(buf.getvalue()) == (
        "not a rent growth template (Read me!A1 is not the marker); download the template",)


def test_an_unsupported_template_version_is_refused():
    base = rgt.template_bytes()
    wb = load_workbook(io.BytesIO(base))
    wb[rgt.README]["B1"].value = "v9"
    buf = io.BytesIO()
    wb.save(buf)
    assert refused(buf.getvalue()) == (
        "template version v9 is not supported; download the current template",)


def test_a_workbook_without_the_data_sheet_is_refused():
    base = rgt.template_bytes()
    wb = load_workbook(io.BytesIO(base))
    wb.remove(wb[rgt.DATA])
    buf = io.BytesIO()
    wb.save(buf)
    assert refused(buf.getvalue()) == (
        "the workbook has no 'Rent growth' sheet (download the template first)",)


def test_bytes_that_are_neither_xlsx_nor_text_are_refused():
    assert refused(b"\xff\xfe\x00garbage") == ("not an Excel workbook (.xlsx) and not UTF-8 CSV",)


def test_a_corrupt_xlsx_is_refused_as_not_a_workbook():
    errs = refused(b"PK\x03\x04 not really a zip")
    assert len(errs) == 1 and errs[0].startswith("not an Excel workbook (.xlsx): ")  # names the exception type


def test_an_empty_file_is_refused():
    with pytest.raises(ri.RentIndexError, match="no file content"):
        rgt.parse_upload(b"", geo=geo())


def test_a_csv_with_only_a_byte_order_mark_is_refused_as_empty():
    with pytest.raises(ri.RentIndexError, match="the file is empty"):
        rgt.parse_upload(b"\xef\xbb\xbf", geo=geo())


def test_a_csv_with_the_wrong_header_is_refused():
    with pytest.raises(ri.RentIndexError, match="in that order"):
        rgt.parse_upload(b"cbsa_code,property_type,cbsa_name,quarter,rent_growth\n", geo=geo())


def test_blank_rows_are_skipped_but_counted_in_the_row_numbers():
    data = edit(mk(*GOOD), {(4, 1): "office", (4, 2): "12060", (4, 4): datetime(2026, 6, 30), (4, 5): 0.01})
    out = rgt.parse_upload(data, geo=geo())
    assert len(out.rows) == 2 and out.rows[1].quarter == 20262


# ---------------------------------------------------------------- warnings (never block)


def test_a_large_quarterly_change_is_accepted_with_a_warning():
    out = rgt.parse_upload(mk("office", "12060", None, datetime(2026, 3, 31), 0.12), geo=geo())
    assert out.rows[0].rent_growth == 0.12
    assert out.warnings == ("Rent growth!row 2: rent_growth 0.12 is a large change for one quarter; check it is the "
                            "quarter's growth and not an annual rate",)


def test_a_cbsa_missing_from_the_reference_warns():
    out = rgt.parse_upload(mk("office", "99999", "Nowhere, XX", datetime(2026, 3, 31), 0.01), geo=geo())
    assert out.warnings == ("Rent growth!row 2: CBSA 99999 is not in the geography reference",)


def test_a_cbsa_name_that_differs_from_the_reference_warns_and_is_kept():
    out = rgt.parse_upload(mk("office", "12060", "Atlanta, GA", datetime(2026, 3, 31), 0.01), geo=geo())
    assert out.rows[0].cbsa_name == "Atlanta, GA"
    assert out.warnings == ("Rent growth!row 2: cbsa_name 'Atlanta, GA' differs from the reference title "
                            "'Atlanta-Sandy Springs-Alpharetta, GA' for CBSA 12060",)


def test_the_source_label_is_applied_to_every_row():
    out = rgt.parse_upload(rgt.template_bytes(sample_rows()), source="RealPage", geo=geo())
    assert {r.source for r in out.rows} == {"RealPage"}


# ---------------------------------------------------------------- the shared import path


def test_import_dry_run_writes_nothing_and_summarises(tmp_path):
    out = rgt.import_upload(tmp_path, rgt.template_bytes(sample_rows()), vintage="2026Q4", source="CoStar",
                            file_name="t.xlsx", geo=geo(), imported_at=NOW, dry_run=True)
    assert out["saved"] is False and out["rows"] == 3 and out["cbsas"] == 2
    assert out["by_property_type"] == {"multifamily": 1, "office": 2}
    assert ri.list_vintages(tmp_path) == []


def test_import_saves_a_vintage_and_a_repeat_is_a_no_op(tmp_path):
    data = rgt.template_bytes(sample_rows())
    first = rgt.import_upload(tmp_path, data, vintage="2026Q4", source="CoStar", file_name="t.xlsx", geo=geo(),
                              imported_at=NOW, dry_run=False)
    again = rgt.import_upload(tmp_path, data, vintage="2026Q4", source="CoStar", file_name="t.xlsx", geo=geo(),
                              imported_at=datetime(2027, 1, 1, tzinfo=UTC), dry_run=False)
    assert first["saved"] is True and first["sha256"] == again["sha256"]
    assert again["saved"] is False and again["already_on_file"] is True and again["conflict"] is False
    assert first["already_on_file"] is False and first["conflict"] is False


def test_import_refuses_a_blank_source_label(tmp_path):
    with pytest.raises(ri.RentIndexError, match="source label is blank"):
        rgt.import_upload(tmp_path, rgt.template_bytes(sample_rows()), vintage="2026Q4", source="  ",
                          file_name=None, geo=geo(), imported_at=NOW, dry_run=True)


def test_a_bare_non_date_quarter_is_refused_with_the_date_message():
    assert refused(mk("office", "12060", None, True, 0.01)) == (
        "Rent growth!row 2: quarter True is not a date; use an Excel date or 2026-03-31",)


def test_a_csv_growth_of_nan_is_refused_as_not_finite():
    csv_bytes = b"property_type,cbsa_code,cbsa_name,quarter,rent_growth\noffice,12060,,2026-03-31,nan\n"
    with pytest.raises(ri.RentIndexError) as e:
        rgt.parse_upload(csv_bytes, geo=geo())
    assert e.value.errors == ("row 2: rent_growth nan is not a finite number",)


def test_more_than_fifty_bad_lines_list_fifty_and_say_how_many_more():
    lines = b"property_type,cbsa_code,cbsa_name,quarter,rent_growth\n" + b"".join(
        b"retail_outlet,12060,,2026-03-31,0.01\n" for _ in range(60))
    with pytest.raises(ri.RentIndexError) as e:
        rgt.parse_upload(lines, geo=geo())
    assert len(e.value.errors) == 51 and e.value.errors[-1] == "(and 10 more)"


def test_a_bad_vintage_label_is_refused_by_the_shared_import_path(tmp_path):
    with pytest.raises(ri.RentIndexError, match="is not a quarter label"):
        rgt.import_upload(tmp_path, rgt.template_bytes(sample_rows()), vintage="2026-Q4", source="CoStar",
                          file_name=None, geo=geo(), imported_at=NOW, dry_run=True)


def test_the_byte_cap_is_applied_to_xlsx_and_csv(monkeypatch):
    import avm.ingest.loan_template as lt

    monkeypatch.setattr(lt, "MAX_XLSX_BYTES", 10)
    with pytest.raises(ri.RentIndexError, match="over the 10 byte limit"):
        rgt.parse_upload(rgt.template_bytes(sample_rows()), geo=geo())
    monkeypatch.setattr(rgt, "MAX_XLSX_BYTES", 10)
    with pytest.raises(ri.RentIndexError, match="over the 10 byte limit"):
        rgt.parse_upload(b"property_type,cbsa_code,cbsa_name,quarter,rent_growth\n", geo=geo())
