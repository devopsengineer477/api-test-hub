from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..core.expr import extract_dot_path, render_templates


@dataclass
class AssertionResult:
    name: str
    passed: bool
    message: str
    expected: Any = None
    actual: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "passed": self.passed,
            "message": self.message,
            "expected": self.expected,
            "actual": self.actual,
        }


def _as_list(value: Any) -> List[Any]:
    if isinstance(value, list):
        return value
    return [value]


def evaluate_assertions(
    spec: Optional[Dict[str, Any]],
    *,
    status_code: int,
    headers: Dict[str, str],
    body: Any,
    variables: Dict[str, Any],
    context_name: str = "response",
) -> List[AssertionResult]:
    """Evaluate an assertion spec against a response.

    Returns a list of AssertionResult. Empty spec -> no assertions (passes by default).
    """
    results: List[AssertionResult] = []
    if not spec:
        return results
    if not isinstance(spec, dict):
        results.append(
            AssertionResult(
                name=f"{context_name}.spec",
                passed=False,
                message="Assertion spec must be a mapping",
                expected="mapping",
                actual=type(spec).__name__,
            )
        )
        return results

    # Render templates in the spec using current variables (so expected values can reference {{vars}}).
    rendered = render_templates(spec, variables)

    # --- status ---
    if "status" in rendered:
        expected_status = rendered["status"]
        allowed = _as_list(expected_status)
        passed = status_code in allowed
        results.append(
            AssertionResult(
                name=f"{context_name}.status",
                passed=passed,
                message=(
                    f"Status {status_code} matches expected {allowed}"
                    if passed
                    else f"Status {status_code} not in expected {allowed}"
                ),
                expected=allowed,
                actual=status_code,
            )
        )

    # --- headers ---
    header_asserts = rendered.get("headers") or {}
    if isinstance(header_asserts, dict):
        # normalize response headers for case-insensitive lookup
        lower_headers = {k.lower(): v for k, v in headers.items()}
        for header_name, rule in header_asserts.items():
            actual = lower_headers.get(str(header_name).lower())
            results.extend(
                _evaluate_rule(
                    rule,
                    actual=actual,
                    name=f"{context_name}.header.{header_name}",
                    variables=variables,
                    already_rendered=True,
                )
            )

    # --- body ---
    body_asserts = rendered.get("body")
    if isinstance(body_asserts, list):
        for i, item in enumerate(body_asserts):
            if not isinstance(item, dict):
                results.append(
                    AssertionResult(
                        name=f"{context_name}.body[{i}]",
                        passed=False,
                        message="Body assertion item must be a mapping with 'path' and a rule",
                        actual=item,
                    )
                )
                continue
            path = item.get("path", "$")
            actual = extract_dot_path(body, str(path))
            # The rule is the item itself minus 'path'
            rule = {k: v for k, v in item.items() if k != "path"}
            results.extend(
                _evaluate_rule(
                    rule,
                    actual=actual,
                    name=f"{context_name}.body{path}",
                    variables=variables,
                    already_rendered=True,
                )
            )
    elif isinstance(body_asserts, dict):
        # Single body rule against the whole body (or with 'path')
        if "path" in body_asserts:
            path = body_asserts["path"]
            actual = extract_dot_path(body, str(path))
            rule = {k: v for k, v in body_asserts.items() if k != "path"}
            results.extend(
                _evaluate_rule(
                    rule,
                    actual=actual,
                    name=f"{context_name}.body{path}",
                    variables=variables,
                    already_rendered=True,
                )
            )
        else:
            # Treat as a rule on the whole body
            results.extend(
                _evaluate_rule(
                    body_asserts,
                    actual=body,
                    name=f"{context_name}.body",
                    variables=variables,
                    already_rendered=True,
                )
            )

    # --- json (alias for body) ---
    if "json" in rendered and "body" not in rendered:
        # convenience alias
        return results + evaluate_assertions(
            {"body": rendered["json"]},
            status_code=status_code,
            headers=headers,
            body=body,
            variables=variables,
            context_name=context_name,
        )

    return results


