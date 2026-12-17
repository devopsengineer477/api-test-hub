# Bruno JavaScript Sandbox: Setup and Reference

This document covers the opt-in sandbox that runs Bruno pre-request, post-response, and `tests` JavaScript. It explains how the sandbox works, how to set up Docker or Podman, how to verify it, how to troubleshoot it, and what has and has not been tested.

Module: `src/ath/bruno/js_sandbox.py`
Runner: `src/ath/bruno/js/sandbox_runner.js`
Image definition: `src/ath/bruno/js/Dockerfile`

---

> For how to write and run scripts, see [js-execution-guide.md](js-execution-guide.md).

## 1. Summary

- JavaScript is **off by default**. The default mode is *script-lite*, a safe subset that does not run JavaScript.
- JavaScript runs only when you enable it: the UI checkbox **Run scripts in JS sandbox**, the API field `execute_js: true`, or the CLI flag `--execute-js`.
- Scripts run in an isolated environment. There are two backends:
  1. **Container backend (preferred):** Docker or Podman. Works on Linux, macOS, and Windows.
  2. **Process backend (fallback):** a Node process inside Linux `unshare` namespaces. Linux only.
- The sandbox **fails closed**. If isolation cannot be verified, scripts are not run. In the CLI this exits with code 2. The UI disables the checkbox and shows the reason. The API returns HTTP 400.
- Preview never runs scripts.
- Only enable JS for collections you trust.

---

## 2. How it works

### 2.1 Backend selection

Controlled by `ATH_JS_BACKEND`:

| Value | Behavior |
|---|---|
| `auto` (default) | Try the container backend first, then the process backend. |
| `container` | Container backend only. |
| `process` | Process backend only (Linux). |

The result is cached once per process. Use `status(force=True)` to re-run the checks.

### 2.2 Container backend

For each script phase, the app starts a fresh container:

```
<engine> run --rm -i --name ath-js-<id>
  --network none           # no network at all
  --read-only              # read-only root filesystem
  --cap-drop ALL           # no Linux capabilities
  --security-opt no-new-privileges
  --pids-limit 64
  --memory 256m
  --tmpfs /tmp:rw,noexec,nosuid,size=16m
  --user <ATH_JS_CONTAINER_USER>   # default 1000:1000
  ath-js-sandbox:1 node --experimental-permission ... /opt/ath/sandbox_runner.js
```

- The payload (script, variables, request/response context) is sent on stdin. The result is returned after the marker `__ATH_JS_RESULT__`.
- If the run exceeds the wall-clock limit, the container is killed by name.
- The image is built automatically from `js/Dockerfile` (`FROM node:20-alpine`, plus the runner) if it is missing.
- The image carries a label `ath.js-sha256` with a hash of `Dockerfile` and `sandbox_runner.js`. If the runner changes, the image is rebuilt automatically. Stale images are never reused.

### 2.3 Process backend (fallback, Linux only)

A Node process runs inside `unshare` with a new network namespace (no network) and a new user namespace. Node is started with the same flags as the container backend. It requires Node.js 20 or newer and `unshare`.

### 2.4 Node flags (both backends)

- `--experimental-permission`: no filesystem access beyond the runner, and no child processes.
- `--disallow-code-generation-from-strings`: `eval` and `new Function` are blocked.
- `--max-old-space-size=96`: memory limit for the Node heap.

The `vm` module is **not** used as a security boundary. Its constructor escape reaches the host `process`.

### 2.5 Self-test

Before running any script, the sandbox runs a self-test inside the chosen backend. Each check must pass:

| Check | Expected value | Meaning |
|---|---|---|
| `fs_read` | `denied:…` | Reading a host file is blocked. |
| `child_process` | `denied:…` | Spawning processes is blocked. |
| `vm` | `ok` | The vm module works (informational; not a security boundary). |
| `codegen_from_strings` | `denied` | `eval` and `new Function` are blocked. |
| `interfaces` | `loopback-only` | The container or namespace has no non-loopback network interface. |
| `net` | `denied:…` | Outbound connections fail. |

If any check fails, `available` is `false` and the `reason` field explains why.

### 2.6 Where it is used

- UI: checkbox **Run scripts in JS sandbox** (disabled with the reason if unavailable). The status comes from `GET /api/bruno/js-sandbox`.
- API: `execute_js: true` in the body of `POST /api/bruno/run`.
- CLI: `python -m ath bruno run <collection> --env <env> --execute-js`. Exit code 2 means the sandbox is unavailable. Exit code 1 means at least one request failed.

---

