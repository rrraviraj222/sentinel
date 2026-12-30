from src.state.incident_state import IncidentState


def rca_summary_node(state: IncidentState) -> dict:

    final_rca = state.get("final_rca", {}) or {}

    if not isinstance(final_rca, dict):
        final_rca = {}

    rca_report = state.get("rca_report", {}) or {}

    if not isinstance(rca_report, dict):
        rca_report = {}

    final_answer = state.get("final_answer")

    # If final_answer is already markdown/string, return it directly
    if isinstance(final_answer, str) and final_answer.strip():
        return {
            "final_answer": final_answer
        }

    source = final_rca or rca_report

    if not source:
        return {
            "final_answer": "# RCA Summary\n\nNo RCA summary available."
        }

    severity = (
        source.get("severity")
        or source.get("status")
        or "unknown"
    )

    root_cause = source.get(
        "root_cause",
        "No root cause available"
    )

    summary = source.get(
        "summary",
        "No RCA summary available"
    )

    confidence = source.get(
        "confidence",
        "unknown"
    )

    recommendations = source.get(
        "recommendations",
        []
    )

    lines = [
        "# RCA Summary",
        "",
        "## Severity",
        str(severity),
        "",
        "## Confidence",
        str(confidence),
        "",
        "## Root Cause",
        str(root_cause),
        "",
        "## Summary",
        str(summary),
    ]

    if recommendations:
        lines.extend([
            "",
            "## Top Recommendations",
        ])

        for rec in recommendations[:5]:
            if isinstance(rec, dict):
                lines.append(
                    f"- [{rec.get('priority', 'medium')}] "
                    f"{rec.get('recommendation') or rec.get('action') or rec}"
                )
            else:
                lines.append(f"- {rec}")

    return {
        "final_answer": "\n".join(lines)
    }
