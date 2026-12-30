"""
Direct Escalation Router
==========================
After direct_answer_node:
- No escalation needed → END (answer only)
- Escalation recommended → escalation_card (wait for user approval)
- Critical severity → escalation_card (auto-approves internally)
"""

from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


def direct_escalation_router(state: IncidentState) -> str:
    try:
        if state.get("direct_escalation_required") or state.get("force_escalation"):
            reason = state.get("direct_escalation_reason", "unknown")
            logger.info(f"[DIRECT ESCALATION] routing to escalation card: {reason}")
            return "escalation_card"
        return "answer"
    except OSError:
        return "answer"