## 3. Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ATH_JS_BACKEND` | `auto` | `auto`, `container`, or `process`. |
| `ATH_JS_ENGINE` | `auto` | `auto`, `podman`, or `docker`. Forces the container engine. |
| `ATH_JS_IMAGE` | `ath-js-sandbox:1` | Image tag used for the sandbox. |
| `ATH_JS_CONTAINER_USER` | `1000:1000` | `uid[:gid]` inside the container. Only letters, digits, `_`, `.`, and `-` are accepted. |
| `ATH_JS_CONTAINER_EXTRA_ARGS` | empty | Only `--tmpfs <path>[:opts]` entries are accepted. Anything else (for example `--privileged`, `--network host`, or `-v`) is rejected. |

Example (PowerShell):
```powershell
$env:ATH_JS_BACKEND = "container"
$env:ATH_JS_ENGINE  = "podman"
```

Example (bash):
```bash
export ATH_JS_BACKEND=container ATH_JS_ENGINE=docker
```

---

## 4. Setup

### 4.1 Requirements common to all platforms

- Python 3.10 or newer.
- Project installed: `python -m pip install -e ".[dev,ui]"`.
- Either Docker or Podman, installed and running. The first build pulls `docker.io/library/node:20-alpine`, so network access to Docker Hub (or a configured mirror) is needed. Behind a proxy, set `HTTP_PROXY` and `HTTPS_PROXY`.

### 4.2 Docker

- Linux: install Docker Engine and make sure your user can run `docker` (usually via the `docker` group).
- macOS and Windows: install Docker Desktop and make sure it is started.
- Check: `docker version` must succeed.

### 4.3 Podman

**Linux (rootless):**
1. Install Podman 4.x or newer, `uidmap` (provides `newuidmap` and `newgidmap`), and `crun`.
2. Add subordinate ID ranges for your user in `/etc/subuid` and `/etc/subgid`, for example `youruser:100000:65536`. Then run `podman system migrate`.
3. Confirm unprivileged user namespaces are allowed. On Ubuntu 24.04 check `kernel.apparmor_restrict_unprivileged_userns`. On Debian check `kernel.unprivileged_userns_clone`.
4. The container limits (`--memory`, `--pids-limit`) need cgroups v2 with the memory and pids controllers delegated to your user. This is normally the case under a systemd user session.
5. Check `podman info` and the verification commands in section 5.

**macOS and Windows:**
1. Install Podman (or Podman Desktop).
2. Create and start the Podman machine: `podman machine init` and `podman machine start`.
3. Check `podman machine list` shows the machine as running.
4. Containers run inside the Podman VM. The app calls the `podman` CLI on the host, so `podman.exe` (or `podman`) must be on `PATH` in the same terminal you use to run the app.

### 4.4 Which engine is used

With `ATH_JS_ENGINE=auto`, the app looks for `podman` first, then `docker`. Set `ATH_JS_ENGINE` to force one. If the chosen engine is missing or not running, the sandbox falls back to the process backend (Linux only) or is reported as unavailable.

---

## 5. Verification

Run these in order. Each step narrows down the problem.

### 5.1 Engine

```bash
podman version            # or: docker version
podman info --format '{{.Host.Security.Rootless}} {{.Host.CgroupsVersion}} {{.Store.GraphDriverName}}'
```
On Linux rootless, expect `true v2 overlay` (or `fuse-overlayfs`). On Windows and macOS, `podman info` only needs to succeed.

### 5.2 Image pull and limits

```bash
podman run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges --memory 256m --pids-limit 64 \
  --user 1000:1000 docker.io/library/alpine id
```
Windows PowerShell: put the command on one line, or use the backtick for line continuation.

It must print a `uid=1000` line. If it fails on `--memory` or `--pids-limit`, cgroup delegation is not working.

### 5.3 Sandbox status

```bash
python -c "from ath.bruno.js_sandbox import status; import json; print(json.dumps(status(force=True), indent=1))"
```
Expected: `"available": true`, `"backend": "container"` (or `"process"`), `"engine": "podman"` (or `"docker"`), and every check in section 2.5 passing.

### 5.4 Test suite

```bash
python -m pytest tests/test_bruno_js.py -rs
```
The container-specific tests are skipped unless the container backend is active. The `-rs` flag shows the skip reasons. JS tests are slow with containers because each script phase starts a container; expect minutes, not seconds.

### 5.5 Demo collection

Start the API in one terminal:
```bash
python -m ath ui --port 8000
```

