from __future__ import annotations

import random
import string
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional


class DataGenerator:
    """Small deterministic/random data generator.

    Use a fixed seed for reproducible test data.
    """

    def __init__(self, seed: Optional[int] = None):
        self._seed = seed
        self._rng = random.Random(seed)

    def reset(self, seed: Optional[int] = None) -> None:
        self._seed = seed if seed is not None else self._seed
        self._rng = random.Random(self._seed)

    # --- primitives ---

    def uuid(self) -> str:
        # Deterministic-ish when seeded: use rng bits.
        if self._seed is None:
            return str(uuid.uuid4())
        n = self._rng.getrandbits(128)
        return str(uuid.UUID(int=n, version=4))

    def string(self, prefix: str = "", length: int = 8) -> str:
        chars = string.ascii_lowercase + string.digits
        body = "".join(self._rng.choice(chars) for _ in range(length))
        return f"{prefix}{body}"

    def int(self, min_value: int = 1, max_value: int = 1000) -> int:
        return self._rng.randint(min_value, max_value)

    def float(self, min_value: float = 0.0, max_value: float = 1000.0, decimals: int = 2) -> float:
        val = self._rng.uniform(min_value, max_value)
        return round(val, decimals)

    def bool(self) -> bool:
        return self._rng.choice([True, False])

    def choice(self, values: List[Any]) -> Any:
        if not values:
            return None
        return self._rng.choice(values)

    def email(self, name: Optional[str] = None, domain: str = "example.test") -> str:
        base = (name or self.string("user_", 6)).lower().replace(" ", ".")
        return f"{base}@{domain}"

    def phone(self, country_code: str = "+1") -> str:
        n = self._rng.randint(1000000000, 9999999999)
        return f"{country_code}{n}"

    def name(self) -> str:
        first = self.choice(["Alex", "Sam", "Jordan", "Taylor", "Casey", "Riley", "Morgan", "Asha", "Rahul", "Priya"])
        last = self.choice(["Smith", "Patel", "Lee", "Khan", "Garcia", "Brown", "Das", "Singh", "Kim", "Roy"])
        return f"{first} {last}"

    def iso_datetime(self, days_offset: int = 0, seconds_offset: int = 0) -> str:
        base = datetime(2026, 1, 1, tzinfo=timezone.utc) if self._seed is not None else datetime.now(timezone.utc)
        dt = base + timedelta(days=days_offset, seconds=seconds_offset)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def date(self, days_offset: int = 0) -> str:
        base = datetime(2026, 1, 1, tzinfo=timezone.utc) if self._seed is not None else datetime.now(timezone.utc)
        dt = base + timedelta(days=days_offset)
        return dt.strftime("%Y-%m-%d")

    # --- domain-ish helpers ---

    def currency(self) -> str:
        return self.choice(["USD", "EUR", "INR", "GBP"])

    def country(self) -> str:
        return self.choice(["US", "IN", "GB", "DE", "SG"])

    def order_status(self) -> str:
        return self.choice(["PENDING", "CONFIRMED", "CANCELLED"])

    def money_amount(self, min_value: float = 1.0, max_value: float = 500.0) -> float:
        return self.float(min_value, max_value, 2)

    # --- schema-aware generation ---

    def from_json_schema(self, schema: Dict[str, Any], depth: int = 0) -> Any:
        """Generate a value conforming to a JSON schema (best-effort, deterministic when seeded)."""
        if depth > 6:
            return None
        if not isinstance(schema, dict):
            return self.string("val_")

        if "example" in schema:
            return schema["example"]
        if "default" in schema:
            return schema["default"]
        if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
            return self.choice(schema["enum"])
        if "const" in schema:
            return schema["const"]

        # oneOf/anyOf/allOf
        for key in ("oneOf", "anyOf"):
            if key in schema and isinstance(schema[key], list) and schema[key]:
                return self.from_json_schema(schema[key][0], depth + 1)
        if "allOf" in schema and isinstance(schema["allOf"], list):
            merged: Dict[str, Any] = {}
            for part in schema["allOf"]:
                if isinstance(part, dict):
                    merged = _shallow_merge_schema(merged, part)
            if merged:
                return self.from_json_schema(merged, depth + 1)

        t = schema.get("type")
        if isinstance(t, list):
            t = next((x for x in t if x != "null"), t[0] if t else "string")

        if t == "object" or (t is None and ("properties" in schema or "required" in schema)):
            props = schema.get("properties") or {}
            required = set(schema.get("required") or [])
            out: Dict[str, Any] = {}
            for name, prop_schema in props.items():
                if name in required or depth < 2:
                    out[name] = self._value_for_field(name, prop_schema if isinstance(prop_schema, dict) else {}, depth + 1)
            # include required fields even if not in properties
            for name in required:
                if name not in out:
                    out[name] = self._value_for_field(name, {}, depth + 1)
            return out

        if t == "array":
            items = schema.get("items") or {}
            min_items = int(schema.get("minItems", 1))
            max_items = int(schema.get("maxItems", max(min_items, 2)))
            count = min(min_items, max_items)
            return [self.from_json_schema(items if isinstance(items, dict) else {}, depth + 1) for _ in range(max(count, 1))]

        if t == "integer":
            minimum = int(schema.get("minimum", 1))
            maximum = int(schema.get("maximum", max(minimum + 10, 100)))
            return self.int(minimum, maximum)
        if t == "number":
            minimum = float(schema.get("minimum", 1.0))
            maximum = float(schema.get("maximum", max(minimum + 10, 1000.0)))
            return self.float(minimum, maximum)
        if t == "boolean":
            return self.bool()
        if t == "string":
            fmt = schema.get("format")
            if fmt == "date-time":
                return self.iso_datetime()
            if fmt == "date":
                return self.date()
            if fmt == "email":
                return self.email()
            if fmt == "uuid":
                return self.uuid()
            if fmt in ("uri", "url"):
                return f"https://example.test/{self.string('r', 6)}"
            min_len = int(schema.get("minLength", 1))
            max_len = int(schema.get("maxLength", max(min_len, 12)))
            length = min(max(min_len, 6), max_len)
            return self.string("s_", length)

        return self.string("val_")

    def _value_for_field(self, name: str, schema: Dict[str, Any], depth: int) -> Any:
        # Heuristics by field name (helps cross-component realism)
        lname = name.lower()
        if "email" in lname:
            return self.email()
        if lname in ("id", "uuid") or lname.endswith("id") and schema.get("type") in (None, "string"):
            # don't override if schema has enum/format/example
            if not any(k in schema for k in ("enum", "example", "default", "const")):
                prefix = name.replace("Id", "").replace("_id", "").upper()[:4] or "ID"
                return f"{prefix}-{self.int(1000, 9999)}"
        if "phone" in lname or "mobile" in lname:
            return self.phone()
        if "name" in lname and schema.get("type", "string") == "string" and "enum" not in schema:
            if lname in ("firstname", "first_name"):
                return self.name().split()[0]
            if lname in ("lastname", "last_name"):
                return self.name().split()[-1]
            if "customer" in lname or "user" in lname or lname == "name":
                return self.name()
        if "currency" in lname:
            return self.currency()
        if "amount" in lname or "price" in lname or "total" in lname:
            if schema.get("type") in ("number", "integer", None):
                return self.money_amount()
        if "status" in lname and "enum" not in schema and schema.get("type", "string") == "string":
            # leave to schema if it specifies; otherwise generic
            pass
        if ("created" in lname or "updated" in lname) and "time" in lname or schema.get("format") == "date-time":
            return self.iso_datetime()
        return self.from_json_schema(schema, depth)


def _shallow_merge_schema(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        if k == "required" and isinstance(out.get("required"), list) and isinstance(v, list):
            out["required"] = sorted(set(out["required"]) | set(v))
        elif k == "properties" and isinstance(out.get("properties"), dict) and isinstance(v, dict):
            merged = dict(out["properties"])
            merged.update(v)
            out["properties"] = merged
        else:
            out[k] = v
    return out
