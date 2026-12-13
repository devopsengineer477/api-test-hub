from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from ..auth.broker import AuthBroker
from ..core.expr import extract_dot_path, render_templates
from ..http.client import CapturedHttpClient
from ..http.redactor import Redactor
from .assertions import AssertionResult, all_passed, evaluate_assertions
from .loader import load_flow, load_settings, merge_defaults, resolve_base_url


@dataclass
class StepResult:
    name: str
    status: str  # passed | failed | skipped | error
    phase: str = "main"  # main | cleanup
    attempt: int = 1
    duration_ms: float = 0.0
    request: Optional[Dict[str, Any]] = None
    response_status: Optional[int] = None
    response_body_preview: Any = None
    extracted: Dict[str, Any] = field(default_factory=dict)
    assertions: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None
    correlation_id: Optional[str] = None
    poll_iterations: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "phase": self.phase,
            "attempt": self.attempt,
            "duration_ms": round(self.duration_ms, 2),
            "request": self.request,
            "response_status": self.response_status,
            "response_body_preview": self.response_body_preview,
            "extracted": self.extracted,
            "assertions": self.assertions,
            "error": self.error,
            "correlation_id": self.correlation_id,
            "poll_iterations": self.poll_iterations,
        }


@dataclass
class FlowRunResult:
    flow_name: str
    status: str  # passed | failed | error
    env: str
    started_at: str
    finished_at: str
    duration_ms: float
    correlation_id: str
    variables_final: Dict[str, Any]
    steps: List[StepResult] = field(default_factory=list)
    report_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "flow_name": self.flow_name,
            "status": self.status,
            "env": self.env,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": round(self.duration_ms, 2),
            "correlation_id": self.correlation_id,
            "variables_final": self.variables_final,
            "steps": [s.to_dict() for s in self.steps],
            "report_path": self.report_path,
        }

    @property
    def passed(self) -> bool:
        return self.status == "passed"


