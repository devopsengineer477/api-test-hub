from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .auth.broker import AuthBroker
from .auth.base import AuthError
from .auth.adapters import ADAPTER_REGISTRY


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=str))


def cmd_auth_list(args: argparse.Namespace) -> int:
    broker = AuthBroker.from_config(args.config)
    profiles = []
    for name in broker.list_profiles():
        desc = broker.describe_profile(name, env=args.env)
        cfg = desc["config"]
        profiles.append(
            {
                "profile": name,
                "type": cfg.get("type"),
                "env": args.env,
                "summary": {k: v for k, v in cfg.items() if k in ("type", "token_url", "login_url", "name", "in")},
            }
        )
    _print_json({"profiles": profiles, "count": len(profiles)})
    return 0


def cmd_auth_describe(args: argparse.Namespace) -> int:
    broker = AuthBroker.from_config(args.config)
    _print_json(broker.describe_profile(args.profile, env=args.env))
    return 0


def cmd_auth_test(args: argparse.Namespace) -> int:
    broker = AuthBroker.from_config(args.config)
    try:
        result = broker.get_auth(args.profile, env=args.env, force_refresh=True)
    except AuthError as e:
        _print_json({"ok": False, "profile": args.profile, "env": args.env, "error": str(e)})
        return 2
    out = {"ok": True, "result": result.safe_summary()}
    if args.show_headers:
        # Show header NAMES only, never values.
        out["header_names"] = list(result.headers.keys())
        out["cookie_names"] = list(result.cookies.keys())
        out["query_names"] = list(result.query.keys())
    _print_json(out)
    return 0


def cmd_auth_adapters(args: argparse.Namespace) -> int:
    # Ensure built-ins loaded
    from .auth import adapters as _  # noqa: F401

    items = []
    for name, cls in sorted(ADAPTER_REGISTRY.items()):
        items.append({"type": name, "class": f"{cls.__module__}.{cls.__name__}"})
    _print_json({"adapters": items, "count": len(items)})
    return 0


def cmd_flow_run(args: argparse.Namespace) -> int:
    from .flows.runner import FlowRunner
    from .flows.loader import load_settings
    from .contracts.registry import ContractRegistry

    broker = AuthBroker.from_config(args.auth_config)
    settings = load_settings(args.settings) if args.settings else {}
    contract_registry = ContractRegistry(args.contracts) if args.contracts else None
    runner = FlowRunner(
        broker=broker,
        settings=settings,
        report_dir=args.report_dir,
        capture_http=not args.no_capture,
        contract_registry=contract_registry,
        auto_validate_contracts=bool(args.auto_validate_contracts),
    )

    extra_vars: dict = {}
    for item in (args.var or []):
        if "=" not in item:
            print(json.dumps({"ok": False, "error": f"Invalid --var '{item}' (expected KEY=VALUE)"}), file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        extra_vars[k] = v

    result = runner.run_file(args.flow, env=args.env, variables=extra_vars)

    # Print a human-friendly summary to stdout.
    summary = {
        "flow": result.flow_name,
        "status": result.status,
        "env": result.env,
        "duration_ms": round(result.duration_ms, 2),
        "correlation_id": result.correlation_id,
        "report": result.report_path,
        "steps": [
            {
                "name": s.name,
                "status": s.status,
                "phase": s.phase,
                "http_status": s.response_status,
                "duration_ms": round(s.duration_ms, 2),
                "assertions": f"{sum(1 for a in s.assertions if a.get('passed'))}/{len(s.assertions)} passed" if s.assertions else "none",
                "error": s.error,
            }
            for s in result.steps
        ],
    }
    _print_json(summary)
    return 0 if result.passed else 1


def cmd_flow_validate(args: argparse.Namespace) -> int:
    from .flows.loader import load_flow, load_settings

    flow = load_flow(args.flow)
    errors = []
    warnings = []

    steps = flow.get("steps") or []
    if not steps:
        errors.append("Flow has no steps")

    seen = set()
    for i, step in enumerate(steps):
        name = step.get("name") or f"step_{i+1}"
        if name in seen:
            errors.append(f"Duplicate step name: '{name}'")
        seen.add(name)
        req = step.get("request") or {}
        if not req:
            errors.append(f"Step '{name}': missing 'request'")
        else:
            if not req.get("url") and not req.get("service") and not req.get("path"):
                errors.append(f"Step '{name}': request must have 'url' or 'service'+'path'")
            if not req.get("method"):
                warnings.append(f"Step '{name}': no method specified (defaults to GET)")
        # Check template references (basic)
        # Not exhaustive; just a sanity check.

    # If settings provided, verify services resolve
    if args.settings:
        settings = load_settings(args.settings)
        env = args.env or flow.get("env") or "default"
        for step in steps:
            req = (step.get("request") or {})
            svc = req.get("service")
            if svc:
                try:
                    from .flows.loader import resolve_base_url
                    resolve_base_url(settings, env, svc)
                except Exception as e:
                    errors.append(str(e))

    out = {
        "flow": flow.get("name"),
        "source": flow.get("_source_path"),
        "valid": len(errors) == 0,
        "steps": len(steps),
        "cleanup_steps": len(flow.get("cleanup") or []),
        "errors": errors,
        "warnings": warnings,
    }
    _print_json(out)
    return 0 if not errors else 2


def cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.dir)
    config_dir = target / "config"
    flows_dir = target / "flows"
    config_dir.mkdir(parents=True, exist_ok=True)
    flows_dir.mkdir(parents=True, exist_ok=True)

    auth_path = config_dir / "auth.yaml"
    settings_path = config_dir / "settings.yaml"
    env_example = target / ".env.example"
    sample_flow = flows_dir / "sample_order_flow.yaml"

    if not auth_path.exists() or args.force:
        auth_path.write_text(AUTH_TEMPLATE, encoding="utf-8")
    if not settings_path.exists() or args.force:
        settings_path.write_text(SETTINGS_TEMPLATE, encoding="utf-8")
    if not env_example.exists() or args.force:
        env_example.write_text(ENV_EXAMPLE, encoding="utf-8")
    if not sample_flow.exists() or args.force:
        sample_flow.write_text(SAMPLE_FLOW_TEMPLATE, encoding="utf-8")

    _print_json(
        {
            "ok": True,
            "created": [str(auth_path), str(settings_path), str(env_example), str(sample_flow)],
            "note": "Fill .env.example values into .env (do not commit .env).",
        }
    )
    return 0


