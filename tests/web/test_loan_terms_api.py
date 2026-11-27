"""Loan terms routes (plan 5.2): the template download, the batch upload (dry run by default), the override layer and
the schedule preview.  Test client and a temp data root only; no MetIQ, no network."""

from __future__ import annotations

import io
from datetime import date

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient

from avm.ingest import loan_template as lt
from avm.web import create_app
from tests.cli import conftest as cli_conf

LABEL = cli_conf.LABEL


def _up(data: bytes) -> dict:
    import base64

    return {"content_base64": base64.b64encode(data).decode("ascii")}
TERMS = {"original_balance": 1_000_000, "current_balance": 1_000_000, "balance_date": "2026-10-01",
         "funding_date": "2026-10-01", "first_payment_date": "2026-11-01", "maturity_date": "2056-10-01",
         "payment_months": 1, "rate_type": "fixed", "note_rate": 0.06, "day_count": "thirty_360",
         "amort_type": "level_payment", "amort_months": 360, "payment_sizing": "thirty_360"}


@pytest.fixture
def client(tmp_path):
    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    (root / "batches" / LABEL).mkdir(parents=True, exist_ok=True)
    app = create_app(data_root=root)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c, root


def test_template_download_is_the_marked_template(client):
    c, _ = client
    r = c.get("/api/loan-terms/template.xlsx")
    assert r.status_code == 200 and r.headers["content-type"].startswith(lt.XLSX if hasattr(lt, "XLSX") else
                                                                        "application/vnd.openxmlformats")
    assert r.content[:2] == b"PK" and lt.is_template(r.content)


def test_upload_is_a_dry_run_unless_asked(client):
    c, root = client
    data = lt.template_bytes()
    r = c.post(f"/api/batches/{LABEL}/loan-terms/upload", json=_up(data))
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["written"] is False
    assert not (root / "batches" / LABEL / "loan_terms.xlsx").exists()
    r = c.post(f"/api/batches/{LABEL}/loan-terms/upload?dry_run=false", json=_up(data))
    assert r.status_code == 200 and r.json()["written"] is True
    assert (root / "batches" / LABEL / "loan_terms.xlsx").read_bytes() == data


def test_a_file_level_error_refuses_the_write(client):
    c, root = client
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    del wb["Funding"]
    buf = io.BytesIO()
    wb.save(buf)
    r = c.post(f"/api/batches/{LABEL}/loan-terms/upload?dry_run=false", json=_up(buf.getvalue()))
    assert r.status_code == 422 and any("'Funding'" in m for m in r.json()["detail"]["file_errors"])
    assert not (root / "batches" / LABEL / "loan_terms.xlsx").exists()
    assert c.post(f"/api/batches/{LABEL}/loan-terms/upload", json=_up(b"not a workbook")).status_code == 422


def test_unknown_or_unsafe_batch_is_not_found(client):
    c, _ = client
    assert c.post("/api/batches/no-such-batch/loan-terms/upload", json=_up(b"x")).status_code == 404
    assert c.post("/api/batches/..%2Fx/loan-terms/upload", json=_up(b"x")).status_code == 404


def test_override_put_writes_the_layer_and_get_reads_it_back(client):
    c, root = client
    r = c.put(f"/api/loans/office_001/loan-terms",
              json={"reviewed_by": "Reviewer One", "as_of": "2026-10-15",
                    "terms": {"note_rate": 0.061, "maturity_date": "2036-10-01"}})
    assert r.status_code == 200, r.text
    f = root / "batches" / LABEL / "loan_terms" / "office_001.yaml"
    doc = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert doc["format"] == "avm.loan_terms.v1"
    note = doc["overrides"]["note_rate"]
    assert note["value"] == 0.061 and note["unit"] == "rate"
    assert note["prov"]["source_type"] == "override" and note["prov"]["reviewed_by"] == "Reviewer One"
    assert note["prov"]["reviewed_at"]
    g = c.get(f"/api/loans/office_001/loan-terms").json()
    assert g["override"]["overrides"]["note_rate"]["value"] == 0.061


def test_override_put_refuses_unknown_fields_and_no_reviewer(client):
    c, _ = client
    assert c.put(f"/api/loans/office_001/loan-terms",
                 json={"reviewed_by": "R", "terms": {"not_a_field": 1}}).status_code == 422
    assert c.put(f"/api/loans/office_001/loan-terms",
                 json={"reviewed_by": " ", "terms": {"note_rate": 0.05}}).status_code == 422
    assert c.put(f"/api/loans/office_001/loan-terms",
                 json={"reviewed_by": "R", "terms": {"note_rate": "high"}}).status_code == 422


