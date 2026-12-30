from typing import Literal
from src.state.incident_state import IncidentState


EvidenceRoute = Literal[
    "continue",
    "needs_more_data",
]


def evidence_router(state: IncidentState) -> EvidenceRoute:
    try:
        evidence = (
            state.get("causal_evidence")
            or state.get("normalized_evidence")
            or state.get("ranked_evidence")
            or []
        )

        if not evidence:
            return "needs_more_data"

        strong = [
            e for e in evidence
            if isinstance(e, dict)
            and (
                float(e.get("causal_score", 0) or 0) >= 1.2
                or str(e.get("confidence", "")).lower() == "high"
                or str(e.get("severity", "")).lower() in ("high", "critical")
            )
        ]

        if strong:
            return "continue"

        if len(evidence) >= 3:
            return "continue"

        return "needs_more_data"
    except OSError:
        return "continue"
