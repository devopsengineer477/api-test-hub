from __future__ import annotations

from typing import Any, Dict, List, Optional

from .openapi import list_operations, load_spec, find_operation, get_request_schema, resolve_refs


def _example_for_schema(schema: Dict[str, Any], depth: int = 0) -> Any:
    """Generate a small example value from a JSON schema (best-effort)."""
    if depth > 5:
        return None
    if not isinstance(schema, dict):
        return "value"

    if "example" in schema:
        return schema["example"]
    if "examples" in schema and isinstance(schema["examples"], list) and schema["examples"]:
        return schema["examples"][0]
    if "default" in schema:
        return schema["default"]
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        return schema["enum"][0]

    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0] if t else "string")

    if t == "object" or (t is None and "properties" in schema):
        props = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        out: Dict[str, Any] = {}
        for name, prop_schema in props.items():
            if name in required or depth == 0:
                out[name] = _example_for_schema(prop_schema if isinstance(prop_schema, dict) else {}, depth + 1)
        return out
    if t == "array":
        items = schema.get("items") or {}
        if isinstance(items, dict):
            return [_example_for_schema(items, depth + 1)]
        return []
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return True
    if t == "string":
        fmt = schema.get("format")
        if fmt == "date-time":
            return "2026-01-01T00:00:00Z"
        if fmt == "date":
            return "2026-01-01"
        if fmt == "uuid":
            return "00000000-0000-0000-0000-000000000000"
        if fmt == "email":
            return "user@example.com"
        return "string"

    # oneOf/anyOf/allOf fallback
    for key in ("oneOf", "anyOf", "allOf"):
        if key in schema and isinstance(schema[key], list) and schema[key]:
            first = schema[key][0]
            if isinstance(first, dict):
                return _example_for_schema(first, depth + 1)

    return "value"


def generate_flow_from_openapi(
    spec: Dict[str, Any],
    *,
    service_name: str = "service",
    auth_profile: str = "default",
    env: str = "staging",
    include_operations: Optional[List[str]] = None,  # operationIds
    include_methods: Optional[List[str]] = None,
    max_operations: int = 20,
) -> Dict[str, Any]:
    """Generate a flow YAML skeleton from an OpenAPI spec.

    This is a deterministic starting point. Review and enrich with real data,
    business assertions, and cross-component dependencies.
    """
    ops = list_operations(spec)
    methods_filter = {m.upper() for m in include_methods} if include_methods else None
    opid_filter = set(include_operations) if include_operations else None

    steps: List[Dict[str, Any]] = []
    for op_summary in ops:
        if opid_filter and op_summary.get("operationId") not in opid_filter:
            continue
        if methods_filter and op_summary["method"] not in methods_filter:
            continue
        if len(steps) >= max_operations:
            break

        op_full = find_operation(spec, method=op_summary["method"], path=op_summary["path"])
        op = op_full["operation"]
        op_id = op.get("operationId") or f"{op_summary['method'].lower()}_{op_summary['path'].strip('/').replace('/', '_').replace('{','').replace('}','')}"
        step: Dict[str, Any] = {
            "name": op_id,
            "description": op.get("summary") or f"{op_summary['method']} {op_summary['path']}",
            "request": {
                "service": service_name,
                "method": op_summary["method"],
                "path": _path_with_placeholders(op_summary["path"]),
                "auth_profile": auth_profile,
            },
        }

        # Request body example
        req_schema = get_request_schema(spec, op)
        if req_schema and op_summary["method"] in ("POST", "PUT", "PATCH"):
            step["request"]["json"] = _example_for_schema(req_schema)

        # Basic assertion from first 2xx response
        status = _pick_success_status(op)
        step["assert"] = {"status": status}

        # Add extract hint for common ID fields
        resp_schema = _pick_response_schema(spec, op)
        if isinstance(resp_schema, dict):
            props = resp_schema.get("properties") or {}
            if "id" in props:
                step["extract"] = {"id": "$.id"}

        steps.append(step)

    flow: Dict[str, Any] = {
        "name": f"{service_name}_contract_smoke",
        "description": f"Generated contract smoke flow for {service_name}. REVIEW and enrich before use.",
        "version": 1,
        "env": env,
        "variables": {},
        "steps": steps,
    }
    return flow


def _path_with_placeholders(path: str) -> str:
    # /orders/{orderId} -> /orders/{{orderId}} so it fits flow templating
    out = []
    i = 0
    while i < len(path):
        if path[i] == "{":
            j = path.find("}", i)
            if j != -1:
                name = path[i + 1 : j]
                out.append("{{" + name + "}}")
                i = j + 1
                continue
        out.append(path[i])
        i += 1
    return "".join(out)


def _pick_success_status(op: Dict[str, Any]) -> int:
    responses = op.get("responses") or {}
    for code in ("200", "201", "202", "204"):
        if code in responses:
            return int(code)
    for code in responses.keys():
        if str(code).startswith("2"):
            try:
                return int(code)
            except ValueError:
                pass
    return 200


def _pick_response_schema(spec: Dict[str, Any], op: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from .openapi import get_response_schema
    for code in ("200", "201", "202", "204", "2XX"):
        schema = get_response_schema(spec, op, code)
        if schema:
            return schema
    return None
