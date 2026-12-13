from __future__ import annotations

from ..base import AuthAdapter, AuthContext, AuthResult, fingerprint
from .registry import register_adapter


@register_adapter
class BearerStaticAdapter(AuthAdapter):
    """Use a static bearer token (dev/local or short-lived manual token).

    Config:
      type: bearer_static
      token: ${STATIC_TOKEN}     # secret reference
      prefix: "Bearer "          # optional, default "Bearer "
      header_name: Authorization # optional
    """

    type_name = "bearer_static"

    def authenticate(self, ctx: AuthContext) -> AuthResult:
        token = self._resolve_secret(self.config.get("token"), "token")
        prefix = self.config.get("prefix", "Bearer ")
        header_name = self.config.get("header_name", "Authorization")
        value = f"{prefix}{token}" if prefix else token
        return AuthResult(
            profile=self.profile_name,
            adapter=self.type_name,
            env=ctx.env,
            headers={header_name: value},
            token_type="bearer",
            credential_fingerprint=fingerprint(token),
            meta={"header_name": header_name},
        )