def test_preview_payment_is_the_closed_form_annuity_and_saves_nothing(client):
    c, root = client
    r = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": TERMS, "as_of": "2026-10-15"})
    assert r.status_code == 200, r.text
    body = r.json()
    rate = 0.06 / 12
    expected = 1_000_000 * rate / (1 - (1 + rate) ** -360)
    assert body["status"] == "ok" and abs(body["payment"] - round(expected, 2)) < 0.01
    assert body["rows"] and body["balloon"] == pytest.approx(0.0, abs=0.01)
    assert body["annual"]
    assert not (root / "batches" / LABEL / "loan_terms").exists()


def test_preview_reports_missing_terms_without_a_schedule(client):
    c, _ = client
    partial = {k: v for k, v in TERMS.items() if k != "note_rate"}
    body = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": partial, "as_of": "2026-10-15"}).json()
    assert body["status"] == "incomplete" and "note_rate" in body["missing"] and "rows" not in body


def _loan_template() -> bytes:
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    ws = wb["Loans"]
    codes = {str(cell.value): cell.column for cell in ws[1] if cell.value}
    for code, value in {"loan_id": "office_001", **TERMS}.items():
        ws.cell(3, codes[code], value)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_loan_upload_stores_that_loans_row_and_keeps_the_batch_template(client):
    c, root = client
    data = _loan_template()
    r = c.post("/api/loans/office_001/loan-terms/upload", json=_up(data))
    assert r.status_code == 200, r.text
    assert r.json()["dry_run"] is True and r.json()["written"] is False
    assert not (root / "batches" / LABEL / "loan_terms" / "office_001.yaml").exists()
    r = c.post("/api/loans/office_001/loan-terms/upload?dry_run=false", json=_up(data))
    assert r.status_code == 200, r.text
    assert r.json()["written"] is True
    f = root / "batches" / LABEL / "loan_terms" / "office_001.yaml"
    doc = yaml.safe_load(f.read_text(encoding="utf-8"))
    assert doc["overrides"]["note_rate"]["value"] == 0.06
    assert not (root / "batches" / LABEL / "loan_terms.xlsx").exists()


def test_loan_upload_refuses_a_template_without_that_loan(client):
    c, _ = client
    wb = openpyxl.load_workbook(io.BytesIO(lt.template_bytes()))
    ws = wb["Loans"]
    ws.cell(3, 1).value = "some_other_loan"
    buf = io.BytesIO()
    wb.save(buf)
    r = c.post("/api/loans/office_001/loan-terms/upload?dry_run=false", json=_up(buf.getvalue()))
    assert r.status_code == 422 and r.json()["detail"]["in_template"] is False


def test_loan_upload_refuses_to_store_a_row_with_errors(client):
    c, root = client
    wb = openpyxl.load_workbook(io.BytesIO(_loan_template()))
    ws = wb["Loans"]
    codes = {str(cell.value): cell.column for cell in ws[1] if cell.value}
    ws.cell(3, codes["note_rate"], "high")
    buf = io.BytesIO()
    wb.save(buf)
    dry = c.post("/api/loans/office_001/loan-terms/upload", json=_up(buf.getvalue()))
    assert dry.status_code == 422 and dry.json()["detail"]["errors"]
    stored = c.post("/api/loans/office_001/loan-terms/upload?dry_run=false", json=_up(buf.getvalue()))
    assert stored.status_code == 422
    assert not (root / "batches" / LABEL / "loan_terms" / "office_001.yaml").exists()


FLOATING = {**TERMS, "rate_type": "floating", "index": "term_sofr_1m", "spread": 0.025, "note_rate": None,
            "floating_amort_basis": "recast_each_reset"}


def _store_curve(root, rate: float, curve_date: date) -> None:
    from datetime import UTC, datetime

    from avm.reference import rates as ref
    from tests.reference.test_rates import eris_csv

    ref.store(root, "sofr", eris_csv(curve_date=curve_date, rate=rate), curve_date=curve_date, source="eris",
              url=None, fetched_at=datetime(curve_date.year, curve_date.month, curve_date.day, tzinfo=UTC))


def test_preview_of_a_floater_uses_the_stored_curve_and_says_which_one(client):
    c, root = client
    _store_curve(root, 0.04, date(2026, 10, 1))
    body = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": FLOATING, "as_of": "2026-10-15"}).json()
    assert body["status"] in ("ok", "ok_with_warnings"), body
    assert body["curve_date"] == "2026-10-01"
    assert body["rows"] and body["rows"][0]["rate"] == pytest.approx(0.065, abs=0.003)