AUTH_TEMPLATE = """version: 1

defaults:
  refresh_leeway_seconds: 30
  timeout_seconds: 15
  verify_tls: true

secrets:
  # Optional: load env vars from this file (does not override existing env vars)
  dotenv: ".env"
  # Optional: local JSON vault for dev/demo (see config/local_vault.json)
  # local_vault: "config/local_vault.json"

profiles:
  # --- OAuth2 Client Credentials (most common for service-to-service) ---
  orders_service:
    type: oauth2_client_credentials
    token_url: "https://idp.example.com/oauth/token"
    client_id: "${ORDERS_CLIENT_ID}"
    client_secret: "${ORDERS_CLIENT_SECRET}"
    scope: "orders.read orders.write"
    client_auth_method: body   # 'body' or 'basic'
    environments:
      staging:
        token_url: "https://idp.staging.example.com/oauth/token"
      prod:
        token_url: "https://idp.example.com/oauth/token"

  # --- API Key in header ---
  billing_service:
    type: api_key
    name: X-API-Key
    in: header                 # 'header' or 'query'
    value: "${BILLING_API_KEY}"

  # --- Static bearer token (local/dev only) ---
  local_dev:
    type: bearer_static
    token: "${LOCAL_DEV_TOKEN}"

  # --- Self-signed JWT (service account / internal S2S) ---
  internal_gateway:
    type: jwt_signed
    algorithm: HS256
    issuer: "api-test-hub"
    subject: "test-runner"
    audience: "internal-gateway"
    ttl_seconds: 300
    secret: "${GATEWAY_JWT_SECRET}"

  # --- Session login (legacy app with cookie/session auth) ---
  legacy_portal:
    type: session_login
    login_url: "https://portal.example.com/api/login"
    method: POST
    content_type: json
    login_payload:
      username: "${PORTAL_USER}"
      password: "${PORTAL_PASS}"
    extract:
      mode: cookie              # 'cookie' | 'json_body' | 'header'
      cookie_name: sessionid
    # Optional CSRF handling:
    # csrf:
    #   extract_from: cookie
    #   name: csrftoken
    #   inject_as: header
    #   inject_name: X-CSRFToken

  # --- Custom token exchange chain (bespoke multi-hop auth) ---
  partner_exchange:
    type: custom_token_exchange
    variables:
      client_id: "${PARTNER_CLIENT_ID}"
      client_secret: "${PARTNER_CLIENT_SECRET}"
    steps:
      - name: get_idp_token
        request:
          method: POST
          url: "https://partner-idp.example.com/oauth/token"
          content_type: form
          body:
            grant_type: client_credentials
            client_id: "{{client_id}}"
            client_secret: "{{client_secret}}"
        extract:
          idp_token: "$.access_token"

      - name: exchange_for_app_token
        request:
          method: POST
          url: "https://api.example.com/auth/token-exchange"
          content_type: json
          headers:
            Authorization: "Bearer {{idp_token}}"
          body:
            audience: "orders-api"
        extract:
          app_token: "$.access_token"
          expires_in: "$.expires_in"
    inject:
      mode: header
      header_name: Authorization
      prefix: "Bearer "
      value: "{{app_token}}"
    expires_in_seconds: "{{expires_in}}"
"""

SETTINGS_TEMPLATE = """version: 1

# Environment definitions for your system under test.
# Tests/flows reference these by name.
environments:
  dev:
    services:
      orders: "https://orders.dev.example.com"
      billing: "https://billing.dev.example.com"
      inventory: "https://inventory.dev.example.com"
  staging:
    services:
      orders: "https://orders.staging.example.com"
      billing: "https://billing.staging.example.com"
      inventory: "https://inventory.staging.example.com"

# Default capture/report settings
reporting:
  capture_dir: "reports/http"
  redact_pii: false
"""

ENV_EXAMPLE = """# Copy to .env and fill values. NEVER commit .env.

# Orders service (OAuth2 CC)
ORDERS_CLIENT_ID=
ORDERS_CLIENT_SECRET=

# Billing service (API key)
BILLING_API_KEY=

# Local/dev
LOCAL_DEV_TOKEN=

# Gateway JWT
GATEWAY_JWT_SECRET=

# Legacy portal
PORTAL_USER=
PORTAL_PASS=

# Partner exchange
PARTNER_CLIENT_ID=
PARTNER_CLIENT_SECRET=
"""

