"""avm.yaml with backend-only ai keys (use_batch, timeout, ...) must still load for valuation."""

from __future__ import annotations

import pytest

from avm.ai.backends import split_ai_config
from avm.contracts.config import AI_BACKEND_KEYS
from avm.reference import config as cfg


def test_backend_only_ai_keys_do_not_break_config_load():
    base = cfg.from_dict({"ai": {"enabled": True, "backend": "anthropic", "model": "m"}})
    with_batch = cfg.from_dict({"ai": {"enabled": True, "backend": "anthropic", "model": "m",
                                       "use_batch": True, "timeout": 300}})
    assert with_batch.ai == base.ai
    assert cfg.config_hash(with_batch) == cfg.config_hash(base)


def test_unknown_ai_key_still_rejected():
    with pytest.raises(cfg.ConfigError):
        cfg.from_dict({"ai": {"enabled": True, "use_batchh": True}})


def test_backends_still_receive_the_extras():
    _, extras = split_ai_config({"enabled": True, "backend": "anthropic", "use_batch": True, "timeout": 300})
    assert extras == {"use_batch": True, "timeout": 300}
    assert set(AI_BACKEND_KEYS) <= set(__import__("avm.ai.backends", fromlist=["EXTRA_KEYS"]).EXTRA_KEYS)


def test_model_by_template_is_a_backend_key():
    base = cfg.from_dict({"ai": {"enabled": True, "backend": "anthropic", "model": "m"}})
    with_cls = cfg.from_dict({"ai": {"enabled": True, "backend": "anthropic", "model": "m",
                                     "model_by_template": {"classify_document": "small"}}})
    assert cfg.config_hash(with_cls) == cfg.config_hash(base)
    _, extras = split_ai_config({"enabled": True, "model_by_template": {"classify_document": "small"}})
    assert extras == {"model_by_template": {"classify_document": "small"}}
