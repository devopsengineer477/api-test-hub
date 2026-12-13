# Bruno Demo Collection — ATH Hub API

Small Bruno collection for verifying the **Bruno (MVP)** feature in API Test Intelligence Hub.

It targets the hub's own local API (`http://127.0.0.1:8000`) and includes a few safe read-only requests with simple `assert` checks.

## Requests
- Health Check (`GET /api/health`)
- List Auth Profiles (`GET /api/auth/profiles`)
- List Flows (`GET /api/flows`)
- List Contracts (`GET /api/contracts`)
- Dashboard Summary (`GET /api/reports/dashboard`)
- AI Ask (Grounded) (`POST /api/ai/ask`, deterministic `llm=none`)

## How to run (in ATH UI)
1. Start the hub UI:
   ```bash
   python -m ath ui --host 0.0.0.0 --port 8000
   ```
2. Open the UI and go to **Bruno**.
3. Collection folder path:
   - from repo root: `examples/bruno-hub-api`
   - or absolute path to this folder
4. Click **Load collection**, pick environment **local**, then **Run selected**.

## Notes
- This collection is safe/read-only (it does not modify config).
- Bruno scripts/tests (JS) are not executed in MVP; simple `assert` blocks are evaluated.
- If you run the hub on a different port/host, update `environments/local.bru` (`baseUrl`).
