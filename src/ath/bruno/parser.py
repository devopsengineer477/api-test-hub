from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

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



# ---------------- YAML / OpenCollection support (MVP) ----------------

def _is_yaml_file(path: Path) -> bool:
    return path.suffix.lower() in ('.yml', '.yaml')


# YAML loader that avoids YAML 1.1 boolean coercion for yes/no/on/off (keeps them as strings).
class _BrunoYamlLoader(yaml.SafeLoader):
    pass

# Replace bool resolver: only true/false (not yes/no/on/off)
_BrunoYamlLoader.yaml_implicit_resolvers = {
    ch: [(tag, regexp) for tag, regexp in resolvers if tag != 'tag:yaml.org,2002:bool']
    for ch, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.copy().items()
}
_BrunoYamlLoader.add_implicit_resolver(
    'tag:yaml.org,2002:bool',
    re.compile(r'^(?:true|True|TRUE|false|False|FALSE)$'),
    list('tTfF')
)


def _read_yaml_file(path: Path) -> Any:
    try:
        text = path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        text = path.read_text(encoding='utf-8-sig')
    data = yaml.load(text, Loader=_BrunoYamlLoader)
    return data


def _as_dict(v: Any) -> Dict[str, Any]:
    return dict(v) if isinstance(v, dict) else {}


def _as_list(v: Any) -> List[Any]:
    return list(v) if isinstance(v, list) else []


def _yaml_kv_list_to_dict(items: Any, *, value_key: str = 'value', name_key: str = 'name', type_filter: Optional[str] = None) -> Dict[str, str]:
    """Convert YAML [{name, value, type?, disabled?}] list to dict, skipping disabled."""
    out: Dict[str, str] = {}
    for item in _as_list(items):
        if not isinstance(item, dict):
            continue
        if item.get('disabled') is True:
            continue
        if type_filter is not None and str(item.get('type') or '').lower() != type_filter.lower():
            continue
        name = item.get(name_key)
        if name is None:
            continue
        name = str(name)
        if not name:
            continue
        val = item.get(value_key)
        if val is None:
            # some shapes may use 'value' missing -> empty
            val = ''
        out[name] = str(val)
    return out


def _normalize_yaml_auth(auth: Any) -> Tuple[str, Dict[str, Any]]:
    """Return (auth_mode, auth_dict) for YAML auth field."""
    if auth is None:
        return 'inherit', {}
    if isinstance(auth, str):
        mode = auth.strip().lower() or 'inherit'
        if mode == 'inherit':
            return 'inherit', {}
        if mode == 'none':
            return 'none', {'type': 'none'}
        return mode, {'type': mode}
    if not isinstance(auth, dict):
        return 'inherit', {}
    a = dict(auth)
    # explicit inherit
    if str(a.get('type') or '').lower() == 'inherit' or a.get('inherit') is True:
        return 'inherit', {}
    a_type = str(a.get('type') or a.get('mode') or 'inherit').strip().lower()
    if a_type in ('', 'inherit'):
        return 'inherit', {}
    if a_type == 'none':
        return 'none', {'type': 'none'}
    out = {'type': a_type}
    # flatten common fields (bruno YAML puts them at top-level or under type-specific key)
    # e.g. {type: basic, username: x, password: y} OR {type: basic, basic: {username:x,password:y}}
    nested = a.get(a_type)
    if isinstance(nested, dict):
        for k, v in nested.items():
            out[k] = v
    for k, v in a.items():
        if k in ('type', 'mode', a_type):
            continue
        if k not in out:
            out[k] = v
    # normalize apikey field name
    if a_type == 'apikey':
        if 'key' not in out and out.get('name'):
            out['key'] = out.get('name')
        if 'placement' not in out and out.get('in'):
            out['placement'] = out.get('in')
    return a_type, out


