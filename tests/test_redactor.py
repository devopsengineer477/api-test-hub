from ath.http.redactor import Redactor


def test_redacts_sensitive_headers():
    r = Redactor.secrets_only()
    headers = {
        "Authorization": "Bearer secret-token",
        "X-API-Key": "abc123",
        "Content-Type": "application/json",
        "X-Request-Id": "req-1",
    }
    out = r.redact_headers(headers)
    assert out["Authorization"] == "***REDACTED***"
    assert out["X-API-Key"] == "***REDACTED***"
    assert out["Content-Type"] == "application/json"
    assert out["X-Request-Id"] == "req-1"


def test_redacts_sensitive_body_fields():
    r = Redactor.secrets_only()
    body = {
        "username": "tester",
        "password": "super-secret",
        "nested": {"access_token": "tok123", "token_type": "Bearer"},
        "items": [{"client_secret": "x"}, {"name": "ok"}],
    }
    out = r.redact_body(body)
    assert out["username"] == "tester"
    assert out["password"] == "***REDACTED***"
    assert out["nested"]["access_token"] == "***REDACTED***"
    # token_type is allowlisted as safe metadata
    assert out["nested"]["token_type"] == "Bearer"
    assert out["items"][0]["client_secret"] == "***REDACTED***"
    assert out["items"][1]["name"] == "ok"


def test_strict_mode_redacts_pii():
    r = Redactor.strict()
    body = {"email": "user@example.com", "name": "Alice", "phone": "12345"}
    out = r.redact_body(body)
    assert out["email"] == "***REDACTED***"
    assert out["phone"] == "***REDACTED***"
    assert out["name"] == "Alice"


def test_redact_text_masks_bearer_and_secrets():
    r = Redactor.secrets_only()
    text = "Authorization: Bearer abc.def.ghi and password=hunter2"
    out = r.redact_text(text)
    assert "abc.def.ghi" not in out
    assert "hunter2" not in out
    assert "***REDACTED***" in out
