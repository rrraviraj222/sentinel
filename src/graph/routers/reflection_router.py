"""
Reflection Router
==================
Routes based on reflection quality score.
- pass: RCA is good enough → continue to validate_rca
- fix: RCA needs improvement → send to fix_rca
"""

from typing import Literal

from src.state.incident_state import IncidentState

ReflectionRoute = Literal["pass", "fix"]

QUALITY_THRESHOLD = 6  # Score >= 6 passes, < 6 needs fixing


def reflection_router(state: IncidentState) -> ReflectionRoute:
    try:
        feedback = state.get("reflection_feedback", {}) or {}
        quality = feedback.get("quality_score", 5)
        verdict = feedback.get("overall_verdict", "sufficient")
        fix_attempts = state.get("fix_rca_attempts", 0) or 0

        # Always pass if max attempts reached
        if fix_attempts >= 2:
            return "pass"

        # Pass if skipped (max reflection attempts)
        if feedback.get("skipped"):
            return "pass"

        # Route based on quality
        if quality >= QUALITY_THRESHOLD and verdict != "insufficient":
            return "pass"

        return "fix"
    except OSError:
        return "pass"
