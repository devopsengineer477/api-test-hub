"""Sandboxed execution of Bruno JavaScript (pre-request / post-response / tests).

Two interchangeable backends run the same Node runner (`js/sandbox_runner.js`):

* ``container`` (preferred when available): a short-lived Docker or Podman container
  from a hardened image (`js/Dockerfile`). Works on Linux, macOS and Windows
  (Docker Desktop / Podman machine). Flags: ``--network none``, read-only root
  filesystem, ``--cap-drop ALL``, ``no-new-privileges``, memory and PID limits,
  tmpfs scratch space, non-root user, empty environment.
* ``process`` (Linux fallback): a Node child process inside a network namespace
  (``unshare -rn``) with Node's permission model.

Layers common to both:
  - Node's permission model (no fs/child/worker) and
    ``--disallow-code-generation-from-strings`` (blocks the vm constructor escape).
  - A ``vm`` context exposing only the Bruno API subset (no require/process/fetch).
  - Per-script timeout in the vm and a hard wall-clock limit on the whole run
    (the container is killed by name on timeout).
  - A self-test, run once per process, that verifies the isolation actually holds
    (fs denied, child processes denied, codegen denied, TCP connect denied).

Everything fails closed: if no backend passes its self-test, JS execution is
refused with the reason. The ``vm`` context alone is not a security boundary;
the layers above are what contain untrusted script code. Only enable JS execution
for collections you trust.

Configuration (environment variables):
  ATH_JS_BACKEND             auto | container | process        (default auto)
  ATH_JS_ENGINE              auto | podman | docker            (default auto)
  ATH_JS_IMAGE               image tag                          (default ath-js-sandbox:1)
  ATH_JS_CONTAINER_USER      uid[:gid] inside the container     (default 1000:1000)
  ATH_JS_CONTAINER_EXTRA_ARGS  only `--tmpfs <path>[:opts]` entries, for rootless
                             engines that cannot mount devpts (advanced)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

JS_DIR = Path(__file__).resolve().parent / "js"
RUNNER = JS_DIR / "sandbox_runner.js"
RUNNER_IN_IMAGE = "/opt/ath/sandbox_runner.js"
MARK = "__ATH_JS_RESULT__"
MIN_NODE_MAJOR = 20
MAX_OUTPUT_BYTES = 2_000_000
DEFAULT_IMAGE = "ath-js-sandbox:1"
DEFAULT_USER = "1000:1000"
BUILD_TIMEOUT_S = 900

NODE_FLAGS = ["--experimental-permission", "--disallow-code-generation-from-strings", "--max-old-space-size=96"]


class JsSandboxUnavailable(RuntimeError):
    """Raised when no sandbox backend can be proven isolated on this machine."""


_STATE: Dict[str, Any] = {"checked": False, "available": False, "reason": "not checked yet"}
_LOCK = threading.Lock()


# ---------------------------------------------------------------- helpers

def _parse_result(stdout: str, stderr: str, returncode: int) -> Dict[str, Any]:
    out = stdout or ""
    if len(out) > MAX_OUTPUT_BYTES:
        return {"ok": False, "error": "sandbox output too large"}
    if MARK not in out:
        tail = (stderr or "").strip()[-300:]
        return {"ok": False, "error": f"sandbox produced no result (exit {returncode}) {tail}".strip()}
    try:
        return json.loads(out.split(MARK, 1)[1])
    except Exception as e:
        return {"ok": False, "error": f"sandbox result was not valid JSON: {e}"}


def _valid_user(v: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]+(:[A-Za-z0-9_.-]+)?", v or ""))


def _extra_args() -> List[str]:
    """Only `--tmpfs <path>[:opts]` pairs are accepted. Anything else could weaken isolation."""
    raw = os.environ.get("ATH_JS_CONTAINER_EXTRA_ARGS", "").strip()
    if not raw:
        return []
    toks = raw.split()
    out: List[str] = []
    i = 0
    while i < len(toks):
        if toks[i] != "--tmpfs" or i + 1 >= len(toks):
            raise ValueError("ATH_JS_CONTAINER_EXTRA_ARGS only accepts '--tmpfs <path>[:opts]' entries")
        val = toks[i + 1]
        if not re.fullmatch(r"/[A-Za-z0-9_./-]+(:[A-Za-z0-9_,=./+-]+)?", val):
            raise ValueError(f"invalid --tmpfs value: {val!r}")
        out += ["--tmpfs", val]
        i += 2
    return out


def _find_engine() -> Optional[tuple]:
    pref = os.environ.get("ATH_JS_ENGINE", "auto").strip().lower()
    if pref not in ("auto", "podman", "docker"):
        raise ValueError(f"ATH_JS_ENGINE must be auto|podman|docker, got {pref!r}")
    for name in (["podman", "docker"] if pref == "auto" else [pref]):
        path = shutil.which(name)
        if path:
            return name, path
    return None


# ---------------------------------------------------------------- process backend

def _process_argv() -> List[str]:
    argv = [_STATE["node"], *NODE_FLAGS, f"--allow-fs-read={RUNNER}", str(RUNNER)]
    if _STATE.get("unshare"):
        argv = [_STATE["unshare"], "-rn"] + argv
    return argv


def _invoke_process(payload: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
    tmp = tempfile.mkdtemp(prefix="ath-js-")
    try:
        p = subprocess.run(_process_argv(), input=json.dumps(payload), capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=timeout_s, env={}, cwd=tmp)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"sandbox process exceeded {timeout_s:.1f}s wall-clock limit"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return _parse_result(p.stdout, p.stderr, p.returncode)


# ---------------------------------------------------------------- container backend

def _container_argv(engine: str, name: str) -> List[str]:
    user = os.environ.get("ATH_JS_CONTAINER_USER", DEFAULT_USER).strip() or DEFAULT_USER
    if not _valid_user(user):
        raise ValueError(f"invalid ATH_JS_CONTAINER_USER: {user!r}")
    image = _STATE.get("image") or DEFAULT_IMAGE
    return [
        engine, "run", "--rm", "-i", "--name", name,
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "64",
        "--memory", "256m",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        *_extra_args(),
        "--user", user,
        image,
        "node", *NODE_FLAGS, f"--allow-fs-read={RUNNER_IN_IMAGE}", RUNNER_IN_IMAGE,
    ]


def _kill_container(engine: str, name: str) -> None:
    for args in (["kill", name], ["rm", "-f", name]):
        try:
            subprocess.run([engine, *args], capture_output=True, timeout=20)
        except Exception:
            pass


def _invoke_container(payload: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
    engine = _STATE["engine"]
    name = f"ath-js-{uuid.uuid4().hex[:12]}"
    try:
        argv = _container_argv(engine, name)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    try:
        p = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout_s, env=os.environ.copy())
    except subprocess.TimeoutExpired:
        _kill_container(engine, name)
        return {"ok": False, "error": f"sandbox container exceeded {timeout_s:.1f}s wall-clock limit"}
    return _parse_result(p.stdout, p.stderr, p.returncode)


def _build_inputs_sha256() -> str:
    """Hash of everything baked into the image; stored as a label so stale images are rebuilt."""
    h = hashlib.sha256()
    for name in ("Dockerfile", "sandbox_runner.js"):
        h.update((JS_DIR / name).read_bytes())
    return h.hexdigest()


def _ensure_image(engine: str, image: str) -> None:
    """Build the sandbox image from js/Dockerfile if it is missing or was built from other runner code."""
    want = _build_inputs_sha256()
    insp = subprocess.run([engine, "image", "inspect", "--format",
                           '{{index .Config.Labels "ath.js-sha256"}}', image],
                          capture_output=True, text=True, timeout=60)
    if insp.returncode == 0 and insp.stdout.strip() == want:
        return
    b = subprocess.run([engine, "build", "-t", image, "--label", f"ath.js-sha256={want}", str(JS_DIR)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=BUILD_TIMEOUT_S)
    if b.returncode != 0:
        tail = (b.stderr or b.stdout or "").strip()[-400:]
        raise RuntimeError(f"could not build sandbox image {image}: {tail}")


# ---------------------------------------------------------------- self-test

def _self_test(invoke, timeout_s: float) -> Dict[str, Any]:
    """Verify each isolation layer actually holds, through the given invoke function."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        res = invoke({"phase": "selftest", "port": port}, timeout_s)
    finally:
        srv.close()
    checks = res.get("checks") or {}
    expected = {
        "fs_read": lambda v: str(v).startswith("denied"),
        "child_process": lambda v: str(v).startswith("denied"),
        "vm": lambda v: v == "ok",
        "codegen_from_strings": lambda v: v == "denied",
        "net": lambda v: str(v).startswith("denied"),
        "interfaces": lambda v: v == "loopback-only",
    }
    failed = [k for k, ok in expected.items() if not ok(checks.get(k))]
    available = not failed and bool(res.get("ok"))
    reason = "" if available else (
        "self-test failed: " + ", ".join(f"{k}={checks.get(k)}" for k in failed) if failed else str(res.get("error") or "self-test failed")
    )
    return {"available": available, "checks": checks, "reason": reason}


