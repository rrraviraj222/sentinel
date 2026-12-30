"""
Trace Intelligence Package
===========================
Golden trace comparison for RCA evidence generation.

Public API:
    compare(golden, current_hops) -> TraceComparison
    to_evidence_items(comparison, service) -> list[dict]
"""
from src.intelligence.trace.trace_comparator import (
    compare,
    to_evidence_items,
    TraceComparison,
)

__all__ = ["compare", "to_evidence_items", "TraceComparison"]
