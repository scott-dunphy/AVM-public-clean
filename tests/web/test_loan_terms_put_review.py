"""The loan-terms override PUT and the preview take a JSON object: a non-object body is a 400 and a bad as_of a 422,
not a server error (loan-area review).  Test client and a temp data root only."""

from __future__ import annotations

from tests.web.test_loan_terms_api import client  # noqa: F401 - the fixture


def test_a_put_whose_body_is_not_an_object_is_a_400(client):
    c, _ = client
    r = c.put("/api/loans/office_001/loan-terms", json=[1, 2, 3])
    assert r.status_code == 400, r.text


def test_a_put_with_a_bad_as_of_is_a_422(client):
    c, _ = client
    r = c.put("/api/loans/office_001/loan-terms",
              json={"reviewed_by": "Reviewer One", "as_of": "2026-13-45", "terms": {"note_rate": 0.061}})
    assert r.status_code == 422, r.text
    assert "as_of must be an ISO date" in r.text


def test_a_preview_whose_body_is_not_an_object_is_a_400(client):
    c, _ = client
    r = c.post("/api/loans/office_001/loan-schedule/preview", json="nope")
    assert r.status_code == 400, r.text
