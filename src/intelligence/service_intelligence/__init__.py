"""
Service Intelligence Layer
===========================
Provides structured service context to the planner and pivot.

Public API:
    build_service_profile(service_name, namespace, sources) -> ServiceProfile
    load_service_profile(service_name, namespace)           -> ServiceProfile | None
    match_failure_patterns(evidence)                        -> list[PatternMatch]
    get_golden_trace(service_name)                          -> GoldenTrace | None
    get_recent_incidents(service_name, limit)               -> list[IncidentSummary]
"""
from src.intelligence.service_intelligence.service_profile import (
    ServiceProfile,
    build_service_profile,
    load_service_profile,
)
from src.intelligence.service_intelligence.failure_patterns import (
    PatternMatch,
    match_failure_patterns,
)
from src.intelligence.service_intelligence.golden_trace import (
    GoldenTrace,
    get_golden_trace,
)
from src.intelligence.service_intelligence.incident_memory import (
    IncidentSummary,
    get_recent_incidents,
)
from src.intelligence.service_intelligence.dependency_graph import (
    DependencyContext,
    build_dependency_context,
)

__all__ = [
    "ServiceProfile",
    "build_service_profile",
    "load_service_profile",
    "PatternMatch",
    "match_failure_patterns",
    "GoldenTrace",
    "get_golden_trace",
    "IncidentSummary",
    "get_recent_incidents",
    "DependencyContext",
    "build_dependency_context",
]