# ---------------------------------------------------------------- backend selection

def _try_container(reasons: List[str]) -> bool:
    found = _find_engine()
    if not found:
        reasons.append("no container engine found (install Docker or Podman)")
        return False
    engine_name, engine_path = found
    try:
        probe = subprocess.run([engine_path, "version"], capture_output=True, timeout=60)
        if probe.returncode != 0:
            reasons.append(f"{engine_name} is installed but not running (`{engine_name} version` failed)")
            return False
        image = os.environ.get("ATH_JS_IMAGE", DEFAULT_IMAGE).strip() or DEFAULT_IMAGE
        _ensure_image(engine_path, image)
        _STATE.update({"engine": engine_path, "engine_name": engine_name, "image": image})
        st = _self_test(_invoke_container, timeout_s=60)
    except (ValueError, RuntimeError, subprocess.SubprocessError, OSError) as e:
        reasons.append(f"{engine_name}: {e}")
        return False
    _STATE["checks"] = st["checks"]
    if not st["available"]:
        reasons.append(f"{engine_name} sandbox {st['reason']}")
        return False
    _STATE["backend"] = "container"
    return True


def _try_process(reasons: List[str]) -> bool:
    node = shutil.which("node")
    if not node:
        reasons.append("Node.js is not installed")
        return False
    try:
        ver = subprocess.run([node, "-p", "process.versions.node"], capture_output=True, text=True,
                             timeout=10, env={}).stdout.strip()
        major = int(ver.split(".")[0])
    except Exception as e:
        reasons.append(f"could not run node: {e}")
        return False
    if major < MIN_NODE_MAJOR:
        reasons.append(f"Node.js >= {MIN_NODE_MAJOR} is required for the permission model (found {ver})")
        return False
    unshare = shutil.which("unshare")
    if not unshare:
        reasons.append("`unshare` is not available, so network isolation cannot be enforced (process backend is Linux-only)")
        return False
    if subprocess.run([unshare, "-rn", "true"], capture_output=True, timeout=10).returncode != 0:
        reasons.append("network namespaces are not permitted here (`unshare -rn` failed)")
        return False
    _STATE.update({"node": node, "unshare": unshare, "node_version": ver})

    def _inv(payload, timeout_s):
        return _invoke_process(payload, timeout_s)

    st = _self_test(_inv, timeout_s=15)
    _STATE["checks"] = st["checks"]
    if not st["available"]:
        _STATE.update({"unshare": None})
        reasons.append("process sandbox " + st["reason"])
        return False
    _STATE["backend"] = "process"
    return True


