from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


@dataclass
class EntityRecord:
    entity_type: str
    entity_id: str
    data: Dict[str, Any]
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    source: Optional[str] = None  # e.g. service name / step name

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "data": self.data,
            "created_at": self.created_at,
            "source": self.source,
        }


class EntityGraph:
    """In-memory store of test entities for cross-component reference consistency.

    Use this to keep IDs consistent across services (customer -> order -> invoice).
    Also provides a cleanup inventory.
    """

    def __init__(self) -> None:
        self._records: List[EntityRecord] = []
        self._by_type: Dict[str, List[EntityRecord]] = {}

    def store(self, entity_type: str, entity_id: str, data: Dict[str, Any], source: Optional[str] = None) -> EntityRecord:
        rec = EntityRecord(entity_type=entity_type, entity_id=str(entity_id), data=dict(data), source=source)
        self._records.append(rec)
        self._by_type.setdefault(entity_type, []).append(rec)
        return rec

    def get(self, entity_type: str, entity_id: str) -> Optional[EntityRecord]:
        for rec in reversed(self._by_type.get(entity_type, [])):
            if rec.entity_id == str(entity_id):
                return rec
        return None

    def latest(self, entity_type: str) -> Optional[EntityRecord]:
        items = self._by_type.get(entity_type, [])
        return items[-1] if items else None

    def all(self, entity_type: Optional[str] = None) -> List[EntityRecord]:
        if entity_type is None:
            return list(self._records)
        return list(self._by_type.get(entity_type, []))

    def ref(self, entity_type: str, field: str = "id", entity_id: Optional[str] = None) -> Any:
        """Get a field from a stored entity (latest by default)."""
        rec = self.get(entity_type, entity_id) if entity_id else self.latest(entity_type)
        if rec is None:
            raise KeyError(f"No entity of type '{entity_type}' found in graph")
        if field == "id":
            return rec.entity_id
        if field in rec.data:
            return rec.data[field]
        raise KeyError(f"Entity '{entity_type}:{rec.entity_id}' has no field '{field}'")

    def ids(self, entity_type: str) -> List[str]:
        return [r.entity_id for r in self._by_type.get(entity_type, [])]

    def clear(self) -> None:
        self._records.clear()
        self._by_type.clear()

    def summary(self) -> Dict[str, Any]:
        return {
            "total": len(self._records),
            "by_type": {k: len(v) for k, v in self._by_type.items()},
            "records": [r.to_dict() for r in self._records],
        }
