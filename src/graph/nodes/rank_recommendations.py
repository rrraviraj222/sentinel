from src.state.incident_state import IncidentState
from src.storage.remediation_memory import get_recommendation_score


def rank_recommendations_node(state: IncidentState) -> dict:

    rca = state.get("rca_report", {}) or {}
    recommendations = rca.get("recommendations", [])

    ranked = []
    for rec in recommendations:
        if isinstance(rec, dict):
            action = rec.get("action") or rec.get("description") or ""
            priority = str(rec.get("priority", "medium")).lower()
        else:
            action = str(rec)
            priority = "medium"

        historical_score = get_recommendation_score(action)

        priority_bonus = {
            "critical": 0.30,
            "high": 0.20,
            "medium": 0.10,
            "low": 0.00,
        }.get(priority, 0.10)

        final_score = round(historical_score + priority_bonus, 3)

        ranked.append({
            "action": action,
            "priority": priority,
            "historical_score": historical_score,
            "final_score": final_score,
        })

    ranked.sort(key=lambda x: x["final_score"], reverse=True)

    return {
        "ranked_recommendations": ranked,
    }
