"""Analyst overrides ``overrides/{loan_id}.yaml`` (C.2; V-IN-40, V-IN-41).

Field paths (dotted, into ``EngineInput``):

* ``assumptions.<field>`` (any ``Sourced`` scalar on ``Assumptions``; a growth
  schedule field takes one rate or a list of rates), ``assumptions.extra.<name>``
* ``unit_types.<u>.<field>`` (also ``assumptions.unit_types.<u>.<field>``)
* ``opex.<line_code>.<attr>`` with attr in ``base_amount``, ``recoverable``,
  ``variable_share``, ``pct_of_egi``, ``growth_key``
* ``weights.<dcf|cap|index>``
* ``capital_items`` (value: list of ``{date, amount, description}``)
* ``recovery.efficiency``

Every applied value carries ``Provenance(source_type=override)`` with the
reason in ``note``, the author in ``reviewed_by`` and ``created`` in
``reviewed_at``/``as_of``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from avm.contracts import (
    Approach,
    Assumptions,
    CapitalItem,
    GrowthSchedule,
    LineCode,
    OpexLine,
    OverrideEntry,
    Provenance,
    RecoveryCalibration,
    RecoverySource,
    Severity,
    Sourced,
    SourceType,
    UnitTypeAssumptions,
    ValidationFlag,
)

OPEX_ATTRS = ("base_amount", "recoverable", "variable_share", "pct_of_egi", "growth_key")
REQUIRED_KEYS = ("field", "value", "reason", "expires", "author", "created")


def _sf_fields(model: type) -> set[str]:
    out = set()
    for name, f in model.model_fields.items():
        ann = str(f.annotation)
        if "Sourced" in ann and "dict" not in ann:  # a dict of Sourced values (extra, unit_market_rent) is no scalar
            out.add(name)
    return out


ASSUMPTION_SCALARS = _sf_fields(Assumptions)
ASSUMPTION_SCHEDULES = {n for n, f in Assumptions.model_fields.items() if "GrowthSchedule" in str(f.annotation)}
UNIT_TYPE_FIELDS = _sf_fields(UnitTypeAssumptions)


def path_known(path: str) -> bool:
    """True when ``path`` is an override target listed in the module doc."""
    parts = path.split(".")
    if parts[0] == "assumptions" and len(parts) >= 3 and parts[1] == "unit_types":
        parts = parts[1:]
    match parts:
        case ["assumptions", f]:
            return f in ASSUMPTION_SCALARS or f in ASSUMPTION_SCHEDULES
        case ["assumptions", "extra", name]:
            return bool(name)
        case ["unit_types", u, f]:
            return bool(u) and f in UNIT_TYPE_FIELDS
        case ["opex", code, attr]:
            return code in LineCode._value2member_map_ and attr in OPEX_ATTRS
        case ["weights", a]:
            return a in Approach._value2member_map_
        case ["capital_items"]:
            return True
        case ["recovery", "efficiency"]:
            return True
    return False


@dataclass(frozen=True)
class OverrideSet:
    entries: tuple[OverrideEntry, ...]  # valid and in force
    flags: tuple[ValidationFlag, ...]
    source_file: str | None = None


def validate_overrides(raw: list[dict[str, Any]] | None, as_of: date, *, loan_id: str | None = None,
                       source_file: str | None = None) -> OverrideSet:
    """V-IN-40 (missing audit keys, short reason, unknown field) and V-IN-41 (expired at ``as_of``)."""
    entries: list[OverrideEntry] = []
    flags: list[ValidationFlag] = []
    for i, item in enumerate(raw or []):
        loc = f"[{i}]"
        if not isinstance(item, dict):
            flags.append(ValidationFlag(rule_code="V-IN-40", severity=Severity.FAIL, message=f"override {loc} is not a mapping",
                                        source_file=source_file, locator=loc, loan_id=loan_id))
            continue
        fld = item.get("field")
        missing = [k for k in REQUIRED_KEYS if item.get(k) in (None, "")]
        if missing:
            flags.append(ValidationFlag(rule_code="V-IN-40", severity=Severity.FAIL, field=fld,
                                        message=f"override {loc} missing {', '.join(missing)}", source_file=source_file, locator=loc,
                                        loan_id=loan_id))
            continue
        try:
            e = OverrideEntry.model_validate(item)
        except ValidationError as err:
            flags.append(ValidationFlag(rule_code="V-IN-40", severity=Severity.FAIL, field=fld,
                                        message=f"override {loc} invalid: {err.errors()[0]['loc']} {err.errors()[0]['msg']}",
                                        source_file=source_file, locator=loc, loan_id=loan_id))
            continue
        if not path_known(e.field):
            flags.append(ValidationFlag(rule_code="V-IN-40", severity=Severity.FAIL, field=e.field,
                                        message=f"override {loc} unknown field path {e.field!r}", source_file=source_file, locator=loc,
                                        loan_id=loan_id))
            continue
        if e.expires < as_of:
            flags.append(ValidationFlag(rule_code="V-IN-41", severity=Severity.FAIL, field=e.field,
                                        message=f"override {loc} on {e.field} expired {e.expires} (as_of {as_of})",
                                        source_file=source_file, locator=loc, loan_id=loan_id))
            continue
        entries.append(e)
    return OverrideSet(tuple(entries), tuple(flags), source_file)


def load_overrides(path: Path | str, as_of: date, *, loan_id: str | None = None, source_file: str | None = None) -> OverrideSet:
    """Read and validate an overrides file (absent file = no overrides)."""
    p = Path(path)
    if not p.exists():
        return OverrideSet((), (), source_file)
    raw = yaml.safe_load(p.read_text()) or []
    if not isinstance(raw, list):
        flag = ValidationFlag(rule_code="V-IN-40", severity=Severity.FAIL, message="overrides file must be a YAML list",
                              source_file=source_file or p.as_posix(), loan_id=loan_id)
        return OverrideSet((), (flag,), source_file)
    return validate_overrides(raw, as_of, loan_id=loan_id, source_file=source_file or p.as_posix())


def override_prov(e: OverrideEntry, index: int, source_file: str | None) -> Provenance:
    return Provenance(source_type=SourceType.OVERRIDE, source_file=source_file, locator=f"[{index}] {e.field}", raw_text=str(e.value),
                      reviewed_by=e.author, reviewed_at=e.created, as_of=e.created, note=e.reason)


def _sourced(value: Any, unit: str, prov: Provenance) -> Sourced[float]:
    return Sourced[float](value=float(value), unit=unit, prov=prov)


@dataclass
class Parts:
    """Mutable bundle of the ``EngineInput`` blocks overrides can touch."""

    assumptions: Assumptions
    opex_lines: tuple[OpexLine, ...]
    weights: dict[Approach, float]
    capital_items: tuple[CapitalItem, ...]
    recovery: RecoveryCalibration


def apply_overrides(parts: Parts, ovs: OverrideSet) -> Parts:
    """Apply valid overrides in file order (later entries win)."""
    for i, e in enumerate(ovs.entries):
        prov = override_prov(e, i, ovs.source_file)
        path = e.field.split(".")
        if path[0] == "assumptions" and len(path) >= 3 and path[1] == "unit_types":
            path = path[1:]
        a = parts.assumptions
        if path[0] == "assumptions" and path[1] == "extra":
            extra = dict(a.extra)
            unit = extra[path[2]].unit if path[2] in extra else "value"
            extra[path[2]] = _sourced(e.value, unit, prov)
            parts.assumptions = a.model_copy(update={"extra": extra})
        elif path[0] == "assumptions" and path[1] in ASSUMPTION_SCHEDULES:
            vals = e.value if isinstance(e.value, list) else [e.value]
            parts.assumptions = Assumptions.model_validate(
                {**a.model_dump(), path[1]: GrowthSchedule(rates=tuple(_sourced(v, "rate", prov) for v in vals)).model_dump()})
        elif path[0] == "assumptions":
            cur = getattr(a, path[1])
            unit = cur.unit if cur is not None else "value"
            resolved = tuple(r.model_copy(update={"positioned": float(e.value), "overridden": True})
                             if r.field == path[1] and r.unit_type is None else r for r in a.resolved)
            parts.assumptions = Assumptions.model_validate(
                {**a.model_dump(), path[1]: _sourced(e.value, unit, prov).model_dump(), "resolved": [r.model_dump() for r in resolved]})
        elif path[0] == "unit_types":
            u, f = path[1], path[2]
            uts = dict(a.unit_types)
            uta = uts.get(u) or UnitTypeAssumptions(unit_type=u)
            cur = getattr(uta, f)
            uts[u] = uta.model_copy(update={f: _sourced(e.value, cur.unit if cur is not None else "value", prov)})
            resolved = tuple(r.model_copy(update={"positioned": float(e.value), "overridden": True})
                             if r.field == f and r.unit_type == u else r for r in a.resolved)
            parts.assumptions = Assumptions.model_validate(
                {**a.model_dump(), "unit_types": {k: v.model_dump() for k, v in uts.items()},
                 "resolved": [r.model_dump() for r in resolved]})
        elif path[0] == "opex":
            code, attr = LineCode(path[1]), path[2]
            lines = []
            for ln in parts.opex_lines:
                if ln.code is code:
                    upd = {attr: e.value, "prov": prov.model_dump()}
                    if attr == "recoverable":
                        upd["recoverable_basis"] = "override"
                    ln = OpexLine.model_validate({**ln.model_dump(), **upd})
                lines.append(ln)
            parts.opex_lines = tuple(lines)
        elif path[0] == "weights":
            w = dict(parts.weights)
            w[Approach(path[1])] = float(e.value)
            parts.weights = w
        elif path[0] == "capital_items":
            items = e.value if isinstance(e.value, list) else [e.value]
            parts.capital_items = parts.capital_items + tuple(
                CapitalItem.model_validate({**it, "prov": prov.model_dump()}) for it in items)
        elif path == ["recovery", "efficiency"]:
            parts.recovery = RecoveryCalibration.model_validate(
                {**parts.recovery.model_dump(), "efficiency": float(e.value), "source": RecoverySource.OVERRIDE, "prov": prov.model_dump(),
                 # an efficiency override replaces a calibrated stop (I1): B.5 Stop_0 = RecOpex_base * (1 - eff) again
                 "base_stop": None, "stop_share": None})
    return parts


__all__ = [
    "OverrideSet",
    "Parts",
    "apply_overrides",
    "load_overrides",
    "override_prov",
    "path_known",
    "validate_overrides",
]