SAMPLE_FLOW_TEMPLATE = """name: sample_order_flow
description: Example multi-component flow (create order -> check billing)
version: 1

variables:
  customer_id: "CUST-100"
  sku: "SKU-1"

steps:
  - name: create_order
    request:
      service: orders
      method: POST
      path: /v1/orders
      auth_profile: orders_service
      json:
        customerId: "{{customer_id}}"
        items:
          - sku: "{{sku}}"
            qty: 1
    extract:
      order_id: "$.id"
    assert:
      status: 201
      body:
        - path: "$.id"
          exists: true
        - path: "$.status"
          equals: "PENDING"

  - name: get_billing_record
    request:
      service: billing
      method: GET
      path: /v1/invoices?orderId={{order_id}}
      auth_profile: billing_service
    assert:
      status: 200

cleanup:
  - name: cancel_order
    when: on_failure
    allow_failure: true
    request:
      service: orders
      method: POST
      path: /v1/orders/{{order_id}}/cancel
      auth_profile: orders_service
      json:
        reason: "automated test cleanup"
"""


def cmd_contract_list(args: argparse.Namespace) -> int:
    from .contracts.registry import ContractRegistry
    reg = ContractRegistry(args.root)
    _print_json({"root": args.root, "services": reg.list_entries()})
    return 0


def cmd_contract_validate(args: argparse.Namespace) -> int:
    from .contracts.openapi import load_spec
    from .contracts.validator import validate_response
    spec = load_spec(args.spec)
    body = None
    if args.body_file:
        body = json.loads(Path(args.body_file).read_text(encoding="utf-8"))
    elif args.body:
        body = json.loads(args.body)
    result = validate_response(
        spec,
        status_code=args.status,
        body=body,
        operation_id=args.operation_id,
        method=args.method,
        path=args.path,
        allow_undocumented_status=args.allow_undocumented_status,
    )
    _print_json(result.to_dict())
    return 0 if result.ok else 1


def cmd_contract_diff(args: argparse.Namespace) -> int:
    from .contracts.openapi import load_spec
    from .contracts.diff import diff_openapi
    old_spec = load_spec(args.old)
    new_spec = load_spec(args.new)
    report = diff_openapi(old_spec, new_spec)
    if args.format == "markdown":
        print(report.to_markdown())
    else:
        _print_json(report.to_dict())
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report.to_markdown() if args.out.endswith(".md") else json.dumps(report.to_dict(), indent=2), encoding="utf-8")
    return 1 if report.has_breaking else 0


def cmd_contract_generate(args: argparse.Namespace) -> int:
    from .contracts.openapi import load_spec
    from .contracts.generator import generate_flow_from_openapi
    import yaml
    spec = load_spec(args.spec)
    flow = generate_flow_from_openapi(
        spec,
        service_name=args.service,
        auth_profile=args.auth_profile,
        env=args.env,
        max_operations=args.max_operations,
    )
    text = yaml.safe_dump(flow, sort_keys=False, allow_unicode=True)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        _print_json({"ok": True, "out": args.out, "steps": len(flow.get("steps", []))})
    else:
        print(text)
    return 0


def cmd_ai_triage(args: argparse.Namespace) -> int:
    from .ai.copilot import AICopilot
    from .ai.providers import OpenAICompatibleProvider, MockProvider, NullProvider
    provider = MockProvider() if args.llm == "mock" else (OpenAICompatibleProvider() if args.llm == "openai" else NullProvider())
    copilot = AICopilot(provider=provider)
    data = copilot.triage_report(args.report, enrich_with_llm=(args.llm != "none"))
    if args.format == "markdown":
        from .ai.copilot import _triage_dict_to_markdown
        text = _triage_dict_to_markdown(data)
        print(text)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
    else:
        _print_json(data)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


def cmd_ai_coverage(args: argparse.Namespace) -> int:
    from .ai.copilot import AICopilot
    copilot = AICopilot()
    data = copilot.coverage_from_spec(args.spec, service_name=args.service, flow_paths=args.flow or [])
    _print_json(data)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return 0


def cmd_ai_draft_flow(args: argparse.Namespace) -> int:
    from .ai.copilot import AICopilot
    copilot = AICopilot()
    flow = copilot.draft_flow_from_spec(
        args.spec,
        service_name=args.service,
        auth_profile=args.auth_profile,
        env=args.env,
        out_path=args.out,
    )
    _print_json({"ok": True, "out": args.out, "steps": len(flow.get("steps", [])), "status": flow.get("_draft", {}).get("status")})
    return 0


def cmd_ai_draft_from_diff(args: argparse.Namespace) -> int:
    from .ai.copilot import AICopilot
    copilot = AICopilot()
    data = copilot.draft_tests_from_diff(args.old, args.new, out_path=args.out)
    _print_json(data)
    return 0


