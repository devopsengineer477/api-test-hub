"""Regression tests for OpenCollection YAML (.yml) Bruno collections.

Covers folder/collection defaults inheritance (dir + zip), YAML chaining run,
and the save-as-copy round trip used by the UI.
"""
import json
import textwrap
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

from ath.bruno.parser import load_collection
from ath.bruno.runner import BrunoRunner
from ath.bruno.writer import write_collection_yaml


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text), encoding="utf-8")


def _zip_dir(src, zip_path):
    with zipfile.ZipFile(zip_path, "w") as z:
        for p in src.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(src.parent))
    return zip_path


def _nested_collection(root):
    _write(root / "opencollection.yml", """\
        opencollection: "1.0.0"
        info:
          name: Nested API
        request:
          headers:
            - name: X-Coll
              value: coll
        """)
    _write(root / "environments" / "local.yml", """\
        name: local
        variables:
          - name: baseUrl
            value: http://127.0.0.1:9
        """)
    _write(root / "api" / "folder.yml", """\
        info:
          name: api
          type: folder
        request:
          headers:
            - name: X-Outer
              value: outer
            - name: X-Shared
              value: from-outer
        """)
    _write(root / "api" / "v1" / "folder.yml", """\
        info:
          name: v1
          type: folder
        request:
          headers:
            - name: X-Shared
              value: from-inner
        """)
    _write(root / "api" / "v1" / "health.yml", """\
        info:
          name: Health
          type: http
          seq: 1
        http:
          method: GET
          url: "{{baseUrl}}/health"
          headers:
            - name: X-Req
              value: "1"
        """)
    return root


def test_nested_folder_defaults_merge_and_inner_overrides(tmp_path):
    root = _nested_collection(tmp_path / "nested")
    coll = load_collection(root)
    (req,) = coll["requests"]
    assert req["headers"] == {
        "X-Coll": "coll",
        "X-Outer": "outer",
        "X-Shared": "from-inner",  # inner folder wins over outer
        "X-Req": "1",
    }


def test_nested_folder_defaults_same_via_zip(tmp_path):
    root = _nested_collection(tmp_path / "nested")
    zip_path = _zip_dir(root, tmp_path / "nested.zip")
    coll = load_collection(zip_path)
    (req,) = coll["requests"]
    assert req["headers"]["X-Outer"] == "outer"
    assert req["headers"]["X-Shared"] == "from-inner"
    assert req["headers"]["X-Coll"] == "coll"


def test_folder_yml_top_level_headers_list_is_inherited(tmp_path):
    root = tmp_path / "flat"
    _write(root / "opencollection.yml", "info:\n  name: Flat\n")
    _write(root / "environments" / "local.yml", "name: local\nvariables:\n  - name: baseUrl\n    value: http://x\n")
    _write(root / "api" / "folder.yml", """\
        info:
          name: api
          type: folder
        headers:
          - name: X-Top
            value: top
        """)
    _write(root / "api" / "get.yml", """\
        info:
          name: Get
          type: http
          seq: 1
        http:
          method: GET
          url: "{{baseUrl}}/get"
        """)
    coll = load_collection(root)
    assert coll["requests"][0]["headers"].get("X-Top") == "top"


RECEIVED = []


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        RECEIVED.append({"path": self.path, "outer": self.headers.get("X-Outer"), "auth": self.headers.get("Authorization")})
        body = json.dumps({"ok": True, "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _chain_collection(root, port):
    _write(root / "opencollection.yml", "info:\n  name: Chain\n")
    _write(root / "environments" / "local.yml", f"""\
        name: local
        variables:
          - name: baseUrl
            value: http://127.0.0.1:{port}
          - name: token
            value: tok-123
            secret: true
        """)
    _write(root / "api" / "folder.yml", """\
        info:
          name: api
          type: folder
        request:
          headers:
            - name: X-Outer
              value: outer
        """)
    _write(root / "api" / "login.yml", """\
        info:
          name: Login
          type: http
          seq: 1
        http:
          method: GET
          url: "{{baseUrl}}/login"
        runtime:
          scripts:
            - type: after-response
              code: |-
                bru.setVar("userToken", "tok-123-extracted");
        """)
    _write(root / "api" / "me.yml", """\
        info:
          name: Me
          type: http
          seq: 2
        http:
          method: GET
          url: "{{baseUrl}}/me"
          auth:
            type: bearer
            token: "{{userToken}}"
        runtime:
          assertions:
            - expression: res.status
              operator: eq
              value: "200"
        """)
    return root


def test_yaml_chaining_run_passes_var_and_folder_default(tmp_path):
    RECEIVED.clear()
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        root = _chain_collection(tmp_path / "chain", port)
        report = BrunoRunner().run_collection(root, environment="local")
    finally:
        srv.shutdown()

    assert report["ok"] is True, report
    assert report["counts"]["passed"] == 2
    # what the server actually received
    login_hit, me_hit = RECEIVED
    assert login_hit["path"] == "/login"
    assert login_hit["outer"] == "outer"  # folder.yml default reached the wire
    assert me_hit["path"] == "/me"
    # chained var from the login post-response script flowed into the bearer auth
    assert me_hit["auth"] == "Bearer tok-123-extracted"
    # the secret value is redacted in the report (value contains the secret)
    assert "tok-123" not in json.dumps(report)


def test_yaml_save_round_trip_preserves_requests_and_scrubs_masked_secrets(tmp_path):
    root = _chain_collection(tmp_path / "src", 9)
    coll = load_collection(root)
    coll["environments"][0]["variables"]["token"] = "***"  # masked secret from UI

    dest = tmp_path / "collections"
    saved = write_collection_yaml(coll, dest, new_name="My Copy")
    assert saved.is_dir()
    assert (saved / "opencollection.yml").is_file()

    reloaded = load_collection(saved)
    assert sorted(r["name"] for r in reloaded["requests"]) == sorted(r["name"] for r in coll["requests"])
    by_name = {r["name"]: r for r in reloaded["requests"]}
    orig_by_name = {r["name"]: r for r in coll["requests"]}
    for name, orig in orig_by_name.items():
        assert by_name[name]["url"] == orig["url"]
        assert by_name[name]["method"] == orig["method"]
    env = reloaded["environments"][0]
    assert env["variables"]["baseUrl"] == "http://127.0.0.1:9"
    assert "***" not in json.dumps(env), "masked secret must not be written to disk"
    # original collection is untouched on disk
    assert (root / "api" / "login.yml").is_file()
