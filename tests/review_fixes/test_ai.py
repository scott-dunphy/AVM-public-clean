"""Regression tests for the avm/ai review fixes (rent-roll date text,
stated percentages, http backend config, audit on a late backend error)."""

from __future__ import annotations

import json

import pytest

from avm.ai.backends import build_backend
from avm.ai.documents import validate_rent_roll
from avm.ai.errors import BackendConfigError, BackendError, ProposalRejected


from tests.ai.fakes import (  # noqa: F401  (extraction_request is a fixture)
    GOOD_EXTRACTION,
    CapturingBackend,
    extraction_request,
    make_provider,
)

# ---------------------------------------------------------------- rent-roll date text and stated percents


def _rr(lease_exp: str = "", stated: list | None = None) -> dict:
    from avm.ai.documents import RR_DATE_FIELDS, RR_NUM_FIELDS, RR_TEXT_FIELDS

    row = {"row_no": 1, "status": "occupied", **{k: "" for k in RR_TEXT_FIELDS + RR_NUM_FIELDS + RR_DATE_FIELDS}}
    row.update(suite_id="101", lease_exp=lease_exp)
    return {"rows": [row], "stated": stated or [], "tie_out": []}



@pytest.mark.parametrize("text", ["M/M", "TBD", "MO-MO", "Month to month (MTM)", "mtm", "M2M"])
def test_lease_end_text_is_mtm_not_a_rejection(text):
    prop = validate_rent_roll(_rr(text), {1})
    assert prop.rows[0].lease_exp is None


@pytest.mark.parametrize("text", ["12/31/2026", "2026-13-01"])
def test_lease_end_with_digits_that_is_not_iso_is_blank_and_recorded(text):
    """Batches run unattended (2026-11-25): an unreadable date cell is blank on its row and recorded in unread_terms
    (warned as RR-DATE-UNREAD by the prepare step); the rent roll is not rejected."""
    row = validate_rent_roll(_rr(text), {1}).rows[0]
    assert row.lease_exp is None and row.unread_terms == {"lease_exp": text}


def test_stated_percent_value_is_accepted():
    stated = [{"figure": "occupancy_pct", "value": "97.7%", "page": 1, "quote": "Occupancy 97.7%"}]
    prop = validate_rent_roll(_rr("2027-01-31", stated), {1})
    assert prop.stated[0].value == pytest.approx(97.7)
    with pytest.raises(ProposalRejected):  # only the occupancy percent is read with a % sign
        validate_rent_roll(_rr("", [{**stated[0], "figure": "loss_to_lease", "value": "3%"}]), {1})


@pytest.mark.parametrize("field,value", [("base_year", "19"), ("base_year", "FY19"), ("base_year", "2019/2020"),
                                         ("pro_rata_share", "4.5"),
                                         ("recoveries_monthly", "n/a")])
def test_an_odd_recovery_term_is_blank_not_a_rejection(field, value):
    """Code review 2026-11-23: the optional recovery terms never reject the rent roll."""
    d = _rr("2027-01-31")
    d["rows"][0][field] = value
    prop = validate_rent_roll(d, {1})
    assert getattr(prop.rows[0], field) is None
    d["rows"][0].update(base_year="2019", pro_rata_share="0.045")
    row = validate_rent_roll(d, {1}).rows[0]
    assert row.base_year == 2019 and row.pro_rata_share == 0.045


def test_rejected_then_valid_attempt_is_recorded(extraction_request):  # noqa: F811
    answers = iter(["not json", json.dumps(GOOD_EXTRACTION)])
    provider = make_provider(CapturingBackend(lambda body: next(answers)))
    provider.extract_document(extraction_request)
    report = provider.last_audit.validation_report
    assert report["schema_valid"] is True and len(report["attempt_errors"]) == 1


# ---------------------------------------------------------------- http backend config


ENV = {"AVM_AI_ENDPOINT": "https://ai.example.invalid/v1", "AVM_AI_MODEL": "m"}


def test_http_backend_takes_the_configured_timeout():
    b = build_backend({"enabled": True, "backend": "http", "timeout": 900}, env=ENV)
    assert b.timeout == 900
    assert build_backend({"enabled": True, "backend": "http", "use_batch": False}, env=ENV).timeout == 120.0


@pytest.mark.parametrize("extra", [{"use_batch": True}, {"effort": "high"}, {"fallbacks": ["x"]},
                                   {"effort_by_template": {"a": "low"}}])
def test_http_backend_rejects_unsupported_settings(extra):
    with pytest.raises(BackendConfigError):
        build_backend({"enabled": True, "backend": "http", **extra}, env=ENV)


# ---------------------------------------------------------------- audit on a late backend error


def test_backend_error_after_a_rejected_attempt_is_audited(tmp_path, extraction_request):  # noqa: F811
    calls = []

    def reply(body):
        calls.append(body)
        if len(calls) == 1:
            return "not json"
        raise BackendError("response truncated at max_tokens")

    backend = CapturingBackend(reply)
    audit = tmp_path / "audit"
    provider = make_provider(backend, audit_dir=audit)
    with pytest.raises(BackendError, match="truncated"):
        provider.extract_document(extraction_request)
    rec = provider.last_audit
    assert rec is not None and rec.status == "rejected" and rec.attempts == 2
    assert rec.response_raw == "not json"
    assert (audit / f"{rec.run_id}.json").exists()
    errs = rec.validation_report["attempt_errors"]
    assert len(errs) == 2 and "truncated" in errs[1]


def test_backend_error_on_first_attempt_is_not_audited(tmp_path, extraction_request):  # noqa: F811
    def reply(body):
        raise BackendError("connection refused")

    provider = make_provider(CapturingBackend(reply), audit_dir=tmp_path / "audit")
    with pytest.raises(BackendError):
        provider.extract_document(extraction_request)
    assert provider.last_audit is None and not (tmp_path / "audit").exists()


def test_mla_recovery_structure_is_metiq_classification():
    """extract_appraisal_mla.v3: a classified market recovery structure per space type; an unknown class is left out."""
    from avm.ai.documents import validate_mla

    def entry(name, value, unit="text"):
        return {"space_type_label": "Office", "space_type": "office", "name": name, "value": value, "unit": unit,
                "page": 1, "quote": "Office $27.00 FSG"}

    got = validate_mla({"found": True, "note": "", "assumptions": [
        entry("recovery_type", "FSG"), entry("recovery_structure", "base_year")]}, {1})
    assert [(e.name, e.text) for e in got.entries] == [("recovery_type", "FSG"), ("recovery_structure", "base_year")]
    got = validate_mla({"found": True, "note": "", "assumptions": [entry("recovery_structure", "modified gross")]}, {1})
    assert got.entries == ()
