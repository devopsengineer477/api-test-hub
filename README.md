# API Test Intelligence Hub (`api-test-hub`)

A modular, long-run internal platform for testing multi-component systems that interact through APIs.

Built for the realities of product-based teams:
- **Multi-component API flows** (create → exchange → confirm across services)
- **Multiple authentication models** (OAuth2, API keys, JWT, session login, custom token exchange chains)
- **Contract/schema drift detection** (catch breaking integration changes early)
- **Deterministic execution core + AI at the edges** (AI drafts/summarizes/suggests; execution and auth are deterministic)
- **Secure by default** (secrets from env/vault, redaction before logs/LLM use, no secrets in config)

## Module roadmap (priority order)

| Priority | Module | Status | Purpose |
|---|---|---|---|
| 1 | **Auth Broker** (`ath.auth`) | ✅ Built (v0.1) | Unified auth/token acquisition, caching, refresh, and audit for all auth types |
| 1 | **Redacted HTTP Client & Capture** (`ath.http`) | ✅ Built (v0.1) | Auth-aware HTTP client with redacted request/response capture for reports |
| 2 | **Flow Orchestrator** (`ath.flows`) | ✅ Built (v0.1) | Multi-step business-flow runner with variable extraction, assertions, retries, polling, cleanup |
| 3 | **Contract & Schema Intelligence** (`ath.contracts`) | ✅ Built (v0.1) | OpenAPI registry, response validation, drift/breaking-change diff, flow skeleton generation |
| 4 | **AI Test Copilot** (`ath.ai`) | ✅ Built (v0.1) | Grounded failure triage, coverage-gap suggestions, diff-driven test drafting, artifact Q&A (redaction-gated, review-gated) |
| 5 | **Test Data Factory** (`ath.data`) | ✅ Built (v0.1) | Seeded deterministic data, cross-component entity graph, schema-aware generation, PII masking/anonymization, seed/teardown |
| 6 | **Quality Dashboard** (`ath.reporting`) | ✅ Built (v0.1) | Pass/fail/flake/MTTR metrics, contract-violation trends, PR impact view, exportable HTML/JSON/MD dashboard |
| + | **Bruno Collection Runner** (`ath.bruno`) | ✅ Built (MVP) | Import/run Bruno collections in one go (env vars, Bruno auth, assertions) with optional Auth Broker profile mapping for complex token-exchange cases |

## Quick start

```bash
cd api-test-hub
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Optional: UI server dependencies
pip install -e ".[ui]"

# Start the web UI (manages the whole app from the browser)
python -m ath ui --host 0.0.0.0 --port 8000
# then open http://localhost:8000

# Module 1 demo (auth broker + redacted capture)
python examples/demo_auth_broker.py

# Module 2 demo (multi-component flow: orders + inventory + billing)
python examples/demo_flow_runner.py

# Module 3 demo (contract registry + validation + breaking-change diff + flow integration)
python examples/demo_contracts.py

# Module 4 demo (failure triage + coverage gaps + diff-driven test ideas + grounded Q&A)
python examples/demo_ai_copilot.py

# Module 5 demo (deterministic data + cross-component refs + schema-aware + PII masking)
python examples/demo_data_factory.py

# Module 6: generate quality dashboard from captured flow reports
python -m ath report dashboard --reports reports/flows --flows flows --contracts contracts --out reports/dashboard.html --changed-service orders

# Bruno (MVP): run a Bruno collection from the UI (Bruno page) or use the demo collection
# UI path: examples/bruno-hub-api  (env: local)

# Run tests
pytest -q
```

## Project layout

