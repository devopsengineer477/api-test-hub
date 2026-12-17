# Bruno JavaScript Execution: User Guide

This guide explains how to run Bruno pre-request, post-response, and `tests` JavaScript in the API Test Hub's Bruno module. For installing and configuring the sandbox (Docker or Podman), see [js-sandbox.md](js-sandbox.md).

---

## 1. Overview

JavaScript execution is **opt-in**. By default, the app uses *script-lite*, a safe subset that handles common patterns without running JavaScript. When you enable JavaScript execution, your scripts run inside the isolated sandbox.

## 2. Confirm the sandbox is available

In the UI, the checkbox **Run scripts in JS sandbox** is enabled only when the sandbox is ready. If it's disabled, the reason appears next to it.

To check from a terminal:
```bash
python -c "from ath.bruno.js_sandbox import status; import json; print(json.dumps(status(force=True), indent=1))"
```
You want `"available": true`.

## 3. Write scripts in your Bruno requests

Scripts are regular Bruno blocks in each `.bru` request file:

```
script:pre-request {
  req.setHeader("X-Stamp", "js-" + bru.getVar("greeting"));
  bru.setVar("stamp", "ok");
}

script:post-response {
  bru.setVar("token", res.body.token);
  console.log("status was", res.status);
}

tests {
  test("returns 200", function() { expect(res.status).to.equal(200); });
  test("has token", function() { expect(res.body).to.have.property("token"); });
}
```

What each phase does:

- **Pre-request** runs before the URL, headers, and body are resolved. It can change the request with `req.setUrl`, `req.setMethod`, `req.setHeader`, or `req.setBody`. If it throws an error, the request is blocked and reported as failed.
- **Post-response** runs after the response arrives. It can save values with `bru.setVar`. Later requests can use those values in `{{name}}`. Its `console.log` output appears in the results.
- **Tests** use `test(name, fn)` and `expect(...)`. Each test is reported as a pass or a fail.

## 4. Run with JavaScript enabled

There are three ways to run a collection with JavaScript enabled.

**UI:** load the collection, tick **Run scripts in JS sandbox**, and run it.

**CLI:**
```bash
python -m ath bruno run path/to/collection --env local --execute-js
```

**API:** start the server, then send a run request with `execute_js` set to `true`:
```bash
python -m ath ui --port 8000

curl -X POST http://127.0.0.1:8000/api/bruno/run \
  -H "Content-Type: application/json" \
  -d '{"path": "examples/bruno-js-demo", "environment": "local", "execute_js": true}'
```

If the sandbox is unavailable:
- The CLI exits with code 2 and prints the reason.
- The UI checkbox is disabled.
- The API returns HTTP 400.

## 5. Read the results

- **Pass or fail per request:** a request fails if any JavaScript test fails, or if a pre-request script throws.
- **Logs:** `console.log` output is stored with the request results.
- **Variables:** values set with `bru.setVar` appear in the request's variables, and later requests can use them.
- **Exit code:** the CLI exits with code 1 if any request failed.

## 6. Try the demo first

The repo includes a ready-made collection at `examples/bruno-js-demo`. It calls a local API, so start the server first:

```bash
python -m ath ui --port 8000                                              # terminal 1
python -m ath bruno run examples/bruno-js-demo --env local --execute-js   # terminal 2
```

Expected result:
- `Health` fails on the intentional `typo fails` test. This is expected.
- `Second` passes. It uses a value that `Health` saved, which shows variable chaining.
- Exit code is 1, because one request failed.

## 7. What is supported and what is not

**Supported:**
- `bru.setVar`, `getVar`, `hasVar`, `deleteVar`, `setEnvVar`, `getEnvVar`, `interpolate`, and a capped `sleep`
- `req.setUrl`, `setMethod`, `setHeader`, `setBody`, and their getters
- `res.status`, `res.body`, `res.headers`, `res.responseTime`, and the `getStatus`, `getBody`, `getHeader` helpers
- `test(name, fn)` and a chai-style `expect(...)`
- `console.log`

**Not supported:**
- Async code, Promises, and `async` tests. An async test is reported as failed with a clear message.
- `bru.sendRequest`, `bru.runRequest`, and `bru.setNextRequest`. These are reported as unsupported.
- Network access, file access, `require`, and child processes. The sandbox blocks these by design.

Unsupported calls are listed in the results rather than failing silently.

## 8. Tips

- Use `--execute-js` only for collections you trust.
- Keep scripts small and synchronous.
- If a script doesn't behave as expected, add `console.log` lines and check the logs in the results.
- To run a collection without JavaScript, leave the option off. The script-lite subset still runs.
- Preview never runs scripts.

## 9. Related documents

- [js-sandbox.md](js-sandbox.md): installing and configuring Docker or Podman, verification, troubleshooting, and the security model.
