from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class TriageFinding:
    category: str
    confidence: str  # high | medium | low
    summary: str
    evidence: List[str] = field(default_factory=list)
    next_actions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "category": self.category,
            "confidence": self.confidence,
            "summary": self.summary,
            "evidence": self.evidence,
            "next_actions": self.next_actions,
        }


@dataclass
class TriageResult:
    flow_name: str
    flow_status: str
    failed_step: Optional[str]
    correlation_id: Optional[str]
    report_source: Optional[str]
    findings: List[TriageFinding] = field(default_factory=list)
    grounded_facts: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "flow_name": self.flow_name,
            "flow_status": self.flow_status,
            "failed_step": self.failed_step,
            "correlation_id": self.correlation_id,
            "report_source": self.report_source,
            "findings": [f.to_dict() for f in self.findings],
            "grounded_facts": self.grounded_facts,
        }

    def to_markdown(self) -> str:
        lines = []
        lines.append(f"# Failure Triage: {self.flow_name}")
        lines.append("")
        lines.append(f"- Status: **{self.flow_status}**")
        lines.append(f"- Failed step: `{self.failed_step or 'none'}`")
        lines.append(f"- Correlation ID: `{self.correlation_id or 'n/a'}`")
        if self.report_source:
            lines.append(f"- Report: `{self.report_source}`")
        lines.append("")
        if not self.findings:
            lines.append("No failure findings. Flow passed.")
            return "\n".join(lines)
        for i, f in enumerate(self.findings, 1):
            lines.append(f"## Finding {i}: {f.category} ({f.confidence} confidence)")
            lines.append("")
            lines.append(f"{f.summary}")
            lines.append("")
            if f.evidence:
                lines.append("**Evidence**")
                for e in f.evidence:
                    lines.append(f"- {e}")
                lines.append("")
            if f.next_actions:
                lines.append("**Next actions**")
                for a in f.next_actions:
                    lines.append(f"- {a}")
                lines.append("")
        return "\n".join(lines)


def load_report(path: str) -> Dict[str, Any]:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Flow report must be a JSON object")
    data.setdefault("_source_path", str(p))
    return data


def triage_flow_report(report: Dict[str, Any]) -> TriageResult:
    """Deterministic, grounded triage of a flow run report."""
    flow_name = report.get("flow_name", "unknown_flow")
    flow_status = report.get("status", "unknown")
    corr = report.get("correlation_id")
    source = report.get("_source_path")

    failed_step_obj = None
    for step in report.get("steps") or []:
        if step.get("status") in ("failed", "error"):
            failed_step_obj = step
            break

    result = TriageResult(
        flow_name=flow_name,
        flow_status=flow_status,
        failed_step=(failed_step_obj or {}).get("name"),
        correlation_id=corr,
        report_source=source,
    )

    result.grounded_facts = {
        "flow_name": flow_name,
        "status": flow_status,
        "correlation_id": corr,
        "step_count": len(report.get("steps") or []),
        "failed_step": (failed_step_obj or {}).get("name"),
        "failed_http_status": (failed_step_obj or {}).get("response_status"),
    }

    if flow_status == "passed" or not failed_step_obj:
        return result

    findings = _analyze_failed_step(failed_step_obj, report)
    result.findings = findings
    return result