```text
api-test-hub/
  config/
    settings.yaml          # environments & service base URLs
    auth.yaml              # auth profiles (NO secrets - references env/vault keys)
  contracts/               # Module 3: versioned OpenAPI specs per service
    orders/openapi.yaml
    billing/openapi.yaml
    inventory/openapi.yaml
  flows/
    create_order_e2e.yaml  # example multi-component flow definition
  src/ath/
    core/                  # templating/utilities
    auth/                  # Module 1: Auth Broker
      broker.py            # unified entry point
      cache.py             # token cache with refresh-before-expiry
      vault.py             # secret resolvers (env, dotenv, file, vault interface)
      base.py              # adapter interface
      adapters/            # one adapter per auth type (pluggable)
    http/                  # Module 1: redacted HTTP client + capture
      client.py            # auth-aware httpx wrapper
      redactor.py          # secret/PII redaction
    flows/                 # Module 2: Flow Orchestrator
      runner.py            # executes YAML-defined flows (+ optional contract checks)
      loader.py            # flow/settings loader + service resolution
      assertions.py        # response assertion engine
    contracts/             # Module 3: Contract & Schema Intelligence
      registry.py          # file-based spec registry per service/version
      openapi.py           # OpenAPI loader, ref resolution, operation lookup
      validator.py         # response validation against OpenAPI/JSON Schema
      diff.py              # breaking/non-breaking change detection + markdown report
      generator.py         # deterministic flow skeleton generation from spec
    ai/                    # Module 4: AI Test Copilot
      copilot.py           # main entry point (triage/coverage/draft/ask)
      triage.py            # deterministic failure triage
      coverage.py          # coverage gap suggestions
      retriever.py         # local artifact retriever (grounding)
      redaction.py         # mandatory redaction gate before any LLM call
      providers.py         # Null/Mock/OpenAI-compatible LLM providers
    data/                  # Module 5: Test Data Factory
      factory.py           # TestDataFactory (seeded, schema-aware, domain builders)
      graph.py             # EntityGraph (cross-component ID consistency)
      masking.py           # PII mask/anonymize
      seeder.py            # API seed/teardown helpers
    reporting/             # Module 6: Quality Dashboard
      aggregator.py        # metrics from flow run artifacts
      dashboard.py         # HTML/Markdown dashboard rendering
      impact.py            # changed service/spec -> impacted flows
    ui/                    # Web UI (manage the whole app from frontend)
      server.py            # FastAPI REST API over modules + serves SPA
      static/              # Prebuilt frontend bundle (served by backend)
      frontend/            # Vite/React UI source (npm run build -> ../static)
    bruno/                 # Bruno collection import + run-all runner (MVP)
      parser.py            # .bru parser + collection/environment loader
      runner.py            # execute requests, assertions, redacted reports, optional Auth Broker mapping
  examples/
  tests/
  reports/                 # captured run artifacts (redacted)
```

## Web UI (manage the app from frontend)

> **End-user guide:** open `docs/user-journey.html` in a browser for an interactive step-by-step walkthrough (setup → auth → flows → contracts → data → AI → dashboard).

The UI wraps Modules 1-6 behind a local FastAPI backend and a React frontend, so a user can manage the platform without the CLI.

```bash
pip install -e ".[ui]"
python -m ath ui --host 0.0.0.0 --port 8000
# open http://localhost:8000
```

From the UI you can:
- **Dashboard** — see pass/fail/flake/MTTR/contract-violation metrics and recent runs.
- **Auth Profiles** — view/edit `config/auth.yaml`, inspect adapters, check secret/env presence per profile (no values revealed), test token acquisition (secrets redacted).
- **Flows** — create/edit/validate YAML flows and run them against an environment (live run result shown).
- **Bruno** — import a Bruno collection folder, pick an environment, and run all (or selected) endpoints in one go with results (MVP). Supports optional Auth Broker profile mapping per run/request (for complex token-exchange cases) while keeping Bruno auth as default. Demo collection included: `examples/bruno-hub-api/`.
- **Contracts** — browse specs, validate specs, diff two versions (breaking vs non-breaking), generate starter flow skeletons.
- **Test Data** — generate seeded/schema-aware records, build cross-component entity graphs, mask/anonymize PII.
- **AI Copilot** — failure triage, coverage-gap analysis, diff-driven test drafts, grounded Q&A over local artifacts (deterministic by default; optional LLM via Settings).
- **Reports** — browse run reports and step-level details/correlation IDs.
- **Impact** — see which flows are affected by a service/spec change.
- **Settings** — edit `config/settings.yaml` (environments & service base URLs) and configure optional LLM (enable/provider/base URL/model/API-key env var, test connection).

