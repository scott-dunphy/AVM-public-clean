"""WP9 command line: validate-batch, exit codes, AI gates. Fake data only."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from avm.cli.main import app
from avm.store import Database, RegistryRepo
from tests.cli.conftest import GOLDENS, LABEL

runner = CliRunner()


def avm(root: Path, *args: str, env: dict | None = None):
    return runner.invoke(app, ["--data-root", str(root), *args], env=env, catch_exceptions=False)


def test_validate_batch_writes_validation_only(root):
    r = avm(root, "validate-batch", LABEL)
    assert r.exit_code == 0, r.output
    b = root / "batches" / LABEL
    target = b / "validation" / "validation.csv"
    with target.open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert {row["loan_id"] for row in rows} <= set(GOLDENS)
    assert not (b / "output").exists() and not (b / "output.tmp").exists()
    assert sorted(p.name for p in (b / "validation").iterdir()) == ["validation.csv"]
    # no run registered; the library revision used is reported
    db = Database(root / "app.sqlite")
    assert RegistryRepo(db).batches() == []
    assert "library revision 1" in r.output


def test_validate_batch_env_data_root(root):
    r = runner.invoke(app, ["validate-batch", LABEL, "--loans", "office_001"], env={"AVM_DATA_ROOT": str(root)})
    assert r.exit_code == 0, r.output
    assert (root / "batches" / LABEL / "validation" / "validation.csv").exists()


def test_exit_codes(root, tmp_path):
    assert avm(root, "run-batch", LABEL).exit_code == 0
    # one failed loan: the batch still ran (0); --strict makes it 1
    (root / "properties" / "storage_001" / "property.yaml").unlink()
    r = avm(root, "run-batch", LABEL)
    assert r.exit_code == 0 and "storage_001: FAILED_INPUT" in r.output
    assert avm(root, "run-batch", LABEL, "--strict").exit_code == 1
    # a partial run keeps storage_001's failure, so --strict still exits 1 (round 2, item 6f)
    assert avm(root, "run-batch", LABEL, "--strict", "--loans", "office_001").exit_code == 1
    assert avm(root, "run-batch", LABEL, "--loans", "office_001").exit_code == 0
    # batch-level failures: 2
    assert avm(root, "run-batch", "2099Q9").exit_code == 2
    assert avm(root, "run-batch", LABEL, "--loans", "nope_001").exit_code == 2
    assert avm(root, "run-batch", LABEL, "--assumptions-revision", "42").exit_code == 2
    assert avm(tmp_path / "empty_root", "run-batch", LABEL).exit_code == 2
    # offline commands: usage 2, refusal 1
    assert avm(root, "parity").exit_code == 2
    assert avm(root, "extract-appraisal", "office_001", "--force").exit_code == 2
    assert avm(root, "value-loan", LABEL, "office_001").exit_code == 0
    assert avm(root, "value-loan", LABEL, "storage_001").exit_code == 1


def test_value_loan_prints_summary(root):
    r = avm(root, "value-loan", LABEL, "office_001")
    s = json.loads(r.output)
    assert s["loan_id"] == "office_001" and s["status"] in ("OK", "OK_WITH_WARNINGS")
    assert s["assumptions_revision"] == 1 and s["value_reconciled"] > 0
    assert not (root / "batches" / LABEL / "output").exists()


def test_extract_appraisal_gate_refuses_without_provider(root, monkeypatch):
    """V-AI-02: a reviewed extract for the same PDF sha refuses the call, even with --force --reason."""
    import avm.ai.provider as provider

    def boom(*a, **kw):
        raise AssertionError("provider must not be built when the gate refuses")

    monkeypatch.setattr(provider, "build_provider", boom)
    orig = root / "properties" / "office_001" / "origination"
    pdf = orig / "appraisal.pdf"
    pdf.write_bytes(b"%PDF-1.4 fake appraisal for a gate test\n")
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    ex = json.loads((orig / "appraisal_extract.json").read_text())
    ex["appraisal_sha256"] = sha
    (orig / "appraisal_extract.json").write_text(json.dumps(ex))
    r = avm(root, "extract-appraisal", "office_001")
    assert r.exit_code == 1 and "V-AI-02" in r.output
    r = avm(root, "extract-appraisal", "office_001", "--force", "--reason", "re-read the same file")
    assert r.exit_code == 1 and "V-AI-02" in r.output
    # a reviewed extract for a different PDF needs --force --reason
    pdf.write_bytes(b"%PDF-1.4 a replacement appraisal\n")
    r = avm(root, "extract-appraisal", "office_001")
    assert r.exit_code == 1 and "--force --reason" in r.output


def test_extract_approve_refuses_incomplete_draft(root):
    orig = root / "properties" / "office_001" / "origination"
    (orig / "appraisal_extract.json").write_text(json.dumps({"status": "draft", "appraisal_sha256": "0" * 64}))
    r = avm(root, "extract-approve", "office_001", "--approver", "tester")
    assert r.exit_code == 1 and "not complete" in r.output
    assert json.loads((orig / "appraisal_extract.json").read_text())["status"] == "draft"


def test_extract_approve_marks_reviewed(root):
    orig = root / "properties" / "office_001" / "origination"
    ex = json.loads((orig / "appraisal_extract.json").read_text())
    ex.update(status="draft", reviewed_by=None, reviewed_at=None)
    (orig / "appraisal_extract.json").write_text(json.dumps(ex))
    r = avm(root, "extract-approve", "office_001", "--approver", "tester")
    assert r.exit_code == 0, r.output
    got = json.loads((orig / "appraisal_extract.json").read_text())
    assert got["status"] == "reviewed" and got["reviewed_by"] == "tester"


def test_init_loan(root):
    r = avm(root, "init-loan", "new_loan_001", "--property-type", "industrial")
    assert r.exit_code == 0
    p = root / "properties" / "new_loan_001" / "property.yaml"
    assert yaml.safe_load(p.read_text())["property_type"] == "industrial"
    assert avm(root, "init-loan", "new_loan_001").exit_code == 2
    assert avm(root, "init-loan", "bad id!").exit_code == 2


@pytest.mark.parametrize("cmd", [["--help"], ["ncreif", "build", "--help"]])
def test_help(cmd):
    assert runner.invoke(app, cmd).exit_code == 0


def test_batch_level_errors_exit_2_and_leave_no_database(root, tmp_path):
    wrong = tmp_path / "typo_root"
    wrong.mkdir()
    assert avm(wrong, "run-batch", LABEL).exit_code == 2
    assert not (wrong / "app.sqlite").exists()
    cfg = root / "reference" / "config"
    cfg.mkdir(parents=True)
    (cfg / "avm.yaml").write_text("weights:\n  office: {dcf: 0.9, cap: 0.9, index: 0.9}\n")
    for cmd in (["run-batch", LABEL], ["validate-batch", LABEL], ["value-loan", LABEL, "office_001"]):
        r = avm(root, *cmd)
        assert r.exit_code == 2 and "avm.yaml" in r.output, cmd


class _FakeBackend:
    name, model_version, network, disabled = "file_replay", "fake-model-1", False, False

    def __init__(self, raw: str):
        self.raw, self.bodies = raw, []

    def complete(self, body: bytes, attachments: tuple = ()) -> str:
        self.bodies.append(body)
        return self.raw


def _fake_provider(monkeypatch, raw: str) -> _FakeBackend:
    import avm.ai.provider as provider
    from avm.contracts import AiSettings

    backend = _FakeBackend(raw)
    monkeypatch.setattr(provider, "build_provider", lambda ai=None, **kw: provider.MetIQProvider(
        backend, AiSettings(enabled=True, backend="file_replay"), **kw))
    return backend


def test_extract_appraisal_writes_draft(root, monkeypatch):
    from fpdf import FPDF

    from tests.ai.fakes import ex_field, wire_extraction

    orig = root / "properties" / "office_001" / "origination"
    (orig / "appraisal_extract.json").unlink()
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    for line in ("APPRAISAL REPORT", "Effective date of value: September 30, 2025",
                 "The as is market value of the subject is $48,500,000 as of the effective date.",
                 "We applied an overall capitalization rate of 6.75% to stabilized NOI of $3,273,750."):
        pdf.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(orig / "appraisal.pdf"))
    fields = {
        "effective_date": ex_field("2025-09-30", "date", 1, "Effective date of value: September 30, 2025"),
        "value_as_is": ex_field(48500000, "usd", 1, "as is market value of the subject is $48,500,000"),
        "cap_rate": ex_field(0.0675, "rate", 1, "overall capitalization rate of 6.75%"),
    }
    # every required field is answered: found, or listed as not found (a reply that skips them is rejected)
    missing = ("appraiser", "noi", "noi_basis", "nra_sf", "occupancy", "vacancy_pct", "discount_rate", "exit_cap_rate")
    _fake_provider(monkeypatch, json.dumps(wire_extraction(fields, not_found=missing)))
    r = avm(root, "extract-appraisal", "office_001")
    assert r.exit_code == 0, r.output
    draft = json.loads((orig / "appraisal_extract.json").read_text())
    assert draft["status"] == "draft" and draft["value_as_is"]["value"] == 48500000
    assert draft["value_as_is"]["prov"]["ai_extracted"] is True
    assert (orig / "extract_review.md").exists()
    # the same PDF is never read twice (the stored draft blocks it, even with --force)
    r = avm(root, "extract-appraisal", "office_001", "--force", "--reason", "try again")
    assert r.exit_code == 1, r.output


def test_missing_library_market_rent_is_contract_rent_plus_five_percent():
    from types import SimpleNamespace as R

    from avm.cli.batch import market_rent_from_contract
    from avm.contracts import RentBasis

    uta = R(market_rent=None, model_copy=lambda update: R(**update))
    a = R(unit_types={"anchor": uta, "inline": uta, "pad": uta}, model_copy=lambda update: R(**update))
    rows = [R(unit_type="anchor", rent_psf=12.0, rent_basis=RentBasis.PSF_YEAR, area_sf=40_000, tenant_name="Grocer"),
            R(unit_type="inline", rent_psf=2.0, rent_basis=RentBasis.PSF_MONTH, area_sf=1_000, tenant_name="Shop"),
            R(unit_type="inline", rent_psf=None, rent_basis=RentBasis.PSF_YEAR, area_sf=5_000, tenant_name="VACANT")]
    out = market_rent_from_contract(a, rows, "rent_roll/x.csv").unit_types
    assert out["anchor"].market_rent.value == 12.6 and out["inline"].market_rent.value == 25.2
    assert out["pad"].market_rent.prov.resolution_level == "in_place"  # no pad suites: all leased suites
    assert out["pad"].market_rent.value == round((12 * 40_000 + 24 * 1_000) / 41_000 * 1.05, 4)


def test_a_lease_not_started_is_not_pooled_at_no_rent():
    """2026-11-23 ($6.00 x 120,000 / 255,000 x 1.05 = $2.96): a signed lease that starts after as-of
    is vacant today, so its blank rent never pulls the fallback market rent down; with a rent, that rent is evidence."""
    from datetime import date

    from avm.cli.batch import market_rent_from_contract
    from avm.contracts import RentBasis, RentRollRow

    a_uta = __import__("types").SimpleNamespace
    uta = a_uta(market_rent=None, model_copy=lambda update: a_uta(**update))
    a = a_uta(unit_types={"warehouse": uta}, model_copy=lambda update: a_uta(**update))

    def row(suite, rent, start, area):
        return RentRollRow(suite_id=suite, tenant_name="Fakeco Logistics", area_sf=area, rent_psf=rent,
                           rent_basis=RentBasis.PSF_YEAR, lease_start=start, lease_exp=date(2036, 10, 31),
                           unit_type="warehouse")

    rows = [row("2", 6.00, date(2021, 1, 1), 120_000), row("1", None, date(2026, 11, 1), 135_000)]
    out = market_rent_from_contract(a, rows, "rr.csv", as_of=date(2026, 9, 30)).unit_types
    assert out["warehouse"].market_rent.value == round(6.00 * 1.05, 4)
    # before the change (no as_of): the blank-rent suite pooled at no rent -> $2.96
    old = market_rent_from_contract(a, rows, "rr.csv").unit_types
    assert round(old["warehouse"].market_rent.value, 2) == 2.96


def test_appraisal_market_rent_grown_before_the_in_place_fallback():
    """2026-11-23: the appraisal's market rent, grown to as-of, fills a missing market rent before the rent roll's
    contract rent x 1.05 (V-IN-35); an appraisal older than APPRAISAL_MARKET_RENT_MAX_YEARS is not used."""
    from datetime import date
    from types import SimpleNamespace as NS

    from avm.cli.batch import market_rent_from_appraisal
    from avm.contracts import GrowthSchedule, MarketRentEntry, Provenance, SourceType, Sourced

    growth = GrowthSchedule.model_validate({"rates": [{"value": 0.03, "unit": "rate",
                                                        "prov": {"source_type": "default"}}]})
    uta = NS(market_rent=None, model_copy=lambda update: NS(**update))
    a = NS(unit_types={"warehouse": uta, "office": uta}, market_rent_growth=growth,
           model_copy=lambda update: NS(**{**a.__dict__, **update}))
    rent = Sourced[float](value=5.50, unit="usd_psf_year", prov=Provenance(source_type=SourceType.APPRAISAL))
    ex = NS(market_rent=(MarketRentEntry(unit_type="warehouse", rent=rent),),
            effective_date=NS(value=date(2024, 12, 31)))
    out = market_rent_from_appraisal(a, ex, date(2026, 12, 31)).unit_types
    assert out["warehouse"].market_rent.value == round(5.50 * 1.03 ** 2, 4)
    assert out["warehouse"].market_rent.prov.resolution_level == "appraisal_grown"
    assert out["office"].market_rent is None  # no appraisal entry for the type: left to the in-place fallback
    ex.effective_date = NS(value=date(2020, 12, 31))  # six years old: not used
    assert market_rent_from_appraisal(a, ex, date(2026, 12, 31)).unit_types["warehouse"].market_rent is None
