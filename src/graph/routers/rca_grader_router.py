from typing import Literal
from src.state.incident_state import IncidentState

RCAGradeRoute = Literal[
    "finalize",
    "needs_more_evidence",
]


def rca_grader_router(state: IncidentState) -> RCAGradeRoute:
    try:
        grade = state.get("rca_grade", {})
        decision = grade.get("decision", "finalize")

        if decision == "needs_more_evidence":
            return "needs_more_evidence"

        return "finalize"
    except OSError:
        return "finalize"
