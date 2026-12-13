"""Module 6: Quality Dashboard.

Aggregates flow/contract artifacts into actionable quality metrics:
- pass/fail/flake rates
- MTTR proxy
- contract violation trends
- per-flow and per-service views
- PR impact analysis (changed service/spec -> impacted flows)
- exportable HTML/JSON/Markdown reports
"""

from .aggregator import ReportAggregator
from .dashboard import render_dashboard_html, render_dashboard_markdown
from .impact import ImpactAnalyzer

__all__ = ["ReportAggregator", "render_dashboard_html", "render_dashboard_markdown", "ImpactAnalyzer"]
