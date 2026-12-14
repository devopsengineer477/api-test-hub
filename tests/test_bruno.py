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

def test_script_lite_pre_post_response_and_tests(tmp_path):
    srv = _start_server()
    port = srv.server_port
    try:
        root = tmp_path / "col"
        (root / "environments").mkdir(parents=True)
        _write(root / "bruno.json", json.dumps({"name": "Script Lite", "type": "collection"}))
        _write(root / "environments" / "local.bru", f"vars {{\n  baseUrl: http://127.0.0.1:{port}\n  apiToken: secret-token\n}}\n")

        # Request 1: post-response script extracts vars, tests block has expect()
        _write(root / "01-login.bru", r"""meta {
  name: Login
  type: http
  seq: 1
}

post {
  url: {{baseUrl}}/items
  body: json
  auth: none
}

body:json {
  {"name":"demo"}
}

script:post-response {
  const body = res.getBody();
  bru.setVar("createdName", body.received.name);
  bru.setEnvVar("access_token", res.body.received.name);
}

tests {
  test("status is 200", function() {
    expect(res.getStatus()).to.equal(200);
  });
  test("body has received", function() {
    expect(res.getBody().received.name).to.equal("demo");
  });
}
""")

        # Request 2: pre-request script sets header using var + template literal/concat, uses extracted var
        _write(root / "02-check.bru", r"""meta {
  name: Check PreRequest
  type: http
  seq: 2
}

get {
  url: {{baseUrl}}/items
  body: none
  auth: none
}

script:pre-request {
  const t = bru.getVar("apiToken");
  req.setHeader("X-Token", t);
  req.setHeader("X-Created", bru.getVar("createdName"));
}

assert {
  res.status: eq 200
  res.body.token: eq secret-token
}
""")

        runner = BrunoRunner()
        report = runner.run_collection(root, environment="local")
        assert report["ok"] is True
        assert report["counts"]["total"] == 2
        assert report["counts"]["passed"] == 2

        r1 = report["results"][0]
        assert r1["status"] == "passed"
        # script-lite extracted vars
        assert r1["extracted_vars"]["createdName"] == "demo"
        # secret-like var should be redacted
        assert r1["extracted_vars"]["access_token"] == "***REDACTED***"
        # script-lite tests evaluated
        assert any(a.get("source") == "script-lite" and a.get("passed") for a in (r1.get("assertions") or []))
        assert all(a.get("passed") for a in (r1.get("assertions") or []))
        assert any("Post-response script-lite applied" in n for n in (r1.get("notes") or []))
        assert any("Tests script-lite applied" in n for n in (r1.get("notes") or []))

        r2 = report["results"][1]
        assert r2["status"] == "passed"
        # pre-request script-lite applied
        assert any("Pre-request script-lite applied" in n for n in (r2.get("notes") or []))
        # header set by pre-request script reached the server and was echoed back
        # (assertion on res.body.token == secret-token confirms it; token is redacted in report view but assertion passed)
        assert all(a.get("passed") for a in (r2.get("assertions") or []))
    finally:
        srv.shutdown()
        srv.server_close()

def test_bruno_report_export_and_dynamic_vars(tmp_path):
    from ath.bruno.report import to_junit_xml, to_markdown, to_html

    srv = _start_server()
    port = srv.server_port
    try:
        root = tmp_path / "col"
        (root / "environments").mkdir(parents=True)
        _write(root / "bruno.json", json.dumps({"name": "Dyn Demo", "type": "collection"}))
        _write(root / "environments" / "local.bru", f"vars {{\n  baseUrl: http://127.0.0.1:{port}\n}}\n")
        _write(root / "01.bru",
               "meta {\n  name: Dyn\n  type: http\n  seq: 1\n}\n\n"
               "get {\n  url: {{baseUrl}}/items?rid={{$guid}}&ts={{$timestamp}}\n  body: none\n  auth: none\n}\n\n"
               "assert {\n  res.status: eq 200\n}\n")
        runner = BrunoRunner()
        report = runner.run_collection(root, environment="local")
        assert report["counts"]["passed"] == 1
        # dynamic vars resolved (no {{$guid}} left)
        url = report["results"][0]["url"]
        assert "{{$guid}}" not in url
        assert "{{$timestamp}}" not in url
        assert "rid=" in url

        junit = to_junit_xml(report)
        assert '<?xml version="1.0"' in junit
        assert '<testsuite' in junit
        assert 'name="Dyn"' in junit
        md = to_markdown(report)
        assert "# Bruno Run Report" in md
        assert "Dyn" in md
        html = to_html(report)
        assert "<!doctype html>" in html.lower()
        assert "Dyn Demo" in html
    finally:
        srv.shutdown()
        srv.server_close()

