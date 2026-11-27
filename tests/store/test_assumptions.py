"""Assumption library versions: edits append, old versions never change, runs keep their revision."""

from __future__ import annotations

import sqlite3

import pytest

from avm.store import AssumptionRepo, LibraryEditError, RegistryRepo, StaleVersionError
from avm.store.assumptions import HOUSE, NO_CBSA


def _cell(repo, field, property_type=None, cbsa=None, year_index=None):
    rows = repo.grid(property_type or HOUSE, cbsa or NO_CBSA, field)
    rows = [r for r in rows if r["year_index"] == year_index]
    assert len(rows) == 1, rows
    return rows[0]


def _raw_versions(db, cell_id):
    with db.read() as con:
        return [dict(r) for r in con.execute("SELECT * FROM assumption_versions WHERE cell_id = ? ORDER BY version",
                                             (cell_id,))]


def test_import_and_reimport_is_noop(repo, docs, fake):
    assert repo.latest_revision() == 1
    assert len(repo.grid()) == len(fake.ASSUMPTION_ROWS)
    again = repo.import_csv(docs, editor="seed")
    assert (again.revision, again.created, again.updated, again.unchanged) == (None, 0, 0, len(fake.ASSUMPTION_ROWS))
    assert repo.latest_revision() == 1
    rev = repo.revisions()[0]
    assert rev["kind"] == "import" and rev["source_path"] == "reference/assumptions/assumptions.csv"
    assert len(rev["source_sha256"]) == 64


def test_edit_creates_new_version_and_keeps_old(repo, db):
    c = _cell(repo, "discount_rate", "office", fake_cbsa := "99901")
    before = _raw_versions(db, c["cell_id"])
    res = repo.edit(c["cell_id"], {"base": 0.0825, "source": "fake broker panel v2", "as_of": "2099-02-01"},
                    editor="analyst", reason="new survey")
    assert res["version"] == 2 and res["revision"] == 2
    after = _raw_versions(db, c["cell_id"])
    assert after[0] == before[0]  # version 1 is byte-for-byte unchanged
    assert [v["version"] for v in after] == [1, 2]
    assert after[1]["base"] == 0.0825 and after[1]["low"] == 0.07 and after[1]["editor"] == "analyst"
    assert after[1]["reason"] == "new survey" and after[1]["as_of"] == "2099-02-01"
    now = _cell(repo, "discount_rate", "office", fake_cbsa)
    assert now["base"] == 0.0825 and now["version"] == 2
    hist = repo.history(c["cell_id"])
    assert [h["version"] for h in hist] == [2, 1]


def test_versions_are_immutable_in_the_database(repo, db):
    c = _cell(repo, "exit_cap_rate")
    for sql in ("UPDATE assumption_versions SET base = 0.5 WHERE cell_id = ?",
                "DELETE FROM assumption_versions WHERE cell_id = ?",
                "UPDATE assumption_cells SET field = 'x' WHERE id = ?",
                "DELETE FROM assumption_cells WHERE id = ?"):
        with pytest.raises(sqlite3.DatabaseError, match="immutable"):
            with db.write() as con:
                con.execute(sql, (c["cell_id"],))
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        with db.write() as con:
            con.execute("UPDATE library_revisions SET editor = 'someone else'")
    assert _cell(repo, "exit_cap_rate")["base"] == 0.07


def test_old_run_still_shows_the_version_it_used(repo, db):
    reg = RegistryRepo(db)
    run_id, _ = reg.register_run("2099Q1", "k1", library_revision=repo.latest_revision())
    c = _cell(repo, "discount_rate", "office", "99901")
    repo.edit(c["cell_id"], {"base": 0.09}, editor="analyst", reason="market moved")
    run = reg.run(run_id)
    assert run["library_revision"] == 1 and run["library_revision_source"] == "registered"
    old = [r for r in repo.grid("office", "99901", "discount_rate", revision=run["library_revision"])]
    assert old[0]["base"] == 0.08 and old[0]["version"] == 1
    assert _cell(repo, "discount_rate", "office", "99901")["base"] == 0.09
    old_rows = dict((r.field, r.base) for _, r in repo.rows_at(1) if r.cbsa_code == "99901")
    assert old_rows["discount_rate"] == 0.08


def test_stale_edit_is_refused(repo):
    c = _cell(repo, "exit_cap_rate")
    repo.edit(c["cell_id"], {"base": 0.072}, editor="a", reason="first", expected_version=1)
    with pytest.raises(StaleVersionError):
        repo.edit(c["cell_id"], {"base": 0.073}, editor="b", reason="second", expected_version=1)
    assert [h["version"] for h in repo.history(c["cell_id"])] == [2, 1]


@pytest.mark.parametrize(
    ("values", "match"),
    [
        ({"low": 0.09}, "low <= base"),
        ({"base": 0.5, "high": 0.6}, "bounds"),
        ({"source_quality": 7}, "source_quality"),
        ({"as_of": "not-a-date"}, "as_of"),
        ({"source": "  "}, "source"),
        ({"unit": "furlongs"}, "unit"),
        ({"field": "discount_rate"}, "not editable"),
        ({"base": 0.07}, "no change"),
    ],
)
def test_invalid_edits_are_refused(repo, values, match):
    c = _cell(repo, "exit_cap_rate")
    with pytest.raises(LibraryEditError, match=match):
        repo.edit(c["cell_id"], values, editor="a", reason="test edit")
    assert len(repo.history(c["cell_id"])) == 1
    assert repo.latest_revision() == 1


