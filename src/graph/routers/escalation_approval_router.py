"""
Escalation Approval Router
============================
After escalation_card_node:
- user_approved_investigation=True → run full investigation
- user_approved_investigation=False → END (wait for user reply)
"""

from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


def escalation_approval_router(state: IncidentState) -> str:
    try:
        if state.get("user_approved_investigation"):
            logger.info("[ESCALATION APPROVAL] approved — routing to full investigation")
            return "investigate"
        # Not approved or suppressed — end here
        logger.info("[ESCALATION APPROVAL] waiting for user approval or suppressed")
        return "wait"
    except OSError:
        return "wait"
