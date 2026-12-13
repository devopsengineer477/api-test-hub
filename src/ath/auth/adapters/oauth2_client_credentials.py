from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import httpx

from ..base import (
    AuthAcquisitionError,
    AuthAdapter,
    AuthConfigError,
    AuthContext,
    AuthResult,
    fingerprint,
)
from .registry import register_adapter


@register_adapter
class OAuth2ClientCredentialsAdapter(AuthAdapter):
    """OAuth2 Client Credentials grant.

    Config:
      type: oauth2_client_credentials
      token_url: https://idp.example.com/oauth/token
      client_id: ${CLIENT_ID}
      client_secret: ${CLIENT_SECRET}
      scope: "read:orders write:orders"     # optional
      audience: "https://api.example.com"    # optional
      extra_params: {resource: "..."}        # optional
      extra_headers: {}                      # optional
      client_auth_method: body               # 'body' (default) or 'basic'
      token_field: access_token              # default
      expires_in_field: expires_in           # default (seconds)
      token_type_field: token_type           # default
      timeout_seconds: 15
      verify_tls: true
    """

    type_name = "oauth2_client_credentials"

    def supports_refresh(self) -> bool:
        # Client credentials can be re-requested; "refresh" means re-acquire.
        return True

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        token_url = self._require("token_url")
        client_id = self._resolve_secret(self.config.get("client_id"), "client_id")
        client_secret = self._resolve_secret(self.config.get("client_secret"), "client_secret")
        scope = self._effective_scope(ctx)
        audience = self.config.get("audience")
        extra_params = self.config.get("extra_params") or {}
        extra_headers = self.config.get("extra_headers") or {}
        client_auth_method = (self.config.get("client_auth_method") or "body").lower()
        timeout = float(self.config.get("timeout_seconds", 15))
        verify_tls = bool(self.config.get("verify_tls", True))

        data: Dict[str, Any] = {"grant_type": "client_credentials"}
        if scope:
            data["scope"] = scope
        if audience:
            data["audience"] = audience
        data.update(extra_params)

        headers: Dict[str, str] = {"Accept": "application/json", **extra_headers}
        auth = None
        if client_auth_method == "basic":
            auth = (client_id, client_secret)
        elif client_auth_method == "body":
            data["client_id"] = client_id
            data["client_secret"] = client_secret
        else:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': client_auth_method must be 'body' or 'basic'"
            )

        try:
            resp = httpx.post(
                token_url,
                data=data,
                headers=headers,
                auth=auth,
                timeout=timeout,
                verify=verify_tls,
            )
        except httpx.RequestError as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token request to '{token_url}' failed: {e.__class__.__name__}"
            ) from e

        if resp.status_code >= 400:
            # Do NOT include response body (may contain sensitive error details).
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token endpoint returned HTTP {resp.status_code} "
                f"for client_credentials grant at '{token_url}'."
            )

        payload = self._parse_json(resp, token_url)
        return self._build_result(payload, ctx, scope=scope, audience=audience)

    def _build_result(
        self,
        payload: Dict[str, Any],
        ctx: AuthContext,
        scope: Optional[str],
        audience: Optional[str],
    ) -> AuthResult:
        token_field = self.config.get("token_field", "access_token")
        expires_in_field = self.config.get("expires_in_field", "expires_in")
        token_type_field = self.config.get("token_type_field", "token_type")

        token = payload.get(token_field)
        if not token:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token response missing field '{token_field}'"
            )

        token_type = payload.get(token_type_field, "Bearer")
        expires_at = None
        expires_in = payload.get(expires_in_field)
        if expires_in is not None:
            try:
                expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
            except (TypeError, ValueError):
                expires_at = None

        # Some providers return scope in response.
        granted_scope = payload.get("scope") or scope
        meta = {"grant_type": "client_credentials"}
        if granted_scope:
            meta["scope"] = granted_scope
        if audience:
            meta["audience"] = audience

        header_name = self.config.get("header_name", "Authorization")
        prefix = self.config.get("prefix", f"{token_type} ")
        # Normalize prefix: ensure space if it looks like "Bearer"
        if prefix and not prefix.endswith(" "):
            # But only for typical token types; keep as-is if user provided custom.
            if prefix.lower() in ("bearer", "basic", "token"):
                prefix = prefix + " "

        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers={header_name: f"{prefix}{token}"},
            token_type=str(token_type),
            expires_at=expires_at,
            credential_fingerprint=fingerprint(str(token)),
            meta=meta,
        )

    def _effective_scope(self, ctx: AuthContext) -> Optional[str]:
        if ctx.scopes:
            return " ".join(ctx.scopes)
        scope = self.config.get("scope")
        if isinstance(scope, list):
            return " ".join(scope)
        return scope

    def _require(self, name: str) -> str:
        val = self.config.get(name)
        if not val:
            raise AuthConfigError(f"Profile '{self.profile_name}': missing required field '{name}'")
        return str(val)

    def _parse_json(self, resp: httpx.Response, token_url: str) -> Dict[str, Any]:
        try:
            data = resp.json()
        except Exception as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token endpoint '{token_url}' returned non-JSON response"
            ) from e
        if not isinstance(data, dict):
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token endpoint '{token_url}' returned unexpected JSON shape"
            )
        return data
