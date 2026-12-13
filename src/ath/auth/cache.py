from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Optional

from .base import AuthContext, AuthResult


@dataclass
class CacheEntry:
    result: AuthResult
    inserted_at: datetime


class TokenCache:
    """In-memory token cache keyed by AuthContext.cache_key().

    - Thread-safe for basic concurrent test execution.
    - Honors token expiry with a configurable refresh leeway.
    - Never persists secrets to disk.
    """

    def __init__(self, default_leeway_seconds: int = 30):
        self._lock = threading.RLock()
        self._entries: Dict[str, CacheEntry] = {}
        self.default_leeway_seconds = default_leeway_seconds

    def get(self, ctx: AuthContext, leeway_seconds: Optional[int] = None) -> Optional[AuthResult]:
        key = ctx.cache_key()
        leeway = self.default_leeway_seconds if leeway_seconds is None else leeway_seconds
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.result.is_expired(leeway_seconds=leeway):
                # Drop expired entry.
                del self._entries[key]
                return None
            return entry.result

    def put(self, ctx: AuthContext, result: AuthResult) -> None:
        key = ctx.cache_key()
        with self._lock:
            self._entries[key] = CacheEntry(result=result, inserted_at=datetime.now(timezone.utc))

    def invalidate(self, ctx: AuthContext) -> None:
        key = ctx.cache_key()
        with self._lock:
            self._entries.pop(key, None)

    def invalidate_profile(self, profile: str, env: Optional[str] = None) -> int:
        """Invalidate all cached entries for a profile (optionally scoped to env)."""
        prefix = f"{profile}|{env}|" if env is not None else f"{profile}|"
        removed = 0
        with self._lock:
            for key in list(self._entries.keys()):
                if key.startswith(prefix):
                    del self._entries[key]
                    removed += 1
        return removed

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def safe_snapshot(self) -> Dict[str, dict]:
        """Return non-secret metadata for observability/debugging."""
        with self._lock:
            return {k: v.result.safe_summary() for k, v in self._entries.items()}
