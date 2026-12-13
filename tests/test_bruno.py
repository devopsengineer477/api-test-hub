import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from ath.bruno.parser import load_collection
from ath.bruno.runner import BrunoRunner


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _make_collection(tmp_path):
    root = tmp_path / "collection"
    (root / "environments").mkdir(parents=True)
    _write(root / "bruno.json", json.dumps({"name": "Demo", "type": "collection"}))
    _write(root / "environments" / "local.bru", "vars {\n  baseUrl: http://127.0.0.1:{port}\n  token: secret-token\n}\n")
    _write(root / "get.bru", """meta {\n  name: Get Item\n  type: http\n  seq: 1\n}\nget {\n  url: {{baseUrl}}/items\n  body: none\n  auth: none\n}\nheaders {\n  X-Token: {{token}}\n}\nassert {\n  res.status: eq 200\n  res.body.ok: eq true\n}\n""")
    _write(root / "create.bru", """meta {\n  name: Create Item\n  type: http\n  seq: 2\n}\npost {\n  url: {{baseUrl}}/items\n  body: json\n  auth: bearer\n}\nauth:bearer {\n  token: {{token}}\n}\nbody:json {\n  {\n    \"name\": \"hello\"\n  }\n}\nassert {\n  res.status: eq 200\n}\n\ntests {\n  test(\"ok\", function() { expect(res.status).to.equal(200); });\n}\n""")
    return root


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "path": self.path, "token": self.headers.get("X-Token")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n)
        payload = json.loads(raw) if raw else None
        body = json.dumps({"ok": True, "received": payload, "auth": self.headers.get("Authorization")}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _start_server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_load_collection_parses_requests_and_envs(tmp_path):
    root = _make_collection(tmp_path)
    coll = load_collection(root)
    assert coll["name"] == "Demo"
    assert len(coll["environments"]) == 1
    assert coll["environments"][0]["name"] == "local"
    assert [r["name"] for r in coll["requests"]] == ["Get Item", "Create Item"]
    assert coll["requests"][0]["has_assertions"] is True
    assert coll["requests"][1]["has_tests"] is True
    assert coll["requests"][1]["auth"]["type"] == "bearer"


def test_run_collection_executes_requests_and_redacts_secret_values(tmp_path):
    srv = _start_server()
    port = srv.server_port
    try:
        root = _make_collection(tmp_path)
        # patch port into env file
        env_path = root / "environments" / "local.bru"
        env_path.write_text(env_path.read_text(encoding="utf-8").replace("{port}", str(port)), encoding="utf-8")

        runner = BrunoRunner()
        report = runner.run_collection(root, environment="local")
        assert report["ok"] is True
        assert report["counts"]["total"] == 2
        assert report["counts"]["passed"] == 2
        assert report["counts"]["failed"] == 0

        get_res = report["results"][0]
        assert get_res["status"] == "passed"
        assert get_res["http_status"] == 200
        assert any(a["passed"] for a in get_res["assertions"])

        post_res = report["results"][1]
        assert post_res["status"] == "passed"
        # raw secret token must not appear in the report
        blob = json.dumps(report)
        assert "secret-token" not in blob
    finally:
        srv.shutdown()
        srv.server_close()

def test_collection_folder_inheritance_and_post_response_vars(tmp_path):
    srv = _start_server()
    port = srv.server_port
    try:
        root = tmp_path / "col"
        (root / "environments").mkdir(parents=True)
        _write(root / "bruno.json", json.dumps({"name": "Inherit Demo", "type": "collection"}))
        _write(root / "collection.bru", "headers {\n  X-Collection: yes\n}\n")
        (root / "orders").mkdir(parents=True)
        _write(root / "orders" / "folder.bru", "headers {\n  X-Folder: orders\n}\n")
        _write(root / "environments" / "local.bru", f"vars {{\n  baseUrl: http://127.0.0.1:{port}\n}}\n")

        _write(root / "orders" / "01-create.bru",
               "meta {\n  name: Create\n  type: http\n  seq: 1\n}\n\n"
               "post {\n  url: {{baseUrl}}/items\n  body: json\n  auth: none\n}\n\n"
               "body:json {\n  {\"name\": \"hello\"}\n}\n\n"
               "vars:post-response {\n  createdName: res.body.received.name\n}\n\n"
               "assert {\n  res.status: eq 200\n}\n")
        _write(root / "orders" / "02-get.bru",
               "meta {\n  name: Get\n  type: http\n  seq: 2\n}\n\n"
               "get {\n  url: {{baseUrl}}/items?name={{createdName}}\n  body: none\n  auth: none\n}\n\n"
               "assert {\n  res.status: eq 200\n}\n")

        runner = BrunoRunner()
        report = runner.run_collection(root, environment="local")
        assert report["ok"] is True
        assert report["counts"]["passed"] == 2
        # post-response var extraction
        assert report["results"][0]["extracted_vars"]["createdName"] == "hello"
        # second request used extracted var
        assert "name=hello" in report["results"][1]["url"]
        # inherited headers applied (folder + collection)
        req_headers = report["results"][0]["request"]["headers"]
        assert req_headers.get("X-Collection") == "yes"
        assert req_headers.get("X-Folder") == "orders"
    finally:
        srv.shutdown()
        srv.server_close()
