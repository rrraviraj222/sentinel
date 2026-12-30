from src.state.incident_state import IncidentState


def prepare_retry_node(state: IncidentState) -> dict:
    ranked = state.get("ranked_evidence", [])
    retry_history = state.get("retry_history", [])

    if not ranked:
        return {"retry_node": "gcp", "completed_nodes": []}

    available = [
        ev for ev in ranked
        if ev.get("source") in {"gcp", "k8s", "code", "knowledge"}
        and ev.get("source") not in retry_history
    ]

    if not available:
        return {
            "retry_node": "knowledge",
            "completed_nodes": [],
        }

    weakest = min(
        available,
        key=lambda x: x.get("causal_score", 0.0),
    )

    source = weakest.get("source", "gcp")

    return {
        "retry_node": source,
        "retry_history": retry_history + [source],
        "completed_nodes": [],
    }
