"""Sandboxed Bruno JS execution (opt-in `execute_js`)."""
import json
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ath.bruno import js_sandbox
from ath.bruno.js_sandbox import JsSandboxUnavailable, run_phase, status
from ath.bruno.runner import BrunoRunner


_STATUS = status()
requires_sandbox = pytest.mark.skipif(not _STATUS["available"], reason=f"JS sandbox unavailable: {_STATUS['reason']}")

RECEIVED = []


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        RECEIVED.append({"path": self.path, "x_sign": self.headers.get("X-Sign"), "auth": self.headers.get("Authorization")})
        body = json.dumps({"ok": True, "token": "tok-abc", "path": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text), encoding="utf-8")


def _collection(root, port, *, login_post=None, login_pre=None, login_tests=None, extra=None):
    _write(root / "bruno.json", '{"version": "1", "name": "JS", "type": "collection"}\n')
    _write(root / "environments" / "local.bru", f"vars {{\n  baseUrl: http://127.0.0.1:{port}\n  base: hello\n}}\n")
    pre = f"script:pre-request {{\n{textwrap.indent(login_pre, '  ')}\n}}\n\n" if login_pre else ""
    post = f"script:post-response {{\n{textwrap.indent(login_post, '  ')}\n}}\n\n" if login_post else ""
    tests = f"tests {{\n{textwrap.indent(login_tests, '  ')}\n}}\n\n" if login_tests else ""
    head = textwrap.dedent("""\
        meta {
          name: Login
          type: http
          seq: 1
        }

        get {
          url: {{baseUrl}}/login
          body: none
          auth: none
        }

        """)
    blocks = pre + post + tests
    _write(root / "login.bru", head + blocks)
    _write(root / "me.bru", """\
        meta {
          name: Me
          type: http
          seq: 2
        }

        get {
          url: {{baseUrl}}/me
          body: none
          auth: bearer
        }

        auth:bearer {
          token: {{token}}
        }
        """)
    if extra:
        for rel, text in extra.items():
            _write(root / rel, text)
    return root


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    RECEIVED.clear()
    yield srv
    srv.shutdown()


def _by_name(report):
    return {r["name"]: r for r in report["results"]}


@requires_sandbox
def test_pre_request_script_sets_header_and_var_and_post_response_chains_token(tmp_path, server):
    port = server.server_address[1]
    root = _collection(
        tmp_path / "c", port,
        login_pre='req.setHeader("X-Sign", "signed-" + bru.getVar("base"));\nbru.setVar("stamp", "s1");',
        login_post='bru.setVar("token", res.body.token);',
        login_tests='test("status is 200", function() { expect(res.status).to.equal(200); });\n'
                    'test("token is a string", function() { expect(res.body.token).to.be.a("string"); });',
    )
    report = BrunoRunner().run_collection(root, environment="local", execute_js=True)
    assert report["ok"] is True, report
    by = _by_name(report)
    assert by["Login"]["status"] == "passed"
    assert by["Me"]["status"] == "passed"
    # pre-request JS ran before the request was sent
    assert RECEIVED[0]["x_sign"] == "signed-hello"
    # post-response JS value chained into the next request's bearer auth
    assert RECEIVED[1]["auth"] == "Bearer tok-abc"
    js_checks = [a for a in by["Login"]["assertions"] if a.get("source") == "js"]
    assert {a["expression"] for a in js_checks} == {"status is 200", "token is a string"}
    assert all(a["passed"] for a in js_checks)
    assert any("executed in JS sandbox" in n for n in by["Login"]["notes"])


@requires_sandbox
def test_failing_js_test_fails_the_request(tmp_path, server):
    port = server.server_address[1]
    root = _collection(tmp_path / "c", port, login_tests='test("expects 201", function() { expect(res.status).to.equal(201); });')
    report = BrunoRunner().run_collection(root, environment="local", execute_js=True)
    login = _by_name(report)["Login"]
    assert login["status"] == "failed"
    failing = [a for a in login["assertions"] if a.get("source") == "js" and not a["passed"]]
    assert failing and "expected to equal 201" in (failing[0].get("message") or "")


@requires_sandbox
def test_pre_request_script_error_blocks_the_request(tmp_path, server):
    port = server.server_address[1]
    root = _collection(tmp_path / "c", port, login_pre='const x = ;')
    report = BrunoRunner().run_collection(root, environment="local", execute_js=True)
    login = _by_name(report)["Login"]
    assert login["status"] == "failed"
    assert "pre-request script error" in login["error"]
    assert "line 1" in login["error"]
    assert all(r["path"] != "/login" for r in RECEIVED)  # the failing request itself was never sent
    assert [r["status"] for r in report["results"]][0] == "failed"