def _normalize_yaml_body(body: Any) -> Tuple[str, Optional[str], Any, Dict[str, str], Optional[str]]:
    """Return (body_mode, body_type, body, body_form, body_graphql_vars)."""
    if body is None:
        return 'none', None, None, {}, None
    if isinstance(body, str):
        # rare; treat as text
        return 'text', 'text', body, {}, None
    if not isinstance(body, dict):
        return 'none', None, None, {}, None
    b = dict(body)
    btype = str(b.get('type') or b.get('mode') or 'none').strip().lower()
    if btype in ('', 'none'):
        return 'none', None, None, {}, None
    data = b.get('data', b.get('body', b.get('content')))

    if btype in ('json', 'text', 'xml', 'sparql'):
        if isinstance(data, (dict, list)):
            # JSON body given as structured YAML
            return btype, btype, json.dumps(data, ensure_ascii=False), {}, None
        return btype, btype, ('' if data is None else str(data)), {}, None

    if btype == 'graphql':
        # Accept shapes:
        # 1) data is string query, variables in b.variables / b.graphql.variables / data.variables
        # 2) data is {query, variables}
        query = ''
        variables = None
        if isinstance(data, dict):
            query = data.get('query') or data.get('graphql') or ''
            variables = data.get('variables')
            if variables is None:
                variables = b.get('variables')
        else:
            query = '' if data is None else str(data)
            variables = b.get('variables')
            # sometimes nested graphql block
            gql = b.get('graphql')
            if isinstance(gql, dict):
                if not query:
                    query = gql.get('query') or ''
                if variables is None:
                    variables = gql.get('variables')
        if isinstance(variables, (dict, list)):
            variables = json.dumps(variables, ensure_ascii=False)
        elif variables is not None and not isinstance(variables, str):
            variables = str(variables)
        return 'graphql', 'graphql', str(query), {}, (str(variables) if variables else None)

    if btype in ('form-urlencoded', 'multipart-form', 'form', 'multipart'):
        norm_type = 'form-urlencoded' if 'urlencoded' in btype or btype == 'form' else 'multipart-form'
        form: Dict[str, str] = {}
        if isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                if item.get('disabled') is True:
                    continue
                name = item.get('name') or item.get('key')
                if name is None:
                    continue
                val = item.get('value')
                # multipart file items: may have type=file and value=path
                if norm_type == 'multipart-form' and str(item.get('type') or '').lower() == 'file':
                    # keep as @file(path) style value so existing runner file-ref logic picks it up
                    path_val = val if val is not None else item.get('src') or item.get('path') or ''
                    sval = str(path_val)
                    if sval and not sval.startswith('@'):
                        sval = '@file(' + sval + ')'
                    form[str(name)] = sval
                else:
                    form[str(name)] = '' if val is None else str(val)
        elif isinstance(data, dict):
            for k, v in data.items():
                form[str(k)] = '' if v is None else str(v)
        else:
            # unknown form shape
            pass
        return norm_type, norm_type, form, form, None

    # fallback: treat as text
    if isinstance(data, (dict, list)):
        return btype, btype, json.dumps(data, ensure_ascii=False), {}, None
    return btype, btype, ('' if data is None else str(data)), {}, None


def _normalize_yaml_scripts(runtime: Any) -> Tuple[Dict[str, str], Optional[str]]:
    scripts: Dict[str, str] = {}
    tests = None
    r = _as_dict(runtime)
    for item in _as_list(r.get('scripts')):
        if not isinstance(item, dict):
            continue
        stype = str(item.get('type') or '').strip().lower()
        code = item.get('code')
        if code is None:
            continue
        code = str(code)
        if stype in ('before-request', 'pre-request', 'prerequest'):
            scripts['pre_request'] = (scripts.get('pre_request', '') + '\n' + code).strip() if scripts.get('pre_request') else code
        elif stype in ('after-response', 'post-response', 'postresponse'):
            scripts['post_response'] = (scripts.get('post_response', '') + '\n' + code).strip() if scripts.get('post_response') else code
        elif stype in ('tests', 'test'):
            tests = (tests + '\n' + code).strip() if tests else code
        else:
            # unknown script type: keep as post_response note? ignore
            pass
    # also allow runtime.tests / runtime.script shapes
    if tests is None and isinstance(r.get('tests'), str):
        tests = r.get('tests')
    return scripts, tests


def _normalize_yaml_assertions(runtime: Any) -> List[Dict[str, str]]:
    r = _as_dict(runtime)
    out: List[Dict[str, str]] = []
    for item in _as_list(r.get('assertions')):
        if not isinstance(item, dict):
            continue
        expr = str(item.get('expression') or item.get('name') or '').strip()
        op = str(item.get('operator') or '').strip()
        val = item.get('value')
        if val is not None and val != '':
            # avoid duplicating value if already present
            op = f"{op} {val}".strip() if op else str(val)
        if expr or op:
            out.append({'expression': expr, 'operator': op})
    return out


