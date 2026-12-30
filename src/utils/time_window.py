"""DEPRECATED: This module has been consolidated into src.core.time_window.

All time window logic is now centralized in src.core.time_window.
Import from there instead:

    from src.core.time_window import (
        time_range_to_minutes,
        resolve_time_window,
        build_time_window,
        parse_incident_age_minutes,
    )
"""

# Re-export for backward compatibility during migration
from src.core.time_window import (
    time_range_to_minutes,
    resolve_time_window,
)

__all__ = ["time_range_to_minutes", "resolve_time_window"]
