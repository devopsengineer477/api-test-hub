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
class OAuth2PasswordAdapter(AuthAdapter):
    """OAuth2 Resource Owner Password Credentials grant (legacy; use only when required).

    Config:
      type: oauth2_password
      token_url: https://idp.example.com/oauth/token
      client_id: ${CLIENT_ID}          # optional depending on provider
      client_secret: ${CLIENT_SECRET}  # optional
      username: ${USERNAME}
      password: ${PASSWORD}
      scope: "openid profile"          # optional
      audience: ...                    # optional
      extra_params: {}                 # optional
      client_auth_method: body         # 'body' or 'basic'
      timeout_seconds: 15
      verify_tls: true
    """

    type_name = "oauth2_password"

    def supports_refresh(self) -> bool:
        return True

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        token_url = self._require("token_url")
        username = self._resolve_secret(self.config.get("username"), "username")
        password = self._resolve_secret(self.config.get("password"), "password")
        client_id = self._resolve_optional(self.config.get("client_id"))
        client_secret = self._resolve_optional(self.config.get("client_secret"))
        scope = self._effective_scope(ctx)
        audience = self.config.get("audience")
        extra_params = self.config.get("extra_params") or {}
        client_auth_method = (self.config.get("client_auth_method") or "body").lower()
        timeout = float(self.config.get("timeout_seconds", 15))
        verify_tls = bool(self.config.get("verify_tls", True))

        data: Dict[str, Any] = {
            "grant_type": "password",
            "username": username,
            "password": password,
        }
        if scope:
            data["scope"] = scope
        if audience:
            data["audience"] = audience
        data.update(extra_params)

        headers = {"Accept": "application/json"}
        auth = None
        if client_auth_method == "basic":
            if not client_id or not client_secret:
                raise AuthConfigError(
                    f"Profile '{self.profile_name}': basic client_auth_method requires client_id and client_secret"
                )
            auth = (client_id, client_secret)
        else:
            if client_id:
                data["client_id"] = client_id
            if client_secret:
                data["client_secret"] = client_secret

        try:
            resp = httpx.post(
                token_url, data=data, headers=headers, auth=auth, timeout=timeout, verify=verify_tls
            )
        except httpx.RequestError as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token request to '{token_url}' failed: {e.__class__.__name__}"
            ) from e

        if resp.status_code >= 400:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token endpoint returned HTTP {resp.status_code} "
                f"for password grant at '{token_url}'."
            )

        try:
            payload = resp.json()
        except Exception as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token endpoint returned non-JSON response"
            ) from e

        token = payload.get(self.config.get("token_field", "access_token"))
        if not token:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': token response missing access_token"
            )

        token_type = payload.get(self.config.get("token_type_field", "token_type"), "Bearer")
        expires_at = None
        expires_in = payload.get(self.config.get("expires_in_field", "expires_in"))
        if expires_in is not None:
            try:
                expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))
            except (TypeError, ValueError):
                expires_at = None

        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers={"Authorization": f"{token_type} {token}"},
            token_type=str(token_type),
            expires_at=expires_at,
            credential_fingerprint=fingerprint(str(token)),
            meta={"grant_type": "password", "username": username, "scope": payload.get("scope") or scope},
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
