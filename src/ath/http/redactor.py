from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Set


DEFAULT_SENSITIVE_HEADERS: Set[str] = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "x-auth-token",
    "x-csrf-token",
    "x-xsrf-token",
    "x-session-token",
}

# Field name patterns (case-insensitive). Matched as whole tokens/segments.
DEFAULT_SENSITIVE_FIELD_PATTERNS: List[str] = [
    r"password",
    r"passwd",
    r"secret",
    r"token",
    r"access[_-]?token",
    r"refresh[_-]?token",
    r"id[_-]?token",
    r"api[_-]?key",
    r"client[_-]?secret",
    r"authorization",
    r"auth",
    r"cookie",
    r"session",
    r"credential",
    r"private[_-]?key",
]

# Optional PII patterns (off by default in "strict" mode? We'll make them configurable)
DEFAULT_PII_FIELD_PATTERNS: List[str] = [
    r"email",
    r"phone",
    r"mobile",
    r"ssn",
    r"social[_-]?security",
    r"dob",
    r"date[_-]?of[_-]?birth",
    r"address",
]

REDACTED = "***REDACTED***"


def _compile_patterns(patterns: Iterable[str]) -> List[re.Pattern[str]]:
    compiled = []
    for p in patterns:
        # Match as a segment (start/end or separated by non-alpha) to avoid overmatching "token_type".
        compiled.append(re.compile(rf"(^|[^a-zA-Z0-9]){p}([^a-zA-Z0-9]|$)", re.IGNORECASE))
    return compiled


@dataclass
class Redactor:
    """Redacts secrets/PII from headers and JSON-like payloads.

    Used by the captured HTTP client and by report writers. Also safe to use before
    sending any payload to an LLM.
    """

    sensitive_headers: Set[str] = field(default_factory=lambda: set(DEFAULT_SENSITIVE_HEADERS))
    sensitive_field_patterns: List[str] = field(
        default_factory=lambda: list(DEFAULT_SENSITIVE_FIELD_PATTERNS)
    )
    pii_field_patterns: List[str] = field(default_factory=list)  # opt-in
    mask: str = REDACTED
    redact_query_params: bool = True
    # Keys that look sensitive but are safe metadata.
    allowlist_fields: Set[str] = field(
        default_factory=lambda: {"token_type", "expires_in", "token_url", "auth_type"}
    )

    def __post_init__(self) -> None:
        self._sensitive_header_set = {h.lower() for h in self.sensitive_headers}
        self._field_patterns = _compile_patterns(self.sensitive_field_patterns + self.pii_field_patterns)
        self._allowlist = {f.lower() for f in self.allowlist_fields}

    @classmethod
    def strict(cls) -> "Redactor":
        """Redact secrets + common PII fields."""
        return cls(pii_field_patterns=list(DEFAULT_PII_FIELD_PATTERNS))

    @classmethod
    def secrets_only(cls) -> "Redactor":
        return cls(pii_field_patterns=[])

    def redact_headers(self, headers: Dict[str, Any]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for k, v in headers.items():
            if k.lower() in self._sensitive_header_set:
                out[k] = self._mask_value(v)
            else:
                # Also redact if the header name itself matches a sensitive pattern.
                if self._is_sensitive_name(k):
                    out[k] = self._mask_value(v)
                else:
                    out[k] = v
        return out

    def redact_query(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self.redact_query_params:
            return dict(params)
        out: Dict[str, Any] = {}
        for k, v in params.items():
            if self._is_sensitive_name(k):
                out[k] = self._mask_value(v)
            else:
                out[k] = v
        return out

    def redact_body(self, body: Any) -> Any:
        """Redact a JSON-like body (dict/list/scalars)."""
        return self._walk(body)

    def redact_text(self, text: str, max_length: Optional[int] = None) -> str:
        """Best-effort redaction for plain text (bearer tokens, basic auth)."""
        if text is None:
            return text
        redacted = text
        # Bearer tokens
        redacted = re.sub(
            r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*",
            r"\1***REDACTED***",
            redacted,
            flags=re.IGNORECASE,
        )
        # Basic auth
        redacted = re.sub(
            r"(Basic\s+)[A-Za-z0-9+/=]+",
            r"\1***REDACTED***",
            redacted,
            flags=re.IGNORECASE,
        )
        # Common key=value secret patterns in URLs/logs
        redacted = re.sub(
            r"((?:api[_-]?key|token|secret|password|client_secret|access_token|refresh_token)=)([^&\s\"']+)",
            r"\1***REDACTED***",
            redacted,
            flags=re.IGNORECASE,
        )
        if max_length and len(redacted) > max_length:
            redacted = redacted[:max_length] + f"... [truncated {len(redacted) - max_length} chars]"
        return redacted

    def _walk(self, value: Any, key_name: Optional[str] = None) -> Any:
        if isinstance(value, dict):
            return {k: self._walk(v, key_name=k) for k, v in value.items()}
        if isinstance(value, list):
            return [self._walk(v, key_name=key_name) for v in value]
        if key_name and self._is_sensitive_name(key_name):
            return self._mask_value(value)
        return value

    def _is_sensitive_name(self, name: str) -> bool:
        lower = name.lower()
        if lower in self._allowlist:
            return False
        if lower in self._sensitive_header_set:
            return True
        return any(p.search(name) for p in self._field_patterns)

    def _mask_value(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            if not value:
                return value
            # Keep a tiny hint for debugging (length) but not content.
            return self.mask
        if isinstance(value, (list, tuple)):
            return [self.mask for _ in value]
        return self.mask
