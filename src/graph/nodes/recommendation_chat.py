from src.state.incident_state import IncidentState


def recommendation_chat_node(state: IncidentState) -> dict:

    ranked = state.get("ranked_recommendations", [])

    if not ranked:
        final_rca = state.get("final_rca", {}) or {}
        ranked = final_rca.get("recommendations", [])

    if not ranked:
        return {
            "final_answer": "# Recommendations\n\nNo recommendations available."
        }

    lines = ["# Recommendations\n"]

    for idx, rec in enumerate(ranked, start=1):

        if isinstance(rec, dict):

            score = rec.get("score", "unknown")
            priority = rec.get("priority", "medium")

            recommendation = (
                rec.get("recommendation")
                or rec.get("text")
                or str(rec)
            )

            lines.append(
                f"{idx}. [score={score}] [{priority}] {recommendation}"
            )

        else:
            lines.append(f"{idx}. {str(rec)}")

    return {
        "final_answer": "\n\n".join(lines)
    }