Notes:
- The backend reads/writes workspace files under the project root (`ATH_PROJECT_ROOT` env or cwd). It binds `0.0.0.0` by default (suitable for local/container/preview use).
- Secrets are resolved server-side and never returned in clear text; audit/token test output is redacted.
- The frontend source is in `src/ath/ui/frontend/`. The prebuilt SPA is bundled at `src/ath/ui/static/` (served by the backend). To rebuild after UI changes: `cd src/ath/ui/frontend && npm install && npm run build` (outputs to `../static`).

## Design principles

- **Deterministic core, AI at the edges.** Auth, execution, validation, and diff are deterministic. AI drafts, summarizes, and suggests.
- **Everything as code.** Flows, auth configs (no secrets), contracts, prompts, datasets in Git.
- **Pluggable.** New auth type = new adapter; new service = new config/spec entry.
- **Secure by default.** Vault-backed secrets, PII redaction before any LLM call, least-privilege test identities.
- **No secrets in config.** `auth.yaml` contains references (`${ENV_VAR}` / `vault://...`), never values.

## Module 1: Auth Broker (built)

Unified auth for multi-component tests. One interface returns ready-to-use headers/cookies/query for any auth type.

```python
from ath.auth.broker import AuthBroker
broker = AuthBroker.from_config("config/auth.yaml")
auth = broker.get_auth("orders_admin", env="staging")
# auth.headers -> {"Authorization": "Bearer <token>"}
```

**Adapters:** `oauth2_client_credentials`, `oauth2_password`, `api_key`, `bearer_static`, `jwt_signed`, `session_login`, `custom_token_exchange` (config-driven multi-hop token exchange).

**Add a new auth type:** create `src/ath/auth/adapters/my_auth.py` (subclass `AuthAdapter`, set `type_name`), register it in `adapters/__init__.py`, add a profile in `config/auth.yaml`.

## Module 2: Flow Orchestrator (built)

Define cross-service business flows as YAML. The runner handles auth injection, variable extraction, assertions, retries, polling, cleanup, and redacted reporting.

```yaml
steps:
  - name: create_order
    request:
      service: orders
      method: POST
      path: /api/orders
      auth_profile: orders_api
      json: { customerId: "{{customer_id}}", items: [{sku: "SKU-1", qty: 1}] }
    extract:
      order_id: "$.id"
    assert:
      status: 201
      body:
        - path: "$.status"
          equals: "PENDING"

  - name: wait_for_confirmation
    request:
      service: orders
      method: GET
      path: /api/orders/{{order_id}}
      auth_profile: orders_api
    poll:
      interval_seconds: 2
      timeout_seconds: 30
      until:
        status: 200
        body:
          - path: "$.status"
            equals: "CONFIRMED"
```

```bash
python -m ath flow validate flows/create_order_e2e.yaml --settings config/settings.yaml --env local
python -m ath flow run flows/create_order_e2e.yaml --auth-config config/auth.yaml --settings config/settings.yaml --env local
```

## Module 3: Contract & Schema Intelligence (built)

Catches integration breaks early (schema drift, breaking API changes) before they show up as flaky end-to-end failures.

### Contract registry
Store versioned OpenAPI specs per service under `contracts/<service>/openapi.yaml`.

```bash
python -m ath contract list --root contracts
```

### Response validation (OpenAPI/JSON Schema)
```bash
python -m ath contract validate --spec contracts/orders/openapi.yaml \
  --method POST --path /api/orders --status 201 --body-file response.json
```

Example failure (caught deterministically):
```json
{"ok": false, "issues": [
  {"path": "$", "message": "'customerId' is a required property"},
  {"path": "$.items[0].qty", "message": "'TWO' is not of type 'integer'"},
  {"path": "$.status", "message": "'UNKNOWN' is not one of ['PENDING', 'CONFIRMED', 'CANCELLED']"}
]}
```

