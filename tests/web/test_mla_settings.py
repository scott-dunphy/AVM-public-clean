"""MLA v2 web settings (2026-11-26): the folder-batch save allow-list takes the appraisal leasing settings the Batches
page sends, and the pages and the Monitor MLA tab carry the controls.  No network, no model."""

from __future__ import annotations

import importlib.util
import socket
from pathlib import Path

import pytest

from tests.ingest.collateral_fakes import fake_factory, office_backend, write_office_docs

_conf = importlib.util.spec_from_file_location("avm_cli_conftest_for_mla_settings",
                                               Path(__file__).resolve().parents[1] / "cli" / "conftest.py")
cli_conf = importlib.util.module_from_spec(_conf)
_conf.loader.exec_module(cli_conf)

STATIC = Path(__file__).resolve().parents[2] / "avm" / "web" / "static"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def _blocked(*a, **k):
        raise RuntimeError("network access attempted in an MLA settings test")

    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_folder_batch_save_allows_the_mla_settings(tmp_path):
    from fastapi.testclient import TestClient

    from avm.web import create_app

    root = cli_conf.make_root(tmp_path, loans=("office_001",))
    folder = tmp_path / "Portfolio Q4"
    write_office_docs(folder / "Test Office Tower (A)")
    app = create_app(data_root=root)
    app.state.prepare_provider_factory = fake_factory(root, office_backend())
    body = {"folder": str(folder), "as_of": "2025-12-31", "hold_years": 10, "frequency": "annual",
            "discount_timing": "end", "ncreif_vintage": "2026Q3", "recovery_mode": "modeled",
            "market_rent_from_appraisal": True, "leasing_terms_from_appraisal": True, "mla_mode": "average"}
    with TestClient(app, base_url="http://127.0.0.1") as c:
        assert c.post("/api/folder-batches/pf", json=body).status_code == 200
        assert c.post("/api/folder-batches/pf", json={**body, "leasing_terms_from_appraisal": None, "mla_mode": None}
                      ).status_code == 200
        r = c.post("/api/folder-batches/pf", json={**body, "not_a_setting": 1})
        assert r.status_code == 422 and "not_a_setting" in r.json()["detail"]


def test_pages_carry_the_mla_controls_and_the_monitor_tab_the_v2_tables():
    batches, valuate = (STATIC / "batches.html").read_text(), (STATIC / "valuate.html").read_text()
    # 2026-11-26 simplification: one "Use the appraisal for" select on each page; the MLA mode radios stay
    assert 'id="fb-use"' in batches and 'id="fb-mm-box"' in batches and 'name="fb-mm"' in batches
    assert 'id="v-use"' in valuate and 'id="v-mm-box"' in valuate and 'name="v-mm"' in valuate
    assert "grown by the rent index)" not in batches and "grown by the rent index)" not in valuate
    assert "leasing_terms_from_appraisal" in (STATIC / "valuate.js").read_text()
    assert "mla_mode" in (STATIC / "folder_batch.js").read_text()
    tabs = (STATIC / "monitor_tabs.js").read_text()
    for token in ("appraisal_mla_profiles", "appraisal_mla_assignments", "mla_matches", "market_rent_renewal",
                  "dollar_basis_date"):
        assert token in tabs
    assert "the valuation does not use them" not in tabs
