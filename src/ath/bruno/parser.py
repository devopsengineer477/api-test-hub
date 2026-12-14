from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# Bruno DSL is a small block-based format. This parser is intentionally pragmatic (MVP):
# - supports common blocks used for request execution (meta/method/headers/params/body/auth/vars)
# - captures script/tests/assert/docs presence for reporting (not executed)
# - does not implement full Bru grammar

METHOD_BLOCKS = {"get", "post", "put", "delete", "patch", "head", "options"}
DICT_BLOCKS = {
    "meta", "headers", "params:query", "params:path",
    "auth:basic", "auth:bearer", "auth:apikey", "auth:awsv4",
    "vars:pre-request", "vars:post-response",
}
TEXT_BLOCKS = {
    "body:json", "body:text", "body:xml", "body:sparql", "body:graphql", "body:graphql:vars",
    "body:form-urlencoded", "body:multipart-form",
    "script:pre-request", "script:post-response", "tests", "docs",
    "assert",
}
# auth blocks can also be "auth" (mode indicator in method block) or auth:<type> with dict contents

_BLOCK_START_RE = re.compile(r"^([A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*)\s*\{\s*$")


def parse_bru_file(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    data = parse_bru_text(text)
    data["_source_path"] = str(p)
    data["_source_name"] = p.name
    return data


def parse_bru_text(text: str) -> Dict[str, Any]:
    blocks = _parse_blocks(text)
    out: Dict[str, Any] = {
        "meta": {},
        "method": None,
        "url": None,
        "body_mode": "none",
        "auth_mode": "inherit",
        "headers": {},
        "params": {},
        "body": None,
        "body_form": {},
        "auth": {},
        "vars": {},
        "assertions": [],
        "scripts": {},
        "tests": None,
        "docs": None,
        "raw_blocks": {},
    }

    for name, content in blocks:
        lname = name.lower()
        out["raw_blocks"].setdefault(lname, []).append(content)

        if lname == "meta":
            out["meta"] = _parse_dict_block(content)
        elif lname in METHOD_BLOCKS:
            out["method"] = lname.upper()
            d = _parse_dict_block(content)
            out["url"] = d.get("url") or d.get("~url") or out["url"]
            out["body_mode"] = d.get("body", out["body_mode"])
            out["auth_mode"] = d.get("auth", out["auth_mode"])
        elif lname == "headers":
            out["headers"] = _parse_dict_block(content)
        elif lname == "params:query":
            out["params"] = _parse_dict_block(content)
        elif lname.startswith("auth:"):
            auth_type = lname.split(":", 1)[1]
            out["auth"] = {"type": auth_type, **_parse_dict_block(content)}
            # if method didn't explicitly set, keep
        elif lname == "auth":
            # sometimes "auth { mode: inherit }" or dict
            d = _parse_dict_block(content)
            if d.get("mode"):
                out["auth_mode"] = d["mode"]
            if d:
                out.setdefault("auth_extra", {}).update(d)
        elif lname in ("vars:pre-request", "vars"):
            out["vars"].update(_parse_dict_block(content))
        elif lname == "vars:post-response":
            out.setdefault("vars_post_response", {}).update(_parse_dict_block(content))
        elif lname.startswith("body:"):
            body_type = lname.split(":", 1)[1]
            if body_type == "graphql:vars":
                # don't overwrite main body type
                out["body_graphql_vars"] = _parse_text_block(content)
                if not out.get("body_type"):
                    out["body_type"] = "graphql"
            else:
                out["body_type"] = body_type
                if body_type in ("json", "text", "xml", "sparql", "graphql"):
                    out["body"] = _parse_text_block(content)
                elif body_type in ("form-urlencoded", "multipart-form"):
                    out["body_form"] = _parse_dict_block(content)
                    out["body"] = out["body_form"]
                else:
                    out["body"] = _parse_text_block(content)
        elif lname == "script:pre-request":
            out["scripts"]["pre_request"] = _parse_text_block(content)
        elif lname == "script:post-response":
            out["scripts"]["post_response"] = _parse_text_block(content)
        elif lname == "tests":
            out["tests"] = _parse_text_block(content)
        elif lname == "assert":
            out["assertions"] = _parse_assert_block(content)
        elif lname == "docs":
            out["docs"] = _parse_text_block(content)
        else:
            # keep unknown block as raw
            out.setdefault("unknown_blocks", {})[lname] = _parse_text_block(content)

    # Convenience: if auth block exists but no auth_mode, use it
    if out.get("auth") and out.get("auth_mode") == "inherit":
        # explicit auth block means request has auth config
        out["auth_mode"] = out["auth"].get("type", out["auth_mode"])

    return out


def _parse_blocks(text: str) -> List[Tuple[str, str]]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: List[Tuple[str, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        m = _BLOCK_START_RE.match(line)
        if not m:
            i += 1
            continue
        name = m.group(1)
        i += 1
        depth = 1
        buf: List[str] = []
        while i < n:
            cur = lines[i]
            # track braces (simple heuristic; good enough for Bru files)
            opens = cur.count("{")
            closes = cur.count("}")
            # If this line is just "}" and depth would go to 0, close block
            if depth + opens - closes <= 0:
                # if line has content before final }, preserve it (rare)
                # but common case is just "}"
                if cur.strip() == "}":
                    i += 1
                    depth = 0
                    break
                # try to strip trailing }
                stripped = cur.rstrip()
                if stripped.endswith("}"):
                    buf.append(stripped[:-1])
                    i += 1
                    depth = 0
                    break
                # fallback
                depth = 0
                i += 1
                break
            buf.append(cur)
            depth += opens - closes
            i += 1
        blocks.append((name, "\n".join(buf)))
    return blocks


def _parse_dict_block(content: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for raw in content.split("\n"):
        line = raw.rstrip()
        if not line.strip():
            continue
        # allow disabled keys like ~auth: ...
        # parse first ': ' or ':' 
        m = re.match(r"^\s*(~?[A-Za-z0-9_.\-]+)\s*:\s*(.*)$", line)
        if m:
            key = m.group(1).strip()
            val = m.group(2)
            # don't strip value aggressively except one leading space already handled
            out[key] = val.strip()
        else:
            # maybe multiline or unsupported; ignore for MVP
            pass
    return out


def _parse_text_block(content: str) -> str:
    # Preserve content but trim a single leading/trailing blank line
    s = content
    if s.startswith("\n"):
        s = s[1:]
    # remove one trailing newline
    if s.endswith("\n"):
        s = s[:-1]
    return s


def _parse_assert_block(content: str) -> List[Dict[str, str]]:
    # Bru assert lines like: "res.status: eq 200" or "res.body.id: isDefined"
    assertions = []
    for raw in content.split("\n"):
        line = raw.strip()
        if not line:
            continue
        # split on first ':'
        if ":" in line:
            left, right = line.split(":", 1)
            assertions.append({"expression": left.strip(), "operator": right.strip()})
        else:
            assertions.append({"expression": line, "operator": ""})
    return assertions


def load_environment(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    data = parse_bru_file(p)
    # env files usually have "vars { ... }"
    variables = dict(data.get("vars") or {})
    # also support plain "vars" block parsed as headers-like dict
    secrets = []
    # parse vars:secret block if present (list form)
    raw = data.get("raw_blocks", {})
    # vars:secret is often a bracket list in .bru, our parser may not parse it as dict
    for content in raw.get("vars:secret", []):
        for line in content.split("\n"):
            line = line.strip().strip(",")
            if not line or line.startswith("[") or line.startswith("]"):
                continue
            secrets.append(line.strip('"').strip("'"))
    # also handle [ ... ] style captured as text
    for content in raw.get("vars:secret", []):
        for m in re.finditer(r'"([^"]+)"|\'([^\']+)\'|([A-Za-z0-9_.\-]+)', content):
            val = m.group(1) or m.group(2) or m.group(3)
            if val and val not in secrets and val not in ("vars", "secret"):
                # avoid noise
                pass
    # simpler: extract quoted or bare names from raw
    secrets = []
    for content in raw.get("vars:secret", []):
        for line in content.split("\n"):
            line = line.strip().rstrip(",")
            if not line:
                continue
            if line.startswith("~"):
                continue
            # bare or quoted
            name = line.strip('"').strip("'")
            if name:
                secrets.append(name)

    return {
        "name": data.get("meta", {}).get("name") or p.stem,
        "path": str(p),
        "variables": variables,
        "secrets": secrets,
    }


def _merge_defaults(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    # Merge folder/request settings over base defaults (headers/params/vars/auth).
    out = dict(base)
    # dict-merge fields
    for key in ("headers", "params", "vars", "body_form"):
        merged = dict(base.get(key) or {})
        merged.update(override.get(key) or {})
        out[key] = merged
    # scalar/explicit fields: override when meaningfully set
    for key in ("body_mode", "body_type", "body", "body_graphql_vars", "docs"):
        if override.get(key) is not None and override.get(key) != "":
            out[key] = override.get(key)
    # auth: if override explicitly defines auth, use it; if it says 'inherit' (or has none), keep base
    o_mode = (override.get("auth_mode") or "").lower()
    o_auth = override.get("auth") or {}
    if o_auth:
        out["auth"] = dict(o_auth)
        out["auth_mode"] = override.get("auth_mode") or o_auth.get("type") or base.get("auth_mode") or "inherit"
    elif o_mode and o_mode != "inherit":
        # explicit mode like 'none' without auth block
        out["auth_mode"] = override.get("auth_mode")
    # else inherit: keep base auth/auth_mode
    # request identity/meta always from override when present
    for key in ("meta", "_source_path", "_source_name", "method", "url"):
        if override.get(key) is not None:
            out[key] = override.get(key)
    # assertions/scripts/tests/post-response vars are request-level
    for key in ("assertions", "scripts", "tests", "vars_post_response"):
        if key in override:
            out[key] = override.get(key)
    return out


def _load_folder_defaults(folder: Path) -> Dict[str, Any]:
    p = folder / "folder.bru"
    if not p.is_file():
        return {}
    data = parse_bru_file(p)
    data["_is_default"] = True
    return data


def load_collection(path: str | Path) -> Dict[str, Any]:
    # Load a Bruno collection from a folder or a single .bru file.
    root = Path(path)
    if root.is_file() and root.suffix == ".bru":
        # Single file: treat as a one-request collection
        req = parse_bru_file(root)
        return {
            "name": req.get("meta", {}).get("name") or root.stem,
            "path": str(root),
            "root": str(root.parent),
            "collection_meta": {},
            "collection_defaults": {},
            "environments": [],
            "requests": [_normalize_request(req, root.parent)],
            "warnings": [],
        }

    if not root.exists():
        raise FileNotFoundError(f"Collection path not found: {root}")
    if not root.is_dir():
        raise ValueError(f"Collection path must be a folder or .bru file: {root}")

    bruno_json = {}
    bruno_json_path = root / "bruno.json"
    if bruno_json_path.is_file():
        try:
            bruno_json = json.loads(bruno_json_path.read_text(encoding="utf-8"))
        except Exception:
            bruno_json = {"_error": "Failed to parse bruno.json"}

    collection_defaults_raw = {}
    collection_bru = root / "collection.bru"
    if collection_bru.is_file():
        try:
            collection_defaults_raw = parse_bru_file(collection_bru)
            collection_defaults_raw["_is_default"] = True
        except Exception as e:
            collection_defaults_raw = {"_error": str(e)}

    # Load environments
    environments = []
    env_dir = root / "environments"
    if env_dir.is_dir():
        for p in sorted(env_dir.glob("*.bru")):
            try:
                environments.append(load_environment(p))
            except Exception as e:
                environments.append({"name": p.stem, "path": str(p), "variables": {}, "secrets": [], "error": str(e)})

    # Preload folder defaults
    folder_defaults_cache: Dict[str, Dict[str, Any]] = {}

    def get_folder_defaults(folder: Path) -> Dict[str, Any]:
        key = str(folder.resolve())
        if key in folder_defaults_cache:
            return folder_defaults_cache[key]
        # build chain from root down to folder
        chain = []
        cur = folder
        while True:
            chain.append(cur)
            if cur.resolve() == root.resolve():
                break
            if root.resolve() not in cur.resolve().parents and cur.resolve() != root.resolve():
                break
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
        chain.reverse()
        merged: Dict[str, Any] = dict(collection_defaults_raw) if collection_defaults_raw else {}
        merged["_is_default"] = True
        for d in chain:
            fd = _load_folder_defaults(d)
            if fd:
                merged = _merge_defaults(merged, fd)
                merged["_is_default"] = True
        folder_defaults_cache[key] = merged
        return merged

    # Load requests (.bru files, excluding collection.bru and folder.bru)
    requests: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for p in sorted(root.rglob("*.bru")):
        if p.name in ("collection.bru", "folder.bru"):
            continue
        # skip environments folder files
        try:
            rel_parts = p.relative_to(root).parts
        except Exception:
            rel_parts = p.parts
        if "environments" in rel_parts:
            continue
        try:
            req = parse_bru_file(p)
            # only include http requests (meta.type http or method present)
            meta_type = (req.get("meta") or {}).get("type")
            if meta_type and meta_type != "http":
                continue
            if not req.get("method"):
                # could be a non-http bru file
                continue
            inherited = get_folder_defaults(p.parent)
            merged_req = _merge_defaults(inherited, req) if inherited else req
            merged_req["_source_path"] = req.get("_source_path")
            merged_req["_source_name"] = req.get("_source_name")
            merged_req["meta"] = req.get("meta") or {}
            requests.append(_normalize_request(merged_req, root))
        except Exception as e:
            warnings.append(f"Failed to parse {p}: {e}")

    # Sort by seq if present, then by path
    def _sort_key(r: Dict[str, Any]):
        seq = r.get("seq")
        try:
            seq_n = int(seq)
        except Exception:
            seq_n = 10**9
        return (seq_n, r.get("rel_path") or r.get("name") or "")
    requests.sort(key=_sort_key)

    return {
        "name": bruno_json.get("name") or root.name,
        "path": str(root),
        "root": str(root),
        "collection_meta": bruno_json,
        "collection_defaults": _normalize_request(collection_defaults_raw, root) if collection_defaults_raw else {},
        "environments": environments,
        "requests": requests,
        "warnings": warnings,
    }

def _normalize_request(req: Dict[str, Any], root: Path) -> Dict[str, Any]:
    meta = req.get("meta") or {}
    source = req.get("_source_path")
    rel = None
    if source:
        try:
            rel = str(Path(source).resolve().relative_to(root.resolve())).replace("\\", "/")
        except Exception:
            rel = Path(source).name
    seq = meta.get("seq")
    try:
        seq = int(seq) if seq is not None else None
    except Exception:
        pass
    has_scripts = bool((req.get("scripts") or {}).get("pre_request") or (req.get("scripts") or {}).get("post_response"))
    has_tests = bool(req.get("tests"))
    has_assertions = bool(req.get("assertions"))
    return {
        "name": meta.get("name") or req.get("_source_name") or "request",
        "seq": seq,
        "method": req.get("method"),
        "url": req.get("url"),
        "body_mode": req.get("body_mode", "none"),
        "body_type": req.get("body_type"),
        "auth_mode": req.get("auth_mode", "inherit"),
        "headers": req.get("headers") or {},
        "params": req.get("params") or {},
        "body": req.get("body"),
        "body_form": req.get("body_form") or {},
        "body_graphql_vars": req.get("body_graphql_vars"),
        "auth": req.get("auth") or {},
        "vars": req.get("vars") or {},
        "vars_post_response": req.get("vars_post_response") or {},
        "assertions": req.get("assertions") or [],
        "has_scripts": has_scripts,
        "has_tests": has_tests,
        "has_assertions": has_assertions,
        "scripts": req.get("scripts") or {},
        "tests": req.get("tests"),
        "docs": req.get("docs"),
        "source_path": source,
        "rel_path": rel,
    }
