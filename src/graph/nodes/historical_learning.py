"""
Historical Learning Node
=========================
Sets conversation context after investigation completes so follow-up
chat nodes know what incident is active.
"""

from datetime import datetime, timezone

from src.common.errors import safe_node
from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


@safe_node("historical_learning", fallback={})
def historical_learning_node(state: IncidentState) -> dict:
    parsed = state.get("parsed_input", {}) or {}
    rca = state.get("rca_report", {}) or {}
    ranked = state.get("ranked_evidence", []) or []

    service = parsed.get("service_name", "unknown")
    namespace = parsed.get("namespace") or state.get("resolved_namespace") or "unknown"

    active_time_range = {}
    if parsed.get("time_range"):
        active_time_range["time_range"] = parsed["time_range"]
    if parsed.get("incident_time"):
        active_time_range["incident_time"] = parsed["incident_time"]

    conversation_context = {
        "service": service,
        "namespace": namespace,
        "severity": rca.get("severity", "unknown"),
        "root_cause": rca.get("root_cause", ""),
        "top_findings": [e.get("issue", e.get("signal", "")) for e in ranked[:5] if isinstance(e, dict)],
        "route": state.get("routing_mode", "investigate"),
    }

    logger.info(f"[historical_learning] active_incident service={service} namespace={namespace}")

    return {
        "historical_matches": [],
        "incident_fingerprint": state.get("investigation_id", ""),
        "active_incident_id": state.get("investigation_id", ""),
        "active_service": service,
        "active_namespace": namespace,
        "active_time_range": active_time_range,
        "previous_route": state.get("routing_mode", "investigate"),
        "previous_domain": state.get("target_domain", ""),
        "conversation_context": conversation_context,
    }

