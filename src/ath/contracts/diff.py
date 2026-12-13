from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .openapi import list_operations, load_spec, resolve_refs, get_response_schema, get_request_schema, find_operation


@dataclass
class Change:
    kind: str           # breaking | non_breaking | info
    category: str       # endpoint | parameter | request_body | response | schema | meta
    location: str       # human-readable location
    message: str
    old: Any = None
    new: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "category": self.category,
            "location": self.location,
            "message": self.message,
            "old": self.old,
            "new": self.new,
        }


@dataclass
class DiffReport:
    source_old: str
    source_new: str
    breaking: List[Change] = field(default_factory=list)
    non_breaking: List[Change] = field(default_factory=list)
    info: List[Change] = field(default_factory=list)

    @property
    def has_breaking(self) -> bool:
        return len(self.breaking) > 0

    def all_changes(self) -> List[Change]:
        return self.breaking + self.non_breaking + self.info

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_old": self.source_old,
            "source_new": self.source_new,
            "summary": {
                "breaking": len(self.breaking),
                "non_breaking": len(self.non_breaking),
                "info": len(self.info),
                "total": len(self.all_changes()),
                "has_breaking": self.has_breaking,
            },
            "breaking": [c.to_dict() for c in self.breaking],
            "non_breaking": [c.to_dict() for c in self.non_breaking],
            "info": [c.to_dict() for c in self.info],
        }

    def add(self, kind: str, change: Change) -> None:
        if kind == "breaking":
            self.breaking.append(change)
        elif kind == "non_breaking":
            self.non_breaking.append(change)
        else:
            self.info.append(change)

    def to_markdown(self) -> str:
        lines: List[str] = []
        lines.append("# Contract Diff Report")
        lines.append("")
        lines.append(f"- Old: `{self.source_old}`")
        lines.append(f"- New: `{self.source_new}`")
        lines.append(f"- Breaking: **{len(self.breaking)}** | Non-breaking: {len(self.non_breaking)} | Info: {len(self.info)}")
        lines.append("")
        if self.breaking:
            lines.append("## Breaking changes")
            for c in self.breaking:
                lines.append(f"- **{c.location}**: {c.message}")
            lines.append("")
        if self.non_breaking:
            lines.append("## Non-breaking changes")
            for c in self.non_breaking:
                lines.append(f"- **{c.location}**: {c.message}")
            lines.append("")
        if self.info:
            lines.append("## Informational")
            for c in self.info:
                lines.append(f"- **{c.location}**: {c.message}")
            lines.append("")
        if not self.all_changes():
            lines.append("No changes detected.")
        return "\n".join(lines)


def diff_openapi(old_spec: Dict[str, Any], new_spec: Dict[str, Any]) -> DiffReport:
    """Compare two OpenAPI specs and classify changes."""
    report = DiffReport(
        source_old=old_spec.get("_source_path") or old_spec.get("info", {}).get("version", "old"),
        source_new=new_spec.get("_source_path") or new_spec.get("info", {}).get("version", "new"),
    )

    old_ops = _ops_by_key(old_spec)
    new_ops = _ops_by_key(new_spec)

    old_keys = set(old_ops.keys())
    new_keys = set(new_ops.keys())

    # Removed endpoints/operations -> breaking
    for key in sorted(old_keys - new_keys):
        m, p = key
        report.breaking.append(Change(
            kind="breaking", category="endpoint", location=f"{m} {p}",
            message="Operation removed (existing consumers may break).",
            old=key, new=None,
        ))

    # Added endpoints -> non-breaking
    for key in sorted(new_keys - old_keys):
        m, p = key
        report.non_breaking.append(Change(
            kind="non_breaking", category="endpoint", location=f"{m} {p}",
            message="Operation added.",
            old=None, new=key,
        ))

    # Common operations -> compare
    for key in sorted(old_keys & new_keys):
        m, p = key
        _diff_operation(report, f"{m} {p}", old_spec, new_spec, old_ops[key], new_ops[key])

    # Meta
    old_ver = (old_spec.get("info") or {}).get("version")
    new_ver = (new_spec.get("info") or {}).get("version")
    if old_ver != new_ver:
        report.info.append(Change(
            kind="info", category="meta", location="info.version",
            message=f"Version changed: {old_ver!r} -> {new_ver!r}",
            old=old_ver, new=new_ver,
        ))

    return report