def _normalize_yaml_vars(node: Any) -> Dict[str, str]:
    """Normalize vars from YAML shapes: dict or list of {name,value,disabled}."""
    if node is None:
        return {}
    if isinstance(node, dict):
        # could be a plain map
        # or {req/res: ...}
        # if it looks like name->value map
        out = {}
        for k, v in node.items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                out[str(k)] = '' if v is None else str(v)
        if out:
            return out
        return {}
    if isinstance(node, list):
        out = {}
        for item in node:
            if not isinstance(item, dict):
                continue
            if item.get('disabled') is True:
                continue
            name = item.get('name')
            if name is None:
                continue
            val = item.get('value')
            out[str(name)] = '' if val is None else str(val)
        return out
    return {}


def parse_yaml_request_text(text: str) -> Dict[str, Any]:
    data = yaml.load(text, Loader=_BrunoYamlLoader)
    return _normalize_yaml_request_data(data if isinstance(data, dict) else {})


def parse_yaml_request_file(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    data = _read_yaml_file(p)
    if not isinstance(data, dict):
        data = {}
    out = _normalize_yaml_request_data(data)
    out['_source_path'] = str(p)
    out['_source_name'] = p.name
    return out


def _normalize_yaml_request_data(data: Dict[str, Any]) -> Dict[str, Any]:
    d = _as_dict(data)
    info = _as_dict(d.get('info') or d.get('meta'))
    http = _as_dict(d.get('http'))
    # folder/collection defaults may be under `request:` (OpenCollection YAML)
    req_block = _as_dict(d.get('request'))
    runtime = _as_dict(d.get('runtime')) or _as_dict(req_block.get('runtime'))
    settings = _as_dict(d.get('settings'))

    def _pick(*keys, containers=None):
        containers = containers or (http, req_block, d)
        for c in containers:
            if not isinstance(c, dict):
                continue
            for k in keys:
                if k in c and c.get(k) is not None:
                    return c.get(k)
        return None

    method = str(_pick('method') or '').upper() or None
    url = _pick('url')

    # headers/params can be lists (opencollection) or dicts
    headers_raw = _pick('headers')
    if isinstance(headers_raw, dict):
        headers = {str(k): str(v) for k, v in headers_raw.items() if not str(k).startswith('~')}
    else:
        headers = _yaml_kv_list_to_dict(headers_raw)

    params_raw = _pick('params')
    params: Dict[str, str] = {}
    if isinstance(params_raw, dict):
        # could be {query:{...}, path:{...}} or plain dict
        q = params_raw.get('query')
        if isinstance(q, dict):
            params = {str(k): str(v) for k, v in q.items()}
        elif isinstance(q, list):
            params = _yaml_kv_list_to_dict(q)
        elif q is None:
            # plain dict
            # avoid path-only dicts
            plain = {str(k): str(v) for k, v in params_raw.items() if not isinstance(v, (dict, list))}
            params = plain
    elif isinstance(params_raw, list):
        # list of {name,value,type}
        params = _yaml_kv_list_to_dict(params_raw, type_filter='query')
        # if none were type=query but there are items without type, include them
        if not params:
            has_typed = any(isinstance(it, dict) and it.get('type') for it in params_raw)
            if not has_typed:
                params = _yaml_kv_list_to_dict(params_raw)

    # path params (URL segments like /users/:id): {path: {...}} / {path: [...]} or list items with type: path
    path_params: Dict[str, str] = {}
    if isinstance(params_raw, dict):
        pth = params_raw.get('path')
        if isinstance(pth, dict):
            path_params = {str(k): str(v) for k, v in pth.items() if not isinstance(v, (dict, list))}
        elif isinstance(pth, list):
            path_params = _yaml_kv_list_to_dict(pth)
    elif isinstance(params_raw, list):
        path_params = _yaml_kv_list_to_dict(params_raw, type_filter='path')

    body_mode, body_type, body, body_form, body_graphql_vars = _normalize_yaml_body(_pick('body'))

    auth_raw = _pick('auth')
    auth_mode, auth = _normalize_yaml_auth(auth_raw)

    scripts, tests = _normalize_yaml_scripts(runtime)
    # also check scripts at request block level
    if not scripts and not tests:
        scripts2, tests2 = _normalize_yaml_scripts(req_block)
        scripts = scripts or scripts2
        tests = tests or tests2

    assertions = _normalize_yaml_assertions(runtime)
    if not assertions:
        assertions = _normalize_yaml_assertions(req_block)

    # Vars: runtime.vars / vars / request.vars can appear in different shapes
    vars_dict: Dict[str, str] = {}
    # collection/folder/request vars in opencollection may be under runtime.variables or request.variables
    for candidate in (d.get('vars'), d.get('variables'), req_block.get('vars'), req_block.get('variables'), runtime.get('vars'), runtime.get('variables'), http.get('vars'), http.get('variables')):
        if candidate:
            vars_dict.update(_normalize_yaml_vars(candidate))
    # also support pre-request vars list with type
    for vars_container in (d.get('vars'), req_block.get('vars')):
        if isinstance(vars_container, dict):
            pre_vars = vars_container.get('pre-request')
            if pre_vars:
                vars_dict.update(_normalize_yaml_vars(pre_vars))

    vars_post_response = {}
    for vars_container in (d.get('vars'), req_block.get('vars')):
        if isinstance(vars_container, dict):
            post_vars = vars_container.get('post-response')
            if post_vars:
                vars_post_response.update(_normalize_yaml_vars(post_vars))
    # also runtime variables post-response? uncommon

    # docs
    docs = _pick('docs')
    if docs is not None and not isinstance(docs, str):
        docs = str(docs)

    out: Dict[str, Any] = {
        'meta': {
            'name': info.get('name') or d.get('name'),
            'type': info.get('type') or d.get('type'),
            'seq': info.get('seq') or d.get('seq'),
            'tags': info.get('tags') or d.get('tags'),
        },
        'method': method,
        'url': url,
        'body_mode': body_mode or 'none',
        'body_type': body_type,
        'auth_mode': auth_mode or 'inherit',
        'headers': headers,
        'params': params,
        'path_params': path_params,
        'body': body,
        'body_form': body_form or {},
        'body_graphql_vars': body_graphql_vars,
        'auth': auth or {},
        'vars': vars_dict,
        'vars_post_response': vars_post_response,
        'assertions': assertions,
        'scripts': scripts,
        'tests': tests,
        'docs': docs,
        'settings': settings,
        'raw_yaml': d,
    }
    return out


def load_yaml_environment(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    data = _read_yaml_file(p)
    if not isinstance(data, dict):
        data = {}

    variables: Dict[str, str] = {}
    secrets: List[str] = []

    # OpenCollection/Bruno YAML env shape:
    # variables: - name: baseUrl, value: ..., secret: true
    raw_vars = data.get('variables')
    if isinstance(raw_vars, list):
        for item in raw_vars:
            if not isinstance(item, dict):
                continue
            name = item.get('name')
            if name is None:
                continue
            name = str(name)
            if item.get('disabled') is True:
                continue
            val = item.get('value')
            variables[name] = '' if val is None else str(val)
            if item.get('secret') is True:
                secrets.append(name)
    elif isinstance(raw_vars, dict):
        for k, v in raw_vars.items():
            if isinstance(v, dict):
                # {value: ..., secret: ...}
                variables[str(k)] = '' if v.get('value') is None else str(v.get('value'))
                if v.get('secret') is True:
                    secrets.append(str(k))
            else:
                variables[str(k)] = '' if v is None else str(v)

    # also support plain vars dict (simpler shape)
    if not variables and isinstance(data.get('vars'), dict):
        for k, v in (data.get('vars') or {}).items():
            variables[str(k)] = '' if v is None else str(v)

    name = data.get('name') or data.get('info', {}).get('name') if isinstance(data.get('info'), dict) else None
    name = name or p.stem

    return {
        'name': name,
        'path': str(p),
        'variables': variables,
        'secrets': secrets,
    }


def _load_folder_defaults_yaml(folder: Path) -> Dict[str, Any]:
    for fname in ('folder.yml', 'folder.yaml'):
        p = folder / fname
        if p.is_file():
            try:
                data = parse_yaml_request_file(p)
                data['_is_default'] = True
                return data
            except Exception:
                return {}
    return {}


def _extract_zip_to_temp(zip_path: Path) -> Path:
    """Extract a Bruno collection zip to a deterministic temp dir and return the collection root."""
    zp = zip_path.resolve()
    h = hashlib.sha1(str(zp).encode('utf-8')).hexdigest()[:12]
    base = Path(tempfile.gettempdir()) / f"ath-bruno-zip-{zp.stem}-{h}"
    # clean previous extraction to avoid stale files
    if base.exists():
        shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zp, 'r') as zf:
        # safety: prevent zip-slip
        for member in zf.infolist():
            name = member.filename
            if not name:
                continue
            # normalize
            dest = (base / name).resolve()
            if not str(dest).startswith(str(base.resolve())):
                continue
            if member.is_dir() or name.endswith('/'):
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(dest, 'wb') as out:
                shutil.copyfileobj(src, out)

    return _detect_collection_root(base)


def _detect_collection_root(extracted: Path) -> Path:
    """If zip contains a single top-level folder that looks like the collection, return it."""
    if not extracted.exists():
        return extracted
    markers = ('opencollection.yml', 'opencollection.yaml', 'bruno.json', 'collection.bru')
    for m in markers:
        if (extracted / m).is_file():
            return extracted
    # if there is exactly one directory child, look inside
    children = [p for p in extracted.iterdir() if not p.name.startswith('__MACOSX') and not p.name.startswith('.')]
    dirs = [p for p in children if p.is_dir()]
    files = [p for p in children if p.is_file()]
    if len(dirs) == 1 and not files:
        inner = dirs[0]
        for m in markers:
            if (inner / m).is_file():
                return inner
        # even without marker, if it contains yml/bru files, use it
        if any(inner.rglob('*.bru')) or any(inner.rglob('*.yml')) or any(inner.rglob('*.yaml')):
            return inner
    return extracted


def _is_collection_marker_file(name: str) -> bool:
    return name in ('bruno.json', 'collection.bru', 'opencollection.yml', 'opencollection.yaml', 'folder.bru', 'folder.yml', 'folder.yaml')


def _is_request_yaml(data: Dict[str, Any]) -> bool:
    # opencollection request typically has info.type == http or http.method
    info = data.get('info') if isinstance(data.get('info'), dict) else {}
    http = data.get('http') if isinstance(data.get('http'), dict) else {}
    t = str((info or {}).get('type') or data.get('type') or '').lower()
    if t in ('http', 'graphql', 'grpc', 'ws'):
        return t in ('http', 'graphql')  # we support http/graphql; others detected but not runnable
    if isinstance(http, dict) and (http.get('method') or http.get('url')):
        return True
    # sometimes top-level method/url
    if data.get('method') and data.get('url'):
        return True
    return False


def _is_folder_yaml(data: Dict[str, Any]) -> bool:
    info = data.get('info') if isinstance(data.get('info'), dict) else {}
    t = str((info or {}).get('type') or data.get('type') or '').lower()
    return t == 'folder'


def _is_environment_yaml(path: Path, data: Dict[str, Any]) -> bool:
    # if inside environments/ folder, treat as env
    if path.parent.name.lower() == 'environments':
        return True
    # heuristic: has variables list and no http/info.type http
    if isinstance(data.get('variables'), list) and not isinstance(data.get('http'), dict):
        info = data.get('info') if isinstance(data.get('info'), dict) else {}
        if str((info or {}).get('type') or '').lower() not in ('http', 'folder'):
            return True
    return False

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
        "path_params": {},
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
        elif lname == "params:path":
            out["path_params"] = _parse_dict_block(content)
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
    # Bru files indent text blocks by two spaces; strip that indent (as Bruno does)
    lines = s.split("\n")
    non_empty = [ln for ln in lines if ln.strip()]
    if non_empty and all(ln.startswith("  ") for ln in non_empty):
        s = "\n".join(ln[2:] if ln.strip() else "" for ln in lines)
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
    if _is_yaml_file(p):
        return load_yaml_environment(p)
    data = parse_bru_file(p)
    # env files usually have "vars { ... }"
    variables = dict(data.get("vars") or {})
    # also support plain "vars" block parsed as headers-like dict
    secrets = []
    # parse vars:secret block if present (list form)
    raw = data.get("raw_blocks", {})
    # simpler: extract quoted or bare names from raw
    secrets = []
    # `vars:secret [ ... ]` is a list block (not `{}`), so scan the raw text for it
    try:
        _env_text = p.read_text(encoding="utf-8")
    except Exception:
        _env_text = ""
    _sm = re.search(r"^vars:secret\s*\[(.*?)^\]", _env_text.replace("\r\n", "\n"), re.M | re.S)
    for line in (_sm.group(1).split("\n") if _sm else []):
        line = line.strip().rstrip(",")
        if not line or line.startswith("~"):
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
    for key in ("headers", "params", "path_params", "vars", "body_form"):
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
    # Load a Bruno collection from a folder, a .bru/.yml file, or a .zip archive.
    root = Path(path)

    # Zip archive support
    if root.is_file() and root.suffix.lower() == '.zip':
        extracted = _extract_zip_to_temp(root)
        result = load_collection(extracted)
        # preserve original zip path as the user-facing path
        result['source_zip'] = str(root)
        result['path'] = str(root)
        result['extracted_root'] = str(extracted)
        return result

    # Single request file (.bru)
    if root.is_file() and root.suffix.lower() == '.bru':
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

    # Single request file (.yml/.yaml)
    if root.is_file() and _is_yaml_file(root):
        # Collection/folder config files -> load parent folder as collection
        if root.name.lower() in ('opencollection.yml', 'opencollection.yaml', 'folder.yml', 'folder.yaml'):
            return load_collection(root.parent)
        raw = _read_yaml_file(root)
        if isinstance(raw, dict) and not _is_request_yaml(raw):
            # Could be an environment file or other non-request YAML
            if _is_environment_yaml(root, raw):
                return {
                    "name": raw.get('name') or root.stem,
                    "path": str(root),
                    "root": str(root.parent),
                    "collection_meta": {},
                    "collection_defaults": {},
                    "environments": [load_yaml_environment(root)],
                    "requests": [],
                    "warnings": [f"{root.name} looks like an environment file (no HTTP requests). Loaded as environment only."],
                }
            if _is_folder_yaml(raw) or 'opencollection' in raw:
                return load_collection(root.parent)
        req = parse_yaml_request_file(root)
        name = (req.get('meta') or {}).get('name') or root.stem
        return {
            "name": name,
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
        raise ValueError(f"Collection path must be a folder, .bru/.yml file, or .zip archive: {root}")

    warnings: List[str] = []

    # Collection metadata (bruno.json or opencollection.yml/yaml)
    bruno_json = {}
    bruno_json_path = root / "bruno.json"
    opencoll_path = None
    for fname in ("opencollection.yml", "opencollection.yaml"):
        if (root / fname).is_file():
            opencoll_path = root / fname
            break

    if bruno_json_path.is_file():
        try:
            bruno_json = json.loads(bruno_json_path.read_text(encoding="utf-8"))
        except Exception:
            bruno_json = {"_error": "Failed to parse bruno.json"}
    elif opencoll_path is not None:
        try:
            oc = _read_yaml_file(opencoll_path)
            if isinstance(oc, dict):
                # normalize to bruno_json-like name
                info = oc.get('info') if isinstance(oc.get('info'), dict) else {}
                bruno_json = {
                    'name': info.get('name') or oc.get('name') or root.name,
                    'version': oc.get('version') or oc.get('opencollection'),
                    'type': 'opencollection',
                    'opencollection': oc,
                }
        except Exception as e:
            bruno_json = {"_error": f"Failed to parse {opencoll_path.name}: {e}"}
            warnings.append(f"Failed to parse {opencoll_path.name}: {e}")

    # Collection defaults (collection.bru or opencollection.yml request-level defaults)
    collection_defaults_raw: Dict[str, Any] = {}
    collection_bru = root / "collection.bru"
    if collection_bru.is_file():
        try:
            collection_defaults_raw = parse_bru_file(collection_bru)
            collection_defaults_raw["_is_default"] = True
        except Exception as e:
            collection_defaults_raw = {"_error": str(e)}
    elif opencoll_path is not None:
        # opencollection.yml may contain collection-level request/vars/auth/scripts defaults
        try:
            oc = _read_yaml_file(opencoll_path)
            if isinstance(oc, dict):
                # extract defaults if present (request/headers/auth/vars/scripts/runtime)
                # build a pseudo-request-defaults dict
                defaults_data = {}
                # common keys: request, headers, auth, vars, environments, docs, runtime
                for k in ('request', 'headers', 'auth', 'vars', 'variables', 'scripts', 'runtime', 'docs', 'params'):
                    if k in oc:
                        defaults_data[k] = oc.get(k)
                # also http block sometimes used
                if 'http' in oc:
                    defaults_data['http'] = oc.get('http')
                if defaults_data:
                    collection_defaults_raw = _normalize_yaml_request_data(defaults_data)
                    collection_defaults_raw['_is_default'] = True
        except Exception:
            pass

    # Load environments (.bru and .yml/.yaml)
    environments = []
    env_dir = root / "environments"
    if env_dir.is_dir():
        env_files = list(env_dir.glob("*.bru")) + list(env_dir.glob("*.yml")) + list(env_dir.glob("*.yaml"))
        # de-dup by resolved path
        seen = set()
        uniq = []
        for pth in env_files:
            rp = str(pth.resolve())
            if rp in seen:
                continue
            seen.add(rp)
            uniq.append(pth)
        for pth in sorted(uniq, key=lambda x: x.name.lower()):
            try:
                environments.append(load_environment(pth))
            except Exception as e:
                environments.append({"name": pth.stem, "path": str(pth), "variables": {}, "secrets": [], "error": str(e)})

    # Preload folder defaults (.bru and .yml/.yaml)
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
            # prefer folder.bru, also support folder.yml/yaml
            fd = _load_folder_defaults(d)
            if not fd:
                fd = _load_folder_defaults_yaml(d)
            if fd:
                merged = _merge_defaults(merged, fd)
                merged["_is_default"] = True
        folder_defaults_cache[key] = merged
        return merged

    # Load requests (.bru and .yml/.yaml, excluding collection/folder/env/meta files)
    requests: List[Dict[str, Any]] = []
    req_files = list(root.rglob("*.bru")) + list(root.rglob("*.yml")) + list(root.rglob("*.yaml"))
    # de-dup
    seen_req = set()
    uniq_req = []
    for pth in req_files:
        rp = str(pth.resolve())
        if rp in seen_req:
            continue
        seen_req.add(rp)
        uniq_req.append(pth)

    for pth in sorted(uniq_req, key=lambda x: str(x).lower()):
        name_lower = pth.name.lower()
        if name_lower in ("collection.bru", "folder.bru", "folder.yml", "folder.yaml", "opencollection.yml", "opencollection.yaml", "bruno.json"):
            continue
        # skip environments folder files
        try:
            rel_parts = pth.relative_to(root).parts
        except Exception:
            rel_parts = pth.parts
        if "environments" in rel_parts:
            continue
        # skip common non-request yaml files
        if name_lower in ("package.yml", "package.yaml", "docker-compose.yml", "docker-compose.yaml"):
            continue

        try:
            if pth.suffix.lower() == '.bru':
                req = parse_bru_file(pth)
                meta_type = (req.get("meta") or {}).get("type")
                if meta_type and meta_type != "http":
                    continue
                if not req.get("method"):
                    continue
            else:
                # YAML file: only load request-shaped YAML
                raw = _read_yaml_file(pth)
                if not isinstance(raw, dict):
                    continue
                if _is_folder_yaml(raw) or _is_environment_yaml(pth, raw):
                    continue
                if not _is_request_yaml(raw):
                    # could be some other yaml file; skip quietly unless it looks like a request
                    continue
                req = parse_yaml_request_file(pth)
                meta_type = (req.get("meta") or {}).get("type")
                if meta_type and str(meta_type).lower() not in ("http", "graphql", ""):
                    # unsupported type (grpc/ws) - warn but skip
                    if str(meta_type).lower() in ("grpc", "ws", "websocket"):
                        warnings.append(f"Skipped unsupported request type '{meta_type}': {pth}")
                    continue
                if not req.get("method"):
                    continue

            inherited = get_folder_defaults(pth.parent)
            merged_req = _merge_defaults(inherited, req) if inherited else req
            merged_req["_source_path"] = req.get("_source_path")
            merged_req["_source_name"] = req.get("_source_name")
            merged_req["meta"] = req.get("meta") or {}
            requests.append(_normalize_request(merged_req, root))
        except Exception as e:
            warnings.append(f"Failed to parse {pth}: {e}")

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
        "path_params": req.get("path_params") or {},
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
