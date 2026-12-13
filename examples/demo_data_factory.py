"""End-to-end demo for Module 5: Test Data Factory.

What this demonstrates:
- Deterministic (seeded) test data generation
- Cross-component referential consistency (customer -> order -> invoice -> payment)
- Schema-aware payload generation from OpenAPI request schema
- PII masking/anonymization for data pulled from real environments
- Entity graph as a cleanup/traceability inventory
- Integration: generated payload used in a real multi-component flow (Modules 1+2+5)

Run:
    cd /home/user/api-test-hub
    python examples/demo_data_factory.py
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

from ath.data.factory import TestDataFactory  # noqa: E402
from ath.data.masking import PIIMasker  # noqa: E402
from ath.contracts.openapi import load_spec  # noqa: E402
from ath.auth.broker import AuthBroker  # noqa: E402
from ath.flows.loader import load_settings  # noqa: E402
from ath.flows.runner import FlowRunner  # noqa: E402
from ath.http.redactor import Redactor  # noqa: E402


# ---------------------------------------------------------------------------
# Mock server (same multi-component system)
# ---------------------------------------------------------------------------
STATE = {"orders": {}, "invoices": {}, "reservations": {}, "seq": 3000}
LOCK = threading.Lock()


def next_id(prefix):
    with LOCK:
        STATE["seq"] += 1
        return f"{prefix}-{STATE['seq']}"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        return

    def _read(self):
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def _json(self):
        r = self._read()
        return json.loads(r) if r else {}

    def _form(self):
        return {k: v[0] for k, v in parse_qs(self._read().decode()).items()}

    def _send(self, code, payload):
        b = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _path(self):
        return urlparse(self.path).path

    def do_POST(self):
        p = self._path()
        if p == "/oauth/token":
            d = self._form() if "form" in self.headers.get("Content-Type", "") else self._json()
            if not d.get("client_secret"):
                return self._send(401, {"error": "invalid"})
            return self._send(200, {"access_token": "mock-orders-access-token-abc123", "token_type": "Bearer", "expires_in": 3600})
        if p == "/partner/idp/token":
            return self._send(200, {"access_token": "mock-partner-idp-token-step1", "expires_in": 300})
        if p == "/partner/exchange":
            if self.headers.get("Authorization") != "Bearer mock-partner-idp-token-step1":
                return self._send(401, {"error": "unauthorized"})
            return self._send(200, {"access_token": "mock-partner-app-token-step2-xyz", "expires_in": 1800})
        if p == "/api/orders":
            if self.headers.get("Authorization") != "Bearer mock-orders-access-token-abc123":
                return self._send(401, {"error": "unauthorized"})
            body = self._json()
            oid = next_id("ORD")
            order = {"id": oid, "customerId": body.get("customerId"), "items": body.get("items", []), "status": "PENDING"}
            with LOCK:
                STATE["orders"][oid] = order
            return self._send(201, order)
        if p == "/api/inventory/reservations":
            if self.headers.get("X-API-Key") != "billing-key-abc-456":
                return self._send(401, {"error": "unauthorized"})
            body = self._json()
            rid = next_id("RSV")
            oid = body.get("orderId")
            def confirm():
                time.sleep(0.5)
                with LOCK:
                    o = STATE["orders"].get(oid)
                    if o:
                        o["status"] = "CONFIRMED"
                    for inv in STATE["invoices"].values():
                        if inv.get("orderId") == oid:
                            inv["status"] = "PAID"
            threading.Thread(target=confirm, daemon=True).start()
            return self._send(201, {"reservationId": rid, "orderId": oid, "sku": body.get("sku"), "qty": body.get("qty"), "status": "RESERVED"})
        if p == "/api/billing/invoices":
            if self.headers.get("Authorization") != "Bearer mock-partner-app-token-step2-xyz":
                return self._send(401, {"error": "unauthorized"})
            body = self._json()
            inv = {"invoiceId": next_id("INV"), "orderId": body.get("orderId"), "customerId": body.get("customerId"), "amount": body.get("amount"), "currency": body.get("currency", "USD"), "status": "CREATED"}
            with LOCK:
                STATE["invoices"][inv["invoiceId"]] = inv
            return self._send(201, inv)
        if p.endswith("/cancel"):
            return self._send(200, {"status": "CANCELLED"})
        return self._send(404, {})

    def do_GET(self):
        p = self._path()
        if p.startswith("/api/orders/"):
            oid = p.split("/")[3]
            with LOCK:
                o = STATE["orders"].get(oid)
            if not o:
                return self._send(404, {})
            return self._send(200, dict(o))
        if p.startswith("/api/billing/invoices/"):
            iid = p.split("/")[-1]
            with LOCK:
                inv = STATE["invoices"].get(iid)
            if not inv:
                return self._send(404, {})
            return self._send(200, dict(inv))
        return self._send(404, {})


def start_server(port=8090):
    srv = HTTPServer(("127.0.0.1", port), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def hr(title):
    print(f"\n{'=' * 72}")
    print(title)
    print("=" * 72)


def show(label, data):
    print(f"\n-- {label} --")
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    os.chdir(ROOT)

    hr("MODULE 5 DEMO: Test Data Factory")

    # 1) Deterministic generation
    hr("1) Deterministic (seeded) generation")
    f1 = TestDataFactory(seed=123)
    f2 = TestDataFactory(seed=123)
    a = f1.build_customer()
    b = f2.build_customer()
    show("Same seed -> same customer", {"run_a": a, "run_b": b, "identical": a == b})

    # 2) Cross-component referential consistency
    hr("2) Cross-component referential consistency (entity graph)")
    factory = TestDataFactory(seed=42)
    customer = factory.build_customer(overrides={"name": "Asha Patel", "email": "asha.patel@realcorp.example"})
    order = factory.build_order()  # auto-links to customer
    invoice = factory.build_invoice()  # auto-links to order + customer + amount
    payment = factory.build_payment()  # auto-links to order + invoice + amount

    show("Customer", customer)
    show("Order (linked to customer)", {"id": order["id"], "customerId": order["customerId"], "amount": order["amount"], "status": order["status"]})
    show("Invoice (linked to order+customer+amount)", {"id": invoice["id"], "orderId": invoice["orderId"], "customerId": invoice["customerId"], "amount": invoice["amount"]})
    show("Payment (linked to order+invoice+amount)", {"id": payment["id"], "orderId": payment["orderId"], "invoiceId": payment["invoiceId"], "amount": payment["amount"], "method": payment["method"]})
    show("Entity graph summary", {k: v for k, v in factory.snapshot().items() if k != "records"})

    # 3) Schema-aware generation from OpenAPI
    hr("3) Schema-aware payload generation from OpenAPI request schema")
    spec = load_spec("contracts/orders/openapi.yaml")
    payload = factory.from_openapi_request(spec, operation_id="createOrder")
    show("Generated createOrder request payload (from OpenAPI schema)", payload)

    # 4) PII masking/anonymization
    hr("4) PII masking/anonymization (for data pulled from real envs)")
    real_record = {
        "customerId": "CUST-999",
        "name": "Asha Patel",
        "email": "asha.patel@realcorp.example",
        "phone": "+91-9876543210",
        "address": "12 MG Road, Kolkata",
        "orderId": "ORD-555",
        "notes": "VIP customer",
    }
    masked = PIIMasker(mode="mask").mask_record(real_record)
    anonymized = PIIMasker(mode="anonymize").mask_record(real_record)
    show("Original (simulated real data)", real_record)
    show("Masked (for logs/reports)", masked)
    show("Anonymized (deterministic, reusable as test data)", anonymized)

    # 5) Integration: use factory data in a real flow run
    hr("5) Integration: factory-generated data used in a real flow (Modules 1+2+5)")
    srv = start_server(8090)
    time.sleep(0.1)

    # Build a consistent dataset for this run
    run_factory = TestDataFactory(seed=99)
    run_customer = run_factory.build_customer()
    run_order_payload = run_factory.from_openapi_request(spec, operation_id="createOrder", overrides={"customerId": run_customer["id"]})

    broker = AuthBroker.from_config("config/auth.yaml")
    settings = load_settings("config/settings.yaml")
    settings["environments"]["local"]["services"] = {
        "orders": "http://127.0.0.1:8090",
        "inventory": "http://127.0.0.1:8090",
        "billing": "http://127.0.0.1:8090",
    }
    runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(), report_dir="reports/flows")

    # Run the e2e flow with factory-generated variables
    result = runner.run_file(
        "flows/create_order_e2e.yaml",
        env="local",
        variables={
            "customer_id": run_customer["id"],
            "sku": run_order_payload["items"][0]["sku"],
            "qty": run_order_payload["items"][0]["qty"],
            "unit_price": run_order_payload["items"][0].get("unitPrice", 49.99),
        },
    )

    show("Flow run using factory-generated data", {
        "status": result.status,
        "customer_id_used": run_customer["id"],
        "order_payload_generated_from_spec": run_order_payload,
        "steps": [{"name": s.name, "status": s.status, "http_status": s.response_status} for s in result.steps],
        "report": result.report_path,
    })

    srv.shutdown()

    hr("DONE")
    print("Module 5 is working.")
    print("Next: Module 6 (Quality Dashboard) — risk/flow coverage, flake trends, MTTR,")
    print("      contract-violation trends, PR impact view.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
