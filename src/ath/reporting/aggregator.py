from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _parse_ts(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        # handle Z suffix
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        return datetime.fromisoformat(ts)
    except Exception:
        return None


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except Exception:
        return default


class ReportAggregator:
    """Aggregates flow run reports into dashboard metrics."""

    def __init__(self, reports_dir: str = "reports/flows", contracts_dir: str = "contracts", flows_dir: str = "flows"):
        self.reports_dir = Path(reports_dir)
        self.contracts_dir = Path(contracts_dir)
        self.flows_dir = Path(flows_dir)

    def load_flow_runs(self) -> List[Dict[str, Any]]:
        runs: List[Dict[str, Any]] = []
        if not self.reports_dir.exists():
            return runs
        for p in sorted(self.reports_dir.rglob("*.json")):
            # skip non-flow-report jsons if any
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            if "flow_name" not in data or "steps" not in data:
                continue
            data.setdefault("_source_path", str(p))
            runs.append(data)
        # sort by started_at
        runs.sort(key=lambda r: r.get("started_at") or "")
        return runs

    def load_contracts(self) -> List[Dict[str, Any]]:
        contracts = []
        if not self.contracts_dir.exists():
            return contracts
        for p in sorted(self.contracts_dir.rglob("*.yaml")):
            contracts.append({"path": str(p), "name": p.name, "service": p.parent.name})
        for p in sorted(self.contracts_dir.rglob("*.yml")):
            contracts.append({"path": str(p), "name": p.name, "service": p.parent.name})
        for p in sorted(self.contracts_dir.rglob("*.json")):
            contracts.append({"path": str(p), "name": p.name, "service": p.parent.name})
        # de-dup
        seen = set()
        out = []
        for c in contracts:
            if c["path"] in seen:
                continue
            seen.add(c["path"])
            out.append(c)
        return out

    def build_summary(self) -> Dict[str, Any]:
        runs = self.load_flow_runs()
        contracts = self.load_contracts()

        total = len(runs)
        passed = sum(1 for r in runs if r.get("status") == "passed")
        failed = sum(1 for r in runs if r.get("status") == "failed")
        errored = sum(1 for r in runs if r.get("status") not in ("passed", "failed"))

        per_flow: Dict[str, Dict[str, Any]] = {}
        contract_violations_total = 0
        contract_violations_by_service: Dict[str, int] = {}
        failure_events: List[Dict[str, Any]] = []

        for run in runs:
            name = run.get("flow_name") or "unknown"
            status = run.get("status") or "unknown"
            started = _parse_ts(run.get("started_at"))
            duration = _safe_float(run.get("duration_ms"))
            pf = per_flow.setdefault(name, {
                "flow_name": name,
                "runs": 0,
                "passed": 0,
                "failed": 0,
                "last_status": None,
                "last_started_at": None,
                "last_duration_ms": None,
                "avg_duration_ms": 0.0,
                "_durations": [],
                "_statuses": [],
                "_events": [],
                "contract_violations": 0,
            })
            pf["runs"] += 1
            pf["last_status"] = status
            pf["last_started_at"] = run.get("started_at")
            pf["last_duration_ms"] = duration
            pf["_durations"].append(duration)
            pf["_statuses"].append(status)
            pf["_events"].append({"status": status, "started_at": run.get("started_at"), "report": run.get("_source_path")})
            if status == "passed":
                pf["passed"] += 1
            else:
                pf["failed"] += 1
                failure_events.append({
                    "flow_name": name,
                    "status": status,
                    "started_at": run.get("started_at"),
                    "correlation_id": run.get("correlation_id"),
                    "report": run.get("_source_path"),
                    "failed_step": _first_failed_step(run),
                })

            # contract violations
            for step in run.get("steps") or []:
                for a in step.get("assertions") or []:
                    aname = a.get("name") or ""
                    if ".contract" in aname and not a.get("passed"):
                        contract_violations_total += 1
                        pf["contract_violations"] += 1
                        svc = _service_from_contract_assertion(a.get("message") or "")
                        if svc:
                            contract_violations_by_service[svc] = contract_violations_by_service.get(svc, 0) + 1

        # finalize per-flow metrics
        flow_summaries = []
        flake_count = 0
        for name, pf in per_flow.items():
            durations = pf.pop("_durations")
            statuses = pf.pop("_statuses")
            events = pf.pop("_events")
            pf["avg_duration_ms"] = round(sum(durations) / len(durations), 2) if durations else 0.0
            pf["pass_rate"] = round((pf["passed"] / pf["runs"]) * 100, 1) if pf["runs"] else 0.0
            pf["is_flaky"] = _is_flaky(statuses)
            pf["mttr_seconds"] = _mttr_seconds(events)
            if pf["is_flaky"]:
                flake_count += 1
            flow_summaries.append(pf)

        flow_summaries.sort(key=lambda x: (-x["failed"], -x["runs"], x["flow_name"]))

        # overall flake rate
        flake_rate = round((flake_count / len(flow_summaries)) * 100, 1) if flow_summaries else 0.0

        # MTTR overall (avg across flows that have it)
        mttrs = [f["mttr_seconds"] for f in flow_summaries if f.get("mttr_seconds") is not None]
        avg_mttr = round(sum(mttrs) / len(mttrs), 2) if mttrs else None

        # recent failures (last 10)
        failure_events.sort(key=lambda x: x.get("started_at") or "", reverse=True)

        summary = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "reports_dir": str(self.reports_dir),
            "totals": {
                "runs": total,
                "passed": passed,
                "failed": failed,
                "errored": errored,
                "pass_rate": round((passed / total) * 100, 1) if total else 0.0,
                "unique_flows": len(flow_summaries),
                "flaky_flows": flake_count,
                "flake_rate": flake_rate,
                "avg_mttr_seconds": avg_mttr,
                "contract_violations": contract_violations_total,
            },
            "contracts": {
                "count": len(contracts),
                "items": contracts,
                "violations_by_service": contract_violations_by_service,
            },
            "flows": flow_summaries,
            "recent_failures": failure_events[:10],
        }
        return summary