def status(force: bool = False) -> Dict[str, Any]:
    """Return sandbox availability. Backend self-tests run once per process (cached)."""
    with _LOCK:
        if _STATE["checked"] and not force:
            return _public_status()
        _STATE.clear()
        _STATE.update({"checked": True, "available": False, "backend": None, "reason": "", "checks": {}})
        pref = os.environ.get("ATH_JS_BACKEND", "auto").strip().lower()
        if pref not in ("auto", "container", "process"):
            _STATE["reason"] = f"ATH_JS_BACKEND must be auto|container|process, got {pref!r}"
            return _public_status()
        reasons: List[str] = []
        ok = False
        if pref in ("auto", "container"):
            ok = _try_container(reasons)
        if not ok and pref in ("auto", "process"):
            ok = _try_process(reasons)
        _STATE["available"] = ok
        _STATE["reason"] = "ok" if ok else "; ".join(reasons) or "no backend available"
        return _public_status()


def _public_status() -> Dict[str, Any]:
    return {
        "available": bool(_STATE.get("available")),
        "backend": _STATE.get("backend"),
        "engine": _STATE.get("engine_name"),
        "image": _STATE.get("image"),
        "reason": _STATE.get("reason") or "",
        "node_version": _STATE.get("node_version"),
        "network_isolation": bool(_STATE.get("backend") == "container" or _STATE.get("unshare")),
        "checks": _STATE.get("checks") or {},
    }


def _invoke(payload: Dict[str, Any], timeout_s: float) -> Dict[str, Any]:
    if _STATE.get("backend") == "container":
        return _invoke_container(payload, timeout_s)
    return _invoke_process(payload, timeout_s)


def run_phase(phase: str, code: str, *, ctx: Dict[str, Any], timeout_ms: int = 2000) -> Dict[str, Any]:
    """Run one script phase in the active sandbox backend.

    phase: 'pre' | 'post' | 'tests'. ctx: {vars, req?, res?, name?}.
    Returns: {ok, error, error_line, vars:{set,deleted}, env:{set,deleted}, req:{url,method,headers,body},
              tests:[{name,passed,error}], logs:[...], unsupported:[...]}.
    Raises JsSandboxUnavailable if no backend is proven isolated.
    """
    st = status()
    if not st["available"]:
        raise JsSandboxUnavailable(st["reason"])
    if phase not in ("pre", "post", "tests"):
        raise ValueError(f"unknown phase: {phase}")
    timeout_ms = max(50, min(int(timeout_ms), 5000))
    payload = {"phase": phase, "code": code or "", "ctx": _json_safe(ctx), "timeout_ms": timeout_ms}
    # wall-clock limit: script timeout + startup slack (containers start slower)
    slack = 15 if _STATE.get("backend") == "container" else 5
    res = _invoke(payload, timeout_s=timeout_ms / 1000 + slack)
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
