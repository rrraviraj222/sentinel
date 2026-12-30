"""
Replan Router
==============
Routes after replan_node.

  stop_now=True  → "finalize"  (skip to escalation_decision)
  otherwise      → "continue"  (proceed to detect_t0)
"""
from src.state.incident_state import IncidentState


def replan_router(state: IncidentState) -> str:
    try:
        replan_result = state.get("replan_result") or {}
        if replan_result.get("stop_now"):
            # Skip detect_t0 → dependency_pivot → ... chain but still run synthesis
            return "finalize"
        return "continue"
    except OSError:
        return "continue"
