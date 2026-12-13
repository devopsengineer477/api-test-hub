import json
from pathlib import Path

import yaml

from ath.ai.triage import triage_flow_report
from ath.ai.coverage import suggest_coverage
from ath.ai.copilot import AICopilot
from ath.ai.redaction import AIRedactionGate
from ath.contracts.openapi import load_spec


def test_triage_contract_failure():
    report = {
        "flow_name": "f",
        "status": "failed",
        "correlation_id": "corr-1",
        "steps": [
            {
                "name": "create_invoice",
                "status": "failed",
                "phase": "main",
                "response_status": 201,
                "error": "contract failed",
                "assertions": [
                    {"name": "create_invoice.contract.amount", "passed": False, "message": "'99.98' is not of type 'number'"},
                ],
            }
        ],
    }
    res = triage_flow_report(report)
    assert res.failed_step == "create_invoice"
    assert any(f.category == "contract/schema drift" for f in res.findings)


def test_triage_auth_failure():
    report = {
        "flow_name": "f",
        "status": "failed",
        "correlation_id": "corr-2",
        "steps": [
            {
                "name": "get_orders",
                "status": "failed",
                "phase": "main",
                "response_status": 401,
                "error": "HTTP 401",
                "assertions": [{"name": "get_orders.status", "passed": False, "message": "Expected 200 got 401"}],
                "request": {"method": "GET", "url": "http://x/api/orders"},
            }
        ],
    }
    res = triage_flow_report(report)
    assert any(f.category == "auth" for f in res.findings)


def test_triage_poll_timeout():
    report = {
        "flow_name": "f",
        "status": "failed",
        "correlation_id": "corr-3",
        "steps": [
            {
                "name": "wait_confirmed",
                "status": "failed",
                "phase": "main",
                "response_status": 200,
                "poll_iterations": 10,
                "error": "Status PENDING != CONFIRMED [poll timeout after 30s, 10 iteration(s)]",
                "assertions": [{"name": "wait.body$.status.equals", "passed": False, "message": "Expected CONFIRMED got PENDING"}],
            }
        ],
    }
    res = triage_flow_report(report)
    cats = [f.category for f in res.findings]
    assert "async/eventual consistency or performance" in cats


def test_coverage_suggestions():
    spec = load_spec("contracts/orders/openapi.yaml")
    # No existing flows -> all uncovered
    report = suggest_coverage(spec, service_name="orders", existing_flows=[])
    assert report.total_operations == 3
    assert report.covered_operations == 0
    assert len(report.suggestions) > 0
    areas = [s.area for s in report.suggestions]
    assert "missing operation coverage" in areas

    # With an existing flow covering createOrder
    flows = [{"steps": [{"name": "createOrder", "request": {"service": "orders", "method": "POST", "path": "/api/orders"}}]}]
    report2 = suggest_coverage(spec, service_name="orders", existing_flows=flows)
    assert report2.covered_operations >= 1
    assert len(report2.uncovered_operations) < report.total_operations


def test_draft_from_diff():
    copilot = AICopilot()
    data = copilot.draft_tests_from_diff(
        "contracts/orders/openapi.yaml",
        "contracts/orders/openapi_v2_breaking.yaml",
    )
    assert data["review_required"] is True
    assert data["diff_summary"]["breaking"] > 0
    assert len(data["suggested_tests"]) > 0
    assert any(s["priority"] == "high" for s in data["suggested_tests"])


def test_redaction_gate_scrubs_secrets():
    gate = AIRedactionGate()
    text = "Authorization: Bearer abc123.def456 and password=hunter2 and api_key=XYZ"
    scrubbed = gate.scrub_text(text)
    assert "abc123" not in scrubbed
    assert "hunter2" not in scrubbed
    assert "XYZ" not in scrubbed
    assert "REDACTED" in scrubbed

    payload = {"access_token": "secret", "name": "ok", "nested": {"client_secret": "x"}}
    scrubbed_json = gate.scrub_json(payload)
    assert scrubbed_json["access_token"] == "***REDACTED***"
    assert scrubbed_json["name"] == "ok"
    assert scrubbed_json["nested"]["client_secret"] == "***REDACTED***"


def test_ask_returns_grounded_citations(tmp_path: Path):
    # Create a small artifact
    d = tmp_path / "contracts"
    d.mkdir()
    (d / "note.md").write_text("Orders API uses POST /api/orders and returns 201.", encoding="utf-8")
    copilot = AICopilot(roots=[str(d)])
    ans = copilot.ask("orders api create order", top_k=3, use_llm=False)
    assert ans.mode == "deterministic"
    assert len(ans.citations) >= 1
    assert "orders" in ans.answer.lower()