def _evaluate_rule(
    rule: Any,
    *,
    actual: Any,
    name: str,
    variables: Dict[str, Any],
    already_rendered: bool = False,
) -> List[AssertionResult]:
    """Evaluate a single rule (or dict of operators) against an actual value."""
    if not already_rendered:
        rule = render_templates(rule, variables)

    # Shorthand: scalar means equals
    if not isinstance(rule, dict):
        passed = actual == rule
        return [
            AssertionResult(
                name=name,
                passed=passed,
                message=f"Expected {rule!r}, got {actual!r}" if not passed else "Equals",
                expected=rule,
                actual=actual,
            )
        ]

    results: List[AssertionResult] = []

    if "equals" in rule:
        exp = rule["equals"]
        passed = actual == exp
        results.append(
            AssertionResult(name=f"{name}.equals", passed=passed,
                             message="Equals" if passed else f"Expected {exp!r}, got {actual!r}",
                             expected=exp, actual=actual)
        )

    if "not_equals" in rule:
        exp = rule["not_equals"]
        passed = actual != exp
        results.append(
            AssertionResult(name=f"{name}.not_equals", passed=passed,
                             message="Not equals" if passed else f"Expected value != {exp!r}, but got {actual!r}",
                             expected=exp, actual=actual)
        )

    if "contains" in rule:
        exp = rule["contains"]
        passed = False
        if isinstance(actual, str) and isinstance(exp, str):
            passed = exp in actual
        elif isinstance(actual, list):
            passed = exp in actual
        elif isinstance(actual, dict):
            passed = exp in actual
        results.append(
            AssertionResult(name=f"{name}.contains", passed=passed,
                             message="Contains" if passed else f"Expected {actual!r} to contain {exp!r}",
                             expected=exp, actual=actual)
        )

    if "not_contains" in rule:
        exp = rule["not_contains"]
        passed = True
        if isinstance(actual, str) and isinstance(exp, str):
            passed = exp not in actual
        elif isinstance(actual, list):
            passed = exp not in actual
        elif isinstance(actual, dict):
            passed = exp not in actual
        results.append(
            AssertionResult(name=f"{name}.not_contains", passed=passed,
                             message="Does not contain" if passed else f"Expected {actual!r} to not contain {exp!r}",
                             expected=exp, actual=actual)
        )

    if "exists" in rule:
        should_exist = bool(rule["exists"])
        exists = actual is not None
        passed = exists == should_exist
        results.append(
            AssertionResult(name=f"{name}.exists", passed=passed,
                             message=("Exists" if exists else "Does not exist") if passed
                             else (f"Expected to exist but was missing" if should_exist else f"Expected to be missing but got {actual!r}"),
                             expected=should_exist, actual=exists)
        )

    if "not_empty" in rule:
        should = bool(rule["not_empty"])
        is_empty = actual is None or actual == "" or actual == [] or actual == {}
        passed = (not is_empty) == should
        results.append(
            AssertionResult(name=f"{name}.not_empty", passed=passed,
                             message="Not empty" if passed else f"Expected non-empty value, got {actual!r}",
                             expected=should, actual=actual)
        )

    if "regex" in rule:
        pattern = str(rule["regex"])
        passed = isinstance(actual, str) and re.search(pattern, actual) is not None
        results.append(
            AssertionResult(name=f"{name}.regex", passed=passed,
                             message="Matches regex" if passed else f"Expected {actual!r} to match /{pattern}/",
                             expected=pattern, actual=actual)
        )

    for op in ("gt", "gte", "lt", "lte"):
        if op in rule:
            exp = rule[op]
            try:
                a_num = float(actual) if not isinstance(actual, bool) else actual
                e_num = float(exp) if not isinstance(exp, bool) else exp
                cmp_passed = {
                    "gt": a_num > e_num,
                    "gte": a_num >= e_num,
                    "lt": a_num < e_num,
                    "lte": a_num <= e_num,
                }[op]
            except Exception:
                cmp_passed = False
            results.append(
                AssertionResult(name=f"{name}.{op}", passed=cmp_passed,
                                 message=f"{op} {exp!r}" if cmp_passed else f"Expected {actual!r} {op} {exp!r}",
                                 expected=exp, actual=actual)
            )

    if "length" in rule:
        exp = rule["length"]
        try:
            actual_len = len(actual)  # type: ignore[arg-type]
        except Exception:
            actual_len = None
        passed = actual_len == exp
        results.append(
            AssertionResult(name=f"{name}.length", passed=passed,
                             message="Length matches" if passed else f"Expected length {exp}, got {actual_len}",
                             expected=exp, actual=actual_len)
        )

    if "min_length" in rule:
        exp = rule["min_length"]
        try:
            actual_len = len(actual)  # type: ignore[arg-type]
            passed = actual_len >= exp
        except Exception:
            actual_len = None
            passed = False
        results.append(
            AssertionResult(name=f"{name}.min_length", passed=passed,
                             message="Min length ok" if passed else f"Expected length >= {exp}, got {actual_len}",
                             expected=exp, actual=actual_len)
        )

    if "any_of" in rule:
        options = rule["any_of"]
        passed = actual in options if isinstance(options, list) else False
        results.append(
            AssertionResult(name=f"{name}.any_of", passed=passed,
                             message="Value in allowed set" if passed else f"Expected {actual!r} to be one of {options!r}",
                             expected=options, actual=actual)
        )

    # If no recognized operator was found, flag it (helps catch typos in flow YAML).
    known_ops = {
        "equals", "not_equals", "contains", "not_contains", "exists", "not_empty",
        "regex", "gt", "gte", "lt", "lte", "length", "min_length", "any_of",
    }
    unknown = [k for k in rule.keys() if k not in known_ops]
    if unknown and not results:
        results.append(
            AssertionResult(
                name=name,
                passed=False,
                message=f"No recognized assertion operators in rule. Unknown keys: {unknown}. "
                        f"Known: {sorted(known_ops)}",
                expected=rule,
                actual=actual,
            )
        )

    return results


def all_passed(results: List[AssertionResult]) -> bool:
    return all(r.passed for r in results)
