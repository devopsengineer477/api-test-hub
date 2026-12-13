"""Small expression utilities used across modules.

- Template rendering: "{{var}}" / "{{nested.path}}" in strings, dicts, lists.
- Dot-path extraction: "$.a.b[0].c" / "a.b.c" from JSON-like structures.

These are intentionally simple and deterministic (no eval).
"""

from __future__ import annotations

import re
from typing import Any, Dict

_TEMPLATE_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\-\[\]]+)\s*\}\}")


def render_templates(value: Any, variables: Dict[str, Any]) -> Any:
    """Render {{var}} placeholders in strings/lists/dicts.

    - If the whole string is a single placeholder, the original type is preserved
      (e.g. "{{count}}" -> 3, not "3").
    - Otherwise, placeholders are string-interpolated.
    - Missing variables are left as the original placeholder (visible, not silently empty).
    """
    if isinstance(value, str):
        m = _TEMPLATE_RE.fullmatch(value.strip())
        if m:
            key = m.group(1)
            resolved = lookup_path(variables, key)
            return value if resolved is _MISSING else resolved

        def repl(match: re.Match[str]) -> str:
            key = match.group(1)
            resolved = lookup_path(variables, key)
            if resolved is _MISSING:
                return match.group(0)
            return str(resolved)

        return _TEMPLATE_RE.sub(repl, value)
    if isinstance(value, dict):
        return {k: render_templates(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [render_templates(v, variables) for v in value]
    return value


class _Missing:
    def __repr__(self) -> str:
        return "<MISSING>"


_MISSING = _Missing()


def lookup_path(data: Any, path: str) -> Any:
    """Lookup a dot/bracket path in dict/list structures.

    Supports: "a.b.c", "a[0].b", "$.a.b", "items.0.id".
    Returns _MISSING if not found.
    """
    if path is None:
        return _MISSING
    if path.startswith("$."):
        path = path[2:]
    elif path == "$":
        return data
    if path == "":
        return data

    # Tokenize: split on dots, but also handle [index]
    tokens: list[str] = []
    for part in path.split("."):
        if part == "":
            continue
        # split foo[0][1]
        buf = ""
        i = 0
        while i < len(part):
            if part[i] == "[":
                if buf:
                    tokens.append(buf)
                    buf = ""
                j = part.find("]", i)
                if j == -1:
                    tokens.append(part[i + 1 :])
                    i = len(part)
                else:
                    tokens.append(part[i + 1 : j])
                    i = j + 1
            else:
                buf += part[i]
                i += 1
        if buf:
            tokens.append(buf)

    cur: Any = data
    for tok in tokens:
        if isinstance(cur, dict):
            if tok in cur:
                cur = cur[tok]
            else:
                return _MISSING
        elif isinstance(cur, list):
            try:
                idx = int(tok)
            except ValueError:
                return _MISSING
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return _MISSING
        else:
            return _MISSING
    return cur


def extract_dot_path(data: Any, path: str) -> Any:
    """Public extractor: returns None if missing (convenient for step extraction)."""
    v = lookup_path(data, path)
    return None if v is _MISSING else v
