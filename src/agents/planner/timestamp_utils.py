"""Centralized timestamp parsing for investigation planning and incident analysis.

This module re-exports functions from src.core.time_window for backward compatibility.
All time logic is now centralized in src.core.time_window.
"""

from src.core.time_window import parse_incident_age_minutes

__all__ = ["parse_incident_age_minutes"]
