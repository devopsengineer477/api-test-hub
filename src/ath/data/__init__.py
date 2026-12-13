"""Module 5: Test Data Factory.

Cross-component, referentially consistent test data for API flows.
- deterministic (seeded) or random generation
- schema-aware payload generation (from JSON Schema/OpenAPI)
- entity graph for cross-service ID consistency
- PII masking/anonymization
- seed/teardown helpers
"""

from .factory import TestDataFactory
from .graph import EntityGraph
from .masking import PIIMasker
from .seeder import DataSeeder, SeedAction

__all__ = ["TestDataFactory", "EntityGraph", "PIIMasker", "DataSeeder", "SeedAction"]
