import json
from pathlib import Path

import yaml

from ath.contracts.openapi import load_spec, list_operations, find_operation
from ath.contracts.validator import validate_response
from ath.contracts.diff import diff_openapi
from ath.contracts.registry import ContractRegistry
from ath.contracts.generator import generate_flow_from_openapi
from ath.auth.broker import AuthBroker
from ath.flows.runner import FlowRunner
from ath.http.redactor import Redactor


def test_registry_lists_and_loads(tmp_path: Path):
    svc = tmp_path / "orders"
    svc.mkdir()
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Orders", "version": "1.0.0"},
        "paths": {},
    }
    (svc / "openapi.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
    reg = ContractRegistry(str(tmp_path))
    assert reg.list_services() == ["orders"]
    loaded = reg.load("orders")
    assert loaded["info"]["title"] == "Orders"


def test_validate_response_pass_and_fail():
    spec = load_spec("contracts/orders/openapi.yaml")

    good = {
        "id": "ORD-1",
        "customerId": "CUST-1",
        "items": [{"sku": "S1", "qty": 1}],
        "status": "PENDING",
    }
    ok = validate_response(spec, status_code=201, body=good, method="POST", path="/api/orders")
    assert ok.ok
    assert ok.schema_found
    assert ok.issues == []

    bad = {
        "id": "ORD-1",
        "items": [{"sku": "S1", "qty": "TWO"}],
        "status": "NOPE",
    }
    bad_res = validate_response(spec, status_code=201, body=bad, method="POST", path="/api/orders")
    assert not bad_res.ok
    msgs = " ".join(i.message for i in bad_res.issues)
    assert "customerId" in msgs
    assert "qty" in msgs or "integer" in msgs
    assert "NOPE" in msgs or "not one of" in msgs


def test_validate_response_path_template_match():
    spec = load_spec("contracts/orders/openapi.yaml")
    body = {"id": "ORD-1", "customerId": "C1", "items": [], "status": "CONFIRMED"}
    # concrete path should match template /api/orders/{orderId}
    res = validate_response(spec, status_code=200, body=body, method="GET", path="/api/orders/ORD-1")
    assert res.ok


def test_diff_detects_breaking_changes():
    v1 = load_spec("contracts/orders/openapi.yaml")
    v2 = load_spec("contracts/orders/openapi_v2_breaking.yaml")
    report = diff_openapi(v1, v2)
    assert report.has_breaking
    breaking_messages = " | ".join(c.message for c in report.breaking)
    locations = " | ".join(c.location for c in report.breaking)
    # removed endpoint
    assert "cancel" in locations.lower() or "removed" in breaking_messages.lower()
    # removed field / required change / enum
    assert "customerId" in locations
    assert "CANCELLED" in breaking_messages
    # non-breaking additions
    non_breaking_locations = " | ".join(c.location for c in report.non_breaking)
    assert "updatedAt" in non_breaking_locations


def test_generate_flow_from_openapi():
    spec = load_spec("contracts/orders/openapi.yaml")
    flow = generate_flow_from_openapi(spec, service_name="orders", auth_profile="orders_api")
    assert flow["name"] == "orders_contract_smoke"
    names = [s["name"] for s in flow["steps"]]
    assert "createOrder" in names
    assert "getOrder" in names
    # request body example was generated
    create = next(s for s in flow["steps"] if s["name"] == "createOrder")
    assert create["request"]["method"] == "POST"
    assert "json" in create["request"]
    assert "customerId" in create["request"]["json"]


def test_flow_runner_contract_integration(tmp_path: Path, monkeypatch):
    # Minimal mock server
    import threading, time
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, payload):
            b = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        def do_GET(self):
            if self.path.startswith("/api/orders/"):
                return self._send(200, {"id": "ORD-1", "customerId": "C1", "items": [{"sku":"S1","qty":1}], "status": "CONFIRMED"})

    srv = HTTPServer(("127.0.0.1", 8096), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setenv("TOK", "t")
        cfg = tmp_path / "auth.yaml"
        cfg.write_text(yaml.safe_dump({"profiles": {"p": {"type": "bearer_static", "token": "${TOK}"}}}), encoding="utf-8")
        broker = AuthBroker.from_config(str(cfg))
        registry = ContractRegistry("contracts")
        settings = {"environments": {"local": {"services": {"orders": "http://127.0.0.1:8096"}}}}
        runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(),
                            report_dir=str(tmp_path / "r"), contract_registry=registry, auto_validate_contracts=True)
        flow = {
            "name": "contract_flow",
            "steps": [
                {
                    "name": "get_order",
                    "request": {"service": "orders", "method": "GET", "path": "/api/orders/ORD-1", "auth_profile": "p"},
                    "assert": {"status": 200},
                }
            ],
        }
        result = runner.run_flow(flow, env="local")
        assert result.passed
        contract_checks = [a for a in result.steps[0].assertions if "contract" in a["name"]]
        assert len(contract_checks) >= 1
        assert all(a["passed"] for a in contract_checks)
        assert any("schema validated" in a["message"] for a in contract_checks)
    finally:
        srv.shutdown()
