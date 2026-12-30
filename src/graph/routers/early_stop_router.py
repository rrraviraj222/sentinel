"""
Early Stop Router
==================
Reads budget_stop_early from state.

Routes:
- "finalize"  → skip evidence_fusion, go straight to escalation_decision
- "continue"  → proceed to evidence_fusion as normal
"""
from typing import Literal
from src.state.incident_state import IncidentState

EarlyStopRoute = Literal["finalize", "continue"]


def early_stop_router(state: IncidentState) -> EarlyStopRoute:
    try:
        if state.get("budget_stop_early"):
            return "finalize"
        return "continue"
    except OSError:
        return "continue"
