# agent.md — API Test Intelligence Hub (`api-test-hub`)

This file guides AI coding agents (and developers) making future enhancements to this repository.
Read this before changing code. Prefer small, tested, modular changes that preserve the existing conventions.

## 1) Project purpose

`api-test-hub` is a modular internal platform for testing **multi-component, API-driven product systems** where:
- services interact via API endpoints (create/read/update records across components),
- authentication varies by service (OAuth2, API keys, JWT, session/cookie, custom token exchanges),
- a few UI tests may exist, but the primary focus is API/integration flow reliability.

The platform is built for long-run use in a product-based software company.

## 2) Current architecture (built modules)

```text
config/                 # env/service config + auth profiles (NO secrets)
contracts/              # versioned OpenAPI specs per service
flows/                  # YAML business-flow definitions
src/ath/
  core/                 # shared utilities (templating/extraction)
  auth/                 # Module 1: Auth Broker (pluggable adapters + cache + audit)
  http/                 # Module 1: auth-aware HTTP client + redaction + capture
  flows/                # Module 2: flow runner/loader/assertions
  contracts/            # Module 3: OpenAPI registry/validator/diff/generator
  ai/                   # Module 4: triage/coverage/drafting/retrieval/redaction gate/providers
  data/                 # Module 5: test data factory/graph/masking/seeding
  reporting/            # Module 6: quality dashboard/metrics aggregation/impact analysis
  bruno/                # Bruno collection runner (MVP): parse .bru + run + map to Auth Broker
  ui/                   # Web UI: FastAPI backend + static React SPA
examples/               # runnable demos (mock-server based, no real creds)
tests/                  # pytest suite
reports/                # generated run artifacts (redacted) / dashboards
```

### Module responsibilities

- **Module 1 — Auth Broker (`ath.auth`)**: resolve auth for a profile+env; return ready-to-use headers/cookies/query. Supports OAuth2 CC/password, API key, static bearer, signed JWT, session login, custom multi-hop token exchange.
- **Module 1 — HTTP/Capture (`ath.http`)**: inject auth, add correlation ID, capture redacted request/response artifacts.
- **Module 2 — Flow Orchestrator (`ath.flows`)**: run YAML multi-step flows across services; variable extraction, assertions, retries, polling, cleanup, flow reports.
- **Module 3 — Contract & Schema Intelligence (`ath.contracts`)**: OpenAPI registry, response schema validation, breaking-change diff, flow skeleton generation; integrates with flow runner.
- **Module 4 — AI Test Copilot (`ath.ai`)**: deterministic grounded triage/coverage/diff-test-ideas/Q&A; optional LLM enrichment behind a redaction gate; review-gated outputs.
- **Module 5 — Test Data Factory (`ath.data`)**: seeded deterministic data, cross-component entity graph, schema-aware payloads, PII masking/anonymization, seed/teardown helpers.
- **Module 6 — Quality Dashboard (`ath.reporting`)**: aggregates flow reports into pass/fail/flake/MTTR/contract-violation metrics; PR impact (changed service/spec -> impacted flows); HTML/JSON/MD export.
- **Bruno runner (`ath.bruno`, MVP)**: loads Bruno collections/environments (`.bru`), runs requests sequentially with variable resolution, simple assertions, post-response var extraction, redacted reports, and optional Auth Broker profile mapping. Bruno JS scripts/tests run only when explicitly enabled (`execute_js` / `--execute-js` / UI checkbox) inside an isolated sandbox (`ath.bruno.js_sandbox`: no network, no filesystem, empty env, timeouts; fails closed if isolation is unavailable). The sandbox is engine-agnostic: a hardened Docker/Podman container (auto-detected, image `ath-js-sandbox:1` built from `src/ath/bruno/js/Dockerfile`, rebuilt when the runner changes) is preferred, with a Linux `unshare` process fallback. Container tests are skipped when no engine is active. Default runs use the safe script-lite subset.
- **Web UI (`ath.ui`)**: FastAPI backend + React SPA for managing/running modules; serves prebuilt static bundle from `src/ath/ui/static/`.

