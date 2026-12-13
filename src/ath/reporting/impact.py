from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import yaml


class ImpactAnalyzer:
    """Analyze which flows/tests are impacted by a change.

    Used for PR impact view: "service X changed -> run these flows".
    """

    def __init__(self, flows_dir: str = "flows", contracts_dir: str = "contracts"):
        self.flows_dir = Path(flows_dir)
        self.contracts_dir = Path(contracts_dir)

    def load_flows(self) -> List[Dict[str, Any]]:
        flows: List[Dict[str, Any]] = []
        if not self.flows_dir.exists():
            return flows
        for p in sorted(self.flows_dir.rglob("*.yaml")):
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            if isinstance(data, dict) and data.get("steps"):
                data.setdefault("name", p.stem)
                data["_source_path"] = str(p)
                flows.append(data)
        for p in sorted(self.flows_dir.rglob("*.yml")):
            try:
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            if isinstance(data, dict) and data.get("steps"):
                data.setdefault("name", p.stem)
                data["_source_path"] = str(p)
                flows.append(data)
        # de-dup by path
        seen = set()
        out = []
        for f in flows:
            sp = f.get("_source_path")
            if sp in seen:
                continue
            seen.add(sp)
            out.append(f)
        return out

    def impacted_by_service(self, service: str) -> Dict[str, Any]:
        flows = self.load_flows()
        impacted = []
        for flow in flows:
            refs = self._flow_service_refs(flow)
            if service in refs["services"]:
                impacted.append({
                    "flow": flow.get("name"),
                    "path": flow.get("_source_path"),
                    "reason": f"references service '{service}'",
                    "matched_services": sorted(refs["services"] & {service}),
                    "all_services": sorted(refs["services"]),
                })
        return {
            "changed_service": service,
            "impacted_count": len(impacted),
            "impacted_flows": impacted,
            "recommendation": (
                f"Run {len(impacted)} impacted flow(s) for service '{service}'." if impacted
                else f"No flows found referencing service '{service}'. Consider adding coverage."
            ),
        }

    def impacted_by_contract(self, contract_path: str) -> Dict[str, Any]:
        # Infer service name from path like contracts/orders/openapi.yaml
        p = Path(contract_path)
        service = self._infer_service_from_contract_path(p)
        result = self.impacted_by_service(service) if service else {"changed_service": None, "impacted_count": 0, "impacted_flows": [], "recommendation": "Could not infer service from contract path."}
        result["contract_path"] = str(contract_path)
        result["inferred_service"] = service
        return result

    def impacted_by_services(self, services: List[str]) -> Dict[str, Any]:
        flows = self.load_flows()
        impacted = []
        service_set = set(services)
        for flow in flows:
            refs = self._flow_service_refs(flow)
            matched = sorted(refs["services"] & service_set)
            if matched:
                impacted.append({
                    "flow": flow.get("name"),
                    "path": flow.get("_source_path"),
                    "reason": f"references changed service(s): {', '.join(matched)}",
                    "matched_services": matched,
                    "all_services": sorted(refs["services"]),
                })
        return {
            "changed_services": services,
            "impacted_count": len(impacted),
            "impacted_flows": impacted,
        }

    def build_service_flow_map(self) -> Dict[str, Any]:
        flows = self.load_flows()
        service_to_flows: Dict[str, List[str]] = {}
        flow_to_services: Dict[str, List[str]] = {}
        for flow in flows:
            name = flow.get("name")
            refs = self._flow_service_refs(flow)
            svcs = sorted(refs["services"])
            flow_to_services[name] = svcs
            for s in svcs:
                service_to_flows.setdefault(s, []).append(name)
        return {
            "services": {k: sorted(v) for k, v in sorted(service_to_flows.items())},
            "flows": flow_to_services,
        }

    def _flow_service_refs(self, flow: Dict[str, Any]) -> Dict[str, Set[str]]:
        services: Set[str] = set()
        auth_profiles: Set[str] = set()
        for step in (flow.get("steps") or []) + (flow.get("cleanup") or []):
            req = step.get("request") or {}
            svc = req.get("service")
            if svc:
                services.add(str(svc))
            ap = req.get("auth_profile")
            if ap:
                auth_profiles.add(str(ap))
            contract = step.get("contract") or {}
            if isinstance(contract, dict) and contract.get("service"):
                services.add(str(contract["service"]))
        return {"services": services, "auth_profiles": auth_profiles}

    def _infer_service_from_contract_path(self, p: Path) -> Optional[str]:
        parts = list(p.parts)
        # contracts/<service>/openapi.yaml
        if "contracts" in parts:
            idx = parts.index("contracts")
            if idx + 1 < len(parts):
                candidate = parts[idx + 1]
                # if it's a file directly under contracts, use stem
                if Path(candidate).suffix:
                    return Path(candidate).stem
                return candidate
        # fallback: parent dir name
        if p.parent.name and p.parent.name not in (".", ""):
            return p.parent.name
        return None