@requires_sandbox
def test_script_cannot_reach_host_capabilities(tmp_path, server):
    port = server.server_address[1]
    attacks = {
        "require": "require('fs').readFileSync('/etc/hostname');",
        "process": "bru.setVar('leak', String(process.env));",
        "escape": "this.constructor.constructor('return process')().exit(0);",
        "fetch": "fetch('http://127.0.0.1:%d/exfil');" % port,
    }
    for label, code in attacks.items():
        RECEIVED.clear()
        root = _collection(tmp_path / label, port, login_post=code)
        report = BrunoRunner().run_collection(root, environment="local", execute_js=True)
        login = _by_name(report)["Login"]
        js_fail = [a for a in login.get("assertions") or [] if a.get("source") == "js" and not a["passed"]]
        assert js_fail, f"{label}: script was not stopped"
        assert "leak" not in report["results"][0].get("extracted_vars", {}), label
        assert all("/exfil" not in r["path"] for r in RECEIVED), label


@requires_sandbox
def test_sandbox_isolation_checks_hold():
    checks = status()["checks"]
    assert checks["fs_read"].startswith("denied")
    assert checks["child_process"].startswith("denied")
    assert checks["codegen_from_strings"] == "denied"
    assert checks["net"].startswith("denied")
    assert checks["vm"] == "ok"


@requires_sandbox
def test_run_phase_timeout_and_unsupported_api():
    r = run_phase("post", "while (true) {}", ctx={"vars": {}}, timeout_ms=300)
    assert r["ok"] is False and "timed out" in r["error"]
    r = run_phase("post", "bru.sendRequest({url: 'x'});", ctx={"vars": {}})
    assert r["ok"] is False and "not supported" in r["error"]
    assert "bru.sendRequest" in r["unsupported"]


@requires_sandbox
def test_async_tests_are_reported_not_passed():
    r = run_phase("tests", "test('later', async () => { await 1; });", ctx={"vars": {}})
    assert r["tests"][0]["passed"] is False
    assert "async" in r["tests"][0]["error"]


@requires_sandbox
def test_dry_run_does_not_execute_scripts(tmp_path, server):
    port = server.server_address[1]
    root = _collection(tmp_path / "c", port, login_pre='bru.setVar("should_not", "1");')
    report = BrunoRunner().run_collection(root, environment="local", execute_js=True, dry_run=True)
    assert report["ok"] is True
    assert RECEIVED == []
    assert any("not executed in preview" in n for n in _by_name(report)["Login"]["notes"])


def test_execute_js_refused_when_sandbox_unavailable(tmp_path, monkeypatch):
    root = _collection(tmp_path / "c", 9, login_post='bru.setVar("x", 1);')
    monkeypatch.setitem(js_sandbox._STATE, "checked", True)
    monkeypatch.setitem(js_sandbox._STATE, "available", False)
    monkeypatch.setitem(js_sandbox._STATE, "reason", "simulated: no network namespace")
    with pytest.raises(JsSandboxUnavailable, match="simulated"):
        BrunoRunner().run_collection(root, environment="local", execute_js=True)


def test_default_mode_keeps_script_lite_and_does_not_run_js(tmp_path, server):
    port = server.server_address[1]
    root = _collection(tmp_path / "c", port, login_pre='bru.setVar("stamp", "s1");', login_post='bru.setVar("token", res.body.token);')
    report = BrunoRunner().run_collection(root, environment="local")  # execute_js defaults to False
    assert report["ok"] is True
    login = _by_name(report)["Login"]
    assert not any(a.get("source") == "js" for a in login.get("assertions") or [])
    assert not any("JS sandbox" in n for n in login["notes"])
    assert RECEIVED[1]["auth"] == "Bearer tok-abc"  # script-lite chaining still works


def test_variable_interpolation_matches_js_text():
    from ath.bruno.runner import _var_to_text
    assert _var_to_text(True) == "true"
    assert _var_to_text(False) == "false"
    assert _var_to_text(None) == "null"
    assert _var_to_text(3) == "3"
    assert _var_to_text({"a": 1}) == '{"a": 1}'
    assert _var_to_text("x") == "x"


def test_cli_run_passes_only_when_no_request_failed():
    from ath.cli import _bruno_report_ok
    assert _bruno_report_ok({"ok": True, "counts": {"failed": 0, "error": 0}}) is True
    assert _bruno_report_ok({"ok": True, "counts": {"failed": 1, "error": 0}}) is False
    assert _bruno_report_ok({"ok": True, "counts": {"failed": 0, "error": 2}}) is False
    assert _bruno_report_ok({"ok": False, "counts": {}}) is False
    assert _bruno_report_ok({"ok": True, "dry_run": True, "counts": {"failed": 0}}) is True


# ---------------------------------------------------------------- container backend

requires_container = pytest.mark.skipif(
    _STATUS.get("backend") != "container", reason="container backend not active in this environment"
)


@pytest.fixture
def isolated_state():
    """Snapshot and restore the module-level sandbox cache so tests do not leak state."""
    saved = dict(js_sandbox._STATE)
    yield
    js_sandbox._STATE.clear()
    js_sandbox._STATE.update(saved)