def _ops_by_key(spec: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    out: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for op in list_operations(spec):
        out[(op["method"], op["path"])] = op
    return out


def _diff_operation(
    report: DiffReport,
    loc: str,
    old_spec: Dict[str, Any],
    new_spec: Dict[str, Any],
    old_op_summary: Dict[str, Any],
    new_op_summary: Dict[str, Any],
) -> None:
    # Load full operation objects
    old_full = find_operation(old_spec, method=old_op_summary["method"], path=old_op_summary["path"])["operation"]
    new_full = find_operation(new_spec, method=new_op_summary["method"], path=new_op_summary["path"])["operation"]

    # Compare request body schemas
    old_req = get_request_schema(old_spec, old_full)
    new_req = get_request_schema(new_spec, new_full)
    if old_req is not None or new_req is not None:
        _diff_schema(report, f"{loc} requestBody", old_req, new_req, context="request")

    # Compare responses by status code
    old_responses = old_full.get("responses") or {}
    new_responses = new_full.get("responses") or {}
    all_codes = sorted(set(old_responses.keys()) | set(new_responses.keys()))
    for code in all_codes:
        if code not in old_responses:
            report.non_breaking.append(Change(
                kind="non_breaking", category="response", location=f"{loc} response {code}",
                message=f"Response {code} added.",
            ))
            continue
        if code not in new_responses:
            # Removing a success response is breaking; removing an error may be less so.
            kind = "breaking" if str(code).startswith("2") else "info"
            report.add(kind, Change(
                kind=kind, category="response", location=f"{loc} response {code}",
                message=f"Response {code} removed.",
                old=code, new=None,
            ))
            continue

        old_schema = get_response_schema(old_spec, old_full, code)
        new_schema = get_response_schema(new_spec, new_full, code)
        if old_schema is not None or new_schema is not None:
            _diff_schema(report, f"{loc} response {code}", old_schema, new_schema, context="response")

    # Parameter diff (simple)
    _diff_parameters(report, loc, old_full.get("parameters") or [], new_full.get("parameters") or [])


def _diff_parameters(report: DiffReport, loc: str, old_params: List[Any], new_params: List[Any]) -> None:
    def key(p: Any) -> Tuple[str, str]:
        if isinstance(p, dict):
            return (str(p.get("in", "")), str(p.get("name", "")))
        return ("", "")

    old_map = {key(p): p for p in old_params if isinstance(p, dict)}
    new_map = {key(p): p for p in new_params if isinstance(p, dict)}

    for k in sorted(set(old_map) - set(new_map)):
        p = old_map[k]
        kind = "breaking" if p.get("required") else "info"
        report.add(kind, Change(
            kind=kind, category="parameter", location=f"{loc} param {k[0]}:{k[1]}",
            message="Parameter removed.",
            old=k,
        ))
    for k in sorted(set(new_map) - set(old_map)):
        p = new_map[k]
        if p.get("required"):
            report.breaking.append(Change(
                kind="breaking", category="parameter", location=f"{loc} param {k[0]}:{k[1]}",
                message="New required parameter added (existing clients may not send it).",
                new=k,
            ))
        else:
            report.non_breaking.append(Change(
                kind="non_breaking", category="parameter", location=f"{loc} param {k[0]}:{k[1]}",
                message="New optional parameter added.",
                new=k,
            ))
    for k in sorted(set(old_map) & set(new_map)):
        o, n = old_map[k], new_map[k]
        if bool(o.get("required")) != bool(n.get("required")):
            if n.get("required"):
                report.breaking.append(Change(
                    kind="breaking", category="parameter", location=f"{loc} param {k[0]}:{k[1]}",
                    message="Parameter became required.",
                    old=o.get("required"), new=n.get("required"),
                ))
            else:
                report.non_breaking.append(Change(
                    kind="non_breaking", category="parameter", location=f"{loc} param {k[0]}:{k[1]}",
                    message="Parameter became optional.",
                    old=o.get("required"), new=n.get("required"),
                ))


def _diff_schema(
    report: DiffReport,
    loc: str,
    old_schema: Optional[Dict[str, Any]],
    new_schema: Optional[Dict[str, Any]],
    *,
    context: str,  # request | response
) -> None:
    if old_schema is None and new_schema is None:
        return
    if old_schema is None and new_schema is not None:
        report.non_breaking.append(Change(
            kind="non_breaking", category="schema", location=loc,
            message="Schema added.",
        ))
        return
    if old_schema is not None and new_schema is None:
        kind = "breaking" if context == "response" else "info"
        report.add(kind, Change(
            kind=kind, category="schema", location=loc,
            message="Schema removed.",
        ))
        return

    assert old_schema is not None and new_schema is not None
    _diff_schema_node(report, loc, old_schema, new_schema, context=context)


def _diff_schema_node(
    report: DiffReport,
    loc: str,
    old: Dict[str, Any],
    new: Dict[str, Any],
    *,
    context: str,
) -> None:
    # Type change
    old_type = old.get("type")
    new_type = new.get("type")
    if old_type != new_type and (old_type is not None or new_type is not None):
        report.breaking.append(Change(
            kind="breaking", category="schema", location=loc,
            message=f"Type changed: {old_type!r} -> {new_type!r}.",
            old=old_type, new=new_type,
        ))

    # Enum changes
    old_enum = old.get("enum")
    new_enum = new.get("enum")
    if isinstance(old_enum, list) and isinstance(new_enum, list):
        removed = [v for v in old_enum if v not in new_enum]
        added = [v for v in new_enum if v not in old_enum]
        if removed:
            # Removing enum values is breaking for responses (client may see them) and for requests (client may send them?) - treat as breaking.
            report.breaking.append(Change(
                kind="breaking", category="schema", location=f"{loc}.enum",
                message=f"Enum values removed: {removed!r}.",
                old=old_enum, new=new_enum,
            ))
        if added:
            # Added enum values: breaking for consumers that do strict validation on responses? Often breaking.
            kind = "breaking" if context == "response" else "non_breaking"
            report.add(kind, Change(
                kind=kind, category="schema", location=f"{loc}.enum",
                message=f"Enum values added: {added!r}." + (" (strict consumers may reject unknown values)" if kind == "breaking" else ""),
                old=old_enum, new=new_enum,
            ))

    # Required changes (object)
    old_required = set(old.get("required") or []) if isinstance(old.get("required"), list) else set()
    new_required = set(new.get("required") or []) if isinstance(new.get("required"), list) else set()
    for field in sorted(new_required - old_required):
        # New required field in request = breaking for clients (must now send). In response = non-breaking (server promises more).
        if context == "request":
            report.breaking.append(Change(
                kind="breaking", category="schema", location=f"{loc}.{field}",
                message="Field became required in request (clients must now send it).",
                old=False, new=True,
            ))
        else:
            report.non_breaking.append(Change(
                kind="non_breaking", category="schema", location=f"{loc}.{field}",
                message="Field became required in response (server now guarantees it).",
                old=False, new=True,
            ))
    for field in sorted(old_required - new_required):
        if context == "request":
            report.non_breaking.append(Change(
                kind="non_breaking", category="schema", location=f"{loc}.{field}",
                message="Field no longer required in request.",
                old=True, new=False,
            ))
        else:
            report.breaking.append(Change(
                kind="breaking", category="schema", location=f"{loc}.{field}",
                message="Field no longer required in response (clients may rely on it).",
                old=True, new=False,
            ))

    # Properties
    old_props = old.get("properties") or {}
    new_props = new.get("properties") or {}
    if isinstance(old_props, dict) and isinstance(new_props, dict):
        for name in sorted(set(old_props) - set(new_props)):
            # Removed property
            was_required = name in old_required
            if context == "response":
                kind = "breaking" if was_required else "breaking"  # removed response field is usually breaking
                report.breaking.append(Change(
                    kind="breaking", category="schema", location=f"{loc}.{name}",
                    message="Property removed from response (consumers may depend on it).",
                    old=name, new=None,
                ))
            else:
                # removed from request: clients may still send it; usually non-breaking but can be flagged
                report.non_breaking.append(Change(
                    kind="non_breaking", category="schema", location=f"{loc}.{name}",
                    message="Property removed from request schema.",
                    old=name, new=None,
                ))
        for name in sorted(set(new_props) - set(old_props)):
            if context == "request" and name in new_required:
                # already handled by required diff
                pass
            elif context == "request":
                report.non_breaking.append(Change(
                    kind="non_breaking", category="schema", location=f"{loc}.{name}",
                    message="New property added to request schema.",
                    old=None, new=name,
                ))
            else:
                report.non_breaking.append(Change(
                    kind="non_breaking", category="schema", location=f"{loc}.{name}",
                    message="New property added to response schema.",
                    old=None, new=name,
                ))

        for name in sorted(set(old_props) & set(new_props)):
            if isinstance(old_props[name], dict) and isinstance(new_props[name], dict):
                _diff_schema_node(report, f"{loc}.{name}", old_props[name], new_props[name], context=context)

    # Array items
    old_items = old.get("items")
    new_items = new.get("items")
    if isinstance(old_items, dict) and isinstance(new_items, dict):
        _diff_schema_node(report, f"{loc}[]", old_items, new_items, context=context)
