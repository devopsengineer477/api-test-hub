from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional
import hashlib


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def fingerprint(value: str, length: int = 8) -> str:
    """Non-reversible short fingerprint for audit logs (never the secret itself)."""
    if not value:
        return "none"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


@dataclass
class AuthContext:
    """Identifies which auth to resolve."""

    profile: str
    env: str = "default"
    # Optional overrides / selectors used by some adapters or for audit.
    role: Optional[str] = None
    tenant: Optional[str] = None
    scopes: Optional[list[str]] = None
    extra: Dict[str, Any] = field(default_factory=dict)

    def cache_key(self) -> str:
        scope_part = ",".join(sorted(self.scopes)) if self.scopes else ""
        return "|".join(
            [
                self.profile,
                self.env,
                self.role or "",
                self.tenant or "",
                scope_part,
            ]
        )


@dataclass
class AuthResult:
    """Resolved auth material ready to attach to an HTTP request."""

    profile: str
    adapter: str
    headers: Dict[str, str] = field(default_factory=dict)
    cookies: Dict[str, str] = field(default_factory=dict)
    query: Dict[str, str] = field(default_factory=dict)
    # Metadata (safe to log)
    env: str = "default"
    token_type: Optional[str] = None
    expires_at: Optional[datetime] = None
    obtained_at: datetime = field(default_factory=_utcnow)
    # Non-reversible fingerprint of the primary credential (for audit/correlation).
    credential_fingerprint: str = "none"
    # Arbitrary non-secret metadata (e.g. subject, tenant, audience).
    meta: Dict[str, Any] = field(default_factory=dict)

    def is_expired(self, leeway_seconds: int = 30) -> bool:
        if self.expires_at is None:
            return False
        now = _utcnow()
        remaining = (self.expires_at - now).total_seconds()
        return remaining <= leeway_seconds

    def seconds_until_expiry(self) -> Optional[float]:
        if self.expires_at is None:
            return None
        return (self.expires_at - _utcnow()).total_seconds()

    def safe_summary(self) -> Dict[str, Any]:
        """Metadata safe to log/persist. NEVER includes secrets."""
        return {
            "profile": self.profile,
            "adapter": self.adapter,
            "env": self.env,
            "token_type": self.token_type,
            "obtained_at": self.obtained_at.isoformat(),
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
            "seconds_until_expiry": self.seconds_until_expiry(),
            "credential_fingerprint": self.credential_fingerprint,
            "has_headers": bool(self.headers),
            "has_cookies": bool(self.cookies),
            "has_query": bool(self.query),
            "meta": self.meta,
        }


class AuthAdapter(ABC):
    """Base class for all auth adapters.

    Implementations MUST:
    - resolve secrets via the injected secret_resolver (never read config literals as secrets)
    - return an AuthResult with metadata only (no raw secrets in meta)
    - raise AuthError on failure with a safe message (no secret leakage)
    """

    type_name: str = "base"

    def __init__(self, profile_name: str, config: Dict[str, Any], secret_resolver: Any):
        self.profile_name = profile_name
        self.config = config
        self.secret_resolver = secret_resolver

    @abstractmethod
    def authenticate(self, ctx: AuthContext) -> AuthResult:
        """Acquire auth material for the given context."""

    def refresh(self, ctx: AuthContext, previous: Optional[AuthResult] = None) -> AuthResult:
        """Refresh auth material. Default: re-authenticate."""
        return self.authenticate(ctx)

    def supports_refresh(self) -> bool:
        return False

    def _resolve_secret(self, value: Any, field_name: str) -> str:
        """Resolve a config value that may be a secret reference."""
        if value is None:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': required field '{field_name}' is missing"
            )
        resolved = self.secret_resolver.resolve(value)
        if resolved is None or str(resolved) == "":
            raise AuthConfigError(
                f"Profile '{self.profile_name}': secret '{field_name}' resolved to empty value"
            )
        return str(resolved)

    def _resolve_optional(self, value: Any) -> Optional[str]:
        if value is None:
            return None
        resolved = self.secret_resolver.resolve(value)
        if resolved is None or str(resolved) == "":
            return None
        return str(resolved)


class AuthError(RuntimeError):
    """Base auth error. Messages must be safe (no secrets)."""


class AuthConfigError(AuthError):
    """Configuration/secret resolution error."""


class AuthAcquisitionError(AuthError):
    """Token/credential acquisition failed (network, bad credentials, etc.)."""
