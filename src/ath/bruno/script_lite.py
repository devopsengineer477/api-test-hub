from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple


# -----------------------------
# Safe "script-lite" (no JS runtime)
# -----------------------------
# Best-effort parser for common Bruno script patterns. This does NOT execute JS.
# It recognizes a small, explicit set of patterns and returns declarative actions.
# Anything not recognized is reported as unsupported (not executed).

_STRING = r"""(?P<q>['"`])(?P<s>(?:\\.|(?!\1).)*)\1"""


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"', "`"):
        inner = s[1:-1]
        # minimal unescape
        inner = inner.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r")
        inner = inner.replace("\\'", "'").replace('\\"', '"').replace("\\`", "`").replace("\\\\", "\\")
        return inner
    return s


def _parse_js_literal(token: str) -> Tuple[bool, Any]:
    t = token.strip()
    if not t:
        return False, None
    if (t[0] in ('"', "'")) and t[-1] == t[0]:
        return True, _unquote(t)
    # template literal without interpolation -> plain string
    if t[0] == "`" and t[-1] == "`" and "${" not in t:
        return True, _unquote(t)
    low = t.lower()
    if low == "true":
        return True, True
    if low == "false":
        return True, False
    if low in ("null", "undefined", "nil", "none"):
        return True, None
    # number
    if re.fullmatch(r"-?\d+(?:\.\d+)?", t):
        try:
            if "." in t:
                return True, float(t)
            return True, int(t)
        except Exception:
            return False, None
    # JSON object/array literal (best-effort)
    if (t.startswith("{") and t.endswith("}")) or (t.startswith("[") and t.endswith("]")):
        try:
            return True, json.loads(t)
        except Exception:
            return False, None
    return False, None


def _strip_js_comments(script: str) -> str:
    # remove /* */ and // comments (best-effort, not a JS parser)
    out = []
    i = 0
    n = len(script)
    in_str = None
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if in_str:
            out.append(ch)
            if ch == "\\":
                if i + 1 < n:
                    out.append(script[i + 1])
                    i += 2
                    continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            # line comment
            i += 2
            while i < n and script[i] not in "\n\r":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (script[i] == "*" and script[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _split_args(arg_str: str) -> List[str]:
    args = []
    cur = []
    depth = 0
    in_str = None
    esc = False
    for ch in arg_str:
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            cur.append(ch)
            continue
        if ch in "([{":
            depth += 1
            cur.append(ch)
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch)
            continue
        if ch == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        args.append(tail)
    return args


def _normalize_expr(expr: str) -> str:
    """Normalize common Bruno JS access patterns to our res.* expression form."""
    e = expr.strip().rstrip(";").strip()
    # unwrap simple await
    if e.startswith("await "):
        e = e[6:].strip()
    # unwrap outer parens if they wrap the whole expression
    for _ in range(2):
        if e.startswith("(") and e.endswith(")"):
            inner = e[1:-1].strip()
            depth = 0
            ok = True
            in_str = None
            esc = False
            for ch in inner:
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == in_str:
                        in_str = None
                    continue
                if ch in ('"', "'", '`'):
                    in_str = ch
                    continue
                if ch == '(':
                    depth += 1
                elif ch == ')':
                    depth -= 1
                    if depth < 0:
                        ok = False
                        break
            if ok and depth == 0:
                e = inner
                continue
        break

    # bru.getVar/getEnvVar/process.env (whole expression)
    m = re.fullmatch(r"""bru\.(?:getVar|getEnvVar)\(\s*(['"`])(.+?)\1\s*\)""", e)
    if m:
        return "{{" + m.group(2) + "}}"
    m = re.fullmatch(r"""bru\.getProcessEnv\(\s*(['"`])(.+?)\1\s*\)""", e)
    if m:
        return "{{process.env." + m.group(2) + "}}"
    m = re.fullmatch(r"""process\.env\.([A-Za-z_][A-Za-z0-9_]*)""", e)
    if m:
        return "{{process.env." + m.group(1) + "}}"

    # inline bru.getVar/getEnvVar/process.env inside larger expressions
    e = re.sub(r"""bru\.(?:getVar|getEnvVar)\(\s*(['"`])(.+?)\1\s*\)""", lambda m: "{{" + m.group(2) + "}}", e)
    e = re.sub(r"""bru\.getProcessEnv\(\s*(['"`])(.+?)\1\s*\)""", lambda m: "{{process.env." + m.group(2) + "}}", e)

    # response accessors
    replacements = [
        (r"""res\.getStatus\(\s*\)""", "res.status"),
        (r"""res\.statusCode\b""", "res.status"),
        (r"""res\.status\b""", "res.status"),
        (r"""res\.getBody\(\s*\)""", "res.body"),
        (r"""res\.body\b""", "res.body"),
        (r"""res\.getResponseTime\(\s*\)""", "res.responseTime"),
        (r"""res\.responseTime\b""", "res.responseTime"),
    ]
    for pat, rep in replacements:
        e = re.sub(pat, rep, e)

    # res.getHeader("X")
    def _hdr_repl(m):
        return "res.headers." + m.group(2)
    e = re.sub(r"""res\.getHeader\(\s*(['"`])(.+?)\1\s*\)""", _hdr_repl, e)

    # res.headers['x'] / res.headers["x"]
    def _hdr_bracket(m):
        return "res.headers." + m.group(2)
    e = re.sub(r"""res\.headers\s*\[\s*(['"`])(.+?)\1\s*\]""", _hdr_bracket, e)

    # res.body['foo'] / res.body["foo"] -> res.body.foo
    def _body_bracket(m):
        key = m.group(2)
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key):
            return ".{}".format(key)
        return "['{}']".format(key.replace("'", "\\'"))
    e = re.sub(r"""\[\s*(['"`])(.+?)\1\s*\]""", _body_bracket, e)

    # res.getBody()?.foo style optional chaining -> dot
    e = e.replace("?.", ".")
    # cleanup parens introduced by assignment inlining
    e = e.replace("(res.body)", "res.body").replace("(res.status)", "res.status").replace("(res.responseTime)", "res.responseTime")
    e = re.sub(r'^\((res\.[A-Za-z0-9_.\[\]]+)\)$', r'\1', e)
    return e