def _first_failed_step(run: Dict[str, Any]) -> Optional[str]:
    for step in run.get("steps") or []:
        if step.get("status") in ("failed", "error"):
            return step.get("name")
    return None


def _service_from_contract_assertion(message: str) -> Optional[str]:
    # message format: "[service METHOD /path] ..."
    if message.startswith("[") and "]" in message:
        inner = message[1:message.find("]")]
        parts = inner.split()
        if parts:
            return parts[0]
    return None


def _is_flaky(statuses: List[str]) -> bool:
    # Simple heuristic: has both pass and fail AND has an alternation
    has_pass = any(s == "passed" for s in statuses)
    has_fail = any(s != "passed" for s in statuses)
    if not (has_pass and has_fail):
        return False
    # alternation
    for i in range(1, len(statuses)):
        if (statuses[i] == "passed") != (statuses[i - 1] == "passed"):
            return True
    return True


def _mttr_seconds(events: List[Dict[str, Any]]) -> Optional[float]:
    """Proxy MTTR: average time from a failed run to the next passing run for the same flow."""
    # events are in chronological order
    deltas = []
    last_fail_time: Optional[datetime] = None
    for e in events:
        ts = _parse_ts(e.get("started_at"))
        if ts is None:
            continue
        status = e.get("status")
        if status != "passed":
            if last_fail_time is None:
                last_fail_time = ts
        else:
            if last_fail_time is not None:
                delta = (ts - last_fail_time).total_seconds()
                if delta >= 0:
                    deltas.append(delta)
                last_fail_time = None
    if not deltas:
        return None
    return round(sum(deltas) / len(deltas), 2)
