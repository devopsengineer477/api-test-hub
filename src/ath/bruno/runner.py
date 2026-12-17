from __future__ import annotations

import json
import os
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from ath.http.redactor import Redactor
from .parser import load_collection, load_environment
from .script_lite import apply_pre_request_script_lite, apply_post_response_script_lite
from .js_sandbox import JsSandboxUnavailable, run_phase as _js_run_phase, status as js_sandbox_status


_VAR_RE = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")


def _resolve_dynamic_var(key: str) -> str:
    k = (key or "").strip()
    kl = k.lower()
    # {{$processEnv NAME}} / {{$dotenv NAME}}
    m = re.match(r'^\$(?:processenv|dotenv)\s+([A-Za-z_][A-Za-z0-9_]*)$', k, re.IGNORECASE)
    if m:
        return os.environ.get(m.group(1), "{{" + k + "}}")
    if kl in ("$timestamp", "$timestampms"):
        return str(int(time.time() * 1000)) if kl == "$timestampms" else str(int(time.time()))
    if kl in ("$isotimestamp", "$iso_timestamp", "$datetime", "$isodatetime"):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if kl in ("$guid", "$uuid", "$randomuuid"):
        return str(uuid.uuid4())
    if kl in ("$randomint", "$randominteger"):
        return str(random.randint(0, 1000))
    if kl in ("$randomboolean",):
        return "true" if random.choice([True, False]) else "false"
    if kl in ("$randomemail",):
        return f"user_{uuid.uuid4().hex[:8]}@example.test"
    # unknown dynamic var: leave as-is
    return "{{" + k + "}}"



def _var_to_text(v: Any) -> str:
    """Interpolate a variable like Bruno/JS would: true/false/null in lowercase, objects as JSON."""
    if isinstance(v, str):
        return v
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _resolve_vars(value: Any, variables: Dict[str, Any]) -> Any:
    """Resolve {{var}} / {{process.env.X}} in strings recursively."""
    if isinstance(value, str):
        def repl(m: re.Match) -> str:
            key = m.group(1).strip()
            # process.env.VAR
            if key.startswith("process.env."):
                env_name = key[len("process.env."):]
                return os.environ.get(env_name, m.group(0))
            # Dynamic vars (common Bruno/Postman-style)
            if key.startswith("$"):
                return _resolve_dynamic_var(key)
            if key in variables:
                return _var_to_text(variables[key])
            # nested like vars.name not supported; return original
            return m.group(0)
        # full-string replacement preserves non-string? no, keep string
        return _VAR_RE.sub(repl, value)
    if isinstance(value, list):
        return [_resolve_vars(v, variables) for v in value]
    if isinstance(value, dict):
        return {k: _resolve_vars(v, variables) for k, v in value.items()}
    return value


def _substitute_path_params(url: str, path_params: Dict[str, Any]) -> str:
    """Fill Bruno path placeholders (`/users/:id`) from params:path. Unknown placeholders are left as-is.

    Only the path part is changed: the scheme (`http:`), host/port and query string are not touched.
    """
    if not path_params or ":" not in url:
        return url
    from urllib.parse import quote
    head, sep, query = url.partition("?")

    def repl(m):
        name = m.group(1)
        if name not in path_params:
            return m.group(0)
        return quote(str(path_params[name]), safe="")

    # a placeholder is `:name` right after a `/`, so `http:` and `host:8080` are not matched
    head = re.sub(r"(?<=/):([A-Za-z_][A-Za-z0-9_]*)", repl, head)
    return head + sep + query


def _resolve_vars_in_keyed_dict(d: Dict[str, str], variables: Dict[str, Any]) -> Dict[str, str]:
    out = {}
    for k, v in (d or {}).items():
        if k.startswith("~"):
            # disabled in Bru
            continue
        out[_resolve_vars(k, variables)] = _resolve_vars(v, variables)
    return out


