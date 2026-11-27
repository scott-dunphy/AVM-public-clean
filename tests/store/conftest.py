"""Store test fixtures: a fake data root in tmp_path and a migrated database."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("avm_store_fakes", Path(__file__).with_name("_fakes.py"))
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)


@pytest.fixture
def fake():
    """The fake-data module (``tests/store/_fakes.py``)."""
    return fakes


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for k in ("AVM_DATA_ROOT", "AVM_DB_PATH", "AVM_ALLOW_SYNCED_DB"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def data_root(tmp_path) -> Path:
    return fakes.make_data_root(tmp_path / "data")


@pytest.fixture
def db(tmp_path):
    from avm.store import Database

    return Database(tmp_path / "db" / "app.sqlite")


@pytest.fixture
def docs(data_root):
    from avm.store import LocalFolder

    return LocalFolder(data_root)


@pytest.fixture
def repo(db, docs):
    from avm.store import AssumptionRepo, load_catalog

    r = AssumptionRepo(db, load_catalog(docs))
    r.import_csv(docs, editor="seed")
    return r