def test_container_argv_is_hardened(monkeypatch, isolated_state):
    monkeypatch.setitem(js_sandbox._STATE, "image", "ath-js-sandbox:1")
    monkeypatch.setenv("ATH_JS_CONTAINER_USER", "1000:1000")
    monkeypatch.setenv("ATH_JS_CONTAINER_EXTRA_ARGS", "--tmpfs /dev/pts")
    argv = js_sandbox._container_argv("podman", "ath-js-test")
    joined = " ".join(argv)
    for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--pids-limit 64", "--memory 256m", "--user 1000:1000", "--tmpfs /dev/pts"):
        assert flag in joined, flag
    assert "--privileged" not in argv and "--network=host" not in joined
    assert "--volume" not in argv and "-v" not in argv and "--mount" not in argv
    assert argv[argv.index("--name") + 1] == "ath-js-test"
    assert argv[-1] == js_sandbox.RUNNER_IN_IMAGE


@pytest.mark.parametrize("extra", ["--privileged", "--network host", "-v /:/host", "--tmpfs relative"])
def test_container_extra_args_only_allow_tmpfs(monkeypatch, extra):
    monkeypatch.setenv("ATH_JS_CONTAINER_EXTRA_ARGS", extra)
    with pytest.raises(ValueError):
        js_sandbox._extra_args()


def test_container_user_must_be_numeric_or_plain(monkeypatch, isolated_state):
    monkeypatch.setitem(js_sandbox._STATE, "image", "ath-js-sandbox:1")
    monkeypatch.setenv("ATH_JS_CONTAINER_USER", "root --privileged")
    with pytest.raises(ValueError):
        js_sandbox._container_argv("podman", "x")


def test_container_backend_reports_missing_engine(monkeypatch, isolated_state):
    monkeypatch.setenv("ATH_JS_ENGINE", "docker")
    monkeypatch.setattr(js_sandbox.shutil, "which", lambda name: None)
    reasons = []
    assert js_sandbox._try_container(reasons) is False
    assert any("no container engine" in r for r in reasons)


def test_invalid_backend_and_engine_settings_fail_closed(monkeypatch, isolated_state):
    monkeypatch.setenv("ATH_JS_BACKEND", "vm")
    st = js_sandbox.status(force=True)
    assert st["available"] is False and "ATH_JS_BACKEND" in st["reason"]
    monkeypatch.setenv("ATH_JS_BACKEND", "auto")
    monkeypatch.setenv("ATH_JS_ENGINE", "kubernetes")
    with pytest.raises(ValueError):
        js_sandbox._find_engine()


@requires_container
def test_container_backend_isolation_live():
    assert status()["backend"] == "container"
    checks = status()["checks"]
    assert checks["interfaces"] == "loopback-only"
    assert checks["fs_read"].startswith("denied")
    assert checks["child_process"].startswith("denied")


@requires_container
def test_container_runs_phase_and_returns_result():
    r = run_phase("post", "bru.setVar('k', 'v'); console.log('hi');", ctx={"vars": {}, "res": {"status": 200, "body": {}, "headers": {}}})
    assert r["ok"] is True
    assert r["vars"]["set"] == {"k": "v"}
    assert "hi" in r["logs"]


def test_image_build_inputs_hash_changes_with_runner(monkeypatch, tmp_path):
    (tmp_path / "Dockerfile").write_text("FROM x\n")
    (tmp_path / "sandbox_runner.js").write_text("a")
    monkeypatch.setattr(js_sandbox, "JS_DIR", tmp_path)
    first = js_sandbox._build_inputs_sha256()
    (tmp_path / "sandbox_runner.js").write_text("b")
    assert js_sandbox._build_inputs_sha256() != first


def test_js_test_entries_map_checked_value_to_assertion_actual():
    from ath.bruno.runner import _js_tests_to_assertions
    res = {"ok": True, "tests": [{"name": "t", "passed": True, "error": None, "actual": "scope1 scope2 scope3"}]}
    out = _js_tests_to_assertions(res, "tests")
    assert out[0]["passed"] is True
    assert out[0]["actual"] == "scope1 scope2 scope3"


@requires_sandbox
def test_js_pass_and_fail_report_the_checked_value():
    ctx = {"vars": {}, "res": {"status": 200, "body": {"scope": "scope1 scope2 scope3"}, "headers": {}}, "req": {"headers": {}}}
    ok = run_phase("tests", 'test("pass", function(){ expect(res.body.scope || "").to.contain("scope1"); });', ctx=ctx)
    assert ok["tests"][0]["passed"] is True
    assert ok["tests"][0]["actual"] == "scope1 scope2 scope3"
    bad = run_phase("tests", 'test("fail", function(){ expect(res.body.scope || "").to.contain("scope9"); });', ctx=ctx)
    assert bad["tests"][0]["passed"] is False
    assert "scope9" in bad["tests"][0]["error"]


@requires_sandbox
def test_js_malformed_test_fails_instead_of_passing():
    ctx = {"vars": {}, "res": {"status": 200, "body": {"scope": "x"}, "headers": {}}, "req": {"headers": {}}}
    r = run_phase("tests", 'test("tests scope", function(){ except(res.body.scope || "")to.contain(scope1"};});', ctx=ctx)
    assert r["ok"] is False
    assert r["tests"] == []
