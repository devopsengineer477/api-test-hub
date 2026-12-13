from __future__ import annotations

from typing import Dict, Type

from ..base import AuthAdapter, AuthConfigError

ADAPTER_REGISTRY: Dict[str, Type[AuthAdapter]] = {}


def register_adapter(cls: Type[AuthAdapter]) -> Type[AuthAdapter]:
    name = getattr(cls, "type_name", None)
    if not name or name == "base":
        raise ValueError(f"Adapter {cls.__name__} must define a non-base type_name")
    ADAPTER_REGISTRY[name] = cls
    return cls


def get_adapter_class(type_name: str) -> Type[AuthAdapter]:
    if type_name not in ADAPTER_REGISTRY:
        known = ", ".join(sorted(ADAPTER_REGISTRY.keys())) or "<none>"
        raise AuthConfigError(
            f"Unknown auth adapter type '{type_name}'. Known types: {known}. "
            f"Add an adapter in src/ath/auth/adapters/ and register it."
        )
    return ADAPTER_REGISTRY[type_name]
