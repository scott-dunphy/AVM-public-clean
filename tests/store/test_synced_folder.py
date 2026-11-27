"""Startup refuses a database under a synced folder unless AVM_ALLOW_SYNCED_DB=1."""

from __future__ import annotations

import os

import pytest

from avm.store import Database, SyncedFolderError
from avm.store.config import sync_marker

SYNCED = [
    "OneDrive - Fake Co/avm",
    "OneDrive/avm",
    "Fake Co/SharePoint - Valuations",
    "Dropbox/avm",
    "iCloud Drive/avm",
    "Library/Mobile Documents/com~apple~CloudDocs/avm",
    "Library/CloudStorage/GoogleDrive-fake/avm",
    "onedrive/lowercase",
]


@pytest.mark.parametrize("sub", SYNCED)
def test_refuses_synced_path(tmp_path, sub):
    path = tmp_path / sub / "app.sqlite"
    with pytest.raises(SyncedFolderError, match="AVM_ALLOW_SYNCED_DB"):
        Database(path)
    assert not path.exists()


@pytest.mark.parametrize("value", ["0", "true", "yes", ""])
def test_override_must_be_exactly_1(tmp_path, monkeypatch, value):
    monkeypatch.setenv("AVM_ALLOW_SYNCED_DB", value)
    with pytest.raises(SyncedFolderError):
        Database(tmp_path / "OneDrive" / "app.sqlite")


def test_override_allows_synced_path(tmp_path, monkeypatch):
    monkeypatch.setenv("AVM_ALLOW_SYNCED_DB", "1")
    db = Database(tmp_path / "OneDrive" / "app.sqlite")
    assert db.path.exists()


def test_local_path_is_allowed(tmp_path):
    assert sync_marker(tmp_path / "data" / "app.sqlite") is None
    assert Database(tmp_path / "data" / "app.sqlite").path.exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="no symlinks")
def test_symlink_into_synced_folder_is_refused(tmp_path):
    real = tmp_path / "Dropbox" / "avm"
    real.mkdir(parents=True)
    link = tmp_path / "local_looking"
    link.symlink_to(real, target_is_directory=True)
    with pytest.raises(SyncedFolderError):
        Database(link / "app.sqlite")


def test_check_runs_on_every_connection(tmp_path, monkeypatch):
    monkeypatch.setenv("AVM_ALLOW_SYNCED_DB", "1")
    db = Database(tmp_path / "SharePoint" / "app.sqlite")
    monkeypatch.delenv("AVM_ALLOW_SYNCED_DB")
    with pytest.raises(SyncedFolderError):
        with db.read():
            pass


def test_env_db_path_is_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("AVM_DB_PATH", str(tmp_path / "OneDrive" / "app.sqlite"))
    with pytest.raises(SyncedFolderError):
        Database()