class FlowRunner:
    """Executes a multi-component API flow defined as YAML."""

    def __init__(
        self,
        broker: AuthBroker,
        settings: Optional[Dict[str, Any]] = None,
        redactor: Optional[Redactor] = None,
        report_dir: str = "reports/flows",
        capture_http: bool = True,
        contract_registry: Any = None,
        auto_validate_contracts: bool = False,
    ):
        self.broker = broker
        self.settings = settings or {}
        self.redactor = redactor or Redactor.secrets_only()
        self.report_dir = Path(report_dir)
        self.capture_http = capture_http
        self.contract_registry = contract_registry
        self.auto_validate_contracts = auto_validate_contracts

    @classmethod
    def from_files(
        cls,
        auth_config: str,
        settings_path: Optional[str] = None,
        **kwargs: Any,
    ) -> "FlowRunner":
        broker = AuthBroker.from_config(auth_config)
        settings = load_settings(settings_path) if settings_path else {}
        return cls(broker=broker, settings=settings, **kwargs)

    def run_file(
        self,
        flow_path: str,
        env: Optional[str] = None,
        variables: Optional[Dict[str, Any]] = None,
    ) -> FlowRunResult:
        flow = load_flow(flow_path)
        return self.run_flow(flow, env=env, variables=variables)

    def run_flow(
        self,
        flow: Dict[str, Any],
        env: Optional[str] = None,
        variables: Optional[Dict[str, Any]] = None,
    ) -> FlowRunResult:
        flow_name = flow.get("name", "unnamed_flow")
        run_env = env or flow.get("env") or "default"
        corr_id = str(uuid.uuid4())
        started = time.perf_counter()
        started_at = datetime.now(timezone.utc).isoformat()

        # Variable context: built-ins + flow vars + runtime overrides
        ctx: Dict[str, Any] = {
            "env": run_env,
            "flow_name": flow_name,
            "correlation_id": corr_id,
        }
        ctx.update(flow.get("variables") or {})
        ctx.update(variables or {})

        flow_defaults = flow.get("defaults") or {}
        step_results: List[StepResult] = []
        flow_status = "passed"

        http_capture_dir = str(self.report_dir / _safe_name(flow_name) / corr_id[:8])
        client = CapturedHttpClient(
            broker=self.broker,
            capture_dir=http_capture_dir,
            redactor=self.redactor,
            capture_enabled=self.capture_http,
            correlation_id_header=flow.get("correlation_id_header", "X-Correlation-ID"),
            default_headers={"X-Flow-Name": flow_name},
        )

        try:
            # --- main steps ---
            for raw_step in flow.get("steps") or []:
                step = merge_defaults(raw_step, flow_defaults)
                result = self._execute_step(step, ctx, run_env, corr_id, client, phase="main")
                step_results.append(result)
                if result.status == "passed":
                    # merge extracted vars into context
                    ctx.update(result.extracted)
                else:
                    flow_status = "failed"
                    break

            # --- cleanup steps ---
            cleanup_steps = flow.get("cleanup") or []
            for raw_step in cleanup_steps:
                step = merge_defaults(raw_step, flow_defaults)
                when = (step.get("when") or "always").lower()
                if when == "on_failure" and flow_status != "failed":
                    step_results.append(
                        StepResult(name=step.get("name", "cleanup"), status="skipped", phase="cleanup",
                                   correlation_id=corr_id)
                    )
                    continue
                if when == "on_success" and flow_status != "passed":
                    step_results.append(
                        StepResult(name=step.get("name", "cleanup"), status="skipped", phase="cleanup",
                                   correlation_id=corr_id)
                    )
                    continue
                result = self._execute_step(step, ctx, run_env, corr_id, client, phase="cleanup")
                step_results.append(result)
                # Cleanup failures don't flip a passing flow unless allow_failure is false.
                if result.status != "passed" and not step.get("allow_failure", False):
                    if flow_status == "passed":
                        flow_status = "failed"

        finally:
            client.close()

        finished_at = datetime.now(timezone.utc).isoformat()
        duration_ms = (time.perf_counter() - started) * 1000

        # Safe final variables (redact-looking keys)
        safe_vars = _safe_variables(ctx)

        run_result = FlowRunResult(
            flow_name=flow_name,
            status=flow_status,
            env=run_env,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            correlation_id=corr_id,
            variables_final=safe_vars,
            steps=step_results,
        )

        report_path = self._write_report(run_result, flow)
        run_result.report_path = report_path
        # Rewrite report with path included
        self._write_report(run_result, flow, path=report_path)
        return run_result

    # ---------- step execution ----------

    def _execute_step(
        self,
        step: Dict[str, Any],
        ctx: Dict[str, Any],
        env: str,
        flow_corr_id: str,
        client: CapturedHttpClient,
        phase: str,
    ) -> StepResult:
        name = step.get("name") or "unnamed_step"
        started = time.perf_counter()
        poll_cfg = step.get("poll")

        if poll_cfg:
            result = self._execute_poll_step(step, ctx, env, flow_corr_id, client, phase)
        else:
            result = self._execute_request_step(step, ctx, env, flow_corr_id, client, phase)

        result.duration_ms = (time.perf_counter() - started) * 1000
        return result

    def _execute_request_step(
        self,
        step: Dict[str, Any],
        ctx: Dict[str, Any],
        env: str,
        flow_corr_id: str,
        client: CapturedHttpClient,
        phase: str,
    ) -> StepResult:
        name = step.get("name") or "unnamed_step"
        retry_cfg = step.get("retry") or {}
        max_attempts = int(retry_cfg.get("max_attempts", 1))
        backoff = float(retry_cfg.get("backoff_seconds", 1))
        retry_on_status = set(retry_cfg.get("retry_on_status", [429, 500, 502, 503, 504]))

        last_result: Optional[StepResult] = None
        for attempt in range(1, max_attempts + 1):
            result = self._single_request(step, ctx, env, flow_corr_id, client, phase, attempt)
            last_result = result

            if result.status == "passed":
                return result

            # Decide whether to retry
            should_retry = False
            if attempt < max_attempts:
                if result.error and result.response_status is None:
                    # Network/transport error
                    should_retry = True
                elif result.response_status in retry_on_status:
                    should_retry = True
            if should_retry:
                time.sleep(backoff * attempt)
                continue
            return result

        return last_result  # type: ignore[return-value]

    def _execute_poll_step(
        self,
        step: Dict[str, Any],
        ctx: Dict[str, Any],
        env: str,
        flow_corr_id: str,
        client: CapturedHttpClient,
        phase: str,
    ) -> StepResult:
        name = step.get("name") or "unnamed_step"
        poll_cfg = step.get("poll") or {}
        interval = float(poll_cfg.get("interval_seconds", 2))
        timeout = float(poll_cfg.get("timeout_seconds", 30))
        until_spec = poll_cfg.get("until") or step.get("assert") or {}

        deadline = time.monotonic() + timeout
        iteration = 0
        last_result: Optional[StepResult] = None

        while True:
            iteration += 1
            # For polling, we evaluate the "until" condition as the assertion spec.
            step_for_poll = dict(step)
            step_for_poll["assert"] = until_spec
            result = self._single_request(step_for_poll, ctx, env, flow_corr_id, client, phase, attempt=iteration)
            result.poll_iterations = iteration
            last_result = result

            if result.status == "passed":
                return result

            if time.monotonic() >= deadline:
                result.status = "failed"
                result.error = (result.error or "") + f" [poll timeout after {timeout}s, {iteration} iteration(s)]"
                return result

            time.sleep(interval)

    def _single_request(
        self,
        step: Dict[str, Any],
        ctx: Dict[str, Any],
        env: str,
        flow_corr_id: str,
        client: CapturedHttpClient,
        phase: str,
        attempt: int,
    ) -> StepResult:
        name = step.get("name") or "unnamed_step"
        req_spec = step.get("request") or {}

        # Render templates in the request spec using current context.
        rendered_req = render_templates(req_spec, ctx)

        method = str(rendered_req.get("method", "GET")).upper()
        url = self._resolve_url(rendered_req, env)
        headers = rendered_req.get("headers") or {}
        query = rendered_req.get("query") or rendered_req.get("params") or {}
        json_body = rendered_req.get("json", _NOT_PROVIDED)
        if json_body is _NOT_PROVIDED and "body" in rendered_req:
            # Convenience alias: treat 'body' as JSON body when it's a dict/list.
            json_body = rendered_req.get("body", _NOT_PROVIDED)
        data_body = rendered_req.get("data", _NOT_PROVIDED)
        form_body = rendered_req.get("form", _NOT_PROVIDED)
        if data_body is _NOT_PROVIDED and form_body is not _NOT_PROVIDED:
            data_body = form_body
        auth_profile = rendered_req.get("auth_profile")
        timeout = step.get("timeout_seconds") or rendered_req.get("timeout_seconds")

        safe_request = {
            "method": method,
            "url": url,
            "headers": list(headers.keys()) if isinstance(headers, dict) else [],
            "query_keys": list(query.keys()) if isinstance(query, dict) else [],
            "has_json_body": json_body is not _NOT_PROVIDED,
            "has_form_body": data_body is not _NOT_PROVIDED,
            "auth_profile": auth_profile,
        }

        result = StepResult(
            name=name,
            status="error",
            phase=phase,
            attempt=attempt,
            request=safe_request,
            correlation_id=flow_corr_id,
        )

        try:
            resp = client.request(
                method,
                url,
                auth_profile=auth_profile,
                env=env,
                headers=headers if isinstance(headers, dict) else None,
                params=query if isinstance(query, dict) else None,
                json_body=json_body if json_body is not _NOT_PROVIDED else None,
                data=data_body if data_body is not _NOT_PROVIDED else None,
                correlation_id=flow_corr_id,
                timeout=float(timeout) if timeout else None,
            )
        except Exception as e:
            result.status = "error"
            result.error = f"{e.__class__.__name__}: {e}"
            return result

        result.response_status = resp.status_code
        body = _parse_body(resp)
        result.response_body_preview = _preview_body(body)

        # --- extraction ---
        extracted: Dict[str, Any] = {}
        extract_spec = step.get("extract") or {}
        if isinstance(extract_spec, dict):
            for var_name, path in extract_spec.items():
                value = self._extract_value(path, resp, body)
                if value is None and str(path).startswith("$."):
                    # Missing extraction is usually a problem; record it but don't crash unless asserted.
                    pass
                extracted[var_name] = value
        result.extracted = extracted

        # Make extracted vars available for assertions in this same step.
        eval_ctx = dict(ctx)
        eval_ctx.update(extracted)

        # --- assertions ---
        assertion_spec = step.get("assert") or {}
        assertion_results = evaluate_assertions(
            assertion_spec,
            status_code=resp.status_code,
            headers=dict(resp.headers),
            body=body,
            variables=eval_ctx,
            context_name=name,
        )

        # --- contract validation (Module 3) ---
        contract_results = self._maybe_validate_contract(
            step=step,
            req_spec=rendered_req,
            method=method,
            status_code=resp.status_code,
            body=body,
            name=name,
        )
        assertion_results.extend(contract_results)

        result.assertions = [a.to_dict() for a in assertion_results]

        # Default assertion: if no explicit status assertion was given, treat HTTP >= 400 as failure.
        if "status" not in (assertion_spec or {}):
            if resp.status_code >= 400:
                assertion_results.append(
                    AssertionResult(
                        name=f"{name}.status.default",
                        passed=False,
                        message=f"HTTP {resp.status_code} (no explicit status assertion; default is < 400)",
                        expected="< 400",
                        actual=resp.status_code,
                    )
                )
                result.assertions = [a.to_dict() for a in assertion_results]

        if all_passed(assertion_results):
            result.status = "passed"
        else:
            result.status = "failed"
            failed = [a for a in assertion_results if not a.passed]
            result.error = "; ".join(a.message for a in failed[:5])
            if len(failed) > 5:
                result.error += f" (+{len(failed)-5} more)"

        return result

    # ---------- contract validation (Module 3) ----------

    def _maybe_validate_contract(
        self,
        *,
        step: Dict[str, Any],
        req_spec: Dict[str, Any],
        method: str,
        status_code: int,
        body: Any,
        name: str,
    ) -> List[AssertionResult]:
        """Optionally validate response against an OpenAPI contract.

        Triggered when:
        - step has a `contract:` block, OR
        - runner.auto_validate_contracts is True and request has `service`.
        """
        contract_cfg = step.get("contract")
        if not contract_cfg and not self.auto_validate_contracts:
            return []
        if self.contract_registry is None:
            if contract_cfg:
                return [AssertionResult(
                    name=f"{name}.contract",
                    passed=False,
                    message="Step declares 'contract' but no contract_registry is configured on FlowRunner",
                )]
            return []

        # Normalize config
        if contract_cfg is True:
            contract_cfg = {}
        if contract_cfg is None:
            contract_cfg = {}
        if not isinstance(contract_cfg, dict):
            return [AssertionResult(
                name=f"{name}.contract",
                passed=False,
                message=f"Invalid contract config type: {type(contract_cfg).__name__}",
            )]

        service = contract_cfg.get("service") or req_spec.get("service")
        if not service:
            # Can't infer which spec to use
            if step.get("contract"):
                return [AssertionResult(
                    name=f"{name}.contract",
                    passed=False,
                    message="Contract validation requested but no service specified (set contract.service or request.service)",
                )]
            return []

        operation_id = contract_cfg.get("operation_id") or contract_cfg.get("operationId")
        path = contract_cfg.get("path") or req_spec.get("path")
        method_override = contract_cfg.get("method") or method
        status_override = contract_cfg.get("status_code") or status_code
        allow_undocumented = bool(contract_cfg.get("allow_undocumented_status", False))

        try:
            spec = self.contract_registry.load(service)
        except Exception as e:
            # If explicitly requested, fail. If auto, skip with warning.
            if step.get("contract"):
                return [AssertionResult(
                    name=f"{name}.contract",
                    passed=False,
                    message=f"Failed to load contract for service '{service}': {e}",
                )]
            return [AssertionResult(
                name=f"{name}.contract",
                passed=True,
                message=f"Contract skipped for service '{service}': {e}",
            )]

        try:
            from ..contracts.validator import validate_response as _validate_contract_response
            vr = _validate_contract_response(
                spec,
                status_code=int(status_override),
                body=body,
                operation_id=operation_id,
                method=None if operation_id else method_override,
                path=None if operation_id else path,
                allow_undocumented_status=allow_undocumented,
            )
        except Exception as e:
            # Operation not found in spec is common during auto-validation; be lenient.
            if step.get("contract"):
                return [AssertionResult(
                    name=f"{name}.contract",
                    passed=False,
                    message=f"Contract validation error for service '{service}': {e}",
                )]
            return [AssertionResult(
                name=f"{name}.contract",
                passed=True,
                message=f"Contract skipped ({service}): {e}",
            )]

        results: List[AssertionResult] = []
        if vr.ok:
            schema_note = "schema validated" if vr.schema_found else "no schema (status documented)"
            results.append(AssertionResult(
                name=f"{name}.contract",
                passed=True,
                message=f"Contract OK ({service} {vr.method} {vr.path}, {schema_note})",
                expected="conformant",
                actual="conformant",
            ))
        else:
            # One summary result + individual issues
            for issue in vr.issues:
                results.append(AssertionResult(
                    name=f"{name}.contract{issue.path if issue.path != '$' else ''}",
                    passed=issue.severity != "error",
                    message=f"[{service} {vr.method} {vr.path}] {issue.message}",
                    expected="schema-compliant",
                    actual=issue.path,
                ))
        return results

    # ---------- helpers ----------

    def _resolve_url(self, req_spec: Dict[str, Any], env: str) -> str:
        if req_spec.get("url"):
            return str(req_spec["url"])
        service = req_spec.get("service")
        path = req_spec.get("path", "")
        if service:
            base = resolve_base_url(self.settings, env, str(service))
            if not path:
                return base
            return f"{base}/{str(path).lstrip('/')}"
        if path:
            # Path-only without service: treat as absolute-ish (caller must provide base_url elsewhere)
            # or as a full URL.
            if str(path).startswith("http://") or str(path).startswith("https://"):
                return str(path)
            raise ValueError(
                "Request specifies 'path' but no 'service' or 'url'. "
                "Provide 'url', or 'service'+'path' with settings.yaml."
            )
        raise ValueError("Request must specify 'url' or ('service' and/or 'path')")

    def _extract_value(self, path_spec: Any, resp: httpx.Response, body: Any) -> Any:
        if not isinstance(path_spec, str):
            return path_spec
        if path_spec.startswith("header:"):
            return resp.headers.get(path_spec[len("header:"):])
        if path_spec.startswith("cookie:"):
            return resp.cookies.get(path_spec[len("cookie:"):])
        if path_spec == "status" or path_spec == "$status":
            return resp.status_code
        # JSON/body dot path
        return extract_dot_path(body, path_spec)

    def _write_report(self, result: FlowRunResult, flow: Dict[str, Any], path: Optional[str] = None) -> str:
        if path:
            out = Path(path)
        else:
            self.report_dir.mkdir(parents=True, exist_ok=True)
            ts = result.started_at.replace(":", "").replace("-", "").replace("+00:00", "Z")
            name = _safe_name(result.flow_name)
            out = self.report_dir / f"{ts}_{name}_{result.status}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = result.to_dict()
        # Include a safe copy of the flow source (no secrets - flows shouldn't have them,
        # but we still avoid dumping raw env values; flow is already from file).
        payload["flow_source"] = {
            "name": flow.get("name"),
            "source_path": flow.get("_source_path"),
            "description": flow.get("description"),
        }
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return str(out)


