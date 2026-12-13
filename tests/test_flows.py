import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import yaml

from ath.auth.broker import AuthBroker
from ath.flows.runner import FlowRunner
from ath.flows.loader import load_flow, load_settings
from ath.flows.assertions import evaluate_assertions
from ath.http.redactor import Redactor


def write_yaml(path: Path, data: dict) -> str:
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return str(path)


def make_broker(tmp_path: Path, monkeypatch) -> AuthBroker:
    monkeypatch.setenv("TOKEN", "tok123")
    cfg = {"profiles": {"p": {"type": "bearer_static", "token": "${TOKEN}"}}}
    p = tmp_path / "auth.yaml"
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return AuthBroker.from_config(str(p))


class Handler(BaseHTTPRequestHandler):
    store = {"orders": {}, "seq": 0}

    def log_message(self, *a):
        return

    def _read(self):
        l = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(l) if l else b""

    def _json(self):
        r = self._read()
        return json.loads(r) if r else {}

    def _send(self, code, payload):
        b = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        if self.path == "/orders":
            Handler.store["seq"] += 1
            oid = f"ORD-{Handler.store['seq']}"
            body = self._json()
            Handler.store["orders"][oid] = {"id": oid, "status": "PENDING", "name": body.get("name")}
            return self._send(201, Handler.store["orders"][oid])
        if self.path.endswith("/cancel"):
            oid = self.path.split("/")[2]
            if oid in Handler.store["orders"]:
                Handler.store["orders"][oid]["status"] = "CANCELLED"
            return self._send(200, {"id": oid, "status": "CANCELLED"})
        if self.path == "/flaky":
            # fail once, then succeed
            Handler.store["seq"] += 1
            if Handler.store["seq"] % 2 == 1:
                return self._send(503, {"error": "temporary"})
            return self._send(200, {"ok": True})
        return self._send(404, {})

    def do_GET(self):
        if self.path.startswith("/orders/"):
            oid = self.path.split("/")[2]
            o = Handler.store["orders"].get(oid)
            if not o:
                return self._send(404, {"error": "not_found"})
            # simulate async confirm after 2 reads
            Handler.store.setdefault("reads", {})
            Handler.store["reads"][oid] = Handler.store["reads"].get(oid, 0) + 1
            if Handler.store["reads"][oid] >= 2:
                o["status"] = "CONFIRMED"
            return self._send(200, o)
        return self._send(404, {})


def start_server():
    Handler.store = {"orders": {}, "seq": 0}
    srv = HTTPServer(("127.0.0.1", 8095), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_assertions_basic():
    body = {"id": "ORD-1", "status": "PENDING", "items": [1, 2], "count": 3}
    spec = {
        "status": 200,
        "body": [
            {"path": "$.id", "exists": True},
            {"path": "$.status", "equals": "PENDING"},
            {"path": "$.items", "not_empty": True},
            {"path": "$.count", "gte": 2},
            {"path": "$.missing", "exists": False},
        ],
    }
    results = evaluate_assertions(spec, status_code=200, headers={"Content-Type": "application/json"}, body=body, variables={})
    assert all(r.passed for r in results)


def test_flow_extracts_variables_and_asserts(tmp_path: Path, monkeypatch):
    srv = start_server()
    try:
        broker = make_broker(tmp_path, monkeypatch)
        settings = {"environments": {"local": {"services": {"orders": "http://127.0.0.1:8095"}}}}
        runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(), report_dir=str(tmp_path / "reports"))
        flow = {
            "name": "t",
            "variables": {"name": "alice"},
            "steps": [
                {
                    "name": "create",
                    "request": {"service": "orders", "method": "POST", "path": "/orders", "auth_profile": "p", "json": {"name": "{{name}}"}},
                    "extract": {"order_id": "$.id"},
                    "assert": {"status": 201, "body": [{"path": "$.status", "equals": "PENDING"}]},
                },
                {
                    "name": "get",
                    "request": {"service": "orders", "method": "GET", "path": "/orders/{{order_id}}", "auth_profile": "p"},
                    "assert": {"status": 200, "body": [{"path": "$.id", "equals": "{{order_id}}"}]},
                },
            ],
        }
        result = runner.run_flow(flow, env="local")
        assert result.passed
        assert result.steps[0].extracted["order_id"].startswith("ORD-")
        assert result.variables_final["order_id"] == result.steps[0].extracted["order_id"]
    finally:
        srv.shutdown()