def _merge_headers(*dicts: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for d in dicts:
        for k, v in (d or {}).items():
            if v is None:
                continue
            out[str(k)] = str(v)
    return out


def _apply_auth(headers: Dict[str, str], params: Dict[str, str], auth: Dict[str, Any], auth_mode: str, variables: Dict[str, Any]) -> Tuple[Dict[str, str], Dict[str, str], Optional[Dict[str, str]], Optional[str]]:
    """Return (headers, params, httpx_auth, note)."""
    headers = dict(headers)
    params = dict(params)
    note = None
    mode = (auth_mode or "none").lower()
    a = auth or {}
    a_type = (a.get("type") or mode or "none").lower()

    # If method said inherit but no explicit auth block, nothing to apply
    if mode == "inherit" and not auth:
        return headers, params, None, None
    if mode == "none" or a_type == "none":
        return headers, params, None, None

    if a_type == "bearer":
        token = _resolve_vars(a.get("token", ""), variables)
        if token:
            headers.setdefault("Authorization", f"Bearer {token}")
        else:
            note = "Bearer auth configured but token is empty/missing"
        return headers, params, None, note

    if a_type == "basic":
        username = _resolve_vars(a.get("username", ""), variables)
        password = _resolve_vars(a.get("password", ""), variables)
        return headers, params, (str(username), str(password)), None

    if a_type == "apikey":
        key = _resolve_vars(a.get("key", a.get("name", "")), variables)
        value = _resolve_vars(a.get("value", ""), variables)
        placement = (a.get("placement") or a.get("in") or "header").lower()
        if placement == "query":
            if key:
                params[str(key)] = str(value)
        else:
            if key:
                headers[str(key)] = str(value)
        return headers, params, None, None

    # OAuth2 / other complex types: MVP - can't execute token exchange, but report clearly
    if a_type in ("oauth2", "awsv4", "digest", "ntlm", "wsse"):
        note = f"Auth type '{a_type}' is not fully auto-executed in Bruno MVP; configure equivalent Auth Broker profile or provide resolved token/header."
        # But if token field exists, try to use it
        token = a.get("token") or a.get("access_token")
        if token:
            token = _resolve_vars(token, variables)
            headers.setdefault("Authorization", f"Bearer {token}")
            note = f"Auth type '{a_type}' partially applied using token field (full {a_type} flow not executed in MVP)."
        return headers, params, None, note

    note = f"Auth type '{a_type}' not recognized in MVP; request sent without it."
    return headers, params, None, note


def _parse_body(body: Any, body_type: Optional[str], variables: Dict[str, Any]) -> Tuple[Any, Optional[Dict[str, str]], Optional[str]]:
    """Return (json_body, data_body, content_note)."""
    if body is None or body == "" or body == "none":
        return None, None, None
    if isinstance(body, dict):
        # form-encoded / multipart-form already parsed as dict
        resolved = _resolve_vars_in_keyed_dict({str(k): str(v) for k, v in body.items()}, variables)
        if (body_type or "").lower() in ("form-urlencoded", "multipart-form"):
            return None, resolved, None
        # fallback treat as json
        return _resolve_vars(body, variables), None, None
    if isinstance(body, str):
        resolved = _resolve_vars(body, variables)
        bt = (body_type or "").lower()
        if bt == "json" or (not bt and resolved.strip().startswith(("{", "["))):
            try:
                return json.loads(resolved), None, None
            except Exception:
                # send as text
                return None, None, f"Body looked like JSON but could not be parsed; sent as text."
        # text/xml/graphql/etc
        return None, None, None
    return body, None, None


def _eval_simple_assertions(assertions: List[Dict[str, str]], response: httpx.Response, json_body: Any) -> List[Dict[str, Any]]:
    results = []
    for a in assertions or []:
        expr = (a.get("expression") or "").strip()
        op = (a.get("operator") or "").strip()
        res = {"expression": expr, "operator": op, "passed": False, "message": None}
        try:
            actual = _resolve_assert_expr(expr, response, json_body)
            passed, msg = _eval_operator(actual, op)
            res["passed"] = passed
            res["actual"] = _safe_preview(actual)
            if not passed:
                res["message"] = msg
        except Exception as e:
            res["message"] = f"assertion evaluation error: {e}"
            res["actual"] = None
        results.append(res)
    return results


def _resolve_assert_expr(expr: str, response: httpx.Response, json_body: Any) -> Any:
    # supports: res.status, res.body, res.body.<path>, res.headers.<name>, res.responseTime
    if expr == "res.status":
        return response.status_code
    if expr == "res.responseTime":
        return None  # not tracked here
    if expr == "res.body":
        return json_body if json_body is not None else response.text
    if expr.startswith("res.headers."):
        name = expr[len("res.headers."):]
        return response.headers.get(name)
    if expr.startswith("res.body."):
        path = expr[len("res.body."):]
        return _json_path_get(json_body, path)
    return expr


def _extract_file_ref(value: Any) -> Optional[str]:
    # Detect Bruno-style file reference in multipart form values.
    if not isinstance(value, str):
        return None
    v = value.strip()
    if not v:
        return None
    # @file(/path/to/file) or @file(path)
    m = re.match(r'^@file\((.+)\)$', v)
    if m:
        return m.group(1).strip().strip('"').strip("'")
    # @/path/to/file or @relative/path
    if v.startswith("@") and len(v) > 1:
        # avoid emails; treat as file ref when looks like a path
        candidate = v[1:].strip()
        if candidate.startswith("/") or candidate.startswith("./") or candidate.startswith("../") or candidate.startswith("~") or re.search(r'[\\/]', candidate) or re.search(r'\.[A-Za-z0-9]{1,10}$', candidate):
            return candidate
    return None


def _resolve_file_path(path_str: str, collection_root: Optional[Path]) -> Optional[Path]:
    try:
        p = Path(path_str).expanduser()
        if not p.is_absolute() and collection_root is not None:
            p = (collection_root / p).resolve()
        else:
            p = p.resolve()
        return p
    except Exception:
        return None


def _json_path_get(data: Any, path: str) -> Any:
    # very small dot/bracket path resolver (MVP)
    cur = data
    # split by dots but keep [index]
    tokens = []
    for part in path.split("."):
        if part == "":
            continue
        # handle foo[0]
        m = re.match(r"^([A-Za-z0-9_-]+)(\[(\d+)\])?$", part)
        if m:
            tokens.append(m.group(1))
            if m.group(3) is not None:
                tokens.append(int(m.group(3)))
        else:
            # try bracket-only
            m2 = re.match(r"^\[(\d+)\]$", part)
            if m2:
                tokens.append(int(m2.group(1)))
            else:
                tokens.append(part)
    for tok in tokens:
        if isinstance(tok, int):
            if isinstance(cur, list) and 0 <= tok < len(cur):
                cur = cur[tok]
            else:
                return None
        else:
            if isinstance(cur, dict):
                cur = cur.get(tok)
            else:
                return None
    return cur


def _eval_operator(actual: Any, op: str) -> Tuple[bool, str]:
    op = op.strip()
    if not op:
        return (actual is not None and actual is not False, f"Expected truthy, got {actual!r}")
    # operators: eq X, neq X, gt X, gte X, lt X, lte X, contains X, isDefined, isNull, isTruthy, isFalsy
    parts = op.split(None, 1)
    name = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    # strip quotes from arg
    if len(arg) >= 2 and ((arg[0] == arg[-1] == '"') or (arg[0] == arg[-1] == "'")):
        arg_val: Any = arg[1:-1]
    else:
        # try number/bool/null
        arg_val = _parse_literal(arg)

    if name == "eq":
        ok = str(actual) == str(arg_val) or actual == arg_val
        return ok, f"Expected == {arg_val!r}, got {actual!r}"
    if name == "neq":
        ok = not (str(actual) == str(arg_val) or actual == arg_val)
        return ok, f"Expected != {arg_val!r}, got {actual!r}"
    if name in ("gt", "gte", "lt", "lte"):
        try:
            a = float(actual)
            b = float(arg_val)
        except Exception:
            return False, f"Cannot compare {actual!r} and {arg_val!r}"
        if name == "gt": ok = a > b
        elif name == "gte": ok = a >= b
        elif name == "lt": ok = a < b
        else: ok = a <= b
        return ok, f"Expected {name} {arg_val!r}, got {actual!r}"
    if name == "contains":
        ok = str(arg_val) in str(actual)
        return ok, f"Expected to contain {arg_val!r}, got {actual!r}"
    if name == "isdefined":
        ok = actual is not None
        return ok, f"Expected defined, got {actual!r}"
    if name in ("isnull", "isnil"):
        ok = actual is None
        return ok, f"Expected null, got {actual!r}"
    if name == "istruthy":
        ok = bool(actual)
        return ok, f"Expected truthy, got {actual!r}"
    if name == "isfalsy":
        ok = not bool(actual)
        return ok, f"Expected falsy, got {actual!r}"
    # unknown operator
    return False, f"Unsupported assert operator '{name}' (MVP)"


def _parse_literal(s: str) -> Any:
    if s == "":
        return ""
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "nil", "none"):
        return None
    try:
        if "." in s:
            return float(s)
        return int(s)
    except Exception:
        return s


