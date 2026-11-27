"""Regression tests for the cli/store/web review fixes."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from avm.cli.batch import BatchError, run_batch
from tests.cli.conftest import FIXED_RUN_AT, LABEL, make_root

LOANS = ("office_001", "multifamily_001")
RUN_AS_OF = date(2026, 3, 31)  # differs from the manifest's 2026-09-30


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB", "AVM_NO_MODEL_CALLS"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def root(tmp_path) -> Path:
    return make_root(tmp_path, LOANS)


def _clock():
    return FIXED_RUN_AT


def _out(root: Path) -> Path:
    return root / "batches" / LABEL / "output"


def _as_of_by_loan(root: Path) -> dict[str, str]:
    with (_out(root) / "valuations.csv").open(newline="") as f:
        return {r["loan_id"]: r["as_of"] for r in csv.DictReader(f)}


# batch.py:798 - a partial rerun with a per-run as_of checks the kept loans at that same as_of


def test_partial_rerun_at_the_full_runs_as_of_is_accepted(root):
    run_batch(root, LABEL, clock=_clock, as_of=RUN_AS_OF)
    run_batch(root, LABEL, clock=_clock, loans=["office_001"], as_of=RUN_AS_OF)
    assert set(_as_of_by_loan(root).values()) == {RUN_AS_OF.isoformat()}
    rm = json.loads((_out(root) / "run_manifest.json").read_text())
    assert rm["reference_vintages"]["as_of"] == RUN_AS_OF.isoformat()


def test_partial_rerun_at_another_as_of_is_refused(root):
    run_batch(root, LABEL, clock=_clock)  # manifest as_of
    with pytest.raises(BatchError, match="as_of"):
        run_batch(root, LABEL, clock=_clock, loans=["office_001"], as_of=RUN_AS_OF)
    assert set(_as_of_by_loan(root).values()) == {"2026-09-30"}  # output untouched


def test_partial_rerun_without_as_of_after_a_per_run_as_of_is_refused(root):
    run_batch(root, LABEL, clock=_clock, as_of=RUN_AS_OF)
    with pytest.raises(BatchError, match="as_of"):
        run_batch(root, LABEL, clock=_clock, loans=["office_001"])


# web/app.py:693 - POST /api/runs/batch runs the synchronous batch off the event loop


def test_api_run_batch_does_not_block_the_event_loop(root, monkeypatch):
    import asyncio

    from fastapi.testclient import TestClient

    from avm.web import app as web_app
    from avm.web import create_app

    seen = {}
    real = web_app.run_batch

    def spy(*a, **k):
        try:
            asyncio.get_running_loop()
            seen["on_loop"] = True
        except RuntimeError:
            seen["on_loop"] = False
        return real(*a, **k)

    monkeypatch.setattr(web_app, "run_batch", spy)
    app = create_app(data_root=root)
    with TestClient(app, base_url="http://127.0.0.1") as c:
        r = c.post("/api/runs/batch", json={"batch": LABEL, "as_of": "2026-09-30"})
    assert r.status_code == 201, r.text
    assert seen == {"on_loop": False}


# batch.py:103 - suites whose rent is given as a whole-suite total count as leased


def test_market_rent_from_contract_counts_total_rent_rows():
    from types import SimpleNamespace as R

    from avm.cli.batch import market_rent_from_contract
    from avm.contracts import RentBasis

    uta = R(market_rent=None, model_copy=lambda update: R(**update))
    a = R(unit_types={"office": uta, "flex": uta}, model_copy=lambda update: R(**update))
    rows = [R(unit_type="office", rent_psf=5_000.0, rent_basis=RentBasis.TOTAL_MONTH, area_sf=2_000, tenant_name="Co"),
            R(unit_type="flex", rent_psf=30_000.0, rent_basis=RentBasis.TOTAL_YEAR, area_sf=1_000, tenant_name="Fx")]
    out = market_rent_from_contract(a, rows, "rent_roll/x.csv").unit_types
    assert out["office"].market_rent.value == round(30.0 * 1.05, 4)  # 5,000/mo x 12 / 2,000 SF
    assert out["flex"].market_rent.value == round(30.0 * 1.05, 4)


def test_market_rent_from_contract_spreads_a_tenants_rent_over_all_its_suites():
    """2026-11-23, user: a tenant's rent for several floors is often on one suite, the others at zero.  Its rent is
    spread over all its space, not counted as if the one suite earned it alone."""
    from types import SimpleNamespace as R

    from avm.cli.batch import market_rent_from_contract
    from avm.contracts import RentBasis

    uta = R(market_rent=None, model_copy=lambda update: R(**update))
    a = R(unit_types={"office": uta}, model_copy=lambda update: R(**update))
    psf = RentBasis.PSF_YEAR
    rows = [R(unit_type="office", rent_psf=90.0, rent_basis=psf, area_sf=1_000, tenant_name="Acme"),  # 3 floors' rent
            R(unit_type="office", rent_psf=None, rent_basis=psf, area_sf=1_000, tenant_name="ACME "),
            R(unit_type="office", rent_psf=0.0, rent_basis=psf, area_sf=1_000, tenant_name="acme"),
            R(unit_type="office", rent_psf=30.0, rent_basis=psf, area_sf=1_000, tenant_name="Other"),
            R(unit_type="office", rent_psf=None, rent_basis=psf, area_sf=5_000, tenant_name="VACANT")]
    out = market_rent_from_contract(a, rows, "rent_roll/x.csv").unit_types
    assert out["office"].market_rent.value == round(30.0 * 1.05, 4)  # (90k + 30k) / 4,000 SF, not 60


def test_market_rent_pooled_tenant_only_on_types_it_pays_and_unnamed_never_pooled():
    """Code review 2026-11-23: a tenant paying on its retail suite does not drag the office type to 0; unnamed
    occupied suites (the TENANT placeholder) are not one tenant."""
    from types import SimpleNamespace as R

    from avm.cli.batch import market_rent_from_contract
    from avm.contracts import RentBasis

    uta = R(market_rent=None, model_copy=lambda update: R(**update))
    a = R(unit_types={"office": uta, "retail": uta}, model_copy=lambda update: R(**update))
    psf = RentBasis.PSF_YEAR
    rows = [R(unit_type="retail", rent_psf=100.0, rent_basis=psf, area_sf=1_000, tenant_name="Acme"),
            R(unit_type="office", rent_psf=0.0, rent_basis=psf, area_sf=4_000, tenant_name="acme"),
            R(unit_type="office", rent_psf=30.0, rent_basis=psf, area_sf=1_000, tenant_name="Other"),
            R(unit_type="office", rent_psf=40.0, rent_basis=psf, area_sf=1_000, tenant_name="TENANT"),
            R(unit_type="office", rent_psf=0.0, rent_basis=psf, area_sf=1_000, tenant_name="TENANT")]
    out = market_rent_from_contract(a, rows, "rent_roll/x.csv").unit_types
    assert out["office"].market_rent.value == round(35.0 * 1.05, 4)  # (30k + 40k) / 2,000 SF
    assert out["retail"].market_rent.value == round(100.0 * 1.05, 4)


def test_appraisal_mla_loader_uses_this_appraisals_read_only(tmp_path):
    from avm.cli.batch import _appraisal_mla
    from avm.ingest.readers import file_sha256

    pdf = tmp_path / "appraisal.pdf"
    pdf.write_bytes(b"%PDF-1.4 x")
    p = tmp_path / "appraisal_mla.json"
    e = {"name": "recovery_structure", "space_type": "office", "text": "net"}
    p.write_text(json.dumps({"appraisal_sha256": file_sha256(pdf), "read": True, "found": True, "entries": [e]}))
    assert _appraisal_mla(p, pdf) == (e,)
    p.write_text(json.dumps({"appraisal_sha256": "0" * 64, "read": True, "found": True, "entries": [e]}))
    assert _appraisal_mla(p, pdf) == ()  # an earlier appraisal's read
    assert _appraisal_mla(tmp_path / "missing.json", pdf) == ()
