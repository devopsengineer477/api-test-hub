from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


def _safe_name(name: str, default: str = "request") -> str:
    s = (name or "").strip() or default
    s = re.sub(r'[\\/:*?"<>|]+', '-', s)
    s = re.sub(r'\s+', '-', s).strip('-')
    return s[:80] or default


def _yaml_dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False, width=120)


def _headers_to_yaml(headers: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for k, v in (headers or {}).items():
        if k is None:
            continue
        ks = str(k)
        if ks.startswith('~'):
            continue
        out.append({"name": ks, "value": "" if v is None else str(v)})
    return out


def _params_to_yaml(params: Dict[str, Any], kind: str = "query") -> List[Dict[str, Any]]:
    out = []
    for k, v in (params or {}).items():
        if k is None:
            continue
        ks = str(k)
        if ks.startswith('~'):
            continue
        out.append({"name": ks, "value": "" if v is None else str(v), "type": kind})
    return out


def _body_to_yaml(req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    body_mode = (req.get('body_mode') or '').lower()
    body_type = (req.get('body_type') or body_mode or '').lower()
    body = req.get('body')
    body_form = req.get('body_form') or {}
    gql_vars = req.get('body_graphql_vars')

    if body_type in ('', 'none') and not body and not body_form:
        return None

    if body_type in ('json', 'text', 'xml', 'sparql'):
        data = body
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False, indent=2)
        return {"type": body_type, "data": "" if data is None else str(data)}

    if body_type == 'graphql':
        out = {"type": "graphql", "data": "" if body is None else str(body)}
        if gql_vars:
            out["variables"] = str(gql_vars)
        return out

    if body_type in ('form-urlencoded', 'multipart-form', 'form', 'multipart'):
        norm = 'form-urlencoded' if 'urlencoded' in body_type or body_type == 'form' else 'multipart-form'
        items = []
        src = body_form if isinstance(body_form, dict) and body_form else (body if isinstance(body, dict) else {})
        for k, v in (src or {}).items():
            item = {"name": str(k), "value": "" if v is None else str(v)}
            # preserve file hint
            if norm == 'multipart-form' and isinstance(v, str) and (v.startswith('@file(') or (v.startswith('@') and len(v) > 1)):
                item['type'] = 'file'
                # store raw path if @file(path)
                m = re.match(r'^@file\((.+)\)$', v.strip())
                if m:
                    item['value'] = m.group(1).strip().strip('"').strip("'")
                else:
                    item['value'] = v[1:]
            items.append(item)
        return {"type": norm, "data": items}

    # fallback
    if body is None:
        return None
    if isinstance(body, (dict, list)):
        return {"type": body_type or 'json', "data": json.dumps(body, ensure_ascii=False, indent=2)}
    return {"type": body_type or 'text', "data": str(body)}


def _auth_to_yaml(req: Dict[str, Any]) -> Any:
    auth = req.get('auth') or {}
    mode = (req.get('auth_mode') or auth.get('type') or 'inherit').lower()
    if mode in ('', 'inherit'):
        return 'inherit'
    if mode == 'none':
        return {'type': 'none'}
    out = {'type': mode}
    for k, v in auth.items():
        if k == 'type':
            continue
        out[k] = v
    return out


def _assertions_to_yaml(assertions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for a in (assertions or []):
        if not isinstance(a, dict):
            continue
        expr = a.get('expression') or a.get('name') or ''
        op_raw = str(a.get('operator') or '').strip()
        # try to split "eq 200" into operator/value
        operator = op_raw
        value = a.get('value')
        if value is None and op_raw:
            parts = op_raw.split(None, 1)
            if len(parts) == 2:
                operator, value = parts[0], parts[1]
            else:
                operator, value = op_raw, None
        item: Dict[str, Any] = {"expression": str(expr), "operator": str(operator)}
        if value is not None and value != '':
            item["value"] = value
        out.append(item)
    return out


def _scripts_to_yaml(req: Dict[str, Any]) -> List[Dict[str, Any]]:
    scripts = req.get('scripts') or {}
    out = []
    pre = scripts.get('pre_request') or scripts.get('pre')
    post = scripts.get('post_response') or scripts.get('post')
    tests = req.get('tests')
    if pre:
        out.append({"type": "before-request", "code": str(pre)})
    if post:
        out.append({"type": "after-response", "code": str(post)})
    if tests:
        out.append({"type": "tests", "code": str(tests)})
    return out


def request_to_yaml(req: Dict[str, Any]) -> str:
    meta = req.get('meta') or {}
    info = {
        "name": req.get('name') or meta.get('name') or 'request',
        "type": meta.get('type') or 'http',
    }
    seq = req.get('seq')
    if seq is not None:
        info["seq"] = seq

    http: Dict[str, Any] = {
        "method": (req.get('method') or 'GET').upper(),
        "url": req.get('url') or '',
    }
    headers = _headers_to_yaml(req.get('headers') or {})
    if headers:
        http['headers'] = headers
    params = _params_to_yaml(req.get('params') or {}) + _params_to_yaml(req.get('path_params') or {}, "path")
    if params:
        http['params'] = params
    body = _body_to_yaml(req)
    if body:
        http['body'] = body
    auth = _auth_to_yaml(req)
    http['auth'] = auth

    doc: Dict[str, Any] = {"info": info, "http": http}

    runtime: Dict[str, Any] = {}
    scripts = _scripts_to_yaml(req)
    if scripts:
        runtime['scripts'] = scripts
    assertions = _assertions_to_yaml(req.get('assertions') or [])
    if assertions:
        runtime['assertions'] = assertions
    if runtime:
        doc['runtime'] = runtime

    settings = req.get('settings')
    if isinstance(settings, dict) and settings:
        doc['settings'] = settings

    # vars
    vars_pre = req.get('vars') or {}
    vars_post = req.get('vars_post_response') or {}
    if vars_pre or vars_post:
        v: Dict[str, Any] = {}
        if vars_pre:
            v['pre-request'] = dict(vars_pre)
        if vars_post:
            v['post-response'] = dict(vars_post)
        doc['vars'] = v

    docs = req.get('docs')
    if docs:
        doc['docs'] = str(docs)

    return _yaml_dump(doc)


def environment_to_yaml(env: Dict[str, Any]) -> str:
    variables = []
    secrets = set(env.get('secrets') or [])
    for k, v in (env.get('variables') or {}).items():
        # masked placeholders from the UI must never be written to disk
        if v is None or str(v) in ('***', '***REDACTED***'):
            v = ''
        item = {"name": str(k), "value": "" if v is None else str(v)}
        if k in secrets:
            item["secret"] = True
        variables.append(item)
    # include secrets that have no value entry
    for sname in (env.get('secrets') or []):
        if sname not in (env.get('variables') or {}):
            variables.append({"name": str(sname), "value": "", "secret": True})
    doc = {"name": env.get('name') or 'environment', "variables": variables}
    return _yaml_dump(doc)


def write_collection_yaml(collection: Dict[str, Any], dest_dir: str | Path, *, new_name: Optional[str] = None) -> Path:
    """Write a collection as an OpenCollection YAML folder. Returns dest path."""
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)

    name = new_name or collection.get('name') or dest.name
    # opencollection.yml
    oc = {
        "opencollection": "1.0.0",
        "info": {"name": name},
    }
    # preserve some meta
    meta = collection.get('collection_meta') or {}
    if isinstance(meta, dict):
        # don't copy raw huge objects
        for k in ('version',):
            if meta.get(k) and k not in oc.get('info', {}):
                oc['info'][k] = meta.get(k)

    (dest / 'opencollection.yml').write_text(_yaml_dump(oc), encoding='utf-8')

    # environments
    envs = collection.get('environments') or []
    if envs:
        env_dir = dest / 'environments'
        env_dir.mkdir(parents=True, exist_ok=True)
        for env in envs:
            if not isinstance(env, dict):
                continue
            ename = _safe_name(env.get('name') or 'environment', 'environment')
            (env_dir / f"{ename}.yml").write_text(environment_to_yaml(env), encoding='utf-8')

    # requests
    for req in (collection.get('requests') or []):
        if not isinstance(req, dict):
            continue
        rel = req.get('rel_path') or ''
        # normalize rel path to .yml
        rel_path = Path(str(rel)) if rel else Path(f"{_safe_name(req.get('name') or 'request')}.yml")
        # ensure .yml extension
        if rel_path.suffix.lower() not in ('.yml', '.yaml'):
            rel_path = rel_path.with_suffix('.yml')
        # safety: no absolute / traversal
        parts = [p for p in rel_path.parts if p not in ('', '.', '..') and not p.startswith('/')]
        if not parts:
            parts = [f"{_safe_name(req.get('name') or 'request')}.yml"]
        target = dest.joinpath(*parts)
        # avoid colliding with reserved names
        if target.name.lower() in ('opencollection.yml', 'folder.yml'):
            target = target.with_name(f"{target.stem}-request.yml")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(request_to_yaml(req), encoding='utf-8')

    return dest