def _analyze_failed_step(step: Dict[str, Any], report: Dict[str, Any]) -> List[TriageFinding]:
    name = step.get("name", "unknown")
    http_status = step.get("response_status")
    error = (step.get("error") or "").lower()
    assertions = step.get("assertions") or []
    failed_assertions = [a for a in assertions if not a.get("passed")]
    phase = step.get("phase", "main")
    request = step.get("request") or {}

    findings: List[TriageFinding] = []
    evidence_base = [
        f"Step: {name} (phase={phase})",
        f"HTTP status: {http_status}",
        f"Correlation ID: {report.get('correlation_id')}",
    ]
    if step.get("error"):
        evidence_base.append(f"Error: {step.get('error')}")

    # 1) Contract/schema failures
    contract_fails = [a for a in failed_assertions if ".contract" in (a.get("name") or "")]
    if contract_fails:
        findings.append(TriageFinding(
            category="contract/schema drift",
            confidence="high",
            summary=(
                f"Step '{name}' failed contract validation. The response does not conform to the "
                f"expected schema/contract for this operation."
            ),
            evidence=evidence_base + [f"Contract failure: {a.get('message')}" for a in contract_fails[:8]],
            next_actions=[
                "Compare the failing fields against the service OpenAPI spec (path shown in evidence).",
                "Decide owner: if spec is correct, fix the service response; if behavior intentionally changed, update the spec/version and notify consumers.",
                "Run `ath contract diff` between old/new spec to assess breaking impact.",
                "Re-run the flow with --auto-validate-contracts after fix.",
            ],
        ))

    # 2) Auth failures
    if http_status in (401, 403) or "unauthorized" in error or "forbidden" in error or "token" in error and "401" in error:
        findings.append(TriageFinding(
            category="auth",
            confidence="high",
            summary=(
                f"Step '{name}' appears to have failed due to authentication/authorization (HTTP {http_status})."
            ),
            evidence=evidence_base + [f"Assertion: {a.get('message')}" for a in failed_assertions[:5]],
            next_actions=[
                "Verify the auth profile used by this step and the target environment.",
                "Check token scope/audience/role and credential expiry/rotation.",
                "Run `ath auth test <profile> --env <env>` to confirm token acquisition.",
                "Check the captured HTTP record for redacted header presence and correlation ID.",
            ],
        ))

    # 3) Routing / not found
    if http_status in (404, 405):
        findings.append(TriageFinding(
            category="routing/endpoint mismatch",
            confidence="high",
            summary=(
                f"Step '{name}' hit HTTP {http_status}. The endpoint/method may be wrong, not deployed, or path-templating is incorrect."
            ),
            evidence=evidence_base + [f"Request: {request.get('method')} {request.get('url')}"],
            next_actions=[
                "Confirm the service base URL for the environment and the request path.",
                "Verify the endpoint exists in the OpenAPI spec and is deployed to the target env.",
                "Check variable extraction from prior steps (e.g. ID used in path).",
            ],
        ))

    # 4) Poll/timeout / eventual consistency
    if "poll timeout" in error or (step.get("poll_iterations", 0) > 1 and failed_assertions):
        findings.append(TriageFinding(
            category="async/eventual consistency or performance",
            confidence="medium",
            summary=(
                f"Step '{name}' did not reach the expected state before poll timeout."
            ),
            evidence=evidence_base + [f"Poll iterations: {step.get('poll_iterations')}", f"Last error: {step.get('error')}"],
            next_actions=[
                "Check whether the upstream async processing completed (queues/workers/logs) using the correlation ID.",
                "Confirm the expected state transition is valid for this test data.",
                "If the system is just slow in this env, increase poll timeout/interval; if stuck, treat as product/env bug.",
            ],
        ))

    # 5) Server errors
    if http_status is not None and http_status >= 500:
        findings.append(TriageFinding(
            category="service error",
            confidence="high",
            summary=f"Step '{name}' received HTTP {http_status} from the service.",
            evidence=evidence_base,
            next_actions=[
                "Inspect service logs/traces for the correlation ID.",
                "Check recent deployments/config changes for the failing service.",
                "Confirm request payload is valid and the service dependencies are healthy.",
            ],
        ))

    # 6) Client/data/state errors
    if http_status is not None and 400 <= http_status < 500 and http_status not in (401, 403, 404, 405):
        findings.append(TriageFinding(
            category="data/validation/state",
            confidence="medium",
            summary=f"Step '{name}' received HTTP {http_status} (client/validation/state error).",
            evidence=evidence_base + [f"Assertion: {a.get('message')}" for a in failed_assertions[:5]],
            next_actions=[
                "Check request payload fields and extracted variables from prior steps.",
                "Verify test data preconditions (entity exists, correct state, correct tenant/role).",
                "Compare request/response against the contract for this operation.",
            ],
        ))

    # 7) Connectivity
    if http_status is None and ("connect" in error or "timeout" in error or "dns" in error or "network" in error):
        findings.append(TriageFinding(
            category="environment/connectivity",
            confidence="high",
            summary=f"Step '{name}' failed before receiving a valid HTTP response (network/connectivity/timeout).",
            evidence=evidence_base,
            next_actions=[
                "Verify environment base URL and network reachability.",
                "Check DNS/TLS/certificates and service health.",
                "If this is a local run, confirm the service/mock is running.",
            ],
        ))

    # 8) Generic assertion mismatch fallback
    if not findings and failed_assertions:
        findings.append(TriageFinding(
            category="assertion mismatch",
            confidence="medium",
            summary=f"Step '{name}' failed one or more assertions.",
            evidence=evidence_base + [f"Assertion: {a.get('message')}" for a in failed_assertions[:8]],
            next_actions=[
                "Inspect the redacted captured response for this step.",
                "Determine whether the mismatch is a product bug, test data issue, or outdated expectation/contract.",
                "If the API contract changed intentionally, update spec + test; otherwise file a bug with correlation ID and capture.",
            ],
        ))

    # 9) Unknown
    if not findings:
        findings.append(TriageFinding(
            category="unknown",
            confidence="low",
            summary=f"Step '{name}' failed but the cause could not be classified deterministically.",
            evidence=evidence_base,
            next_actions=[
                "Inspect the flow report and redacted HTTP captures for the step.",
                "Use the correlation ID to search service logs/traces.",
            ],
        ))

    return findings
