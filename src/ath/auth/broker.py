from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import yaml

from .base import AuthAdapter, AuthConfigError, AuthContext, AuthError, AuthResult
from .cache import TokenCache
from .vault import SecretResolver, build_default_resolver
from .adapters import get_adapter_class
from . import adapters as _adapters  # noqa: F401  (ensure built-ins are registered)

logger = logging.getLogger("ath.auth.broker")


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Merge override into base (shallow for most keys, recursive for dicts)."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class AuthAuditEvent:
    timestamp: str
    action: str  # acquire | cache_hit | refresh | invalidate | error
    profile: str
    env: str
    adapter: Optional[str] = None
    success: bool = True
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "action": self.action,
            "profile": self.profile,
            "env": self.env,
            "adapter": self.adapter,
            "success": self.success,
            "detail": self.detail,
        }


class AuthBroker:
    """Unified entry point for acquiring auth for any configured profile.

    Usage:
        broker = AuthBroker.from_config("config/auth.yaml")
        result = broker.get_auth("orders_admin", env="staging")
        # result.headers / result.cookies / result.query -> attach to request

    Responsibilities:
    - load and validate auth profile config
    - resolve secrets via SecretResolver (env/dotenv/file/vault)
    - dispatch to the correct adapter
    - cache tokens and refresh before expiry
    - emit safe audit metadata (never secrets)
    """

    def __init__(
        self,
        config: Dict[str, Any],
        secret_resolver: Optional[SecretResolver] = None,
        cache: Optional[TokenCache] = None,
        config_path: Optional[str] = None,
    ):
        self.config = config
        self.config_path = config_path
        self.defaults = config.get("defaults") or {}
        self.profiles: Dict[str, Dict[str, Any]] = config.get("profiles") or {}

        secrets_cfg = config.get("secrets") or {}
        self.secret_resolver = secret_resolver or build_default_resolver(
            dotenv_path=secrets_cfg.get("dotenv"),
            local_vault_path=secrets_cfg.get("local_vault"),
        )
        leeway = int(self.defaults.get("refresh_leeway_seconds", 30))
        self.cache = cache or TokenCache(default_leeway_seconds=leeway)
        self._adapters: Dict[str, AuthAdapter] = {}
        self._audit: list[AuthAuditEvent] = []

    # ---------- construction ----------

    @classmethod
    def from_config(
        cls,
        path: str,
        secret_resolver: Optional[SecretResolver] = None,
        cache: Optional[TokenCache] = None,
    ) -> "AuthBroker":
        p = Path(path)
        if not p.is_file():
            raise AuthConfigError(f"Auth config not found: {path}")
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception as e:
            raise AuthConfigError(f"Failed to parse auth config '{path}': {e}") from e
        if not isinstance(data, dict):
            raise AuthConfigError(f"Auth config '{path}' must be a YAML mapping")
        return cls(config=data, secret_resolver=secret_resolver, cache=cache, config_path=str(p))

    # ---------- public API ----------

    def get_auth(
        self,
        profile: str,
        env: str = "default",
        *,
        role: Optional[str] = None,
        tenant: Optional[str] = None,
        scopes: Optional[list[str]] = None,
        force_refresh: bool = False,
        extra: Optional[Dict[str, Any]] = None,
    ) -> AuthResult:
        """Resolve auth for a profile. Uses cache unless expired/forced."""
        ctx = AuthContext(
            profile=profile,
            env=env,
            role=role,
            tenant=tenant,
            scopes=scopes,
            extra=extra or {},
        )
        adapter = self._get_adapter(profile, env)

        if not force_refresh:
            cached = self.cache.get(ctx)
            if cached is not None:
                self._record("cache_hit", ctx, adapter=cached.adapter, detail=cached.safe_summary())
                return cached

        action = "refresh" if force_refresh else "acquire"
        try:
            if force_refresh and adapter.supports_refresh():
                previous = None
                result = adapter.refresh(ctx, previous=previous)
            else:
                result = adapter.authenticate(ctx)
        except AuthError as e:
            self._record("error", ctx, adapter=adapter.type_name, success=False, detail={"error": str(e)})
            raise
        except Exception as e:
            # Wrap unexpected errors but do not leak secrets.
            wrapped = AuthError(
                f"Profile '{profile}' ({adapter.type_name}): unexpected auth failure: {e.__class__.__name__}"
            )
            self._record("error", ctx, adapter=adapter.type_name, success=False, detail={"error": str(wrapped)})
            raise wrapped from e

        self.cache.put(ctx, result)
        self._record(action, ctx, adapter=result.adapter, detail=result.safe_summary())
        return result

    def get_headers(self, profile: str, env: str = "default", **kwargs: Any) -> Dict[str, str]:
        """Convenience: return only headers for a profile."""
        return self.get_auth(profile, env=env, **kwargs).headers

    def invalidate(self, profile: str, env: str = "default", **ctx_kwargs: Any) -> None:
        ctx = AuthContext(profile=profile, env=env, **ctx_kwargs)
        self.cache.invalidate(ctx)
        self._record("invalidate", ctx, detail={"scope": "single"})

    def invalidate_profile(self, profile: str, env: Optional[str] = None) -> int:
        removed = self.cache.invalidate_profile(profile, env=env)
        self._record(
            "invalidate",
            AuthContext(profile=profile, env=env or "*"),
            detail={"scope": "profile", "removed": removed},
        )
        return removed

    def clear_cache(self) -> None:
        self.cache.clear()

    def list_profiles(self) -> list[str]:
        return sorted(self.profiles.keys())

    def describe_profile(self, profile: str, env: str = "default") -> Dict[str, Any]:
        """Return safe (non-secret) profile metadata."""
        cfg = self._resolve_profile_config(profile, env)
        # Redact obviously sensitive keys from the description.
        redacted_keys = {"client_secret", "secret", "password", "token", "value", "private_key", "api_key"}
        safe_cfg: Dict[str, Any] = {}
        for k, v in cfg.items():
            if k in redacted_keys:
                safe_cfg[k] = "***"
            elif k == "variables" and isinstance(v, dict):
                safe_cfg[k] = {vk: "***" for vk in v.keys()}
            elif k == "login_payload" and isinstance(v, dict):
                safe_cfg[k] = {vk: "***" for vk in v.keys()}
            else:
                safe_cfg[k] = v
        return {"profile": profile, "env": env, "config": safe_cfg}

    def check_profile_secrets(self, profile: str, env: str = "default") -> Dict[str, Any]:
        """Check presence of secret references for a profile (never returns values)."""
        cfg = self._resolve_profile_config(profile, env)
        refs = self.secret_resolver.scan_config_refs(cfg)
        missing = [r for r in refs if not r.get("present")]
        return {
            "profile": profile,
            "env": env,
            "type": cfg.get("type"),
            "ok": len(missing) == 0,
            "total_refs": len(refs),
            "missing_count": len(missing),
            "refs": refs,
        }

    def check_all_secrets(self, env: str = "default") -> Dict[str, Any]:
        """Check secret presence for all profiles (never returns values)."""
        profiles = []
        total_missing = 0
        for name in self.list_profiles():
            try:
                item = self.check_profile_secrets(name, env=env)
            except Exception as e:
                item = {
                    "profile": name,
                    "env": env,
                    "type": None,
                    "ok": False,
                    "total_refs": 0,
                    "missing_count": 0,
                    "refs": [],
                    "error": str(e),
                }
            total_missing += item.get("missing_count", 0)
            profiles.append(item)
        return {
            "env": env,
            "profiles": profiles,
            "total_profiles": len(profiles),
            "profiles_with_missing": sum(1 for p in profiles if not p.get("ok")),
            "total_missing": total_missing,
        }

    def audit_log(self) -> list[Dict[str, Any]]:
        return [e.to_dict() for e in self._audit]

    def write_audit_log(self, path: str) -> str:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.audit_log(), indent=2), encoding="utf-8")
        return str(p)

    # ---------- internals ----------

    def _resolve_profile_config(self, profile: str, env: str) -> Dict[str, Any]:
        if profile not in self.profiles:
            known = ", ".join(self.list_profiles()) or "<none>"
            raise AuthConfigError(
                f"Unknown auth profile '{profile}'. Known profiles: {known}. "
                f"Add it to your auth config."
            )
        raw = self.profiles[profile] or {}
        if not isinstance(raw, dict):
            raise AuthConfigError(f"Profile '{profile}' config must be a mapping")

        # Apply environment-specific overrides.
        env_overrides = (raw.get("environments") or {}).get(env)
        merged = dict(raw)
        # Remove the environments block from the resolved config.
        merged.pop("environments", None)
        if isinstance(env_overrides, dict):
            merged = _deep_merge(merged, env_overrides)

        # Apply defaults (adapter config can override).
        for k in ("timeout_seconds", "verify_tls"):
            if k in self.defaults and k not in merged:
                merged[k] = self.defaults[k]

        return merged

    def _adapter_key(self, profile: str, env: str) -> str:
        return f"{profile}::{env}"

    def _get_adapter(self, profile: str, env: str) -> AuthAdapter:
        key = self._adapter_key(profile, env)
        if key in self._adapters:
            return self._adapters[key]

        cfg = self._resolve_profile_config(profile, env)
        type_name = cfg.get("type")
        if not type_name:
            raise AuthConfigError(f"Profile '{profile}' is missing required field 'type'")
        adapter_cls = get_adapter_class(str(type_name))
        adapter = adapter_cls(profile_name=profile, config=cfg, secret_resolver=self.secret_resolver)
        self._adapters[key] = adapter
        return adapter

    def _record(
        self,
        action: str,
        ctx: AuthContext,
        adapter: Optional[str] = None,
        success: bool = True,
        detail: Optional[Dict[str, Any]] = None,
    ) -> None:
        event = AuthAuditEvent(
            timestamp=datetime.now(timezone.utc).isoformat(),
            action=action,
            profile=ctx.profile,
            env=ctx.env,
            adapter=adapter,
            success=success,
            detail=detail or {},
        )
        self._audit.append(event)
        level = logging.INFO if success else logging.WARNING
        logger.log(
            level,
            "auth.%s profile=%s env=%s adapter=%s success=%s",
            action,
            ctx.profile,
            ctx.env,
            adapter,
            success,
        )