def _safe_preview(value: Any, limit: int = 500) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str) and len(value) > limit:
            return value[:limit] + f"... ({len(value)} chars)"
        return value
    try:
        s = json.dumps(value, ensure_ascii=False)
    except Exception:
        s = str(value)
    if len(s) > limit:
        s = s[:limit] + f"... ({len(s)} chars)"
    try:
        return json.loads(s) if s.startswith("{") or s.startswith("[") else s
    except Exception:
        return s


def _js_body_value(body: Any, body_type: Optional[str], variables: Dict[str, Any]) -> Any:
    """Body as the sandboxed script sees it: parsed JSON object for json bodies, else resolved text."""
    if body is None or isinstance(body, dict):
        return body
    if not isinstance(body, str):
        return body
    text = _resolve_vars(body, variables)
    if (body_type or "").lower() == "json":
        try:
            return json.loads(text)
        except Exception:
            return text
    return text


def _apply_js_vars(res: Dict[str, Any], variables: Dict[str, Any], extracted: Optional[Dict[str, Any]] = None) -> None:
    vs = res.get("vars") or {}
    es = res.get("env") or {}
    for k in list(vs.get("deleted") or []) + list(es.get("deleted") or []):
        variables.pop(k, None)
    for k, v in {**(vs.get("set") or {}), **(es.get("set") or {})}.items():
        variables[k] = v
        if extracted is not None:
            extracted[k] = v


