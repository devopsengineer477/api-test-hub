"""End-to-end demo for Module 4: AI Test Copilot (grounded, review-gated).

What this demonstrates:
- Deterministic failure triage from a real failed flow report (Modules 2+3+4 together)
- Coverage gap suggestions from OpenAPI spec + existing flows
- Draft test ideas generated from a contract diff (breaking-change driven)
- Grounded Q&A over local artifacts (retrieval + redaction gate)
- Optional mock LLM enrichment path (pluggable; no external model required)

Run:
    cd /home/user/api-test-hub
    python examples/demo_ai_copilot.py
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

from ath.auth.broker import AuthBroker  # noqa: E402
from ath.flows.loader import load_settings  # noqa: E402
from ath.flows.runner import FlowRunner  # noqa: E402
from ath.http.redactor import Redactor  # noqa: E402
from ath.contracts.registry import ContractRegistry  # noqa: E402
from ath.ai.copilot import AICopilot  # noqa: E402
from ath.ai.providers import MockProvider  # noqa: E402


# ---------------------------------------------------------------------------
# Mock server with an intentional contract-breaking bug in billing response
# ---------------------------------------------------------------------------

STATE = {"orders": {}, "reservations": {}, "invoices": {}, "seq": 2000}
LOCK = threading.Lock()


def next_id(prefix: str) -> str:
    with LOCK:
        STATE["seq"] += 1
        return f"{prefix}-{STATE['seq']}"


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _read_body(self):
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    def _json(self):
        raw = self._read_body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def _form(self):
        raw = self._read_body().decode("utf-8")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _path(self):
        return urlparse(self.path).path

    def _bearer(self, expected):
        if self.headers.get("Authorization") != f"Bearer {expected}":
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def do_POST(self):
        p = self._path()
        if p == "/oauth/token":
            data = self._form() if "form" in self.headers.get("Content-Type", "") else self._json()
            if not data.get("client_secret"):
                return self._send(401, {"error": "invalid_client"})
            return self._send(200, {"access_token": "mock-orders-access-token-abc123", "token_type": "Bearer", "expires_in": 3600})
        if p == "/partner/idp/token":
            return self._send(200, {"access_token": "mock-partner-idp-token-step1", "expires_in": 300})
        if p == "/partner/exchange":
            if not self._bearer("mock-partner-idp-token-step1"):
                return
            return self._send(200, {"access_token": "mock-partner-app-token-step2-xyz", "expires_in": 1800})
        if p == "/api/orders":
            if not self._bearer("mock-orders-access-token-abc123"):
                return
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
            with LOCK:
                STATE["reservations"][rid] = {"reservationId": rid, "orderId": body.get("orderId"), "status": "RESERVED"}
            oid = body.get("orderId")
            def confirm():
                time.sleep(0.5)
                with LOCK:
                    o = STATE["orders"].get(oid)
                    if o:
                        o["status"] = "CONFIRMED"
            threading.Thread(target=confirm, daemon=True).start()
            return self._send(201, {"reservationId": rid, "orderId": body.get("orderId"), "sku": body.get("sku"), "qty": body.get("qty"), "status": "RESERVED"})
        if p == "/api/billing/invoices":
            if not self._bearer("mock-partner-app-token-step2-xyz"):
                return
            body = self._json()
            inv_id = next_id("INV")
            # INTENTIONAL BUG: status is "NEW" (not in contract enum) and amount is a string.
            inv = {"invoiceId": inv_id, "orderId": body.get("orderId"), "customerId": body.get("customerId"), "amount": str(body.get("amount")), "currency": body.get("currency"), "status": "NEW"}
            with LOCK:
                STATE["invoices"][inv_id] = inv
            return self._send(201, inv)
        if p.endswith("/cancel"):
            return self._send(200, {"id": p.split("/")[3], "status": "CANCELLED"})
        return self._send(404, {"error": "not_found"})

    def do_GET(self):
        p = self._path()
        if p.startswith("/api/orders/"):
            if not self._bearer("mock-orders-access-token-abc123"):
                return
            oid = p.split("/")[3]
            with LOCK:
                o = STATE["orders"].get(oid)
            if not o:
                return self._send(404, {"error": "not_found"})
            return self._send(200, dict(o))
        if p.startswith("/api/billing/invoices/"):
            if not self._bearer("mock-partner-app-token-step2-xyz"):
                return
            inv_id = p.split("/")[-1]
            with LOCK:
                inv = STATE["invoices"].get(inv_id)
            if not inv:
                return self._send(404, {"error": "not_found"})
            return self._send(200, dict(inv))
        return self._send(404, {"error": "not_found"})


def start_server(port=8090):
    srv = HTTPServer(("127.0.0.1", port), MockHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def hr(title):
    print(f"\n{'=' * 72}")
    print(title)
    print("=" * 72)


def show(label, data):
    print(f"\n-- {label} --")
    if isinstance(data, str):
        print(data)
    else:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def main() -> int:
    os.chdir(ROOT)
    srv = start_server(8090)
    time.sleep(0.1)

    hr("MODULE 4 DEMO: AI Test Copilot (grounded, review-gated)")
    print("Scenario: billing service returns a contract-breaking response (status='NEW', amount as string).")
    print("The flow runner (Module 2) + contract validation (Module 3) catches it; the copilot (Module 4) triages it.")

    # --- Run a flow that will FAIL contract validation ---
    broker = AuthBroker.from_config("config/auth.yaml")
    settings = load_settings("config/settings.yaml")
    settings["environments"]["local"]["services"] = {
        "orders": "http://127.0.0.1:8090",
        "inventory": "http://127.0.0.1:8090",
        "billing": "http://127.0.0.1:8090",
    }
    registry = ContractRegistry("contracts")
    runner = FlowRunner(
        broker=broker,
        settings=settings,
        redactor=Redactor.secrets_only(),
        report_dir="reports/flows",
        capture_http=True,
        contract_registry=registry,
        auto_validate_contracts=True,
    )
    result = runner.run_file("flows/create_order_e2e.yaml", env="local")
    show("Flow result (expected FAILURE due to contract drift)", {
        "status": result.status,
        "failed_steps": [s.name for s in result.steps if s.status in ("failed", "error")],
        "report": result.report_path,
    })

    # --- 1) Deterministic triage ---
    hr("1) Failure triage (deterministic, grounded)")
    copilot = AICopilot()  # no LLM provider -> deterministic only
    triage = copilot.triage_report(result.report_path, enrich_with_llm=False)
    show("Triage (structured)", triage)
    md = copilot.triage_report_markdown(result.report_path)
    md_path = Path("reports/ai/triage.md")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(md, encoding="utf-8")
    print(f"\nSaved triage markdown: {md_path}")

    # --- 2) Coverage suggestions ---
    hr("2) Coverage gap suggestions (spec + existing flows)")
    coverage = copilot.coverage_from_spec(
        "contracts/orders/openapi.yaml",
        service_name="orders",
        flow_paths=["flows/create_order_e2e.yaml"],
    )
    show("Coverage summary", {k: coverage[k] for k in ("service", "total_operations", "covered_operations", "coverage_percent", "uncovered_operations")})
    show("Top suggestions", coverage["suggestions"][:8])

    # --- 3) Draft test ideas from contract diff ---
    hr("3) Draft test ideas from contract diff (review-gated)")
    draft = copilot.draft_tests_from_diff(
        "contracts/orders/openapi.yaml",
        "contracts/orders/openapi_v2_breaking.yaml",
        out_path="reports/ai/diff_test_ideas.json",
    )
    show("Diff-driven draft (summary)", {
        "status": draft["status"],
        "review_required": draft["review_required"],
        "diff_summary": draft["diff_summary"],
        "suggested_tests_count": len(draft["suggested_tests"]),
        "sample": draft["suggested_tests"][:4],
    })

    # --- 4) Grounded Q&A over local artifacts ---
    hr("4) Grounded Q&A over local artifacts (retrieval + redaction)")
    ans = copilot.ask("what breaking changes were found in orders API v2 and what tests should we add?", top_k=4, use_llm=False)
    show("Answer (deterministic, grounded)", ans.to_dict())

    # --- 5) Mock LLM enrichment path (pluggable) ---
    hr("5) Optional LLM enrichment path (mock provider, pluggable)")
    copilot_llm = AICopilot(provider=MockProvider())
    enriched = copilot_llm.triage_report(result.report_path, enrich_with_llm=True)
    show("Enriched triage mode", {"mode": enriched["mode"], "llm_summary": enriched.get("llm_summary")})

    hr("DONE")
    print("Module 4 is working (deterministic + redaction-gated + pluggable LLM interface).")
    print("Reports saved under reports/ai/")
    srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