### Breaking-change diff (spec v1 vs v2)
```bash
python -m ath contract diff \
  --old contracts/orders/openapi.yaml \
  --new contracts/orders/openapi_v2_breaking.yaml \
  --format markdown --out reports/contracts/orders_diff.md
```

Classifies changes as **breaking / non-breaking / info** (removed endpoints, removed/required-changed fields, enum narrowing, type changes, new required request fields, etc.). Exit code is non-zero when breaking changes are found (CI-friendly).

### Flow skeleton generation from spec
```bash
python -m ath contract generate --spec contracts/orders/openapi.yaml \
  --service orders --auth-profile orders_api --out flows/orders_smoke.yaml
```
Generates a deterministic baseline flow (review & enrich before use). This is the safe starting point for AI-assisted test drafting (Module 4).

### Flow integration (contract checks during runs)
```bash
python -m ath flow run flows/create_order_e2e.yaml \
  --auth-config config/auth.yaml --settings config/settings.yaml --env local \
  --contracts contracts --auto-validate-contracts
```
When enabled, each step's response is validated against the matching service OpenAPI operation (by method+path template). Contract failures are reported as assertion failures in the flow report.

## Module 4: AI Test Copilot (built)

Grounded, review-gated assistance on top of Modules 1–3. Deterministic analysis is the default; LLM enrichment is optional and **redaction-gated**.

```bash
# Triage a failed flow report (deterministic)
python -m ath ai triage --report reports/flows/<failed>.json --format markdown

# Coverage gaps (spec + existing flows)
python -m ath ai coverage --spec contracts/orders/openapi.yaml --service orders --flow flows/create_order_e2e.yaml

# Draft test ideas from a breaking contract diff (review-gated)
python -m ath ai draft-from-diff --old contracts/orders/openapi.yaml --new contracts/orders/openapi_v2_breaking.yaml

# Draft a flow skeleton from spec (review-gated)
python -m ath ai draft-flow --spec contracts/orders/openapi.yaml --service orders --auth-profile orders_api --out flows/orders_draft.yaml

# Ask a question grounded in local artifacts (no LLM required)
python -m ath ai ask "what broke in the orders flow?" --roots contracts flows reports
```

**Guardrails:** secrets/PII are scrubbed before any LLM call; outputs include citations/evidence; drafts are marked `review_required` and never auto-applied; LLM provider is pluggable (`ATH_LLM_BASE_URL` / `ATH_LLM_MODEL` / `ATH_LLM_API_KEY` for OpenAI-compatible endpoints).

## Module 5: Test Data Factory (built)

Deterministic, cross-component test data for API flows.

```bash
# Sample cross-component dataset (customer -> order -> invoice -> payment)
python -m ath data generate --seed 42

# Generate a request payload from an OpenAPI operation
python -m ath data generate --spec contracts/orders/openapi.yaml --operation-id createOrder --seed 42

# Mask/anonymize PII in a JSON file
python -m ath data mask --file real_data.json --mode anonymize --out safe_data.json
```

```python
from ath.data.factory import TestDataFactory
factory = TestDataFactory(seed=42)
customer = factory.build_customer()
order = factory.build_order()      # auto-links customerId
invoice = factory.build_invoice()   # auto-links order+customer+amount
payload = factory.from_openapi_request(spec, operation_id="createOrder", overrides={"customerId": customer["id"]})
safe = factory.mask(real_record, mode="anonymize")
```

## Module 6: Quality Dashboard (built)

Aggregates local flow run artifacts into operational quality signals.

```bash
# Generate dashboard (HTML + JSON + Markdown)
python -m ath report dashboard   --reports reports/flows --flows flows --contracts contracts   --out reports/dashboard.html --json-out reports/dashboard.json --md-out reports/dashboard.md   --changed-service orders

# PR impact: which flows to run when a service/spec changes
python -m ath report impact --service orders
python -m ath report impact --contract contracts/orders/openapi.yaml
```

**Metrics:** pass/fail/pass rate, per-flow health, flake detection (pass+fail alternation), MTTR proxy (failure -> next pass), contract-violation counts by service, recent failures with correlation IDs, and service->flow impact map.

## Bruno Collection Runner (MVP)