def _js_falsy(v: Any) -> bool:
    """JavaScript truthiness for the values script-lite can produce."""
    return v is None or v is False or v == "" or (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


def _resolve_lite_expr(expr: str, *, variables: Dict[str, Any], resp=None, resp_json: Any = None) -> Any:
    """Resolve a normalized expression/literal for script-lite."""
    e = expr.strip().rstrip(";").strip()
    if not e:
        return None

    # template literal with ${...}
    if e.startswith("`") and e.endswith("`") and "${" in e:
        inner = e[1:-1]
        def _tpl_repl(m):
            expr_inner = m.group(1).strip()
            val = _resolve_lite_expr(expr_inner, variables=variables, resp=resp, resp_json=resp_json)
            if isinstance(val, _Unresolved):
                return m.group(0)
            return "" if val is None else str(val)
        # allow {{var}} inside ${...}
        return re.sub(r"\$\{((?:\{\{[^{}]*\}\}|[^{}])+)\}", _tpl_repl, inner)

    # literal
    is_lit, lit = _parse_js_literal(e)
    if is_lit:
        return lit

    # default operators: `a || "x"` (falls back on any falsy value) and `a ?? "x"` (only on null/undefined).
    # Unsupported before: `res.body.x || ""` was read as a path and silently resolved to null.
    for op in ("??", "||"):
        parts = _split_top_level(e, op)
        if len(parts) > 1:
            for i, part in enumerate(parts):
                v = _resolve_lite_expr(part.strip(), variables=variables, resp=resp, resp_json=resp_json)
                if isinstance(v, _Unresolved):
                    return v
                if i == len(parts) - 1:
                    return v
                if op == "??" and v is not None:
                    return v
                if op == "||" and not _js_falsy(v):
                    return v
            break

    # simple string concat: "Bearer " + bru.getVar("token") / {{token}}
    if "+" in e:
        parts = _split_args(e.replace(",", "，"))  # not used; just avoid split
        # manual split on + at top level
        parts = _split_top_level(e, "+")
        if len(parts) > 1:
            vals = []
            ok = True
            for p in parts:
                v = _resolve_lite_expr(p.strip(), variables=variables, resp=resp, resp_json=resp_json)
                # If unresolved identifier, bail
                if isinstance(v, _Unresolved):
                    ok = False
                    break
                vals.append("" if v is None else str(v))
            if ok:
                return "".join(vals)

    norm = _normalize_expr(e)

    # {{var}} direct
    m = re.fullmatch(r"\{\{\s*([^}]+?)\s*\}\}", norm)
    if m:
        key = m.group(1).strip()
        if key.startswith("process.env."):
            import os
            return os.environ.get(key[len("process.env."):])
        return variables.get(key)

    # res.* expression
    if norm.startswith("res."):
        return _resolve_res_expr(norm, resp=resp, resp_json=resp_json)

    # plain variable name (from simple JS const assignments)
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", norm):
        if norm in variables:
            return variables.get(norm)
        return _Unresolved(norm)

    # template containing {{}} - resolve {{var}} only
    if "{{" in norm:
        def repl(m):
            key = m.group(1).strip()
            if key.startswith("process.env."):
                import os
                return os.environ.get(key[len("process.env."):], m.group(0))
            val = variables.get(key)
            return m.group(0) if val is None else str(val)
        return re.sub(r"\{\{\s*([^}]+?)\s*\}\}", repl, norm)

    return _Unresolved(norm)


class _Unresolved:
    def __init__(self, expr: str):
        self.expr = expr
    def __repr__(self):
        return f"<unresolved:{self.expr}>"


def _split_top_level(s: str, sep: str) -> List[str]:
    parts = []
    cur = []
    depth = 0
    in_str = None
    esc = False
    i = 0
    while i < len(s):
        ch = s[i]
        if in_str:
            cur.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
            cur.append(ch)
            i += 1
            continue
        if ch in "([{":
            depth += 1
            cur.append(ch); i += 1; continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            cur.append(ch); i += 1; continue
        if depth == 0 and s.startswith(sep, i):
            parts.append("".join(cur))
            cur = []
            i += len(sep)
            continue
        cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


def _resolve_res_expr(expr: str, *, resp=None, resp_json: Any = None) -> Any:
    # Minimal resolver compatible with runner._resolve_assert_expr / _json_path_get behavior.
    if resp is None:
        return None
    if expr == "res.status":
        return getattr(resp, "status_code", None)
    if expr == "res.responseTime":
        return None
    if expr == "res.body":
        return resp_json if resp_json is not None else getattr(resp, "text", None)
    if expr.startswith("res.headers."):
        name = expr[len("res.headers."):]
        headers = getattr(resp, "headers", {}) or {}
        # try exact, then case-insensitive
        if name in headers:
            return headers.get(name)
        for k, v in headers.items():
            if str(k).lower() == name.lower():
                return v
        return None
    if expr.startswith("res.body."):
        path = expr[len("res.body."):]
        return _json_path_get(resp_json, path)
    return None


def _json_path_get(data: Any, path: str) -> Any:
    # small dot/bracket path resolver (same spirit as runner)
    cur = data
    tokens: List[Any] = []
    for part in path.split("."):
        if part == "":
            continue
        m = re.match(r"^([A-Za-z0-9_-]+)(\[(\d+)\])?$", part)
        if m:
            tokens.append(m.group(1))
            if m.group(3) is not None:
                tokens.append(int(m.group(3)))
        else:
            m2 = re.match(r"^\[(\d+)\]$", part)
            if m2:
                tokens.append(int(m2.group(1)))
            else:
                # maybe name[0][1]
                m3 = re.match(r"^([A-Za-z0-9_-]+)((\[\d+\])+)$", part)
                if m3:
                    tokens.append(m3.group(1))
                    for num in re.findall(r"\[(\d+)\]", m3.group(2)):
                        tokens.append(int(num))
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
                if tok in cur:
                    cur = cur[tok]
                else:
                    # case-insensitive fallback
                    found = None
                    for k in cur.keys():
                        if str(k).lower() == str(tok).lower():
                            found = k
                            break
                    if found is None:
                        return None
                    cur = cur[found]
            else:
                return None
    return cur


def _inline_assignments(expr: str, assignments: Dict[str, str]) -> str:
    e = expr.strip()
    if not assignments:
        return e
    if e in assignments:
        return assignments[e]
    # Replace identifiers outside string literals (best-effort).
    parts = re.split(r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)""", e)
    def repl(m):
        name = m.group(0)
        # don't replace JS keywords/common globals
        if name in {"true", "false", "null", "undefined", "const", "let", "var", "function", "return", "if", "else", "new"}:
            return name
        if name in assignments:
            return "(" + assignments[name] + ")"
        return name
    for i in range(len(parts)):
        if i % 2 == 0:
            parts[i] = re.sub(r'\b([A-Za-z_$][A-Za-z0-9_$]*)\b', repl, parts[i])
        else:
            # inside string literal - only touch ${...} inside backtick templates
            part = parts[i]
            if part.startswith("`") and "${" in part:
                def repl_tpl(m):
                    inner = m.group(1)
                    inner2 = re.sub(r'\b([A-Za-z_$][A-Za-z0-9_$]*)\b', repl, inner)
                    return "${" + inner2 + "}"
                part = re.sub(r"\$\{([^}]+)\}", repl_tpl, part)
                parts[i] = part
    return "".join(parts)


def parse_script_lite(script: Optional[str], *, phase: str) -> Dict[str, Any]:
    """Parse common Bruno script patterns. No JS execution.

    Returns:
      {
        "set_vars": [{"name": str, "expr": str, "value_source": str}],
        "set_headers": [{"name": str, "value_expr": str}],  # pre-request
        "tests": [{"expr": str, "operator": str, "value": Any, "raw": str}],  # post-response
        "notes": [str],
        "unsupported_lines": [str],
      }
    """
    result = {"set_vars": [], "set_headers": [], "tests": [], "notes": [], "unsupported_lines": []}
    if not script or not str(script).strip():
        return result
    cleaned = _strip_js_comments(str(script))
    lines = [ln.strip() for ln in cleaned.splitlines()]
    lines = [ln for ln in lines if ln]

    # Track simple JS assignments: const/let/var name = expr;
    assignments: Dict[str, str] = {}

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        # skip braces / function wrappers that are just structural
        if line in ("{", "}", "});", "})();", "(function(){", "(() => {"):
            continue

        # Simple assignment
        m = re.match(r"""^(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(.+?);\s*$""", line)
        if m:
            assignments[m.group(1)] = m.group(2).strip()
            continue
        # assignment without trailing semicolon
        m = re.match(r"""^(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(.+)$""", line)
        if m and not m.group(2).strip().endswith("{"):
            assignments[m.group(1)] = m.group(2).strip().rstrip(";")
            continue

        # bru.setVar / bru.setEnvVar
        m = re.match(r"""^bru\.(setVar|setEnvVar)\(\s*(.+)\s*\)\s*;?\s*$""", line)
        if m:
            args = _split_args(m.group(2))
            if len(args) >= 2:
                name_arg, value_arg = args[0], args[1]
                ok_name, name = _parse_js_literal(name_arg)
                if not ok_name or not isinstance(name, str):
                    result["unsupported_lines"].append(line)
                    continue
                expr = value_arg.strip()
                # resolve alias / inline simple assignments
                expr = _inline_assignments(expr, assignments)
                norm = _normalize_expr(expr)
                result["set_vars"].append({"name": name, "expr": norm, "raw_expr": value_arg.strip(), "value_source": "script-lite"})
                continue
            result["unsupported_lines"].append(line)
            continue

        # req.setHeader / bru.request.setHeader (pre-request)
        m = re.match(r"""^(?:req|bru\.request)\.setHeader\(\s*(.+)\s*\)\s*;?\s*$""", line)
        if m and phase == "pre":
            args = _split_args(m.group(1))
            if len(args) >= 2:
                ok_h, hname = _parse_js_literal(args[0])
                if ok_h and isinstance(hname, str):
                    expr = args[1].strip()
                    expr = _inline_assignments(expr, assignments)
                    result["set_headers"].append({"name": hname, "expr": _normalize_expr(expr), "raw_expr": args[1].strip()})
                    continue
            result["unsupported_lines"].append(line)
            continue

        # req.setUrl(...) not supported but note
        m = re.match(r"""^(?:req|bru\.request)\.setUrl\(""", line)
        if m:
            result["unsupported_lines"].append(line)
            continue

        # Simple chai-style tests (best-effort)
        # expect(res.getStatus()).to.equal(200)
        # expect(res.getBody().foo).to.eql("bar")
        test = _parse_simple_expect(_inline_assignments(line, assignments), raw_line=line)
        if test:
            result["tests"].append(test)
            continue

        # Bruno test wrapper: test("name", function() { ... }) - try to extract inner expect(...)
        m = re.match(r"""^test\(\s*.+?,\s*(?:function\s*\(\s*\)|\(\s*\)\s*=>)\s*\{(.+)\}\s*\)\s*;?\s*$""", line)
        if m:
            inner = m.group(1).strip()
            inner_parts = [p.strip() for p in re.split(r";\s*", inner) if p.strip()]
            any_found = False
            for p in inner_parts:
                t2 = _parse_simple_expect(_inline_assignments(p, assignments), raw_line=p)
                if t2:
                    result["tests"].append(t2)
                    any_found = True
                else:
                    # ignore empty
                    pass
            if any_found:
                continue
            # fall through as unsupported

        # Ignore console.log / comments remnants
        if line.startswith("console.") or line.startswith("//"):
            continue

        # Ignore test/describe wrappers (we extract inner expect() lines separately)
        if re.match(r'^(?:test|describe|it)\s*\(', line) and not _parse_simple_expect(line):
            # wrapper opener like: test("name", function() {  - not an assertion itself
            continue

        # Recognizable but unsupported patterns
        if any(tok in line for tok in ("bru.", "req.", "res.", "expect(", "test(")):
            result["unsupported_lines"].append(line)

    # Deduplicate notes
    return result


def _parse_simple_expect(line: str, raw_line: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Parse a very small subset of chai-style expect assertions."""
    s = line.strip().rstrip(";").strip()
    raw = raw_line or line
    # expect(<expr>).to.equal(<val>)
    patterns = [
        (r"""^expect\((.+)\)\.to\.(?:equal|eql)\((.+)\)$""", "eq"),
        (r"""^expect\((.+)\)\.to\.not\.(?:equal|eql)\((.+)\)$""", "neq"),
        (r"""^expect\((.+)\)\.to\.contain\((.+)\)$""", "contains"),
        (r"""^expect\((.+)\)\.to\.include\((.+)\)$""", "contains"),
        (r"""^expect\((.+)\)\.to\.be\.above\((.+)\)$""", "gt"),
        (r"""^expect\((.+)\)\.to\.be\.below\((.+)\)$""", "lt"),
        (r"""^expect\((.+)\)\.to\.be\.at\.least\((.+)\)$""", "gte"),
        (r"""^expect\((.+)\)\.to\.be\.at\.most\((.+)\)$""", "lte"),
        (r"""^expect\((.+)\)\.to\.have\.lengthOf\((.+)\)$""", "length"),
    ]
    for pat, op in patterns:
        m = re.match(pat, s)
        if m:
            left = _normalize_expr(m.group(1).strip())
            right_raw = m.group(2).strip()
            is_lit, right = _parse_js_literal(right_raw)
            if not is_lit:
                # could be a variable ref; keep as raw string
                right = right_raw
            return {"expr": left, "operator": op, "value": right, "raw": raw, "source": "script-lite"}

    # boolean/null/undefined property assertions
    bool_patterns = [
        (r"""^expect\((.+)\)\.to\.be\.true$""", "eq", True),
        (r"""^expect\((.+)\)\.to\.be\.false$""", "eq", False),
        (r"""^expect\((.+)\)\.to\.be\.null$""", "isnull", None),
        (r"""^expect\((.+)\)\.to\.be\.undefined$""", "isundefined", None),
        (r"""^expect\((.+)\)\.to\.exist$""", "isdefined", None),
        (r"""^expect\((.+)\)\.to\.not\.be\.null$""", "isdefined", None),
        (r"""^expect\((.+)\)\.to\.not\.be\.undefined$""", "isdefined", None),
    ]
    for pat, op, val in bool_patterns:
        m = re.match(pat, s)
        if m:
            left = _normalize_expr(m.group(1).strip())
            return {"expr": left, "operator": op, "value": val, "raw": raw, "source": "script-lite"}

    return None


def apply_post_response_script_lite(
    script: Optional[str],
    *,
    variables: Dict[str, Any],
    resp: Any,
    resp_json: Any,
) -> Dict[str, Any]:
    """Apply best-effort post-response script-lite actions.

    Mutates variables for recognized setVar/setEnvVar actions.
    Returns details for reporting.
    """
    parsed = parse_script_lite(script, phase="post")
    extracted: Dict[str, Any] = {}
    applied = []
    skipped = []

    # Build local assignment context from script assignments resolved against response
    # (parse_script_lite already inlined assignments where possible; here we also handle
    #  direct setVar with resolvable expr)
    for item in parsed.get("set_vars") or []:
        name = item.get("name")
        expr = item.get("expr") or ""
        val = _resolve_lite_expr(expr, variables=variables, resp=resp, resp_json=resp_json)
        if isinstance(val, _Unresolved):
            # try resolving raw expr as a variable name
            raw_expr = (item.get("raw_expr") or "").strip()
            if raw_expr in variables:
                val = variables.get(raw_expr)
            else:
                skipped.append({"name": name, "expr": expr, "reason": f"unresolved expression: {expr}"})
                continue
        extracted[name] = val
        variables[name] = val
        applied.append({"name": name, "expr": expr, "value_preview": _preview(val)})

    # Evaluate simple tests found in script (best-effort)
    test_results = []
    for t in (parsed.get("tests") or []):
        test_results.append(_eval_script_lite_test(t, variables=variables, resp=resp, resp_json=resp_json))

    unsupported = parsed.get("unsupported_lines") or []
    return {
        "applied_vars": applied,
        "extracted_vars": extracted,
        "tests": test_results,
        "unsupported": unsupported[:10],  # cap for report
        "unsupported_count": len(unsupported),
    }


def apply_pre_request_script_lite(
    script: Optional[str],
    *,
    variables: Dict[str, Any],
) -> Dict[str, Any]:
    """Apply best-effort pre-request script-lite actions (no response context)."""
    parsed = parse_script_lite(script, phase="pre")
    applied_vars = []
    applied_headers = []
    skipped = []
    for item in parsed.get("set_vars") or []:
        name = item.get("name")
        expr = item.get("expr") or ""
        val = _resolve_lite_expr(expr, variables=variables, resp=None, resp_json=None)
        if isinstance(val, _Unresolved):
            raw_expr = (item.get("raw_expr") or "").strip()
            if raw_expr in variables:
                val = variables.get(raw_expr)
            else:
                skipped.append({"name": name, "expr": expr, "reason": f"unresolved expression: {expr}"})
                continue
        variables[name] = val
        applied_vars.append({"name": name, "expr": expr, "value_preview": _preview(val)})
    for item in parsed.get("set_headers") or []:
        hname = item.get("name")
        expr = item.get("expr") or ""
        val = _resolve_lite_expr(expr, variables=variables, resp=None, resp_json=None)
        if isinstance(val, _Unresolved):
            skipped.append({"name": hname, "expr": expr, "reason": f"unresolved header expression: {expr}"})
            continue
        applied_headers.append({"name": hname, "value": "" if val is None else str(val), "expr": expr})
    unsupported = parsed.get("unsupported_lines") or []
    return {
        "applied_vars": applied_vars,
        "applied_headers": applied_headers,
        "skipped": skipped,
        "unsupported": unsupported[:10],
        "unsupported_count": len(unsupported),
    }


def _eval_script_lite_test(t: Dict[str, Any], *, variables: Dict[str, Any], resp: Any, resp_json: Any) -> Dict[str, Any]:
    expr = t.get("expr") or ""
    op = t.get("operator") or "eq"
    expected = t.get("value")
    actual = _resolve_lite_expr(expr, variables=variables, resp=resp, resp_json=resp_json)
    if isinstance(actual, _Unresolved):
        actual = _resolve_res_expr(expr, resp=resp, resp_json=resp_json) if str(expr).startswith("res.") else None
    passed = False
    message = None
    try:
        if op == "eq":
            passed = actual == expected or str(actual) == str(expected)
            if not passed:
                message = f"Expected == {expected!r}, got {actual!r}"
        elif op == "neq":
            passed = not (actual == expected or str(actual) == str(expected))
            if not passed:
                message = f"Expected != {expected!r}, got {actual!r}"
        elif op == "contains":
            passed = str(expected) in str(actual)
            if not passed:
                message = f"Expected to contain {expected!r}, got {actual!r}"
        elif op in ("gt", "gte", "lt", "lte"):
            a = float(actual); b = float(expected)
            passed = {"gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[op]
            if not passed:
                message = f"Expected {op} {expected!r}, got {actual!r}"
        elif op == "length":
            try:
                ln = len(actual)  # type: ignore
            except Exception:
                ln = None
            passed = ln == expected or str(ln) == str(expected)
            if not passed:
                message = f"Expected length {expected!r}, got {ln!r} (value={actual!r})"
        elif op == "isnull":
            passed = actual is None
            if not passed:
                message = f"Expected null, got {actual!r}"
        elif op == "isundefined":
            passed = actual is None
            if not passed:
                message = f"Expected undefined/null, got {actual!r}"
        elif op == "isdefined":
            passed = actual is not None
            if not passed:
                message = f"Expected defined, got {actual!r}"
        else:
            message = f"Unsupported script-lite test operator '{op}'"
            passed = False
    except Exception as e:
        message = f"script-lite test evaluation error: {e}"
        passed = False
    return {
        "expression": expr,
        "operator": op,
        "expected": _preview(expected),
        "actual": _preview(actual),
        "passed": passed,
        "message": message,
        "source": "script-lite",
        "raw": t.get("raw"),
    }


def _preview(value: Any, limit: int = 200) -> Any:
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
    return s
