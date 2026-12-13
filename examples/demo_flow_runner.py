"""End-to-end demo for Module 2: Flow Orchestrator.

What this demonstrates:
- A multi-component API flow (Orders + Inventory + Billing) defined as YAML.
- Different auth per service (OAuth2, API key, custom token exchange) resolved by Module 1.
- Variable extraction across steps (order_id -> inventory + billing -> polling).
- Assertions (status, body fields, existence).
- Polling for eventual consistency (order becomes CONFIRMED asynchronously).
- Cleanup steps (on_failure) - shown as skipped on success.
- Redacted per-request capture + a flow run report.

Run:
    cd /home/user/api-test-hub
    python examples/demo_flow_runner.py
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ath.flows.runner import FlowRunner  # noqa: E402
from ath.flows.loader import load_settings  # noqa: E402
from ath.auth.broker import AuthBroker  # noqa: E402
from ath.http.redactor import Redactor  # noqa: E402


# ---------------------------------------------------------------------------
# Stateful mock server simulating Orders + Inventory + Billing + Auth
# ---------------------------------------------------------------------------

STATE = {
    "orders": {},       # order_id -> order dict
    "reservations": {}, # reservation_id -> dict
    "invoices": {},     # invoice_id -> dict
    "seq": 1000,
}
STATE_LOCK = threading.Lock()


def next_id(prefix: str) -> str:
    with STATE_LOCK:
        STATE["seq"] += 1
        return f"{prefix}-{STATE['seq']}"


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def _json(self) -> dict:
        raw = self._read_body()
        return json.loads(raw.decode("utf-8")) if raw else {}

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

    def _path(self) -> str:
        return urlparse(self.path).path

    def _require_bearer(self, expected: str) -> bool:
        if self.headers.get("Authorization") != f"Bearer {expected}":
            self._send_json(401, {"error": "unauthorized", "reason": "invalid or missing bearer token"})
            return False
        return True

    def _require_api_key(self, expected: str) -> bool:
        if self.headers.get("X-API-Key") != expected:
            self._send_json(401, {"error": "unauthorized", "reason": "invalid or missing api key"})
            return False
        return True

    # -------- AUTH --------
    def do_POST(self):  # noqa: N802
        path = self._path()

        # OAuth2 client credentials
        if path == "/oauth/token":
            data = self._form() if "form" in self.headers.get("Content-Type", "") else self._json()
            if data.get("grant_type") != "client_credentials" or not data.get("client_secret"):
                return self._send_json(401, {"error": "invalid_client"})
            return self._send_json(200, {
                "access_token": "mock-orders-access-token-abc123",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": data.get("scope", ""),
            })

        # Partner token exchange step 1
        if path == "/partner/idp/token":
            data = self._form()
            if not data.get("client_secret"):
                return self._send_json(401, {"error": "invalid_client"})
            return self._send_json(200, {"access_token": "mock-partner-idp-token-step1", "token_type": "Bearer", "expires_in": 300})

        # Partner token exchange step 2
        if path == "/partner/exchange":
            if not self._require_bearer("mock-partner-idp-token-step1"):
                return
            body = self._json()
            return self._send_json(200, {
                "access_token": "mock-partner-app-token-step2-xyz",
                "token_type": "Bearer",
                "expires_in": 1800,
                "audience": body.get("audience"),
            })

        # Create order (Orders service, OAuth2)
        if path == "/api/orders":
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            body = self._json()
            order_id = next_id("ORD")
            order = {
                "id": order_id,
                "customerId": body.get("customerId"),
                "items": body.get("items", []),
                "status": "PENDING",
                "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            with STATE_LOCK:
                STATE["orders"][order_id] = order
            return self._send_json(201, order)

        # Cancel order
        if path.startswith("/api/orders/") and path.endswith("/cancel"):
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            order_id = path.split("/")[3]
            with STATE_LOCK:
                order = STATE["orders"].get(order_id)
                if not order:
                    return self._send_json(404, {"error": "not_found"})
                if order["status"] == "CONFIRMED":
                    return self._send_json(409, {"error": "already_confirmed", "id": order_id})
                order["status"] = "CANCELLED"
            return self._send_json(200, {"id": order_id, "status": "CANCELLED"})

        # Reserve inventory (Inventory service, API key)
        if path == "/api/inventory/reservations":
            if not self._require_api_key("billing-key-abc-456"):
                return
            body = self._json()
            rid = next_id("RSV")
            resv = {
                "reservationId": rid,
                "orderId": body.get("orderId"),
                "sku": body.get("sku"),
                "qty": body.get("qty"),
                "status": "RESERVED",
            }
            with STATE_LOCK:
                STATE["reservations"][rid] = resv
            # Simulate async downstream processing: confirm order + mark invoice paid shortly after reservation.
            order_id = body.get("orderId")

            def _async_confirm():
                time.sleep(1.2)  # simulate eventual consistency
                with STATE_LOCK:
                    order = STATE["orders"].get(order_id)
                    if order and order["status"] == "PENDING":
                        order["status"] = "CONFIRMED"
                    # mark any invoice for this order as PAID
                    for inv in STATE["invoices"].values():
                        if inv.get("orderId") == order_id and inv.get("status") == "CREATED":
                            inv["status"] = "PAID"

            threading.Thread(target=_async_confirm, daemon=True).start()
            return self._send_json(201, resv)

        # Create billing invoice (Billing service, partner-exchange token)
        if path == "/api/billing/invoices":
            if not self._require_bearer("mock-partner-app-token-step2-xyz"):
                return
            body = self._json()
            inv_id = next_id("INV")
            inv = {
                "invoiceId": inv_id,
                "orderId": body.get("orderId"),
                "customerId": body.get("customerId"),
                "amount": body.get("amount"),
                "currency": body.get("currency", "USD"),
                "status": "CREATED",
            }
            with STATE_LOCK:
                STATE["invoices"][inv_id] = inv
            return self._send_json(201, inv)

        return self._send_json(404, {"error": "not_found", "path": path})

    def do_GET(self):  # noqa: N802
        path = self._path()

        # Get order
        if path.startswith("/api/orders/"):
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            order_id = path.split("/")[3]
            with STATE_LOCK:
                order = STATE["orders"].get(order_id)
            if not order:
                return self._send_json(404, {"error": "not_found"})
            return self._send_json(200, dict(order))

        # Get invoice
        if path.startswith("/api/billing/invoices/"):
            if not self._require_bearer("mock-partner-app-token-step2-xyz"):
                return
            inv_id = path.split("/")[-1]
            with STATE_LOCK:
                inv = STATE["invoices"].get(inv_id)
            if not inv:
                return self._send_json(404, {"error": "not_found"})
            return self._send_json(200, dict(inv))

        return self._send_json(404, {"error": "not_found", "path": path})


def start_mock_server(port: int = 8090) -> HTTPServer:
    server = HTTPServer(("127.0.0.1", port), MockHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server


def hr(title: str) -> None:
    print(f"\n{'=' * 72}")
    print(title)
    print("=" * 72)


def show(label: str, data: object) -> None:
    print(f"\n-- {label} --")
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    os.chdir(ROOT)
    server = start_mock_server(8090)
    time.sleep(0.1)

    hr("MODULE 2 DEMO: Flow Orchestrator (multi-component API flow)")
    print("Mock services running at http://127.0.0.1:8090")
    print("Flow: flows/create_order_e2e.yaml")
    print("Auth: config/auth.yaml  |  Settings: config/settings.yaml (local env)")

    broker = AuthBroker.from_config("config/auth.yaml")
    settings = load_settings("config/settings.yaml")

    # Override settings base URLs to point at our mock server for this demo.
    # (Auth endpoints in config/auth.yaml also point to 127.0.0.1:8090 for local env.)
    settings["environments"]["local"]["services"] = {
        "orders": "http://127.0.0.1:8090",
        "inventory": "http://127.0.0.1:8090",
        "billing": "http://127.0.0.1:8090",
    }

    runner = FlowRunner(
        broker=broker,
        settings=settings,
        redactor=Redactor.secrets_only(),
        report_dir="reports/flows",
        capture_http=True,
    )

    result = runner.run_file("flows/create_order_e2e.yaml", env="local")

    hr("FLOW RESULT")
    show("Summary", {
        "flow": result.flow_name,
        "status": result.status,
        "env": result.env,
        "duration_ms": round(result.duration_ms, 2),
        "correlation_id": result.correlation_id,
        "report": result.report_path,
    })

    show("Steps", [
        {
            "name": s.name,
            "phase": s.phase,
            "status": s.status,
            "http_status": s.response_status,
            "attempt/poll_iters": s.poll_iterations or s.attempt,
            "duration_ms": round(s.duration_ms, 2),
            "assertions": f"{sum(1 for a in s.assertions if a.get('passed'))}/{len(s.assertions)} passed" if s.assertions else "-",
            "extracted": s.extracted,
            "error": s.error,
        }
        for s in result.steps
    ])

    show("Final variables (safe view)", result.variables_final)

    # Show the saved report path and a snippet
    if result.report_path and Path(result.report_path).exists():
        report = json.loads(Path(result.report_path).read_text())
        show("Report (top-level keys)", list(report.keys()))
        print(f"\nFull flow report: {result.report_path}")

    # Show one of the per-request captured HTTP records (redacted)
    hr("SAMPLE REDACTED HTTP CAPTURE (from this flow)")
    capture_files = sorted(Path("reports/flows/create_order_e2e").glob("*/*.json"))
    if capture_files:
        # pick the billing create call (has partner-exchange auth)
        chosen = None
        for f in capture_files:
            rec = json.loads(f.read_text())
            if "billing/invoices" in rec["request"]["url"] and rec["request"]["method"] == "POST":
                chosen = rec
                break
        if not chosen:
            chosen = json.loads(capture_files[0].read_text())
        show("Captured request/response (redacted)", chosen)

    hr("DONE")
    print("Module 2 is working.")
    print("Next: Module 3 (Contract & Schema Intelligence) — OpenAPI registry, response")
    print("      schema validation, drift detection, breaking-change summaries.")

    server.shutdown()
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
