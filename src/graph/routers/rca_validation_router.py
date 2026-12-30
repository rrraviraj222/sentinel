from typing import Literal
from src.state.incident_state import IncidentState

RCAValidationRoute = Literal[
    "valid",
    "fix_rca",
]

MAX_FIX_ATTEMPTS = 1


def rca_validation_router(state: IncidentState) -> RCAValidationRoute:
    try:
        attempts = state.get("fix_rca_attempts", 0)

        if attempts >= MAX_FIX_ATTEMPTS:
            return "valid"

        validation = state.get("rca_validation") or {}

        if validation.get("valid"):
            return "valid"

        return "fix_rca"
    except OSError:
        return "valid"