def test_folder_filter_and_graphql_body(tmp_path):
    # mock server that echoes body for POST /graphql
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _json(self, code, obj):
            b=json.dumps(obj).encode()
            self.send_response(code)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        def do_POST(self):
            n = int(self.headers.get('Content-Length', 0))
            raw = self.rfile.read(n) if n else b''
            try:
                payload = json.loads(raw.decode() or '{}')
            except Exception:
                payload = {"raw": raw.decode(errors='ignore')}
            if self.path == '/graphql':
                return self._json(200, {"data": {"ok": True, "received": payload}})
            return self._json(404, {"error": "not found"})
        def do_GET(self):
            return self._json(200, {"ok": True, "path": self.path})

    srv = HTTPServer(('127.0.0.1', 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_port
    try:
        root = tmp_path / "col"
        (root / "environments").mkdir(parents=True)
        (root / "orders").mkdir(parents=True)
        (root / "users").mkdir(parents=True)
        _write(root / "bruno.json", json.dumps({"name": "Folder+GQL", "type": "collection"}))
        _write(root / "environments" / "local.bru", f"vars {{\n  baseUrl: http://127.0.0.1:{port}\n}}\n")
        _write(root / "orders" / "create.bru",
               "meta {\n  name: Create Order\n  type: http\n  seq: 1\n}\n\n"
               "get {\n  url: {{baseUrl}}/orders\n  body: none\n  auth: none\n}\n\n"
               "assert {\n  res.status: eq 200\n}\n")
        _write(root / "users" / "list.bru",
               "meta {\n  name: List Users\n  type: http\n  seq: 2\n}\n\n"
               "get {\n  url: {{baseUrl}}/users\n  body: none\n  auth: none\n}\n\n"
               "assert {\n  res.status: eq 200\n}\n")
        _write(root / "orders" / "query.bru",
               "meta {\n  name: GQL Query\n  type: http\n  seq: 3\n}\n\n"
               "post {\n  url: {{baseUrl}}/graphql\n  body: graphql\n  auth: none\n}\n\n"
               "body:graphql {\n  query GetOrder($id: ID!) { order(id: $id) { id } }\n}\n\n"
               "body:graphql:vars {\n  {\n    \"id\": \"123\"\n  }\n}\n\n"
               "assert {\n  res.status: eq 200\n  res.body.data.ok: eq true\n}\n")

        runner = BrunoRunner()
        # folder filter: only orders/*
        report = runner.run_collection(root, environment="local", folder="orders")
        names = [r["name"] for r in report["results"]]
        assert names == ["Create Order", "GQL Query"]
        assert report["counts"]["passed"] == 2

        # GraphQL payload shape
        gql_result = [r for r in report["results"] if r["name"] == "GQL Query"][0]
        sent_body = gql_result["request"]["body"]
        # redactor may keep dict structure
        assert isinstance(sent_body, dict)
        assert "query" in sent_body
        assert "variables" in sent_body
        assert sent_body["variables"]["id"] == "123"
    finally:
        srv.shutdown()
        srv.server_close()


def test_dry_run_preview_does_not_send_http(tmp_path):
    # Use a port that is (very likely) not listening; dry-run must NOT attempt HTTP.
    root = tmp_path / "col"
    (root / "environments").mkdir(parents=True)
    (root / "orders").mkdir(parents=True)
    _write(root / "bruno.json", json.dumps({"name": "DryRun Demo", "type": "collection"}))
    _write(root / "environments" / "local.bru", "vars {\n  baseUrl: http://127.0.0.1:1\n  token: secret-token\n}\n")
    # request with vars, auth, script-lite, body
    _write(root / "orders" / "create.bru",
           "meta {\n  name: Create Order\n  type: http\n  seq: 1\n}\n\n"
           "post {\n  url: {{baseUrl}}/orders?rid={{$guid}}\n  body: json\n  auth: bearer\n}\n\n"
           "auth:bearer {\n  token: {{token}}\n}\n\n"
           "headers {\n  X-Trace: {{$timestamp}}\n}\n\n"
           "body:json {\n  {\n    \"name\": \"hello\"\n  }\n}\n\n"
           "script:pre-request {\n  bru.setVar('name', 'hello')\n}\n\n"
           "assert {\n  res.status: eq 200\n}\n")

    runner = BrunoRunner()
    report = runner.run_collection(root, environment="local", dry_run=True)
    assert report["ok"] is True
    assert report["dry_run"] is True
    assert report["counts"]["total"] == 1
    assert report["counts"]["dry_run"] == 1
    assert report["counts"]["passed"] == 0
    assert report["counts"]["failed"] == 0
    assert report["counts"]["error"] == 0

    r = report["results"][0]
    assert r["status"] == "dry_run"
    assert r["http_status"] is None
    # resolved URL (dynamic var replaced, baseUrl resolved)
    assert r["request"]["url"].startswith("http://127.0.0.1:1/orders?rid=")
    assert "{{$guid}}" not in r["request"]["url"]
    # auth applied (redacted)
    assert "Authorization" in (r["request"].get("headers") or {})
    # pre-request script-lite note present
    assert any("Pre-request script-lite applied" in n for n in (r.get("notes") or []))
    # dry-run note present
    assert any("Dry run" in n for n in (r.get("notes") or []))
    # post-response not evaluated
    assert any("not evaluated in dry-run" in n for n in (r.get("notes") or []))
    # body resolved
    assert isinstance(r["request"]["body"], dict)
    assert r["request"]["body"]["name"] == "hello"
    # sensitive token not leaked in redacted request headers
    assert "secret-token" not in json.dumps(r["request"])

def test_load_yaml_opencollection_zip(tmp_path):
    import zipfile, textwrap

    col = tmp_path / "my-api"
    (col / "environments").mkdir(parents=True)
    (col / "users").mkdir(parents=True)

    _write(col / "opencollection.yml", textwrap.dedent("""\
    opencollection: "1.0.0"
    info:
      name: My YAML API
    """))
    _write(col / "environments" / "local.yml", textwrap.dedent("""\
    name: local
    variables:
      - name: baseUrl
        value: http://127.0.0.1:9999
      - name: token
        value: secret123
        secret: true
    """))
    _write(col / "users" / "folder.yml", textwrap.dedent("""\
    info:
      name: Users
      type: folder
    request:
      headers:
        - name: X-Folder
          value: folder-default
    """))
    _write(col / "users" / "get-users.yml", textwrap.dedent("""\
    info:
      name: Get Users
      type: http
      seq: 1
    http:
      method: GET
      url: "{{baseUrl}}/users"
      headers:
        - name: Accept
          value: application/json
      params:
        - name: limit
          value: "10"
          type: query
      auth:
        type: bearer
        token: "{{token}}"
    runtime:
      assertions:
        - expression: res.status
          operator: eq
          value: "200"
    """))
    _write(col / "users" / "create-user.yml", textwrap.dedent("""\
    info:
      name: Create User
      type: http
      seq: 2
    http:
      method: POST
      url: "{{baseUrl}}/users"
      body:
        type: json
        data: |-
          {
            "name": "John Doe"
          }
      auth: inherit
    runtime:
      scripts:
        - type: after-response
          code: |-
            bru.setVar("userId", res.body.id);
    """))

    zip_path = tmp_path / "my-api.zip"
    with zipfile.ZipFile(zip_path, 'w') as z:
        for p in col.rglob('*'):
            if p.is_file():
                z.write(p, p.relative_to(tmp_path))

    # load zip
    collection = load_collection(zip_path)
    assert collection["name"] == "My YAML API"
    assert collection.get("source_zip") == str(zip_path)
    assert len(collection["environments"]) == 1
    assert collection["environments"][0]["name"] == "local"
    assert collection["environments"][0]["variables"]["baseUrl"] == "http://127.0.0.1:9999"
    assert "token" in collection["environments"][0]["secrets"]

    names = [r["name"] for r in collection["requests"]]
    assert names == ["Get Users", "Create User"]

    r1 = collection["requests"][0]
    assert r1["method"] == "GET"
    assert r1["url"] == "{{baseUrl}}/users"
    assert r1["headers"]["Accept"] == "application/json"
    assert r1["headers"]["X-Folder"] == "folder-default"  # inherited from folder.yml
    assert r1["params"]["limit"] == "10"
    assert r1["auth"]["type"] == "bearer"
    assert len(r1["assertions"]) == 1
    assert r1["assertions"][0]["expression"] == "res.status"
    assert r1["assertions"][0]["operator"] == "eq 200"

    r2 = collection["requests"][1]
    assert r2["method"] == "POST"
    assert r2["body_type"] == "json"
    assert '"John Doe"' in r2["body"]
    assert "post_response" in (r2.get("scripts") or {})

    # dry-run resolves without sending HTTP
    runner = BrunoRunner()
    report = runner.run_collection(zip_path, environment="local", dry_run=True)
    assert report["ok"] is True
    assert report["dry_run"] is True
    assert report["counts"]["dry_run"] == 2
    # URL/headers resolved
    res0 = report["results"][0]
    assert res0["status"] == "dry_run"
    assert res0["request"]["url"].startswith("http://127.0.0.1:9999/users")
    assert res0["request"]["headers"].get("X-Folder") == "folder-default"
    assert res0["request"]["headers"].get("Authorization") == "***REDACTED***"
    assert "secret123" not in json.dumps(report)
