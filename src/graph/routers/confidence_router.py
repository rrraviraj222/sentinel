from typing import Literal

from src.state.incident_state import IncidentState

ConfidenceRoute=Literal[
    "high_confidence",
    "medium_confidence",
    "low_confidence",
]

def confidence_router(state: IncidentState) -> ConfidenceRoute:
    try:
        ranked = state.get("ranked_evidence",[]) 

        if not ranked:
            return "low_confidence"
        
        top = ranked[0]

        confidence = top.get("confidence", "low")
        
        if confidence=="high":
            return "high_confidence"
        if confidence == "medium":
            return "medium_confidence"
        return "low_confidence"
    except OSError:
        return "low_confidence"