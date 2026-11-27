"""Web test fixtures: a fake data root, a synced registry and a TestClient."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "avm_store_fakes_web", Path(__file__).resolve().parent.parent / "store" / "_fakes.py"
)
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)


@pytest.fixture
def fake():
    return fakes


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def data_root(tmp_path) -> Path:
    return fakes.make_data_root(tmp_path / "data")


@pytest.fixture
def app(data_root):
    from avm.store import AssumptionRepo, LocalFolder, load_catalog
    from avm.store.sync import sync_all
    from avm.web import create_app

    app = create_app(data_root=data_root)
    docs = LocalFolder(data_root)
    AssumptionRepo(app.state.db, load_catalog(docs)).import_csv(docs, editor="seed")
    sync_all(app.state.db, docs)
    return app


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c