def cmd_ai_ask(args: argparse.Namespace) -> int:
    from .ai.copilot import AICopilot
    from .ai.providers import OpenAICompatibleProvider, MockProvider, NullProvider
    from .ai.retriever import LocalArtifactRetriever
    provider = MockProvider() if args.llm == "mock" else (OpenAICompatibleProvider() if args.llm == "openai" else NullProvider())
    retriever = LocalArtifactRetriever(roots=args.roots or None)
    copilot = AICopilot(provider=provider, retriever=retriever)
    ans = copilot.ask(args.question, top_k=args.top_k, use_llm=(args.llm != "none"))
    if args.format == "markdown":
        print(ans.answer)
    else:
        _print_json(ans.to_dict())
    return 0


def cmd_data_generate(args: argparse.Namespace) -> int:
    from .data.factory import TestDataFactory
    from .contracts.openapi import load_spec
    factory = TestDataFactory(seed=args.seed)
    if getattr(args, "schema", None):
        schema = json.loads(Path(args.schema).read_text(encoding="utf-8"))
        payload = factory.from_schema(schema)
        _print_json({"payload": payload, "source": {"schema": args.schema}})
        return 0
    if args.spec:
        spec = load_spec(args.spec)
        payload = factory.from_openapi_request(
            spec,
            operation_id=args.operation_id,
            method=args.method,
            path=args.path,
        )
        _print_json({"payload": payload, "source": {"spec": args.spec, "operation_id": args.operation_id, "method": args.method, "path": args.path}})
        return 0
    # default: show a sample cross-component dataset
    customer = factory.build_customer()
    order = factory.build_order()
    invoice = factory.build_invoice()
    payment = factory.build_payment()
    _print_json({"customer": customer, "order": order, "invoice": invoice, "payment": payment, "graph": factory.snapshot()})
    return 0


def cmd_data_mask(args: argparse.Namespace) -> int:
    from .data.masking import PIIMasker
    masker = PIIMasker(mode=args.mode)
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    masked = masker.mask_record(data)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(masked, indent=2, ensure_ascii=False), encoding="utf-8")
        _print_json({"ok": True, "out": args.out, "mode": args.mode})
    else:
        _print_json(masked)
    return 0


def cmd_report_dashboard(args: argparse.Namespace) -> int:
    from .reporting.aggregator import ReportAggregator
    from .reporting.dashboard import render_dashboard_html, render_dashboard_markdown
    from .reporting.impact import ImpactAnalyzer

    agg = ReportAggregator(reports_dir=args.reports, contracts_dir=args.contracts, flows_dir=args.flows)
    summary = agg.build_summary()

    impact = None
    analyzer = ImpactAnalyzer(flows_dir=args.flows, contracts_dir=args.contracts)
    if args.changed_service:
        services = [s.strip() for s in args.changed_service.split(",") if s.strip()]
        impact = analyzer.impacted_by_services(services)
        impact["services"] = analyzer.build_service_flow_map().get("services", {})
    else:
        impact = analyzer.build_service_flow_map()

    html_text = render_dashboard_html(summary, impact=impact)
    md_text = render_dashboard_markdown(summary, impact=impact)

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(html_text, encoding="utf-8")

    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if args.md_out:
        Path(args.md_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md_out).write_text(md_text, encoding="utf-8")

    _print_json({
        "ok": True,
        "out": args.out,
        "json_out": args.json_out,
        "md_out": args.md_out,
        "totals": summary.get("totals"),
    })
    return 0


def cmd_report_impact(args: argparse.Namespace) -> int:
    from .reporting.impact import ImpactAnalyzer
    analyzer = ImpactAnalyzer(flows_dir=args.flows, contracts_dir=args.contracts)
    if args.contract:
        result = analyzer.impacted_by_contract(args.contract)
    elif args.service:
        services = [s.strip() for s in args.service.split(",") if s.strip()]
        result = analyzer.impacted_by_services(services)
    else:
        result = analyzer.build_service_flow_map()
    _print_json(result)
    return 0


def cmd_bruno_load(args: argparse.Namespace) -> int:
    from .bruno.parser import load_collection
    coll = load_collection(args.path)
    # keep output safe/compact
    out = {
        "ok": True,
        "name": coll.get("name"),
        "path": coll.get("path"),
        "environments": [e.get("name") for e in (coll.get("environments") or [])],
        "requests": [
            {
                "name": r.get("name"),
                "method": r.get("method"),
                "url": r.get("url"),
                "rel_path": r.get("rel_path"),
                "seq": r.get("seq"),
                "auth_mode": r.get("auth_mode"),
                "has_assertions": r.get("has_assertions"),
                "has_scripts": r.get("has_scripts"),
                "has_tests": r.get("has_tests"),
            }
            for r in (coll.get("requests") or [])
        ],
        "warnings": coll.get("warnings") or [],
    }
    _print_json(out)
    return 0


