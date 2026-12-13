from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set


DEFAULT_PII_FIELDS: Set[str] = {
    "email", "phone", "mobile", "ssn", "social_security", "date_of_birth", "dob",
    "first_name", "last_name", "full_name", "name", "address", "street", "city",
    "postal_code", "zip", "passport", "national_id", "pan", "aadhaar",
    "password", "secret", "token", "api_key", "authorization",
}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\-\s]{7,}$")


def _hash_int(value: str) -> int:
    return int(hashlib.sha256(value.encode("utf-8")).hexdigest()[:8], 16)


@dataclass
class PIIMasker:
    """Mask/anonymize PII in test data pulled from real environments.

    Modes:
    - mask: replace with a fixed mask (safe for logs/reports)
    - anonymize: replace with deterministic fake-but-plausible values (safe for reuse as test data)
    """

    mode: str = "anonymize"  # mask | anonymize
    mask_value: str = "***REDACTED***"
    pii_fields: Set[str] = field(default_factory=lambda: set(DEFAULT_PII_FIELDS))
    extra_fields: Set[str] = field(default_factory=set)
    preserve_keys: Set[str] = field(default_factory=set)  # never mask these
    salt: str = "ath-data-mask"

    def __post_init__(self) -> None:
        self._fields = {f.lower() for f in (self.pii_fields | self.extra_fields)}
        self._preserve = {f.lower() for f in self.preserve_keys}

    def mask_record(self, data: Any, *, key_name: Optional[str] = None) -> Any:
        """Return a masked/anonymized copy of the data."""
        if isinstance(data, dict):
            return {k: self.mask_record(v, key_name=k) for k, v in data.items()}
        if isinstance(data, list):
            return [self.mask_record(v, key_name=key_name) for v in data]
        if key_name and self._is_pii_key(key_name):
            return self._mask_value(key_name, data)
        # also detect obvious PII values
        if isinstance(data, str):
            if EMAIL_RE.match(data):
                return self._mask_value("email", data)
        return data

    def _is_pii_key(self, key: str) -> bool:
        lk = key.lower()
        if lk in self._preserve:
            return False
        if lk in self._fields:
            return True
        # partial matches for common patterns
        for pat in ("email", "phone", "mobile", "password", "secret", "token", "api_key", "ssn", "dob"):
            if pat in lk and lk not in ("token_type",):
                return True
        return False

    def _mask_value(self, key: str, value: Any) -> Any:
        if value is None:
            return None
        if self.mode == "mask":
            return self.mask_value

        # anonymize deterministically
        raw = str(value)
        h = _hash_int(self.salt + "|" + key + "|" + raw)
        lk = key.lower()

        if "email" in lk or EMAIL_RE.match(raw):
            return f"user{h % 100000}@example.test"
        if "phone" in lk or "mobile" in lk:
            return f"+1000{h % 1000000:06d}"
        if "first_name" in lk or lk == "first":
            return ["Alex", "Sam", "Jordan", "Taylor", "Casey"][h % 5]
        if "last_name" in lk or lk == "last":
            return ["Smith", "Patel", "Lee", "Khan", "Brown"][h % 5]
        if lk in ("name", "full_name", "customer_name", "user_name"):
            return f"Test User {h % 10000}"
        if "address" in lk or "street" in lk:
            return f"{h % 999} Test Street"
        if "city" in lk:
            return ["Testville", "Sample City", "Demo Town"][h % 3]
        if "zip" in lk or "postal" in lk:
            return f"{10000 + (h % 89999)}"
        if "ssn" in lk:
            return f"000-00-{h % 10000:04d}"
        if "dob" in lk or "birth" in lk:
            return "1990-01-01"
        if any(p in lk for p in ("password", "secret", "token", "api_key", "authorization")):
            return self.mask_value  # never generate fake secrets

        # generic anonymization
        return f"anon_{h % 100000}"
