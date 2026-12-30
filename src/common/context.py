"""
Investigation Context Propagation
===================================
Extracts and propagates investigation context through the graph.
Ensures every node has access to service, namespace, time range, etc.
"""

from uuid import uuid4

from src.common.logger import set_correlation_id, get_correlation_id
from src.common.models import InvestigationContext


def extract_context(state: dict) -> InvestigationContext:
    """Extract investigation context from state.
    Creates correlation ID if not present."""
    parsed = state.get("parsed_input", {}) or {}

    # Ensure correlation ID exists
    cid = state.get("investigation_id", "") or get_correlation_id()
    if not cid:
        cid = str(uuid4())
    set_correlation_id(cid)

    return InvestigationContext(
        correlation_id=cid,
        service=parsed.get("service_name", "unknown"),
        namespace=parsed.get("namespace", "unknown"),
        time_range=parsed.get("time_range", "30m"),
        incident_time=parsed.get("incident_time", ""),
        symptoms=parsed.get("symptoms", []) or [],
        trace_ids=parsed.get("trace_ids", []) or [],
        round_number=state.get("investigation_rounds", 1),
        max_rounds=state.get("investigation_budget", {}).get("max_rounds", 3),
    )
