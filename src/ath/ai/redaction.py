from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, Optional

from ..http.redactor import Redactor


@dataclass
class RedactionReport:
    redacted: bool
    notes: list[str]

    def to_dict(self) -> Dict[str, Any]:
        return {"redacted": self.redacted, "notes": self.notes}


class AIRedactionGate:
    """Mandatory redaction gate before sending any content to an LLM provider.

    Rules:
    - Always redact using Redactor (secrets/PII patterns).
    - Never pass raw auth headers/tokens/cookies.
    - Truncate large payloads.
    - Prefer structured evidence (status, schema errors, paths) over raw dumps.
    """

    def __init__(self, redactor: Optional[Redactor] = None, max_chars: int = 12000):
        self.redactor = redactor or Redactor.strict()
        self.max_chars = max_chars

    def scrub_text(self, text: str) -> str:
        if text is None:
            return ""
        scrubbed = self.redactor.redact_text(text, max_length=self.max_chars)
        if len(scrubbed) > self.max_chars:
            scrubbed = scrubbed[: self.max_chars] + "\n...[truncated]"
        return scrubbed

    def scrub_json(self, data: Any) -> Any:
        scrubbed = self.redactor.redact_body(data)
        # Also cap size
        try:
            raw = json.dumps(scrubbed, ensure_ascii=False, default=str)
        except Exception:
            return {"_unserializable": True}
        if len(raw) > self.max_chars:
            return {
                "_truncated": True,
                "_size_chars": len(raw),
                "_preview": json.loads(raw[: self.max_chars] + "}") if False else raw[: self.max_chars] + "...[truncated]",
            }
        return scrubbed

    def scrub_capture_record(self, record: Dict[str, Any]) -> Dict[str, Any]:
        """Scrub a captured HTTP record (even if already redacted, defense in depth)."""
        safe = {}
        for k, v in record.items():
            if k in ("request", "response", "auth", "error"):
                safe[k] = self.scrub_json(v)
            else:
                safe[k] = v
        return safe

    def scrub_flow_report(self, report: Dict[str, Any]) -> Dict[str, Any]:
        """Keep only safe/needed fields from a flow report for LLM context."""
        # We intentionally drop raw request/response bodies except previews already redacted.
        safe = {
            "flow_name": report.get("flow_name"),
            "status": report.get("status"),
            "env": report.get("env"),
            "duration_ms": report.get("duration_ms"),
            "correlation_id": report.get("correlation_id"),
            "steps": [],
        }
        for step in report.get("steps") or []:
            safe_step = {
                "name": step.get("name"),
                "status": step.get("status"),
                "phase": step.get("phase"),
                "http_status": step.get("response_status"),
                "error": self.scrub_text(str(step.get("error") or "")) if step.get("error") else None,
                "assertions": self.scrub_json(step.get("assertions") or []),
                "extracted_keys": list((step.get("extracted") or {}).keys()),
                # include a small redacted preview only
                "response_body_preview": self.scrub_json(step.get("response_body_preview")),
            }
            safe["steps"].append(safe_step)
        return safe