Run an existing Bruno collection from the UI or CLI and see per-endpoint results in one go.

- **Import:** point to a Bruno collection folder (`bruno.json`/`.bru` or `opencollection.yml`/`.yml` OpenCollection), a single `.bru`/`.yml` request, or a `.zip` export. Environments load from `environments/*.bru` or `environments/*.yml`.
- **Inheritance:** collection/folder/request inheritance is applied for headers/params/vars/auth (basic merge).
- **Run / preview:** select environment, **view/edit environment variables in tables** (Environments tab; fill missing secrets per env before run; overrides are used for the run only, not written to files), override variables, then use the Requests tab to filter/search, inspect per-request config (**Details**: headers/params/body/auth/scripts/assertions/vars), run a folder/subtree (`--folder`), pick requests, run all/selected or run a single request (sequential) with stop-on-fail option.
- **Bruno JavaScript (opt-in sandbox):** tick **Run scripts in JS sandbox** (or `--execute-js`) to run pre-request, post-response and `tests` JavaScript with `bru`/`req`/`res`/`test`/`expect`. Scripts run in a separate Node process with no network (network namespace), no filesystem or child processes (Node permission model), no `eval` (`--disallow-code-generation-from-strings`), an empty environment, and per-script timeouts. The sandbox runs in one of two engine-agnostic backends, chosen automatically (`ATH_JS_BACKEND=auto`):

  1. **Container (preferred):** Docker or Podman (auto-detected; `ATH_JS_ENGINE=podman|docker` to force one). The image `ath-js-sandbox:1` is built from `src/ath/bruno/js/Dockerfile` on first use, and rebuilt when the runner changes. Each run uses `--network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 256m`, a `--tmpfs /tmp` scratch area, and a non-root user (`ATH_JS_CONTAINER_USER`, default `1000:1000`). The container is killed on the wall-clock timeout.
  2. **Process (fallback):** a Node process inside `unshare` network and user namespaces (Linux only).

The sandbox self-tests these layers once per process and **refuses to run** scripts if isolation cannot be verified (checks include `interfaces=loopback-only`). Preview never runs scripts. Only enable for collections you trust. Full setup and troubleshooting: [docs/js-sandbox.md](docs/js-sandbox.md). Container runs are slower (about one container start per script phase), so expect a few seconds per request.

**Setup:**
- Docker: install Docker Desktop or Docker Engine and make sure `docker version` works. Nothing else is needed; the image is built automatically.
- Podman: install Podman and make sure `podman version` works. Rootless Podman needs user namespaces and `newuidmap`/`newgidmap` (`uidmap` package on Debian/Ubuntu).
- Windows: install Docker Desktop or Podman Desktop with the WSL2 backend; run `ath` from a shell that can reach the engine. Native Windows has no `unshare`, so the container backend is the only option there. JS execution on Windows is **untested**; see the notes above.

