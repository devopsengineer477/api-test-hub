from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from ..contracts.openapi import list_operations, get_response_schema, find_operation


@dataclass
class CoverageSuggestion:
    priority: str  # high | medium | low
    area: str
    suggestion: str
    rationale: str
    related_operation: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "priority": self.priority,
            "area": self.area,
            "suggestion": self.suggestion,
            "rationale": self.rationale,
            "related_operation": self.related_operation,
        }


@dataclass
class CoverageReport:
    service: str
    total_operations: int
    covered_operations: int
    uncovered_operations: List[str] = field(default_factory=list)
    suggestions: List[CoverageSuggestion] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "service": self.service,
            "total_operations": self.total_operations,
            "covered_operations": self.covered_operations,
            "coverage_percent": round((self.covered_operations / self.total_operations * 100), 1) if self.total_operations else 0.0,
            "uncovered_operations": self.uncovered_operations,
            "suggestions": [s.to_dict() for s in self.suggestions],
        }

    def to_markdown(self) -> str:
        lines = []
        pct = (self.covered_operations / self.total_operations * 100) if self.total_operations else 0.0
        lines.append(f"# Coverage Suggestions: {self.service}")
        lines.append("")
        lines.append(f"- Operations: {self.covered_operations}/{self.total_operations} covered ({pct:.1f}%)")
        if self.uncovered_operations:
            lines.append(f"- Uncovered: {', '.join(self.uncovered_operations)}")
        lines.append("")
        if self.suggestions:
            lines.append("## Suggestions")
            for s in self.suggestions:
                op = f" ({s.related_operation})" if s.related_operation else ""
                lines.append(f"- **[{s.priority}] {s.area}{op}**: {s.suggestion}")
                lines.append(f"  - Why: {s.rationale}")
        else:
            lines.append("No suggestions.")
        return "\n".join(lines)


def suggest_coverage(
    spec: Dict[str, Any],
    *,
    service_name: str = "service",
    existing_flows: Optional[List[Dict[str, Any]]] = None,
) -> CoverageReport:
    """Deterministic coverage gap suggestions based on spec + existing flows."""
    ops = list_operations(spec)
    existing_flows = existing_flows or []

    covered_keys = _covered_operation_keys(existing_flows, service_name)
    suggestions: List[CoverageSuggestion] = []
    uncovered: List[str] = []

    for op in ops:
        op_key = _op_key(op["method"], op["path"])
        op_label = op.get("operationId") or op_key
        is_covered = op_key in covered_keys or (op.get("operationId") and op.get("operationId") in covered_keys)

        if not is_covered:
            uncovered.append(op_label)
            suggestions.append(CoverageSuggestion(
                priority="high",
                area="missing operation coverage",
                suggestion=f"Add a flow/contract test for {op_label} ({op['method']} {op['path']}).",
                rationale="Operation exists in spec but no matching flow was found.",
                related_operation=op_label,
            ))
            continue

        # Covered - suggest deeper cases
        responses = set(op.get("responses") or [])
        # Error/negative cases
        if "401" in responses or "403" in responses:
            suggestions.append(CoverageSuggestion(
                priority="high",
                area="auth negative test",
                suggestion=f"Add unauthorized/forbidden test for {op_label}.",
                rationale="Spec documents 401/403 but coverage analysis cannot confirm a negative auth test exists.",
                related_operation=op_label,
            ))
        if "400" in responses or "422" in responses:
            suggestions.append(CoverageSuggestion(
                priority="medium",
                area="validation negative test",
                suggestion=f"Add invalid-payload test for {op_label} (missing required field / bad type / boundary value).",
                rationale="Spec documents validation error response; negative tests catch regressions and bad error contracts.",
                related_operation=op_label,
            ))
        if "404" in responses:
            suggestions.append(CoverageSuggestion(
                priority="medium",
                area="not-found test",
                suggestion=f"Add not-found test for {op_label} (non-existent ID).",
                rationale="Spec documents 404; ensures missing-resource behavior stays stable.",
                related_operation=op_label,
            ))
        if "409" in responses:
            suggestions.append(CoverageSuggestion(
                priority="medium",
                area="conflict/state test",
                suggestion=f"Add conflict/state-transition test for {op_label}.",
                rationale="Spec documents 409; state conflicts are common cross-component bugs.",
                related_operation=op_label,
            ))

        # Schema-driven suggestions
        try:
            op_full = find_operation(spec, method=op["method"], path=op["path"])["operation"]
        except Exception:
            op_full = None
        if op_full:
            # Check request schema for boundaries
            from ..contracts.openapi import get_request_schema
            req_schema = get_request_schema(spec, op_full)
            if req_schema:
                suggestions.extend(_schema_suggestions(req_schema, op_label, "request"))
            # Check response schema
            for code in ("200", "201"):
                resp_schema = get_response_schema(spec, op_full, code)
                if resp_schema:
                    # Suggest checking enum/nullable/idempotency where relevant
                    if op["method"] in ("POST", "PUT"):
                        suggestions.append(CoverageSuggestion(
                            priority="low",
                            area="idempotency/duplicate",
                            suggestion=f"Consider idempotency/duplicate-request test for {op_label}.",
                            rationale="Write operations often create duplicate records or inconsistent state under retries.",
                            related_operation=op_label,
                        ))
                    break

    # Cross-component/auth suggestions
    suggestions.append(CoverageSuggestion(
        priority="medium",
        area="cross-component consistency",
        suggestion="Add at least one end-to-end flow that verifies data consistency across services after the write operation (create -> read from dependent service).",
        rationale="Your system is multi-component; single-endpoint tests miss propagation and mapping bugs.",
        related_operation=None,
    ))
    suggestions.append(CoverageSuggestion(
        priority="high",
        area="auth/token lifecycle",
        suggestion="Add an expired/invalid-token test per auth type used by this service.",
        rationale="Multiple auth/token-exchange models increase risk of stale-token and scope bugs.",
        related_operation=None,
    ))

    # Deduplicate by (area, suggestion)
    seen: Set[str] = set()
    deduped: List[CoverageSuggestion] = []
    for s in suggestions:
        k = s.area + "|" + s.suggestion
        if k in seen:
            continue
        seen.add(k)
        deduped.append(s)

    # Sort by priority
    prio = {"high": 0, "medium": 1, "low": 2}
    deduped.sort(key=lambda s: (prio.get(s.priority, 9), s.area))

    covered = len(ops) - len(uncovered)
    return CoverageReport(
        service=service_name,
        total_operations=len(ops),
        covered_operations=covered,
        uncovered_operations=uncovered,
        suggestions=deduped,
    )


