import json
from src.state.incident_state import IncidentState
from src.common.logger import get_logger

logger = get_logger()

MAX_BROADEN_ATTEMPTS = 2


def broaden_investigation_node(state: IncidentState) -> dict:

    attempts = state.get("broaden_attempts", 0)
    parsed = state.get("parsed_input", {}) or {}
    service = state.get("active_service") or parsed.get("service_name", "unknown")
    namespace = state.get("resolved_namespace") or parsed.get("namespace", "")
    existing_evidence = state.get("ranked_evidence") or []

    if attempts >= MAX_BROADEN_ATTEMPTS:
        logger.info(f"[broaden] max attempts ({MAX_BROADEN_ATTEMPTS}) reached, escalating")
        return {
            "broaden_attempts": attempts,
            "broaden_reason": "max_attempts_reached",
            "force_escalation": True,
        }

    reason = _determine_broaden_reason(state)
    logger.info(
        f"[broaden] attempt={attempts + 1} reason={reason} "
        f"service={service} namespace={namespace}"
    )

    new_evidence = []

    # Expand investigation window
    incident_window = state.get("incident_window")
    expanding_window = False
    if incident_window and attempts == 0:
        try:
            from src.core.time_window import build_incident_window
            from datetime import timedelta
            expanded_start = incident_window.investigation_start - timedelta(hours=2)
            expanded_end = incident_window.investigation_end
            incident_window = build_incident_window(expanded_start, expanded_end)
            expanding_window = True
            logger.info(f"[broaden] expanding window to {expanded_start} -> {expanded_end}")
        except Exception as e:
            logger.warning(f"[broaden] window expansion failed: {e}")

    logger.info(f"[broaden] attempt={attempts + 1} reason={reason} expanding_window={expanding_window}")

    # Fetch additional GCP logs
    try:
        from src.core.config import GCP_PROJECTS
        from src.tools.gcp.logs import search_gcp_error_logs
        project_id = GCP_PROJECTS[0] if GCP_PROJECTS else ""
        if project_id and service != "unknown":
            time_range = "2h" if attempts == 0 else "4h"
            logs = search_gcp_error_logs.invoke({
                "project_id": project_id,
                "service_name": service,
                "time_range": time_range,
                "limit": 30,
            })
            if logs and "no log entries" not in str(logs).lower():
                new_evidence.append({
                    "source": "logs",
                    "service": service,
                    "signal": f"Broadened GCP logs (attempt {attempts + 1})",
                    "description": str(logs)[:500],
                    "confidence": 0.5,
                    "severity": "medium",
                })
    except Exception as e:
        logger.warning(f"[broaden] GCP log fetch failed: {e}")

    # Fetch additional K8s events
    try:
        from src.tools.kubernetes.events import get_events
        events = get_events.invoke({"namespace": namespace or "production"})
        if events and "no events" not in str(events).lower():
            new_evidence.append({
                "source": "k8s",
                "service": service,
                "signal": f"Broadened K8s events (attempt {attempts + 1})",
                "description": str(events)[:500],
                "confidence": 0.5,
                "severity": "medium",
            })
    except Exception as e:
        logger.warning(f"[broaden] K8s events fetch failed: {e}")

    # Search historical incidents
    try:
        from src.integrations.knowledge_graph.dependency_core import search_incident_memory
        historical = search_incident_memory(
            impacted_services=[service],
            symptoms=[reason],
        )
        if historical:
            new_evidence.append({
                "source": "historical_memory",
                "service": service,
                "signal": f"Similar historical incidents found: {len(historical)}",
                "description": json.dumps(historical[:2], default=str)[:500],
                "confidence": 0.6,
                "severity": "info",
            })
    except Exception as e:
        logger.warning(f"[broaden] historical search failed: {e}")

    # Append new evidence without overwriting existing
    merged_evidence = list(existing_evidence)
    for ev in new_evidence:
        if ev not in merged_evidence:
            merged_evidence.append(ev)

    logger.info(f"[broaden] added_evidence={len(new_evidence)} total={len(merged_evidence)}")

    result = {
        "broaden_attempts": attempts + 1,
        "broaden_reason": reason,
        "investigation_window_expanded": expanding_window,
        "investigation_rounds": state.get("investigation_rounds", 0) + 1,
        "ranked_evidence": merged_evidence,
    }

    if incident_window and expanding_window:
        result["incident_window"] = incident_window

    return result


def _determine_broaden_reason(state: dict) -> str:
    confidence = state.get("weighted_confidence_score", 0)
    evidence = state.get("ranked_evidence") or []
    if confidence < 0.2:
        return "low_confidence"
    if len(evidence) < 3:
        return "insufficient_evidence"
    return "evidence_quality_low"
