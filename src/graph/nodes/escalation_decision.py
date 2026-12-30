from src.state.incident_state import IncidentState


def escalation_decision_node(state: IncidentState) -> dict:
    rca = state.get("rca_report", {}) or {}
    confidence = float(rca.get("confidence", 0.0))
    probable_root_cause = str(rca.get("probable_root_cause", "")).lower()
    summary = str(rca.get("summary", "")).lower()

    healthy_patterns = [
        "service is operating normally"
        "no active incident",
        "no issue detected",
        "operating normally",
        "healthy",
        "false positive",
        "no customer impact",
    ]

    observability_patterns = [
        "observability",
        "tooling",
        "metrics unavailable",
        "prometheus",
        "logging pipeline",
        "gcp module deadlock",
        "telemetry",
    ]

    is_healthy = any(
        p in probable_root_cause or p in summary
        for p in healthy_patterns
    )

    observability_issue = any(
        p in probable_root_cause for p in observability_patterns
    )

    # Healthy service — no escalation needed
    if is_healthy and confidence >= 0.7:
        severity = "healthy"
    elif confidence < 0.45 and observability_issue:
        severity = "monitor"
    elif confidence < 0.65:
        severity = "investigate"
    else:
        severity = "critical"

    if severity == "healthy":
        return {
            "final_answer": {
                "message": "No Active Incident Detected",
                "needs_escalation": False,
                "severity": severity,
                "reason": rca,
            }
        }

    if severity == "monitor":
        return {
            "final_answer": {
                "message": "Monitoring Recommended",
                "needs_escalation": False,
                "severity": severity,
                "reason": rca,
            }
        }

    if severity == "investigate":
        return {
            "final_answer": {
                "message": "Further Investigation Required",
                "needs_escalation": True,
                "severity": severity,
                "reason": rca,
            }
        }

    return {
        "final_answer": {
            "message": "Escalation Required",
            "needs_escalation": True,
            "severity": severity,
            "reason": rca,
        }
    }