_NOT_PROVIDED = object()


def _parse_body(resp: httpx.Response) -> Any:
    content_type = resp.headers.get("content-type", "")
    if "json" in content_type:
        try:
            return resp.json()
        except Exception:
            return resp.text
    return resp.text


def _preview_body(body: Any, max_len: int = 2000) -> Any:
    if isinstance(body, (dict, list)):
        try:
            raw = json.dumps(body, ensure_ascii=False)
        except Exception:
            return str(body)[:max_len]
        if len(raw) > max_len:
            return raw[:max_len] + f"... [truncated {len(raw)-max_len} chars]"
        return body
    if isinstance(body, str):
        if len(body) > max_len:
            return body[:max_len] + f"... [truncated {len(body)-max_len} chars]"
        return body
    return body


def _safe_name(name: str) -> str:
    return "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in name).strip("_")[:80] or "flow"


def _safe_variables(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Return variables for the report, masking values whose names look sensitive."""
    sensitive_markers = ("secret", "password", "token", "api_key", "apikey", "credential", "private_key")
    out: Dict[str, Any] = {}
    for k, v in ctx.items():
        lk = str(k).lower()
        if any(m in lk for m in sensitive_markers):
            out[k] = "***REDACTED***"
        else:
            # Also avoid dumping huge values
            if isinstance(v, str) and len(v) > 500:
                out[k] = v[:500] + "...[truncated]"
            else:
                out[k] = v
    return out
