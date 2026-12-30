"""
Remediation Agent Package
==========================
AI-assisted remediation recommendations.
Recommendation != Execution. Never modifies infrastructure.

Public API:
    recommend(root_service, root_cause, ...)  -> dict
    check_safety(actions, blast_radius_severity, confidence) -> list[dict]
    is_safe_to_auto_execute(actions)          -> bool
    overall_risk_level(action_safeties, ...)  -> str
"""
from src.agents.remediation.recommender import recommend
from src.agents.remediation.safety_checker import (
    check_safety,
    is_safe_to_auto_execute,
    overall_risk_level,
)

__all__ = [
    "recommend",
    "check_safety",
    "is_safe_to_auto_execute",
    "overall_risk_level",
]
