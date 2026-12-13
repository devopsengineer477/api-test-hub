import json
from pathlib import Path

import yaml

from ath.reporting.aggregator import ReportAggregator
from ath.reporting.impact import ImpactAnalyzer
from ath.reporting.dashboard import render_dashboard_html, render_dashboard_markdown


def _write_run(dir: Path, name: str, flow: str, status: str, started: str, duration: float = 100.0, failed_step=None, contract_failures=0):
    run = {
        "flow_name": flow,
        "status": status,
        "started_at": started,
        "finished_at": started,
        "duration_ms": duration,
        "correlation_id": f"corr-{name}",
        "steps": [
            {"name": "s1", "status": "passed", "phase": "main", "assertions": []},
        ],
    }
    if status != "passed":
        run["steps"].append({"name": failed_step or "s2", "status": "failed", "phase": "main", "response_status": 500, "error": "boom", "assertions": []})
    for i in range(contract_failures):
        run["steps"][0]["assertions"].append({"name": "s1.contract.x", "passed": False, "message": "[billing POST /x] bad"})
    (dir / f"{name}.json").write_text(json.dumps(run), encoding="utf-8")


def test_aggregator_summary(tmp_path: Path):
    reports = tmp_path / "reports"
    reports.mkdir()
    # flow A: fail then pass -> MTTR should exist, flaky
    _write_run(reports, "r1", "flow_a", "failed", "2026-01-01T00:00:00+00:00", failed_step="step_x")
    _write_run(reports, "r2", "flow_a", "passed", "2026-01-01T00:01:00+00:00")
    # flow B: always passes
    _write_run(reports, "r3", "flow_b", "passed", "2026-01-01T00:02:00+00:00", contract_failures=1)

    agg = ReportAggregator(reports_dir=str(reports), contracts_dir=str(tmp_path / "contracts"), flows_dir=str(tmp_path / "flows"))
    summary = agg.build_summary()
    t = summary["totals"]
    assert t["runs"] == 3
    assert t["passed"] == 2
    assert t["failed"] == 1
    assert t["unique_flows"] == 2
    assert t["flaky_flows"] == 1
    assert t["contract_violations"] == 1

    flows = {f["flow_name"]: f for f in summary["flows"]}
    assert flows["flow_a"]["is_flaky"] is True
    assert flows["flow_a"]["mttr_seconds"] == 60.0
    assert flows["flow_b"]["is_flaky"] is False
    assert flows["flow_b"]["contract_violations"] == 1
    assert summary["contracts"]["violations_by_service"]["billing"] == 1


def test_impact_analyzer(tmp_path: Path):
    flows = tmp_path / "flows"
    flows.mkdir()
    flow = {
        "name": "order_flow",
        "steps": [
            {"name": "s1", "request": {"service": "orders", "method": "GET", "path": "/x", "auth_profile": "p"}},
            {"name": "s2", "request": {"service": "billing", "method": "GET", "path": "/y", "auth_profile": "p"}},
        ],
    }
    (flows / "order_flow.yaml").write_text(yaml.safe_dump(flow), encoding="utf-8")

    analyzer = ImpactAnalyzer(flows_dir=str(flows), contracts_dir=str(tmp_path / "contracts"))
    res = analyzer.impacted_by_service("orders")
    assert res["impacted_count"] == 1
    assert res["impacted_flows"][0]["flow"] == "order_flow"

    res2 = analyzer.impacted_by_service("inventory")
    assert res2["impacted_count"] == 0

    smap = analyzer.build_service_flow_map()
    assert "orders" in smap["services"]
    assert "billing" in smap["services"]


def test_dashboard_renders(tmp_path: Path):
    summary = {
        "generated_at": "2026-01-01T00:00:00Z",
        "reports_dir": "reports/flows",
        "totals": {"runs": 1, "passed": 1, "failed": 0, "errored": 0, "pass_rate": 100.0, "unique_flows": 1, "flaky_flows": 0, "flake_rate": 0.0, "avg_mttr_seconds": None, "contract_violations": 0},
        "contracts": {"count": 1, "items": [], "violations_by_service": {}},
        "flows": [{"flow_name": "f1", "runs": 1, "passed": 1, "failed": 0, "pass_rate": 100.0, "is_flaky": False, "avg_duration_ms": 10.0, "contract_violations": 0, "last_status": "passed"}],
        "recent_failures": [],
    }
    html_text = render_dashboard_html(summary, impact={"services": {"orders": ["f1"]}})
    md = render_dashboard_markdown(summary, impact={"services": {"orders": ["f1"]}})
    assert "API Test Quality Dashboard" in html_text
    assert "f1" in html_text
    assert "orders" in html_text
    assert "# API Test Quality Dashboard" in md
    assert "f1" in md