def _js_tests_to_assertions(res: Dict[str, Any], phase: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not res.get("ok"):
        line = res.get("error_line")
        msg = f"script error: {res.get('error')}" + (f" (line {line})" if line else "")
        out.append({"expression": f"{phase} script", "operator": "js", "passed": False, "message": msg, "actual": None, "source": "js"})
    for t in res.get("tests") or []:
        out.append({"expression": str(t.get("name")), "operator": "js test", "passed": bool(t.get("passed")), "message": t.get("error"), "actual": t.get("actual"), "source": "js"})
    return out


class BrunoRunner:
    def __init__(self, redactor: Optional[Redactor] = None, timeout_seconds: float = 30.0):
        self.redactor = redactor or Redactor()
        self.timeout_seconds = timeout_seconds

    def run_collection(
        self,
        collection_path: str | Path,
        *,
        environment: Optional[str] = None,
        environment_vars: Optional[Dict[str, Any]] = None,
        selected: Optional[List[str]] = None,  # rel_paths
        folder: Optional[str] = None,  # rel_path prefix (folder filter)
        stop_on_fail: bool = False,
        timeout_seconds: Optional[float] = None,
        dry_run: bool = False,
        # Optional Auth Broker mapping (overrides Bruno auth when provided)
        auth_broker: Any = None,
        auth_profile_default: Optional[str] = None,
        auth_profile_env: str = "default",
        request_auth_profiles: Optional[Dict[str, str]] = None,
        execute_js: bool = False,  # run Bruno scripts/tests in the isolated JS sandbox (opt-in)
    ) -> Dict[str, Any]:
        started = time.time()
        if execute_js and not dry_run:
            st = js_sandbox_status()
            if not st.get("available"):
                raise JsSandboxUnavailable(f"JS execution refused (sandbox not available): {st.get('reason')}")
        collection = load_collection(collection_path)
        root = Path(collection["root"])

        # Resolve environment
        env_name = environment
        variables: Dict[str, Any] = {}
        env_info = None
        if environment:
            # find by name or path
            for env in collection.get("environments") or []:
                if env.get("name") == environment or env.get("path") == environment or Path(env.get("path", "")).stem == environment:
                    env_info = env
                    variables.update(env.get("variables") or {})
                    env_name = env.get("name") or environment
                    break
            # if not found in collection, try as path
            if env_info is None:
                env_path = Path(environment)
                if not env_path.is_absolute():
                    candidate = root / "environments" / environment
                    if candidate.is_file():
                        env_path = candidate
                    elif candidate.with_suffix(".bru").is_file():
                        env_path = candidate.with_suffix(".bru")
                    else:
                        env_path = candidate
                if env_path.is_file():
                    env_info = load_environment(env_path)
                    variables.update(env_info.get("variables") or {})
                    env_name = env_info.get("name") or env_path.stem

        # explicit overrides
        if environment_vars:
            variables.update(environment_vars)

        # collection-level defaults
        coll_defaults = collection.get("collection_defaults") or {}
        coll_headers = coll_defaults.get("headers") or {}
        coll_auth = coll_defaults.get("auth") or {}
        coll_auth_mode = coll_defaults.get("auth_mode") or "inherit"
        coll_vars = coll_defaults.get("vars") or {}
        # collection vars are base (env overrides them)
        base_vars = dict(coll_vars)
        base_vars.update(variables)
        variables = base_vars

        # filter requests
        requests = list(collection.get("requests") or [])
        if folder:
            folder_norm = str(folder).replace('\\', '/').strip().strip('/')
            if folder_norm:
                requests = [r for r in requests if str(r.get('rel_path') or '').replace('\\','/').startswith(folder_norm + '/') or str(r.get('rel_path') or '').replace('\\','/') == folder_norm]
        if selected:
            selected_set = set(selected)
            requests = [r for r in requests if r.get("rel_path") in selected_set or r.get("name") in selected_set]

        results = []
        counts = {"total": 0, "passed": 0, "failed": 0, "error": 0, "skipped": 0, "dry_run": 0}
        timeout = timeout_seconds or self.timeout_seconds

        request_auth_profiles = request_auth_profiles or {}
        for idx, req in enumerate(requests):
            counts["total"] += 1
            req_key = req.get("rel_path") or req.get("name") or ""
            mapped_profile = request_auth_profiles.get(req_key) or request_auth_profiles.get(req.get("name") or "")
            # run-level default applies only when explicitly provided
            effective_profile = mapped_profile or auth_profile_default
            result = self._run_request(
                req,
                variables=variables,
                collection_headers=coll_headers,
                collection_auth=coll_auth,
                collection_auth_mode=coll_auth_mode,
                timeout=timeout,
                auth_broker=auth_broker,
                auth_profile=effective_profile,
                auth_profile_env=auth_profile_env,
                collection_root=root,
                dry_run=dry_run,
                execute_js=execute_js,
            )
            results.append(result)
            status = result.get("status")
            if status in counts:
                counts[status] += 1
            # update vars from response? (Bruno post-response scripts can set vars; we don't execute scripts)
            if stop_on_fail and status in ("failed", "error"):
                # mark remaining as skipped
                for r2 in requests[idx + 1:]:
                    counts["total"] += 1
                    counts["skipped"] += 1
                    results.append({
                        "name": r2.get("name"),
                        "method": r2.get("method"),
                        "url": r2.get("url"),
                        "rel_path": r2.get("rel_path"),
                        "status": "skipped",
                        "reason": "stop_on_fail enabled",
                    })
                break

        duration_ms = (time.time() - started) * 1000
        report = {
            "ok": True,
            "dry_run": bool(dry_run),
            "collection": {
                "name": collection.get("name"),
                "path": collection.get("path"),
                "root": collection.get("root"),
            },
            "environment": {"name": env_name, "variables_count": len(variables), "info": env_info},
            "variables": {k: _safe_preview(v, 80) for k, v in variables.items()},
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "duration_ms": round(duration_ms, 2),
            "counts": counts,
            "results": results,
            "warnings": collection.get("warnings") or [],
        }
        return self._redact_known_secrets(report, variables, env_info)

    def _redact_known_secrets(self, report: Dict[str, Any], variables: Dict[str, Any], env_info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        # Best-effort: mask values of sensitive-named variables in the whole report.
        try:
            sensitive_parts = ("token", "password", "secret", "api_key", "apikey", "authorization", "credential", "private_key", "client_secret", "access_key")
            secret_values: List[str] = []
            def _is_sensitive_name(name: str) -> bool:
                n = (name or "").lower().strip()
                if not n:
                    return False
                # exact / common names
                if n in ("auth", "authorization", "token", "password", "secret", "apikey", "api_key", "key"):
                    return True
                return any(p in n for p in sensitive_parts)
            for k, v in (variables or {}).items():
                if _is_sensitive_name(k) and isinstance(v, str) and len(v) >= 4:
                    secret_values.append(v)
            # also check env_info
            info_vars = ((env_info or {}).get("variables") or {}) if isinstance(env_info, dict) else {}
            for k, v in info_vars.items():
                if _is_sensitive_name(k) and isinstance(v, str) and len(v) >= 4:
                    secret_values.append(v)

            # redact env_info vars by name
            if isinstance(env_info, dict) and isinstance(env_info.get("variables"), dict):
                env_info["variables"] = {k: ("***REDACTED***" if _is_sensitive_name(k) else v) for k, v in env_info["variables"].items()}
            if isinstance(report.get("variables"), dict):
                report["variables"] = {k: ("***REDACTED***" if _is_sensitive_name(k) else v) for k, v in report["variables"].items()}

            # dedupe, longest first
            secret_values = sorted(set(secret_values), key=len, reverse=True)
            if not secret_values:
                return report

            def _mask(obj):
                if isinstance(obj, str):
                    out = obj
                    for sv in secret_values:
                        out = out.replace(sv, "***REDACTED***")
                    return out
                if isinstance(obj, list):
                    return [_mask(x) for x in obj]
                if isinstance(obj, dict):
                    return {k: _mask(v) for k, v in obj.items()}
                return obj

            # Mask results (and top-level env info already handled by name, but values may appear elsewhere)
            report["results"] = _mask(report.get("results"))
            # also mask environment info values that might remain
            report["environment"] = _mask(report.get("environment"))
            report["variables"] = _mask(report.get("variables"))
            return report
        except Exception:
            return report

    def _run_request(
        self,
        req: Dict[str, Any],
        *,
        variables: Dict[str, Any],
        collection_headers: Dict[str, str],
        collection_auth: Dict[str, Any],
        collection_auth_mode: str,
        timeout: float,
        auth_broker: Any = None,
        auth_profile: Optional[str] = None,
        auth_profile_env: str = "default",
        collection_root: Optional[Path] = None,
        dry_run: bool = False,
        execute_js: bool = False,
    ) -> Dict[str, Any]:
        name = req.get("name")
        method = (req.get("method") or "GET").upper()
        url_raw = req.get("url") or ""
        js_active = bool(execute_js) and not dry_run  # preview never runs scripts
        js_notes: List[str] = []
        js_logs: List[str] = []
        js_pre_error: Optional[Dict[str, Any]] = None
        js_pre_url: Optional[str] = None
        js_pre_headers: Optional[Dict[str, str]] = None
        js_pre_method: Optional[str] = None
        js_pre_body: Any = None
        js_pre_body_changed = False

        # Best-effort pre-request script-lite (no JS runtime): can set vars/headers
        pre_script = (req.get("scripts") or {}).get("pre_request")
        pre_lite_result = None
        pre_lite_headers: Dict[str, str] = {}

        # Pre-request JS (sandboxed). Runs before URL/header resolution so its changes are used.
        if js_active and pre_script:
            js_ctx_url = _resolve_vars(url_raw, variables)
            js_ctx_headers = _merge_headers(
                _resolve_vars_in_keyed_dict(collection_headers, variables),
                _resolve_vars_in_keyed_dict(req.get("headers") or {}, variables),
            )
            js_ctx_body = _js_body_value(req.get("body"), req.get("body_type"), variables)
            pre_res = _js_run_phase("pre", pre_script, ctx={
                "vars": dict(variables),
                "req": {"url": js_ctx_url, "method": method, "headers": js_ctx_headers, "body": js_ctx_body, "name": name},
            })
            js_logs.extend(pre_res.get("logs") or [])
            _apply_js_vars(pre_res, variables)
            if not pre_res.get("ok"):
                js_pre_error = {"phase": "pre-request", "message": pre_res.get("error"), "line": pre_res.get("error_line")}
            else:
                jr = pre_res.get("req") or {}
                if jr.get("url") is not None and str(jr.get("url")) != js_ctx_url:
                    js_pre_url = str(jr.get("url"))
                if jr.get("headers") is not None and {str(k): str(v) for k, v in (jr.get("headers") or {}).items()} != {str(k): str(v) for k, v in js_ctx_headers.items()}:
                    js_pre_headers = {str(k): str(v) for k, v in (jr.get("headers") or {}).items()}
                if jr.get("method") and str(jr.get("method")).upper() != method:
                    js_pre_method = str(jr.get("method")).upper()
                if jr.get("body") != js_ctx_body:
                    js_pre_body_changed = True
                    js_pre_body = jr.get("body")
                js_notes.append("Pre-request script executed in JS sandbox.")
                js_notes.extend(f"Pre-request script: unsupported API not available in sandbox: {u}" for u in (pre_res.get("unsupported") or []))
        if pre_script and not js_active:
            pre_lite_result = apply_pre_request_script_lite(pre_script, variables=variables)
            for h in (pre_lite_result.get("applied_headers") or []):
                hname = h.get("name")
                hval = h.get("value")
                if hname:
                    pre_lite_headers[str(hname)] = str(hval if hval is not None else "")

        if js_pre_method:
            method = js_pre_method
        url = _resolve_vars(js_pre_url if js_pre_url is not None else url_raw, variables)
        url = _substitute_path_params(url, _resolve_vars_in_keyed_dict(req.get("path_params") or {}, variables))

        # headers: collection + request + pre-request-script-lite (request overrides collection; script-lite applies on top)
        if js_pre_headers is not None:
            headers = dict(js_pre_headers)  # JS saw the resolved collection+request headers and returned the final set
        else:
            headers = _merge_headers(
                _resolve_vars_in_keyed_dict(collection_headers, variables),
                _resolve_vars_in_keyed_dict(req.get("headers") or {}, variables),
                _resolve_vars_in_keyed_dict(pre_lite_headers, variables),
            )
        params = _resolve_vars_in_keyed_dict(req.get("params") or {}, variables)

        # auth
        req_auth = req.get("auth") or {}
        req_auth_mode = req.get("auth_mode") or "inherit"
        effective_auth = req_auth
        effective_auth_mode = req_auth_mode
        if req_auth_mode == "inherit" or (not req_auth and req_auth_mode == "inherit"):
            effective_auth = collection_auth
            effective_auth_mode = collection_auth_mode if collection_auth else "inherit"
        headers, params, httpx_auth, auth_note = _apply_auth(headers, params, effective_auth, effective_auth_mode, variables)
        cookies: Dict[str, str] = {}

        # Optional Auth Broker profile mapping (overrides Bruno auth for this request)
        auth_source = "bruno"
        mapped_profile_used = None
        if auth_profile:
            if auth_broker is None:
                auth_note = (auth_note + "; " if auth_note else "") + f"Auth Broker profile '{auth_profile}' requested but no broker was configured."
            else:
                try:
                    auth_result = auth_broker.get_auth(auth_profile, env=auth_profile_env)
                    # Broker auth overrides Bruno auth
                    for k, v in (auth_result.headers or {}).items():
                        headers[str(k)] = str(v)
                    for k, v in (auth_result.query or {}).items():
                        params[str(k)] = str(v)
                    for k, v in (auth_result.cookies or {}).items():
                        cookies[str(k)] = str(v)
                    httpx_auth = None  # broker provides explicit headers/cookies/query
                    auth_source = "auth_broker"
                    mapped_profile_used = auth_profile
                    auth_note = (auth_note + "; " if auth_note else "") + f"Auth injected via Auth Broker profile '{auth_profile}' (env={auth_profile_env})."
                except Exception as e:
                    auth_note = (auth_note + "; " if auth_note else "") + f"Auth Broker profile '{auth_profile}' failed: {e}" 

        # body
        body = req.get("body")
        body_type = req.get("body_type")
        if js_pre_body_changed:
            if isinstance(js_pre_body, (dict, list)):
                body = json.dumps(js_pre_body)
                body_type = "json"
            else:
                body = None if js_pre_body is None else str(js_pre_body)
        body_graphql_vars = req.get("body_graphql_vars")
        json_body, form_data, body_note = _parse_body(body, body_type, variables)
        content_body = None
        multipart_files = None  # list of (field, (filename, fileobj)) for httpx

        bt = (body_type or "").lower()
        if bt in ("graphql", "graphql:vars"):
            # Build GraphQL JSON envelope {query, variables}
            query_text = _resolve_vars(body, variables) if isinstance(body, str) else (body or "")
            gql_payload: Dict[str, Any] = {"query": query_text if isinstance(query_text, str) else str(query_text or "")}
            if body_graphql_vars:
                vars_text = _resolve_vars(body_graphql_vars, variables) if isinstance(body_graphql_vars, str) else body_graphql_vars
                if isinstance(vars_text, str):
                    try:
                        gql_payload["variables"] = json.loads(vars_text)
                    except Exception:
                        # send as raw string if not JSON
                        body_note = (body_note + "; " if body_note else "") + "GraphQL variables were not valid JSON; sent as raw string."
                        gql_payload["variables"] = vars_text
                elif isinstance(vars_text, dict):
                    gql_payload["variables"] = vars_text
            json_body = gql_payload
            form_data = None
            content_body = None
        elif bt == "multipart-form" and isinstance(req.get("body_form") or body, dict):
            # multipart with possible file references (@path or @file(path))
            src = req.get("body_form") or (body if isinstance(body, dict) else {})
            data_fields: Dict[str, str] = {}
            file_fields = []
            for k, v in (src or {}).items():
                if k.startswith("~"):
                    continue
                key = _resolve_vars(str(k), variables)
                val = _resolve_vars(str(v), variables)
                file_path = _extract_file_ref(val)
                if file_path:
                    resolved_path = _resolve_file_path(file_path, collection_root)
                    if resolved_path and resolved_path.exists() and resolved_path.is_file():
                        if dry_run:
                            # Do not open files during preview; record metadata only.
                            file_fields.append((key, {"filename": resolved_path.name, "path": str(resolved_path), "size_bytes": resolved_path.stat().st_size}))
                        else:
                            fh = open(resolved_path, "rb")
                            file_fields.append((key, (resolved_path.name, fh)))
                    else:
                        # keep as data field but note
                        data_fields[key] = val
                        body_note = (body_note + "; " if body_note else "") + f"Multipart file not found for '{key}': {file_path}"
                else:
                    data_fields[key] = val
            form_data = data_fields if data_fields else None
            multipart_files = file_fields if file_fields else None
            json_body = None
        elif body is not None and json_body is None and form_data is None and isinstance(body, str):
            resolved = _resolve_vars(body, variables)
            # if parser said json but parse failed, body_note set; send as content
            if bt == "json":
                # try parse
                try:
                    json_body = json.loads(resolved)
                except Exception:
                    content_body = resolved
            else:
                content_body = resolved

        # warnings
        notes = []
        if auth_note:
            notes.append(auth_note)
        if body_note:
            notes.append(body_note)
        if pre_lite_result:
            av = pre_lite_result.get("applied_vars") or []
            ah = pre_lite_result.get("applied_headers") or []
            un = pre_lite_result.get("unsupported_count") or 0
            if av or ah:
                parts = []
                if av:
                    parts.append(f"vars:{len(av)}")
                if ah:
                    parts.append(f"headers:{len(ah)}")
                notes.append("Pre-request script-lite applied (" + ", ".join(parts) + "). No JS runtime.")
            if un:
                notes.append(f"Pre-request script-lite: {un} unsupported line(s) not executed.")
            if not av and not ah and not un:
                # had a script block but nothing recognized
                notes.append("Pre-request script present but not executed (no JS runtime); no supported script-lite patterns found.")
        elif (req.get("scripts") or {}).get("pre_request") and not js_active:
            notes.append("Pre-request script present but not executed in MVP.")
        if req.get("has_assertions"):
            notes.append("Bru assertions evaluated (MVP).")

        notes.extend(js_notes)
        if execute_js and dry_run and ((req.get("scripts") or {}).get("pre_request") or (req.get("scripts") or {}).get("post_response") or req.get("tests")):
            notes.append("JS scripts are not executed in preview (dry-run).")

        # Do not send secrets in logs; but we need to make request
        # Prepare request
        started = time.time()
        result: Dict[str, Any] = {
            "name": name,
            "method": method,
            "url": self.redactor.redact_text(str(url)),
            "rel_path": req.get("rel_path"),
            "source_path": req.get("source_path"),
            "status": "error",
            "http_status": None,
            "duration_ms": None,
            "notes": notes,
            "auth_source": auth_source,
            "auth_profile": mapped_profile_used,
        }

        if js_pre_error:
            # a failing pre-request script stops the request (Bruno semantics); nothing is sent
            result["status"] = "failed"
            result["error"] = f"pre-request script error: {js_pre_error.get('message')}" + (f" (line {js_pre_error.get('line')})" if js_pre_error.get("line") else "")
            if js_logs:
                result["script_logs"] = js_logs[:50]
            return result

        if not url:
            result["error"] = "Missing URL"
            return result

        # Dry-run / preview: resolve everything but do NOT send HTTP request.
        if dry_run:
            preview_body = json_body if json_body is not None else (form_data if form_data is not None else (content_body[:2000] if isinstance(content_body, str) else content_body))
            preview_files = None
            if multipart_files is not None:
                preview_files = []
                for fentry in multipart_files:
                    try:
                        fname = fentry[0]
                        fval = fentry[1]
                        if isinstance(fval, dict):
                            preview_files.append({"field": fname, **fval})
                        elif isinstance(fval, (list, tuple)) and len(fval) >= 2:
                            # (filename, fileobj/metadata)
                            fn = fval[0]
                            meta = fval[1]
                            if isinstance(meta, dict):
                                preview_files.append({"field": fname, "filename": fn, **meta})
                            else:
                                preview_files.append({"field": fname, "filename": fn})
                        else:
                            preview_files.append({"field": fname, "filename": str(fval)})
                    except Exception:
                        preview_files.append({"field": str(fentry)})
            result["status"] = "dry_run"
            result["duration_ms"] = round((time.time() - started) * 1000, 2)
            result["request"] = {
                "url": self.redactor.redact_text(str(url)),
                "method": method,
                "headers": self.redactor.redact_headers({k: str(v) for k, v in headers.items()}),
                "params": self.redactor.redact_query({k: str(v) for k, v in params.items()}),
                "cookies": self.redactor.redact_headers({k: str(v) for k, v in cookies.items()}) if cookies else {},
                "body_mode": req.get("body_mode"),
                "body_type": req.get("body_type"),
                "body": self.redactor.redact_body(preview_body),
                "files": preview_files,
            }
            notes.append("Dry run: request was resolved/previewed but not sent.")
            if req.get("has_scripts") or req.get("has_tests") or req.get("has_assertions"):
                notes.append("Post-response scripts/tests/assertions are not evaluated in dry-run (no response). ")
            return result

        try:
            req_kwargs: Dict[str, Any] = {
                "method": method,
                "url": url,
                "headers": headers,
                "params": params,
                "timeout": timeout,
            }
            if cookies:
                req_kwargs["cookies"] = cookies
            if httpx_auth:
                req_kwargs["auth"] = tuple(httpx_auth)
            if multipart_files is not None:
                if form_data is not None:
                    req_kwargs["data"] = form_data
                req_kwargs["files"] = multipart_files
            elif form_data is not None:
                req_kwargs["data"] = form_data
            elif json_body is not None:
                req_kwargs["json"] = json_body
            elif content_body is not None:
                req_kwargs["content"] = content_body.encode("utf-8") if isinstance(content_body, str) else content_body
                # set content-type if not present
                if "content-type" not in {k.lower() for k in headers}:
                    bt2 = (body_type or "").lower()
                    if bt2 == "xml":
                        headers["Content-Type"] = "application/xml"
                    elif bt2 == "graphql":
                        headers["Content-Type"] = "application/json"
                    else:
                        headers.setdefault("Content-Type", "text/plain")

            with httpx.Client(follow_redirects=True) as client:
                resp = client.request(**req_kwargs)

            duration_ms = (time.time() - started) * 1000
            result["duration_ms"] = round(duration_ms, 2)
            result["http_status"] = resp.status_code

            # parse response body
            resp_json = None
            resp_text = None
            try:
                resp_json = resp.json()
            except Exception:
                resp_text = resp.text

            # extract post-response vars (declarative, no JS)
            extracted_vars: Dict[str, Any] = {}
            post_vars = req.get("vars_post_response") or {}
            if isinstance(post_vars, dict):
                for vk, vexpr in post_vars.items():
                    if not vk:
                        continue
                    try:
                        if isinstance(vexpr, str) and vexpr.strip().startswith("res."):
                            extracted_vars[vk] = _resolve_assert_expr(vexpr.strip(), resp, resp_json)
                        else:
                            # literal (may contain {{vars}})
                            extracted_vars[vk] = _resolve_vars(vexpr, variables)
                    except Exception:
                        extracted_vars[vk] = None
                # update runtime variables for subsequent requests
                for vk, vv in extracted_vars.items():
                    if vv is not None:
                        variables[vk] = vv

            # Post-response + tests JS (sandboxed). Declarative vars were applied above.
            post_script = (req.get("scripts") or {}).get("post_response")
            tests_script = req.get("tests")
            js_post_assertions: List[Dict[str, Any]] = []
            if js_active and (post_script or tests_script):
                ctx_res = {
                    "status": resp.status_code,
                    "statusText": getattr(resp, "reason_phrase", "") or "",
                    "headers": {str(k): str(v) for k, v in list(resp.headers.items())[:80]},
                    "body": resp_json if resp_json is not None else (resp_text[:200000] if resp_text else None),
                    "responseTime": round(duration_ms, 2),
                }
                ctx_req = {"url": url, "method": method, "headers": dict(headers), "body": None, "name": name}
                if post_script:
                    post_res = _js_run_phase("post", post_script, ctx={"vars": dict(variables), "res": ctx_res, "req": ctx_req})
                    js_logs.extend(post_res.get("logs") or [])
                    _apply_js_vars(post_res, variables, extracted_vars)
                    js_post_assertions.extend(_js_tests_to_assertions(post_res, "post-response"))
                    js_notes.extend(f"Post-response script: unsupported API not available in sandbox: {u}" for u in (post_res.get("unsupported") or []))
                if tests_script:
                    tests_res = _js_run_phase("tests", tests_script, ctx={"vars": dict(variables), "res": ctx_res, "req": ctx_req})
                    js_logs.extend(tests_res.get("logs") or [])
                    _apply_js_vars(tests_res, variables, extracted_vars)
                    js_post_assertions.extend(_js_tests_to_assertions(tests_res, "tests"))
                    js_notes.extend(f"Tests: unsupported API not available in sandbox: {u}" for u in (tests_res.get("unsupported") or []))
                js_notes.append(f"Post-response/tests executed in JS sandbox ({len(js_post_assertions)} check(s)).")

            # Best-effort post-response script-lite (no JS runtime); skipped when JS runs
            post_lite_result = None
            if post_script and not js_active:
                post_lite_result = apply_post_response_script_lite(post_script, variables=variables, resp=resp, resp_json=resp_json)
                for k, v in (post_lite_result.get("extracted_vars") or {}).items():
                    extracted_vars[k] = v
                    if v is not None:
                        variables[k] = v

            # Best-effort tests-block script-lite (no JS runtime) - parse simple expect() checks
            tests_lite_result = None
            if tests_script and not js_active:
                tests_lite_result = apply_post_response_script_lite(tests_script, variables=variables, resp=resp, resp_json=resp_json)
                for k, v in (tests_lite_result.get("extracted_vars") or {}).items():
                    extracted_vars[k] = v
                    if v is not None:
                        variables[k] = v

            # evaluate assertions if present
            assertion_results = []
            if req.get("assertions"):
                assertion_results = _eval_simple_assertions(req.get("assertions") or [], resp, resp_json)

            if js_post_assertions:
                assertion_results.extend(js_post_assertions)

            # append script-lite test results (from post-response script and tests block)
            script_lite_tests = []
            for lr in (post_lite_result, tests_lite_result):
                if lr:
                    script_lite_tests.extend(lr.get("tests") or [])
            if script_lite_tests:
                assertion_results.extend(script_lite_tests)

            # notes for script-lite
            if post_lite_result:
                av = post_lite_result.get("applied_vars") or []
                tr = post_lite_result.get("tests") or []
                un = post_lite_result.get("unsupported_count") or 0
                parts = []
                if av: parts.append(f"vars:{len(av)}")
                if tr: parts.append(f"tests:{len(tr)}")
                if parts:
                    notes.append("Post-response script-lite applied (" + ", ".join(parts) + "). No JS runtime.")
                if un:
                    notes.append(f"Post-response script-lite: {un} unsupported line(s) not executed.")
                if not parts and not un:
                    notes.append("Post-response script present but not executed (no JS runtime); no supported script-lite patterns found.")
            elif req.get("has_scripts") and (req.get("scripts") or {}).get("post_response") and not js_active:
                notes.append("Post-response script present but not executed in MVP.")

            if tests_lite_result:
                av = tests_lite_result.get("applied_vars") or []
                tr = tests_lite_result.get("tests") or []
                un = tests_lite_result.get("unsupported_count") or 0
                parts = []
                if av: parts.append(f"vars:{len(av)}")
                if tr: parts.append(f"tests:{len(tr)}")
                if parts:
                    notes.append("Tests script-lite applied (" + ", ".join(parts) + "). No JS runtime.")
                if un:
                    notes.append(f"Tests script-lite: {un} unsupported line(s) not executed.")
                if not parts and not un:
                    notes.append("Bruno 'tests' script present but not executed (no JS runtime); no supported script-lite patterns found.")
            elif req.get("has_tests") and not js_active:
                notes.append("Bruno 'tests' script present but not executed in MVP.")

            # determine pass/fail
            passed = 200 <= resp.status_code < 400
            if assertion_results:
                passed = passed and all(a.get("passed") for a in assertion_results)
            # if there are explicit tests/scripts but no assertions, we can't determine - treat as pass if 2xx
            if (req.get("has_tests") or req.get("has_scripts")) and not assertion_results:
                # keep http-status-based pass but note
                pass

            result["status"] = "passed" if passed else "failed"
            result["assertions"] = assertion_results
            if js_logs:
                result["script_logs"] = js_logs[:50]
            result["extracted_vars"] = {k: ("***REDACTED***" if self.redactor._is_sensitive_name(k) else _safe_preview(v, 200)) for k, v in (extracted_vars or {}).items()}
            if extracted_vars:
                notes.append(f"Extracted post-response vars: {', '.join(extracted_vars.keys())}")
            resp_bytes = resp.content or b""
            result["response"] = {
                "status": resp.status_code,
                "status_text": getattr(resp, 'reason_phrase', '') or '',
                "headers": self.redactor.redact_headers({k: str(v) for k, v in list(resp.headers.items())[:40]}),
                "body": self.redactor.redact_body(resp_json if resp_json is not None else (resp_text[:4000] if resp_text else None)),
                "truncated": bool(resp_text and len(resp_text) > 4000),
                "size_bytes": len(resp_bytes),
                "content_type": resp.headers.get('content-type'),
                "time_ms": round(duration_ms, 2),
            }
            # Redact request info that goes to report
            result["request"] = {
                "headers": self.redactor.redact_headers({k: str(v) for k, v in headers.items()}),
                "params": self.redactor.redact_query({k: str(v) for k, v in params.items()}),
                "cookies": self.redactor.redact_headers({k: str(v) for k, v in cookies.items()}) if cookies else {},
                "body_mode": req.get("body_mode"),
                "body_type": req.get("body_type"),
                "body": self.redactor.redact_body(json_body if json_body is not None else (form_data if form_data is not None else (content_body[:2000] if isinstance(content_body, str) else content_body))),
            }

        except httpx.TimeoutException as e:
            result["duration_ms"] = round((time.time() - started) * 1000, 2)
            result["status"] = "error"
            result["error"] = f"Timeout after {timeout}s"
        except httpx.RequestError as e:
            result["duration_ms"] = round((time.time() - started) * 1000, 2)
            result["status"] = "error"
            result["error"] = f"Request error: {e.__class__.__name__}: {e}"
        except Exception as e:
            result["duration_ms"] = round((time.time() - started) * 1000, 2)
            result["status"] = "error"
            result["error"] = f"{e.__class__.__name__}: {e}"
        finally:
            for _fentry in (multipart_files or []):
                try:
                    fv = _fentry[1] if isinstance(_fentry, (list, tuple)) and len(_fentry) > 1 else None
                    if isinstance(fv, tuple) and len(fv) >= 2 and hasattr(fv[1], "close"):
                        fv[1].close()
                    elif hasattr(fv, "close"):
                        fv.close()
                except Exception:
                    pass

        return result
