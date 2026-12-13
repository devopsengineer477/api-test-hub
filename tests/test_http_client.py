import json
from pathlib import Path

import httpx
import respx

from ath.auth.broker import AuthBroker
from ath.http.client import CapturedHttpClient
from ath.http.redactor import Redactor


def make_broker(tmp_path: Path, monkeypatch) -> AuthBroker:
    monkeypatch.setenv("KEY", "secret-key")
    cfg = {
        "profiles": {
            "svc": {
                "type": "api_key",
                "name": "X-API-Key",
                "in": "header",
                "value": "${KEY}",
            }
        }
    }
    p = tmp_path / "auth.yaml"
    import yaml

    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return AuthBroker.from_config(str(p))


@respx.mock
def test_client_injects_auth_and_captures_redacted(tmp_path: Path, monkeypatch):
    broker = make_broker(tmp_path, monkeypatch)
    respx.get("https://api.example.com/orders").mock(
        return_value=httpx.Response(200, json={"orders": [{"id": 1}], "token_echo": "should-not-leak"})
    )

    capture_dir = tmp_path / "reports"
    client = CapturedHttpClient(
        broker=broker,
        capture_dir=str(capture_dir),
        redactor=Redactor.secrets_only(),
    )
    resp = client.get(
        "https://api.example.com/orders",
        auth_profile="svc",
        env="test",
    )
    assert resp.status_code == 200

    # Auth header was injected
    sent = respx.calls[0].request
    assert sent.headers["X-API-Key"] == "secret-key"
    # Correlation ID was added
    assert "X-Correlation-ID" in sent.headers

    # Capture was written
    files = list(capture_dir.glob("*.json"))
    assert len(files) == 1
    record = json.loads(files[0].read_text())
    # Secret must be redacted in capture
    assert record["request"]["headers"]["X-API-Key"] == "***REDACTED***"
    # Response body captured
    assert record["response"]["status_code"] == 200
    assert record["response"]["body"]["orders"][0]["id"] == 1
    # Auth metadata present but no secret
    assert record["auth"]["profile"] == "svc"
    assert "secret-key" not in files[0].read_text()

    client.close()


@respx.mock
def test_client_without_broker(tmp_path: Path):
    respx.post("https://api.example.com/items").mock(
        return_value=httpx.Response(201, json={"id": "x"})
    )
    client = CapturedHttpClient(capture_dir=str(tmp_path / "r"))
    resp = client.post("https://api.example.com/items", json_body={"name": "thing"})
    assert resp.status_code == 201
    rec = client.last_record()
    assert rec is not None
    assert rec.request_body == {"name": "thing"}
    client.close()
