from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import httpx

from ...core.expr import render_templates as _render_templates, extract_dot_path as _extract_dot_path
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
class CustomTokenExchangeAdapter(AuthAdapter):
    """Config-driven token exchange chain for bespoke auth flows.

    Use this when auth requires multiple hops (e.g. get token from IDP A, exchange it
    at service B for an app-specific token, inject into requests).

    Config:
      type: custom_token_exchange
      variables:                        # optional static/secret vars available to templates
        client_id: ${CLIENT_ID}
        client_secret: ${CLIENT_SECRET}

      steps:
        - name: get_idp_token
          request:
            method: POST
            url: https://idp.example.com/oauth/token
            content_type: form          # json | form
            headers: {}
            body:
              grant_type: client_credentials
              client_id: "{{client_id}}"
              client_secret: "{{client_secret}}"
          extract:
            idp_token: "$.access_token"

        - name: exchange
          request:
            method: POST
            url: https://app.example.com/auth/exchange
            content_type: json
            headers:
              Authorization: "Bearer {{idp_token}}"
            body:
              scope: "orders"
          extract:
            app_token: "$.token"
            expires_in: "$.expires_in"

      inject:
        mode: header                    # header | cookie | query
        header_name: Authorization      # for header mode
        prefix: "Bearer "               # optional
        value: "{{app_token}}"          # template
        # for cookie mode: cookie_name + value
        # for query mode:  param_name + value

      expires_in_seconds: "{{expires_in}}"  # optional number or template
      timeout_seconds: 15
      verify_tls: true
    """

    type_name = "custom_token_exchange"

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        timeout = float(self.config.get("timeout_seconds", 15))
        verify_tls = bool(self.config.get("verify_tls", True))

        # Seed variables from config.variables (resolving secrets) + context.
        variables: Dict[str, Any] = {
            "env": ctx.env,
            "profile": ctx.profile,
            "role": ctx.role or "",
            "tenant": ctx.tenant or "",
        }
        for k, v in (self.config.get("variables") or {}).items():
            variables[k] = self.secret_resolver.resolve(v) if isinstance(v, str) else v

        steps = self.config.get("steps") or []
        if not isinstance(steps, list) or not steps:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': custom_token_exchange requires a non-empty 'steps' list"
            )

        for i, step in enumerate(steps):
            step_name = step.get("name") or f"step_{i+1}"
            self._run_step(step, step_name, variables, timeout, verify_tls)

        inject = self.config.get("inject") or {}
        return self._build_result(inject, variables, ctx)

    def _run_step(
        self,
        step: Dict[str, Any],
        step_name: str,
        variables: Dict[str, Any],
        timeout: float,
        verify_tls: bool,
    ) -> None:
        req = step.get("request") or {}
        method = (req.get("method") or "POST").upper()
        url = _render_templates(req.get("url"), variables)
        if not url:
            raise AuthConfigError(
                f"Profile '{self.profile_name}' step '{step_name}': request.url is required"
            )

        headers = _render_templates(req.get("headers") or {}, variables)
        content_type = (req.get("content_type") or "json").lower()
        body_spec = req.get("body")
        body = _render_templates(body_spec, variables) if body_spec is not None else None

        req_kwargs: Dict[str, Any] = {
            "method": method,
            "url": str(url),
            "headers": headers,
            "timeout": float(req.get("timeout_seconds", timeout)),
            "verify": bool(req.get("verify_tls", verify_tls)),
        }
        if method in ("POST", "PUT", "PATCH") and body is not None:
            if content_type == "form":
                req_kwargs["data"] = body
            else:
                req_kwargs["json"] = body
        elif body is not None:
            req_kwargs["params"] = body

        try:
            resp = httpx.request(**req_kwargs)
        except httpx.RequestError as e:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}' step '{step_name}': request to '{url}' failed: {e.__class__.__name__}"
            ) from e

        if resp.status_code >= 400:
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}' step '{step_name}': HTTP {resp.status_code} from '{url}'"
            )

        # Expose response helpers to extraction.
        response_json = None
        content_type_resp = resp.headers.get("content-type", "")
        if "json" in content_type_resp:
            try:
                response_json = resp.json()
            except Exception:
                response_json = None

        extract_spec = step.get("extract") or {}
        for var_name, path in extract_spec.items():
            value = self._extract_from_response(path, resp, response_json, step_name)
            if value is None:
                raise AuthAcquisitionError(
                    f"Profile '{self.profile_name}' step '{step_name}': could not extract '{var_name}' using '{path}'"
                )
            variables[var_name] = value

        # Also store raw status for debugging/branching if needed.
        variables[f"{step_name}_status"] = resp.status_code

    def _extract_from_response(
        self, path: str, resp: httpx.Response, response_json: Any, step_name: str
    ) -> Any:
        if not isinstance(path, str):
            return path
        if path.startswith("header:"):
            return resp.headers.get(path[len("header:") :])
        if path.startswith("cookie:"):
            return resp.cookies.get(path[len("cookie:") :])
        # Default: JSON dot path
        if response_json is None:
            # Try parsing anyway
            try:
                response_json = resp.json()
            except Exception:
                return None
        return _extract_dot_path(response_json, path)

    def _build_result(
        self, inject: Dict[str, Any], variables: Dict[str, Any], ctx: AuthContext
    ) -> AuthResult:
        mode = (inject.get("mode") or "header").lower()
        value = _render_templates(inject.get("value", ""), variables)
        if value is None or str(value) == "":
            raise AuthAcquisitionError(
                f"Profile '{self.profile_name}': inject.value resolved to empty; check extract paths"
            )
        value = str(value)
        prefix = _render_templates(inject.get("prefix", ""), variables) or ""
        final_value = f"{prefix}{value}"

        headers: Dict[str, str] = {}
        cookies: Dict[str, str] = {}
        query: Dict[str, str] = {}

        if mode == "header":
            header_name = inject.get("header_name", "Authorization")
            headers[header_name] = final_value
        elif mode == "cookie":
            cookie_name = inject.get("cookie_name")
            if not cookie_name:
                raise AuthConfigError(
                    f"Profile '{self.profile_name}': inject.cookie_name required for mode=cookie"
                )
            cookies[str(cookie_name)] = final_value
        elif mode == "query":
            param_name = inject.get("param_name")
            if not param_name:
                raise AuthConfigError(
                    f"Profile '{self.profile_name}': inject.param_name required for mode=query"
                )
            query[str(param_name)] = final_value
        else:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': unsupported inject.mode '{mode}'"
            )

        expires_at = None
        exp_spec = self.config.get("expires_in_seconds")
        if exp_spec is not None:
            rendered = _render_templates(exp_spec, variables)
            try:
                expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(rendered))
            except (TypeError, ValueError):
                expires_at = None

        # Safe metadata: only variable names, not values.
        safe_meta = {
            "steps": [s.get("name") or f"step_{i+1}" for i, s in enumerate(self.config.get("steps") or [])],
            "inject_mode": mode,
            "extracted_vars": [k for k in variables.keys() if k not in {"env", "profile", "role", "tenant"}],
        }

        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers=headers,
            cookies=cookies,
            query=query,
            token_type="custom_exchange",
            expires_at=expires_at,
            credential_fingerprint=fingerprint(value),
            meta=safe_meta,
        )
