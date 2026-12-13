import json
from pathlib import Path

import httpx
import pytest
import respx

from ath.auth.broker import AuthBroker
from ath.auth.base import AuthConfigError


def write_config(tmp_path: Path, data: dict) -> Path:
    p = tmp_path / "auth.yaml"
    import yaml

    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


@respx.mock
def test_oauth2_client_credentials_authenticates_and_caches(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CID", "my-client")
    monkeypatch.setenv("CSECRET", "my-secret")

    route = respx.post("https://idp.example.com/oauth/token").mock(
        return_value=httpx.Response(
            200,
            json={"access_token": "tok-123", "token_type": "Bearer", "expires_in": 3600},
        )
    )

    cfg = {
        "version": 1,
        "profiles": {
            "svc": {
                "type": "oauth2_client_credentials",
                "token_url": "https://idp.example.com/oauth/token",
                "client_id": "${CID}",
                "client_secret": "${CSECRET}",
                "scope": "read write",
            }
        },
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))

    r1 = broker.get_auth("svc", env="staging")
    assert r1.headers["Authorization"] == "Bearer tok-123"
    assert r1.token_type == "Bearer"
    assert r1.expires_at is not None
    assert r1.credential_fingerprint != "none"
    assert route.call_count == 1

    # Second call should hit cache
    r2 = broker.get_auth("svc", env="staging")
    assert r2.headers["Authorization"] == "Bearer tok-123"
    assert route.call_count == 1

    # Force refresh should call again
    r3 = broker.get_auth("svc", env="staging", force_refresh=True)
    assert r3.headers["Authorization"] == "Bearer tok-123"
    assert route.call_count == 2


@respx.mock
def test_session_login_extracts_cookie(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("U", "tester")
    monkeypatch.setenv("P", "pass")

    respx.post("https://app.example.com/login").mock(
        return_value=httpx.Response(
            200,
            json={"ok": True},
            headers={"set-cookie": "sessionid=abc123; Path=/; HttpOnly"},
        )
    )

    cfg = {
        "profiles": {
            "portal": {
                "type": "session_login",
                "login_url": "https://app.example.com/login",
                "method": "POST",
                "login_payload": {"username": "${U}", "password": "${P}"},
                "extract": {"mode": "cookie", "cookie_name": "sessionid"},
            }
        }
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    r = broker.get_auth("portal")
    assert r.cookies["sessionid"] == "abc123"
    assert r.adapter == "session_login"


@respx.mock
def test_custom_token_exchange_chain(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CID", "cid")
    monkeypatch.setenv("CSECRET", "csecret")

    respx.post("https://idp.example.com/token").mock(
        return_value=httpx.Response(200, json={"access_token": "idp-tok", "expires_in": 300})
    )
    exchange_route = respx.post("https://app.example.com/exchange").mock(
        return_value=httpx.Response(200, json={"access_token": "app-tok", "expires_in": 600})
    )

    cfg = {
        "profiles": {
            "partner": {
                "type": "custom_token_exchange",
                "variables": {"client_id": "${CID}", "client_secret": "${CSECRET}"},
                "steps": [
                    {
                        "name": "idp",
                        "request": {
                            "method": "POST",
                            "url": "https://idp.example.com/token",
                            "content_type": "form",
                            "body": {
                                "grant_type": "client_credentials",
                                "client_id": "{{client_id}}",
                                "client_secret": "{{client_secret}}",
                            },
                        },
                        "extract": {"idp_token": "$.access_token"},
                    },
                    {
                        "name": "exchange",
                        "request": {
                            "method": "POST",
                            "url": "https://app.example.com/exchange",
                            "content_type": "json",
                            "headers": {"Authorization": "Bearer {{idp_token}}"},
                            "body": {"audience": "orders"},
                        },
                        "extract": {"app_token": "$.access_token", "expires_in": "$.expires_in"},
                    },
                ],
                "inject": {
                    "mode": "header",
                    "header_name": "Authorization",
                    "prefix": "Bearer ",
                    "value": "{{app_token}}",
                },
                "expires_in_seconds": "{{expires_in}}",
            }
        }
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    r = broker.get_auth("partner")
    assert r.headers["Authorization"] == "Bearer app-tok"
    assert r.adapter == "custom_token_exchange"
    assert r.expires_at is not None

    # Verify the exchange request carried the idp token
    sent = exchange_route.calls[0].request
    assert sent.headers["Authorization"] == "Bearer idp-tok"


def test_api_key_adapter(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KEY", "k123")
    cfg = {
        "profiles": {
            "billing": {
                "type": "api_key",
                "name": "X-API-Key",
                "in": "header",
                "value": "${KEY}",
            }
        }
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    r = broker.get_auth("billing")
    assert r.headers == {"X-API-Key": "k123"}
    assert r.meta["location"] == "header"


def test_jwt_signed_adapter(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "supersecret")
    cfg = {
        "profiles": {
            "gw": {
                "type": "jwt_signed",
                "algorithm": "HS256",
                "issuer": "test",
                "subject": "svc",
                "audience": "api",
                "ttl_seconds": 120,
                "secret": "${JWT_SECRET}",
            }
        }
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    r = broker.get_auth("gw")
    token = r.headers["Authorization"].removeprefix("Bearer ")
    # Decode without verification just to inspect claims
    import jwt

    claims = jwt.decode(token, "supersecret", algorithms=["HS256"], audience="api")
    assert claims["iss"] == "test"
    assert claims["sub"] == "svc"


def test_env_override_merges_config(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CID", "c")
    monkeypatch.setenv("CSECRET", "s")

    cfg = {
        "profiles": {
            "svc": {
                "type": "oauth2_client_credentials",
                "token_url": "https://default.example.com/token",
                "client_id": "${CID}",
                "client_secret": "${CSECRET}",
                "environments": {
                    "staging": {"token_url": "https://staging.example.com/token"},
                },
            }
        }
    }
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    desc = broker.describe_profile("svc", env="staging")
    assert desc["config"]["token_url"] == "https://staging.example.com/token"
    # Secret values must be masked in description
    assert desc["config"]["client_secret"] == "***"


def test_unknown_profile_raises(tmp_path: Path):
    cfg = {"profiles": {"a": {"type": "bearer_static", "token": "literal:x"}}}
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    with pytest.raises(AuthConfigError) as e:
        broker.get_auth("nope")
    assert "Unknown auth profile" in str(e.value)


def test_audit_log_records_events(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("K", "super-secret-value-999")
    cfg = {"profiles": {"p": {"type": "api_key", "name": "X", "in": "header", "value": "${K}"}}}
    broker = AuthBroker.from_config(str(write_config(tmp_path, cfg)))
    broker.get_auth("p")
    broker.get_auth("p")  # cache hit
    log = broker.audit_log()
    assert len(log) == 2
    assert log[0]["action"] == "acquire"
    assert log[1]["action"] == "cache_hit"
    # No secrets in audit
    assert "super-secret-value-999" not in json.dumps(log)
