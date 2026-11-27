"""A rent or dollar term is never stored as text (2026-11-27, user): the app rejects a text rent, so it is left out."""

from avm.ai.documents import validate_mla_v4


def _reply(terms):
    return {
        "found": True, "note": "",
        "profiles": [{"profile_id": "P1", "label": "Office", "scope": "space_type", "space_type": "office",
                      "basis": "dcf_input", "floors": "", "size_min_sf": "", "size_max_sf": "", "area_sf": "",
                      "page": 1, "quote": "Office market leasing assumptions"}],
        "terms": [dict({"profile_id": "P1", "name": "market_rent", "value": "12.50", "unit": "usd_psf_year",
                        "from_year": 0, "to_year": 0, "page": 1, "quote": "Office rent $12.50"}, **t) for t in terms],
        "assignments": [],
    }


def test_text_market_rent_is_left_out_not_stored():
    out = validate_mla_v4(_reply([{"value": "$12.50/SF NNN", "unit": "text"}]), {1})
    assert not [t for t in out.terms if t.name == "market_rent"]
    assert "market_rent printed as text" in out.note


def test_unparseable_market_rent_is_left_out_not_stored():
    out = validate_mla_v4(_reply([{"value": "10 to 12", "unit": "usd_psf_year"}]), {1})
    assert not [t for t in out.terms if t.name == "market_rent"]
    assert "left out" in out.note


def test_numeric_market_rent_is_stored_as_a_number():
    out = validate_mla_v4(_reply([{"value": "12.50", "unit": "usd_psf_year"}]), {1})
    rent = next(t for t in out.terms if t.name == "market_rent")
    assert rent.value == 12.5 and rent.unit == "usd_psf_year" and rent.text == ""


def test_other_text_term_is_still_kept_as_printed():
    out = validate_mla_v4(_reply([{"name": "recovery_type", "value": "NNN", "unit": "text"}]), {1})
    rec = next(t for t in out.terms if t.name == "recovery_type")
    assert rec.unit == "text" and rec.text == "NNN"
