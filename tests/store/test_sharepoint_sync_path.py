"""S10: SharePoint libraries synced by OneDrive are synced folders, even when no marker word is in the path.

OneDrive syncs a SharePoint library to ``%USERPROFILE%\\<Tenant>\\<Site> - <Library>``, so a
database under ``...\\Contoso Ltd\\Site - Documents\\`` has no ``onedrive``/``sharepoint`` word.
"""

from __future__ import annotations

import pytest

from avm.store.config import SyncedFolderError, check_not_synced, sync_marker


@pytest.fixture(autouse=True)
def _no_override(monkeypatch):
    monkeypatch.delenv("AVM_ALLOW_SYNCED_DB", raising=False)


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\alice\Contoso Ltd\Site - Documents\avm_data\app.sqlite",  # the sample from the review
        r"C:\Users\alice\Contoso Ltd\Site - Shared Documents\app.sqlite",
        r"C:\Users\alice\Contoso Ltd\Site - Documents (2)\app.sqlite",
        r"C:\Users\alice\Contoso Ltd\Credit Team - Records\Loans\app.sqlite",  # any library name, at the sync depth
        "/Users/alice/Contoso Ltd/Site - Documents/app.sqlite",
        "/home/alice/Contoso Ltd/Credit Team - Records/app.sqlite",
    ],
)
def test_sharepoint_library_path_is_a_synced_folder(path):
    assert sync_marker(path) is not None
    with pytest.raises(SyncedFolderError):
        check_not_synced(path)


@pytest.mark.parametrize(
    "path",
    [
        "/path/to/AVM/avm_data/app.sqlite",
        "/var/lib/avm/app.sqlite",
        r"D:\AVM\data\app.sqlite",
        r"C:\Users\alice\Documents\Notes\app.sqlite",  # a dash-free folder under Documents
    ],
)
def test_ordinary_local_paths_are_not_flagged(path):
    assert sync_marker(path) is None
    check_not_synced(path)


def test_onedrive_cloudstorage_still_flagged():
    path = "/Users/alice/Library/CloudStorage/OneDrive-ContosoLtd/Site - Documents/app.sqlite"
    assert sync_marker(path) is not None


def test_override_still_allows(monkeypatch):
    monkeypatch.setenv("AVM_ALLOW_SYNCED_DB", "1")
    check_not_synced(r"C:\Users\alice\Contoso Ltd\Site - Documents\app.sqlite")