Run the demo in another:
```bash
python -m ath bruno run examples/bruno-js-demo --env local --execute-js
```
Expected: `[FAIL] GET Health` (the `typo fails` test is intentional) and `[PASS] GET Second`, with exit code 1.

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `no container engine found (install Docker or Podman)` | Engine not on `PATH`. | Install it, or reopen the terminal. Check `Get-Command podman` on Windows. |
| `… is installed but not running` | Docker Desktop stopped, or Podman machine stopped. | Start Docker Desktop, or run `podman machine start`. |
| `could not build sandbox image …` | No network to Docker Hub, or the proxy blocks it. | Check connectivity, `podman pull docker.io/library/node:20-alpine`, and proxy variables. |
| `sandbox self-test failed: interfaces=…` | The container has a non-loopback network. | Check that `--network none` is honored. Do not use a bridged network. |
| `sandbox self-test failed: fs_read=…` or `child_process=…` | A check was allowed. | Treat as a security failure. Do not run JS until the cause is found. |
| `ATH_JS_CONTAINER_EXTRA_ARGS only accepts …` | Unsupported flag. | Only `--tmpfs <path>[:opts]` is accepted. |
| `invalid ATH_JS_CONTAINER_USER` | Value contains spaces or other characters. | Use a plain `uid[:gid]`, such as `1000:1000`. |
| Container limits fail on `--memory` or `--pids-limit` (Linux) | cgroups v2 controllers are not delegated. | Use a systemd user session, or enable delegation. |
| Requests report `sandbox container exceeded … wall-clock limit` | A script ran too long. | Shorten the script, or fix the infinite loop. The container is killed automatically. |
| UI checkbox disabled | Sandbox unavailable. | Read the reason shown next to the checkbox, or call `GET /api/bruno/js-sandbox`. |
| CLI exits with code 2 | Sandbox refused. | Read the message on stderr. Run the status check in section 5.3. |
| Stale behavior after changing `sandbox_runner.js` | Old image still in use. | Should not happen: the image is rebuilt when the hash changes. If it does, run `podman rmi ath-js-sandbox:1` (or `docker rmi`) and re-run. |

---

## 7. Security model and limits

What the sandbox is designed to prevent:
- Network access from scripts (`--network none`; the `net` check).
- Host file access (`--experimental-permission`; the `fs_read` check).
- Spawning processes (`--experimental-permission`; the `child_process` check).
- Code generation from strings (`--disallow-code-generation-from-strings`).
- Privilege escalation inside the container (`--cap-drop ALL`, `no-new-privileges`, non-root user).
- Runaway resource use (`--memory`, `--pids-limit`, Node heap limit, wall-clock kill, per-phase timeout).
- Persistent writes (`--read-only` root filesystem; only a small `noexec` `/tmp`).

What the sandbox does **not** do:
- It is not a general hardening guarantee for untrusted code. Treat it as a defense-in-depth layer for scripts you have chosen to trust.
- Node's permission model and the `vm` module are not sufficient alone. Keep the container layer enabled.
- The sandbox starts with an empty environment. Scripts only see the variables, request, and response data that the app sends in the payload. Script output and variable changes are returned to the app.

---

## 8. Testing status

| Environment | Container backend | Process backend | Notes |
|---|---|---|---|
| Linux, rootless Podman (sandbox used for development) | Verified end to end. | Verified. | Required workarounds specific to that machine: `unshare -rm`, a bind-mounted `/run`, `--user 0:0`, `--tmpfs /dev/pts`. These are not needed on a standard install. |
| Linux, Docker | Not tested. | Not tested. | Expected to work. |
| macOS, Podman machine or Docker Desktop | Not tested. | Not applicable. | |
| Windows, Podman (user-reported) | Verified: status `available: true`, `backend: container`, `engine: podman`, all checks passed; demo gave 1/2 as expected (Health fails on the intentional test, Second passes). | Not applicable (Linux `unshare` only). | Full suite: 95 of 96 passed; the one failure was a Windows path-separator bug in a test helper, fixed by normalizing snapshot keys to `/`. Re-run to confirm 96/96. |
| Windows, Docker Desktop | Not tested. | Not applicable. | |

Test suite: 96 tests passed on Linux with the container backend active, including the container-specific tests. On Windows with Podman, `tests/test_bruno_js.py` gave 23 passed, 0 skipped.

Known gaps:
- Windows and macOS container paths are untested.
- Container-based JS tests are slow.
- The wall-clock kill path is covered by code review, not by a dedicated test.

---

## 9. Quick checklist

1. Python 3.10+ and `pip install -e ".[dev,ui]"`.
2. Docker or Podman installed, running, and on `PATH`.
3. Podman on Windows or macOS: machine initialized and running.
4. Podman on Linux: `uidmap`, subuid/subgid entries, cgroups v2 delegation.
5. `podman run … alpine id` (or the Docker equivalent) succeeds.
6. `status(force=True)` reports `available: true`.
7. Enable JS per run: the checkbox, `execute_js: true`, or `--execute-js`.

---

## 10. Reporting problems

When something fails, include:
- OS and version, and whether you use Docker or Podman.
- Output of `podman version` or `docker version`, and `podman machine list` on Windows and macOS.
- The `status(force=True)` JSON from section 5.3.
- The exact error text from the app, and the command that produced it.