def _load_bruno_mapping_preset(name: str, config_path: str = "config/bruno_mappings.json") -> dict:
    p = Path(config_path)
    if not p.is_absolute():
        p = (Path(os.getcwd()) / p).resolve()
    if not p.exists():
        raise ValueError(f"Bruno mapping presets file not found: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    presets = (data or {}).get("presets") or {}
    preset = presets.get(name)
    if not preset:
        raise ValueError(f"Bruno mapping preset not found: {name}")
    return preset


def cmd_bruno_presets_list(args: argparse.Namespace) -> int:
    config_path = args.config
    p = Path(config_path)
    if not p.is_absolute():
        p = (Path(os.getcwd()) / p).resolve()
    if not p.exists():
        _print_json({"ok": True, "presets": [], "count": 0, "config": str(p), "note": "No presets file yet"})
        return 0
    data = json.loads(p.read_text(encoding="utf-8"))
    presets = []
    for name, preset in ((data or {}).get("presets") or {}).items():
        if isinstance(preset, dict):
            presets.append({"name": name, **{k: v for k, v in preset.items() if k != "name"}})
    presets.sort(key=lambda x: (x.get("name") or "").lower())
    _print_json({"ok": True, "presets": presets, "count": len(presets), "config": str(p)})
    return 0


def _bruno_report_ok(report: dict) -> bool:
    """A run passes only if the run completed AND no request failed or errored (dry-run excluded)."""
    if not report.get("ok"):
        return False
    if report.get("dry_run"):
        return True
    c = report.get("counts") or {}
    return int(c.get("failed", 0) or 0) == 0 and int(c.get("error", 0) or 0) == 0


def cmd_bruno_run(args: argparse.Namespace) -> int:
    from .bruno.runner import BrunoRunner
    from .bruno.parser import load_collection
    from .http.redactor import Redactor

    # Load mapping preset (CLI flags override preset values)
    preset = {}
    if getattr(args, "mapping_preset", None):
        preset = _load_bruno_mapping_preset(args.mapping_preset, getattr(args, "mappings_config", "config/bruno_mappings.json"))

    extra_vars: dict = {}
    # preset extra vars not stored currently; only explicit --var overrides
    for item in (args.var or []):
        if "=" not in item:
            print(json.dumps({"ok": False, "error": f"Invalid --var '{item}' (expected KEY=VALUE)"}), file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        extra_vars[k] = v

    request_auth_profiles: dict = {}
    # preset mappings first, then CLI overrides
    for k, v in (preset.get("request_auth_profiles") or {}).items():
        if k and v:
            request_auth_profiles[str(k)] = str(v)
    for item in (args.request_auth_profile or []):
        if "=" not in item:
            print(json.dumps({"ok": False, "error": f"Invalid --request-auth-profile '{item}' (expected REL_PATH_OR_NAME=PROFILE)"}), file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        request_auth_profiles[k.strip()] = v.strip()

    auth_profile_default = args.auth_profile or preset.get("auth_profile") or None
    auth_profile_env = args.auth_profile_env or "default"
    if preset and args.auth_profile_env == "default" and preset.get("auth_profile_env"):
        auth_profile_env = preset.get("auth_profile_env")
    env_name = args.env or preset.get("environment") or None

    auth_broker = None
    if auth_profile_default or request_auth_profiles:
        from .auth.broker import AuthBroker
        auth_broker = AuthBroker.from_config(args.auth_config)

    # load to validate path early and give friendly errors
    coll = load_collection(args.path)
    selected = args.select or None

    if getattr(args, "execute_js", False) and not getattr(args, "dry_run", False):
        from .bruno.js_sandbox import status as _js_status
        _st = _js_status()
        if not _st.get("available"):
            print(f"JS execution refused: sandbox not available: {_st.get('reason')}")
            return 2

    runner = BrunoRunner(redactor=Redactor(), timeout_seconds=args.timeout)
    report = runner.run_collection(
        args.path,
        environment=env_name,
        environment_vars=extra_vars or None,
        selected=selected,
        folder=getattr(args, "folder", None),
        stop_on_fail=args.stop_on_fail,
        timeout_seconds=args.timeout,
        dry_run=bool(getattr(args, "dry_run", False)),
        auth_broker=auth_broker,
        auth_profile_default=auth_profile_default,
        auth_profile_env=auth_profile_env,
        request_auth_profiles=request_auth_profiles or None,
        execute_js=bool(getattr(args, "execute_js", False)),
    )

    # Save report
    out_path = args.out
    if not out_path:
        if report.get('dry_run'):
            out_path = None  # don't pollute run history with previews by default
        else:
            # default save location
            out_dir = Path(args.report_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            ts = time.strftime("%Y%m%d_%H%M%S")
            safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in (coll.get("name") or "bruno"))
            out_path = str(out_dir / f"{safe_name}_{ts}.json")
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        report["report_path"] = out_path
    else:
        report["report_path"] = None

    # Optional exports
    exports = {}
    if getattr(args, "junit_out", None) or getattr(args, "html_out", None) or getattr(args, "md_out", None):
        from .bruno.report import to_junit_xml, to_html, to_markdown
        if getattr(args, "junit_out", None):
            p = Path(args.junit_out)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(to_junit_xml(report), encoding="utf-8")
            exports["junit"] = str(p)
        if getattr(args, "html_out", None):
            p = Path(args.html_out)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(to_html(report), encoding="utf-8")
            exports["html"] = str(p)
        if getattr(args, "md_out", None):
            p = Path(args.md_out)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(to_markdown(report), encoding="utf-8")
            exports["markdown"] = str(p)
        report["exports"] = exports

    if args.format == "summary":
        lines = []
        coll_name = report.get('collection')
        if isinstance(coll_name, dict):
            coll_name = coll_name.get('name') or coll_name.get('path')
        lines.append(f"Collection: {coll_name}")
        status_label = 'DRY-RUN' if report.get('dry_run') else ('PASS' if _bruno_report_ok(report) else 'FAIL')
        lines.append(f"Status: {status_label}")
        c = report.get('counts') or {}
        if report.get('dry_run'):
            lines.append(f"Requests: {c.get('dry_run',0)}/{c.get('total',0)} previewed (no HTTP sent), {c.get('error',0)} errors, {c.get('skipped',0)} skipped")
        else:
            lines.append(f"Requests: {c.get('passed',0)}/{c.get('total',0)} passed, {c.get('failed',0)} failed, {c.get('error',0)} errors, {c.get('skipped',0)} skipped")
        if out_path:
            lines.append(f"Report: {out_path}")
        elif report.get('dry_run'):
            lines.append("Report: (not saved; use --out to save preview)")
        for k, v in (report.get('exports') or {}).items():
            lines.append(f"{k.capitalize()} report: {v}")
        for r in report.get("results") or []:
            _st = r.get("status")
            mark = "PASS" if _st == "passed" else ("SKIP" if _st == "skipped" else ("DRY" if _st == "dry_run" else "FAIL"))
            code = r.get('http_status') or r.get('status_code') or r.get('status')
            auth_src = r.get('auth_source')
            profile = r.get('auth_profile')
            extra = f"  [{auth_src}{':' + profile if profile else ''}]" if auth_src and (auth_src != 'bruno' or profile) else ''
            lines.append(f"  [{mark}] {r.get('method')} {r.get('name')} ({code}){extra}")
            if r.get('error'):
                lines.append(f"        error: {r['error']}")
        print("\n".join(lines))
    else:
        _print_json(report)

    return 0 if _bruno_report_ok(report) else 1


def cmd_ui(args: argparse.Namespace) -> int:
    try:
        import uvicorn  # noqa: F401
    except ModuleNotFoundError as e:
        missing = getattr(e, "name", None) or "uvicorn"
        print(
            f"UI dependencies are not installed (missing: {missing}).\n"
            "Install them with:\n"
            '  pip install -e ".[ui]"\n'
            "Then re-run: python -m ath ui",
            file=sys.stderr,
        )
        return 2
    try:
        import fastapi  # noqa: F401
    except ModuleNotFoundError as e:
        missing = getattr(e, "name", None) or "fastapi"
        print(
            f"UI dependencies are not installed (missing: {missing}).\n"
            "Install them with:\n"
            '  pip install -e ".[ui]"\n'
            "Then re-run: python -m ath ui",
            file=sys.stderr,
        )
        return 2
    os.environ.setdefault("ATH_PROJECT_ROOT", os.getcwd())
    uvicorn.run("ath.ui.server:app", host=args.host, port=args.port, reload=False)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ath", description="API Test Intelligence Hub CLI")
    sub = p.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="Scaffold config files")
    init_p.add_argument("--dir", default=".", help="Target directory (default: current dir)")
    init_p.add_argument("--force", action="store_true", help="Overwrite existing files")
    init_p.set_defaults(func=cmd_init)

    # --- auth ---
    auth = sub.add_parser("auth", help="Auth broker commands")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)

    ls = auth_sub.add_parser("list", help="List configured auth profiles")
    ls.add_argument("--config", default="config/auth.yaml")
    ls.add_argument("--env", default="default")
    ls.set_defaults(func=cmd_auth_list)

    desc = auth_sub.add_parser("describe", help="Show safe profile config (secrets masked)")
    desc.add_argument("profile")
    desc.add_argument("--config", default="config/auth.yaml")
    desc.add_argument("--env", default="default")
    desc.set_defaults(func=cmd_auth_describe)

    test = auth_sub.add_parser("test", help="Acquire auth and show safe result metadata")
    test.add_argument("profile")
    test.add_argument("--config", default="config/auth.yaml")
    test.add_argument("--env", default="default")
    test.add_argument("--show-headers", action="store_true", help="Show header/cookie/query names (never values)")
    test.set_defaults(func=cmd_auth_test)

    adapters_p = auth_sub.add_parser("adapters", help="List available auth adapter types")
    adapters_p.set_defaults(func=cmd_auth_adapters)

    # --- flow ---
    flow = sub.add_parser("flow", help="Flow orchestrator commands")
    flow_sub = flow.add_subparsers(dest="flow_command", required=True)

    run_p = flow_sub.add_parser("run", help="Run a flow YAML/JSON definition")
    run_p.add_argument("flow", help="Path to flow YAML file")
    run_p.add_argument("--auth-config", default="config/auth.yaml", help="Auth config path")
    run_p.add_argument("--settings", default="config/settings.yaml", help="Settings config path")
    run_p.add_argument("--env", default=None, help="Environment name (overrides flow env)")
    run_p.add_argument("--report-dir", default="reports/flows", help="Directory for flow reports")
    run_p.add_argument("--var", action="append", help="Runtime variable override KEY=VALUE (repeatable)")
    run_p.add_argument("--no-capture", action="store_true", help="Disable per-request HTTP capture files")
    run_p.add_argument("--contracts", default=None, help="Contract registry root directory (enables contract validation)")
    run_p.add_argument("--auto-validate-contracts", action="store_true", help="Validate responses against contracts when service spec exists")
    run_p.set_defaults(func=cmd_flow_run)

    val_p = flow_sub.add_parser("validate", help="Validate a flow definition (static checks)")
    val_p.add_argument("flow", help="Path to flow YAML file")
    val_p.add_argument("--settings", default=None, help="Settings config path (optional; enables service resolution checks)")
    val_p.add_argument("--env", default=None, help="Environment name for service resolution checks")
    val_p.set_defaults(func=cmd_flow_validate)

    # --- contract ---
    contract = sub.add_parser("contract", help="Contract registry / validation / diff commands")
    csub = contract.add_subparsers(dest="contract_command", required=True)

    clist = csub.add_parser("list", help="List contract specs in a registry")
    clist.add_argument("--root", default="contracts", help="Contracts root directory")
    clist.set_defaults(func=cmd_contract_list)

    cval = csub.add_parser("validate", help="Validate a response body against an OpenAPI spec")
    cval.add_argument("--spec", required=True, help="Path to OpenAPI spec file")
    cval.add_argument("--status", type=int, required=True, help="HTTP status code")
    cval.add_argument("--body-file", default=None, help="Path to JSON response body file")
    cval.add_argument("--body", default=None, help="Inline JSON response body")
    cval.add_argument("--operation-id", default=None, help="OpenAPI operationId")
    cval.add_argument("--method", default=None, help="HTTP method (used with --path)")
    cval.add_argument("--path", default=None, help="API path (used with --method)")
    cval.add_argument("--allow-undocumented-status", action="store_true")
    cval.set_defaults(func=cmd_contract_validate)

    cdiff = csub.add_parser("diff", help="Diff two OpenAPI specs and report breaking changes")
    cdiff.add_argument("--old", required=True, help="Old spec path")
    cdiff.add_argument("--new", required=True, help="New spec path")
    cdiff.add_argument("--format", choices=["json", "markdown"], default="json")
    cdiff.add_argument("--out", default=None, help="Write report to file (.md or .json)")
    cdiff.set_defaults(func=cmd_contract_diff)

    cgen = csub.add_parser("generate", help="Generate a flow skeleton from an OpenAPI spec")
    cgen.add_argument("--spec", required=True, help="Path to OpenAPI spec file")
    cgen.add_argument("--service", required=True, help="Service name to use in generated flow")
    cgen.add_argument("--auth-profile", default="default", help="Auth profile name to use")
    cgen.add_argument("--env", default="staging")
    cgen.add_argument("--max-operations", type=int, default=20)
    cgen.add_argument("--out", default=None, help="Output YAML file path")
    cgen.set_defaults(func=cmd_contract_generate)

    # --- ai ---
    ai = sub.add_parser("ai", help="AI copilot commands (grounded, review-gated)")
    ai_sub = ai.add_subparsers(dest="ai_command", required=True)

    tri = ai_sub.add_parser("triage", help="Triage a failed flow run report")
    tri.add_argument("--report", required=True, help="Path to flow run JSON report")
    tri.add_argument("--llm", choices=["none", "mock", "openai"], default="none", help="Optional LLM enrichment provider")
    tri.add_argument("--format", choices=["json", "markdown"], default="json")
    tri.add_argument("--out", default=None, help="Write output to file")
    tri.set_defaults(func=cmd_ai_triage)

    cov = ai_sub.add_parser("coverage", help="Suggest coverage gaps from spec + existing flows")
    cov.add_argument("--spec", required=True, help="OpenAPI spec path")
    cov.add_argument("--service", default=None, help="Service name")
    cov.add_argument("--flow", action="append", help="Existing flow YAML path (repeatable)")
    cov.add_argument("--out", default=None)
    cov.set_defaults(func=cmd_ai_coverage)

    dflow = ai_sub.add_parser("draft-flow", help="Draft a flow YAML skeleton from OpenAPI (review-gated)")
    dflow.add_argument("--spec", required=True)
    dflow.add_argument("--service", required=True)
    dflow.add_argument("--auth-profile", default="default")
    dflow.add_argument("--env", default="staging")
    dflow.add_argument("--out", default=None, help="Output flow YAML path")
    dflow.set_defaults(func=cmd_ai_draft_flow)

    ddiff = ai_sub.add_parser("draft-from-diff", help="Draft test ideas from a contract diff (review-gated)")
    ddiff.add_argument("--old", required=True)
    ddiff.add_argument("--new", required=True)
    ddiff.add_argument("--out", default=None)
    ddiff.set_defaults(func=cmd_ai_draft_from_diff)

    ask = ai_sub.add_parser("ask", help="Ask a question grounded in local artifacts (specs/flows/reports)")
    ask.add_argument("question", help="Question to ask")
    ask.add_argument("--roots", nargs="*", default=None, help="Artifact roots to search (default: contracts flows reports config)")
    ask.add_argument("--top-k", type=int, default=5)
    ask.add_argument("--llm", choices=["none", "mock", "openai"], default="none")
    ask.add_argument("--format", choices=["json", "markdown"], default="markdown")
    ask.set_defaults(func=cmd_ai_ask)

    # --- data ---
    data = sub.add_parser("data", help="Test data factory commands")
    data_sub = data.add_subparsers(dest="data_command", required=True)

    dgen = data_sub.add_parser("generate", help="Generate test data (from OpenAPI, JSON schema, or sample cross-component set)")
    dgen.add_argument("--spec", default=None, help="OpenAPI spec path")
    dgen.add_argument("--schema", default=None, help="JSON schema file path (generate from schema)")
    dgen.add_argument("--operation-id", default=None)
    dgen.add_argument("--method", default=None)
    dgen.add_argument("--path", default=None)
    dgen.add_argument("--seed", type=int, default=42)
    dgen.set_defaults(func=cmd_data_generate)

    dmask = data_sub.add_parser("mask", help="Mask/anonymize PII in a JSON file")
    dmask.add_argument("--file", required=True)
    dmask.add_argument("--mode", choices=["mask", "anonymize"], default="anonymize")
    dmask.add_argument("--out", default=None)
    dmask.set_defaults(func=cmd_data_mask)

    # --- report ---
    report = sub.add_parser("report", help="Quality dashboard and impact analysis")
    report_sub = report.add_subparsers(dest="report_command", required=True)

    dash = report_sub.add_parser("dashboard", help="Generate quality dashboard (HTML/JSON/MD)")
    dash.add_argument("--reports", default="reports/flows", help="Flow run reports directory")
    dash.add_argument("--flows", default="flows", help="Flows directory")
    dash.add_argument("--contracts", default="contracts", help="Contracts directory")
    dash.add_argument("--out", default="reports/dashboard.html", help="Output HTML path")
    dash.add_argument("--json-out", default="reports/dashboard.json", help="Output JSON summary path")
    dash.add_argument("--md-out", default="reports/dashboard.md", help="Output Markdown summary path")
    dash.add_argument("--changed-service", default=None, help="Comma-separated changed services for impact view")
    dash.set_defaults(func=cmd_report_dashboard)

    impact = report_sub.add_parser("impact", help="Show flows impacted by a service/spec change")
    impact.add_argument("--service", default=None, help="Comma-separated changed service names")
    impact.add_argument("--contract", default=None, help="Changed contract spec path (service inferred)")
    impact.add_argument("--flows", default="flows")
    impact.add_argument("--contracts", default="contracts")
    impact.set_defaults(func=cmd_report_impact)

    # --- bruno ---
    bruno = sub.add_parser("bruno", help="Bruno collection runner (MVP)")
    bruno_sub = bruno.add_subparsers(dest="bruno_command", required=True)

    bload = bruno_sub.add_parser("load", help="Load and inspect a Bruno collection or .bru file")
    bload.add_argument("path", help="Path to Bruno collection folder, .bru/.yml file, or .zip export")
    bload.set_defaults(func=cmd_bruno_load)

    brun = bruno_sub.add_parser("run", help="Run a Bruno collection (sequential)")
    brun.add_argument("path", help="Path to Bruno collection folder, .bru/.yml file, or .zip export")
    brun.add_argument("--env", default=None, help="Environment name (from collection environments) or path")
    brun.add_argument("--var", action="append", help="Runtime variable override KEY=VALUE (repeatable)")
    brun.add_argument("--select", action="append", help="Request rel_path or name to run (repeatable). Default: all")
    brun.add_argument("--folder", default=None, help="Run only requests under this folder/prefix (rel_path prefix)")
    brun.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout seconds")
    brun.add_argument("--stop-on-fail", action="store_true", help="Stop after first failed/errored request")
    brun.add_argument("--auth-config", default="config/auth.yaml", help="Auth broker config (used when mapping profiles)")
    brun.add_argument("--auth-profile", default=None, help="Default Auth Broker profile to use for requests (overrides Bruno auth)")
    brun.add_argument("--auth-profile-env", default="default", help="Auth Broker environment for mapped profiles")
    brun.add_argument("--request-auth-profile", action="append", help="Per-request mapping REL_PATH_OR_NAME=PROFILE (repeatable)")
    brun.add_argument("--mapping-preset", default=None, help="Name of a saved Bruno mapping preset (config/bruno_mappings.json)")
    brun.add_argument("--mappings-config", default="config/bruno_mappings.json", help="Path to Bruno mapping presets JSON")
    brun.add_argument("--report-dir", default="reports/bruno", help="Directory for run reports")
    brun.add_argument("--out", default=None, help="Write JSON report to this path")
    brun.add_argument("--junit-out", default=None, help="Write JUnit XML report to this path")
    brun.add_argument("--html-out", default=None, help="Write HTML report to this path")
    brun.add_argument("--md-out", default=None, help="Write Markdown report to this path")
    brun.add_argument("--dry-run", action="store_true", help="Resolve/preview requests without sending HTTP (no response/assertion execution)")
    brun.add_argument("--format", choices=["json", "summary"], default="summary", help="Console output format")
    brun.add_argument("--execute-js", action="store_true", help="Run Bruno pre-request/post-response/tests scripts in the isolated JS sandbox (no network, no filesystem). Opt-in; only for trusted collections.")
    brun.set_defaults(func=cmd_bruno_run)

    bpresets = bruno_sub.add_parser("presets", help="List saved Bruno→Auth Broker mapping presets")
    bpresets.add_argument("action", nargs="?", default="list", choices=["list"], help="Action (default: list)")
    bpresets.add_argument("--config", default="config/bruno_mappings.json", help="Path to Bruno mapping presets JSON")
    bpresets.set_defaults(func=cmd_bruno_presets_list)

    # --- ui ---
    ui = sub.add_parser("ui", help="Start the web UI server")
    ui.add_argument("--host", default="0.0.0.0")
    ui.add_argument("--port", type=int, default=8000)
    ui.set_defaults(func=cmd_ui)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except AuthError as e:
        print(json.dumps({"ok": False, "error": str(e)}), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