def test_edit_needs_editor_and_reason(repo):
    c = _cell(repo, "exit_cap_rate")
    with pytest.raises(LibraryEditError, match="editor"):
        repo.edit(c["cell_id"], {"base": 0.071}, editor=" ", reason="ok reason")
    with pytest.raises(LibraryEditError, match="reason"):
        repo.edit(c["cell_id"], {"base": 0.071}, editor="a", reason="")


def test_unknown_cell(repo):
    with pytest.raises(KeyError):
        repo.edit(10_000, {"base": 0.1}, editor="a", reason="nope")


def test_clear_optional_value(repo):
    c = _cell(repo, "discount_rate")
    repo.edit(c["cell_id"], {"notes": None, "high": None}, editor="a", reason="drop high")
    now = _cell(repo, "discount_rate")
    assert now["notes"] is None and now["high"] is None and now["low"] == 0.07


def test_import_of_changed_csv_versions_changed_rows_only(repo, docs, data_root, fake):
    rows = list(fake.ASSUMPTION_ROWS)
    rows[1] = rows[1].replace("0.06,0.07,0.085", "0.06,0.071,0.085")
    rows.append("office,,,TX,,,exit_cap_rate,,0.06,0.07,0.08,rate,fake state row,2099-01-01,2,")
    (data_root / "reference/assumptions/assumptions.csv").write_text(fake.assumptions_csv(tuple(rows)))
    res = repo.import_csv(docs, editor="seed2")
    assert (res.revision, res.created, res.updated) == (2, 1, 1)
    assert _cell(repo, "exit_cap_rate")["version"] == 2


def test_add_cell_and_duplicate(repo):
    res = repo.add_cell({"property_type": "office", "cbsa_code": "99903", "field": "exit_cap_rate", "base": 0.07,
                         "low": 0.065, "high": 0.08, "unit": "rate", "source": "fake panel", "as_of": "2099-01-01",
                         "source_quality": 3}, editor="a", reason="new market")
    assert res["version"] == 1
    assert repo.grid("office", "99903")[0]["base"] == 0.07
    with pytest.raises(LibraryEditError, match="already exists"):
        repo.add_cell({"property_type": "office", "cbsa_code": "99903", "field": "exit_cap_rate", "base": 0.07,
                       "unit": "rate", "source": "x", "as_of": "2099-01-01", "source_quality": 3},
                      editor="a", reason="dup")
    with pytest.raises(LibraryEditError, match="not in field_catalog"):
        repo.add_cell({"field": "made_up", "base": 1, "unit": "rate", "source": "x", "as_of": "2099-01-01",
                       "source_quality": 3}, editor="a", reason="bad field")
    with pytest.raises(LibraryEditError, match="year_index"):
        repo.add_cell({"field": "exit_cap_rate", "year_index": 3, "base": 0.07, "unit": "rate", "source": "x",
                       "as_of": "2099-01-01", "source_quality": 3, "state": "TX"}, editor="a", reason="bad year")


def test_edit_log(repo, db):
    c = _cell(repo, "exit_cap_rate")
    repo.edit(c["cell_id"], {"base": 0.072}, editor="analyst", reason="log me")
    log = RegistryRepo(db).edits("assumption_cell", c["cell_id"])
    assert log[0]["action"] == "new_version" and log[0]["editor"] == "analyst" and log[0]["reason"] == "log me"
    assert log[0]["detail"]["before"]["base"] == 0.07 and log[0]["detail"]["after"]["base"] == 0.072
    with pytest.raises(sqlite3.DatabaseError, match="immutable"):
        with db.write() as con:
            con.execute("DELETE FROM admin_edits")


def test_direction_comes_from_catalog(repo):
    assert _cell(repo, "exit_cap_rate")["direction"] == "lower_better"
    assert repo.grid("multifamily")[0]["direction"] == "higher_better"


def test_rows_feed_the_reference_library(repo, docs):
    """rows_at() builds an AssumptionLibrary without touching assumptions.csv (read-only use of avm.reference)."""
    from avm.reference.library import AssumptionLibrary

    lib = AssumptionLibrary(repo.rows_at(), repo.catalog)
    assert len(lib.rows) == len(repo.grid())


def test_export_round_trips(repo, db, docs, tmp_path):
    from avm.store import Database, LocalFolder

    text = repo.export_csv_text()
    root = tmp_path / "export"
    (root / "reference/assumptions").mkdir(parents=True)
    (root / "reference/assumptions/assumptions.csv").write_text(text)
    other = AssumptionRepo(Database(tmp_path / "other.sqlite"), repo.catalog)
    other.import_csv(LocalFolder(root), editor="x")
    strip = lambda rows: [r.model_dump() for _, r in rows]  # noqa: E731
    assert strip(other.rows_at()) == strip(repo.rows_at())


def test_facets(repo):
    f = repo.facets()
    assert f["property_types"] == ["multifamily", "office"]
    assert f["cbsa_codes"] == ["99901"]
