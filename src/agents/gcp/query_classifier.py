"""
GCP Query Classifier
=====================
LLM-based classification for GCP queries.
"""
from __future__ import annotations

_TYPES_DESCRIPTION = """
- trace: User has a specific trace ID and wants to analyze it — see the span breakdown, service calls, latency, or errors within that trace.
- metrics: User wants to see resource metrics — CPU, memory, latency percentiles, error rates, throughput, or any time-series data from GMP/Prometheus.
- logs: User wants to search or view Cloud Logging entries — error logs, filtered by severity, service, or time range.
- inventory: User wants to list GCP resources — services, projects, or general resource discovery.
- investigation: User wants to investigate why something is slow, failing, or degraded — an open-ended health investigation that may need multiple signals.
"""

_VALID_TYPES = ["trace", "metrics", "logs", "inventory", "investigation"]


def classify(query: str) -> dict:
    from src.agents.shared.llm_classifier import classify_with_llm
    return classify_with_llm(
        query=query,
        domain="gcp",
        types_description=_TYPES_DESCRIPTION,
        valid_types=_VALID_TYPES,
        default_type="investigation",
    )
