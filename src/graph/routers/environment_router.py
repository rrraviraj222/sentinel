"""
Environment Router
====================
Routes based on environment resolution status.
"""

from src.common.logger import get_logger
from src.state.incident_state import IncidentState

logger = get_logger()


def environment_router(state: IncidentState) -> str:
    try:
        status = state.get("resolved_environment_status", "missing")

        if status == "resolved":
            return "continue"

        logger.info(f"[ENV CONFIRMATION REQUIRED] status={status}")
        return "confirm"
    except OSError:
        return "continue"