## 3) Non-negotiable guardrails

- **No secrets in code/config.** `config/auth.yaml` must contain references only (`${ENV_VAR}`, `file:`, `vault://...`). Never commit `.env` or real credentials.
- **Never leak secrets/PII to logs, reports, or LLMs.** Use `ath.http.redactor.Redactor` / `ath.ai.redaction.AIRedactionGate`. Captured artifacts must be redacted by default.
- **Deterministic core, AI at the edges.** Auth, flow execution, schema validation, diff, and metrics are deterministic. AI may draft/summarize/suggest but must be review-gated and grounded in artifacts.
- **No auto-apply of AI output.** AI-generated tests/flows/triage are suggestions/drafts. Humans review before merge/use.
- **Correlation IDs everywhere.** Preserve/propagate correlation IDs across flow steps and HTTP calls for cross-service debugging.
- **Small, testable changes.** Add/adjust tests with behavior changes. Do not break existing demos/tests.

## 4) Local dev / run / test

```bash
cd api-test-hub
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# tests
pytest -q

# demos (self-contained, local mock servers, no real creds)
python examples/demo_auth_broker.py
python examples/demo_flow_runner.py
python examples/demo_contracts.py
python examples/demo_ai_copilot.py
python examples/demo_data_factory.py

# dashboard
python -m ath report dashboard --reports reports/flows --flows flows --contracts contracts --out reports/dashboard.html
```

CLI entry point: `python -m ath ...` (or `ath ...` if installed as script).

## 5) Key configs and artifacts

- `config/auth.yaml` — auth profiles (no secrets). Env-specific overrides live under `profiles.<name>.environments.<env>`.
- `config/settings.yaml` — environments and service base URLs.
- `.env` — local secrets for demos/dev only; never commit real secrets. See `.env.example`.
- `contracts/<service>/openapi.yaml` — source-of-truth API contracts.
- `flows/*.yaml` — business flow definitions.
- `reports/` — redacted captures, flow run reports, diffs, dashboard outputs.

## 6) Extension recipes (preferred patterns)

### Add a new auth type
1. Create `src/ath/auth/adapters/<name>.py`.
2. Subclass `AuthAdapter`, set `type_name`, implement `authenticate()` (and `refresh()` if supported).
3. Resolve secrets via `self._resolve_secret(...)` / `self.secret_resolver.resolve(...)`; never read raw secrets from config.
4. Register in `src/ath/auth/adapters/__init__.py`.
5. Add config example to `config/auth.yaml` / CLI templates.
6. Add tests in `tests/` (mock HTTP with `respx` or `httpx.MockTransport`).

### Add a new flow
1. Create `flows/<name>.yaml`.
2. Use `service` + `path` (resolved via `config/settings.yaml`) and `auth_profile` (resolved via Module 1).
3. Extract IDs/tokens needed by downstream steps.
4. Add assertions and cleanup (`when: on_failure`, `allow_failure: true` where appropriate).
5. Validate: `python -m ath flow validate flows/<name>.yaml --settings config/settings.yaml --env <env>`.

### Add/update a contract
1. Put spec at `contracts/<service>/openapi.yaml` (or versioned path).
2. Run `ath contract validate` against captured responses as needed.
3. On spec changes, run `ath contract diff --old ... --new ... --format markdown`.
4. Run impacted flows with `--contracts contracts --auto-validate-contracts`.

### Add an AI provider
1. Implement `LLMProvider.generate()` in `src/ath/ai/providers.py` (or a new module).
2. Keep it optional; do not make deterministic features depend on network/LLM availability.
3. Ensure all prompts pass through `AIRedactionGate` before provider call.
4. Add tests with a mock provider (no real network).

