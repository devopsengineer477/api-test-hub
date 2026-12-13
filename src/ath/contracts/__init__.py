"""Module 3: Contract & Schema Intelligence.

- OpenAPI registry (versioned specs per service)
- Response validation against OpenAPI/JSON Schema
- Schema drift / breaking-change detection
- Rule-based change summaries (AI-pluggable)
- Flow/test skeleton generation from specs
"""

from .registry import ContractRegistry
from .validator import validate_response, ValidationResult
from .diff import diff_openapi, DiffReport
from .generator import generate_flow_from_openapi

__all__ = [
    "ContractRegistry",
    "validate_response",
    "ValidationResult",
    "diff_openapi",
    "DiffReport",
    "generate_flow_from_openapi",
]
