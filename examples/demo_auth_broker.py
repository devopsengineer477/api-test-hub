"""End-to-end demo for Module 1: Auth Broker + Redacted HTTP Capture.

What this demonstrates:
- A single AuthBroker resolving 6 different auth types from config (no secrets in YAML).
- Token caching (second call is a cache hit).
- A CapturedHttpClient that injects auth automatically and writes REDACTED request/response
  artifacts to reports/.
- A local mock server simulating multi-component auth patterns (OAuth2 CC, API key,
  session login, custom token exchange chain).

Run:
    cd /home/user/api-test-hub
    python examples/demo_auth_broker.py
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

# Allow running from repo root without installing.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ath.auth.broker import AuthBroker  # noqa: E402
from ath.http.client import CapturedHttpClient  # noqa: E402
from ath.http.redactor import Redactor  # noqa: E402


# ---------------------------------------------------------------------------
# Local mock server (simulates the auth services + protected APIs)
# ---------------------------------------------------------------------------

class MockHandler(BaseHTTPRequestHandler):
    # Silence default logging
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def _json(self) -> dict:
        raw = self._read_body()
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _form(self) -> dict:
        raw = self._read_body().decode("utf-8")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _send_json(self, status: int, payload: dict, headers: dict | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _unauthorized(self, msg: str = "unauthorized") -> None:
        self._send_json(401, {"error": msg})

    def do_POST(self) -> None:  # noqa: N802
        # --- OAuth2 client credentials (orders) ---
        if self.path == "/oauth/token":
            content_type = self.headers.get("Content-Type", "")
            if "application/x-www-form-urlencoded" in content_type:
                data = self._form()
            else:
                data = self._json()
            # Basic validation (demo only)
            if data.get("grant_type") != "client_credentials":
                return self._send_json(400, {"error": "unsupported_grant_type"})
            if not data.get("client_id") or not data.get("client_secret"):
                # Could also be basic auth; accept basic too.
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Basic "):
                    return self._send_json(401, {"error": "invalid_client"})
            return self._send_json(
                200,
                {
                    "access_token": "mock-orders-access-token-abc123",
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "scope": data.get("scope", ""),
                },
            )

        # --- Partner IDP token (step 1 of exchange) ---
        if self.path == "/partner/idp/token":
            data = self._form()
            if data.get("client_id") != "partner-client" or not data.get("client_secret"):
                return self._send_json(401, {"error": "invalid_client"})
            return self._send_json(
                200,
                {
                    "access_token": "mock-partner-idp-token-step1",
                    "token_type": "Bearer",
                    "expires_in": 300,
                },
            )

        # --- Partner token exchange (step 2) ---
        if self.path == "/partner/exchange":
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer mock-partner-idp-token-step1":
                return self._unauthorized("invalid idp token for exchange")
            body = self._json()
            return self._send_json(
                200,
                {
                    "access_token": "mock-partner-app-token-step2-xyz",
                    "token_type": "Bearer",
                    "expires_in": 1800,
                    "audience": body.get("audience"),
                },
            )

        # --- Legacy portal login (session cookie) ---
        if self.path == "/auth/login":
            body = self._json()
            if body.get("username") != "tester" or not body.get("password"):
                return self._send_json(401, {"error": "invalid_credentials"})
            return self._send_json(
                200,
                {"ok": True, "user": body["username"]},
                headers={"Set-Cookie": "sessionid=mock-session-cookie-portal-789; Path=/; HttpOnly"},
            )

        return self._send_json(404, {"error": "not_found", "path": self.path})

    def do_GET(self) -> None:  # noqa: N802
        # --- Orders API (expects OAuth2 bearer) ---
        if self.path.startswith("/api/orders"):
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer mock-orders-access-token-abc123":
                return self._unauthorized("missing or invalid bearer token")
            return self._send_json(
                200,
                {
                    "orders": [
                        {"id": "ORD-1001", "status": "CONFIRMED", "total": 149.99},
                        {"id": "ORD-1002", "status": "PENDING", "total": 89.50},
                    ],
                    "count": 2,
                },
            )

        # --- Billing API (expects X-API-Key) ---
        if self.path.startswith("/api/billing/invoices"):
            api_key = self.headers.get("X-API-Key", "")
            if api_key != "billing-key-abc-456":
                return self._unauthorized("missing or invalid api key")
            return self._send_json(
                200,
                {
                    "invoices": [
                        {"id": "INV-9001", "orderId": "ORD-1001", "paid": True},
                    ]
                },
            )

        # --- Gateway (expects any Bearer JWT) ---
        if self.path.startswith("/api/gateway/health"):
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer ") or len(auth) < 20:
                return self._unauthorized("missing or invalid jwt")
            # In real life we'd verify signature; demo just confirms it was injected.
            return self._send_json(200, {"status": "ok", "service": "gateway", "auth": "jwt-accepted"})

        # --- Portal (expects session cookie) ---
        if self.path.startswith("/api/portal/profile"):
            cookie = self.headers.get("Cookie", "")
            if "sessionid=mock-session-cookie-portal-789" not in cookie:
                return self._unauthorized("missing or invalid session")
            return self._send_json(200, {"username": "tester", "role": "qa", "email": "tester@example.com"})

        # --- Partner-protected resource (expects exchanged app token) ---
        if self.path.startswith("/api/partner/orders"):
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer mock-partner-app-token-step2-xyz":
                return self._unauthorized("missing or invalid exchanged token")
            return self._send_json(200, {"ok": True, "source": "partner-exchange", "orders": []})

        # --- Local dev endpoint (expects static bearer) ---
        if self.path.startswith("/api/local/ping"):
            auth = self.headers.get("Authorization", "")
            if auth != "Bearer local-dev-token-xyz":
                return self._unauthorized("missing or invalid static token")
            return self._send_json(200, {"pong": True})

        return self._send_json(404, {"error": "not_found", "path": self.path})


def start_mock_server(port: int = 8090) -> HTTPServer:
    server = HTTPServer(("127.0.0.1", port), MockHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def hr(title: str) -> None:
    print(f"\n{'=' * 72}")
    print(title)
    print("=" * 72)


def show(label: str, data: object) -> None:
    print(f"\n-- {label} --")
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    os.chdir(ROOT)  # so relative config/.env paths resolve

    server = start_mock_server(8090)
    time.sleep(0.1)

    hr("MODULE 1 DEMO: Auth Broker + Redacted HTTP Capture")
    print("Mock API server running at http://127.0.0.1:8090")
    print("Config: config/auth.yaml (NO secrets) | Secrets: .env (local demo only)")

    # Build broker from config.
    broker = AuthBroker.from_config("config/auth.yaml")

    show("Configured auth profiles", broker.list_profiles())
    show("Available adapter types", sorted(list(__import__("ath.auth.adapters", fromlist=["ADAPTER_REGISTRY"]).ADAPTER_REGISTRY.keys())))

    # --- 1) Resolve each auth profile and show SAFE summary ---
    hr("1) Resolve each auth profile (safe summaries only)")

    profiles_to_demo = [
        ("orders_api", "local"),
        ("billing_api", "local"),
        ("local_dev", "local"),
        ("gateway_internal", "local"),
        ("legacy_portal", "local"),
        ("partner_exchange", "local"),
    ]

    results = {}
    for profile, env in profiles_to_demo:
        result = broker.get_auth(profile, env=env)
        results[profile] = result
        show(
            f"{profile} ({result.adapter})",
            {
                "safe_summary": result.safe_summary(),
                "injected_header_names": list(result.headers.keys()),
                "injected_cookie_names": list(result.cookies.keys()),
                "injected_query_names": list(result.query.keys()),
                # NOTE: we intentionally do NOT print header/cookie values.
            },
        )

    # --- 2) Cache demo ---
    hr("2) Cache demo (second call should be a cache hit, no re-auth)")
    t0 = time.perf_counter()
    again = broker.get_auth("orders_api", env="local")
    dt_ms = (time.perf_counter() - t0) * 1000
    show(
        "orders_api second call",
        {
            "same_fingerprint": again.credential_fingerprint == results["orders_api"].credential_fingerprint,
            "seconds_until_expiry": again.seconds_until_expiry(),
            "call_time_ms": round(dt_ms, 3),
            "note": "Cache hit returns instantly; no token endpoint call.",
        },
    )

    # --- 3) Use the captured HTTP client to call protected APIs ---
    hr("3) Make authenticated API calls via CapturedHttpClient (redacted capture)")

    # Use strict redaction to also mask PII fields like email in responses.
    redactor = Redactor.strict()
    client = CapturedHttpClient(
        broker=broker,
        base_url="http://127.0.0.1:8090",
        capture_dir="reports/demo",
        redactor=redactor,
        timeout=10.0,
    )

    calls = [
        ("GET", "/api/orders", "orders_api"),
        ("GET", "/api/billing/invoices", "billing_api"),
        ("GET", "/api/gateway/health", "gateway_internal"),
        ("GET", "/api/portal/profile", "legacy_portal"),
        ("GET", "/api/partner/orders", "partner_exchange"),
        ("GET", "/api/local/ping", "local_dev"),
    ]

    for method, path, profile in calls:
        resp = client.request(method, path, auth_profile=profile, env="local")
        body = resp.json()
        show(
            f"{method} {path}  [profile={profile}]",
            {"status": resp.status_code, "response_body": body},
        )

    # --- 4) Show redacted capture artifacts ---
    hr("4) Redacted capture artifact (what gets saved to reports/)")
    last = client.last_record()
    if last:
        show("Last captured record (REDACTED)", last.to_dict())
        print("\nNOTE: Authorization/Cookie/X-API-Key values are masked as ***REDACTED***.")
        print("      PII fields (e.g. email) are also masked because we used Redactor.strict().")

    # Show files written
    report_files = sorted(Path("reports/demo").glob("*.json"))
    show("Capture files written", [str(p) for p in report_files[-6:]])

    # --- 5) Audit log (safe metadata, no secrets) ---
    hr("5) Auth audit log (safe metadata only)")
    audit = broker.audit_log()
    # Show a compact view
    compact = [
        {k: e[k] for k in ("timestamp", "action", "profile", "env", "adapter", "success")}
        for e in audit
    ]
    show("Audit events", compact)
    audit_path = broker.write_audit_log("reports/demo/auth_audit.json")
    print(f"\nFull audit log written to: {audit_path}")

    # Export all captured records as one file too.
    export_path = client.export_records("reports/demo/all_captures.json")
    print(f"All captured HTTP records written to: {export_path}")

    hr("DONE")
    print("Module 1 is working.")
    print("Next: Module 2 (Flow Orchestrator) will build on this to run multi-component")
    print("      API flows with variable extraction, retries, and end-to-end assertions.")
    print("\nKey files:")
    print("  - config/auth.yaml              (auth profiles, NO secrets)")
    print("  - .env                          (local demo secrets; never commit real ones)")
    print("  - src/ath/auth/broker.py        (unified AuthBroker)")
    print("  - src/ath/auth/adapters/        (pluggable auth adapters)")
    print("  - src/ath/http/client.py        (auth-aware HTTP client + capture)")
    print("  - src/ath/http/redactor.py      (redaction for logs/reports/LLM safety)")
    print("  - reports/demo/                 (redacted capture artifacts)")

    client.close()
    server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