Environment variables: `ATH_JS_BACKEND` (`auto`|`container`|`process`), `ATH_JS_ENGINE` (`auto`|`podman`|`docker`), `ATH_JS_IMAGE`, `ATH_JS_CONTAINER_USER`, and `ATH_JS_CONTAINER_EXTRA_ARGS` (only `--tmpfs <path>[:opts]` entries are accepted). Preview never runs scripts. Only enable for collections you trust.
- **Edit & save as copy:** toggle **Edit** in request Details to modify draft fields (URL/headers/params/body/auth/vars/scripts/assertions), then **Save copy** / **Save & Load copy** to write a copy under `collections/` (original not modified). **Save is fidelity-preserving:** the original folder/zip is copied, including `folder.yml`/`folder.bru` defaults, `bruno.json`, docs and unchanged requests/environments (byte-identical). Only edited requests are rewritten, in their original format (`.bru` stays `.bru`, `.yml` stays `.yml`), and only the changed fields are written, so folder defaults are not copied into the request. Edited environments are rewritten; masked secrets (`***`) keep their original value. Requests removed in the editor are deleted from the copy. The collection is renamed in `bruno.json`/`opencollection.yml`. Saved env values include any non-empty env overrides you entered (so treat saved copies with secrets carefully). **Preview (dry run)** resolves vars/auth/mapping/script-lite/body (including multipart/GraphQL) but does **not** send HTTP — useful for debugging real collections. After a run, you can select failed requests only or rerun failed directly.
- **Body/types:** JSON, text, form-urlencoded, multipart form-data (including basic `@file(...)` file refs), and GraphQL (`body:graphql` + `body:graphql:vars` sent as `{query, variables}` JSON envelope).
- **Chaining & script-lite (no JS runtime):** declarative `vars:post-response` extraction is supported (e.g. capture `res.body.id`). In addition, a **safe best-effort script-lite** parser recognizes common Bruno script patterns (no JS execution) — e.g. `bru.setVar` / `bru.setEnvVar`, `bru.getVar` / `bru.getEnvVar`, simple `const x = res.body...` assignments, pre-request `req.setHeader(...)`, and simple `expect(res...)` test assertions. Unsupported script lines are reported (not executed).
- **Auth:** uses Bruno auth by default (`inherit`/`bearer`/`basic`/`apikey`). Optional mapping to an existing **Auth Broker profile** (run-level default and/or per-request override) for complex token-exchange cases.
- **Mapping presets:** save/load named Bruno→Auth Broker mapping presets (default profile + per-request map + env + auth env) in UI or via `config/bruno_mappings.json` (no secrets stored). CLI can run with `--mapping-preset <name>`.
- **Results & export:** pass/fail/error, HTTP status, duration, assertion results (including script-lite), extracted vars, and redacted request/response preview (headers/body/status/time/size). Saved JSON report under `reports/bruno/`. Export run reports as **JUnit XML / HTML / Markdown** (UI export buttons or CLI `--junit-out/--html-out/--md-out`). Download the current run/preview as JSON from the UI; preview runs are not saved to history by default (CLI: use `--out` to save a preview).
- **History & CLI:** recent run reports are browsable in the UI; CLI supports `ath bruno load <path>`, `ath bruno run <path> --env <name>` (exit code 0 on pass, 1 on failure), `--dry-run` (preview only, no HTTP), and `ath bruno presets list`.
- **MVP limits:** full JavaScript execution is **not** supported (no JS runtime). Script-lite covers common patterns only; complex scripts/tests, full OAuth2/AWS/Digest flows, and advanced multipart/binary/GraphQL flows may still need manual adaptation or Auth Broker mapping. Common dynamic vars (`{{$timestamp}}`, `{{$isoTimestamp}}`, `{{$guid}}`, `{{$randomInt}}`, `{{$processEnv NAME}}`, etc.) are supported.
- **Demo:** `examples/bruno-hub-api/` (safe read-only collection targeting the hub's own API).

```bash
# Inspect a collection
python -m ath bruno load examples/bruno-hub-api

# Run (summary output, saves report to reports/bruno/)
python -m ath bruno run examples/bruno-hub-api --env local --format summary

# Run a folder only
python -m ath bruno run examples/bruno-hub-api --env local --folder orders --format summary

# Preview (dry run) — resolve requests without sending HTTP
python -m ath bruno run examples/bruno-hub-api --env local --dry-run --format summary

# Run with Auth Broker mapping (complex auth cases)
python -m ath bruno run examples/bruno-hub-api --env local \
  --auth-profile billing_api --request-auth-profile 01-health.bru=billing_api

# Reuse a saved mapping preset
python -m ath bruno presets list
python -m ath bruno run examples/bruno-hub-api --mapping-preset demo-billing --format summary

# Export for CI/reporting
python -m ath bruno run examples/bruno-hub-api --env local \
  --junit-out reports/bruno/run.junit.xml --html-out reports/bruno/run.html --md-out reports/bruno/run.md
```

## Security notes
- Secrets are resolved at runtime from environment variables or a secret backend. Config files hold references only.
- The redactor masks Authorization headers, cookies, tokens, passwords, API keys, and configurable PII fields in captured artifacts.
- Captured reports are safe to share for debugging (redacted by default).
- Never pass raw captured payloads containing secrets/PII to an external LLM.
