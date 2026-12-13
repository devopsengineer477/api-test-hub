from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .base import AuthConfigError


class SecretResolver:
    """Resolves secret references used in auth config.

    Supported reference formats (config values are ALWAYS references, never raw secrets):
      - "${ENV_VAR}"              -> environment variable
      - "env:ENV_VAR"             -> environment variable
      - "dotenv:ENV_VAR"          -> loaded from .env (same as env after load)
      - "file:/path/to/secret"    -> file contents (stripped)
      - "vault://path#field"      -> pluggable vault backend (local JSON vault for demo)
      - "literal:VALUE"           -> explicit literal (ONLY for non-secret identifiers like
                                     client_id or tenant; DO NOT use for passwords/tokens)
      - plain string with no prefix -> treated as literal (convenience for non-secrets like
                                     URLs). Use explicit prefixes for secrets.

    Resolution is deterministic and local. No secrets are logged.
    """

    def __init__(
        self,
        env: Optional[Dict[str, str]] = None,
        dotenv_path: Optional[str] = None,
        local_vault_path: Optional[str] = None,
        allow_plain_literals: bool = True,
    ):
        self._env: Dict[str, str] = dict(os.environ if env is None else env)
        self._local_vault_path = local_vault_path
        self._local_vault_cache: Optional[Dict[str, Any]] = None
        self.allow_plain_literals = allow_plain_literals

        # Load dotenv if present (does not override existing env vars).
        self._load_dotenv(dotenv_path)

    def _load_dotenv(self, explicit_path: Optional[str]) -> None:
        candidates = []
        if explicit_path:
            candidates.append(Path(explicit_path))
        # Common locations
        candidates.extend([Path(".env"), Path("config/.env")])
        for path in candidates:
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, _, val = line.partition("=")
                    key = key.strip()
                    val = val.strip().strip('"').strip("'")
                    if key and key not in self._env:
                        self._env[key] = val
                # Only load the first one found (explicit or default).
                if explicit_path or path.name == ".env":
                    break

    def resolve(self, value: Any) -> Any:
        """Resolve a value that may contain a secret reference."""
        if value is None:
            return None
        if not isinstance(value, str):
            return value

        # ${ENV_VAR} interpolation (supports embedded references)
        if "${" in value:
            return self._interpolate_env(value)

        if value.startswith("env:"):
            name = value[len("env:") :]
            return self._get_env(name)

        if value.startswith("dotenv:"):
            name = value[len("dotenv:") :]
            return self._get_env(name)

        if value.startswith("file:"):
            path = value[len("file:") :]
            return self._read_file(path)

        if value.startswith("vault://"):
            return self._resolve_vault(value)

        if value.startswith("literal:"):
            return value[len("literal:") :]

        # Plain string: allowed for non-secrets (URLs, usernames in dev, etc.)
        if self.allow_plain_literals:
            return value

        raise AuthConfigError(
            f"Plain literal values are disabled; use an explicit reference for: {value!r}"
        )

    def _interpolate_env(self, value: str) -> str:
        # Supports ${NAME} and ${NAME:-default} (default is also treated as literal)
        out = []
        i = 0
        while i < len(value):
            start = value.find("${", i)
            if start == -1:
                out.append(value[i:])
                break
            out.append(value[i:start])
            end = value.find("}", start + 2)
            if end == -1:
                raise AuthConfigError(f"Unclosed env reference in config value: {value!r}")
            expr = value[start + 2 : end]
            if ":-" in expr:
                name, default = expr.split(":-", 1)
                out.append(self._env.get(name, default))
            else:
                out.append(self._get_env(expr))
            i = end + 1
        return "".join(out)

    def _get_env(self, name: str) -> str:
        if name not in self._env:
            raise AuthConfigError(
                f"Environment variable '{name}' is not set. "
                f"Set it in the environment or in a .env file."
            )
        return self._env[name]

    def _read_file(self, path: str) -> str:
        p = Path(path).expanduser()
        if not p.is_file():
            raise AuthConfigError(f"Secret file not found: {path}")
        return p.read_text(encoding="utf-8").strip()

    def _load_local_vault(self) -> Dict[str, Any]:
        if self._local_vault_cache is not None:
            return self._local_vault_cache
        path = self._local_vault_path or os.environ.get("ATH_LOCAL_VAULT")
        if not path:
            raise AuthConfigError(
                "vault:// reference used but no local vault configured. "
                "Set ATH_LOCAL_VAULT or configure local_vault_path."
            )
        p = Path(path)
        if not p.is_file():
            raise AuthConfigError(f"Local vault file not found: {path}")
        try:
            self._local_vault_cache = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise AuthConfigError(f"Local vault file is not valid JSON: {e}") from e
        return self._local_vault_cache

    def _resolve_vault(self, ref: str) -> str:
        # Format: vault://path/to/secret#field
        # Local demo vault is a JSON object; path is a dot path, field after #.
        raw = ref[len("vault://") :]
        if "#" in raw:
            path_part, field_name = raw.split("#", 1)
        else:
            path_part, field_name = raw, "value"

        vault = self._load_local_vault()
        node: Any = vault
        for part in [p for p in path_part.split("/") if p]:
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                # Also try dot-path style at top level
                if isinstance(vault, dict) and path_part in vault:
                    node = vault[path_part]
                    break
                raise AuthConfigError(f"Vault path not found: {path_part!r}")

        if isinstance(node, dict):
            if field_name not in node:
                raise AuthConfigError(
                    f"Vault field '{field_name}' not found at path '{path_part}'"
                )
            return str(node[field_name])
        # If the node itself is a scalar and field is 'value', return it.
        if field_name == "value":
            return str(node)
        raise AuthConfigError(
            f"Vault path '{path_part}' is not an object; cannot read field '{field_name}'"
        )

    # ---------- presence / inspection (never returns secret values) ----------

    def describe_ref(self, value: Any) -> Dict[str, Any]:
        """Describe a config value's secret reference and whether it is present.

        IMPORTANT: Never returns the resolved secret value.
        """
        if value is None:
            return {"ref": None, "kind": "none", "present": True, "detail": "null"}
        if not isinstance(value, str):
            return {"ref": str(value), "kind": "literal", "present": True, "detail": "non-string literal"}

        # ${ENV_VAR} interpolation
        if "${" in value:
            names = []
            i = 0
            missing = []
            has_default = []
            while i < len(value):
                start = value.find("${", i)
                if start == -1:
                    break
                end = value.find("}", start + 2)
                if end == -1:
                    return {"ref": value, "kind": "env_template", "present": False, "detail": "unclosed ${...} reference"}
                expr = value[start + 2 : end]
                if ":-" in expr:
                    name, _default = expr.split(":-", 1)
                    names.append(name)
                    has_default.append(name)
                else:
                    names.append(expr)
                    if expr not in self._env:
                        missing.append(expr)
                i = end + 1
            present = len(missing) == 0
            detail = "all env vars present"
            if missing:
                detail = f"missing env var(s): {', '.join(missing)}"
            elif has_default:
                detail = "present (uses default for some vars)" if any(n in has_default and n not in self._env for n in has_default) else "all env vars present"
            return {"ref": value, "kind": "env_template", "names": names, "present": present, "detail": detail}

        if value.startswith("env:"):
            name = value[len("env:") :]
            present = name in self._env
            return {"ref": value, "kind": "env", "name": name, "present": present, "detail": "set" if present else f"missing env var: {name}"}

        if value.startswith("dotenv:"):
            name = value[len("dotenv:") :]
            present = name in self._env
            return {"ref": value, "kind": "dotenv", "name": name, "present": present, "detail": "set" if present else f"missing env var: {name} (expected via .env/env)"}

        if value.startswith("file:"):
            path = value[len("file:") :]
            p = Path(path).expanduser()
            present = p.is_file()
            return {"ref": value, "kind": "file", "path": path, "present": present, "detail": "file exists" if present else f"file not found: {path}"}

        if value.startswith("vault://"):
            try:
                # Resolve to confirm presence, but DO NOT return the value.
                self._resolve_vault(value)
                return {"ref": value, "kind": "vault", "present": True, "detail": "vault secret found"}
            except Exception as e:
                # Safe: error messages contain path/field names, not secret values.
                return {"ref": value, "kind": "vault", "present": False, "detail": str(e)}

        if value.startswith("literal:"):
            return {"ref": "literal:***", "kind": "literal", "present": True, "detail": "explicit literal (non-ref)"}

        # Plain string (URL, etc.) - not a secret ref
        return {"ref": value, "kind": "plain", "present": True, "detail": "plain value (not a secret ref)"}

    def scan_config_refs(self, config: Any, *, path_prefix: str = "") -> list[Dict[str, Any]]:
        """Recursively scan a config structure and report secret-ref presence.

        Returns secret-bearing references (env/dotenv/${}/file/vault://) and flags
        suspicious plain literals used for sensitive-looking keys.
        Never returns secret values.
        """
        findings: list[Dict[str, Any]] = []
        secret_kinds = {"env", "dotenv", "env_template", "file", "vault"}
        sensitive_key_markers = ("secret", "password", "token", "api_key", "apikey", "private_key", "credential", "access_key")
        if isinstance(config, dict):
            for k, v in config.items():
                p = f"{path_prefix}.{k}" if path_prefix else str(k)
                findings.extend(self.scan_config_refs(v, path_prefix=p))
        elif isinstance(config, list):
            for i, v in enumerate(config):
                findings.extend(self.scan_config_refs(v, path_prefix=f"{path_prefix}[{i}]"))
        elif isinstance(config, str):
            desc = self.describe_ref(config)
            if desc.get("kind") in secret_kinds:
                desc["config_path"] = path_prefix
                findings.append(desc)
            else:
                # Flag plain/literal values sitting under sensitive key names.
                key = (path_prefix.rsplit(".", 1)[-1] if path_prefix else "").lower()
                non_secret_suffixes = ("_url", "_endpoint", "_path", "_name", "_type", "_header", "_field", "_source", "_id_path")
                sensitive_exact = {"password", "secret", "token", "value", "api_key", "apikey", "private_key", "access_key", "client_secret", "refresh_token", "access_token", "id_token", "bearer_token"}
                sensitive_suffixes = ("_password", "_secret", "_token", "_api_key", "_apikey", "_private_key", "_access_key")
                is_sensitive = False
                if key and not any(key.endswith(s) for s in non_secret_suffixes):
                    if key in sensitive_exact or any(key.endswith(s) for s in sensitive_suffixes):
                        is_sensitive = True
                if is_sensitive:
                    findings.append({
                        "ref": "(hidden)",
                        "kind": "plain_sensitive",
                        "present": False,
                        "detail": f"Plain value used for sensitive key '{key}' — use env:/vault:///${{VAR}} reference instead (value hidden).",
                        "config_path": path_prefix,
                    })
        return findings


def build_default_resolver(
    dotenv_path: Optional[str] = None,
    local_vault_path: Optional[str] = None,
) -> SecretResolver:
    return SecretResolver(
        dotenv_path=dotenv_path,
        local_vault_path=local_vault_path,
        allow_plain_literals=True,
    )
