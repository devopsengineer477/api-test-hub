from __future__ import annotations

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
class SessionLoginAdapter(AuthAdapter):
    """Login to an endpoint and extract a session cookie or token.

    Covers legacy/internal apps that don't use standard OAuth.

    Config:
      type: session_login
      login_url: https://app.example.com/api/auth/login
      method: POST                      # POST (default) or GET
      content_type: json                # 'json' (default) or 'form'
      login_payload:                    # values may be secret references
        username: ${APP_USER}
        password: ${APP_PASS}
      extra_headers: {}                 # optional

      extract:                          # required: how to get the credential
        mode: cookie                    # 'cookie' | 'json_body' | 'header'
        cookie_name: sessionid          # when mode=cookie
        token_field: access_token       # when mode=json_body (dot path supported)
        header_name: Authorization      # when mode=json_body or header
        prefix: "Bearer "               # when mode=json_body
        source_header: X-Auth-Token     # when mode=header

      csrf:                             # optional: extract and inject a CSRF token
        extract_from: cookie            # 'cookie' | 'json_body' | 'header'
        name: csrftoken
        inject_as: header               # 'header' or 'cookie'
        inject_name: X-CSRFToken

      timeout_seconds: 15
      verify_tls: true
    """

    type_name = "session_login"

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        login_url = self._require("login_url")
        method = (self.config.get("method") or "POST").upper()
        content_type = (self.config.get("content_type") or "json").lower()
        timeout = float(self.config.get("timeout_seconds", 15))
        verify_tls = bool(self.config.get("verify_tls", True))
        extra_headers = dict(self.config.get("extra_headers") or {})

        payload_spec = self.config.get("login_payload") or {}
        payload = self._resolve_mapping(payload_spec)

        req_kwargs: Dict[str, Any] = {
            "method": method,
            "url": login_url,
            "headers": extra_headers,
            "timeout": timeout,
            "verify": verify_tls,
        }
        if method in ("POST", "PUT", "PATCH"):
            if content_type == "form":
                req_kwargs["data"] = payload
            else:
                req_kwargs["json"] = payload
        else:
            req_kwargs["params"] = payload

        try:
            resp = httpx.request(**req_kwargs)
        except httpx.RequestError as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': login request to '{login_url}' failed: {e.__class__.__name__}"
            ) from e

        if resp.status_code >= 400:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': login endpoint returned HTTP {resp.status_code} at '{login_url}'."
            )

        extract = self.config.get("extract") or {}
        mode = (extract.get("mode") or "cookie").lower()

        headers_out: Dict[str, str] = {}
        cookies_out: Dict[str, str] = {}
        token_value_for_fingerprint = ""
        meta: Dict[str, Any] = {"login_url": login_url, "extract_mode": mode}

        if mode == "cookie":
            cookie_name = extract.get("cookie_name")
            if not cookie_name:
                raise AuthConfigError(
                    f"Profile '{self.profile_name}': extract.cookie_name is required for mode=cookie"
                )
            cookie_val = resp.cookies.get(cookie_name)
            if not cookie_val:
                raise AuthAcquisitionError(
                    f"Profile '{self.profile_name}': login response did not set cookie '{cookie_name}'"
                )
            cookies_out[cookie_name] = cookie_val
            token_value_for_fingerprint = cookie_val
            meta["cookie_name"] = cookie_name

        elif mode == "json_body":
            body = self._json_body(resp, login_url)
            token_field = extract.get("token_field", "access_token")
            token_val = self._extract_dot_path(body, token_field)
            if token_val is None:
                raise AuthAcquisitionError(
                    f"Profile '{self.profile_name}': login response missing field '{token_field}'"
                )
            header_name = extract.get("header_name", "Authorization")
            prefix = extract.get("prefix", "Bearer ")
            headers_out[header_name] = f"{prefix}{token_val}"
            token_value_for_fingerprint = str(token_val)
            meta["token_field"] = token_field

        elif mode == "header":
            source_header = extract.get("source_header")
            if not source_header:
                raise AuthConfigError(
                    f"Profile '{self.profile_name}': extract.source_header is required for mode=header"
                )
            token_val = resp.headers.get(source_header)
            if not token_val:
                raise AuthAcquisitionError(
                    f"Profile '{self.profile_name}': login response missing header '{source_header}'"
                )
            header_name = extract.get("header_name", "Authorization")
            prefix = extract.get("prefix", "")
            headers_out[header_name] = f"{prefix}{token_val}"
            token_value_for_fingerprint = token_val
            meta["source_header"] = source_header
        else:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': unsupported extract.mode '{mode}'"
            )

        # Optional CSRF extraction.
        csrf = self.config.get("csrf")
        if csrf:
            self._apply_csrf(csrf, resp, headers_out, cookies_out, login_url)

        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers=headers_out,
            cookies=cookies_out,
            token_type="session" if mode == "cookie" else "bearer",
            credential_fingerprint=fingerprint(token_value_for_fingerprint),
            meta=meta,
        )

    def _apply_csrf(
        self,
        csrf: Dict[str, Any],
        resp: httpx.Response,
        headers_out: Dict[str, str],
        cookies_out: Dict[str, str],
        login_url: str,
    ) -> None:
        extract_from = (csrf.get("extract_from") or "cookie").lower()
        name = csrf.get("name")
        if not name:
            raise AuthConfigError(f"Profile '{self.profile_name}': csrf.name is required")
        value: Optional[str] = None
        if extract_from == "cookie":
            value = resp.cookies.get(name)
        elif extract_from == "header":
            value = resp.headers.get(name)
        elif extract_from == "json_body":
            body = self._json_body(resp, login_url)
            raw = self._extract_dot_path(body, name)
            value = str(raw) if raw is not None else None
        else:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': unsupported csrf.extract_from '{extract_from}'"
            )

        if not value:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': could not extract CSRF token '{name}' from {extract_from}"
            )

        inject_as = (csrf.get("inject_as") or "header").lower()
        inject_name = csrf.get("inject_name", name)
        if inject_as == "header":
            headers_out[inject_name] = value
        elif inject_as == "cookie":
            cookies_out[inject_name] = value
        else:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': unsupported csrf.inject_as '{inject_as}'"
            )

    def _resolve_mapping(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        resolved: Dict[str, Any] = {}
        for k, v in spec.items():
            if isinstance(v, str):
                resolved[k] = self.secret_resolver.resolve(v)
            elif isinstance(v, dict):
                resolved[k] = self._resolve_mapping(v)
            elif isinstance(v, list):
                resolved[k] = [
                    self.secret_resolver.resolve(i) if isinstance(i, str) else i for i in v
                ]
            else:
                resolved[k] = v
        return resolved

    def _json_body(self, resp: httpx.Response, url: str) -> Dict[str, Any]:
        try:
            data = resp.json()
        except Exception as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': response from '{url}' was not JSON"
            ) from e
        if not isinstance(data, dict):
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': response from '{url}' had unexpected JSON shape"
            )
        return data

    def _extract_dot_path(self, data: Dict[str, Any], path: str) -> Any:
        cur: Any = data
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return None
        return cur

    def _require(self, name: str) -> str:
        val = self.config.get(name)
        if not val:
            raise AuthConfigError(f"Profile '{self.profile_name}': missing required field '{name}'")
        return str(val)
