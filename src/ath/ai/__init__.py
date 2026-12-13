"""Module 4: AI Test Copilot.

Grounded, review-gated AI assistance for API testing:
- failure triage (from flow reports + captures + contract results)
- test/flow drafting (from specs, diffs, stories)
- coverage gap suggestions

Guardrails:
- deterministic core; LLM is optional/pluggable
- redaction before any LLM call (secrets/PII removed)
- outputs are drafts/suggestions with citations to source artifacts
- no auto-merge / no auto-apply
"""

from .copilot import AICopilot
from .providers import MockProvider, OpenAICompatibleProvider, NullProvider

__all__ = ["AICopilot", "MockProvider", "OpenAICompatibleProvider", "NullProvider"]
