# Module Plan (priority order)

## ✅ Module 1 — Auth Broker + Redacted HTTP Capture (BUILT)

**Solves:** multiple auth types, token exchange chains, token expiry/refresh, secret leakage in logs/reports.

**Delivered:**
- `ath.auth.broker.AuthBroker` — unified entry point: `get_auth(profile, env=...)`
- Pluggable adapters (`src/ath/auth/adapters/`):
  - `oauth2_client_credentials`
  - `oauth2_password`
  - `api_key` (header or query)
  - `bearer_static`
  - `jwt_signed` (HS*/RS*/ES* via PyJWT)
  - `session_login` (cookie or JSON token extraction + optional CSRF)
  - `custom_token_exchange` (config-driven multi-hop token exchange chain)
- Secret resolution (`ath.auth.vault.SecretResolver`): `${ENV}`, `env:`, `dotenv:`, `file:`, `vault://`, `literal:`
- In-memory token cache with expiry/leeway
- Safe audit log (metadata only, no secrets)
- `ath.http.client.CapturedHttpClient` — auth-aware HTTP client with correlation IDs
- `ath.http.redactor.Redactor` — redacts secrets/PII in headers, bodies, query params, and text
- CLI (`ath`) for listing/describing/testing profiles
- Demo + 22 passing tests

**Run:**
```bash
cd /home/user/api-test-hub
pip install -e ".[dev]"
python examples/demo_auth_broker.py
pytest -q
```

---

## ✅ Module 2 — Flow Orchestrator (BUILT)

**Solves:** multi-component end-to-end API flows (create → exchange → confirm across services).

**Delivered:**
- Flow definitions as YAML (`flows/*.yaml`) with variables, steps, cleanup
- Per-step auth profile (`auth_profile`) resolved by Module 1 AuthBroker
- Variable extraction from response body (`$.path`), headers (`header:...`), cookies, status
- Template rendering (`{{var}}`) across URL/headers/query/body
- Assertion engine: status, body/header rules (`equals`, `contains`, `exists`, `not_empty`, `regex`, `gt/gte/lt/lte`, `length`, `any_of`)
- Retries (attempts/backoff/retry_on_status)
- Polling for eventual consistency (`poll.until` + interval + timeout)
- Cleanup steps (`when: always|on_failure|on_success`, `allow_failure`)
- Per-request redacted HTTP captures + flow run JSON report
- CLI: `ath flow run ...` and `ath flow validate ...`

**Run:**
```bash
python examples/demo_flow_runner.py
python -m ath flow validate flows/create_order_e2e.yaml --settings config/settings.yaml --env local
```

---

## ✅ Module 3 — Contract & Schema Intelligence (BUILT)

**Delivered:**
- File-based contract registry (`contracts/<service>/openapi.yaml`)
- OpenAPI loader + local $ref resolution + operation lookup (by operationId or method+path template)
- Response validation against OpenAPI response schemas (JSON Schema) with structured issues
- Schema drift / breaking-change diff (endpoints removed/added, required/type/enum/property changes) with markdown report
- Deterministic flow skeleton generation from OpenAPI specs
- Flow runner integration: `--contracts ... --auto-validate-contracts` (per-step contract checks in flow reports)
- CLI: `ath contract list|validate|diff|generate`

**Run:**
```bash
python examples/demo_contracts.py
python -m ath contract diff --old contracts/orders/openapi.yaml --new contracts/orders/openapi_v2_breaking.yaml --format markdown
```

---

## ✅ Module 4 — AI Test Copilot (BUILT)

**Delivered:**
- Deterministic, grounded failure triage from flow reports (classifies auth/contract/data/routing/server/async/connectivity failures; cites evidence + correlation ID + next actions)
- Coverage gap suggestions from OpenAPI spec + existing flows (missing ops, negative auth/validation/404/409 cases, boundary/idempotency hints)
- Draft test ideas from contract diff (breaking-change driven, review-gated)
- Flow skeleton drafting from spec (review-gated, wraps Module 3 generator)
- Grounded Q&A over local artifacts (lightweight local retriever over contracts/flows/reports/config)
- Pluggable LLM provider interface (`NullProvider`, `MockProvider`, `OpenAICompatibleProvider`) — optional enrichment only
- Mandatory redaction gate before any LLM call (secrets/PII scrubbed)
- CLI: `ath ai triage|coverage|draft-flow|draft-from-diff|ask`

**Guardrails (enforced):** no secrets/PII to LLM, citations to source artifacts, outputs marked draft/review-required, no auto-apply.

**Run:**
```bash
python examples/demo_ai_copilot.py
python -m ath ai triage --report reports/flows/<failed>.json --format markdown
python -m ath ai coverage --spec contracts/orders/openapi.yaml --service orders --flow flows/create_order_e2e.yaml
```

---

## ✅ Module 5 — Test Data Factory (BUILT)

**Delivered:**
- `TestDataFactory` with seeded deterministic generation
- Domain builders with cross-component referential consistency (`customer -> order -> invoice -> payment`) via `EntityGraph`
- Schema-aware payload generation from JSON Schema / OpenAPI request schemas
- PII masking/anonymization (`mask` / `anonymize` modes) for real-env data reuse
- Seed/teardown helper (`DataSeeder`) for API-driven test data setup/cleanup
- CLI: `ath data generate`, `ath data mask`

**Run:**
```bash
python examples/demo_data_factory.py
python -m ath data generate --spec contracts/orders/openapi.yaml --operation-id createOrder
```

---

## ✅ Module 6 — Quality Dashboard (BUILT)

**Delivered:**
- Aggregates flow run reports into quality metrics (pass/fail, pass rate, flake detection, MTTR proxy)
- Contract-violation counts (from Module 3 runtime checks) by service
- Per-flow health table + recent failures with correlation IDs
- PR/change impact analysis: changed service/spec -> impacted flows
- Exportable HTML/JSON/Markdown dashboard
- CLI: `ath report dashboard`, `ath report impact`

**Run:**
```bash
python -m ath report dashboard --reports reports/flows --flows flows --contracts contracts --out reports/dashboard.html --changed-service orders
python -m ath report impact --service orders
```

---

## Cross-cutting rules (all modules)

- Deterministic core, AI at the edges.
- No secrets/PII in config, logs, captures, or LLM prompts.
- Everything as code (configs, flows, prompts, schemas) in Git.
- Human review gate for AI-generated tests/assertions.
- Every module emits safe audit/telemetry metadata.
