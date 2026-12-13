from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from jsonschema import Draft7Validator, Draft202012Validator, ValidationError

from .openapi import find_operation, get_response_schema, resolve_refs


@dataclass
class ValidationIssue:
    path: str
    message: str
    schema_path: str = ""
    severity: str = "error"  # error | warning

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.path,
            "message": self.message,
            "schema_path": self.schema_path,
            "severity": self.severity,
        }


@dataclass
class ValidationResult:
    ok: bool
    issues: List[ValidationIssue] = field(default_factory=list)
    schema_found: bool = False
    status_code: Optional[int] = None
    operation_id: Optional[str] = None
    method: Optional[str] = None
    path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "schema_found": self.schema_found,
            "status_code": self.status_code,
            "operation_id": self.operation_id,
            "method": self.method,
            "path": self.path,
            "issues": [i.to_dict() for i in self.issues],
            "error_count": sum(1 for i in self.issues if i.severity == "error"),
            "warning_count": sum(1 for i in self.issues if i.severity == "warning"),
        }


def _normalize_openapi_schema(schema: Any) -> Any:
    """Normalize common OpenAPI 3.0 schema quirks for jsonschema validation.

    - nullable: true -> add 'null' to type
    - type as string stays as-is
    This is not a full OA3->JSONSchema converter, but covers common cases.
    """
    if isinstance(schema, dict):
        s = {k: _normalize_openapi_schema(v) for k, v in schema.items()}
        if s.get("nullable") is True and "type" in s:
            t = s["type"]
            if isinstance(t, str) and t != "null":
                s["type"] = [t, "null"]
            elif isinstance(t, list) and "null" not in t:
                s["type"] = t + ["null"]
        # OpenAPI 'example'/'examples'/'xml'/'externalDocs' are fine to leave.
        return s
    if isinstance(schema, list):
        return [_normalize_openapi_schema(v) for v in schema]
    return schema


def _pick_validator(schema: Dict[str, Any]):
    # Heuristic: if $schema declares draft 2020-12 or openapi 3.1 style, use 202012.
    schema_uri = schema.get("$schema", "")
    if "2020-12" in schema_uri:
        return Draft202012Validator
    return Draft7Validator


def validate_schema(instance: Any, schema: Dict[str, Any]) -> List[ValidationIssue]:
    """Validate an instance against a JSON schema. Returns issues (empty = ok)."""
    normalized = _normalize_openapi_schema(schema)
    # Remove top-level $schema that may confuse validator selection in some cases
    # but keep it if meaningful.
    validator_cls = _pick_validator(normalized)
    try:
        validator = validator_cls(normalized)
    except Exception as e:
        return [
            ValidationIssue(
                path="$",
                message=f"Invalid schema: {e.__class__.__name__}: {e}",
                severity="error",
            )
        ]

    issues: List[ValidationIssue] = []
    for err in sorted(validator.iter_errors(instance), key=lambda e: list(e.path)):
        path = "$" + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in err.absolute_path)
        schema_path = "#/" + "/".join(str(p) for p in err.absolute_schema_path)
        issues.append(
            ValidationIssue(
                path=path,
                message=err.message,
                schema_path=schema_path,
                severity="error",
            )
        )
    return issues


def validate_response(
    spec: Dict[str, Any],
    *,
    status_code: int,
    body: Any,
    operation_id: Optional[str] = None,
    method: Optional[str] = None,
    path: Optional[str] = None,
    allow_undocumented_status: bool = False,
) -> ValidationResult:
    """Validate an HTTP response body against an OpenAPI operation's response schema."""
    op_info = find_operation(spec, operation_id=operation_id, method=method, path=path)
    op = op_info["operation"]
    op_id = op.get("operationId")
    m = op_info["method"]
    p = op_info["path"]

    result = ValidationResult(
        ok=True,
        status_code=status_code,
        operation_id=op_id,
        method=m,
        path=p,
    )

    schema = get_response_schema(spec, op, status_code)
    if schema is None:
        # Check if the status code is documented at all
        responses = op.get("responses") or {}
        documented = list(responses.keys())
        if str(status_code) not in responses and f"{str(status_code)[0]}XX" not in responses and "default" not in responses:
            msg = f"No response schema/status documented for HTTP {status_code}. Documented: {documented}"
            result.issues.append(
                ValidationIssue(path="$", message=msg, severity="warning" if allow_undocumented_status else "error")
            )
            result.ok = allow_undocumented_status
            result.schema_found = False
            return result
        # Status documented but no schema (e.g. 204)
        result.schema_found = False
        result.ok = True
        return result

    result.schema_found = True
    issues = validate_schema(body, schema)
    result.issues = issues
    result.ok = len([i for i in issues if i.severity == "error"]) == 0
    return result
