"""Property-type module registry (B.14).

``get(key)`` returns the module for a ``PropertyType`` (or its string);
``engine.run.value_loan`` looks modules up here.  New types are added with
``register(module)``.  The eight B.14 types plus the ``other`` fallback
(H.2 #16) are registered on import.
"""

from __future__ import annotations

from avm.contracts import PropertyType, PropertyTypeModule
from avm.engine.types import (
    data_center,
    hotel,
    industrial,
    mall,
    multifamily,
    office,
    other,
    retail,
    seniors,
    storage,
)

_REGISTRY: dict[PropertyType, PropertyTypeModule] = {}


def register(module: PropertyTypeModule, *, replace: bool = False) -> None:
    """Register a module under ``module.key``; ``replace=True`` to overwrite."""
    if not isinstance(module, PropertyTypeModule):
        raise TypeError(f"{module!r} does not satisfy PropertyTypeModule")
    key = PropertyType(module.key)
    if key in _REGISTRY and not replace:
        raise ValueError(f"property type {key.value!r} already registered")
    _REGISTRY[key] = module


def get(key: PropertyType | str) -> PropertyTypeModule:
    """Module for ``key``; ``KeyError`` when not registered (V-IN-04 upstream)."""
    try:
        return _REGISTRY[PropertyType(key)]
    except (KeyError, ValueError):
        raise KeyError(f"property type {key!r} is not registered") from None


def registered() -> tuple[PropertyType, ...]:
    """Registered keys, in registration order."""
    return tuple(_REGISTRY)


def all_modules() -> tuple[PropertyTypeModule, ...]:
    """Registered modules, in registration order."""
    return tuple(_REGISTRY.values())


for _m in (office.MODULE, multifamily.MODULE, storage.MODULE, seniors.MODULE, hotel.MODULE, industrial.MODULE,
           retail.MODULE, mall.MODULE, data_center.MODULE, other.MODULE):  # fmt: skip
    register(_m)

__all__ = ["all_modules", "get", "register", "registered"]
