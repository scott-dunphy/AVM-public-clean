"""``avm rent-index`` (docs/MARKET_RENT_PLAN.md 3.4) and the rent index web routes.  Temp data root only; no network,
no MetIQ, no model call."""

from __future__ import annotations

from datetime import UTC, datetime

from typer.testing import CliRunner

from avm.cli.main import app
from avm.ingest.rent_growth_template import template_bytes
from avm.reference import rent_index as ri

runner = CliRunner()
NOW = datetime(2026, 11, 25, 9, 0, tzinfo=UTC)


def _rows(growth: float = 0.01) -> list[ri.RentGrowthRow]:
    # 2024Q1..2024Q4 for one office CBSA
    return [ri.RentGrowthRow("office", "cbsa", "12060", None, 20241 + i, growth, "upload") for i in range(4)]


def _cli(root, *args):
    return runner.invoke(app, ["--data-root", str(root), "rent-index", *args])


def test_template_import_list_and_check_round_trip(tmp_path):
    f = tmp_path / "t.xlsx"
    assert _cli(tmp_path, "template", str(f)).exit_code == 0
    # the blank template is refused: no data rows
    r = _cli(tmp_path, "import", str(f), "--vintage", "2026Q4", "--source", "CoStar")
    assert r.exit_code == 2 and "refused: the upload has no data rows" in r.output
    f.write_bytes(template_bytes(_rows(), vintage="2026Q4"))
    dry = _cli(tmp_path, "import", str(f), "--vintage", "2026Q4", "--source", "CoStar", "--dry-run")
    assert dry.exit_code == 0 and "would save vintage 2026Q4 (CoStar): 4 rows" in dry.output
    assert ri.list_vintages(tmp_path) == []  # dry run writes nothing
    real = _cli(tmp_path, "import", str(f), "--vintage", "2026Q4", "--source", "CoStar")
    assert real.exit_code == 0 and "saved vintage 2026Q4" in real.output
    assert "warning:" in real.output  # the test root has no geography reference, so CBSA 12060 is named as missing
    again = _cli(tmp_path, "import", str(f), "--vintage", "2026Q4", "--source", "CoStar")
    assert again.exit_code == 0 and "unchanged vintage 2026Q4" in again.output
    assert "2026Q4" in _cli(tmp_path, "list").output
    chk = _cli(tmp_path, "check", "--property-type", "office", "--cbsa", "12060", "--from", "2024-01-01",
               "--to", "2025-01-01")
    assert chk.exit_code == 0
    assert f"factor {round(1.01 ** 4, 6)} (exact" in chk.output and "from upload at cbsa 12060" in chk.output


def test_template_can_be_prefilled_from_a_vintage(tmp_path):
    ri.store(tmp_path, "2026Q4", _rows(), source="CoStar", upload_name=None, upload_bytes=None, imported_at=NOW)
    out = tmp_path / "prefilled.xlsx"
    assert _cli(tmp_path, "template", str(out), "--vintage", "2026Q4").exit_code == 0
    assert out.read_bytes()[:2] == b"PK"
    missing = _cli(tmp_path, "template", str(tmp_path / "x.xlsx"), "--vintage", "2026Q1")
    assert missing.exit_code == 2 and "not on file" in missing.output


def test_a_refused_upload_lists_every_problem_and_writes_nothing(tmp_path):
    from openpyxl import load_workbook
    import io

    wb = load_workbook(io.BytesIO(template_bytes(_rows())))
    ws = wb["Rent growth"]
    ws["A2"].value = "retail_outlet"
    ws["E3"].value = 0.8
    buf = io.BytesIO()
    wb.save(buf)
    f = tmp_path / "bad.xlsx"
    f.write_bytes(buf.getvalue())
    r = _cli(tmp_path, "import", str(f), "--vintage", "2026Q4", "--source", "CoStar")
    assert r.exit_code == 2
    assert "refused: Rent growth!row 2: property_type 'retail_outlet'" in r.output
    assert "refused: Rent growth!row 3: rent_growth 0.8 is larger than 0.25" in r.output
    assert ri.list_vintages(tmp_path) == []


def test_check_with_no_vintage_says_no_factor(tmp_path):
    r = _cli(tmp_path, "check", "--property-type", "office", "--cbsa", "12060", "--from", "2024-01-01",
             "--to", "2025-01-01")
    assert r.exit_code == 0 and "no factor: no series covers this window" in r.output
    assert "no rent index vintage on file" in r.output


def test_check_refuses_a_bad_vintage_label(tmp_path):
    r = _cli(tmp_path, "check", "--property-type", "office", "--cbsa", "12060", "--from", "2024-01-01",
             "--to", "2025-01-01", "--vintage", "2026-Q4")
    assert r.exit_code != 0 and "--vintage must be a quarter" in r.output
