from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..http.client import CapturedHttpClient
from .graph import EntityGraph


@dataclass
class SeedAction:
    """One seed/teardown action."""

    name: str
    method: str
    url: str
    auth_profile: Optional[str] = None
    env: str = "default"
    json_body: Any = None
    headers: Optional[Dict[str, str]] = None
    extract_id_path: Optional[str] = "$.id"  # JSON path to extract entity ID
    entity_type: Optional[str] = None
    cleanup: Optional["SeedAction"] = None


@dataclass
class SeedResult:
    name: str
    ok: bool
    status_code: Optional[int] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    error: Optional[str] = None
    response_body: Any = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "status_code": self.status_code,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "error": self.error,
        }


class DataSeeder:
    """Seed and teardown test data via API calls.

    Integrates with CapturedHttpClient (and therefore AuthBroker).
    Records created entities in an EntityGraph for cross-component reference and cleanup.
    """

    def __init__(self, client: CapturedHttpClient, graph: Optional[EntityGraph] = None):
        self.client = client
        self.graph = graph or EntityGraph()
        self._history: List[Dict[str, Any]] = []

    def seed(self, action: SeedAction) -> SeedResult:
        try:
            resp = self.client.request(
                action.method,
                action.url,
                auth_profile=action.auth_profile,
                env=action.env,
                headers=action.headers,
                json_body=action.json_body,
            )
        except Exception as e:
            return SeedResult(name=action.name, ok=False, error=f"{e.__class__.__name__}: {e}")

        body: Any = None
        try:
            body = resp.json()
        except Exception:
            body = resp.text

        ok = resp.status_code < 400
        entity_id = None
        if ok and action.extract_id_path and isinstance(body, dict):
            entity_id = _extract_simple_path(body, action.extract_id_path)
        if ok and action.entity_type and entity_id:
            self.graph.store(action.entity_type, str(entity_id), body if isinstance(body, dict) else {"value": body}, source=action.name)

        result = SeedResult(
            name=action.name,
            ok=ok,
            status_code=resp.status_code,
            entity_type=action.entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            error=None if ok else f"HTTP {resp.status_code}",
            response_body=body,
        )
        self._history.append({"action": action, "result": result})
        return result

    def teardown(self) -> List[SeedResult]:
        """Run cleanup actions in reverse order for successfully seeded items."""
        results: List[SeedResult] = []
        for item in reversed(self._history):
            action: SeedAction = item["action"]
            seed_result: SeedResult = item["result"]
            if not seed_result.ok or not action.cleanup:
                continue
            cleanup = action.cleanup
            # Render {id} placeholder
            cleanup_url = cleanup.url
            if seed_result.entity_id:
                cleanup_url = cleanup_url.replace("{id}", str(seed_result.entity_id))
                cleanup_url = cleanup_url.replace("{{id}}", str(seed_result.entity_id))
            cleanup_action = SeedAction(
                name=cleanup.name,
                method=cleanup.method,
                url=cleanup_url,
                auth_profile=cleanup.auth_profile,
                env=cleanup.env,
                json_body=cleanup.json_body,
                headers=cleanup.headers,
                extract_id_path=None,
                entity_type=cleanup.entity_type,
            )
            try:
                resp = self.client.request(
                    cleanup_action.method,
                    cleanup_action.url,
                    auth_profile=cleanup_action.auth_profile,
                    env=cleanup_action.env,
                    headers=cleanup_action.headers,
                    json_body=cleanup_action.json_body,
                )
                ok = resp.status_code < 400
                results.append(SeedResult(
                    name=cleanup_action.name,
                    ok=ok,
                    status_code=resp.status_code,
                    entity_type=cleanup_action.entity_type,
                    entity_id=seed_result.entity_id,
                    error=None if ok else f"HTTP {resp.status_code}",
                ))
            except Exception as e:
                results.append(SeedResult(name=cleanup_action.name, ok=False, error=f"{e.__class__.__name__}: {e}"))
        return results

    def history(self) -> List[Dict[str, Any]]:
        return [
            {"name": h["action"].name, "result": h["result"].to_dict()}
            for h in self._history
        ]


def _extract_simple_path(data: Any, path: str) -> Any:
    if path.startswith("$."):
        path = path[2:]
    cur = data
    for part in path.split("."):
        if not part:
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur
