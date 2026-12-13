from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml


class OpenAPIError(ValueError):
    pass


def load_spec(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise OpenAPIError(f"Spec file not found: {path}")
    text = p.read_text(encoding="utf-8")
    try:
        if p.suffix.lower() == ".json":
            data = json.loads(text)
        else:
            data = yaml.safe_load(text)
    except Exception as e:
        raise OpenAPIError(f"Failed to parse spec '{path}': {e}") from e
    if not isinstance(data, dict):
        raise OpenAPIError(f"Spec root must be a mapping: {path}")
    data.setdefault("_source_path", str(p))
    return data


def spec_info(spec: Dict[str, Any]) -> Dict[str, Any]:
    info = spec.get("info") or {}
    return {
        "title": info.get("title"),
        "version": info.get("version"),
        "openapi": spec.get("openapi"),
        "source_path": spec.get("_source_path"),
    }


def list_operations(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    ops: List[Dict[str, Any]] = []
    paths = spec.get("paths") or {}
    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        for method in ("get", "post", "put", "patch", "delete", "head", "options"):
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            ops.append(
                {
                    "operationId": op.get("operationId"),
                    "method": method.upper(),
                    "path": path,
                    "summary": op.get("summary"),
                    "tags": op.get("tags") or [],
                    "responses": sorted((op.get("responses") or {}).keys()),
                }
            )
    return ops


def find_operation(
    spec: Dict[str, Any],
    *,
    operation_id: Optional[str] = None,
    method: Optional[str] = None,
    path: Optional[str] = None,
) -> Dict[str, Any]:
    """Find an operation by operationId, or by method+path.

    Returns a dict with keys: method, path, operation, path_item.
    """
    paths = spec.get("paths") or {}

    if operation_id:
        for p, path_item in paths.items():
            if not isinstance(path_item, dict):
                continue
            for m in ("get", "post", "put", "patch", "delete", "head", "options"):
                op = path_item.get(m)
                if isinstance(op, dict) and op.get("operationId") == operation_id:
                    return {"method": m.upper(), "path": p, "operation": op, "path_item": path_item}
        raise OpenAPIError(f"operationId not found: {operation_id!r}")

    if method and path:
        m = method.lower()
        path_item = paths.get(path)
        if not isinstance(path_item, dict):
            # try normalized path match (ignore trailing slash differences)
            path_item = _find_path_item(paths, path)
        if not isinstance(path_item, dict):
            raise OpenAPIError(f"Path not found in spec: {path!r}")
        op = path_item.get(m)
        if not isinstance(op, dict):
            available = [k.upper() for k in ("get","post","put","patch","delete","head","options") if k in path_item]
            raise OpenAPIError(f"Method {method.upper()} not found for path {path!r}. Available: {available}")
        return {"method": m.upper(), "path": path, "operation": op, "path_item": path_item}

    raise OpenAPIError("find_operation requires operation_id or (method and path)")


def _find_path_item(paths: Dict[str, Any], target: str) -> Optional[Dict[str, Any]]:
    # Exact normalized
    t = target.rstrip("/") or "/"
    for p, item in paths.items():
        if (p.rstrip("/") or "/") == t:
            return item
    # Template match (very simple): /orders/{id} matches /orders/123
    for p, item in paths.items():
        if _path_template_match(p, target):
            return item
    return None


def _path_template_match(template: str, actual: str) -> bool:
    t_parts = [x for x in template.strip("/").split("/") if x != ""]
    a_parts = [x for x in actual.strip("/").split("/") if x != ""]
    if len(t_parts) != len(a_parts):
        return False
    for tp, ap in zip(t_parts, a_parts):
        if tp.startswith("{") and tp.endswith("}"):
            continue
        if tp != ap:
            return False
    return True


def get_response_schema(
    spec: Dict[str, Any],
    operation: Dict[str, Any],
    status_code: int | str,
) -> Optional[Dict[str, Any]]:
    """Return the JSON schema for a response status code, or None if not specified."""
    responses = operation.get("responses") or {}
    # try exact, then '2XX'/default etc.
    resp_obj = responses.get(str(status_code))
    if resp_obj is None:
        # try wildcard like "2XX"
        cls = f"{str(status_code)[0]}XX"
        resp_obj = responses.get(cls)
    if resp_obj is None:
        resp_obj = responses.get("default")
    if not isinstance(resp_obj, dict):
        return None

    resp_obj = resolve_ref(spec, resp_obj)
    content = resp_obj.get("content") or {}
    # prefer application/json
    for ct in ("application/json", "application/problem+json"):
        if ct in content:
            media = content[ct]
            if isinstance(media, dict) and "schema" in media:
                return resolve_refs(spec, media["schema"])
    # any json-like content type
    for ct, media in content.items():
        if "json" in ct and isinstance(media, dict) and "schema" in media:
            return resolve_refs(spec, media["schema"])
    # no content/schema defined
    return None


def get_request_schema(spec: Dict[str, Any], operation: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rb = operation.get("requestBody")
    if not isinstance(rb, dict):
        return None
    rb = resolve_ref(spec, rb)
    content = rb.get("content") or {}
    for ct in ("application/json", "application/problem+json"):
        if ct in content:
            media = content[ct]
            if isinstance(media, dict) and "schema" in media:
                return resolve_refs(spec, media["schema"])
    for ct, media in content.items():
        if "json" in ct and isinstance(media, dict) and "schema" in media:
            return resolve_refs(spec, media["schema"])
    return None


def resolve_ref(spec: Dict[str, Any], obj: Any) -> Any:
    """Resolve a single $ref (shallow)."""
    if not isinstance(obj, dict):
        return obj
    ref = obj.get("$ref")
    if not isinstance(ref, str):
        return obj
    return _lookup_ref(spec, ref)


def resolve_refs(spec: Dict[str, Any], obj: Any, _depth: int = 0, _seen: Optional[set] = None) -> Any:
    """Recursively resolve $ref pointers in a schema/object (local refs only).

    Returns a deep-copied structure with refs inlined (cycle-safe).
    """
    if _depth > 30:
        return obj
    if _seen is None:
        _seen = set()

    if isinstance(obj, dict):
        if "$ref" in obj and isinstance(obj["$ref"], str):
            ref = obj["$ref"]
            if ref in _seen:
                # Cycle: leave as-is but annotate
                return {"$ref": ref, "_cycle": True}
            _seen2 = set(_seen)
            _seen2.add(ref)
            resolved = _lookup_ref(spec, ref)
            return resolve_refs(spec, copy.deepcopy(resolved), _depth + 1, _seen2)
        return {k: resolve_refs(spec, v, _depth + 1, _seen) for k, v in obj.items()}
    if isinstance(obj, list):
        return [resolve_refs(spec, v, _depth + 1, _seen) for v in obj]
    return obj


def _lookup_ref(spec: Dict[str, Any], ref: str) -> Any:
    if not ref.startswith("#/"):
        # External refs not supported in v0.1
        raise OpenAPIError(
            f"Unsupported $ref '{ref}'. Only local refs (#/...) are supported in v0.1."
        )
    parts = ref[2:].split("/")
    cur: Any = spec
    for raw_part in parts:
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise OpenAPIError(f"Could not resolve $ref '{ref}' (missing segment '{part}')")
    return cur