def test_preview_of_a_floater_without_a_stored_curve_names_the_missing_curve(client):
    c, _ = client
    body = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": FLOATING, "as_of": "2026-10-15"}).json()
    assert body["status"] == "incomplete" and "curve" in body["missing"] and "rows" not in body
    assert "no_snapshot" in body["curve_facts"]


def test_preview_blank_balance_date_matches_the_batch_schedule(client):
    """Review finding 4: the preview takes the same defaults as the batch, so a blank balance date gives the same
    schedule the batch computes from the same terms in its template."""
    from avm.cli import loan_stage
    from avm.contracts.config import Config
    from avm.engine.loan.run import debt_result
    from tests.cli.test_batch_loans import _template

    c, root = client
    blank = {k: v for k, v in TERMS.items() if k != "balance_date"}
    _template(root, {"office_001": blank})
    body = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": blank, "as_of": "2026-10-15"}).json()
    assert body["status"] in ("ok", "ok_with_warnings"), body
    from datetime import date as _d

    stage = loan_stage.run(root / "batches" / LABEL, "office_001", as_of=_d(2026, 10, 15), cfg=Config(), result=None,
                           grid=None)
    debt, _ = debt_result(stage.inp, None)
    assert body["payment"] == pytest.approx(debt.schedule.payment_amount, abs=1e-6)
    assert len(body["rows"]) == len(debt.schedule.periods)


def test_preview_refuses_a_bad_as_of_with_422(client):
    c, _ = client
    r = c.post("/api/loans/office_001/loan-schedule/preview", json={"terms": TERMS, "as_of": "15/10/2026"})
    assert r.status_code == 422


def test_put_merges_into_the_override_and_an_explicit_null_clears_one_field(client):
    """Review finding 2: a save sends only the fields it sets. Fields left out keep their override; null clears one."""
    c, _ = client
    url = "/api/loans/office_001/loan-terms"
    r = c.put(url, json={"reviewed_by": "R", "as_of": "2026-10-15",
                         "terms": {"rate_type": "floating", "index": "term_sofr_1m", "spread": 0.025}})
    assert r.status_code == 200, r.text
    r = c.put(url, json={"reviewed_by": "R", "as_of": "2026-10-15", "terms": {"spread": 0.03}})
    assert r.status_code == 200, r.text
    held = c.get(url).json()["override"]["overrides"]
    assert held["index"]["value"] == "term_sofr_1m" and held["spread"]["value"] == pytest.approx(0.03)
    r = c.put(url, json={"reviewed_by": "R", "as_of": "2026-10-15", "terms": {"spread": None}})
    assert r.status_code == 200, r.text
    held = c.get(url).json()["override"]["overrides"]
    assert "spread" not in held and held["index"]["value"] == "term_sofr_1m"


def test_put_repairs_an_unreadable_override_file_instead_of_failing(client):
    """Review finding 4 follow-up: a malformed override file is replaced by a save, not a 500."""
    c, root = client
    path = root / "batches" / LABEL / "loan_terms" / "office_001.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("loan_id: [unclosed\n", encoding="utf-8")
    r = c.put("/api/loans/office_001/loan-terms",
              json={"reviewed_by": "R", "as_of": "2026-10-15", "terms": {"spread": 0.03}})
    assert r.status_code == 200, r.text
    assert yaml.safe_load(path.read_text(encoding="utf-8"))["overrides"]["spread"]["value"] == pytest.approx(0.03)


def test_put_refuses_an_unknown_field_to_clear(client):
    c, _ = client
    r = c.put("/api/loans/office_001/loan-terms",
              json={"reviewed_by": "R", "as_of": "2026-10-15", "terms": {"not_a_term": None}})
    assert r.status_code == 422


def test_reviewer_survives_the_real_merge_path(client):
    """Review finding 9 on the path a run takes: the saved override's reviewer reaches the merged terms."""
    from avm.cli import loan_stage
    from avm.cli.batch import _reviewer
    from avm.ingest.loan_terms import Layer, merge

    c, root = client
    c.put("/api/loans/office_001/loan-terms",
          json={"reviewed_by": "Q. Reviewer", "as_of": "2026-10-15", "terms": {"spread": 0.03}})
    ov = loan_stage._overrides(root / "batches" / LABEL, "office_001")
    merged, _ = merge("office_001", [Layer("override", ov.overrides)])
    assert _reviewer(merged) == ("Q. Reviewer", _reviewer(merged)[1])
    assert _reviewer(merged)[1] is not None
