"""WP4 acceptance: config loading (C.5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from avm.contracts import (
    DEFAULT_CONFIDENCE_DEDUCTIONS,
    DEFAULT_WEIGHTS,
    AiSettings,
    Approach,
    ConfidenceDeduction,
    Config,
    PropertyType,
    Severity,
)
from avm.reference import config

REPO = Path(__file__).resolve().parents[2]


def test_defaults_and_threshold_overrides(tmp_path, monkeypatch):
    # empty file and absent default file -> plan defaults
    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    assert config.load(empty) == Config()
    monkeypatch.setenv("AVM_DATA_ROOT", str(tmp_path / "no_root"))
    assert config.load() == Config()
    with pytest.raises(FileNotFoundError):
        config.load(tmp_path / "missing.yaml")
    cfg = Config()
    assert (cfg.hold_years, cfg.frequency.value, cfg.discount_timing.value) == (10, "annual", "end")
    assert (cfg.index.min_prop_count, cfg.index.embed_series) == (20, False)

    p = tmp_path / "avm.yaml"
    p.write_text(
        """
hold_years: 7
index: {sigma_base: 0.04, min_prop_count: 10}
weights:
  office: {dcf: 0.6, cap: 0.2, index: 0.2}
  industrial: {cap: 0.30, index: 0.25}
validation:
  V-IN-08: {threshold: 0.03}
  V-IN-32: {severity: info}
"""
    )
    c = config.load(p)
    assert c.hold_years == 7 and c.settings().hold_years == 7
    assert (c.index.sigma_base, c.index.min_prop_count, c.index.sigma_cap) == (0.04, 10, 0.25)
    # threshold / severity overrides, defaults otherwise
    assert config.threshold(c, "V-IN-08", 0.02) == 0.03
    assert config.threshold(c, "V-IN-13", 6.0) == 6.0
    assert config.severity(c, "V-IN-32", "warn") is Severity.INFO
    assert config.severity(c, "V-IN-08", "fail") is Severity.FAIL
    # weights merge over the defaults (whole type and partial type)
    assert c.weights[PropertyType.OFFICE] == {Approach.DCF: 0.6, Approach.CAP: 0.2, Approach.INDEX: 0.2}
    assert c.weights[PropertyType.INDUSTRIAL] == {Approach.DCF: 0.45, Approach.CAP: 0.30, Approach.INDEX: 0.25}
    assert c.weights[PropertyType.MALL] == DEFAULT_WEIGHTS[PropertyType.MALL]
    assert config.config_hash(c) != config.config_hash(Config())


# Deliberate, user-approved departures of the shipped avm.yaml from the plan defaults (``Config()``).
# Any other drift in the shipped file must fail ``test_shipped_config_equals_defaults``.
SHIPPED_AI_OVERRIDE = AiSettings(
    enabled=True,
    backend="anthropic",
    model="claude-sonnet-5-5",
    allow_document_text=True,
)
SHIPPED_EXTRA_DEDUCTION = ConfidenceDeduction(flag_code="V-APP-03", approach=Approach.INDEX, deduction=0.30)
INTENDED_OVERRIDES = frozenset({"ai", "confidence_deductions"})


def _shipped_expected() -> Config:
    """``Config()`` plus the documented overrides (V-APP-03 is listed just before V-APP-01)."""
    deds = list(DEFAULT_CONFIDENCE_DEDUCTIONS)
    pos = next(i for i, d in enumerate(deds) if d.flag_code == "V-APP-01")
    deds.insert(pos, SHIPPED_EXTRA_DEDUCTION)
    return Config(ai=SHIPPED_AI_OVERRIDE, confidence_deductions=tuple(deds))


def test_shipped_config_equals_defaults():
    """Shipped avm.yaml == ``Config()`` except the documented ``INTENDED_OVERRIDES``.

    The golden engine input uses ``Config().settings()``, so the engine projection must be unchanged.
    """
    shipped = config.load(REPO / "avm_data" / "reference" / "config" / "avm.yaml")
    defaults = Config()
    differing = {k for k in Config.model_fields if getattr(shipped, k) != getattr(defaults, k)}
    assert differing == INTENDED_OVERRIDES
    assert shipped == _shipped_expected()
    assert shipped.settings() == defaults.settings()
    # the overrides themselves: ai block fields not listed stay at their defaults
    assert shipped.ai.redact_numbers is False and shipped.ai.store_requests is True
    # the default deductions are all still present, in order
    assert tuple(d for d in shipped.confidence_deductions if d != SHIPPED_EXTRA_DEDUCTION) == DEFAULT_CONFIDENCE_DEDUCTIONS


@pytest.mark.parametrize(
    "text",
    [
        "weights: {office: {dcf: 0.7, cap: 0.2, index: 0.2}}",  # does not sum to 1
        "validation: {not-a-rule: {threshold: 1}}",
        "hold_years: [1, 2]",
        "unknown_key: 1",
        "- just a list",
    ],
)
def test_bad_config_rejected(tmp_path, text):
    p = tmp_path / "bad.yaml"
    p.write_text(text)
    with pytest.raises(ValueError):
        config.load(p)