### Add a new metric/report
1. Extend `ath.reporting.aggregator.ReportAggregator` for computation.
2. Extend `ath.reporting.dashboard` for HTML/MD rendering.
3. Add CLI flag/output in `ath.cli` if needed.
4. Add tests using synthetic report JSON files.

## 7) Coding conventions

- Python >= 3.10; type hints preferred; keep dependencies minimal.
- Use `dataclasses`/simple dicts consistently with existing modules.
- Keep module boundaries clean: `auth` does not depend on `flows`; `flows` may use `auth`/`http`/`contracts`; `ai` may read artifacts but must not mutate prod systems.
- Prefer explicit, safe error messages (no secret values).
- New YAML/JSON outputs should be machine-readable and stable.
- HTML reports must be self-contained (inline CSS, no external scripts/styles/assets).

## 8) Testing conventions

- All tests run with `pytest -q` from project root.
- Use local mock HTTP servers or `respx`/`httpx.MockTransport`; no real external services.
- For flow-runner tests, use small poll intervals/timeouts.
- Assert that secrets/PII do not appear in captured/audit/LLM-prompt outputs.
- Keep demos runnable: `python examples/demo_*.py`.

## 9) Known limitations / enhancement backlog

High-value next enhancements:

- **Flow runner**: parallel steps (where safe), `depends_on` DAG, data-driven iterations, richer JSONPath/JQ extraction, better form/multipart support.
- **Contracts**: external `$ref` resolution, OpenAPI 3.1 full support, request-body validation, protobuf/GraphQL schema support, contract publish/version policy.
- **Auth**: mTLS/cert profiles, OIDC discovery, token introspection checks, per-step auth override in flows, secret-manager adapters (Vault/AWS/GCP/Azure).
- **Data factory**: DB/queue seeders, stateful cleanup registry, domain model plugins, property-based/fuzz generation from schemas.
- **AI copilot**: vector index (optional), trace/log ingestion adapters (OpenTelemetry/ELK), PR comment generation, flaky-test clustering, confidence scoring with eval set.
- **Reporting**: trend history over time, CI annotations (JUnit/Allure), ownership mapping, SLA/SLO quality gates, web UI service.
- **Security/compliance**: policy checks for secret/PII leaks in CI, audit retention, role-based access for real-env runs.

## 10) Web UI (`ath.ui`)

The UI is a thin management layer over the existing modules (no business logic duplication).

- Backend: `src/ath/ui/server.py` (FastAPI). Exposes REST endpoints that call module APIs directly (`AuthBroker`, `FlowRunner`/loader, `ContractRegistry`/validator/diff/generator, `TestDataFactory`/`PIIMasker`, `AICopilot`, `build_dashboard`/`impacted_flows`). Serves the built SPA from `frontend/dist`.
- Frontend: `src/ath/ui/frontend/` (Vite + React, single `App.jsx`). Prebuilt bundle is shipped in `src/ath/ui/static/` (served by FastAPI). Rebuild with `npm run build` in `frontend/` (outputs to `../static`).
- Run: `python -m ath ui --host 0.0.0.0 --port 8000` (or `ATH_PROJECT_ROOT=/path uvicorn ath.ui.server:app --host 0.0.0.0 --port 8000`).
- Config: `ATH_PROJECT_ROOT` sets the workspace root; defaults to cwd.
- Security: never return raw secrets; token test responses use broker's redacted audit/output shape; AI endpoints use `AIRedactionGate`. Keep CORS restricted appropriately for non-local deployments.
- When adding a new module capability, expose it via an API endpoint in `server.py` and a UI panel/page in `frontend/src/App.jsx`, then rebuild the frontend (`npm run build` in `frontend/`).

## 11) Definition of done for enhancements

An enhancement is done when:
- code is implemented in the right module with clear boundaries,
- config/schema changes are documented (README/docs/examples),
- tests are added/updated and `pytest -q` passes,
- demos still run (or a new demo is added for the feature),
- no secrets/PII leak into logs/captures/reports/prompts,
- outputs remain reviewable and deterministic where required.
