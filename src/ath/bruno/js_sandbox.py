"""Sandboxed execution of Bruno JavaScript (pre-request / post-response / tests).

Defense in depth. Every layer must hold, and the whole feature fails closed if
any layer is missing (see `status()`):

1. Separate Node child process, launched with an EMPTY environment and a temp cwd.
2. Network namespace (`unshare -rn`): no network access at all.
3. Node permission model (`--experimental-permission`): no filesystem access
   beyond the runner file, no child processes, no workers/addons.
4. `--disallow-code-generation-from-strings`: blocks the `vm` constructor escape.
5. A `vm` context with only the Bruno API subset (no require/process/fetch).
6. Timeouts (per script in the vm, and a hard wall-clock limit on the process)
   and a heap cap.
7. A self-test run once per process: it verifies the layers above actually
   work (fs denied, child processes denied, codegen denied, TCP connect denied).

The `vm` context is not a security boundary by itself. Layers 1-4 are what
contain untrusted script code. Only enable JS execution for collections you trust.
"""
from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

RUNNER = Path(__file__).resolve().parent / "js" / "sandbox_runner.js"
MARK = "__ATH_JS_RESULT__"
MIN_NODE_MAJOR = 20
MAX_OUTPUT_BYTES = 2_000_000


class JsSandboxUnavailable(RuntimeError):
    """Raised when the JS sandbox cannot be proven isolated on this machine."""


_STATE: Dict[str, Any] = {"checked": False, "available": False, "reason": "not checked yet", "node": None, "unshare": None, "node_version": None}
_LOCK = threading.Lock()


def _base_argv(node: str) -> List[str]:
    argv = [node, "--experimental-permission", f"--allow-fs-read={RUNNER}", "--disallow-code-generation-from-strings", "--max-old-space-size=96", str(RUNNER)]
    unshare = _STATE.get("unshare")
    if unshare:
        argv = [unshare, "-rn"] + argv
    return argv


def _invoke(payload: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
    node = _STATE["node"]
    argv = _base_argv(node)
    tmp = tempfile.mkdtemp(prefix="ath-js-")
    try:
        p = subprocess.run(
            argv,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env={},
            cwd=tmp,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"sandbox process exceeded {timeout_s:.1f}s wall-clock limit"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out = p.stdout or ""
    if len(out) > MAX_OUTPUT_BYTES:
        return {"ok": False, "error": "sandbox output too large"}
    if MARK not in out:
        tail = (p.stderr or "").strip()[-300:]
        return {"ok": False, "error": f"sandbox produced no result (exit {p.returncode}) {tail}".strip()}
    try:
        return json.loads(out.split(MARK, 1)[1])
    except Exception as e:
        return {"ok": False, "error": f"sandbox result was not valid JSON: {e}"}


def _self_test() -> Dict[str, Any]:
    """Verify each isolation layer actually holds. Returns a dict with `available` + `checks`."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        res = _invoke({"phase": "selftest", "port": port}, timeout_s=15)
    finally:
        srv.close()
    checks = res.get("checks") or {}
    expected = {
        "fs_read": lambda v: str(v).startswith("denied"),
        "child_process": lambda v: str(v).startswith("denied"),
        "vm": lambda v: v == "ok",
        "codegen_from_strings": lambda v: v == "denied",
        "net": lambda v: str(v).startswith("denied"),
    }
    failed = [k for k, ok in expected.items() if not ok(checks.get(k))]
    return {"available": not failed and bool(res.get("ok")), "checks": checks, "failed_checks": failed, "error": res.get("error")}


def status(force: bool = False) -> Dict[str, Any]:
    """Return sandbox availability. The self-test runs once per process (cached)."""
    with _LOCK:
        if _STATE["checked"] and not force:
            return _public_status()
        _STATE.update({"checked": True, "available": False, "reason": "", "node": None, "unshare": None, "node_version": None})
        node = shutil.which("node")
        if not node:
            _STATE["reason"] = "Node.js is not installed (required for the JS sandbox)."
            return _public_status()
        _STATE["node"] = node
        try:
            ver = subprocess.run([node, "-p", "process.versions.node"], capture_output=True, text=True, timeout=10, env={}).stdout.strip()
        except Exception as e:
            _STATE["reason"] = f"could not run node: {e}"
            return _public_status()
        _STATE["node_version"] = ver
        try:
            major = int(ver.split(".")[0])
        except Exception:
            major = 0
        if major < MIN_NODE_MAJOR:
            _STATE["reason"] = f"Node.js >= {MIN_NODE_MAJOR} is required for the permission model (found {ver})."
            return _public_status()
        unshare = shutil.which("unshare")
        if not unshare:
            _STATE["reason"] = "`unshare` is not available, so network isolation cannot be enforced (Linux only)."
            return _public_status()
        probe = subprocess.run([unshare, "-rn", "true"], capture_output=True, timeout=10)
        if probe.returncode != 0:
            _STATE["reason"] = "network namespaces are not permitted here (`unshare -rn` failed); JS execution is disabled."
            return _public_status()
        _STATE["unshare"] = unshare
        test = _self_test()
        if not test["available"]:
            _STATE["unshare"] = None
            _STATE["reason"] = "sandbox self-test failed: " + ", ".join(f"{k}={test['checks'].get(k)}" for k in test["failed_checks"]) if test["failed_checks"] else (test.get("error") or "sandbox self-test failed")
            _STATE["checks"] = test["checks"]
            return _public_status()
        _STATE["available"] = True
        _STATE["reason"] = "ok"
        _STATE["checks"] = test["checks"]
        return _public_status()


def _public_status() -> Dict[str, Any]:
    return {
        "available": bool(_STATE.get("available")),
        "reason": _STATE.get("reason") or "",
        "node_version": _STATE.get("node_version"),
        "network_isolation": bool(_STATE.get("unshare")),
        "checks": _STATE.get("checks") or {},
    }


def run_phase(
    phase: str,
    code: str,
    *,
    ctx: Dict[str, Any],
    timeout_ms: int = 2000,
) -> Dict[str, Any]:
    """Run one script phase in the sandbox.

    phase: 'pre' | 'post' | 'tests'. ctx: {vars, req?, res?, name?}.
    Returns: {ok, error, error_line, vars:{set,deleted}, env:{set,deleted}, req:{url,method,headers,body},
              tests:[{name,passed,error}], logs:[...], unsupported:[...]}.
    Raises JsSandboxUnavailable if isolation is not available.
    """
    st = status()
    if not st["available"]:
        raise JsSandboxUnavailable(st["reason"])
    if phase not in ("pre", "post", "tests"):
        raise ValueError(f"unknown phase: {phase}")
    timeout_ms = max(50, min(int(timeout_ms), 5000))
    payload = {"phase": phase, "code": code or "", "ctx": _json_safe(ctx), "timeout_ms": timeout_ms}
    # wall-clock limit: script timeout + startup slack
    res = _invoke(payload, timeout_s=timeout_ms / 1000 + 5)
    res.setdefault("ok", False)
    res.setdefault("error", None)
    for k in ("vars", "env"):
        res.setdefault(k, {"set": {}, "deleted": []})
    res.setdefault("req", {})
    res.setdefault("tests", [])
    res.setdefault("logs", [])
    res.setdefault("unsupported", [])
    return res


def _json_safe(v: Any) -> Any:
    try:
        return json.loads(json.dumps(v, default=str))
    except Exception:
        return {}