def _op_key(method: str, path: str) -> str:
    return f"{method.upper()} {path}".strip()


def _covered_operation_keys(flows: List[Dict[str, Any]], service_name: str) -> Set[str]:
    keys: Set[str] = set()
    for flow in flows:
        for step in (flow.get("steps") or []) + (flow.get("cleanup") or []):
            req = step.get("request") or {}
            svc = req.get("service")
            if svc and svc != service_name:
                continue
            method = (req.get("method") or "GET").upper()
            path = req.get("path") or ""
            if path:
                # normalize template placeholders
                keys.add(_op_key(method, path))
                keys.add(_normalize_path_templates(_op_key(method, path)))
            # also allow explicit operationId
            op_id = step.get("operation_id") or step.get("operationId") or (step.get("contract") or {}).get("operation_id")
            if op_id:
                keys.add(str(op_id))
            # step name sometimes matches operationId
            name = step.get("name")
            if name:
                keys.add(name)
    return keys


def _normalize_path_templates(key: str) -> str:
    # {{orderId}} -> {orderId}
    import re
    return re.sub(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", r"{\1}", key)


def _schema_suggestions(schema: Dict[str, Any], op_label: str, context: str) -> List[CoverageSuggestion]:
    out: List[CoverageSuggestion] = []
    props = schema.get("properties") or {}
    required = schema.get("required") or []
    if required:
        out.append(CoverageSuggestion(
            priority="medium",
            area="required-field validation",
            suggestion=f"Add test for missing required {context} fields in {op_label} ({', '.join(required[:5])}{'...' if len(required)>5 else ''}).",
            rationale="Required fields are common breaking points for clients and contract drift.",
            related_operation=op_label,
        ))
    for name, prop in props.items():
        if not isinstance(prop, dict):
            continue
        if "enum" in prop:
            out.append(CoverageSuggestion(
                priority="low",
                area="enum boundary",
                suggestion=f"Add test for invalid enum value for '{name}' in {op_label}.",
                rationale="Enum constraints often drift between services; invalid values should return a stable error.",
                related_operation=op_label,
            ))
        if prop.get("type") in ("integer", "number") and ("minimum" in prop or "maximum" in prop):
            out.append(CoverageSuggestion(
                priority="low",
                area="numeric boundary",
                suggestion=f"Add boundary tests for '{name}' in {op_label} (min/max).",
                rationale="Boundary values catch off-by-one and validation mismatches.",
                related_operation=op_label,
            ))
    return out
