"""Example: how to use AuthBroker + CapturedHttpClient inside pytest tests.

This pattern is the intended long-run usage:
- broker is created once per test session (fixture)
- client is created per test (or session) and auto-injects auth
- captures are redacted and saved for debugging/CI artifacts

Run:
    cd /home/user/api-test-hub
    pytest -q examples/pytest_usage_example.py
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ath.auth.broker import AuthBroker
from ath.http.client import CapturedHttpClient
from ath.http.redactor import Redactor


# --- tiny mock service for the example ---
class _Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        if self.path == "/oauth/token":
            body = json.dumps({"access_token": "tok", "token_type": "Bearer", "expires_in": 3600}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_GET(self):
        if self.path == "/orders":
            if self.headers.get("Authorization") != "Bearer tok":
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps({"orders": [{"id": "ORD-1"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture(scope="session")
def mock_server():
    server = HTTPServer(("127.0.0.1", 8099), _Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:8099"
    server.shutdown()


@pytest.fixture()
def broker(tmp_path, mock_server, monkeypatch):
    monkeypatch.setenv("CID", "demo")
    monkeypatch.setenv("CSEC", "demo")
    cfg = tmp_path / "auth.yaml"
    cfg.write_text(
        f"""
profiles:
  orders:
    type: oauth2_client_credentials
    token_url: "{mock_server}/oauth/token"
    client_id: "${{CID}}"
    client_secret: "${{CSEC}}"
""",
        encoding="utf-8",
    )
    return AuthBroker.from_config(str(cfg))


@pytest.fixture()
def api(broker, mock_server, tmp_path):
    # Each test gets a client that captures redacted artifacts.
    client = CapturedHttpClient(
        broker=broker,
        base_url=mock_server,
        capture_dir=str(tmp_path / "captures"),
        redactor=Redactor.secrets_only(),
    )
    yield client
    client.close()


def test_list_orders(api):
    resp = api.get("/orders", auth_profile="orders", env="test")
    assert resp.status_code == 200
    body = resp.json()
    assert body["orders"][0]["id"] == "ORD-1"

    # The capture is redacted (safe to store as CI artifact).
    rec = api.last_record()
    assert rec.request_headers["Authorization"] == "***REDACTED***"
