import logging
import time
from datetime import datetime, timezone
from uuid import uuid4

from src.state.incident_state import IncidentState
from src.core.execution_events import emit_event
from src.graph.budget import (
    MAX_GRAPH_ROUNDS, MAX_AGENT_CALLS, MAX_TOOL_CALLS_PER_AGENT,
    MAX_DEPENDENCY_PIVOTS, MAX_RAW_LOG_LINES, MAX_EVIDENCE_ITEMS,
)

logger = logging.getLogger(__name__)


MAX_INVESTIGATION_ROUNDS = MAX_GRAPH_ROUNDS


def start_investigation_node(state: IncidentState) -> dict:
    _start = time.perf_counter()
    emit_event("start_investigation", "running", reason="Initialize investigation")

    from src.incidents.observability_router import reset_query_cache
    reset_query_cache()
    rounds = state.get("investigation_rounds", 0) + 1
    logger.info(f"Starting investigation round {rounds}")
    
    # FIX #3: Validate user-provided time window against actual incident window
    parsed_input = state.get("parsed_input") or {}
    user_incident_time = parsed_input.get("incident_time", "")
    incident_window = state.get("incident_window")
    
    if incident_window and user_incident_time:
        try:
            parts = user_incident_time.split("-")
            if len(parts) >= 2:
                user_start = datetime.fromisoformat(parts[0].strip().replace("Z", "+00:00"))
                user_end = datetime.fromisoformat(parts[-1].strip().replace("Z", "+00:00"))
                actual_start = datetime.fromisoformat(incident_window.gcp_start().replace("Z", "+00:00"))
                actual_end = datetime.fromisoformat(incident_window.gcp_end().replace("Z", "+00:00"))
                
                if user_end < actual_start or user_start > actual_end:
                    logger.warning(
                        f"[TIME WINDOW MISMATCH] User: {user_start} to {user_end} "
                        f"Actual: {actual_start} to {actual_end}. Expanding to incident window."
                    )
                    emit_event(
                        "time_window_mismatch",
                        "warning",
                        reason=f"User window does not cover incident. Using: {incident_window.gcp_start()} to {incident_window.gcp_end()}"
                    )
                elif user_start > actual_start or user_end < actual_end:
                    logger.info(
                        f"[TIME WINDOW PARTIAL] User: {user_start} to {user_end} "
                        f"Actual: {actual_start} to {actual_end}. Using full incident window."
                    )
        except Exception as e:
            logger.debug(f"[TIME WINDOW VALIDATION] parse error: {e}")
    
    if rounds > MAX_INVESTIGATION_ROUNDS:
        logger.warning("Investigation budget exhausted")
        return {
            "force_escalation": True,
            "investigation_rounds": rounds,
            "investigation_budget": {
                "max_rounds": MAX_INVESTIGATION_ROUNDS,
                "current_round": rounds,
                "remaining_rounds": 0,
                "exhausted": True,
            }
        }
    investigation_id = state.get("investigation_id") or str(uuid4())

    emit_event("start_investigation", "completed",
               duration_ms=(time.perf_counter() - _start) * 1000,
               summary=f"round={rounds}")

    # Initialize investigation trace
    try:
        from src.observability.trace_hooks import trace_user_query
        # Temporarily inject investigation_id so get_trace can find it
        state_with_id = dict(state)
        state_with_id["investigation_id"] = investigation_id
        trace_user_query(state_with_id)
    except Exception:
        pass

    return {
        "investigation_id": investigation_id,
        "investigation_started_at": state.get("investigation_started_at")
        or datetime.now(timezone.utc).isoformat(),
        "investigation_rounds": rounds,
        "agent_called": state.get("agent_called", []),
        "evidence_items": state.get("evidence_items", []),
        "ranked_evidence": state.get("ranked_evidence", []),
        "fused_evidence": state.get("fused_evidence", []),
        "timeline": state.get("timeline", []),
        "investigation_budget": {
            "max_rounds":              MAX_GRAPH_ROUNDS,
            "current_round":           rounds,
            "remaining_rounds":        max(MAX_GRAPH_ROUNDS - rounds, 0),
            "exhausted":               rounds >= MAX_GRAPH_ROUNDS,
            "agent_calls":             0,
            "tool_calls":              {},
            "dependency_pivots":       0,
            "graph_rounds":            rounds,
            "stop_reason":             None,
            "max_agent_calls":         MAX_AGENT_CALLS,
            "max_tool_calls_per_agent": MAX_TOOL_CALLS_PER_AGENT,
            "max_dependency_pivots":   MAX_DEPENDENCY_PIVOTS,
            "max_raw_log_lines":       MAX_RAW_LOG_LINES,
            "max_evidence_items":      MAX_EVIDENCE_ITEMS,
        },
        "similar_incidents": [],
        "semantic_incidents": [],
    }
