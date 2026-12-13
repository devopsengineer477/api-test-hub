from __future__ import annotations

from typing import Any, Dict

from ..base import AuthAdapter, AuthContext, AuthResult, fingerprint
from .registry import register_adapter


@register_adapter
class ApiKeyAdapter(AuthAdapter):
    """Inject an API key into a header or query parameter.

    Config:
      type: api_key
      name: X-API-Key            # header or query param name
      in: header                 # 'header' (default) or 'query'
      value: ${MY_API_KEY}       # secret reference
      prefix: ""                 # optional prefix (e.g. "ApiKey ")
    """

    type_name = "api_key"

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        name = self.config.get("name")
        if not name:
            raise ValueError(f"Profile '{self.profile_name}': api_key adapter requires 'name'")
        location = (self.config.get("in") or "header").lower()
        if location not in ("header", "query"):
            raise ValueError(
                f"Profile '{self.profile_name}': api_key 'in' must be 'header' or 'query'"
            )
        prefix = self.config.get("prefix", "")
        raw_value = self._resolve_secret(self.config.get("value"), "value")
        final_value = f"{prefix}{raw_value}"

        headers: Dict[str, str] = {}
        query: Dict[str, str] = {}
        if location == "header":
            headers[name] = final_value
        else:
            query[name] = final_value

        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers=headers,
            query=query,
            token_type="api_key",
            credential_fingerprint=fingerprint(raw_value),
            meta={"location": location, "name": name},
        )