def test_flow_poll_until_condition(tmp_path: Path, monkeypatch):
    srv = start_server()
    try:
        broker = make_broker(tmp_path, monkeypatch)
        settings = {"environments": {"local": {"services": {"orders": "http://127.0.0.1:8095"}}}}
        runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(), report_dir=str(tmp_path / "reports"))
        flow = {
            "name": "poll_test",
            "steps": [
                {
                    "name": "create",
                    "request": {"service": "orders", "method": "POST", "path": "/orders", "auth_profile": "p", "json": {"name": "x"}},
                    "extract": {"order_id": "$.id"},
                    "assert": {"status": 201},
                },
                {
                    "name": "wait_confirmed",
                    "request": {"service": "orders", "method": "GET", "path": "/orders/{{order_id}}", "auth_profile": "p"},
                    "poll": {
                        "interval_seconds": 0.05,
                        "timeout_seconds": 5,
                        "until": {"status": 200, "body": [{"path": "$.status", "equals": "CONFIRMED"}]},
                    },
                    "extract": {"final_status": "$.status"},
                },
            ],
        }
        result = runner.run_flow(flow, env="local")
        assert result.passed
        poll_step = result.steps[1]
        assert poll_step.poll_iterations >= 2
        assert poll_step.extracted["final_status"] == "CONFIRMED"
    finally:
        srv.shutdown()


def test_cleanup_runs_on_failure(tmp_path: Path, monkeypatch):
    srv = start_server()
    try:
        broker = make_broker(tmp_path, monkeypatch)
        settings = {"environments": {"local": {"services": {"orders": "http://127.0.0.1:8095"}}}}
        runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(), report_dir=str(tmp_path / "reports"))
        flow = {
            "name": "cleanup_test",
            "steps": [
                {
                    "name": "create",
                    "request": {"service": "orders", "method": "POST", "path": "/orders", "auth_profile": "p", "json": {"name": "x"}},
                    "extract": {"order_id": "$.id"},
                    "assert": {"status": 201},
                },
                {
                    "name": "will_fail",
                    "request": {"service": "orders", "method": "GET", "path": "/orders/{{order_id}}", "auth_profile": "p"},
                    "assert": {"status": 200, "body": [{"path": "$.status", "equals": "SHOULD_NOT_MATCH"}]},
                },
            ],
            "cleanup": [
                {
                    "name": "cancel",
                    "when": "on_failure",
                    "allow_failure": True,
                    "request": {"service": "orders", "method": "POST", "path": "/orders/{{order_id}}/cancel", "auth_profile": "p"},
                    "assert": {"status": 200},
                }
            ],
        }
        result = runner.run_flow(flow, env="local")
        assert not result.passed
        assert result.steps[-1].name == "cancel"
        assert result.steps[-1].status == "passed"
        # confirm order was actually cancelled on server
        assert Handler.store["orders"][result.variables_final["order_id"]]["status"] == "CANCELLED"
    finally:
        srv.shutdown()


def test_retry_on_503(tmp_path: Path, monkeypatch):
    srv = start_server()
    try:
        broker = make_broker(tmp_path, monkeypatch)
        settings = {"environments": {"local": {"services": {"svc": "http://127.0.0.1:8095"}}}}
        runner = FlowRunner(broker=broker, settings=settings, redactor=Redactor.secrets_only(), report_dir=str(tmp_path / "reports"))
        flow = {
            "name": "retry_test",
            "steps": [
                {
                    "name": "flaky_call",
                    "request": {"service": "svc", "method": "POST", "path": "/flaky", "auth_profile": "p"},
                    "retry": {"max_attempts": 3, "backoff_seconds": 0.01, "retry_on_status": [503]},
                    "assert": {"status": 200, "body": [{"path": "$.ok", "equals": True}]},
                }
            ],
        }
        result = runner.run_flow(flow, env="local")
        assert result.passed
        assert result.steps[0].attempt == 2  # failed once, succeeded second time
    finally:
        srv.shutdown()
