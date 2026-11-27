"""Load ``reference/config/avm.yaml`` (C.5) into the ``Config`` contract.

* An absent default file or an empty file gives ``Config()`` (plan defaults).
* ``weights:`` is merged over ``DEFAULT_WEIGHTS``: a type not listed keeps its
  defaults, and a type listed with only some approaches keeps the others.
  Each type's weights must sum to 1 (``1e-9``).
* ``validation:`` keys must be rule codes (D); helpers below return the
  effective severity / threshold for a rule given its D default.
* ``index.embed_series`` (H.1/H.2 #1) defaults to ``false``; the series is still
  loaded for the engine, the switch only tells reporting what to print.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from avm.contracts import (
    DEFAULT_WEIGHTS,
    Approach,
    Config,
    PropertyType,
    RuleSetting,
    Severity,
    canonical_json,
    sha256_hex,
)
from avm.contracts.config import AI_BACKEND_KEYS
from avm.contracts.checks import is_rule_code
from avm.reference._io import read_yaml, reference_dir

CONFIG_RELPATH = Path("config") / "avm.yaml"
WEIGHT_TOL = 1e-9


class ConfigError(ValueError):
    """``avm.yaml`` is malformed or inconsistent."""


def default_path(root: str | os.PathLike[str] | None = None) -> Path:
    """``{data_root}/reference/config/avm.yaml``."""
    return reference_dir(root) / CONFIG_RELPATH


def _merge_weights(given: Any) -> dict[str, dict[str, float]]:
    merged: dict[str, dict[str, float]] = {
        t.value: {a.value: w for a, w in ws.items()} for t, ws in DEFAULT_WEIGHTS.items()
    }
    if given is None:
        return merged
    if not isinstance(given, dict):
        raise ConfigError("weights must be a mapping {type: {dcf, cap, index}}")
    for t, ws in given.items():
        key = PropertyType(str(t)).value
        if not isinstance(ws, dict):
            raise ConfigError(f"weights.{t} must be a mapping")
        row = dict(merged.get(key, {a.value: 0.0 for a in Approach}))
        for a, w in ws.items():
            row[Approach(str(a)).value] = float(w)
        merged[key] = row
    for t, row in merged.items():
        total = sum(row.get(a.value, 0.0) for a in Approach)
        if abs(total - 1.0) > WEIGHT_TOL:
            raise ConfigError(f"weights.{t} sum to {total}, expected 1")
    return merged


def from_dict(data: dict[str, Any] | None) -> Config:
    """Build a ``Config`` from parsed YAML (``None`` = defaults)."""
    data = dict(data or {})
    data["weights"] = _merge_weights(data.get("weights"))
    validation = data.get("validation") or {}
    for code in validation:
        if not is_rule_code(str(code)):
            raise ConfigError(f"validation key {code!r} is not a rule code")
    data["validation"] = validation
    if isinstance(data.get("ai"), dict):  # backend-only keys are read raw by avm.ai, not by Config
        data["ai"] = {k: v for k, v in data["ai"].items() if k not in AI_BACKEND_KEYS}
    try:
        return Config.model_validate(data)
    except ValueError as e:  # pydantic ValidationError is a ValueError
        raise ConfigError(str(e)) from e


def load(path: str | os.PathLike[str] | None = None) -> Config:
    """Load ``avm.yaml``.

    ``path=None`` reads the default location and falls back to ``Config()``
    when that file does not exist; an explicit path that does not exist raises
    ``FileNotFoundError``.
    """
    if path is None:
        p = default_path()
        if not p.exists():
            return Config()
    else:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(p)
    data = read_yaml(p)
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{p}: top level must be a mapping")
    return from_dict(data)


def config_hash(cfg: Config) -> str:
    """SHA-256 of the canonical JSON of the config (``run_manifest.json``, C.10)."""
    return sha256_hex(canonical_json(cfg.model_dump(mode="json", by_alias=True)))


def rule_setting(cfg: Config, rule_code: str) -> RuleSetting:
    """Override for one rule (empty ``RuleSetting`` when none)."""
    return cfg.validation.get(rule_code, RuleSetting())


def severity(cfg: Config, rule_code: str, default: Severity | str) -> Severity:
    """Effective severity of a rule: config override, else the D default."""
    s = rule_setting(cfg, rule_code).severity
    return s if s is not None else Severity(default)


def threshold(cfg: Config, rule_code: str, default: float | None) -> float | None:
    """Effective threshold of a rule: config override, else the D default."""
    t = rule_setting(cfg, rule_code).threshold
    return t if t is not None else default


__all__ = [
    "CONFIG_RELPATH",
    "ConfigError",
    "config_hash",
    "default_path",
    "from_dict",
    "load",
    "rule_setting",
    "severity",
    "threshold",
]
