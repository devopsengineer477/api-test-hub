"""End-to-end demo for Module 3: Contract & Schema Intelligence.

What this demonstrates:
- Contract registry (versioned OpenAPI specs per service)
- Response validation against OpenAPI schema (pass + fail cases)
- Schema drift / breaking-change detection (v1 vs v2 diff)
- Rule-based change summary (markdown) — grounded, deterministic, AI-pluggable
- Flow skeleton generation from OpenAPI
- Integration with Module 2: run a real flow with contract validation enabled

Run:
    cd /home/user/api-test-hub
    python examples/demo_contracts.py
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

from ath.contracts.registry import ContractRegistry  # noqa: E402
from ath.contracts.openapi import load_spec, list_operations  # noqa: E402
from ath.contracts.validator import validate_response  # noqa: E402
from ath.contracts.diff import diff_openapi  # noqa: E402
from ath.contracts.generator import generate_flow_from_openapi  # noqa: E402
from ath.auth.broker import AuthBroker  # noqa: E402
from ath.flows.loader import load_settings  # noqa: E402
from ath.flows.runner import FlowRunner  # noqa: E402
from ath.http.redactor import Redactor  # noqa: E402


# ---------------------------------------------------------------------------
# Minimal mock server (same shape as Module 2 demo, for the integration run)
# ---------------------------------------------------------------------------

STATE = {"orders": {}, "reservations": {}, "invoices": {}, "seq": 1000}
LOCK = threading.Lock()


def next_id(prefix: str) -> str:
    with LOCK:
        STATE["seq"] += 1
        return f"{prefix}-{STATE['seq']}"


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(length) if length else b""

    def _json(self):
        raw = self._read_body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _form(self):
        raw = self._read_body().decode("utf-8")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _send(self, status, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _path(self):
        return urlparse(self.path).path

    def _require_bearer(self, expected):
        if self.headers.get("Authorization") != f"Bearer {expected}":
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def _require_api_key(self, expected):
        if self.headers.get("X-API-Key") != expected:
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def do_POST(self):
        path = self._path()
        if path == "/oauth/token":
            data = self._form() if "form" in self.headers.get("Content-Type", "") else self._json()
            if not data.get("client_secret"):
                return self._send(401, {"error": "invalid_client"})
            return self._send(200, {"access_token": "mock-orders-access-token-abc123", "token_type": "Bearer", "expires_in": 3600, "scope": data.get("scope", "")})
        if path == "/partner/idp/token":
            return self._send(200, {"access_token": "mock-partner-idp-token-step1", "token_type": "Bearer", "expires_in": 300})
        if path == "/partner/exchange":
            if not self._require_bearer("mock-partner-idp-token-step1"):
                return
            return self._send(200, {"access_token": "mock-partner-app-token-step2-xyz", "token_type": "Bearer", "expires_in": 1800})
        if path == "/api/orders":
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            body = self._json()
            oid = next_id("ORD")
            order = {"id": oid, "customerId": body.get("customerId"), "items": body.get("items", []), "status": "PENDING", "createdAt": "2026-12-12T00:00:00Z"}
            with LOCK:
                STATE["orders"][oid] = order
            return self._send(201, order)
        if path.startswith("/api/orders/") and path.endswith("/cancel"):
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            oid = path.split("/")[3]
            with LOCK:
                order = STATE["orders"].get(oid)
                if not order:
                    return self._send(404, {"error": "not_found"})
                order["status"] = "CANCELLED"
            return self._send(200, {"id": oid, "status": "CANCELLED"})
        if path == "/api/inventory/reservations":
            if not self._require_api_key("billing-key-abc-456"):
                return
            body = self._json()
            rid = next_id("RSV")
            resv = {"reservationId": rid, "orderId": body.get("orderId"), "sku": body.get("sku"), "qty": body.get("qty"), "status": "RESERVED"}
            with LOCK:
                STATE["reservations"][rid] = resv
            order_id = body.get("orderId")
            def _confirm():
                time.sleep(1.0)
                with LOCK:
                    o = STATE["orders"].get(order_id)
                    if o and o["status"] == "PENDING":
                        o["status"] = "CONFIRMED"
                    for inv in STATE["invoices"].values():
                        if inv.get("orderId") == order_id and inv.get("status") == "CREATED":
                            inv["status"] = "PAID"
            threading.Thread(target=_confirm, daemon=True).start()
            return self._send(201, resv)
        if path == "/api/billing/invoices":
            if not self._require_bearer("mock-partner-app-token-step2-xyz"):
                return
            body = self._json()
            inv_id = next_id("INV")
            inv = {"invoiceId": inv_id, "orderId": body.get("orderId"), "customerId": body.get("customerId"), "amount": body.get("amount"), "currency": body.get("currency", "USD"), "status": "CREATED"}
            with LOCK:
                STATE["invoices"][inv_id] = inv
            return self._send(201, inv)
        return self._send(404, {"error": "not_found"})

    def do_GET(self):
        path = self._path()
        if path.startswith("/api/orders/"):
            if not self._require_bearer("mock-orders-access-token-abc123"):
                return
            oid = path.split("/")[3]
            with LOCK:
                order = STATE["orders"].get(oid)
            if not order:
                return self._send(404, {"error": "not_found"})
            return self._send(200, dict(order))
        if path.startswith("/api/billing/invoices/"):
            if not self._require_bearer("mock-partner-app-token-step2-xyz"):
                return
            inv_id = path.split("/")[-1]
            with LOCK:
                inv = STATE["invoices"].get(inv_id)
            if not inv:
                return self._send(404, {"error": "not_found"})
            return self._send(200, dict(inv))
        return self._send(404, {"error": "not_found"})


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
    if isinstance(data, str):
        print(data)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    os.chdir(ROOT)

    hr("MODULE 3 DEMO: Contract & Schema Intelligence")

    # ------------------------------------------------------------------
    # 1) Registry
    # ------------------------------------------------------------------
    hr("1) Contract registry")
    registry = ContractRegistry("contracts")
    show("Registered services", registry.list_services())
    show("Registry entries", registry.list_entries())

    orders_spec = registry.load("orders")
    show("Orders operations", list_operations(orders_spec))

    # ------------------------------------------------------------------
    # 2) Response validation (pass + fail)
    # ------------------------------------------------------------------
    hr("2) Response validation against OpenAPI schema")

    good_response = {
        "id": "ORD-1001",
        "customerId": "CUST-100",
        "items": [{"sku": "SKU-1", "qty": 2, "unitPrice": 49.99}],
        "status": "PENDING",
        "createdAt": "2026-12-12T00:00:00Z",
    }
    good = validate_response(
        orders_spec, status_code=201, body=good_response,
        method="POST", path="/api/orders",
    )
    show("Valid response (POST /api/orders 201)", good.to_dict())

    bad_response = {
        "id": "ORD-1001",
        # customerId missing (required)
        "items": [{"sku": "SKU-1", "qty": "TWO"}],  # qty wrong type
        "status": "UNKNOWN",  # not in enum
    }
    bad = validate_response(
        orders_spec, status_code=201, body=bad_response,
        method="POST", path="/api/orders",
    )
    show("Invalid response (schema violations caught)", bad.to_dict())

    # ------------------------------------------------------------------
    # 3) Breaking-change diff (v1 vs v2)
    # ------------------------------------------------------------------
    hr("3) Schema drift / breaking-change diff (Orders v1 -> v2)")
    v1 = load_spec("contracts/orders/openapi.yaml")
    v2 = load_spec("contracts/orders/openapi_v2_breaking.yaml")
    report = diff_openapi(v1, v2)
    show("Diff summary", report.to_dict()["summary"])
    show("Diff report (markdown)", report.to_markdown())

    # Save report
    out = Path("reports/contracts/orders_v1_to_v2_diff.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    md_out = Path("reports/contracts/orders_v1_to_v2_diff.md")
    md_out.write_text(report.to_markdown(), encoding="utf-8")
    print(f"\nSaved: {out}")
    print(f"Saved: {md_out}")

    # ------------------------------------------------------------------
    # 4) Generate a flow skeleton from spec
    # ------------------------------------------------------------------
    hr("4) Generate flow skeleton from OpenAPI (deterministic baseline)")
    generated = generate_flow_from_openapi(
        orders_spec,
        service_name="orders",
        auth_profile="orders_api",
        env="staging",
    )
    show("Generated flow skeleton (review & enrich before use)", generated)
    gen_path = Path("reports/contracts/generated_orders_flow.yaml")
    import yaml
    gen_path.write_text(yaml.safe_dump(generated, sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"\nSaved: {gen_path}")

    # ------------------------------------------------------------------
    # 5) Integration: run Module 2 flow with contract validation enabled
    # ------------------------------------------------------------------
    hr("5) Integration: run real flow with contract validation enabled")
    server = start_mock_server(8090)
    time.sleep(0.1)

    broker = AuthBroker.from_config("config/auth.yaml")
    settings = load_settings("config/settings.yaml")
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
        contract_registry=registry,          # <-- Module 3 integration
        auto_validate_contracts=True,        # validate every step that has a matching spec
    )

    result = runner.run_file("flows/create_order_e2e.yaml", env="local")
    show("Flow result with contract checks", {
        "flow": result.flow_name,
        "status": result.status,
        "duration_ms": round(result.duration_ms, 2),
        "steps": [
            {
                "name": s.name,
                "status": s.status,
                "assertions": f"{sum(1 for a in s.assertions if a.get('passed'))}/{len(s.assertions)} passed",
                "contract_checks": [a for a in s.assertions if ".contract" in a.get("name", "")],
            }
            for s in result.steps
        ],
    })

    server.shutdown()

    hr("DONE")
    print("Module 3 is working.")
    print("Next: Module 4 (AI Test Copilot) — RAG-based test drafting, failure triage,")
    print("      coverage suggestions (grounded in specs/flows/defects, review-gated).")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
