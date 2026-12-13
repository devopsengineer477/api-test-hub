from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict

import jwt  # PyJWT

from ..base import AuthAdapter, AuthConfigError, AuthContext, AuthResult, fingerprint
from .registry import register_adapter


@register_adapter
class JwtSignedAdapter(AuthAdapter):
    """Mint a self-signed JWT and use it as a credential (service-to-service / service account).

    Config:
      type: jwt_signed
      algorithm: HS256                 # HS256/HS384/HS512/RS256/RS384/RS512/ES256...
      issuer: "my-test-runner"         # optional
      subject: "svc-test"              # optional
      audience: "target-service"       # optional (string or list)
      ttl_seconds: 300
      header_name: Authorization
      prefix: "Bearer "
      extra_claims: {role: "tester"}   # optional static claims

      # One of:
      secret: ${JWT_HS_SECRET}         # for HMAC algorithms
      private_key: ${JWT_PRIVATE_KEY}  # PEM (or file:... reference) for RSA/EC
    """

    type_name = "jwt_signed"

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        algorithm = (self.config.get("algorithm") or "HS256").upper()
        ttl = int(self.config.get("ttl_seconds", 300))
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=ttl)

        claims: Dict[str, Any] = {
            "iat": int(now.timestamp()),
            "exp": int(exp.timestamp()),
        }
        if self.config.get("issuer"):
            claims["iss"] = self.config["issuer"]
        if self.config.get("subject"):
            claims["sub"] = self.config["subject"]
        if self.config.get("audience"):
            claims["aud"] = self.config["audience"]
        if ctx.tenant:
            claims["tenant"] = ctx.tenant
        if ctx.role:
            claims["role"] = ctx.role
        extra = self.config.get("extra_claims") or {}
        claims.update(extra)

        key = self._resolve_key(algorithm)
        try:
            token = jwt.encode(claims, key, algorithm=algorithm)
        except Exception as e:
            raise AuthConfigError(
                f"Profile '{self.profile_name}': failed to sign JWT ({algorithm}): {e.__class__.__name__}"
            ) from e

        header_name = self.config.get("header_name", "Authorization")
        prefix = self.config.get("prefix", "Bearer ")
        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers={header_name: f"{prefix}{token}"},
            token_type="jwt",
            expires_at=exp,
            credential_fingerprint=fingerprint(token),
            meta={
                "algorithm": algorithm,
                "iss": claims.get("iss"),
                "sub": claims.get("sub"),
                "aud": claims.get("aud"),
            },
        )

    def _resolve_key(self, algorithm: str) -> str:
        if algorithm.startswith("HS"):
            return self._resolve_secret(self.config.get("secret"), "secret")
        # Asymmetric: private key PEM
        if self.config.get("private_key"):
            return self._resolve_secret(self.config.get("private_key"), "private_key")
        if self.config.get("private_key_path"):
            # Resolve as a file reference
            path = self.config["private_key_path"]
            return self._resolve_secret(f"file:{path}", "private_key_path")
        raise AuthConfigError(
            f"Profile '{self.profile_name}': jwt_signed requires 'secret' (HS*) or "
            f"'private_key'/'private_key_path' (RS*/ES*/PS*)"
        )
