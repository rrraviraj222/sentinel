from src.state.incident_state import IncidentState


def human_escalation_node(state: IncidentState) -> dict:
    rca = state.get("rca_report", {}) or {}
    probable_root_cause = str(rca.get("probable_root_cause", "")).lower()
    summary = str(rca.get("summary", "")).lower()

    healthy_patterns = [
        "no issue detected",
        "no active incident",
        "healthy",
        "operating normally",
        "false positive",
        "tooling issue",
        "observability issue",
    ]

    is_healthy = any(
        pattern in probable_root_cause or pattern in summary
        for pattern in healthy_patterns
    )

    if is_healthy:
        return {
            "final_answer": {
                "message": "No Active Incident Detected",
                "needs_escalation": False,
                "reason": rca,
                "probable_root_cause": rca.get("probable_root_cause"),
            }
        }

    return {
        "final_answer": {
            "message": "Escalation Required",
            "needs_escalation": True,
            "reason": rca,
            "probable_root_cause": rca.get("probable_root_cause"),
        }
    }
